# Verifies: REQ-SG-051 (placeholder folders come from SHOWGRAB_PLACEHOLDER_DIRS,
#   empty/unset = off, malformed = error), REQ-SG-052 (a placeholder folder is
#   removed only when Jellyfin has a real, non-placeholder film with the
#   folder's [tmdbid-N]), REQ-SG-053 (a folder holding anything but
#   placeholder/metadata files is never removed, only reported), REQ-SG-054
#   (after removing, Jellyfin is told the paths are gone and Watch Order is
#   asked to re-match; a missing plugin is not an error), REQ-SG-055 (dry-run
#   removes nothing and reports what it would remove; the job never raises
#   and logs only when something happened).
# Scenario: real temp folders, a fake Jellyfin over httpx.MockTransport, and
#   a real in-memory activity log.

import json
from datetime import datetime, timezone

import httpx
import pytest

from showgrab.adapters.jellyfin import JellyfinLibrary
from showgrab.extras.placeholders import (
    find_placeholders,
    placeholder_dirs_from_env,
    run_cleanup,
)
from showgrab.service.placeholder_job import run_placeholder_job
from showgrab.store.activity_store import ActivityLogStore
from showgrab.store.db import init_db, make_engine, make_session_factory

NOW = datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc)

SPIDER = "Spider-Man (2002) [tmdbid-557]"
IRON = "Iron Man (2008) [tmdbid-1726]"


def movie(tmdb, path, placeholder=False):
    return {"Name": "x", "ProviderIds": {"Tmdb": tmdb}, "Path": path, "IsPlaceHolder": placeholder}


class FakeJellyfin:
    def __init__(self, items, watch_order_status=204):
        self.items = items
        self.watch_order_status = watch_order_status
        self.deleted_reports = []
        self.watch_order_refreshes = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Items":
            assert request.url.params["CollapseBoxSetItems"] == "false"
            return httpx.Response(200, json={"Items": self.items})
        if request.url.path == "/Library/Media/Updated":
            self.deleted_reports.append(json.loads(request.content))
            return httpx.Response(204)
        if request.url.path == "/WatchOrder/Refresh":
            self.watch_order_refreshes += 1
            return httpx.Response(self.watch_order_status)
        return httpx.Response(404)

    def library(self) -> JellyfinLibrary:
        client = httpx.Client(transport=httpx.MockTransport(self.handler), base_url="http://jf")
        return JellyfinLibrary("http://jf", "k", client=client)


def make_stub(root, name, extra_files=()):
    folder = root / name
    folder.mkdir()
    (folder / f"{name}.disc").write_text("")
    for f in extra_files:
        (folder / f).write_text("x")
    return folder


def activity():
    engine = make_engine(":memory:")
    init_db(engine)
    return ActivityLogStore(make_session_factory(engine))


def test_env_parsing(monkeypatch):
    monkeypatch.delenv("SHOWGRAB_PLACEHOLDER_DIRS", raising=False)
    assert placeholder_dirs_from_env() == []
    monkeypatch.setenv("SHOWGRAB_PLACEHOLDER_DIRS", '["/placeholders", " "]')
    assert placeholder_dirs_from_env() == ["/placeholders"]
    monkeypatch.setenv("SHOWGRAB_PLACEHOLDER_DIRS", '"/placeholders"')
    with pytest.raises(ValueError):
        placeholder_dirs_from_env()


def test_only_tagged_folders_are_placeholders(tmp_path):
    make_stub(tmp_path, SPIDER)
    (tmp_path / "Some Film (2001)").mkdir()
    (tmp_path / "loose.disc").write_text("")
    assert [(p.tmdb_id, p.name) for p in find_placeholders(str(tmp_path))] == [("557", SPIDER)]


def test_removes_placeholder_once_real_film_exists(tmp_path):
    make_stub(tmp_path, SPIDER)
    make_stub(tmp_path, IRON)
    fake = FakeJellyfin([
        movie("557", "/media2/Spider-Man.2002.1080p/Spider-Man.2002.1080p.mkv"),
        movie("557", f"/media2/_ph/{SPIDER}/{SPIDER}.disc", placeholder=True),
        movie("1726", f"/media2/_ph/{IRON}/{IRON}.disc", placeholder=True),
    ])

    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=False)

    assert [p.name for p in result.removed] == [SPIDER]
    assert not (tmp_path / SPIDER).exists()
    assert (tmp_path / IRON).exists()  # only a placeholder of its own: kept
    assert fake.deleted_reports == [
        {"Updates": [{"Path": f"/media2/_ph/{SPIDER}", "UpdateType": "Deleted"}]}
    ]
    assert fake.watch_order_refreshes == 1 and result.watch_orders_refreshed


