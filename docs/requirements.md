# showgrab requirements (REQ-SG-*)

Every feature is traceable to a requirement here, and every test file header
names the REQ-SG IDs it verifies (see the testing mandate in the architecture
doc). IDs are stable once assigned; new work appends.

Quality tiers referenced below: `SD (480p) < 720p < 1080p < 2160p`. A `REMUX`
release ranks a half-step **above** its plain resolution.

## Phase 1 — core engine (headless)

### Release title parsing

- **REQ-SG-001** — MUST identify an episode from a feed item as
  `(show_id, season, episode)`, taking `show_id` from the feed's `tv:show_id`
  and `season`/`episode` from the `SxxEyy` token in the raw title
  (case-insensitive, 1–2 digits each).
- **REQ-SG-002** — MUST parse the quality tier from the raw title
  (`2160p`/`4K`/`UHD` → 2160; `1080p` → 1080; `720p` → 720; `480p`/`SD` → SD)
  and MUST flag `REMUX` and `REPACK` tokens (case-insensitive), independently
  of the tier.
- **REQ-SG-003** — MUST extract an embedded 4-digit year (e.g. "Avatar The
  Last Airbender **2024** S01E01") when present, without mistaking a resolution
  (e.g. `2160p`) for a year. The year is informational (remake disambiguation).
- **REQ-SG-004** — When no quality tier can be parsed, the release MUST be
  marked unparsable (tier = none) and MUST NOT be assigned a guessed tier.

### Quality ranking & preference scoring

- **REQ-SG-005** — MUST rank releases by distance from a configured
  **preferred quality**, breaking ties toward the **lower** tier. A plain
  release at tier T MUST rank closer to preferred=T than a `REMUX` at tier T.
- **REQ-SG-006** — Given a set of variants for one episode, MUST select the
  best variant as the minimum by `(distance_to_preferred, rank)`.

### Feed parsing

- **REQ-SG-007** — MUST parse the showRSS namespaced RSS into feed items,
  extracting `tv:show_id`, `tv:external_id` (TVmaze id, may be absent),
  `tv:show_name`, `tv:episode_id`, `tv:raw_title`, the magnet link, and
  `pubDate`. Malformed/incomplete items MUST be skipped, not crash the parse.

### Decision engine

- **REQ-SG-008** — On first sight of an episode, if the media-library check
  reports it already present, the episode MUST be marked `skipped-have` and
  produce no download.
- **REQ-SG-009** — On first sight, if the episode's air date is older than the
  configured `old_cutoff` (default 180 days), it MUST be marked `skipped-old`
  and MUST emit exactly one notify event.
- **REQ-SG-010** — On first sight, if no air date can be resolved (no metadata
  match), the episode MUST be marked `needs-attention` and emit one notify
  event; it MUST NOT be downloaded.
- **REQ-SG-011** — An episode past the gates MUST wait until either the
  preferred quality is offered or `wait_hours` (default 6 h) has elapsed since
  first sight, then grab the best-scoring available variant (one grab action).
- **REQ-SG-012** — Within `swap_window` (default 7 days) of the grab, if a
  strictly better-scoring variant appears, the engine MUST emit a swap action
  (delete-with-files old + add new) and a notify event; after the window the
  episode settles and no longer swaps.
- **REQ-SG-013** — A `REPACK` of the currently-chosen tier within the swap
  window MUST trigger a replace even when the tier is unchanged.
- **REQ-SG-014** — All decisions MUST be idempotent against the ledger:
  re-running a poll over the same feed items produces no duplicate actions or
  duplicate notify events.

### CLI

- **REQ-SG-015** — MUST provide a `--dry-run` CLI that parses a feed (URL or
  file) and prints the decision for each episode without performing downloads.

## Phase 2 — adapters

Credentials (qBittorrent user/pass, Jellyfin API key, SMTP user/pass) are
always supplied by the caller via config objects/env — no adapter ever
hardcodes or guesses a secret.

### qBittorrent (Downloader)

- **REQ-SG-016** — MUST authenticate against the qBittorrent WebUI API
  (cookie-based session) and add a magnet with an explicit save path (and
  optional category), with `autoTMM` disabled so the save path is honored.
  MUST accept both the legacy plain-text contract (`200` + `"Ok."`/`"Fails."`)
  and the modern one (`204` empty body on success, `401` on failure,
  `torrents/add` returning `200` with a JSON summary that can itself report
  `failure_count > 0`) — confirmed by live-testing against a real qBittorrent
  5.2.3 instance, which uses the modern contract exclusively; docs/tutorials
  describing the old contract are stale for current versions.
- **REQ-SG-017** — MUST delete a torrent **with its downloaded files** given
  an infohash (the only deletion mode this adapter exposes — showgrab never
  deletes torrents without files, since a stale torrent-only delete would
  leave an orphaned file the swap logic doesn't know about).
- **REQ-SG-018** — On a session expiry (401/403 on an authenticated request)
  MUST re-authenticate and retry the request **exactly once**; a second
  failure MUST raise, never loop.

### Jellyfin (MediaServer / LibraryChecker)

- **REQ-SG-019** — `has_episode` MUST match the series by name (matching
  case/whitespace-insensitively and ignoring a trailing `(YYYY)` disambiguator
  on either side, since showRSS and Jellyfin don't always agree on including
  it) and MUST count an episode as present only when Jellyfin reports it as an
  actual file (`LocationType: FileSystem`), not a virtual/placeholder entry
  for an unaired or missing episode.
- Transport/API failures MUST raise a typed error (`JellyfinError`), never
  silently return `False` — see REQ-SG-023, which governs how the engine
  treats that raise.

### TVmaze (MetadataResolver)

- **REQ-SG-020** — `airdate` MUST return `None` without making a network call
  when `external_id` is absent, MUST return `None` on a 404 (episode not in
  TVmaze's catalog for that show/season/number), and MUST raise a typed error
  (`TvMazeError`) on any other transport/HTTP failure — never silently return
  `None` for a transient failure (that would permanently misclassify the
  episode; see REQ-SG-023).

### Notifications (digest email)

- **REQ-SG-021** — Building a digest from a list of notify events MUST group
  them by kind (grabbed / swapped / skipped-old / needs-attention) and MUST
  produce no digest (no email sent) when the event list is empty.
- **REQ-SG-022** — The SMTP notifier MUST support both STARTTLS (explicit TLS
  on a plaintext-then-upgrade port, e.g. Gmail's 587) and implicit TLS/SSL
  (e.g. port 465), selected by config — not hardcoded to one provider's setup,
  since this is meant to work for any SMTP account after open-sourcing.

### Gate resilience

Real adapters are fallible (network blips, a restarting Jellyfin pod); the
engine's first-sight gates must not let that turn into silent data loss.

- **REQ-SG-023** — If the library check or the metadata check raises during
  the first-sight gates, the episode MUST remain (or return to) `discovered`,
  MUST NOT emit a notify event, and MUST NOT be misclassified as
  skipped/needs-attention; the same episode is re-evaluated on the next poll
  (bounded retry via the natural poll cadence, no in-process retry loop, no
  swallowing a transient failure into a wrong permanent state).

## Phase 3 — service-ification

Turns the headless engine + adapters into a runnable, persistent service: a
scheduler that polls on a cadence, settings and the ledger surviving process
restarts, real execution against qBittorrent, and a health endpoint.

### Persistence

- **REQ-SG-024** — Settings MUST persist in SQLite and seed once from
  environment variables into an empty settings table; on every subsequent
  start the DB values MUST win (env is a first-run seed, never an override
  of a user's saved edits).
- **REQ-SG-025** — The ledger MUST persist across process restarts
  (SQLite-backed) preserving every field the engine depends on (status, all
  variants, chosen infohash, `notified`, timestamps), with no change to the
  idempotency guarantees already proven for the in-memory ledger
  (REQ-SG-014): loading, planning, and saving back must round-trip losslessly.

### Save-path resolution

- **REQ-SG-028** — Resolving where a grab is saved MUST prefer the media
  server's existing **whole-series** folder for that series (via Jellyfin),
  translated through user-configured path mappings; when no such folder
  exists yet, MUST fall back to a sanitized folder name under a configured
  TV root. Path mappings and the TV root are settings, not hardcoded — this
  must work for any installation's mount layout, not just this deployment's.
  New folder names MUST follow this library's existing dot-separated
  convention (e.g. "American Dad!" -> `American.Dad`, "Doctor Who" ->
  `Doctor.Who`) — punctuation stripped, words joined by dots.
  - **Live finding (2026-07-12):** a real, messy library was found where a
    flat one-file-per-folder TV layout makes Jellyfin register individual
    episode release folders as their own bogus `Series` entries alongside
    (or instead of) the genuine series folder — "American Dad!" had six
    same-named `Series` entries, five really a single mis-parsed
    episode-release folder and only one the real series directory; "Doctor
    Who" had *only* mis-parsed release folders, no genuine series folder at
    all. Episode-count-based disambiguation does not work here: Jellyfin
    groups `/Shows/{id}/Episodes` by the show's underlying metadata
    identity, not by the specific folder item, so every duplicate — junk or
    genuine — reports the identical full episode list.
  - **Rule (Andy's correction, 2026-07-12):** judge purely by the
    **candidate folder's name**, never by querying its contents. A folder
    name carrying a release's own markers (an `SxxEyy` code, a resolution
    like `1080p`, an encode tag like `x265`/`HEVC`/`WEB-DL`) is a
    mis-registered single episode and MUST NEVER be picked as the series
    folder, regardless of how many other candidates exist. If no candidate
    survives this filter, the series is treated as not-yet-in-the-library
    (return `None`) — a fresh folder is created, never a release folder
    reused.

### Dry-run mode (the safety net replacing a dev environment)

There is no dev cluster to rehearse against (see the home-server architecture
doc) — the first production rollout instead runs with dry-run mode on, and
these requirements are what make that safe.

- **REQ-SG-026** — In dry-run mode, a poll MUST run the full engine (feed
  fetch, gates, planning) and MUST send a digest of what it *would* do
  (clearly marked as dry-run in the subject), but MUST NOT call the
  downloader and MUST NOT persist any ledger mutation — the next poll must
  see the exact same starting state and re-derive the same decisions, so
  turning dry-run off never skips or double-processes anything.
- **REQ-SG-027** — In live mode, a poll's ledger mutations MUST be persisted
  only if every action in that poll executed without error; on any execution
  error, nothing from that poll is persisted, an error notify event is sent,
  and the next poll retries from the last-known-good state. This relies on
  the already-proven idempotency of both planning (REQ-SG-014) and the
  qBittorrent adapter's add/delete calls (safe to repeat) — a known tradeoff
  of this all-or-nothing scheme is that one failing action in a large poll
  causes redundant (but harmless) re-execution of that poll's other,
  already-succeeded actions next cycle.

## Phase 6 — download follow-through

Everything above stops caring the moment a magnet is handed to qBittorrent.
A torrent with no seeders, a hash the client silently dropped, or a transfer
that simply never finishes all looked identical to a completed download: the
episode sat at `grabbed` forever and nothing ever said so.

- **REQ-SG-043** — The Downloader contract MUST expose a **batched**
  transfer-status lookup: given the infohashes currently in flight, return
  each one's progress (0.0-1.0), the client's own state string, and whether
  it is complete. One lookup per poll for every in-flight episode, never one
  call per episode.
- **REQ-SG-044** — Completion MUST be decided from `progress`/`amount_left`,
  never from qBittorrent's `state` string. The finished-but-idle state names
  changed between generations (4.x `pausedUP` became 5.x `stoppedUP`), so
  matching on state would silently mis-read one version or the other, exactly
  the class of stale-contract bug the phase-2 postmortem documents. The state
  string is carried for the digest detail only.
- **REQ-SG-045** — On every poll *after* the one that issued the grab, an
  in-flight episode's transfer MUST be checked. If it is not complete, the
  episode MUST be marked `stuck` and emit **exactly one** notify event per
  download attempt — never one per poll. (An entry reaching a state is not a
  licence to keep re-announcing it; see the `settled` regression that
  REQ-SG-021's kind list now guards against.)
- **REQ-SG-046** — `stuck` MUST NOT be terminal. A stuck transfer that later
  completes MUST return to its pre-stuck status **silently** — a finished
  download is not news — and the once-per-attempt notify budget MUST reset
  whenever a new magnet is issued (a grab or a swap), so a genuinely new
  download can alarm again.
- **REQ-SG-047** — A chosen infohash **absent** from a successful transfer
  lookup MUST be treated as stuck with a distinct detail (gone from the
  client), not as a silent incomplete. Absence is the only signal that
  distinguishes "deleted by hand / the add never really took" from "still
  downloading", so the adapter MUST NOT fabricate a 0%-complete entry for a
  hash the client did not return.
- **REQ-SG-048** — A transfer lookup that raises MUST leave every entry's
  status untouched and emit no event — the same resilience rule as
  REQ-SG-023. A qBittorrent blip must never manufacture a stuck alarm.
- **REQ-SG-049** — Additive schema changes MUST be applied to an existing
  database at startup. `create_all()` creates missing tables but never
  missing columns, so a new mapped column would otherwise leave every
  existing deployment raising "no such column" while every test still passed
  (tests build the schema from scratch each run).
- **REQ-SG-050** — Dry-run mode MUST NOT perform transfer lookups. REQ-SG-026
  is absolute about never calling the downloader, and
  `scripts/live_dry_run_test.py` enforces it with a `PoisonDownloader` that
  raises on any method call, read-only ones included. Nothing is lost: a
  dry-run poll never persists the ledger, so a stuck flag raised there could
  not survive to the next poll.

**Explicitly unchanged:** settling stays purely time-based (REQ-SG-012). An
episode whose transfer is still stuck when the swap window closes is still
marked `settled` and stops being followed — a deliberate decision, not an
oversight.

### Scheduler and health

- **REQ-SG-029** — The service MUST expose `GET /healthz` returning 200 for
  basic liveness without depending on any external service being reachable.
- **REQ-SG-030** — Shutdown MUST stop the scheduler cleanly (no orphaned
  timers/threads) without corrupting in-progress state.
- **REQ-SG-031** — Poll cadence MUST be a setting, reschedulable at runtime
  without a process restart.
- **REQ-SG-032** — An unhandled exception anywhere in a poll (a feed fetch
  timeout, an adapter bug, anything not already caught by REQ-SG-023/027)
  MUST NOT crash the scheduler or kill future polls; it is recorded to the
  activity log as a failed poll, a best-effort notification is attempted,
  and the process continues to the next scheduled poll. This generalizes the
  gate-level resilience principle (REQ-SG-023) to the whole poll cycle.

### Live verification (2026-07-12)

The mocked unit tests above prove the code does what *we assumed* the real
APIs do — not that the assumption was correct. `scripts/live_smoke_test.py`
exists specifically to close that gap: a manual, env-var-configured script
that talks to real services. Run against the actual deployment target
(qBittorrent, Jellyfin, TVmaze):

- TVmaze: `test_connection()` and a real `airdate()` lookup (Silo S03E02) —
  passed as expected, no surprises.
- Jellyfin: `test_connection()`, `has_episode()` false for a nonexistent
  series, and **true** for a real already-downloaded episode (American Dad!
  S22E10) — passed.
- qBittorrent: `test_connection()`, then a real `add_magnet()` +
  `delete_with_files()` round-trip using a legal public-domain test torrent
  (Sintel) in an isolated save path/category — **initially failed**. The
  live server (qBittorrent 5.2.3) uses response contracts different from
  what REQ-SG-016 originally assumed (see above); the adapter and its mocks
  were both updated to match reality, and the fix was re-verified live
  before being trusted. One specific magnet hash (a different, equally
  legal public-domain torrent) was separately found to get a hard `409` from
  this server for reasons unrelated to showgrab (likely a blocklist/tracker
  interaction) — noted in the script, not investigated further.
- SMTP: live-tested against Gmail (`andy@valerio.nu`, app password,
  `smtp.gmail.com:587`, STARTTLS) — `test_connection()` and a real
  `send_digest()` both passed on the first attempt, delivering an actual
  digest email. No contract surprises this time (unlike qBittorrent above).

Takeaway worth keeping in mind for every future adapter: **mocks encode
assumptions, and assumptions about a real API's exact status codes/response
bodies are exactly the kind of thing that's wrong until proven otherwise.**
Live-test before trusting, the same way this pass caught a real bug in
minutes that could otherwise have silently broken grabs in production.

**All four phase-2 adapters are now live-verified** (qBittorrent, Jellyfin,
TVmaze, SMTP/Gmail). No real credentials are stored anywhere in this repo —
they were passed as environment variables for a single manual run of
`scripts/live_smoke_test.py` and are not persisted.

## Phase 4 — web UI

Deliberately small (per the architecture doc): a dashboard, a settings page,
an activity log, and per-episode manual actions. FastAPI + Jinja2 + HTMX —
no JS framework, no build step. No auth in v1 (LAN/tailnet only, matching
every other service in this cluster); a basic-auth flag is a pre-publish
TODO, not a v1 requirement.

### Manual episode actions

These are user-decided, one-off overrides — distinct from `service/poll.py`'s
automatic engine-decided actions — living in `service/actions.py`, built on
the same `execute_actions`/`resolve_save_path` machinery so a manual action
and an automatic one share identical qBittorrent-facing behavior.

- **REQ-SG-033** — **Ignore**: MUST mark an episode terminal (`ignored`) with
  no further engine action ever, and MUST suppress any future notify event
  for it (setting `notified=True` at the same time it's ignored) — a
  deliberate user decision should never later show up in a digest as if it
  were a surprise.
- **REQ-SG-034** — **Retry**: MUST only apply to a `needs-attention` episode,
  resetting it to `discovered` (and `notified=False`) so the gates run again
  from scratch on the next poll; MUST be a no-op for any other status.
- **REQ-SG-035** — **Grab now**: MUST only apply to an episode still
  `discovered` or `waiting` with at least one known variant; MUST select the
  best-scoring variant exactly as the engine's automatic grab would
  (REQ-SG-011's scoring, not a different rule), execute it for real, and only
  update the ledger to `grabbed` if execution actually succeeded — mirroring
  REQ-SG-027's persist-only-on-success rule at the single-action scale.
  MUST NOT double-grab: applying it to an already-`grabbed`/`swapped`/
  terminal episode MUST be a no-op.
- **REQ-SG-036** — **Manual swap**: MUST only apply to a variant already
  known for that episode (never an arbitrary infohash) and different from
  the currently-chosen one; MUST execute a real delete-with-files +
  add-magnet and only update the ledger if that succeeded.

### Settings & connections

- **REQ-SG-037** — The settings page MUST read and write through the same
  `SettingsStore` the poll loop uses — there is exactly one definition of
  "current settings," never a UI-only shadow copy that could drift from what
  the scheduler is actually running with.
- **REQ-SG-038** — Each configurable adapter (qBittorrent, Jellyfin, SMTP)
  MUST have a test-connection action usable from the settings form using the
  *currently entered* values, not only the last-saved ones — so a user can
  validate new credentials before committing them.

### Dashboard & activity log

- **REQ-SG-039** — The dashboard MUST render the live ledger (via
  `LedgerStore`, not a cache) and MUST expose a manual "run poll now" that
  invokes the exact same poll function the scheduler runs on its cadence —
  never a separate, divergent code path.
- **REQ-SG-040** — The activity log page MUST render `ActivityLogStore`
  records in reverse-chronological order (most recent first).

### Phase 4 addendum — full digest visibility & dry-run email dedup

Found live in production (2026-07-12, first real dry-run poll): the
activity log only showed a one-line summary ("7 grabbed, 0 swapped") with no
way to see *which* episodes or why — the same detail that's in the digest
email was invisible in the UI. Separately: since dry-run mode never
persists (REQ-SG-026), the identical decision is re-derived every poll,
and — with no dedup — was being re-emailed every single poll too
(every 30 min by default, indefinitely, for as long as dry-run stayed on).

- **REQ-SG-041** — The activity log MUST store the exact digest body that
  would be (or was) emailed for that poll, and the activity page MUST let a
  user expand any record to see it verbatim — not just the counts.
- **REQ-SG-042** — In live mode, a digest MUST be sent every time one is
  produced (grabbed/swapped events already dedupe via ledger persistence;
  a repeating execution-error digest means a real ongoing failure and must
  keep alerting, never go silent). In dry-run mode, a digest MUST be
  suppressed (not sent) when its body is identical to the immediately
  preceding activity record's digest body — but the activity log MUST still
  record every poll regardless of whether an email was actually sent, with
  that fact visible (`emailed: true/false`).

## Phase 5 — deploy to production

No dev cluster exists; this deploys straight to the Beelink. See the
home-server repo's `docs/showgrab-architecture.md` for the full deployment
plan and the staged (dry-run first) rollout this phase follows.

- **Packaging note (found 2026-07-12):** running the actual built Docker
  image was the first time templates/static assets were exercised through a
  real `pip install` rather than a source checkout — and it broke
  (`RuntimeError: Directory '.../service/web/static' does not exist`).
  setuptools doesn't include non-`.py` files by default; every test and dev
  run imports from `src/` directly via `pythonpath`, so nothing before an
  actual image build could have caught this. Fixed via
  `[tool.setuptools.package-data]` in `pyproject.toml`. Lesson: a package
  isn't verified until something has actually installed and run the built
  artifact, not just the source tree — the same principle as live-testing
  adapters, one layer up the stack.

## Phase 7 — extras: Jellyfin placeholder cleanup

Jellyfin lists a film you don't have yet through an empty `.disc` stub, and
watch-order plugins show it in the film's place. Once the real film is in the
library the stub has to go: two items with one TMDb id is ambiguous, and the
Watch Order plugin takes whichever it finds first. Nobody should have to
delete the stub by hand, and showgrab already polls Jellyfin on a schedule.

- **REQ-SG-051** — The feature MUST be off unless `SHOWGRAB_PLACEHOLDER_DIRS`
  names at least one folder (a JSON list). A malformed value MUST stop the
  service at startup rather than fail quietly on every poll.
- **REQ-SG-052** — A placeholder is a folder directly under a configured
  folder whose name carries `[tmdbid-N]`. It MUST be removed only when
  Jellyfin has a Movie with TMDb id N that is not itself a placeholder
  (neither `IsPlaceHolder` nor a `.disc` path). Jellyfin MUST be queried with
  `CollapseBoxSetItems=false`, since Jellyfin 12 otherwise hides films that
  belong to a collection.
- **REQ-SG-053** — A placeholder folder holding anything other than the stub
  and metadata files (`.disc`, `.nfo`, images), including any subfolder or
  symlink, MUST NOT be removed; it is reported instead. If Jellyfin cannot be
  queried, nothing is removed.
- **REQ-SG-054** — After removing folders, showgrab MUST report the removed
  paths to Jellyfin (`/Library/Media/Updated`) and ask the Watch Order plugin
  to re-match (`/WatchOrder/Refresh`); the plugin being absent (404) is not an
  error.
- **REQ-SG-055** — It runs after every poll and MUST NOT raise into the poll
  loop. In dry-run mode it removes nothing and reports what it would remove.
  It writes an activity-log record only when it removed, would remove, kept,
  or failed something.

