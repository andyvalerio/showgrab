"""Runs the placeholder-cleanup extra after each poll (REQ-SG-051..055) and
records what it did in the activity log.

Never raises: a failing extra must not stop the poll loop it rides on, the
same rule as REQ-SG-032 for the poll itself."""

from __future__ import annotations

from datetime import datetime

from ..adapters.jellyfin import JellyfinLibrary
from ..extras.placeholders import CleanupResult, run_cleanup
from ..store.activity_store import ActivityLogStore


def run_placeholder_job(
    *,
    dirs: list[str],
    jellyfin: JellyfinLibrary,
    activity_log: ActivityLogStore,
    dry_run: bool,
    now: datetime,
) -> CleanupResult | None:
    if not dirs:
        return None
    try:
        result = run_cleanup(dirs, jellyfin, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 - see module docstring
        _safe_record(activity_log, now, dry_run, ok=False,
                     summary=f"placeholder cleanup failed: {exc}", details={"error": str(exc)})
        return None

    if result.has_news:
        _safe_record(
            activity_log,
            now,
            dry_run,
            ok=not result.errors,
            summary=summarize(result),
            details={
                "placeholders_removed": [p.name for p in result.removed],
                "placeholders_would_remove": [p.name for p in result.would_remove],
                "placeholders_kept": [f"{p.name}: {why}" for p, why in result.kept_unsafe],
                "errors": result.errors,
                "watch_orders_refreshed": result.watch_orders_refreshed,
            },
        )
    return result


def summarize(result: CleanupResult) -> str:
    parts = []
    if result.removed:
        parts.append("removed " + _names(result.removed))
    if result.would_remove:
        parts.append("would remove (dry-run) " + _names(result.would_remove))
    if result.kept_unsafe:
        parts.append("kept " + ", ".join(f"{p.name} ({why})" for p, why in result.kept_unsafe))
    if result.errors:
        parts.append("errors: " + "; ".join(result.errors))
    return "placeholders: " + " | ".join(parts)


def _names(placeholders) -> str:
    return ", ".join(p.name for p in placeholders)


def _safe_record(activity_log, now, dry_run, *, ok, summary, details) -> None:
    try:
        activity_log.record(now, dry_run=dry_run, ok=ok, summary=summary, details=details)
    except Exception:  # noqa: BLE001
        pass
