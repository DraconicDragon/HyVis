import logging
import sys
from collections.abc import Sequence
from typing import Any

from hyvis.cli import get_version
from hyvis.logging_utils import BOLD, CYAN, DIM, GREEN, RED, YELLOW, _c, colorize_level

logger = logging.getLogger(__name__)


def _parse_version_number(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except ValueError:
        return None


# region Hydrus connection helpers


async def connect_hydrus(
    cfg: Any,
    *,
    wait_for_hydrus: bool = False,
    wait_interval: float = 5.0,
) -> tuple[Any, dict[str, str], str, str, str]:
    """
    Connect to Hydrus, verify the key, and return:
        (hydrus_client, service_name_by_key, hydrus_version, api_version, boot_time)
    Waits for Hydrus to become reachable if `wait_for_hydrus` is True; exits on auth/API errors.
    """
    from hyvis.hydrus import HydrusClient, HydrusConnectionError, HydrusError, wait_for_hydrus_reconnect

    hydrus = HydrusClient(cfg.hydrus.api_url, cfg.hydrus.api_key)

    def _exit_on_api_error(exc: HydrusError) -> None:
        original_exc: Exception | bool = getattr(exc, "original", True)
        logger.debug("Hydrus API validation failed", exc_info=original_exc)
        print(" " * 40, end="\r")

        if hasattr(exc, "status_code") and exc.status_code in (401, 403):
            print(
                _c(
                    f"ERROR: {exc}\n\nSuggestions:\n  • Your api_key appears to be unauthorized. Check your Hydrus API key settings.",
                    RED,
                ),
                file=sys.stderr,
            )
        else:
            print(_c(f"ERROR: Hydrus API error: {exc}", RED), file=sys.stderr)
        sys.exit(1)

    print(_c("Connecting to Hydrus...", DIM), end="\r", flush=True)
    try:
        hydrus.verify_connection()
    except HydrusConnectionError as exc:
        original_exc: Exception = exc.original
        logger.debug("Hydrus connection verification failed", exc_info=original_exc)
        print(" " * 40, end="\r")

        if not wait_for_hydrus:
            print(_c(f"ERROR: {exc}", RED), file=sys.stderr)
            sys.exit(1)

        print(_c(f"WARNING: {exc}", YELLOW), file=sys.stderr)
        print()
        logger.info("Hydrus unreachable at startup (%s). Waiting for connection...", original_exc)
        try:
            await wait_for_hydrus_reconnect(
                hydrus,
                wait_interval,
                resume_message="Connected successfully! Proceeding.",
            )
        except HydrusError as api_exc:
            _exit_on_api_error(api_exc)

    hydrus_version = api_version = boot_time = "unknown"

    try:
        version_info = hydrus.get_version_info()
        hydrus_version = str(
            version_info.get("hydrus_version")
            or version_info.get("client_version")
            or version_info.get("version")
            or "unknown"
        )
        api_version = str(version_info.get("api_version") or version_info.get("version") or "unknown")
    except Exception as exc:
        logger.warning("Hydrus version lookup failed: %s", exc)

    hydrus_version_number = _parse_version_number(hydrus_version)
    if hydrus_version_number is not None and hydrus_version_number >= 672:
        try:
            client_info = hydrus.get_client_info()
            boot_time_value = client_info.get("boot_time")
            if isinstance(boot_time_value, (int, float)):
                from hyvis.hydrus import format_boot_time

                boot_time = format_boot_time(float(boot_time_value))
        except Exception as exc:
            logger.warning("Hydrus client info lookup failed: %s", exc)
    else:
        boot_time = "(requires Hydrus v672+ / API v92+)"

    try:
        services = hydrus.get_services().get("services", {})
        service_name_by_key = {key: str(info.get("name", key)) for key, info in services.items()}
    except Exception as exc:
        logger.warning("Hydrus get_services failed: %s", exc)
        service_name_by_key = {}

    return hydrus, service_name_by_key, hydrus_version, api_version, boot_time


# region Confirmation screen


def print_confirmation(
    config: Any,
    file_count: int,
    extra_hash_count: int,
    force: bool,
    mode: str,
    service_name_by_key: dict[str, str],
    hydrus_version: str,
    api_version: str,
    boot_time: str,
    tag_query_counts: list[int],
    page_query_counts: list[int],
    mime_rejected: int = 0,
    rejected_mimes: set[str] | None = None,
    *,
    is_resume: bool = False,
    model_plans: list[Any] | None = None,
) -> None:
    inf = config.inference
    hydrus = config.hydrus

    mode_label = {
        "default": "Infer + Push",
        "infer_only": "Infer only  (Hydrus push skipped)",
        "dry_run": "Dry Run  (Inference active - no DB writes, Hydrus push skipped)",
    }.get(mode, mode)

    if is_resume:
        mode_label = f"{mode_label}  [RESUMING UNFINISHED RUN]"

    print()
    print(_c("  ═══ HyVis | Operation Confirmation ════════════════════════════════", BOLD, CYAN))
    print()
    print(_c("  Mode", BOLD) + f"  {_c(mode_label, YELLOW, BOLD)}")
    print()

    print(
        _c(
            f"  HyVis {get_version()} | Log level: ",
            BOLD,
        )
        + f"{colorize_level(config.hyvis.log_level, getattr(logging, config.hyvis.log_level.upper()))}"
    )
    print()

    # Hydrus
    if hydrus_version != "offline":
        print(_c(f"  Hydrus v{hydrus_version} | API v{api_version}", BOLD))
        print(f"    URL        {_c(hydrus.api_url, CYAN)}")
        print(f"    Boot time  {_c(boot_time, GREEN)}")
    else:
        print(_c("  Hydrus (Resuming offline from cached paths)", BOLD))
    print()

    # region Tag / Page Queries
    if not is_resume:
        # Tag Queries
        if hydrus.tag_queries:
            print(_c("  Tag Queries", BOLD))
            for idx, q in enumerate(hydrus.tag_queries):
                count = tag_query_counts[idx] if idx < len(tag_query_counts) else 0
                count_str = _c(f"[{count} files]", DIM)

                if q.tag_service_keys:
                    names = []
                    for key in q.tag_service_keys:
                        name = service_name_by_key.get(key, "(unknown service)")
                        names.append(f"{_c(name, BOLD, CYAN)} {_c(key, DIM)}")
                    svc = ", ".join(names)
                else:
                    svc = _c("(all known tags)", DIM)
                print(f"    service  {svc} {count_str}")

                def _format_tag(t: Any) -> str:
                    if isinstance(t, list):
                        return "(" + _c(" OR ", BOLD) + "".join(_format_tag(sub) for sub in t) + ")"
                    return str(t)

                for tag in q.tags:
                    if isinstance(tag, list):
                        separator = f"{_c(' OR ', BOLD)}"
                        joined_tags = separator.join(_format_tag(sub) for sub in tag)
                        print(f"      tag    {joined_tags}")
                    else:
                        print(f"      tag    {tag}")
            print()

        # Page Queries
        if hydrus.page_queries:
            print(_c("  Page Queries", BOLD))
            for idx, pq in enumerate(hydrus.page_queries):
                count = page_query_counts[idx] if idx < len(page_query_counts) else 0
                count_str = _c(f"[{count} files]", DIM)
                idx_str = f" (index: {pq.index})" if pq.index is not None else ""
                print(f"    page     {_c(pq.name, BOLD, CYAN)}{_c(idx_str, DIM)} {count_str}")
            print()

    # Add tags
    if hydrus.add_tags and mode == "default":
        print(_c("  Additional Tags (added after successful run)", BOLD))
        for a in hydrus.add_tags:
            names = []
            for key in a.tag_service_keys:
                name = service_name_by_key.get(key, "(unknown service)")
                names.append(f"{_c(name, BOLD, CYAN)} {_c(key, DIM)}")
            svc = ", ".join(names) if names else _c("(none)", DIM)
            cond_note = _c(" [only if tags emitted]", DIM) if a.only_if_tags_emitted else ""

            print(f"    service  {svc}{cond_note}")
            for tag in a.tags:
                print(f"      tag    {_c(tag, GREEN)}")
        print()

    # Remove tags
    if hydrus.remove_tags and mode == "default":
        print(_c("  Cleanup Tags (removed after successful run)", BOLD))
        for r in hydrus.remove_tags:
            names = []
            for key in r.tag_service_keys:
                name = service_name_by_key.get(key, "(unknown service)")
                names.append(f"{_c(name, BOLD, CYAN)} {_c(key, DIM)}")
            svc = ", ".join(names) if names else _c("(none)", DIM)
            cond_note = _c(" [only if tags emitted]", DIM) if r.only_if_tags_emitted else ""

            print(f"    service  {svc}{cond_note}")
            for tag in r.tags:
                print(f"      tag    {_c(tag, RED)}")
        print()

    # region File / Rejected count
    if mime_rejected:
        mimes_str = ", ".join(sorted(rejected_mimes)) if rejected_mimes else "unknown"
        print(f"  {_c('MIME Rejected', BOLD)}     {_c(str(mime_rejected), RED)}  {_c(f'({mimes_str})', DIM)}")

    count_col = YELLOW if file_count == 0 else GREEN
    forced_note = "  (--force: cache bypassed)" if force else ""
    extra_note = (
        f"  (+{extra_hash_count} extra hash{'es' if extra_hash_count != 1 else ''})" if extra_hash_count else ""
    )
    print(
        f"  {_c('Files to process', BOLD)}  {_c(str(file_count), count_col, BOLD)}"
        f"{_c(extra_note, DIM)}{_c(forced_note, DIM)}"
    )
    print()

    if mode != "infer_only":
        # Output services
        print(_c("  Output Tag Services (global)", BOLD))
        for svc_key in hydrus.output_tag_services.keys:
            name = service_name_by_key.get(svc_key, "(unknown service)")
            print(f"    {_c(name, BOLD, CYAN)} {_c(svc_key, DIM)}")
        print()

    # region Models
    print(_c("  Models", BOLD))
    for i, m in enumerate(inf.models, 1):
        print(f"    {i}. {_c(m.model_id, BOLD)}")
        if m.variant_id:
            print(f"       variant          {_c(m.variant_id, CYAN)}")
        print(f"       source           {m.source}")
        print(
            f"                        backend={m.backend or 'auto'}  device={m.device}  precision={m.precision}  batch={m.batch_size}"
        )
        if model_plans and (i - 1) < len(model_plans):
            plan = model_plans[i - 1]
            infer_n = len(plan.files_to_infer)
            cpu_n = len(plan.refilter_files)
            skip_n = len(plan.skip_hashes)
            print(
                f"       work plan        {_c(f'{infer_n} infer', YELLOW if infer_n else DIM)}  |  "
                f"{_c(f'{cpu_n} re-filter (cpu)', CYAN if cpu_n else DIM)}  |  "
                f"{_c(f'{skip_n} skipped', DIM)}"
            )
        # Only show output services if explicitly configured per-model
        if m.output_tag_services is not None:
            eff_svcs = config.resolved_output_tag_services(m)
            print("       output services")
            for svc_key in eff_svcs:
                name = service_name_by_key.get(svc_key, "(unknown service)")
                print(f"         {_c(name, BOLD, CYAN)} {_c(svc_key, DIM)}")
        # Format overrides with their actual values
        if m.output_filter is not None:
            overrides_strs = []
            for key in sorted(m.output_filter.model_fields_set):
                if key.startswith("_"):
                    continue
                val = getattr(m.output_filter, key)
                overrides_strs.append(f"{key}={val}")
            print(f"       output_filter    (overrides: {', '.join(overrides_strs)})")
    print()

    # region Video & Animation
    vid = config.video
    if vid.enabled:
        from hyvis.config import FRAME_CACHE_EFFORT_RANGES, LOSSLESS_CACHE_FORMATS

        print(_c("  Video & Animation", BOLD))
        print(
            f"    sampling            k={vid.density_k}  min={vid.min_frames}  max={vid.max_frames}  sparse<{vid.sparse_below_frames}"
        )
        if vid.extract_keyframes:
            print(
                f"    keyframes           enabled (max={vid.max_keyframes})  "
                + _c("[opt-in extra; skipped on intra-only & animated images]", DIM)
            )
        if vid.deduplicate_frames:
            print(f"    deduplication       enabled (threshold={vid.dedup_threshold:.3f})")
        else:
            print(f"    deduplication       {_c('disabled', DIM)}")
        if vid.threshold_adjust_value != 0.0:
            ex_after = vid.adjust_threshold(0.40)
            print(
                f"    threshold adjust    mode={vid.threshold_adjust_mode}  k={vid.threshold_adjust_value:+.2f}  "
                + _c(f"(e.g. 0.40 → {ex_after:.2f})", DIM)
            )
        uses_disk_cache = vid.frame_cache_mode == "disk" or (vid.frame_cache_mode == "auto" and len(inf.models) > 1)
        if uses_disk_cache:
            fmt_parts = [vid.frame_cache_format]
            if vid.frame_cache_format not in LOSSLESS_CACHE_FORMATS:
                fmt_parts.append(f"q={vid.frame_cache_quality}")
            if vid.frame_cache_format in FRAME_CACHE_EFFORT_RANGES:
                fmt_parts.append(f"effort={vid.frame_cache_effort}")
            print(f"    frame cache         mode={vid.frame_cache_mode} ({', '.join(fmt_parts)})")
        else:
            print(f"    frame cache         mode={vid.frame_cache_mode}")
        if len(inf.models) > 1 and vid.frame_cache_mode in ("auto", "disk"):
            print(
                _c(
                    "    note                Model 1 uses original decoded frames; subsequent models read disk-cached frames",
                    DIM,
                )
            )
        print()

    # region Output Filter
    of = config.output_filter
    print(_c("  Output Filter (global)", BOLD))
    print(f"    prefer TLT          {of.prefer_tag_level_thresholds}")
    print(f"    TLT offset          {of.tag_level_threshold_relative_offset}")
    print(f"    default threshold   {of.default_threshold}")
    print(f"    replace underscores {of.replace_underscores_with_spaces}")
    if of.category_thresholds:
        print("    category thresholds")
        for cat, cfg_ in of.category_thresholds.items():
            tlt_note = _c(" [overrides TLT]", DIM) if cfg_.override_tlt else ""
            print(f"      {cat:<14} {cfg_.threshold:.2f}{tlt_note}")
    if of.tag_thresholds:
        print("    tag thresholds")
        for tag, cfg_ in of.tag_thresholds.items():
            tlt_note = _c(" [overrides TLT]", DIM) if cfg_.override_tlt else ""
            print(f"      {tag:<24} {cfg_.threshold:.2f}{tlt_note}")
    cats = of.allowed_categories
    if cats is None:
        cats_str = "(all)"
    elif not cats:
        cats_str = "(none)"
    else:
        cats_str = ", ".join(cats)
    print(f"    allowed categories  {cats_str}")

    # region tag incl. / excl.
    if of.include_tags:
        print(_c(f"    include tags        {', '.join(of.include_tags)}", GREEN))
    if of.exclude_tags:
        print(_c(f"    exclude tags        {', '.join(of.exclude_tags)}", RED))

    print()

    if of.max_tags_per_category:
        print("    max tags / category")
        for cat, max_ in of.max_tags_per_category.items():
            print(f"      {cat:<14} {max_}")
        print()
    if of.category_tag_prefix_mapping:
        print("    category tag prefix mapping")
        for cat, prefix in of.category_tag_prefix_mapping.items():
            display_prefix = f"'{prefix}'" if prefix else _c("(none)", DIM)
            print(f"      {cat:<14} → {display_prefix}")
        print()
    if of.tag_prefix_overrides:
        print("    tag prefix overrides")
        for tag, prefix in of.tag_prefix_overrides.items():
            display_prefix = f"'{prefix}'" if prefix else _c("(none)", DIM)
            print(f"      {tag:<24} → {display_prefix}")
        print()
    if of.tag_replacements:
        print("    tag replacements")
        for src, dst in of.tag_replacements.items():
            print(f"      {src:<14} → '{dst}'")
        print()

    # Backup Reminder
    print(_c("      It is strongly recommended to create/update your Hydrus backup.", RED, BOLD))
    if mode in ("infer_only", "default"):
        print(
            _c(
                "      Tip: File paths are resolved. You may close Hydrus now to free up memory if needed.\n"
                + "             While Hydrus is closed/unreachable, no tags can be pushed to Hydrus, but inference will continue.\n"
                + "             After run completion you may run 'hyvis <config> --push-only' to push any pending tags to Hydrus.",
                YELLOW,
            )
        )
    print()


# region Run summary


def print_run_summary(
    run_status: str,
    mode: str,
    total_infer_ok: int,
    total_infer_err: int,
    total_skipped: int,
    total_push_ok: int,
    total_push_err: int,
    total_zero_tags: int = 0,
    total_files_with_tags: int = 0,
    total_refiltered: int = 0,
    total_decode_fallback: int = 0,
    failed_files: Sequence[tuple[str, str, str]] = (),
) -> None:
    total_processed = total_infer_ok + total_refiltered + total_skipped
    print()
    print(_c("  ══ Run Complete ══════════════════════════════", BOLD))
    print(f"  Status    : {_c(run_status, GREEN if run_status == 'done' else YELLOW)}")
    print(
        f"  Files     : {total_processed} total "
        f"({total_infer_ok} inferred, {total_refiltered} re-filtered (cpu), {total_skipped} skipped)"
    )
    if total_decode_fallback > 0:
        print(f"  Fallback  : {_c(f'{total_decode_fallback} file(s) decoded via FFmpeg fallback', YELLOW)}")
    if total_infer_err > 0:
        print(f"  Errors    : {_c(str(total_infer_err), RED)}")
    print(f"  Output    : {total_files_with_tags} with tags, {total_zero_tags} with zero tags")

    if mode == "dry_run":
        push_summary = "Dry run (0 tags pushed, 0 DB writes)"
        print(f"  Push      : {_c(push_summary, DIM)}")
    elif mode == "infer_only":
        push_summary = "Skipped (--infer-only, tags queued in DB)"
        print(f"  Push      : {_c(push_summary, DIM)}")
    elif mode == "default":
        err_str = f", {total_push_err} errors" if total_push_err else ""
        push_summary = f"{total_push_ok} files pushed{err_str}"
        print(f"  Push      : {push_summary}")
        if total_push_err:
            print(_c("  Tip: Run 'hyvis <config> --push-only' to retry failed pushes and process cleanups.", DIM))

    if failed_files:
        print()
        print(_c(f"  Failed / Broken Files ({len(failed_files)})", RED, BOLD))
        max_show = 10
        for f_hash, f_path, f_err in failed_files[:max_show]:
            path_disp = f_path or "(no path)"
            err_short = f_err if len(f_err) <= 120 else f_err[:117] + "..."
            print(f"    • {_c(f_hash[:8], DIM)}  {path_disp}")
            print(f"      {_c(err_short, RED)}")
        if len(failed_files) > max_show:
            print(
                _c(
                    f"    ... and {len(failed_files) - max_show} more "
                    "(check log file or known_files WHERE status='error').",
                    DIM,
                )
            )
    print()

    # Mirror structured run summary into the log file
    logger.info(
        "=== HyVis Run Summary ===\n"
        "  Status:    %s\n"
        "  Mode:      %s\n"
        "  Processed: %d total (%d inferred, %d re-filtered (cpu), %d skipped)\n"
        "  Fallback:  %d decoded via FFmpeg fallback\n"
        "  Output:    %d files with tags, %d zero-tag files\n"
        "  Errors:    %d inference errors\n"
        "  Push:      %s\n"
        "=========================",
        run_status,
        mode,
        total_processed,
        total_infer_ok,
        total_refiltered,
        total_skipped,
        total_decode_fallback,
        total_files_with_tags,
        total_zero_tags,
        total_infer_err,
        push_summary,
    )
