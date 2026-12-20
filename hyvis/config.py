"""
config.py Configuration models and TOML loading via Pydantic V2.
"""

from __future__ import annotations

import difflib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

# region Schema Metadata Definition

FieldSource = Literal["hydrus:tag_services", "vibe:models"]
FieldPicker = Literal["file", "directory"]
NoteTone = Literal["secondary", "muted", "warning", "info"]
ThresholdAdjustMode = Literal["headroom", "additive", "multiplier"]

_VALID_NOTE_TONES: frozenset[str] = frozenset({"secondary", "muted", "warning", "info"})


class FieldMetaKey(StrEnum):
    SOURCE = "source"
    PICKER = "picker"
    LABELS = "labels"
    HINT = "hint"
    NOTE = "note"
    NOTE_TONE = "note_tone"


@dataclass(frozen=True, slots=True)
class FieldUIMeta:
    source: FieldSource | None = None
    picker: FieldPicker | None = None
    labels: dict[str, str] | None = None
    hint: str | None = None
    note: str | None = None
    note_tone: NoteTone = "secondary"

    def to_extra(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        for key in ("source", "picker", "labels", "hint", "note"):
            value = getattr(self, key)
            if value is not None:
                meta[key] = dict(value) if key == "labels" else value
        if self.note is not None and self.note_tone != "secondary":
            meta[FieldMetaKey.NOTE_TONE.value] = self.note_tone
        return meta

    @classmethod
    def from_field_info(cls, field_info: Any, *, field_label: str = "Field") -> FieldUIMeta:
        extra = getattr(field_info, "json_schema_extra", None)
        if not isinstance(extra, Mapping):
            return cls()
        valid_keys = {key.value for key in FieldMetaKey}
        unknown = set(extra) - valid_keys
        if unknown:
            raise ValueError(f"{field_label} has unknown json_schema_extra keys: {sorted(unknown, key=str)}.")
        hint, note = extra.get("hint"), extra.get("note")
        for name, value in (("hint", hint), ("note", note)):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{field_label} '{name}' must be a non-empty string.")
        tone = extra.get("note_tone", "secondary")
        if not isinstance(tone, str) or tone not in _VALID_NOTE_TONES:
            raise ValueError(f"{field_label} 'note_tone' must be one of {sorted(_VALID_NOTE_TONES)}, got {tone!r}.")
        if "note_tone" in extra and note is None:
            raise ValueError(f"{field_label} defines 'note_tone' without a 'note'.")
        labels = extra.get("labels")
        if labels is not None and not isinstance(labels, Mapping):
            raise TypeError(f"{field_label} 'labels' must be a mapping.")
        return cls(
            source=extra.get("source"),
            picker=extra.get("picker"),
            labels=dict(labels) if labels is not None else None,
            hint=hint,
            note=note,
            note_tone=tone,
        )  # type: ignore[arg-type]


FrameCacheFormat = Literal["jpeg", "png", "jxl", "jxl_lossless", "webp", "webp_lossless"]

#: Valid compression effort bounds (min, max) per disk frame cache format (JPEG has no effort knob).
FRAME_CACHE_EFFORT_RANGES: dict[str, tuple[int, int]] = {
    "png": (0, 9),
    "jxl": (1, 9),
    "jxl_lossless": (1, 9),
    "webp": (0, 6),
    "webp_lossless": (0, 6),
}

#: Lossless frame cache formats where `frame_cache_quality` is ignored.
LOSSLESS_CACHE_FORMATS: frozenset[str] = frozenset({"png", "jxl_lossless", "webp_lossless"})


def field_meta(
    *,
    source: FieldSource | None = None,
    picker: FieldPicker | None = None,
    labels: Mapping[str, str] | None = None,
    hint: str | None = None,
    note: str | None = None,
    note_tone: NoteTone = "secondary",
) -> dict[str, Any]:
    """
    Helper returning a typed dict[str, Any] for Field(json_schema_extra=...).

    Provides type-checked discovery of UI sources, pickers, and static Literal display labels
    without triggering TypedDict invariance errors with type checkers.
    """
    return FieldUIMeta(source, picker, dict(labels) if labels is not None else None, hint, note, note_tone).to_extra()


# endregion

# region Constants

# todo: add other from here: https://hydrusnetwork.github.io/hydrus/filetypes.html
#: Static-only image MIME types (never multi-frame)
STATIC_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/bmp",
        "image/x-icon",
        "image/qoi",
    }
)

#: Image MIME types that may contain either 1 frame (static) or >1 frames (animated / multi-page)
ANIMATABLE_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/webp",
        "image/gif",
        "image/apng",
        "image/jxl",
        "image/avif",
        "image/heif",
        "image/heic",
        "image/tiff",
    }
)

#: Explicitly multi-frame animation sequence MIME types
EXPLICIT_ANIMATED_MIMES: frozenset[str] = frozenset(
    {
        "image/avif-sequence",
        "image/heic-sequence",
        "image/heif-sequence",
    }
)

# endregion


def adjust_threshold(threshold: float, mode: ThresholdAdjustMode | str, value: float) -> float:
    """
    Adjust a resolved [0.0, 1.0] threshold for video/animated content.

    Modes:
      - headroom:   k >= 0 -> T + (1 - T) * k;  k < 0 -> T * (1 + k)
      - additive:   T + k
      - multiplier: T * (1 + k)
    """
    t = max(0.0, min(1.0, float(threshold)))
    k = float(value)
    if k == 0.0:
        return t

    if mode == "headroom":
        raw = t + (1.0 - t) * k if k > 0.0 else t * (1.0 + k)
    elif mode == "additive":
        raw = t + k
    elif mode == "multiplier":
        raw = t * (1.0 + k)
    else:
        raise ValueError(f"Unsupported threshold_adjust_mode: {mode!r}")

    return max(0.0, min(1.0, raw))


def is_video_mime(mime: str) -> bool:
    """Return True if a MIME string represents a video container or explicit animation sequence."""
    norm = mime.strip().lower()
    return norm.startswith("video/") or norm in EXPLICIT_ANIMATED_MIMES


def is_supported_mime(mime: str, *, allow_video: bool = False) -> bool:
    """Check if a Hydrus MIME type is eligible under the current video/image settings."""
    norm = mime.strip().lower()
    if norm in STATIC_IMAGE_MIMES or norm in ANIMATABLE_IMAGE_MIMES:
        return True
    if allow_video:
        return is_video_mime(norm)
    return False


