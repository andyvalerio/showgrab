"""Placeholder cleanup (REQ-SG-051..055).

A stopgap hack: remove it at the end of the Marvel rewatch.
See docs/placeholder-cleanup-removal.md.

Jellyfin can list a film you don't have yet through an empty `.disc` stub
(https://jellyfin.org/docs/general/server/media/placeholders). Watch-order
plugins then show it in its place. Once the real film is in the library the
stub has to go: two items with one TMDb id is ambiguous, and the Watch Order
plugin takes whichever it finds first.

This removes a stub folder once Jellyfin has a real file with the same TMDb
id. The TMDb id comes from the folder's name, in Jellyfin's own naming form
`Title (Year) [tmdbid-12345]`, so nothing else has to be kept in sync.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field

from ..adapters.jellyfin import JellyfinLibrary

ENV_VAR = "SHOWGRAB_PLACEHOLDER_DIRS"

_TMDB_IN_NAME = re.compile(r"\[tmdbid-(\d+)\]", re.IGNORECASE)

# What a placeholder folder may hold: the stub itself plus what Jellyfin or a
# metadata tool might write next to it. Anything else (a video, a subfolder)
# means a real film was put there, and the folder is left alone.
_SAFE_SUFFIXES = (".disc", ".nfo", ".jpg", ".jpeg", ".png", ".webp", ".tbn")


@dataclass
class Placeholder:
    tmdb_id: str
    path: str  # showgrab's own view of the folder

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


@dataclass
class CleanupResult:
    removed: list[Placeholder] = field(default_factory=list)
    would_remove: list[Placeholder] = field(default_factory=list)  # dry-run
    kept_unsafe: list[tuple[Placeholder, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    watch_orders_refreshed: bool = False

    @property
    def has_news(self) -> bool:
        return bool(self.removed or self.would_remove or self.kept_unsafe or self.errors)


def placeholder_dirs_from_env() -> list[str]:
    """REQ-SG-051: a JSON list of folders, e.g. '["/placeholders"]'. Empty or
    unset turns the feature off. Deployment configuration, like the DB path:
    the folders are whatever the container has mounted."""
    raw = os.environ.get(ENV_VAR, "").strip()
    if not raw:
        return []
    value = json.loads(raw)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{ENV_VAR} must be a JSON list of paths, got {raw!r}")
    return [v for v in value if v.strip()]


def find_placeholders(root: str) -> list[Placeholder]:
    """Folders directly under root whose name carries a [tmdbid-N] tag."""
    found = []
    with os.scandir(root) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            match = _TMDB_IN_NAME.search(entry.name)
            if match:
                found.append(Placeholder(tmdb_id=match.group(1), path=entry.path))
    return sorted(found, key=lambda p: p.name)


def unsafe_reason(folder: str) -> str | None:
    """None when the folder holds only placeholder/metadata files (REQ-SG-053)."""
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                return f"contains {entry.name!r}, which is not a plain file"
            if not entry.name.lower().endswith(_SAFE_SUFFIXES):
                return f"contains {entry.name!r}, which is not a placeholder or metadata file"
    return None


def run_cleanup(dirs: list[str], jellyfin: JellyfinLibrary, *, dry_run: bool) -> CleanupResult:
    """REQ-SG-052..055. Raises JellyfinError when Jellyfin can't be asked:
    without its answer nothing may be deleted."""
    result = CleanupResult()
    if not dirs:
        return result

    index = jellyfin.movie_tmdb_index()

    deleted_jellyfin_paths: list[str] = []
    for root in dirs:
        try:
            placeholders = find_placeholders(root)
        except OSError as exc:
            result.errors.append(f"cannot read {root}: {exc}")
            continue
        for placeholder in placeholders:
            if placeholder.tmdb_id not in index.real:
                continue
            reason = unsafe_reason(placeholder.path)
            if reason is not None:
                result.kept_unsafe.append((placeholder, reason))
                continue
            if dry_run:
                result.would_remove.append(placeholder)
                continue
            try:
                shutil.rmtree(placeholder.path)
            except OSError as exc:
                result.errors.append(f"cannot remove {placeholder.path}: {exc}")
                continue
            result.removed.append(placeholder)
            # Jellyfin's path is the stub file; report its folder, the same
            # unit that was removed here.
            for stub in index.placeholders.get(placeholder.tmdb_id, []):
                deleted_jellyfin_paths.append(os.path.dirname(stub) or stub)

    if result.removed:
        jellyfin.report_deleted(sorted(set(deleted_jellyfin_paths)))
        result.watch_orders_refreshed = jellyfin.refresh_watch_orders()
    return result
