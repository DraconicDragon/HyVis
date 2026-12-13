"""
extractor.py — Video and animated image probing and frame extraction.

Uses PyAV for video containers (with rotation handling, start_time offset, and
adaptive sequential vs. keyframe-seek decoding) and Pillow for animated images
(GIF, APNG, WebP, AVIF, JXL).
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageOps, UnidentifiedImageError

from hyvis.video.planner import FramePlan, FramePlanConfig, plan_frames, select_even_indices

logger = logging.getLogger(__name__)

MediaKind = Literal["image", "animated_image", "video"]
ExtractionStrategy = Literal["static", "pillow_animated", "pyav_sequential", "pyav_seek"]

#: Switch from sequential decode to keyframe seeks only when targets are spaced out on longer videos.
_SEEK_MIN_DURATION_S = 30.0
_SEEK_MIN_INTERVAL_S = 2.5

#: Maximum forward time gap (seconds) to decode linearly instead of issuing a backward keyframe seek.
_FORWARD_CURSOR_MAX_GAP_S = 6.0

#: Known intra-only codecs where every frame is a keyframe (fallback if av.codec.Properties is unavailable).
_KNOWN_INTRA_ONLY_CODECS: frozenset[str] = frozenset(
    {"mjpeg", "prores", "dnxhd", "ffv1", "utvideo", "huffyuv", "hap", "rawvideo", "png", "qtrle", "cfhd", "magicyuv"}
)

#: For FFmpeg fallback decoding
_ALPHA_PIXEL_FORMATS: frozenset[str] = frozenset(
    {"rgba", "bgra", "argb", "abgr", "rgba64be", "rgba64le", "pal8", "ya8", "ya16be", "ya16le"}
)


@dataclass(frozen=True, slots=True)
class MediaProbe:
    """Header metadata extracted from a media file."""

    path: Path
    kind: MediaKind
    format_name: str
    width: int
    height: int
    duration_s: float | None
    total_frames: int | None
    fps: float | None
    rotation: int = 0
    codec: str | None = None


@dataclass(slots=True)
class ExtractedFrame:
    """One decoded RGB frame paired with its source position."""

    index: int
    source_index: int | None
    timestamp_s: float | None
    image: Image.Image


@dataclass(slots=True)
class ExtractionResult:
    """Collected output of extracting all planned frames for a media file."""

    probe: MediaProbe
    plan: FramePlan
    frames: list[ExtractedFrame]
    elapsed_s: float
    strategy: ExtractionStrategy
    duplicates_skipped: int = 0


# region Probing & Orientation Helpers


_PILLOW_PLUGINS_LOADED = False


def _ensure_pillow_plugins() -> None:
    """Register optional Pillow plugins (JXL, HEIF/HEIC/AVIF) for standalone extractor calls."""
    global _PILLOW_PLUGINS_LOADED
    if _PILLOW_PLUGINS_LOADED:
        return
    _PILLOW_PLUGINS_LOADED = True

    try:
        import pillow_jxl  # noqa: F401
    except ImportError:
        pass

    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:
        pass


def _import_av() -> Any:
    """Import PyAV lazily, raising a clear ImportError message if missing."""
    try:
        import av

        return av
    except ImportError as exc:
        raise ImportError("PyAV ('av') is required for video decoding. Install it with 'pip install av'.") from exc


def is_animated_image(path: str | Path) -> bool:
    """
    Fast header-only check to distinguish static images from multi-frame animations
    (e.g. APNG, animated WebP/AVIF/JXL/GIF). Returns False for video containers.
    """
    _ensure_pillow_plugins()
    p = Path(path)
    try:
        with Image.open(p) as img:
            return bool(getattr(img, "is_animated", False)) or int(getattr(img, "n_frames", 1)) > 1
    except (PermissionError, Image.DecompressionBombError):
        raise
    except (UnidentifiedImageError, OSError):
        return False


def _probe_pillow_image(path: Path) -> MediaProbe | None:
    """Inspect a file with Pillow. Returns None if Pillow does not recognize or cannot decode it."""
    _ensure_pillow_plugins()
    try:
        with Image.open(path) as img:
            n_frames = int(getattr(img, "n_frames", 1))
            is_anim = bool(getattr(img, "is_animated", False)) or n_frames > 1
            fmt = str(img.format or path.suffix.lstrip(".") or "image").lower()
            width, height = img.size

            if not is_anim:
                return MediaProbe(
                    path=path,
                    kind="image",
                    format_name=fmt,
                    width=width,
                    height=height,
                    duration_s=None,
                    total_frames=1,
                    fps=None,
                )

            # Estimate duration without decoding hundreds of frames upfront:
            # exact sum for small animations, frame-0 estimate when larger.
            duration_s: float | None = None
            if n_frames <= 32:
                total_ms = 0.0
                valid_delays = 0
                try:
                    for idx in range(n_frames):
                        img.seek(idx)
                        delay = img.info.get("duration")
                        if isinstance(delay, (int, float)) and delay > 0:
                            total_ms += float(delay)
                            valid_delays += 1
                    if valid_delays > 0:
                        duration_s = total_ms / 1000.0
                except (EOFError, OSError):
                    pass
            else:
                delay0 = img.info.get("duration")
                if isinstance(delay0, (int, float)) and delay0 > 0:
                    duration_s = (float(delay0) * n_frames) / 1000.0

            fps = (n_frames / duration_s) if (duration_s and duration_s > 0) else None

            return MediaProbe(
                path=path,
                kind="animated_image",
                format_name=fmt,
                width=width,
                height=height,
                duration_s=duration_s,
                total_frames=n_frames,
                fps=fps,
            )
    except (PermissionError, Image.DecompressionBombError):
        raise
    except (UnidentifiedImageError, OSError):
        return None


def _probe_video_pyav(path: Path) -> MediaProbe:
    """Inspect a video container using PyAV without decoding frames."""
    av = _import_av()

    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError(f"No video stream found in '{path}'.")

        stream = container.streams.video[0]
        width = int(stream.width or 0)
        height = int(stream.height or 0)

        duration_s: float | None = None
        if stream.duration is not None and stream.time_base is not None:
            dur = float(stream.duration * stream.time_base)
            if dur > 0:
                duration_s = dur
        if duration_s is None and container.duration is not None:
            dur = float(container.duration / av.time_base)
            if dur > 0:
                duration_s = dur

        total_frames = int(stream.frames) if stream.frames and stream.frames > 0 else None

        rate = stream.average_rate or stream.guessed_rate
        fps = float(rate) if rate and float(rate) > 0 else None

        rot = 0
        raw_rot = getattr(stream, "rotation", None)
        if raw_rot is None:
            raw_rot = stream.metadata.get("rotate") if hasattr(stream, "metadata") else None
        if raw_rot is not None:
            try:
                rot = round(float(raw_rot)) % 360
            except (TypeError, ValueError):
                rot = 0

        codec_name = str(stream.codec_context.name) if stream.codec_context else None
        fmt_name = str(container.format.name) if container.format else path.suffix.lstrip(".")

        return MediaProbe(
            path=path,
            kind="video",
            format_name=fmt_name,
            width=width,
            height=height,
            duration_s=duration_s,
            total_frames=total_frames,
            fps=fps,
            rotation=rot,
            codec=codec_name,
        )


def probe_media(path: str | Path) -> MediaProbe:
    """Inspect any image, animated image, or video file and return container metadata."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Media file not found: '{p}'")

    pil_probe = _probe_pillow_image(p)
    if pil_probe is not None:
        return pil_probe

    return _probe_video_pyav(p)