def _extract_model_cls(annotation: Any) -> type[BaseModel] | None:
    """Recursively extract a BaseModel subclass from generic containers or unions."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    origin = get_origin(annotation)
    if origin is not None:
        for arg in get_args(annotation):
            res = _extract_model_cls(arg)
            if res is not None:
                return res
    return None


def _get_valid_fields_for_loc(root_cls: type[BaseModel], loc: tuple[Any, ...]) -> list[str]:
    """Traverse the schema model hierarchy along loc[:-1] to extract valid field names."""
    if not loc:
        return list(root_cls.model_fields.keys())

    current: type[BaseModel] | None = root_cls

    for segment in loc[:-1]:
        if current is None:
            break

        if isinstance(segment, int):
            # Indexing into a list; current remains the item model class
            continue

        segment_str = str(segment)
        field_info = current.model_fields.get(segment_str)
        if field_info is not None:
            current = _extract_model_cls(field_info.annotation)
        else:
            current = None

    if current is not None and issubclass(current, BaseModel):
        return list(current.model_fields.keys())
    return []


def _format_validation_error(e: ValidationError, path: Path | str) -> str:
    import pydantic

    from hyvis.logging_utils import BOLD, CYAN, RED, YELLOW, _c

    lines = [_c(f"Configuration error in {path}:", RED, BOLD), ""]

    version_parts = pydantic.VERSION.split(".")
    major = version_parts[0]
    minor = version_parts[1] if len(version_parts) > 1 else "0"

    version_tag = f"{major}.{minor}"

    for err in e.errors():
        loc_tuple = err["loc"]
        loc_str = ".".join(str(p) for p in loc_tuple)
        msg = err["msg"]
        err_type = err["type"]

        url = f"https://errors.pydantic.dev/{version_tag}/v/{err_type}"
        hyperlink = f"\033]8;;{url}\033\\{err_type}\033]8;;\033\\"

        lines.append(_c(loc_str, BOLD, CYAN))

        # Human-friendly formatting for unknown/misspelled keys with fuzzy matching
        if err_type == "extra_forbidden":
            unknown_key = str(loc_tuple[-1]) if loc_tuple else "key"
            valid_fields = _get_valid_fields_for_loc(AppConfig, loc_tuple)
            suggestions = difflib.get_close_matches(unknown_key, valid_fields, n=2, cutoff=0.45)

            lines.append(f"  Unknown setting or table name: '{unknown_key}'")
            if suggestions:
                sugg_str = ", ".join(f"'{s}'" for s in suggestions)
                lines.append(_c(f"  Did you mean: {sugg_str}?", YELLOW))
        elif err_type == "missing":
            missing_key = str(loc_tuple[-1]) if loc_tuple else "field"
            lines.append(f"  Missing required setting: '{missing_key}'")
        else:
            lines.append(f"  {msg}")

        # lines.append(_c(f"  [{hyperlink}]", DIM))
        lines.append("")

    return "\n".join(lines).rstrip()


# region Lenient Construction Helper


def construct_lenient(model_cls: type[BaseModel], data: Any) -> Any:
    """
    Construct a BaseModel instance leniently for GUI resilience.
    Validates valid fields strictly; falls back to model_construct() for invalid fields
    so work-in-progress or broken configuration files can be inspected and fixed in the UI.
    """
    if not isinstance(data, dict):
        return data

    try:
        return model_cls.model_validate(data)
    except ValidationError:
        pass

    from pydantic_core import PydanticUndefined

    fields_data: dict[str, Any] = {}
    for field_name, field_info in model_cls.model_fields.items():
        if field_name not in data:
            if field_info.default is not PydanticUndefined:
                fields_data[field_name] = field_info.default
            elif field_info.default_factory is not None:
                fields_data[field_name] = field_info.default_factory()  # ty:ignore[missing-argument]
            else:
                fields_data[field_name] = None
            continue

        val = data[field_name]
        annotation = field_info.annotation
        target_cls = _extract_model_cls(annotation)

        if target_cls is not None and issubclass(target_cls, BaseModel):
            if isinstance(val, dict):
                fields_data[field_name] = construct_lenient(target_cls, val)
            elif isinstance(val, list):
                fields_data[field_name] = [
                    construct_lenient(target_cls, item) if isinstance(item, dict) else item for item in val
                ]
            else:
                fields_data[field_name] = val
        else:
            fields_data[field_name] = val

    return model_cls.model_construct(_fields_set={str(k) for k in data}, **fields_data)


# endregion

# region Config Models


class StrictBaseModel(BaseModel):
    """Base model that strictly forbids extra/unrecognized fields to catch typos."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TagQueryConfig(StrictBaseModel):
    """One tag search query issued to Hydrus to collect candidate files."""

    tags: list[Any] = Field(
        ...,
        title="Tag Search Query",
        description="List of tags to query files with. Each tag is a string. Nested lists evaluate as OR predicates.",
        examples=[["system:untagged", "type:illustration"], [["dog", "cat"], "-type:photo"]],
    )

    tag_service_keys: list[str] = Field(
        default_factory=list,
        title="Tag Service Keys",
        description="Hydrus tag service keys to limit the query to. If empty, defaults to all known tags.",
        json_schema_extra=field_meta(source="hydrus:tag_services"),
    )


class PageQueryConfig(StrictBaseModel):
    """Target a specific open page in the Hydrus client."""

    name: str = Field(
        ...,
        min_length=1,
        title="Page Tab Name",
        description="The exact name of the page tab in your Hydrus client.",
        examples=["memes", "inbox"],
    )

    index: int | None = Field(
        default=None,
        ge=0,
        title="Disambiguation Index",
        description="Optional 0-based index to disambiguate if multiple pages share the same name.",
        examples=[0, 1],
    )


class PreviewConfig(StrictBaseModel):
    """Target specific open pages for file previewing before inference."""

    page_name: str | None = Field(
        default=None,
        title="Candidate Preview Page",
        description="Optional target page name in Hydrus to preview candidate files before processing begins.",
        examples=["hyvis preview"],
    )
    page_index: int | None = Field(
        default=None,
        ge=0,
        title="Candidate Page Index",
        description="Disambiguation index if multiple pages share the candidate preview page name.",
    )
    rejected_page_name: str | None = Field(
        default=None,
        title="Rejected Preview Page",
        description="Optional target page name in Hydrus to preview rejected files (e.g. unsupported MIME types).",
        examples=["hyvis rejected"],
    )
    rejected_page_index: int | None = Field(
        default=None,
        ge=0,
        title="Rejected Page Index",
        description="Disambiguation index for the rejected preview page.",
    )

    @model_validator(mode="after")
    def _validate_indices(self) -> PreviewConfig:
        errors: list[str] = []
        if self.page_index is not None and self.page_index < 0:
            errors.append("page_index cannot be negative")
        if self.rejected_page_index is not None and self.rejected_page_index < 0:
            errors.append("rejected_page_index cannot be negative")
        if errors:
            raise ValueError("; ".join(errors))
        return self


