#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["Pillow>=10", "numpy>=1.24"]
# ///
"""Create a diagonal theme showcase from two or more matching screenshots.

Examples:
    uv run theme_showcase.py dark.png light.png -o showcase.png
    uv run theme_showcase.py dark.png light.png -o showcase.png --angle 28 --feather 90
    uv run theme_showcase.py dark.png light.png blue.png -o showcase.png --angle -20 --feather 50
    uv run theme_showcase.py screenshot.png --trim-only

Inputs are ordered from the low-projection side to the high-projection side.
At angle 0, the split is vertical: the first image is on the left and the last
image is on the right. Positive angles make the split run from upper-right to
lower-left, like the supplied example. Feather is the full transition width
in pixels, measured perpendicular to the split.

RGBA pixels are blended using normalized, premultiplied-alpha weights. This
is interpolation, not layer-over-layer compositing, so matching translucent
shadows retain their original opacity instead of becoming darker/stronger.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Make a diagonal, feathered theme showcase from 2+ images."
    )
    parser.add_argument("images", nargs="+", type=Path, help="Input images, in split order")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output path for the composed showcase (default: theme-showcase.png).",
    )
    parser.add_argument(
        "--angle",
        type=float,
        default=22.0,
        help=(
            "Split angle in degrees. 0 = vertical; positive angles "
            "make the seam run upper-right to lower-left."
        ),
    )
    parser.add_argument(
        "--feather",
        type=float,
        default=4.0,
        help=(
            "Full feather width in pixels, measured perpendicular to the seam"
        ),
    )
    parser.add_argument(
        "--trim-transparent",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Crop fully transparent borders from the composed result (default: enabled).",
    )
    parser.add_argument(
        "--trim-only",
        action="store_true",
        help=(
            "Only crop fully transparent borders from each input, saving beside it with "
            "a _trimmed suffix."
        ),
    )
    return parser.parse_args()


def load_images(paths: list[Path]) -> list[Image.Image]:
    images: list[Image.Image] = []
    for path in paths:
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert("RGBA")
        except Exception as exc:
            raise ValueError(f"Could not open '{path}': {exc}") from exc
        images.append(image)

    expected_size = images[0].size
    mismatches = [
        f"{path}: {image.size[0]}x{image.size[1]}"
        for path, image in zip(paths, images)
        if image.size != expected_size
    ]
    if mismatches:
        details = ", ".join([f"first image: {expected_size[0]}x{expected_size[1]}", *mismatches])
        raise ValueError(
            "All input images must have identical dimensions so the window edges and shadows "
            f"stay aligned ({details})."
        )
    return images


def make_weights(
    width: int,
    height: int,
    image_count: int,
    angle_degrees: float,
    feather: float,
) -> np.ndarray:
    """Return normalized per-image weights with non-overlapping feather zones."""
    if not math.isfinite(angle_degrees):
        raise ValueError("--angle must be a finite number.")
    if not math.isfinite(feather) or feather < 0:
        raise ValueError("--feather must be a finite number >= 0.")

    angle = math.radians(angle_degrees)
    normal_x = math.cos(angle)
    normal_y = math.sin(angle)

    # Project each pixel onto the direction perpendicular to the split line.
    x = np.arange(width, dtype=np.float32)[None, :]
    y = np.arange(height, dtype=np.float32)[:, None]
    projection = x * normal_x + y * normal_y

    corners = (
        0.0,
        (width - 1) * normal_x,
        (height - 1) * normal_y,
        (width - 1) * normal_x + (height - 1) * normal_y,
    )
    low = min(corners)
    high = max(corners)
    band_width = (high - low) / image_count if image_count else 0.0

    if feather > band_width:
        raise ValueError(
            f"Feather ({feather:g}px) is wider than each image's diagonal band "
            f"({band_width:.1f}px). Reduce --feather or use fewer images."
        )

    weights = np.zeros((image_count, height, width), dtype=np.float32)

    if feather == 0:
        indices = np.floor((projection - low) / band_width).astype(np.int32)
        np.clip(indices, 0, image_count - 1, out=indices)
        for i in range(image_count):
            weights[i] = indices == i
        return weights

    half_feather = feather / 2.0

    # Solid parts of each band.
    for i in range(image_count):
        start = low + i * band_width
        end = low + (i + 1) * band_width
        core_start = start if i == 0 else start + half_feather
        core_end = end if i == image_count - 1 else end - half_feather
        mask = (projection >= core_start) & (projection < core_end)
        if i == image_count - 1:
            mask |= projection == high
        weights[i, mask] = 1.0

    # Smoothly cross-fade only the two neighboring images at each seam.
    for seam in range(1, image_count):
        boundary = low + seam * band_width
        start = boundary - half_feather
        t = np.clip((projection - start) / feather, 0.0, 1.0)
        mask = (projection >= start) & (projection <= start + feather)
        t = t * t * (3.0 - 2.0 * t)  # smoothstep
        weights[seam - 1, mask] = (1.0 - t[mask]).astype(np.float32)
        weights[seam, mask] = t[mask].astype(np.float32)

    # Guard against tiny floating-point gaps at boundaries.
    total = weights.sum(axis=0)
    np.divide(weights, total[None, :, :], out=weights, where=total[None, :, :] > 0)
    return weights


def compose(images: list[Image.Image], angle: float, feather: float) -> Image.Image:
    width, height = images[0].size
    weights = make_weights(width, height, len(images), angle, feather)

    # Work in premultiplied-alpha space. Weighted averaging keeps alpha bounded
    # and prevents semi-transparent shadows from accumulating at the seams.
    premultiplied_rgb = np.zeros((height, width, 3), dtype=np.float32)
    output_alpha = np.zeros((height, width, 1), dtype=np.float32)

    for i, image in enumerate(images):
        rgba = np.asarray(image, dtype=np.float32) / 255.0
        alpha = rgba[..., 3:4]
        weight = weights[i, ..., None]
        premultiplied_rgb += weight * rgba[..., :3] * alpha
        output_alpha += weight * alpha

    output_rgb = np.zeros_like(premultiplied_rgb)
    np.divide(
        premultiplied_rgb,
        output_alpha,
        out=output_rgb,
        where=output_alpha > 1e-8,
    )
    output = np.concatenate((output_rgb, output_alpha), axis=2)
    output = np.clip(np.round(output * 255.0), 0, 255).astype(np.uint8)
    return Image.fromarray(output, mode="RGBA")


def trim_transparent(image: Image.Image) -> Image.Image:
    """Crop fully transparent borders, leaving fully transparent images unchanged."""
    bbox = image.convert("RGBA").getchannel("A").getbbox()
    return image.crop(bbox) if bbox is not None else image


def main() -> int:
    args = parse_args()
    if args.trim_only and args.output is not None:
        print("error: --output cannot be used with --trim-only", file=sys.stderr)
        return 2
    if not args.trim_only and len(args.images) < 2:
        print("error: provide at least two input images", file=sys.stderr)
        return 2

    input_paths = [path.expanduser().resolve() for path in args.images]
    try:
        if args.trim_only:
            output_paths = [
                path.with_name(f"{path.stem}_trimmed{path.suffix}") for path in input_paths
            ]
            if len(set(output_paths)) != len(output_paths):
                raise ValueError("--trim-only inputs must produce unique output paths.")
            if set(output_paths) & set(input_paths):
                raise ValueError("--trim-only output paths must not overwrite input images.")

            for input_path, output_path in zip(input_paths, output_paths):
                with Image.open(input_path) as source:
                    result = trim_transparent(source.copy())
                output_path.parent.mkdir(parents=True, exist_ok=True)
                result.save(output_path)
                print(f"Saved {output_path} ({result.width}x{result.height})")
        else:
            output_path = (args.output or Path("theme-showcase.png")).expanduser().resolve()
            if output_path in input_paths:
                print("error: output path must not be one of the input images", file=sys.stderr)
                return 2
            images = load_images(input_paths)
            result = compose(images, args.angle, args.feather)
            if args.trim_transparent:
                result = trim_transparent(result)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if output_path.suffix.lower() in {".jpg", ".jpeg"}:
                # JPEG cannot store alpha; flatten transparencies onto black.
                background = Image.new("RGBA", result.size, (0, 0, 0, 255))
                result = Image.alpha_composite(background, result).convert("RGB")
            result.save(output_path)
            print(f"Saved {output_path} ({result.width}x{result.height})")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