def _apply_rotation(img: Image.Image, degrees_ccw: float | None) -> Image.Image:
    """Apply PyAV counter-clockwise display rotation to a PIL Image."""
    if not degrees_ccw:
        return img

    angle = round(float(degrees_ccw)) % 360
    if angle == 0:
        return img
    if angle == 90:
        return img.transpose(Image.Transpose.ROTATE_90)
    if angle == 180:
        return img.transpose(Image.Transpose.ROTATE_180)
    if angle == 270:
        return img.transpose(Image.Transpose.ROTATE_270)
    return img.rotate(angle, expand=True)


def _av_frame_to_pil(frame: Any) -> Image.Image:
    """Convert a PyAV VideoFrame to an upright RGB PIL Image."""
    img = frame.to_image()
    if img.mode != "RGB":
        img = img.convert("RGB")
    rot = getattr(frame, "rotation", 0)
    return _apply_rotation(img, rot)


def decode_image_ffmpeg_fallback(path: str | Path) -> Image.Image:
    """
    Decode a single static image via PyAV/FFmpeg when Pillow fails to identify it.
    Preserves alpha mode (e.g. RGBA) so downstream model preprocessors composite cleanly.
    """
    av = _import_av()
    p = Path(path)
    with av.open(str(p)) as container:
        if not container.streams.video:
            raise ValueError(f"No video/image stream found in '{p}'.")
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            fmt_name = str(getattr(getattr(frame, "format", None), "name", "") or "").lower()
            if fmt_name in _ALPHA_PIXEL_FORMATS or fmt_name.startswith("yuva"):
                img = Image.fromarray(frame.to_ndarray(format="rgba"), mode="RGBA")
            else:
                img = frame.to_image()
            rot = getattr(frame, "rotation", 0)
            return _apply_rotation(img, rot)
    raise RuntimeError(f"FFmpeg decoded 0 frames from '{p}'.")