class OutputTagServices(StrictBaseModel):
    """A Hydrus tag service where inference results will be written."""

    keys: list[str] = Field(
        default_factory=list,
        title="Destination Service Keys",
        description="A list of Hydrus tag service keys representing the destination service(s) to push tags to.",
        json_schema_extra=field_meta(source="hydrus:tag_services"),
    )


class AddTagConfig(StrictBaseModel):
    """Rule specifying tags to add to successfully processed files."""

    tags: list[str] = Field(
        ...,
        min_length=1,
        title="Extra Tags to Add",
        description="List of tags to apply to files after all configured models have processed them successfully.",
        examples=[["ai:tagged"]],
    )
    tag_service_keys: list[str] = Field(
        ...,
        min_length=1,
        title="Target Service Keys",
        description="Hydrus tag service keys to write the added tags to.",
        json_schema_extra=field_meta(source="hydrus:tag_services"),
    )
    only_if_tags_emitted: bool = Field(
        default=False,
        title="Only If Tags Emitted",
        description=(
            "If True, this rule is only applied if at least one tag was emitted by the model(s) "
            "during this run. If all predictions fall below threshold (zero tags), this rule is skipped."
        ),
    )


class RemoveTagConfig(StrictBaseModel):
    """Rule specifying tags to remove from successful files."""

    tags: list[str] = Field(
        ...,
        min_length=1,
        title="Tags to Remove",
        description="List of temporary queue/status tags to remove from files after all models succeed.",
        examples=[["temp:tagme", "queue:ai"]],
    )
    tag_service_keys: list[str] = Field(
        ...,
        min_length=1,
        title="Target Service Keys",
        description="Hydrus tag service keys to remove the tags from.",
        json_schema_extra=field_meta(source="hydrus:tag_services"),
    )
    only_if_tags_emitted: bool = Field(
        default=False,
        title="Only If Tags Emitted",
        description=(
            "If True, this rule is only applied if at least one tag was emitted by the model(s) "
            "during this run. If all predictions fall below threshold (zero tags), this rule is skipped."
        ),
    )


class CategoryThresholdConfig(StrictBaseModel):
    """
    Threshold settings for one output category.

    threshold    Threshold score (0.0-1.0).
    override_tlt If True this threshold also overrides TagLevelThresholds for
                 this category.
    """

    threshold: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        title="Category Threshold",
        description="Minimum confidence threshold score (0.0 to 1.0) for this category.",
        examples=[0.40],
    )
    override_tlt: bool = Field(
        default=False,
        title="Override TLT",
        description="If True, this threshold also overrides model-calibrated Tag-Level Thresholds (TLT) for this category.",
    )


class TagThresholdConfig(StrictBaseModel):
    """
    Threshold settings for one specific tag.

    threshold    Threshold score (0.0-1.0).
    override_tlt If True this threshold also overrides TagLevelThresholds for
                 this tag.
    """

    threshold: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        title="Tag Threshold",
        description="Minimum confidence threshold score (0.0 to 1.0) for this specific tag.",
        examples=[0.50],
    )
    override_tlt: bool = Field(
        default=False,
        title="Override TLT",
        description="If True, this threshold also overrides model-calibrated Tag-Level Thresholds (TLT) for this tag.",
    )


class TagSubsetConfig(StrictBaseModel):
    """
    A collection of tags subject to a collective output limit.
    Used to isolate and limit tags that belong to the same logical category.
    """

    tags: list[str] = Field(
        ...,
        min_length=1,
        title="Subset Tags",
        description="Explicit list of raw tags that belong to this subset group.",
        examples=[["safe", "questionable", "explicit"]],
    )
    limit: int = Field(
        default=1,
        ge=1,
        title="Max Output Limit",
        description="Maximum number of tags from this subset to retain, prioritized by highest confidence score.",
        examples=[1],
    )


