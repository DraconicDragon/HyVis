"""
Script to automatically generate SUPPORTED_MODELS.md for HyVis using vibe metadata.
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

import vibe
from vibe import OutputKind, StandardConsumerSettingId


def _find_root() -> Path:
    """Find repository root by looking for pyproject.toml or SUPPORTED_MODELS.md."""
    cur = Path(__file__).resolve().parent
    for p in [cur, *cur.parents]:
        if (p / "pyproject.toml").exists() or (p / "SUPPORTED_MODELS.md").exists():
            return p
    return Path(__file__).resolve().parents[1]


ROOT = _find_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUTPUT_PATH = ROOT / "SUPPORTED_MODELS.md"
GITHUB_HF_BASE = "https://huggingface.co"


def _escape_markdown_cell(value: str) -> str:
    return value.replace("|", r"\|").replace("\n", "<br>")


def _link(label: str, url: str) -> str:
    return f"[{_escape_markdown_cell(label)}]({url})"


def _code(text: str) -> str:
    escaped = text.replace("`", "\\`")
    return f"`{escaped}`"


def _slugify(text: str) -> str:
    """Creates a GitHub/markdownlint-compatible anchor slug."""
    slug = text.lower()
    # Remove all punctuation (apostrophes, quotes, parentheses, brackets, etc.)
    slug = re.sub(r"[^\w\s-]", "", slug)
    # Replace spaces with hyphens
    slug = re.sub(r"\s+", "-", slug)
    return slug


def _format_backends(desc: vibe.ModelDescriptor) -> str:
    backends = sorted({v.backend.value if hasattr(v.backend, "value") else str(v.backend) for v in desc.variants})
    badges = []
    for backend in backends:
        if backend == "pytorch":
            badges.append("![PyTorch](https://img.shields.io/badge/-%23EE4C2C?logo=pytorch&logoColor=white)")
        elif backend == "onnx":
            badges.append("![ONNX](https://img.shields.io/badge/-%23005C99?logo=onnx&logoColor=white)")
        else:
            badges.append(_code(backend))
    return " ".join(badges) if badges else "—"


def _format_recommended(desc: vibe.ModelDescriptor) -> str:
    """Format author-recommended baseline and category thresholds compactly."""
    spec = desc.get_consumer_setting(StandardConsumerSettingId.TAG_FILTER)
    if not spec or not spec.recommended:
        return "—"

    rec = spec.recommended
    if hasattr(rec, "global_threshold"):
        global_th = rec.global_threshold
        cat_ths = dict(getattr(rec, "category_thresholds", {}))
    elif isinstance(rec, dict):
        global_th = rec.get("global_threshold")
        cat_ths = dict(rec.get("category_thresholds", {}))
    else:
        return "—"

    parts: list[str] = []
    if global_th is not None:
        parts.append(f"`{global_th}`")

    if cat_ths:
        cat_items = []
        for cat, th in cat_ths.items():
            cat_name = cat.value if hasattr(cat, "value") else str(cat)
            cat_items.append(f"{cat_name}: `{th}`")
        # Subordinate category overrides using <small> to keep table rows clean
        parts.append(f"<small>({', '.join(cat_items)})</small>")

    if not parts:
        return "—"

    return "<br>".join(parts)


def _format_param_count(count: int | None) -> str:
    if count is None:
        return "—"
    if count >= 1_000_000_000:
        val = f"{count / 1_000_000_000:.2f}".rstrip("0").rstrip(".")
        return f"`{val}B`"
    if count >= 10_000_000:
        return f"`{round(count / 1_000_000)}M`"
    if count >= 1_000_000:
        val = f"{count / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"`{val}M`"
    if count >= 1_000:
        return f"`{round(count / 1_000)}K`"
    return f"`{count}`"


def _extract_total_tags(specs: object | None) -> int | None:
    if specs is None:
        return None
    total = getattr(specs, "total_tags", None)
    if total is not None:
        return int(total)
    raw = getattr(specs, "tag_count", None)
    if isinstance(raw, Mapping):
        return sum(raw.values())
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def _format_tag_count(specs: object | None) -> str:
    total = _extract_total_tags(specs)
    return f"`{total:,}`" if total is not None else "—"


def _format_dates(specs: object | None) -> str:
    if specs is None:
        return "—"
    cutoff = getattr(specs, "cutoff_date", None)
    release = getattr(specs, "release_date", None)
    if cutoff and release:
        return f"Cutoff: `{cutoff}`<br><small>Rel: `{release}`</small>"
    if cutoff:
        return f"Cutoff: `{cutoff}`"
    if release:
        return f"Rel: `{release}`"
    return "—"


def _format_model_row(
    desc: vibe.ModelDescriptor,
    *,
    show_params: bool = False,
    show_tags: bool = False,
    show_dates: bool = False,
) -> str:
    """Formats a single model's metadata as a row in a streamlined markdown table."""
    model_id = desc.identity.model_id
    display_name = desc.identity.display_name

    if desc.default_repo_id:
        repo_url = f"{GITHUB_HF_BASE}/{desc.default_repo_id}"
        name_cell = f"**{_link(display_name, repo_url)}**"
    else:
        name_cell = f"**{_escape_markdown_cell(display_name)}**"

    # Assign an anchor to the model ID so recommended models can link to it directly
    model_id_slug = _slugify(model_id)
    id_cell = f'<a id="{model_id_slug}"></a>`{model_id}`'

    backends = _format_backends(desc)
    specs = getattr(desc, "specs", None)

    has_tlt = "ThresholdProvider" in desc.capabilities
    tlt_val = "✔️" if has_tlt else "—"

    recommended = _format_recommended(desc)

    columns = [name_cell, id_cell, backends]
    if show_params:
        columns.append(_format_param_count(getattr(specs, "param_count", None) if specs else None))
    if show_tags:
        columns.append(_format_tag_count(specs))
    if show_dates:
        columns.append(_format_dates(specs))
    columns.extend([tlt_val, recommended])

    return "| " + " | ".join(columns) + " |"