# endregion


# region Extraction Backends


def _extract_pillow_frames(probe: MediaProbe, plan: FramePlan) -> Iterator[ExtractedFrame]:
    """Extract target frames from a static or animated image using Pillow."""
    _ensure_pillow_plugins()
    with Image.open(probe.path) as img:
        if probe.kind == "image" or plan.target_count <= 1:
            upright = ImageOps.exif_transpose(img)
            if upright.mode != "RGB":
                upright = upright.convert("RGB")
            yield ExtractedFrame(index=0, source_index=0, timestamp_s=0.0, image=upright)
            return

        indices = plan.indices or (0,)
        target_set = set(indices)
        max_idx = max(indices)

        out_idx = 0
        elapsed_ms = 0.0

        for frame_idx in range(max_idx + 1):
            try:
                img.seek(frame_idx)
            except EOFError:
                logger.warning(
                    "Animated image '%s' ended early at frame %d (expected up to %d).",
                    probe.path.name,
                    frame_idx,
                    max_idx,
                )
                break

            if frame_idx in target_set:
                rgb_copy = img.convert("RGB")
                yield ExtractedFrame(
                    index=out_idx,
                    source_index=frame_idx,
                    timestamp_s=elapsed_ms / 1000.0 if elapsed_ms > 0 else (0.0 if frame_idx == 0 else None),
                    image=rgb_copy,
                )
                out_idx += 1

            delay = img.info.get("duration")
            if isinstance(delay, (int, float)) and delay > 0:
                elapsed_ms += float(delay)


def _should_use_seek_strategy(probe: MediaProbe, plan: FramePlan) -> bool:
    """Choose keyframe seeking only when targets are sparse enough over a non-trivial duration."""
    if not plan.times_s or probe.duration_s is None:
        return False
    if probe.duration_s <= _SEEK_MIN_DURATION_S or len(plan.times_s) <= 1:
        return False
    avg_interval = probe.duration_s / len(plan.times_s)
    return avg_interval >= _SEEK_MIN_INTERVAL_S