class OutputFilterConfig(StrictBaseModel):
    """
    Controls which tags are emitted and how they are transformed.

    Applied after inference, before pushing to Hydrus.

    Global values are set under [output_filter].
    Per-model overrides are set inside [[inference.models]] as an
    [output_filter] sub-table; missing fields fall back to the global config.
    """

    # --- Threshold settings ---
    prefer_tag_level_thresholds: bool = Field(
        default=True,
        title="Prefer Tag-Level Thresholds (TLT)",
        description="Uses model-specific per-tag thresholds if supported. Falls back to default_threshold if unsupported or if data is missing.",
    )
    tag_level_threshold_relative_offset: float = Field(
        default=0.0,
        ge=-1.0,
        le=1.0,
        title="TLT Relative Offset",
        description=(
            "Multiplies model-calibrated tag-level thresholds by (1 + offset) (-1.0 to 1.0).\n"
            "• Positive values raise thresholds (stricter, e.g. 0.1 = +10%).\n"
            "• Negative values lower thresholds (more permissive, e.g. -0.1 = -10%).\n\n"
            "Does not affect 'default_threshold' or user category/tag threshold overrides."
        ),
        examples=[0.0],
    )
    default_threshold: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        title="Default Threshold (Fallback)",
        description="Fallback confidence threshold (0.0 to 1.0) when tag-level thresholds are disabled or unavailable.",
        examples=[0.40],
    )
    replace_underscores_with_spaces: bool = Field(
        default=True,
        title="Replace Underscores with Spaces",
        description=(
            "Replaces underscores with spaces in emitted tags while preserving kaomojis "
            "(e.g. 'grea_(shingeki_no_bahamut)' -> 'grea (shingeki no bahamut)', '^_^' unchanged).\n"
            "Disable to keep the model's original raw formatting."
        ),
    )
    allowed_categories: list[str] | None = Field(
        default=None,
        title="Allowed Categories",
        description=(
            "Limit output tags to specified categories. If disabled/omitted (null/None), all categories are allowed. "
            "An empty list [] allows no categories (useful if only allowing tags in 'include_tags')."
        ),
        json_schema_extra=field_meta(
            hint="Only emit tags from these categories. Unchecked allows all. Checked + empty blocks all tags except [Include Tags](setting:output_filter.include_tags)."
        ),
        examples=[["rating", "general", "character"]],
    )
    include_tags: list[str] = Field(
        default_factory=list,
        title="Include Tags",
        description=(
            "Whitelist of specific predicted tags that bypass 'allowed_categories'.\n\n"
            "Does NOT force-add tags: confidence thresholds, 'exclude_tags', "
            "'max_tags_per_category', and 'max_tags_per_subset' still apply.\n"
            "Matches exact tag names before replacements/prefixes (spaces and underscores are treated equivalently)."
        ),
        json_schema_extra=field_meta(
            hint=(
                "Keep these predicted tags even if their category is filtered out. Does **not** force-add tags; "
                "thresholds, [Exclude Tags](setting:output_filter.exclude_tags), and any "
                "[Max Tags Per Category](setting:output_filter.max_tags_per_category) / "
                "[Joint Subset Limits](setting:output_filter.max_tags_per_subset) set below still apply."
            )
        ),
    )
    exclude_tags: list[str] = Field(
        default_factory=list,
        title="Exclude Tags",
        description=(
            "Blacklist of specific tags to drop from model output, even if their category is allowed "
            "or listed in 'include_tags'.\n\n"
            "Matches exact tag names before replacements/prefixes (spaces and underscores are treated equivalently)."
        ),
        json_schema_extra=field_meta(
            hint="Always drop these predicted tags, even if their category is allowed or listed in [Include Tags](setting:output_filter.include_tags)."
        ),
    )
    category_thresholds: dict[str, CategoryThresholdConfig] = Field(
        default_factory=dict,
        title="Category Threshold Overrides",
        description="Static threshold overrides for specific output categories.",
        json_schema_extra=field_meta(hint="Override confidence thresholds per category."),
    )
    tag_thresholds: dict[str, TagThresholdConfig] = Field(
        default_factory=dict,
        title="Tag Threshold Overrides",
        description="Static threshold overrides for specific raw tag names (spaces and underscores are treated equivalently).",
        json_schema_extra=field_meta(hint="Override confidence thresholds for specific raw tags."),
    )

    @field_validator("category_thresholds", "tag_thresholds", mode="before")
    @classmethod
    def _coerce_threshold_dict(cls, v: Any) -> Any:
        if isinstance(v, dict):
            for key, val in v.items():
                if isinstance(val, (int, float)):
                    v[key] = {"threshold": float(val), "override_tlt": False}
            return v
        return v

    # --- Output selection ---
    category_tag_prefix_mapping: dict[str, str] = Field(
        default_factory=dict,
        title="Category Tag Prefix Mapping",
        description="Maps model output categories to custom namespace prefixes (e.g. character -> character:).",
        json_schema_extra=field_meta(
            hint="Prepend a namespace prefix to emitted tags in a category (e.g. `character` -> `character:`)."
        ),
        examples=[{"character": "character:", "artist": "creator:"}],
    )
    tag_prefix_overrides: dict[str, str] = Field(
        default_factory=dict,
        title="Tag Prefix Overrides",
        description=(
            "Maps specific tag names to custom prefixes, overriding their category prefix.\n"
            "Set prefix to an empty string to strip the category prefix. "
            "Matches pre-replacement tag names (spaces and underscores are treated equivalently)."
        ),
        json_schema_extra=field_meta(
            hint="Override the category prefix for specific tags (matched before replacements). Leave prefix empty to strip it."
        ),
    )
    tag_replacements: dict[str, str] = Field(
        default_factory=dict,
        title="Tag Replacements",
        description=(
            "Replaces predicted tag names after category/subset limits run, and before prefixing "
            "and duplicate merging (duplicates keep the highest score).\n"
            "Matches spaces and underscores equivalently."
        ),
        json_schema_extra=field_meta(
            hint="Rename predicted tags after category/subset limits run, before prefixing and deduplication (e.g. `rating:g` -> `general`)."
        ),
        examples=[{"rating:g": "general", "rating:s": "sensitive"}],
    )
    max_tags_per_category: dict[str, int] = Field(
        default_factory=dict,
        title="Max Tags Per Category",
        description=(
            "Limits the maximum number of tags emitted per category, keeping the highest-scoring tags.\n"
            "Tags belonging to any 'max_tags_per_subset' group are excluded from category counts."
        ),
        json_schema_extra=field_meta(
            hint="Cap emitted tags per category (highest scores kept). Tags in [Joint Subset Limits](setting:output_filter.max_tags_per_subset) are excluded from this count."
        ),
        examples=[{"general": 15, "character": 5}],
    )
    max_tags_per_subset: list[TagSubsetConfig] = Field(
        default_factory=list,
        title="Joint Subset Limits",
        description=(
            "Joint output limits on arbitrary tag groups (e.g. only 1 tag among safe/questionable/explicit), "
            "keeping the highest-scoring tags.\n"
            "Matched tags are excluded from 'max_tags_per_category'. "
            "If a tag appears in multiple subset groups, only the first group applies."
        ),
        json_schema_extra=field_meta(
            hint="Cap emitted tags within a custom group (highest scores kept; excluded from [Max Tags Per Category](setting:output_filter.max_tags_per_category))."
        ),
    )

    @model_validator(mode="after")
    def _validate_max_tags(self) -> OutputFilterConfig:
        bad = [k for k, v in self.max_tags_per_category.items() if v < 1]
        if bad:
            raise ValueError(f"max_tags_per_category entries must be >= 1: {bad}")
        return self