def _format_family_notes(family_models: list[vibe.ModelDescriptor]) -> list[str]:
    """Render ModelNotes for a family beneath its table without crowding table columns."""
    visible_blocks: list[str] = []
    tech_bullets: list[str] = []

    for desc in family_models:
        notes = getattr(desc, "notes", ()) or ()
        for note in notes:
            level_val = getattr(note.level, "value", str(note.level)).lower()
            name = _escape_markdown_cell(desc.identity.display_name)
            title = _escape_markdown_cell(note.title)
            msg = note.message.replace("\n", " ")

            if level_val == "technical":
                tech_bullets.append(f"- **{name} – {title}:** {msg}")
            elif level_val == "caveat":
                visible_blocks.extend(
                    [
                        "> [!IMPORTANT]",
                        f"> **{name} – {title}:** {msg}",
                        "",
                    ]
                )
            else:
                visible_blocks.extend(
                    [
                        "> [!NOTE]",
                        f"> **{name} – {title}:** {msg}",
                        "",
                    ]
                )

    out = list(visible_blocks)
    if tech_bullets:
        out.extend(
            [
                "<details><summary>Technical Notes</summary>",
                "",
                *tech_bullets,
                "",
                "</details>",
                "",
            ]
        )
    return out


def build_markdown() -> str:
    descriptors = [
        desc
        for desc in vibe.describe_all()
        if desc.output.kind == OutputKind.TAGS and not desc.identity.model_id.startswith("generic-timm")
    ]
    descriptors.sort(key=lambda d: d.identity.model_id)

    grouped: dict[str, list[vibe.ModelDescriptor]] = defaultdict(list)
    for desc in descriptors:
        grouped[desc.family_name].append(desc)

    sorted_families = sorted(grouped.keys())

    lines = [
        "# HyVis - Supported Models",
        "",
        f"This file is generated by [{_code('gen_supported_models.py')}](.github/scripts/gen_supported_models.py).",
        "",
        f"Total models: {len(descriptors)}.",
        "",
        "The currently supported models are trained with exclusive focus on illustrations and artwork.",
        "Performance will naturally degrade when processing photographic or real-world content, though results may still be usable.",
        "Please open an issue if you know of any models and want HyVis to support them.",
        "",
        "> [!IMPORTANT]",
        "> If you plan on using any model from the AnimeTimm family, please read this section beforehand: [Hugging Face Gated Repositories](#hugging-face-gated-repositories-animetimm-models)",
        "",
        "## Table of Contents",
        "",
        "- [Recommended Models](#recommended-models)",
        "  - [Danbooru Taggers](#danbooru-taggers)",
        "  - [e621 Taggers](#e621-taggers)",
        "  - [Hugging Face Gated Repositories (AnimeTimm Models)](#hugging-face-gated-repositories-animetimm-models)",
        "  - [Special Mentions](#special-mentions)",
    ]

    for family_name in sorted_families:
        count = len(grouped[family_name])
        slug = _slugify(family_name)
        lines.append(f"- [{family_name} ({count} model{'s' if count != 1 else ''})](#{slug})")

    lines.append("")
    lines.append("---")
    lines.append("")

    # Recommended Models Section
    lines.extend(
        [
            "## Recommended Models",
            "",
            "### Danbooru Taggers",
            "",
            "| Model Name | Model ID | Description |",
            "| :--- | :--- | :--- |",
            f"| **WD Eva02 Large v3** | [{_code('wd-eva02-large-v3')}](#{_slugify('wd-eva02-large-v3')}) | Good ol' reliable. With a bit of emphasis on old though. |",
            f"| **WD SwinV2 v3** | [{_code('wd-swinv2-v3')}](#{_slugify('wd-swinv2-v3')}) | Like WD Eva02 Large v3: Good ol' reliable - but roughly 2x lighter. |",
            f"| **AnimeTimm CaFormer B36** | [{_code('at-caformer-b36-dbv4-full')}](#{_slugify('at-caformer-b36-dbv4-full')}) | Lightweight option with an updated dataset. A tiny bit heavier than SwinV2 |",
            f"| **AnimeTimm Eva02 Large Patch14 448** | [{_code('at-eva02-large-patch14-448-dbv4-full')}](#{_slugify('at-eva02-large-patch14-448-dbv4-full')}) | As heavy as WD Eva02 Large v3, but with updated data. |",
            f"| **AnimeTimm ConvNeXtV2 Huge** | [{_code('at-convnextv2-huge-dbv4-full')}](#{_slugify('at-convnextv2-huge-dbv4-full')}) | Heaviest & Largest available danbooru tagger model. Requires a minimum of 6GB RAM/VRAM at batch size 1. PyTorch only. |",
            f"| **PixAI Tagger v1.0** | [{_code('pixai-tagger-v1.0')}](#{_slugify('pixai-tagger-v1.0')}) | As of September 2026 the latest danbooru tagger with ~30.8k tags and data cutoff in May 2026. *On benchmarks* (see HF repo) it beats any AnimeTimm model, meaning it is likely the currently best available danbooru tagger (except in speed). Requires minimum 4GB RAM/VRAM free to run. PyTorch only. |",
            "",
            "> Newer and/or larger models do not automatically guarantee better accuracy.",
            "",
            "### e621 Taggers",
            "",
            "| Model Name | Model ID | Description |",
            "| :--- | :--- | :--- |",
            f"| **Hydra 3.5** | [{_code('hydra-3.5')}](#{_slugify('hydra-3.5')}) | The successor to [JTP-3](#{_slugify('jtp-3')}), the only supported models that output e621 tags, and the latest and possibly best to do so, too "
            + f"(with a special exception being [{_code('taggerine')}](#{_slugify('special-mentions')})). PyTorch only. |",
            "",
            "### Hugging Face Gated Repositories (AnimeTimm Models)",
            "",
            "AnimeTimm (`at-`) models are hosted in gated repositories. For automatic downloading via hyvis (leaving the source empty), you must link a Hugging Face account, accept the repository access prompt, and set your User Access Token to the `HF_TOKEN` environment variable.  \n",
            "There is currently no config option to set your HF token (but maybe soon™️), and the UI doesn't expose an option either, so environment variable is currently the only way besides logging into your HuggingFace account with the hf-cli ",
            "",
            "> [!NOTE]",
            "> Requesting access explicitly shares your email address with the repository owner. If you prefer to avoid this, maybe you can find a kind soul who will reupload the model.",
            ">",
            "> This person has mirrored the most notable models in public repositories: <https://huggingface.co/Mooshie>. You can use the `source` config option to point to these public repositories instead of the gated ones.",
            '> Example: `source = "Mooshie/caformer_b36.dbv4-full"`',
            "",
            "### Special Mentions",
            "",
            "| Model Name | Model ID | Description |",
            "| :--- | :--- | :--- |",
            f"| **Taggerine** | [{_code('taggerine')}](#{_slugify('taggerine')}) | A large (min. 6GB RAM/VRAM required by default) with the most tags trained out of any supported model (74 625) that outputs *both* Danbooru AND E621 tags (e621 tags take precedence). "
            + "<br /> I haven't really tested this, it's likely inaccurate compared to the rest but being able to output so many tags may just be what you want. |",
            "",
            "---",
            "",
        ]
    )

    lines.extend(
        [
            "### Legend",
            "",
            "- **Model Name:** Just a human-friendly display name. Click it to go to a model's source HuggingFace repository.",
            "- **Model ID:** Unique identifier to use in HyVis config to select which model to run.",
            "- **Backends:** ![ONNX](https://img.shields.io/badge/-%23005C99?logo=onnx&logoColor=white) = ONNX | ![PyTorch](https://img.shields.io/badge/-%23EE4C2C?logo=pytorch&logoColor=white) = PyTorch",
            "- **TLT (Tag-Level Thresholds):** Indicates support for calibrated per-tag decision thresholds.",
            "- **Recommended:** Model author or community recommended baseline threshold and category overrides.",
            "",
        ]
    )

    # Generate Table Sections
    for family_name in sorted_families:
        family_models = sorted(
            grouped[family_name],
            key=lambda d: d.identity.display_name.lower() or d.identity.model_id,
        )

        show_params = any(getattr(getattr(d, "specs", None), "param_count", None) is not None for d in family_models)
        show_tags = any(_extract_total_tags(getattr(d, "specs", None)) is not None for d in family_models)
        show_dates = any(
            getattr(getattr(d, "specs", None), "cutoff_date", None) is not None
            or getattr(getattr(d, "specs", None), "release_date", None) is not None
            for d in family_models
        )

        headers = ["Model Name", "Model ID", "Backends"]
        aligns = [":---", ":---", ":---"]
        if show_params:
            headers.append("Params")
            aligns.append(":---:")
        if show_tags:
            headers.append("Tags")
            aligns.append(":---:")
        if show_dates:
            headers.append("Dates")
            aligns.append(":---")
        headers.extend(["[TLT](#legend)", "[Recommended](#legend)"])
        aligns.extend([":---:", ":---"])

        lines.extend(
            [
                f"## {family_name}",
                "",
                "| " + " | ".join(headers) + " |",
                "| " + " | ".join(aligns) + " |",
            ]
        )

        for desc in family_models:
            lines.append(
                _format_model_row(
                    desc,
                    show_params=show_params,
                    show_tags=show_tags,
                    show_dates=show_dates,
                )
            )

        lines.append("")
        lines.extend(_format_family_notes(family_models))

        lines.extend([""])

    lines.extend(
        [
            "<details><summary>Experimental/Unsupported</summary>",
            "",
            "It is possible to set `source` in the config to a HuggingFace repo ID, and model_id to: `generic-timm-tags`.",
            "This feature is completely untested and unsupported, but in theory it will allow you to use any model from Huggingface, ",
            "so long as it is compatible with the `timm` library, which would handle all the architecture stuff. ",
            "This would be useful when attempting to use custom models not directly supported by HyVis and exposed as model ID.",
            "I believe this to be a handy feature and would allow the model support to go with the times without requiring a HyVis update. ",
            "If you decide to try it out and encounter issues, please open an issue - ",
            "However I cannot promise fixes on this since, at least at the time of writing this, I am not really interested in messing with this.",
            "</details>",
            "",
        ]
    )

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    OUTPUT_PATH.write_text(build_markdown(), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
