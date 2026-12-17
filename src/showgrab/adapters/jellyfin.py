"""Jellyfin API client — implements core.ledger.LibraryChecker (REQ-SG-019).

Credentials (API key) are always supplied by the caller; see
core/ledger.py:LibraryChecker for the interface this satisfies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

from ..core.paths import looks_like_release_folder

_YEAR_SUFFIX = re.compile(r"\s*\(\d{4}\)\s*$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _normalize(name: str) -> str:
    """Case/whitespace-insensitive match, ignoring a trailing (YYYY) that
    showRSS and Jellyfin don't always agree on including (REQ-SG-019)."""
    name = _YEAR_SUFFIX.sub("", (name or "").strip())
    return _NON_ALNUM.sub(" ", name.lower()).strip()


class JellyfinError(RuntimeError):
    pass


@dataclass
class MovieIndex:
    """TMDb ids of films with a real file, and the Jellyfin paths of
    placeholder items per TMDb id."""

    real: set[str] = field(default_factory=set)
    placeholders: dict[str, list[str]] = field(default_factory=dict)


def _provider_id(item: dict, name: str) -> str | None:
    for key, value in (item.get("ProviderIds") or {}).items():
        if key.lower() == name.lower() and value:
            return str(value)
    return None


class JellyfinLibrary:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"),
            # Jellyfin 12 disables the legacy X-Emby-Token header by default;
            # the MediaBrowser Authorization scheme works on 10.x and 12.x.
            headers={"Authorization": f'MediaBrowser Token="{api_key}"'},
            timeout=timeout,
        )

    def has_episode(
        self,
        show_id: str,
        external_id: str | None,
        show_name: str,
        season: int,
        episode: int,
    ) -> bool:
        try:
            series = self._find_series(show_name)
            if series is None:
                return False
            episodes = self._get_episodes(series["Id"], season)
        except httpx.HTTPError as exc:
            # Never silently return False on a transport failure — that would
            # look identical to "genuinely not in the library" to the caller.
            # The engine's gate handling (REQ-SG-023) is what decides to retry.
            raise JellyfinError(f"Jellyfin lookup failed for {show_name!r}: {exc}") from exc

        return any(
            ep.get("IndexNumber") == episode and ep.get("LocationType") == "FileSystem"
            for ep in episodes
        )

    def series_path(self, show_name: str) -> str | None:
        """The series' existing WHOLE-SERIES library folder, or None if
        there isn't one yet (REQ-SG-028 — save-path resolution then creates
        a fresh folder). Deliberately stricter than has_episode()'s
        matching: a folder whose name carries a single release's own
        markers (episode code, resolution, encode tag —
        core.paths.looks_like_release_folder) is a mis-registered
        individual episode, never the real series directory, and must
        never be reused as a save path. Live-testing found several such
        folders coexisting with the genuine one in this deployment's actual
        library (2026-07-12) — see looks_like_release_folder's docstring."""
        try:
            candidates = self._search_series(show_name)
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin series_path lookup failed for {show_name!r}: {exc}") from exc

        genuine = [
            c
            for c in candidates
            if c.get("Path") and not looks_like_release_folder(c["Path"].rsplit("/", 1)[-1])
        ]
        if not genuine:
            return None
        return min(genuine, key=lambda c: len(c["Path"]))["Path"]

    def movie_tmdb_index(self) -> MovieIndex:
        """Every Movie in the library keyed by TMDb id, split into real files
        and placeholders (REQ-SG-052). One request for the whole library.

        A placeholder is what Jellyfin itself flags IsPlaceHolder (a `.disc`
        stub, https://jellyfin.org/docs/general/server/media/placeholders);
        the `.disc` suffix check is a fallback for servers that omit the flag.
        CollapseBoxSetItems=false because Jellyfin 12 otherwise folds films
        that belong to a collection into the collection and drops them from
        the result."""
        try:
            resp = self._client.get(
                "/Items",
                params={
                    "IncludeItemTypes": "Movie",
                    "Recursive": "true",
                    "CollapseBoxSetItems": "false",
                    "Fields": "ProviderIds,Path",
                },
            )
            resp.raise_for_status()
            items = resp.json().get("Items", [])
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin movie lookup failed: {exc}") from exc

        index = MovieIndex()
        for item in items:
            tmdb = _provider_id(item, "Tmdb")
            if tmdb is None:
                continue
            path = item.get("Path") or ""
            if item.get("IsPlaceHolder") or path.lower().endswith(".disc"):
                index.placeholders.setdefault(tmdb, []).append(path)
            else:
                index.real.add(tmdb)
        return index

    def report_deleted(self, paths: list[str]) -> None:
        """Tell Jellyfin these paths are gone, so it drops the items now
        instead of at the next scheduled scan (REQ-SG-054)."""
        if not paths:
            return
        try:
            resp = self._client.post(
                "/Library/Media/Updated",
                json={"Updates": [{"Path": p, "UpdateType": "Deleted"} for p in paths]},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin media-updated report failed: {exc}") from exc

    def refresh_watch_orders(self) -> bool:
        """Ask the Watch Order plugin to re-match its orders (REQ-SG-054).
        Returns False, without raising, when the plugin isn't installed."""
        try:
            resp = self._client.post("/WatchOrder/Refresh")
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Watch Order refresh failed: {exc}") from exc
        return True

    def test_connection(self) -> bool:
        try:
            resp = self._client.get("/System/Info")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin connection test failed: {exc}") from exc
        return True

    def _find_series(self, show_name: str) -> dict | None:
        """Any single matching Series item — used by has_episode(), where it
        doesn't matter WHICH of several duplicate folder-level entries for
        the same show gets picked: Jellyfin's episode lookup is grouped by
        the show's underlying metadata identity, not by the specific item's
        id (confirmed live 2026-07-12 — querying /Shows/{id}/Episodes for
        three differently-Path'd "American Dad!" entries returned identical
        episode lists). series_path() below needs a stricter rule and does
        its own filtering on top of _search_series()."""
        matches = self._search_series(show_name)
        return matches[0] if matches else None

    def _search_series(self, show_name: str) -> list[dict]:
        """Raises httpx.HTTPError on transport failure — callers decide how
        to wrap it; never swallowed to a value indistinguishable from
        'genuinely not found' (REQ-SG-019, REQ-SG-028)."""
        resp = self._client.get(
            "/Items",
            params={
                "IncludeItemTypes": "Series",
                "Recursive": "true",
                "SearchTerm": show_name,
                "Fields": "Path",
            },
        )
        resp.raise_for_status()
        items = resp.json().get("Items", [])
        if not items:
            return []
        target = _normalize(show_name)
        return [i for i in items if _normalize(i.get("Name", "")) == target] or items

    def _get_episodes(self, series_id: str, season: int) -> list[dict]:
        resp = self._client.get(f"/Shows/{series_id}/Episodes", params={"season": season})
        resp.raise_for_status()
        return resp.json().get("Items", [])