class ModelConfig(StrictBaseModel):
    """Per-model configuration."""

    model_id: str = Field(
        ...,
        min_length=1,
        title="Model ID",
        description="The ID or name of the model to run.",
        json_schema_extra=field_meta(source="vibe:models"),
        examples=["wd-swinv2-v3"],
    )
    variant_id: str | None = Field(
        default=None,
        title="Model Variant",
        description="Specific model variant to load. Leave empty for default.",
        examples=["bf16-mixed", "original", "onnx"],
    )
    source: str | None = Field(
        default=None,
        title="Source Path / Repo",
        description=(
            "Where to load model files from.\n\n"
            "• Leave empty (Default): Automatically downloads missing files from the official "
            "HuggingFace repository linked to the model ID if not already in cache.\n\n"
            "• Local Folder ('local:/path' or '/path' or 'C:\\path'): Loads files directly from a "
            "folder on your computer. When using a local folder, downloading is completely disabled - all "
            "required files must already be present inside that folder. HyVis will never fetch missing files "
            "from the internet if you attempt to have it load from a local folder.\n\n"
            "• Custom Repo ('username/repo'): Automatically downloads from a community or forked "
            "HuggingFace repository instead of the official one."
        ),
        json_schema_extra=field_meta(picker="directory"),
        examples=["local:/path/to/models/swinv2", "SmilingWolf/wd-swinv2-tagger-v3"],
    )
    backend: str | None = Field(
        default=None,
        title="Execution Backend",
        description="Execution engine backend",
        examples=["pytorch"],
    )
    device: str = Field(
        default="auto",
        title="Hardware Device",
        description="Hardware device to run inference on (e.g. auto, cuda, cpu, mps, xpu).",
        examples=["auto", "cuda", "cpu"],
    )
    precision: str = Field(
        default="auto",
        title="Precision (⚠)",
        description="Lower precision reduces memory usage, if the model is not already in a lower precision format. Ignored if backend is onnx.\n\nCaution: While this setting should generally work, "
        + " there may be models that do not play well with explicit precision change.\nPlease report any issues you encounter.",
        examples=["auto", "fp16", "bf16", "fp32"],
    )
    batch_size: int = Field(
        default=1,
        ge=1,
        title="Batch Size",  # todo: add batch_method setting to force cpu to use true batching?
        description="Number of files processed simultaneously in a single forward pass. Higher values require more memory but may increase GPU inference speed.\nIf device is CPU, batch_size is always 1.",
        examples=[1, 4],
    )

    output_filter: OutputFilterConfig | None = Field(
        default=None,
        title="Model Output Filter Overrides",
        description="Optional per-model overrides for output filtering. Missing/Unset keys fall back to global output_filter.",
    )
    output_tag_services: OutputTagServices | None = Field(
        default=None,
        title="Model-Specific Destination Tag Services",
        description="Optional per-model override for destination tag services. Completely replaces global services when set.",
        json_schema_extra=field_meta(
            source="hydrus:tag_services",
            hint="Override destination tag service(s) for this model. Replaces the global destination services entirely.",
        ),
    )


class InferenceConfig(StrictBaseModel):
    """Model list and per-model configuration."""

    models: list[ModelConfig] = Field(
        ...,
        min_length=1,
        title="Configured Models",
        description="List of model sessions to load and execute sequentially.",
    )


class HydrusConfig(StrictBaseModel):
    """Hydrus connection + search/preview/output settings."""

    api_url: str = Field(
        ...,
        min_length=1,
        title="Hydrus API URL",
        description="The base URL of your Hydrus client API.",
        examples=["http://127.0.0.1:45869"],
    )
    api_key: str = Field(
        ...,
        title="Hydrus API Key",
        description="Your Hydrus API key.",
    )
    no_wait: bool = Field(
        default=False,
        title="Fail Fast (No Wait)",
        description=(
            "Do not wait for Hydrus when it is offline or unreachable.\n\n"
            "• Enabled: Exits immediately if Hydrus cannot be reached at startup, and suspends immediately "
            "if connection is lost during the tag-push phase.\n"
            "• Disabled: Waits and periodically retries until Hydrus becomes reachable again (both at startup and during pushing)."
        ),
    )

    tag_queries: list[TagQueryConfig] = Field(
        default_factory=list,
        title="Tag Queries",
        description="Search queries based on tags and service keys to collect candidate files.",
        json_schema_extra=field_meta(
            hint="Search Hydrus for candidate files. Add a separate query per target tag service or search."
        ),
    )
    page_queries: list[PageQueryConfig] = Field(
        default_factory=list,
        title="Page Queries",
        description="Queries targeting open pages/tabs in the Hydrus client.",
        json_schema_extra=field_meta(hint="Pull candidate files directly from open media tabs in your Hydrus client."),
    )
    preview: PreviewConfig | None = Field(
        default=None,
        title="Client Previews",
        description="Optional settings to send candidate and/or rejected files to preview pages in Hydrus.",
    )
    output_tag_services: OutputTagServices = Field(
        default_factory=OutputTagServices,
        title="Destination Tag Services (Global)",
        description="Hydrus tag services where inferred tags will be written.",
        json_schema_extra=field_meta(
            source="hydrus:tag_services",
            hint="Hydrus tag service(s) where predicted tags are written. Must be writable services.",
        ),
    )
    add_tags: list[AddTagConfig] = Field(
        default_factory=list,
        title="Post-Run Additional Tags",
        description="Extra tags to apply to files after all configured models have processed them successfully.",
        json_schema_extra=field_meta(
            hint="Extra tags applied after all configured models finish a file (e.g. `ai:tagged`)."
        ),
    )
    remove_tags: list[RemoveTagConfig] = Field(
        default_factory=list,
        title="Post-Run Cleanup Tags",
        description="Cleanup rules for removing temporary search/queue tags from Hydrus after all models succeed.",
        json_schema_extra=field_meta(
            hint="Tags removed after all configured models finish a file (e.g. temporary queue tags)."
        ),
    )


class DatabaseConfig(StrictBaseModel):
    path: str = Field(
        default="data/hyvis.db",
        title="Database File Path",
        description="Desired path to the SQLite operational database (hyvis.db) for HyVis to use.",
        json_schema_extra=field_meta(picker="file"),
        examples=["data/hyvis.db"],
    )
    cache_path: str | None = Field(
        default=None,
        title="Cache Database File Path",
        description=(
            "Optional path to the disposable raw prediction cache database (cache.db). "
            "Leave empty to automatically store cache.db alongside the main database file."
        ),
        json_schema_extra=field_meta(picker="file"),
        examples=["data/cache.db"],
    )
    cache_raw_predictions: bool = Field(
        default=True,
        title="Cache Raw Predictions",
        description=(
            "Save un-culled model predictions in a separate disposable cache database (cache.db) "
            "to enable instant CPU re-filtering when output_filter settings change."
        ),
    )
    min_cache_score: float = Field(
        default=0.005,
        ge=0.0,
        le=0.1,
        title="Min. Raw Cache Score",
        description=(
            "Minimum confidence score stored in cache.db. The default of 0.005 prunes low-confidence "
            "noise while preserving plenty of headroom for re-filtering."
        ),
        examples=[0.005],
    )