def _extract_video_sequential(
    probe: MediaProbe,
    plan: FramePlan,
    *,
    start_out_idx: int = 0,
) -> Iterator[ExtractedFrame]:
    """Decode video in a single sequential pass, picking frames matching target timestamps or indices."""
    av = _import_av()

    with av.open(str(probe.path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"

        start_s: float | None = (
            float(stream.start_time * stream.time_base)
            if (stream.start_time is not None and stream.time_base is not None)
            else None
        )

        use_times = bool(plan.times_s)
        targets = plan.times_s if use_times else plan.indices
        if not targets:
            targets = (0.0,) if use_times else (0,)

        target_pos = 0
        out_idx = start_out_idx
        logged_rotation = False

        for raw_idx, frame in enumerate(container.decode(stream)):
            if not logged_rotation:
                rot = getattr(frame, "rotation", 0)
                if rot:
                    logger.debug("Applying %s° CCW rotation to frames from '%s'", rot, probe.path.name)
                logged_rotation = True

            if use_times:
                f_time = frame.time
                if f_time is None:
                    # Fallback if PTS missing: estimate from FPS
                    f_time = raw_idx / (probe.fps or 24.0)
                    rel_t = f_time
                else:
                    if start_s is None:
                        start_s = f_time if f_time > 0.5 else 0.0
                    rel_t = f_time - start_s

                if rel_t + 1e-4 >= targets[target_pos]:
                    img = _av_frame_to_pil(frame)
                    yield ExtractedFrame(
                        index=out_idx,
                        source_index=raw_idx,
                        timestamp_s=round(rel_t, 4),
                        image=img,
                    )
                    out_idx += 1
                    # Advance past any targets covered by this frame (avoids duplicate images)
                    while target_pos < len(targets) and rel_t + 1e-4 >= targets[target_pos]:
                        target_pos += 1
                    if target_pos >= len(targets):
                        break
            else:
                if raw_idx == targets[target_pos]:
                    img = _av_frame_to_pil(frame)
                    yield ExtractedFrame(
                        index=out_idx,
                        source_index=raw_idx,
                        timestamp_s=round(frame.time - (start_s or 0.0), 4) if frame.time is not None else None,
                        image=img,
                    )
                    out_idx += 1
                    target_pos += 1
                    if target_pos >= len(targets):
                        break

        yielded_here = out_idx - start_out_idx
        if yielded_here < len(targets):
            logger.debug(
                "Video '%s' ended after yielding %d/%d planned frames (sequential).",
                probe.path.name,
                yielded_here,
                len(targets),
            )


def _extract_video_seek(probe: MediaProbe, plan: FramePlan) -> Iterator[ExtractedFrame]:
    """
    Extract target timestamps using backward keyframe seeks, keeping a forward-decode cursor
    when consecutive targets fall within `_FORWARD_CURSOR_MAX_GAP_S` to avoid re-decoding the same GOP.
    """
    av = _import_av()

    with av.open(str(probe.path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"

        if stream.time_base is None:
            yield from _extract_video_sequential(probe, plan)
            return

        start_s = float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0
        time_base = stream.time_base
        out_idx = 0
        logged_rotation = False

        decode_iter: Iterator[Any] | None = None
        curr_rel_t: float | None = None
        last_yielded_img: Image.Image | None = None
        last_yielded_t: float | None = None

        for target_idx, target_t in enumerate(plan.times_s):
            # If the previously decoded frame already covers this target (e.g. close keyframe/uniform pair)
            if curr_rel_t is not None and curr_rel_t + 1e-3 >= target_t and last_yielded_img is not None:
                yield ExtractedFrame(
                    index=out_idx,
                    source_index=None,
                    timestamp_s=last_yielded_t,
                    image=last_yielded_img.copy(),
                )
                out_idx += 1
                continue

            # Continue decoding forward when the next target is close ahead; otherwise jump via seek
            need_seek = decode_iter is None or curr_rel_t is None or (target_t - curr_rel_t) > _FORWARD_CURSOR_MAX_GAP_S
            if need_seek:
                seek_pts = round((target_t + start_s) / time_base)
                try:
                    container.seek(seek_pts, backward=True, stream=stream)
                except av.FFmpegError as exc:
                    logger.warning(
                        "Seek failed at %.2fs in '%s' (%s); falling back to sequential for remaining %d target(s).",
                        target_t,
                        probe.path.name,
                        exc,
                        len(plan.times_s) - target_idx,
                    )
                    remaining_plan = dataclasses.replace(plan, times_s=plan.times_s[target_idx:])
                    yield from _extract_video_sequential(probe, remaining_plan, start_out_idx=out_idx)
                    return

                decode_iter = container.decode(stream)
                curr_rel_t = None

            found = False
            unlabeled_steps = 0
            assert decode_iter is not None
            for frame in decode_iter:
                if not logged_rotation:
                    rot = getattr(frame, "rotation", 0)
                    if rot:
                        logger.debug("Applying %s° CCW rotation to frames from '%s'", rot, probe.path.name)
                    logged_rotation = True

                f_time = frame.time
                rel_t = (f_time - start_s) if f_time is not None else None
                if rel_t is None:
                    unlabeled_steps += 1
                else:
                    curr_rel_t = rel_t
                    unlabeled_steps = 0

                # Accept once timestamp reaches target (or safety cap if PTS broken)
                if rel_t is None and unlabeled_steps < 600:
                    continue
                if rel_t is not None and rel_t + 1e-3 < target_t:
                    continue

                img = _av_frame_to_pil(frame)
                ts_val = round(rel_t, 4) if rel_t is not None else round(target_t, 4)
                last_yielded_img = img
                last_yielded_t = ts_val
                yield ExtractedFrame(
                    index=out_idx,
                    source_index=None,
                    timestamp_s=ts_val,
                    image=img,
                )
                out_idx += 1
                found = True
                break

            if not found:
                logger.debug("Seek to %.2fs in '%s' reached EOF without a frame.", target_t, probe.path.name)
                decode_iter = None


# endregion


# region Keyframe Scanning & Unified Planning


def _is_intra_only_stream(av_mod: Any, stream: Any) -> bool:
    """Return True if the video stream uses an intra-only codec where every frame is a keyframe."""
    codec_ctx = getattr(stream, "codec_context", None)
    codec = getattr(codec_ctx, "codec", None)
    props = getattr(codec, "properties", 0)
    props_enum = getattr(getattr(av_mod, "codec", None), "Properties", None)
    if props_enum is not None and hasattr(props_enum, "intra_only"):
        try:
            if int(props) & int(props_enum.intra_only):
                return True
        except (TypeError, ValueError):
            pass

    codec_name = str(getattr(codec_ctx, "name", "") or "").lower()
    return codec_name in _KNOWN_INTRA_ONLY_CODECS


def _scan_keyframe_times(probe: MediaProbe, *, max_keyframes: int = 32) -> tuple[float, ...]:
    """
    Scan compressed video packet headers (zero pixel decoding) to collect keyframe timestamps.

    Guards:
      - Skips intra-only codecs (every frame is a keyframe).
      - Skips streams with >= 32 packets where >= 90% are flagged as keyframes.
      - Skips streams missing packet PTS/time_base (unindexed raw streams).
      - Evenly thins keyframes to `max_keyframes` when exceeded.
    """
    if probe.kind != "video" or max_keyframes < 1:
        return ()

    av = _import_av()
    raw_kf_times: list[float] = []
    total_packets = 0
    missing_pts_keyframes = 0

    try:
        with av.open(str(probe.path)) as container:
            if not container.streams.video:
                return ()
            stream = container.streams.video[0]
            time_base = stream.time_base
            if time_base is None:
                logger.warning(
                    "Skipping keyframe extraction for '%s': missing stream time_base.",
                    probe.path.name,
                )
                return ()

            if _is_intra_only_stream(av, stream):
                codec_name = getattr(getattr(stream, "codec_context", None), "name", "unknown")
                logger.debug(
                    "Skipping keyframe extraction for '%s': codec '%s' is intra-only.",
                    probe.path.name,
                    codec_name,
                )
                return ()

            start_s: float | None = float(stream.start_time * time_base) if stream.start_time is not None else None

            for packet in container.demux(stream):
                if packet.size == 0 or (packet.pts is None and packet.dts is None):
                    continue
                total_packets += 1

                if packet.pts is not None and start_s is None:
                    first_t = float(packet.pts * time_base)
                    start_s = first_t if first_t > 0.5 else 0.0

                if not packet.is_keyframe:
                    continue

                if packet.pts is None:
                    missing_pts_keyframes += 1
                    continue

                rel_t = float(packet.pts * time_base) - (start_s or 0.0)
                if rel_t >= -0.5:
                    raw_kf_times.append(max(0.0, rel_t))
    except av.FFmpegError as exc:
        logger.warning(
            "Keyframe packet scan failed for '%s' (%s); falling back to uniform sampling only.",
            probe.path.name,
            exc,
        )
        return ()

    if missing_pts_keyframes > 0 and not raw_kf_times:
        logger.warning(
            "Skipping keyframe extraction for '%s': stream lacks packet PTS timestamps; using uniform sampling only.",
            probe.path.name,
        )
        return ()

    if total_packets >= 32 and (len(raw_kf_times) / total_packets) >= 0.90:
        logger.warning(
            "Skipping keyframe extraction for '%s': %d/%d packets flagged as keyframes (intra-only/broken muxer).",
            probe.path.name,
            len(raw_kf_times),
            total_packets,
        )
        return ()

    if not raw_kf_times:
        logger.debug("No keyframes flagged in '%s'; using uniform sampling only.", probe.path.name)
        return ()

    raw_kf_times.sort()
    chosen_indices = select_even_indices(len(raw_kf_times), max_keyframes)
    logger.debug(
        "Keyframe scan for '%s': found %d keyframe(s) across %d packet(s); selected %d (max=%d).",
        probe.path.name,
        len(raw_kf_times),
        total_packets,
        len(chosen_indices),
        max_keyframes,
    )
    return tuple(raw_kf_times[idx] for idx in chosen_indices)


def build_video_plan(
    probe: MediaProbe,
    config: FramePlanConfig | None = None,
    *,
    extract_keyframes: bool = False,
    max_keyframes: int = 32,
) -> FramePlan:
    """
    Build the uniform FramePlan for `probe`, optionally merging thinned keyframe timestamps
    for video containers.
    """
    base_plan = plan_frames(probe.duration_s, probe.total_frames, config=config)
    if not extract_keyframes or probe.kind != "video" or not base_plan.times_s:
        return base_plan

    kf_times = _scan_keyframe_times(probe, max_keyframes=max_keyframes)
    if not kf_times:
        return base_plan

    merged_times = tuple(sorted([*base_plan.times_s, *kf_times]))
    return dataclasses.replace(
        base_plan,
        target_count=len(merged_times),
        times_s=merged_times,
        keyframe_count=len(kf_times),
    )


# endregion


# region Public Extraction API


def select_strategy(probe: MediaProbe, plan: FramePlan) -> ExtractionStrategy:
    """Determine which extraction strategy will be used for a probed media file."""
    if probe.kind == "image":
        return "static"
    if probe.kind == "animated_image":
        return "pillow_animated"
    if _should_use_seek_strategy(probe, plan):
        return "pyav_seek"
    return "pyav_sequential"


def iter_extract_frames(
    path: str | Path,
    config: FramePlanConfig | None = None,
    *,
    probe: MediaProbe | None = None,
    plan: FramePlan | None = None,
    strategy: ExtractionStrategy | None = None,
    extract_keyframes: bool = False,
    max_keyframes: int = 32,
    deduplicate: bool = False,
    dedup_threshold: float = 0.04,
    dedup_size: int = 64,
    dedup_stats: dict[str, int] | None = None,
) -> Iterator[ExtractedFrame]:
    """
    Stream upright RGB PIL images from any static image, animated image, or video.
    Raises RuntimeError if no frames could be decoded from the file.
    """
    active_probe = probe or probe_media(path)
    active_plan = plan or build_video_plan(
        active_probe,
        config=config,
        extract_keyframes=extract_keyframes,
        max_keyframes=max_keyframes,
    )
    active_strategy = strategy or select_strategy(active_probe, active_plan)

    t_ext0 = time.perf_counter()
    dur_str = f"{active_probe.duration_s:.2f}s" if active_probe.duration_s is not None else "?"
    fps_str = f"{active_probe.fps:.2f}" if active_probe.fps is not None else "?"
    logger.debug(
        "Extracting '%s' | kind=%s | res=%dx%d | codec=%s | dur=%s | fps=%s | mode=%s | planned=%d (keyframes=%d) | strategy=%s | dedup=%s",
        active_probe.path.name,
        active_probe.kind,
        active_probe.width,
        active_probe.height,
        active_probe.codec or active_probe.format_name,
        dur_str,
        fps_str,
        active_plan.mode,
        active_plan.target_count,
        active_plan.keyframe_count,
        active_strategy,
        f"on(t={dedup_threshold},s={dedup_size})" if deduplicate else "off",
    )

    if active_strategy in ("static", "pillow_animated"):
        gen = _extract_pillow_frames(active_probe, active_plan)
    elif active_strategy == "pyav_seek":
        gen = _extract_video_seek(active_probe, active_plan)
    else:
        gen = _extract_video_sequential(active_probe, active_plan)

    deduper = None
    if deduplicate and active_strategy != "static" and active_plan.target_count > 1:
        from hyvis.video.dedup import FrameDeduplicator

        deduper = FrameDeduplicator(threshold=dedup_threshold, size=dedup_size)

    raw_decoded = 0
    yielded_count = 0
    skipped_dups = 0
    for item in gen:
        raw_decoded += 1
        if deduper is not None and not deduper.check_and_keep(item.image):
            skipped_dups += 1
            continue
        item.index = yielded_count
        yielded_count += 1
        yield item

    if raw_decoded == 0:
        raise RuntimeError(f"Decoded 0 frames from media file '{active_probe.path}'.")

    if dedup_stats is not None:
        dedup_stats["skipped"] = skipped_dups

    dup_note = f" ({skipped_dups} duplicate(s) skipped)" if skipped_dups else ""
    logger.debug(
        "Finished extracting '%s': %d unique frame(s)%s in %.1f ms",
        active_probe.path.name,
        yielded_count,
        dup_note,
        (time.perf_counter() - t_ext0) * 1000.0,
    )


def extract_frames(
    path: str | Path,
    config: FramePlanConfig | None = None,
    *,
    strategy: ExtractionStrategy | None = None,
    extract_keyframes: bool = False,
    max_keyframes: int = 32,
    deduplicate: bool = False,
    dedup_threshold: float = 0.04,
    dedup_size: int = 64,
) -> ExtractionResult:
    """
    Probe, plan, and extract all target frames into memory with timing telemetry.
    Useful for standalone inspection, debugging, and unit tests.
    """
    t0 = time.perf_counter()
    probe = probe_media(path)
    plan = build_video_plan(
        probe,
        config=config,
        extract_keyframes=extract_keyframes,
        max_keyframes=max_keyframes,
    )
    active_strategy = strategy or select_strategy(probe, plan)
    dedup_stats: dict[str, int] = {"skipped": 0}
    frames = list(
        iter_extract_frames(
            path,
            config=config,
            probe=probe,
            plan=plan,
            strategy=active_strategy,
            extract_keyframes=extract_keyframes,
            max_keyframes=max_keyframes,
            deduplicate=deduplicate,
            dedup_threshold=dedup_threshold,
            dedup_size=dedup_size,
            dedup_stats=dedup_stats,
        )
    )
    elapsed = time.perf_counter() - t0

    return ExtractionResult(
        probe=probe,
        plan=plan,
        frames=frames,
        elapsed_s=elapsed,
        strategy=active_strategy,
        duplicates_skipped=dedup_stats["skipped"],
    )


# endregion
