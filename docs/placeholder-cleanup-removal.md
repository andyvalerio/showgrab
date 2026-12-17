# Removing the placeholder-cleanup extra

The placeholder cleanup (REQ-SG-051..055, released in 0.4.0) is a
deliberate hack. It has nothing to do with showgrab's real job (RSS ->
qBittorrent for TV). It was added on 2026-12-17 for one personal use, a
Marvel rewatch in Jellyfin driven by the Watch Order plugin, only because
showgrab already polls Jellyfin on a schedule inside the cluster. Remove it
once that rewatch is over, or once the Watch Order plugin prefers real files
over `.disc` placeholders by itself (today it takes the first item with a
matching TMDb id).

## What it consists of

Everything was added in a single commit, `83af825` ("Optional extra: remove
Jellyfin placeholders once the real film arrives"):

| Piece | Location |
|---|---|
| Cleanup logic | `src/showgrab/extras/` (whole package) |
| Per-poll job + activity-log record | `src/showgrab/service/placeholder_job.py` |
| Hook into the poll | `src/showgrab/service/__main__.py`: `placeholder_dirs_from_env()` at startup and the `run_placeholder_job(...)` call after `run_poll(...)` |
| Jellyfin calls it uses | `src/showgrab/adapters/jellyfin.py`: `MovieIndex`, `_provider_id`, `movie_tmdb_index`, `report_deleted`, `refresh_watch_orders` (nothing else in showgrab uses them) |
| Tests | `tests/unit/test_placeholders.py` |
| Docs | README "Placeholder cleanup (optional)" section and the `SHOWGRAB_PLACEHOLDER_DIRS` row of the config table; "Phase 7" in `docs/requirements.md`; this file |

The same commit also bumped the version to 0.4.0. Leave that alone.

It is switched on from the deployment, not from here. In the home-server
repo, commit `4f32cc4` ("showgrab: enable placeholder cleanup for the Marvel
watch order") added:

- `apps/showgrab/deployment.yaml`: the `SHOWGRAB_PLACEHOLDER_DIRS` env var and
  the `/placeholders` volume mount
- `apps/showgrab/pvc.yaml`: the `showgrab-placeholders` PVC
- `overlays/prod/showgrab/pv.yaml`: the `showgrab-placeholders` PV
  (hostPath `/media/expansion/movies/_Marvel placeholders`)

## How to remove it

1. **home-server first:** `git revert 4f32cc4`, push. Argo CD restarts
   showgrab without the mount and the env var; with no folders configured the
   extra does nothing (REQ-SG-051). The PV has `Retain`, so the folder on
   disk is untouched; delete the PV object by hand if Argo leaves it.
2. **Then showgrab:** `git revert 83af825` but keep the version lines,
   delete this file, bump the version, publish a release.

Step 2 alone, without step 1, is also safe: the env var is then simply
ignored.

Neither step touches the placeholder folders themselves or the watch order in
Jellyfin. After removal nothing deletes placeholders any more, so either
delete `/media/expansion/movies/_Marvel placeholders` or remove each
placeholder by hand when its film arrives.

## Not part of the hack

`af1f418` (0.3.0, the `Authorization: MediaBrowser Token` header) is a real
fix: Jellyfin 12 rejects the old `X-Emby-Token` header. Keep it.