class HyvisConfig(StrictBaseModel):
    """Application-level settings."""

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        title="Log Level",
        description="Logging verbosity written to the session log file.",
    )
    max_log_files: int = Field(
        default=20,
        ge=1,
        le=1000,
        title="Max Log Files",
        description=(
            "The maximum number of past log files to keep on disk.\n"
            "When this limit is exceeded, older run logs are automatically deleted."
        ),
    )
    log_dir: str = Field(
        default="logs",
        title="Log Directory",
        description="Directory path where session run logs are stored. Relative paths resolve against the working directory.",
        json_schema_extra=field_meta(picker="directory"),
        examples=["logs"],
    )
    infer_only: bool = Field(
        default=False,
        title="Inference Only Mode",
        description="Run model inference only; do not push results to Hydrus.",
    )
    ffmpeg_decode_fallback: bool = Field(
        default=True,
        title="FFmpeg Image Decode Fallback",
        description=(
            "When enabled, uses PyAV/FFmpeg as a fallback decoder if Pillow cannot identify a static image "
            "(PIL.UnidentifiedImageError - e.g. broken metadata chunk CRCs or mislabeled formats).\n"
            "Truncated or corrupt pixel streams (OSError) are still skipped as errors rather than falling back."
        ),
    )

    @field_validator("log_level", mode="before")
    @classmethod
    def coerce_log_level(cls, v: str) -> str:
        if isinstance(v, str):
            return v.upper()
        return v


