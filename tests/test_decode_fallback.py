"""Tests for static image FFmpeg fallback decoding and per-file decode error isolation."""

from __future__ import annotations

import asyncio
import io
import struct
from pathlib import Path
from typing import Any, Self

import numpy as np
import pytest
import vibe
from PIL import Image, UnidentifiedImageError
from vibe.image_loading import load_image_if_path
from vibe.metadata import LabelCatalog, LabelInfo
from vibe.results import InferenceErrorItem, InferenceResult, InferenceResultItem, TagResult

from hyvis.config import AppConfig
from hyvis.db import CacheDatabase, Database
from hyvis.hydrus import FileInfo
from hyvis.inference import infer_files
from hyvis.progress import Progress
from hyvis.video.extractor import decode_image_ffmpeg_fallback


def _make_bad_phys_crc_png(path: Path) -> None:
    """Create a valid RGBA PNG whose pHYs metadata chunk has a corrupted CRC (reproduces UnidentifiedImageError)."""
    buf = io.BytesIO()
    Image.new("RGBA", (16, 16), (220, 40, 80, 128)).save(buf, format="PNG")
    raw = bytearray(buf.getvalue())

    # Inject a pHYs chunk with a deliberately wrong CRC right after IHDR (8 + 25 = 33 bytes)
    phys_payload = struct.pack(">IIB", 2834, 2834, 1)
    bad_crc = struct.pack(">I", 0xDEADBEEF)
    bad_phys_chunk = struct.pack(">I", len(phys_payload)) + b"pHYs" + phys_payload + bad_crc
    patched = bytes(raw[:33]) + bad_phys_chunk + bytes(raw[33:])
    path.write_bytes(patched)


def _make_truncated_png(path: Path) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 200, 30)).save(buf, format="PNG")
    data = buf.getvalue()
    # Cut off the tail including IEND and part of IDAT
    path.write_bytes(data[: max(40, len(data) // 2)])


def test_ffmpeg_fallback_decodes_bad_crc_png_preserving_rgba(tmp_path: Path) -> None:
    pytest.importorskip("av")
    bad_png = tmp_path / "bad_crc.png"
    _make_bad_phys_crc_png(bad_png)

    with pytest.raises(UnidentifiedImageError), Image.open(bad_png) as im:
        im.load()

    recovered = decode_image_ffmpeg_fallback(bad_png)
    assert recovered.size == (16, 16)
    assert recovered.mode == "RGBA"
    assert recovered.getpixel((8, 8)) == (220, 40, 80, 128)


def test_infer_files_fallback_and_skips_broken_images(tmp_path: Path, monkeypatch: Any) -> None:
    pytest.importorskip("av")

    good_png = tmp_path / "good.png"
    bad_crc_png = tmp_path / "bad_crc.png"
    trunc_png = tmp_path / "truncated.png"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(good_png)
    _make_bad_phys_crc_png(bad_crc_png)
    _make_truncated_png(trunc_png)

    catalog = LabelCatalog(
        labels=(LabelInfo(index=0, name="1girl", category="general"),),
        categories=("general",),
    )

    class _FallbackTestSession:
        model_id = "test-model"
        backend = vibe.Backend.PYTORCH
        variant = ""
        capabilities = ("LabelCatalogProvider",)
        tagger = vibe.TaggerView(catalog=catalog, thresholds=None, recommendation=None)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def execution_info(self) -> dict[str, Any]:
            return {"runtime": {"device": "cpu", "precision": {}}}

        def is_cancellation_requested(self) -> bool:
            return False

        async def infer_async(
            self,
            images: dict[str, str],
            *,
            batch_size: int = 1,
            on_item_error: str = "raise",
            image_fallback_loader: Any = None,
            **_: Any,
        ):
            del batch_size
            items: list[InferenceResultItem] = []
            errors: list[InferenceErrorItem] = []

            for idx, (ref, path_str) in enumerate(images.items()):
                try:
                    loaded = load_image_if_path(
                        path_str,
                        index=idx,
                        error_cls=vibe.SessionError,
                        fallback_loader=image_fallback_loader,
                    )
                    assert isinstance(loaded, Image.Image)
                    items.append(
                        InferenceResultItem(
                            index=idx,
                            input_ref=ref,
                            result=TagResult.from_arrays(
                                tag_names=catalog.names,
                                scores=np.array([0.88], dtype=np.float32),
                                category_indices={"general": (0,)},
                            ),
                        )
                    )
                except Exception as exc:
                    if on_item_error != "record":
                        raise
                    cause = exc.__cause__ or exc
                    errors.append(
                        InferenceErrorItem(
                            index=idx,
                            input_ref=ref,
                            error_type=type(cause).__name__,
                            message=str(exc),
                            exception=exc,
                        )
                    )

            yield InferenceResult(total_inputs=len(images), items=items, errors=errors)

    monkeypatch.setattr(vibe, "load", lambda *_, **__: _FallbackTestSession())

    def _run_with_fallback(enabled: bool, db_name: str):
        cfg = AppConfig.model_validate(
            {
                "hydrus": {
                    "api_url": "http://127.0.0.1:45869",
                    "api_key": "k",
                    "tag_queries": [{"tags": ["a"]}],
                    "output_tag_services": {"keys": ["svc_1"]},
                },
                "inference": {"models": [{"model_id": "test-model"}]},
                "output_filter": {"default_threshold": 0.4},
                "hyvis": {"ffmpeg_decode_fallback": enabled},
            }
        )
        files = [
            FileInfo(file_hash="a" * 64, mime="image/png", size=100, local_path=str(good_png), num_frames=1),
            FileInfo(file_hash="b" * 64, mime="image/png", size=100, local_path=str(bad_crc_png), num_frames=1),
            FileInfo(file_hash="c" * 64, mime="image/png", size=100, local_path=str(trunc_png), num_frames=1),
        ]
        with Database(tmp_path / f"{db_name}.db") as db, CacheDatabase(tmp_path / f"{db_name}_cache.db") as cdb:
            stats = asyncio.run(
                infer_files(
                    cfg.inference.models[0],
                    files,
                    config=cfg,
                    db=db,
                    cache_db=cdb,
                    progress=Progress(total=len(files)),
                    force=False,
                )
            )
            rows = {
                r[0]: r[1:]
                for r in db.conn.execute(
                    "SELECT file_hash, status, decode_method, last_error FROM known_files"
                ).fetchall()
            }
        return stats, rows

    # 1. Fallback enabled: bad_crc.png is rescued; truncated.png is skipped cleanly without aborting
    stats_on, rows_on = _run_with_fallback(True, "fb_on")
    assert stats_on.aborted_early is False
    assert stats_on.ok == 2
    assert stats_on.decode_fallback == 1
    assert stats_on.errors == 1
    assert len(stats_on.failed_files) == 1
    assert stats_on.failed_files[0][0] == "c" * 64

    assert rows_on["a" * 64] == ("active", "pillow", None)
    assert rows_on["b" * 64] == ("active", "ffmpeg_fallback", None)
    assert rows_on["c" * 64][0] == "error"
    assert rows_on["c" * 64][2] is not None

    # 2. Fallback disabled: bad_crc.png and truncated.png are both skipped as errors
    stats_off, rows_off = _run_with_fallback(False, "fb_off")
    assert stats_off.aborted_early is False
    assert stats_off.ok == 1
    assert stats_off.decode_fallback == 0
    assert stats_off.errors == 2
    assert rows_off["b" * 64][0] == "error"