def test_placeholder_alone_is_not_a_real_film(tmp_path):
    make_stub(tmp_path, SPIDER)
    fake = FakeJellyfin([movie("557", f"/media2/_ph/{SPIDER}/{SPIDER}.disc", placeholder=False)])
    # IsPlaceHolder missing/false, but the .disc path still marks it as one.
    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=False)
    assert not result.has_news
    assert (tmp_path / SPIDER).exists()
    assert fake.deleted_reports == [] and fake.watch_order_refreshes == 0


def test_folder_with_a_video_is_never_removed(tmp_path):
    make_stub(tmp_path, SPIDER, extra_files=["Spider-Man.2002.mkv"])
    fake = FakeJellyfin([movie("557", "/media2/real/Spider-Man.mkv")])
    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=False)
    assert result.removed == []
    assert result.kept_unsafe and "Spider-Man.2002.mkv" in result.kept_unsafe[0][1]
    assert (tmp_path / SPIDER).exists()


def test_metadata_files_next_to_the_stub_are_fine(tmp_path):
    make_stub(tmp_path, SPIDER, extra_files=["movie.nfo", "poster.jpg"])
    fake = FakeJellyfin([movie("557", "/media2/real/Spider-Man.mkv")])
    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=False)
    assert [p.name for p in result.removed] == [SPIDER]


def test_dry_run_removes_nothing(tmp_path):
    make_stub(tmp_path, SPIDER)
    fake = FakeJellyfin([movie("557", "/media2/real/Spider-Man.mkv")])
    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=True)
    assert [p.name for p in result.would_remove] == [SPIDER] and result.removed == []
    assert (tmp_path / SPIDER).exists()
    assert fake.deleted_reports == [] and fake.watch_order_refreshes == 0


def test_missing_watch_order_plugin_is_not_an_error(tmp_path):
    make_stub(tmp_path, SPIDER)
    fake = FakeJellyfin([movie("557", "/media2/real/Spider-Man.mkv")], watch_order_status=404)
    result = run_cleanup([str(tmp_path)], fake.library(), dry_run=False)
    assert result.removed and not result.watch_orders_refreshed and not result.errors


def test_job_logs_only_when_something_happened(tmp_path):
    log = activity()
    make_stub(tmp_path, IRON)
    fake = FakeJellyfin([movie("1726", f"/x/{IRON}/{IRON}.disc", placeholder=True)])
    run_placeholder_job(dirs=[str(tmp_path)], jellyfin=fake.library(), activity_log=log, dry_run=False, now=NOW)
    assert log.recent(limit=5) == []

    make_stub(tmp_path, SPIDER)
    fake.items.append(movie("557", "/media2/real/Spider-Man.mkv"))
    run_placeholder_job(dirs=[str(tmp_path)], jellyfin=fake.library(), activity_log=log, dry_run=False, now=NOW)
    records = log.recent(limit=5)
    assert len(records) == 1 and records[0].ok
    assert SPIDER in records[0].summary
    assert records[0].details["placeholders_removed"] == [SPIDER]


def test_job_never_raises_and_deletes_nothing_when_jellyfin_is_down(tmp_path):
    log = activity()
    make_stub(tmp_path, SPIDER)

    def down(request):
        raise httpx.ConnectError("refused")

    client = httpx.Client(transport=httpx.MockTransport(down), base_url="http://jf")
    lib = JellyfinLibrary("http://jf", "k", client=client)
    assert run_placeholder_job(dirs=[str(tmp_path)], jellyfin=lib, activity_log=log, dry_run=False, now=NOW) is None
    assert (tmp_path / SPIDER).exists()
    records = log.recent(limit=5)
    assert len(records) == 1 and not records[0].ok and "failed" in records[0].summary


def test_job_is_off_without_dirs():
    log = activity()
    lib = FakeJellyfin([]).library()
    assert run_placeholder_job(dirs=[], jellyfin=lib, activity_log=log, dry_run=False, now=NOW) is None
    assert log.recent(limit=5) == []