class VideoConfig(StrictBaseModel):
    """Settings for sampling frames from videos and animated images (GIF, APNG, WebP, AVIF, JXL)."""

    enabled: bool = Field(
        default=False,
        title="Enable Video & Animation Processing",
        description=(
            "When enabled, videos and multi-frame animated images are sampled and processed across frames.\n"
            "When disabled, videos and known multi-frame animations are skipped instead of processing only Frame 0."
        ),
    )
    density_k: float = Field(
        default=2.0,
        gt=0.0,
        le=60.0,
        title="Sampling Density (k)",
        description="Controls how many frames are sampled via N = k * sqrt(duration_s). Higher values sample more frames.",
        examples=[2.0],
    )
    min_frames: int = Field(
        default=4,
        ge=1,
        le=2048,
        title="Minimum Sampled Frames",
        description="Minimum frames sampled per video/animation (clamped to total frames if shorter).",
        examples=[4],
    )
    max_frames: int = Field(
        default=128,
        ge=1,
        le=7200,
        title="Maximum Sampled Frames",
        description="Hard upper cap on frames sampled per video to keep processing time bounded on long videos.",
        examples=[128],
    )
    sparse_below_frames: int = Field(
        default=32,
        ge=1,
        le=2048,
        title="Sparse Frame Threshold",
        description="Files with fewer total frames than this threshold use frame-count scaling instead of duration scaling.",
        examples=[32],
    )
    extract_keyframes: bool = Field(
        default=True,
        title="Also Extract Keyframes",
        description=(
            "When enabled, also scans video containers for keyframe (I-frame) timestamps and extracts up to "
            "'max_keyframes' alongside uniform sampling.\n\n"
            "Notes & Limitations:\n"
            "• Many videos force periodic keyframes (e.g. every few seconds). "
            "Scene changes may trigger keyframes but it is not guaranteed.\n"
            "• Automatically skipped on intra-only codecs (MJPEG, ProRes, FFV1, etc.) and animated images."
        ),
        json_schema_extra=field_meta(
            note="Note: Many videos force periodic keyframes (e.g. every few seconds). Scene changes may trigger keyframes but it is not guaranteed. Keyframe extraction is skipped on intra-only codecs and animated images."
        ),
    )
    max_keyframes: int = Field(
        default=64,
        ge=1,
        le=7200,
        title="Max Keyframes Per Video",
        description=(
            "Upper limit on keyframes extracted per video when keyframe extraction is enabled. "
            "If a video contains more keyframes than set value, they are evenly thinned across the keyframe list."
        ),
        examples=[64],
    )
    deduplicate_frames: bool = Field(
        default=True,
        title="Deduplicate Near-Identical Frames",
        description=(
            "Drops visually redundant frames (static holds, loops, and uniform/keyframe overlaps) before "
            "frame caching and GPU inference.\n"
            "Compares downscaled RGB frames using both local tile spikes (small expressions/objects) "
            "and global drift (camera pans/lighting shifts)."
        ),
        json_schema_extra=field_meta(
            hint="Drops near-identical frames (static holds, loops, overlapping keyframes) before caching and inference."
        ),
    )
    dedup_threshold: float = Field(
        default=0.045,
        ge=0.0,
        le=0.5,
        title="Deduplication Threshold",
        description=(
            "Maximum normalized visual difference (0.0 to 0.5) allowed for a frame to be considered a duplicate.\n"
            "• Lower = stricter (keeps subtle movements/blinks).\n"
            "• Higher = more aggressive (drops minor camera/lighting shifts).\n\n"
            "A value higher than 0.05 is likely already too lenient for lineart content such as cartoon / anime.\n"
            "For exclusively realistic/high fidelity content the threshold can be pushed to or even past 0.1."
        ),
        examples=[0.045],
    )
    threshold_adjust_mode: ThresholdAdjustMode = Field(
        default="headroom",
        title="Threshold Adjustment Mode",
        description=(
            "Formula used by 'Threshold Adjustment (k)' to modify resolved output thresholds for videos and animated images:\n"
            "• headroom: Positive k shifts thresholds toward 1.0 via T + (1 - T) * k; negative k scales toward 0.0 via T * (1 + k).\n"
            "• additive: Adds a flat offset T + k (clamped to [0.0, 1.0]).\n"
            "• multiplier: Scales proportionally via T * (1 + k) (clamped to [0.0, 1.0])."
        ),
        json_schema_extra=field_meta(
            labels={
                "headroom": "Headroom Scaling  (T + (1 - T) · k)",
                "additive": "Flat Additive Offset  (T + k)",
                "multiplier": "Relative Multiplier  (T · (1 + k))",
            }
        ),
    )
    threshold_adjust_value: float = Field(
        default=0.0,
        ge=-1.0,
        le=1.0,
        title="Threshold Adjustment (k)",
        description=(
            "Adjustment applied to resolved thresholds for videos and animated images (-1.0 to 1.0).\n"
            "• 0.0 = Disabled (uses Output Filter thresholds unchanged).\n"
            "• Positive (> 0) = Stricter thresholds to suppress video false positives.\n"
            "• Negative (< 0) = More permissive thresholds."
        ),
        examples=[0.0],
    )
    frame_cache_mode: Literal["auto", "memory", "disk"] = Field(
        default="auto",
        title="Frame Cache Mode",
        description=(
            "Where extracted video/animation frames live during inference:\n"
            "• auto: Streams in memory for 1 model; caches frames on disk for 2+ models.\n"
            "• memory: Never writes extracted frames to disk (re-extracts per model).\n"
            "• disk: Always saves extracted frames to disk until all models finish the file.\n\n"
            "Note: When disk caching is active on multi-model runs, the first model receives the "
            "original in-memory decoded frames while subsequent models read the disk-cached frames."
        ),
        json_schema_extra=field_meta(
            labels={
                "auto": "Auto (Memory for 1 model, Disk for 2+)",
                "memory": "Memory Only (No disk writes; re-extracts per model)",
                "disk": "Disk Cache (Save frames until all models finish)",
            },
            note=(
                "Note: When disk caching is active on multi-model runs, the first model receives the original "
                "in-memory decoded frames while subsequent models read the disk-cached frames. "
                "Temporary frame folders are deleted per file as soon as all models finish that file."
            ),
        ),
    )
    frame_cache_format: FrameCacheFormat = Field(
        default="jpeg",
        title="Frame Cache Format",
        description=(
            "Image format used when saving extracted frames to disk for multi-model runs:\n"
            "• jpeg: Possibly fastest encode/decode with minimal overhead (lossy).\n"
            "• png: Universal lossless.\n"
            "• jxl / jxl_lossless: JPEG XL via pillow-jxl-plugin (use low effort like 3 for speed).\n"
            "• webp / webp_lossless: Can be slow to encode, and lossy WebP may look worse for a tagger than JPEG - depending on settings.\n\n"
            "From my own short testing, at effort level 3, lossy JXL may be as fast or slightly faster than JPEG for lower filesize & ~same quality."
        ),
        json_schema_extra=field_meta(
            labels={
                "jpeg": "JPEG (Lossy)",
                "png": "PNG (Lossless)",
                "jxl": "JPEG XL (Lossy)",
                "jxl_lossless": "JPEG XL (Lossless)",
                "webp": "WebP (Lossy)",
                "webp_lossless": "WebP (Lossless)",
            }
        ),
    )
    frame_cache_quality: int = Field(
        default=95,
        ge=1,
        le=100,
        title="Frame Cache Quality",
        description="Encoding quality (1-100) for lossy frame cache formats (JPEG, lossy JPEG XL, lossy WebP). Ignored for lossless formats.",
        examples=[95],
    )
    frame_cache_effort: int = Field(
        default=3,
        ge=0,
        le=9,
        title="Compression Effort",
        description=(
            "Encoder speed vs. compression level for formats that support it (ignored for JPEG):\n"
            "• PNG: 0-9 (recommended for temp cache: 1-3)\n"
            "• JPEG XL / JXL Lossless: 1-9 (recommended for temp cache: 1-3 for much faster encoding)\n"
            "• WebP / WebP Lossless: 0-6 (recommended for temp cache: 2-4)"
        ),
        examples=[3],
    )
    frame_cache_dir: str | None = Field(
        default=None,
        title="Frame Disk Cache Directory",
        description="Optional directory for temporary extracted frames when disk caching is active. Defaults to data/frame_cache.",
        json_schema_extra=field_meta(picker="directory"),
        examples=["data/frame_cache"],
    )

    @model_validator(mode="after")
    def _validate_frame_bounds(self) -> VideoConfig:
        errors: list[str] = []
        if self.min_frames > self.max_frames:
            errors.append(f"min_frames ({self.min_frames}) cannot exceed max_frames ({self.max_frames}).")

        effort_bounds = FRAME_CACHE_EFFORT_RANGES.get(self.frame_cache_format)
        if effort_bounds is not None:
            lo, hi = effort_bounds
            if not (lo <= self.frame_cache_effort <= hi):
                errors.append(
                    f"frame_cache_effort ({self.frame_cache_effort}) for '{self.frame_cache_format}' "
                    f"must be between {lo} and {hi}."
                )

        if errors:
            raise ValueError("; ".join(errors))
        return self

    def to_plan_config(self) -> Any:
        """Build a FramePlanConfig instance matching these settings."""
        from hyvis.video.planner import FramePlanConfig

        return FramePlanConfig(
            density_k=self.density_k,
            min_frames=self.min_frames,
            max_frames=self.max_frames,
            sparse_below_frames=self.sparse_below_frames,
        )

    def prep_hash(self) -> str:
        """Return a deterministic 16-char fingerprint of sampling settings affecting extracted frames."""
        import hashlib
        import json

        payload: dict[str, Any] = {
            "density_k": float(self.density_k),
            "min_frames": int(self.min_frames),
            "max_frames": int(self.max_frames),
            "sparse_below_frames": int(self.sparse_below_frames),
        }
        if self.extract_keyframes:
            payload["extract_keyframes"] = True
            payload["max_keyframes"] = int(self.max_keyframes)
        if self.deduplicate_frames:
            payload["deduplicate_frames"] = True
            payload["dedup_threshold"] = float(self.dedup_threshold)
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]

    def adjust_threshold(self, threshold: float) -> float:
        """Apply this VideoConfig's threshold adjustment to a resolved threshold."""
        return adjust_threshold(threshold, self.threshold_adjust_mode, self.threshold_adjust_value)


class AppConfig(StrictBaseModel):
    hydrus: HydrusConfig = Field(
        ...,
        title="Hydrus & Queries",
        description="Hydrus client connection parameters, queries, and destination tag services.",
    )
    inference: InferenceConfig = Field(
        ...,
        title="Inference Models",
        description="Definitions of model sessions to load and execute.",
    )
    output_filter: OutputFilterConfig = Field(
        ...,
        title="Output Filter",
        description="Settings for filtering, thresholding, and transforming tags before pushing to Hydrus.",
    )
    database: DatabaseConfig = Field(
        default_factory=DatabaseConfig,
        title="Database",
        description="Local SQLite state, file tracking, and prediction cache settings.",
    )
    hyvis: HyvisConfig = Field(
        default_factory=HyvisConfig,
        title="Application Settings",
        description="Application-level execution behavior and logging verbosity.",
    )
    video: VideoConfig = Field(
        default_factory=VideoConfig,
        title="Video & Animation",
        description="Frame sampling and caching settings for videos and animated images.",
        json_schema_extra=field_meta(
            hint=(
                "Samples representative frames from videos (MP4, WebM, MKV, etc.) and multi-frame animated images "
                "(GIF, APNG, WebP, AVIF, JXL, etc.), taking each tag's highest score across sampled frames.\n"
                "If disabled, videos / multi-frame animations are skipped. Single-frame images (i.e. 1-frame GIFs, WebPs, ...) continue to run normally."
            ),
            note=(
                "Note: HyVis doesn't currently support any tagging model that is capable of understanding temporal content / natively handling video input. "
                "Frame extraction here is thus more of a workaround to use static image taggers for video tagging."
            ),
            note_tone="warning",
        ),
    )

    # region Helpers

    def resolved_output_filter(self, model_cfg: ModelConfig) -> OutputFilterConfig:
        """
        Return the effective OutputFilterConfig for a model.

        Per-model fields that were explicitly present in TOML override the
        corresponding global field; all others fall back to the global config.
        """
        if model_cfg.output_filter is None:
            return self.output_filter

        # model_fields_set contains ONLY keys explicitly provided in TOML
        overrides = {
            k: v
            for k, v in model_cfg.output_filter.model_dump().items()
            if k in model_cfg.output_filter.model_fields_set
        }

        merged = {**self.output_filter.model_dump(), **overrides}
        return OutputFilterConfig(**merged)

    def resolved_output_tag_services(self, model_cfg: ModelConfig) -> list[str]:
        """
        Return the effective output tag service list for a model.

        If the model specifies its own list it REPLACES the global list entirely.
        Otherwise the global hydrus.output_tag_services list is used.
        """
        if model_cfg.output_tag_services is not None:
            return model_cfg.output_tag_services.keys
        return self.hydrus.output_tag_services.keys

    # region Factory

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        exit_on_error: bool = True,
        lenient: bool = False,
    ) -> AppConfig:
        try:
            with path.open("rb") as fh:
                raw: dict[str, Any] = tomllib.load(fh)
        except Exception as exc:
            if exit_on_error:
                raise SystemExit(f"Failed to read TOML file {path}: {exc}") from None
            raise

        try:
            return cls.model_validate(raw)
        except ValidationError as e:
            if lenient:
                return construct_lenient(cls, raw)
            if exit_on_error:
                raise SystemExit(_format_validation_error(e, path)) from None
            raise

    @classmethod
    def from_toml_string(cls, toml_str: str) -> AppConfig:
        try:
            raw: dict[str, Any] = tomllib.loads(toml_str)
            return cls.model_validate(raw)
        except ValidationError as e:
            raise SystemExit(_format_validation_error(e, "config string")) from None

    # region Validation

    def hyvis_validate(self, *, has_extra_hashes: bool = False) -> list[str]:
        """
        Return a list of human-readable validation errors (empty → OK).

        Note: Most type/range validation is handled automatically by Pydantic
        at parse time. This method checks cross-field business rules that
        cannot be expressed as field-level constraints.
        """
        errors: list[str] = []

        def _find_include_exclude_conflicts(include_tags: list[str], exclude_tags: list[str]) -> list[str]:
            inc_norm = {t.strip().replace("_", " ") for t in include_tags if t.strip()}
            exc_norm = {t.strip().replace("_", " ") for t in exclude_tags if t.strip()}
            return sorted(inc_norm & exc_norm)

        if not self.hydrus.tag_queries and not self.hydrus.page_queries and not has_extra_hashes:
            errors.append(
                "[hydrus] At least one [[hydrus.tag_queries]] or [[hydrus.page_queries]] entry is required, "
                "or an extra hash file must be supplied via --extra-hash-file CLI flag."
            )

        all_models_override = bool(self.inference.models) and all(
            m.output_tag_services is not None for m in self.inference.models
        )
        if not self.hydrus.output_tag_services.keys and not all_models_override:
            errors.append(
                "[hydrus] At least one output service key is required under [hydrus.output_tag_services] "
                "(or every [[inference.models]] entry must define its own output_tag_services)"
            )

        # Cross-field rule: at least one emission path must exist
        of = self.output_filter
        if of.allowed_categories is not None and not of.allowed_categories and not of.include_tags:
            errors.append(
                "[output_filter] 'allowed_categories' is set to an empty list [] and 'include_tags' is empty. "
                "No tags will ever be emitted under this configuration."
            )

        global_conflicts = _find_include_exclude_conflicts(of.include_tags, of.exclude_tags)
        if global_conflicts:
            errors.append(
                "[output_filter] Tag(s) appear in both 'include_tags' and 'exclude_tags': "
                f"{', '.join(global_conflicts)}"
            )

        # Check per-model overrides for dead emission paths and include/exclude conflicts
        for idx, model_cfg in enumerate(self.inference.models):
            if model_cfg.output_filter is not None:
                eff_of = self.resolved_output_filter(model_cfg)
                if eff_of.allowed_categories is not None and not eff_of.allowed_categories and not eff_of.include_tags:
                    errors.append(
                        f"[inference.models.{idx}.output_filter] Model #{idx + 1} ('{model_cfg.model_id}'): "
                        "'allowed_categories' is set to an empty list [] and 'include_tags' is empty. "
                        "No tags will ever be emitted for this model."
                    )

                if model_cfg.output_filter.model_fields_set & {"include_tags", "exclude_tags"}:
                    m_conflicts = _find_include_exclude_conflicts(eff_of.include_tags, eff_of.exclude_tags)
                    if m_conflicts:
                        errors.append(
                            f"[inference.models.{idx}.output_filter] Model #{idx + 1} ('{model_cfg.model_id}'): "
                            "Tag(s) appear in both 'include_tags' and 'exclude_tags': "
                            f"{', '.join(m_conflicts)}"
                        )

        return errors


# region Connection Override


def override_toml_connection_settings(toml_str: str, api_url: str | None, api_key: str | None) -> str:
    import tomli_w

    data = tomllib.loads(toml_str)

    if "hydrus" not in data:
        data["hydrus"] = {}

    if api_url is not None:
        data["hydrus"]["api_url"] = api_url
    if api_key is not None:
        data["hydrus"]["api_key"] = api_key

    return tomli_w.dumps(data)
