"""Log sources: the rotating file, Kubernetes pod logs, and the auto pick."""

import asyncio
import json
import os
from datetime import datetime, timezone
from urllib.parse import parse_qs

import httpx
import pytest

from cell_explorer_api.config import Settings
from cell_explorer_api.services import log_sources
from cell_explorer_api.services.log_sources import (
    FileLogSource,
    KubernetesLogSource,
    LogFilters,
    parse_line,
    resolve_source,
)

FILENAME = "cell-explorer.log"
NO_FILTER = LogFilters()


@pytest.fixture(autouse=True)
def _fresh_resolve_cache():
    log_sources.clear_resolve_cache()
    yield
    log_sources.clear_resolve_cache()


def _t(i: int) -> str:
    return f"2026-12-12T10:00:{i:02d}+00:00"


def _line(i: int, **fields) -> str:
    rec = {"t": _t(i), "lvl": "INFO", "kind": "app", "log": "x", "msg": f"m{i}", "pod": "p"}
    rec.update(fields)
    return json.dumps(rec)


def _write(path, lines, mode="w"):
    with open(path, mode) as fh:
        for line in lines:
            fh.write(line + "\n")


def _msgs(records):
    return [r["msg"] for r in records]


async def _next(agen, timeout=3.0):
    return await asyncio.wait_for(agen.__anext__(), timeout)


async def _collect(agen, quiet=0.3, cap=20):
    """Records until none arrives for ``quiet`` seconds (at most ``cap``)."""
    got = []
    try:
        while len(got) < cap:
            got.append(await _next(agen, timeout=quiet))
    except TimeoutError:
        pass
    finally:
        await agen.aclose()
    return got


def test_parse_line_json_and_raw():
    assert parse_line(_line(1), None)["msg"] == "m1"
    assert parse_line("plain text\n", "pod-a") == {
        "lvl": "INFO", "kind": "raw", "msg": "plain text", "pod": "pod-a",
    }
    # Valid JSON that isn't an object is still a raw line.
    assert parse_line("42", None) == {"lvl": "INFO", "kind": "raw", "msg": "42"}


# --- file ------------------------------------------------------------------


class TestFileSource:
    pytestmark = pytest.mark.asyncio

    async def test_recent_newest_first_and_cursor(self, tmp_path):
        _write(tmp_path / FILENAME, [_line(i) for i in range(10)])
        # A tiny block size makes lines straddle block boundaries.
        src = FileLogSource(tmp_path, FILENAME, block_size=37)
        assert src.name == "file"

        _p = await src.recent(4, None, NO_FILTER)
        page1, cur1 = _p.records, _p.next_cursor
        assert _msgs(page1) == ["m9", "m8", "m7", "m6"]
        assert isinstance(cur1, str)
        _p = await src.recent(4, cur1, NO_FILTER)
        page2, cur2 = _p.records, _p.next_cursor
        assert _msgs(page2) == ["m5", "m4", "m3", "m2"]
        _p = await src.recent(4, cur2, NO_FILTER)
        page3, cur3 = _p.records, _p.next_cursor
        assert _msgs(page3) == ["m1", "m0"]
        assert cur3 is None

    async def test_bad_cursor_is_value_error(self, tmp_path):
        _write(tmp_path / FILENAME, [_line(0)])
        src = FileLogSource(tmp_path, FILENAME)
        with pytest.raises(ValueError):
            await src.recent(4, "not-a-cursor", NO_FILTER)

    async def test_missing_file_is_empty(self, tmp_path):
        src = FileLogSource(tmp_path, FILENAME)
        assert tuple(await src.recent(10, None, NO_FILTER)) == ([], None, None)
        assert src.oldest is None

    async def test_filters_level_user_route_status_q(self, tmp_path):
        _write(tmp_path / FILENAME, [
            _line(0, lvl="DEBUG"),
            _line(1, lvl="WARNING", user_id="u1"),
            _line(2, lvl="ERROR", kind="access", route="/api/datasets/{slug}", status=500, ds="crc"),
            _line(3, kind="access", route="/api/info", status=404, req="r-abc123"),
            _line(4, msg="harvest failed for crc", user_id="u2"),
            _line(5, kind="access", route="/api/info", status=200),
        ])
        src = FileLogSource(tmp_path, FILENAME)

        async def msgs(**kw):
            records = (await src.recent(100, None, LogFilters(**kw))).records
            return _msgs(records)

        assert await msgs(level="WARNING") == ["m2", "m1"]
        assert await msgs(level="warning") == ["m2", "m1"]
        assert await msgs(user_id="u1") == ["m1"]
        assert await msgs(route="/api/info") == ["m5", "m3"]
        assert await msgs(status_class="5xx") == ["m2"]
        assert await msgs(status_class="4xx") == ["m3"]
        assert await msgs(kind="access", ds="crc") == ["m2"]
        # q matches the request ID or the message text, case-insensitively.
        assert await msgs(q="R-ABC") == ["m3"]
        assert await msgs(q="Harvest") == ["harvest failed for crc"]

    async def test_plain_line_ends_history(self, tmp_path):
        _write(tmp_path / FILENAME, [
            _line(0),
            "INFO  [alembic.runtime.migration] Running upgrade",
            _line(1),
        ])
        src = FileLogSource(tmp_path, FILENAME)
        page = await src.recent(10, None, NO_FILTER)
        assert _msgs(page.records) == ["m1"]
        assert page.next_cursor is None
        assert (await src.recent(10, None, LogFilters(kind="raw"))).records == []

    async def test_mixed_file_stops_at_switch_over(self, tmp_path):
        plain = [f"2026-12-12 10:00:00,000 INFO x hello{i}" for i in range(3)]
        _write(tmp_path / FILENAME, plain + [_line(i) for i in range(3)])
        src = FileLogSource(tmp_path, FILENAME, block_size=37)
        page = await src.recent(500, None, NO_FILTER)
        assert _msgs(page.records) == ["m2", "m1", "m0"]
        assert page.next_cursor is None
        got, cur = [], None
        while True:
            page = await src.recent(2, cur, NO_FILTER)
            got += page.records
            cur = page.next_cursor
            if cur is None:
                break
        assert _msgs(got) == ["m2", "m1", "m0"]
        assert all(r["kind"] != "raw" for r in got)

    async def test_legacy_rotated_file_is_not_read(self, tmp_path):
        _write(tmp_path / f"{FILENAME}.2026-12-11", [f"2026-12-11 10:00:00,000 INFO x old{i}" for i in range(3)])
        _write(tmp_path / FILENAME, [_line(i) for i in range(3)])
        src = FileLogSource(tmp_path, FILENAME)
        page = await src.recent(500, None, NO_FILTER)
        assert _msgs(page.records) == ["m2", "m1", "m0"]
        assert page.next_cursor is None

    async def test_partial_trailing_line_is_not_a_boundary(self, tmp_path):
        _write(tmp_path / FILENAME, [_line(i) for i in range(3)])
        with open(tmp_path / FILENAME, "a") as fh:
            fh.write('{"t": "2026-12-12T10:00:09+00:00", "msg": "half')
        src = FileLogSource(tmp_path, FILENAME, block_size=37)
        records = (await src.recent(500, None, NO_FILTER)).records
        assert {"m2", "m1", "m0"} <= set(_msgs(records))

    async def test_overlong_line_is_not_a_boundary(self, tmp_path):
        big = _line(5, msg="x" * (log_sources._MAX_LINE + 10))
        _write(tmp_path / FILENAME, [_line(0), _line(1), big, _line(6), _line(7)])
        src = FileLogSource(tmp_path, FILENAME, block_size=37)
        with open(tmp_path / FILENAME, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            assert len(list(log_sources._lines_backwards(fh, size, 37))) > 5  # the big line is split
        records = (await src.recent(5000, None, NO_FILTER)).records
        msgs = set(_msgs(records))
        assert {"m7", "m6", "m1", "m0"} <= msgs

    async def test_garbled_json_line_is_not_a_boundary(self, tmp_path):
        garbled = _line(2)[:-12] + _line(3)  # cut-short write, next record appended
        _write(tmp_path / FILENAME, [_line(0), _line(1), garbled, _line(4)])
        src = FileLogSource(tmp_path, FILENAME)
        page = await src.recent(500, None, NO_FILTER)
        assert page.next_cursor is None
        assert [r["kind"] for r in page.records] == ["app", "raw", "app", "app"]
        assert _msgs([r for r in page.records if r["kind"] == "app"]) == ["m4", "m1", "m0"]
        got, cur = [], None
        while True:
            page = await src.recent(1, cur, NO_FILTER)
            got += page.records
            cur = page.next_cursor
            if cur is None:
                break
        assert [r["kind"] for r in got] == ["app", "raw", "app", "app"]
        assert _msgs([r for r in got if r["kind"] == "app"]) == ["m4", "m1", "m0"]

    async def test_cursor_at_boundary_ends_history(self, tmp_path):
        _write(tmp_path / FILENAME, ["plain old line"] + [_line(i) for i in range(3)])
        src = FileLogSource(tmp_path, FILENAME)
        page = await src.recent(3, None, NO_FILTER)
        assert len(page.records) == 3
        assert page.next_cursor is not None
        page = await src.recent(3, page.next_cursor, NO_FILTER)
        assert page.records == []
        assert page.next_cursor is None

    async def test_file_page_reports_searched_to(self, tmp_path):
        _write(tmp_path / FILENAME, [_line(i) for i in (1, 2, 3)])
        src = FileLogSource(tmp_path, FILENAME)
        t = lambda i: datetime.fromisoformat(_t(i))
        assert (await src.recent(2, None, NO_FILTER)).searched_to == t(2)
        assert (await src.recent(10, None, NO_FILTER)).searched_to == t(1)
        empty = tmp_path / "empty"
        empty.mkdir()
        assert (await FileLogSource(empty, FILENAME).recent(10, None, NO_FILTER)).searched_to is None

    async def test_older_pages_into_rotated_files(self, tmp_path):
        _write(tmp_path / f"{FILENAME}.2026-12-10", [_line(i) for i in range(3)])
        _write(tmp_path / f"{FILENAME}.2026-12-11", [_line(i) for i in range(3, 6)])
        _write(tmp_path / FILENAME, [_line(i) for i in range(6, 9)])
        _write(tmp_path / "unrelated.log", [_line(99)])
        src = FileLogSource(tmp_path, FILENAME)

        _p = await src.recent(4, None, NO_FILTER)
        page1, cur = _p.records, _p.next_cursor
        assert _msgs(page1) == ["m8", "m7", "m6", "m5"]
        _p = await src.recent(4, cur, NO_FILTER)
        page2, cur = _p.records, _p.next_cursor
        assert _msgs(page2) == ["m4", "m3", "m2", "m1"]
        _p = await src.recent(4, cur, NO_FILTER)
        page3, cur = _p.records, _p.next_cursor
        assert _msgs(page3) == ["m0"]
        assert cur is None
        assert src.oldest == datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)

    async def test_cursor_survives_rotation(self, tmp_path):
        # The cursor names a file by inode, so it still points at the same
        # bytes after the live file is renamed by a rotation.
        _write(tmp_path / FILENAME, [_line(i) for i in range(6)])
        src = FileLogSource(tmp_path, FILENAME)
        _p = await src.recent(3, None, NO_FILTER)
        page1, cur = _p.records, _p.next_cursor
        assert _msgs(page1) == ["m5", "m4", "m3"]
        os.rename(tmp_path / FILENAME, tmp_path / f"{FILENAME}.2026-12-11")
        _write(tmp_path / FILENAME, [_line(10)])
        _p = await src.recent(3, cur, NO_FILTER)
        page2, cur = _p.records, _p.next_cursor
        assert _msgs(page2) == ["m2", "m1", "m0"]

    async def test_scan_cap_returns_cursor_to_continue(self, tmp_path):
        _write(tmp_path / FILENAME, [_line(i, lvl="DEBUG") for i in range(50)] + [_line(50, lvl="ERROR")])
        _write(tmp_path / FILENAME, [_line(51, lvl="ERROR")], mode="a")
        src = FileLogSource(tmp_path, FILENAME, max_scan_bytes=500)
        _p = await src.recent(10, None, LogFilters(level="ERROR"))
        records, cur = _p.records, _p.next_cursor
        assert _msgs(records) == ["m51", "m50"]
        assert cur is not None  # budget ran out before the file did

    async def test_follow_sees_appended_lines(self, tmp_path):
        path = tmp_path / FILENAME
        _write(path, [_line(0)])
        src = FileLogSource(tmp_path, FILENAME, poll_interval=0.02)
        agen = src.follow(LogFilters(level="WARNING"))
        try:
            pending = asyncio.ensure_future(_next(agen))
            await asyncio.sleep(0.1)
            _write(path, [_line(1), _line(2, lvl="ERROR")], mode="a")
            rec = await pending
            assert rec["msg"] == "m2"  # m0 predates the follow; m1 is filtered out
            _write(path, ["not json at all", _line(3, lvl="WARNING")], mode="a")
            assert (await _next(agen))["msg"] == "m3"
        finally:
            await agen.aclose()

    async def test_follow_survives_rotation(self, tmp_path):
        path = tmp_path / FILENAME
        _write(path, [_line(0)])
        src = FileLogSource(tmp_path, FILENAME, poll_interval=0.02)
        agen = src.follow(NO_FILTER)
        try:
            pending = asyncio.ensure_future(_next(agen))
            await asyncio.sleep(0.1)
            # Written just before the rotation, possibly not yet read.
            _write(path, [_line(1)], mode="a")
            os.rename(path, tmp_path / f"{FILENAME}.2026-12-11")
            _write(path, [_line(2)])
            assert (await pending)["msg"] == "m1"
            assert (await _next(agen))["msg"] == "m2"
            _write(path, [_line(3)], mode="a")
            assert (await _next(agen))["msg"] == "m3"
        finally:
            await agen.aclose()


# --- kubernetes --------------------------------------------------------------

TOKEN = "sa-token-do-not-leak"
NS = "cell-explorer"


def _pod(name, app="cell-explorer", restarts=0):
    return {
        "metadata": {"name": name, "labels": {"app": app}},
        "spec": {"containers": [{"name": "api"}]},
        "status": {"containerStatuses": [{"name": "api", "restartCount": restarts}]},
    }


def _k8s_line(i: int, text: str | None = None, frac: str = "000000000") -> str:
    ts = f"2026-12-12T10:00:{i:02d}.{frac}Z"
    return f"{ts} {text if text is not None else _line(i)}"


class FakeK8s:
    """Just enough of the Kubernetes API: get pod, list pods, pod logs."""

    def __init__(self, pods, logs, previous=None):
        self.pods = pods  # list of pod dicts, or a callable returning one
        self.logs = logs  # pod name -> list of log lines (with timestamp prefix)
        self.previous = previous or {}
        self.requests: list[httpx.Request] = []

    def _current_pods(self):
        return self.pods() if callable(self.pods) else self.pods

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        path = request.url.path
        params = parse_qs(request.url.query.decode())
        base = f"/api/v1/namespaces/{NS}/pods"
        if path == base:
            selector = params.get("labelSelector", [""])[0]
            key, _, value = selector.partition("=")
            items = [p for p in self._current_pods() if p["metadata"]["labels"].get(key) == value]
            return httpx.Response(200, json={"items": items})
        if path.endswith("/log"):
            name = path[len(base) + 1 : -len("/log")]
            if params.get("previous") == ["true"]:
                if name not in self.previous:
                    return httpx.Response(400, json={"message": "previous terminated container not found"})
                lines = self.previous[name]
            else:
                lines = self.logs.get(name, [])
                if callable(lines):
                    lines = lines(params)
            tail = params.get("tailLines")
            if tail:
                lines = lines[-int(tail[0]):]
            return httpx.Response(200, text="".join(line + "\n" for line in lines))
        name = path[len(base) + 1 :]
        for p in self._current_pods():
            if p["metadata"]["name"] == name:
                return httpx.Response(200, json=p)
        return httpx.Response(404, json={"message": "not found"})

    def log_requests(self):
        return [r for r in self.requests if r.url.path.endswith("/log")]


def _k8s_source(tmp_path, fake, selector=None, **kw):
    token = tmp_path / "token"
    token.write_text(TOKEN)
    ca = tmp_path / "ca.crt"
    ca.write_text("unused with a mock transport")
    return KubernetesLogSource(
        api_base="https://k8s.test:443",
        token_path=token,
        ca_path=ca,
        namespace=NS,
        selector=selector,
        pod_name="api-a",
        transport=httpx.MockTransport(fake.handler),
        **kw,
    )


class TestKubernetesSource:
    pytestmark = pytest.mark.asyncio

    async def test_lists_pods_by_selector_from_own_pod_labels(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a"), _pod("mcp-1", app="cell-explorer-mcp")],
            logs={"api-a": [_k8s_line(1)], "mcp-1": [_k8s_line(2)]},
        )
        src = _k8s_source(tmp_path, fake)
        assert src.name == "kubernetes"
        records = (await src.recent(10, None, NO_FILTER)).records
        assert _msgs(records) == ["m1"]
        lists = [r for r in fake.requests if r.url.path == f"/api/v1/namespaces/{NS}/pods"]
        assert parse_qs(lists[0].url.query.decode())["labelSelector"] == ["app=cell-explorer"]

    async def test_recent_parses_off_the_event_loop(self, tmp_path, monkeypatch):
        import asyncio

        calls = []
        real_to_thread = asyncio.to_thread

        async def spy(fn, *a, **k):
            calls.append(fn)
            return await real_to_thread(fn, *a, **k)

        monkeypatch.setattr(asyncio, "to_thread", spy)
        fake = FakeK8s(pods=[_pod("api-a")], logs={"api-a": [_k8s_line(i) for i in range(3)]})
        src = _k8s_source(tmp_path, fake)
        records = (await src.recent(10, None, NO_FILTER)).records
        assert calls
        assert _msgs(records) == ["m2", "m1", "m0"]

    async def test_selector_override_skips_own_pod_lookup(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a"), _pod("mcp-1", app="cell-explorer-mcp")],
            logs={"api-a": [_k8s_line(1)], "mcp-1": [_k8s_line(2)]},
        )
        src = _k8s_source(tmp_path, fake, selector="app=cell-explorer-mcp")
        records = (await src.recent(10, None, NO_FILTER)).records
        assert _msgs(records) == ["m2"]
        assert not any(r.url.path.endswith("/pods/api-a") for r in fake.requests)

    async def test_recent_merges_two_pods_by_time_and_tags_pod(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a"), _pod("api-b")],
            logs={
                "api-a": [_k8s_line(i) for i in (0, 2, 4)],
                "api-b": [_k8s_line(i) for i in (1, 3, 5)],
            },
        )
        src = _k8s_source(tmp_path, fake)
        _p = await src.recent(4, None, NO_FILTER)
        page1, cur = _p.records, _p.next_cursor
        assert _msgs(page1) == ["m5", "m4", "m3", "m2"]
        assert [r["pod"] for r in page1] == ["api-b", "api-a", "api-b", "api-a"]
        _p = await src.recent(4, cur, NO_FILTER)
        page2, cur = _p.records, _p.next_cursor
        assert _msgs(page2) == ["m1", "m0"]
        assert cur is None
        assert src.oldest == datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)
        for r in fake.log_requests():
            q = parse_qs(r.url.query.decode())
            assert q["timestamps"] == ["true"]
            assert "tailLines" in q

    async def test_k8s_page_reports_searched_to(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a"), _pod("api-b")],
            logs={"api-a": [_k8s_line(i) for i in (2, 4)], "api-b": [_k8s_line(i) for i in (1, 3)]},
        )
        src = _k8s_source(tmp_path, fake)
        page = await src.recent(2, None, NO_FILTER)
        assert page.searched_to == datetime(2026, 12, 12, 10, 0, 1, tzinfo=timezone.utc)

    async def test_cursor_handles_identical_timestamps(self, tmp_path):
        same = [_k8s_line(1, _line(1, msg=f"same{i}")) for i in range(3)]
        fake = FakeK8s(pods=[_pod("api-a")], logs={"api-a": [_k8s_line(0), *same, _k8s_line(2)]})
        src = _k8s_source(tmp_path, fake)
        seen = []
        cur = None
        while True:
            _p = await src.recent(2, cur, NO_FILTER)
            page, cur = _p.records, _p.next_cursor
            seen += _msgs(page)
            if cur is None:
                break
        assert sorted(seen) == sorted(["m0", "same0", "same1", "same2", "m2"])
        assert len(seen) == 5

    async def test_filters_apply(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a")],
            logs={"api-a": [_k8s_line(0, _line(0, lvl="ERROR")), _k8s_line(1)]},
        )
        src = _k8s_source(tmp_path, fake)
        records = (await src.recent(10, None, LogFilters(level="ERROR"))).records
        assert _msgs(records) == ["m0"]

    async def test_previous_container_log_included_when_restarted(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a", restarts=1), _pod("api-b")],
            logs={"api-a": [_k8s_line(2, _line(2, msg="after restart"))], "api-b": [_k8s_line(3)]},
            previous={"api-a": [_k8s_line(1, _line(1, msg="before restart"))]},
        )
        src = _k8s_source(tmp_path, fake)
        records = (await src.recent(10, None, NO_FILTER)).records
        assert _msgs(records) == ["m3", "after restart", "before restart"]
        prev = [r for r in fake.log_requests() if "previous=true" in r.url.query.decode()]
        assert [r.url.path for r in prev] == [f"/api/v1/namespaces/{NS}/pods/api-a/log"]

    async def test_raw_lines_kept(self, tmp_path):
        fake = FakeK8s(
            pods=[_pod("api-a")],
            logs={"api-a": [_k8s_line(3, "INFO  [alembic] Running upgrade", frac="5"), _k8s_line(4)]},
        )
        src = _k8s_source(tmp_path, fake)
        records = (await src.recent(10, None, NO_FILTER)).records
        raw = records[1]
        assert raw["kind"] == "raw"
        assert raw["msg"] == "INFO  [alembic] Running upgrade"
        assert raw["pod"] == "api-a"
        # The timestamp prefix stands in for the missing JSON `t`.
        assert datetime.fromisoformat(raw["t"]) == datetime(
            2026, 12, 12, 10, 0, 3, 500000, tzinfo=timezone.utc
        )

    async def test_follow_picks_up_new_pod_and_marks_gone(self, tmp_path):
        lists = {"n": 0}

        def pods():
            lists["n"] += 1
            # Calls 1-3: own-pod lookup, first list, first re-list. Then a redeploy.
            return [_pod("api-a")] if lists["n"] <= 3 else [_pod("api-b")]

        fake = FakeK8s(
            pods=pods,
            logs={"api-a": [_k8s_line(1, _line(1, msg="from a"))], "api-b": [_k8s_line(2, _line(2, msg="from b"))]},
        )
        src = _k8s_source(tmp_path, fake, relist_interval=0.05)
        agen = src.follow(NO_FILTER)
        got = []
        try:
            while not any(r.get("msg") == "from b" for r in got) and len(got) < 20:
                got.append(await _next(agen))
            # Mock streams end at once and are reopened on each re-list; lines
            # already delivered must not repeat. Bounded so a repeat fails, not hangs.
            try:
                while len(got) < 20:
                    got.append(await _next(agen, timeout=0.3))
            except TimeoutError:
                pass
        finally:
            await agen.aclose()

        msgs = [r["msg"] for r in got]
        assert msgs.count("from a") == 1
        assert msgs.count("from b") == 1
        gone = [r for r in got if r["kind"] == "source"]
        assert len(gone) == 1 and gone[0]["pod"] == "api-a"
        assert msgs.index("from a") < msgs.index(gone[0]["msg"]) < msgs.index("from b")
        follows = [parse_qs(r.url.query.decode()) for r in fake.log_requests()]
        assert all(q["follow"] == ["true"] and q["timestamps"] == ["true"] for q in follows)

    async def test_follow_delivers_lines_sharing_a_microsecond(self, tmp_path):
        # A burst (a traceback, several lines flushed together) can share the
        # microsecond or even the nanosecond stamp; none may be dropped.
        ts = "2026-12-12T10:00:01.123456100Z"
        fake = FakeK8s(pods=[_pod("api-a")], logs={"api-a": [
            f"{ts} Traceback line 1",
            f"{ts} line 2",
            "2026-12-12T10:00:01.123456900Z line 3",
        ]})
        src = _k8s_source(tmp_path, fake, relist_interval=5)
        got = await _collect(src.follow(NO_FILTER))
        assert _msgs(got) == ["Traceback line 1", "line 2", "line 3"]

    async def test_follow_resume_neither_repeats_nor_loses(self, tmp_path):
        ts1 = "2026-12-12T10:00:01.500000000Z"
        calls = {"n": 0}

        def log(params):
            calls["n"] += 1
            first = [f"{ts1} L1", f"{ts1} L2"]
            if calls["n"] == 1:
                assert "sinceSeconds" in params
                return first  # the stream drops here
            if calls["n"] == 2:
                assert params["sinceTime"] == ["2026-12-12T10:00:01Z"]
            # Resumed from the start of that second: L1/L2 again, then a line
            # with the very same stamp that was not delivered yet, then more.
            return [*first, f"{ts1} L3", "2026-12-12T10:00:02.000000001Z L4"]

        fake = FakeK8s(pods=[_pod("api-a")], logs={"api-a": log})
        src = _k8s_source(tmp_path, fake, relist_interval=0.05)
        got = await _collect(src.follow(NO_FILTER))
        assert calls["n"] >= 3  # resumed more than once; later resumes add nothing
        assert _msgs(got) == ["L1", "L2", "L3", "L4"]

    async def test_follow_does_not_hang_when_queue_full_at_relist(self, tmp_path):
        lists = {"n": 0}

        def pods():
            lists["n"] += 1
            # Own-pod lookup, first list; the first re-list finds a redeploy.
            return [_pod("api-a")] if lists["n"] <= 2 else [_pod("api-b")]

        fake = FakeK8s(pods=pods, logs={"api-a": [_k8s_line(i) for i in range(5)]})
        src = _k8s_source(tmp_path, fake, relist_interval=0.05, queue_size=1)
        agen = src.follow(NO_FILTER)
        got = []
        try:
            got.append(await _next(agen, timeout=1.0))
            await asyncio.sleep(0.2)  # slow reader: pump a fills the queue; re-list is due
            while not any(r["kind"] == "source" for r in got) and len(got) < 10:
                got.append(await _next(agen, timeout=1.0))
        finally:
            await agen.aclose()
        gone = [r for r in got if r["kind"] == "source"]
        assert gone and gone[0]["pod"] == "api-a"

    async def test_token_not_in_errors(self, tmp_path):
        def deny(request):
            return httpx.Response(403, json={"message": "forbidden"})

        token = tmp_path / "token"
        token.write_text(TOKEN)
        src = KubernetesLogSource(
            api_base="https://k8s.test:443", token_path=token, ca_path=tmp_path / "ca.crt",
            namespace=NS, selector=None, pod_name="api-a", transport=httpx.MockTransport(deny),
        )
        with pytest.raises(log_sources.KubernetesUnavailable) as exc:
            await src.probe()
        assert exc.value.reason == "permission denied"
        assert TOKEN not in str(exc.value) and TOKEN not in repr(src)


# --- resolve -----------------------------------------------------------------


def _sa_dir(tmp_path):
    sa = tmp_path / "sa"
    sa.mkdir()
    (sa / "token").write_text(TOKEN)
    (sa / "ca.crt").write_text("ca")
    (sa / "namespace").write_text(NS)
    return sa


K8S_ENV = {"KUBERNETES_SERVICE_HOST": "10.0.0.1", "KUBERNETES_SERVICE_PORT": "443", "HOSTNAME": "api-a"}


class TestResolve:
    pytestmark = pytest.mark.asyncio

    async def test_auto_outside_k8s_uses_file(self, tmp_path):
        settings = Settings(app_data_dir=tmp_path, log_source="auto")
        source, note = await resolve_source(settings, env={}, sa_dir=tmp_path / "missing")
        assert isinstance(source, FileLogSource)
        assert note is None

    async def test_auto_in_k8s_uses_kubernetes(self, tmp_path):
        fake = FakeK8s(pods=[_pod("api-a")], logs={})
        settings = Settings(app_data_dir=tmp_path, log_source="auto")
        source, note = await resolve_source(
            settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path), transport=httpx.MockTransport(fake.handler)
        )
        assert isinstance(source, KubernetesLogSource)
        assert note is None

    async def test_auto_permission_denied_falls_back_with_note(self, tmp_path):
        settings = Settings(app_data_dir=tmp_path, log_source="auto")
        source, note = await resolve_source(
            settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path),
            transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"message": "forbidden"})),
        )
        assert isinstance(source, FileLogSource)
        assert "permission denied" in note
        assert TOKEN not in note

    async def test_auto_unreachable_falls_back(self, tmp_path):
        def unreachable(request):
            raise httpx.ConnectError("connection refused", request=request)

        settings = Settings(app_data_dir=tmp_path, log_source="auto")
        source, note = await resolve_source(
            settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path), transport=httpx.MockTransport(unreachable)
        )
        assert isinstance(source, FileLogSource)
        assert "unreachable" in note

    async def test_auto_in_k8s_without_token_notes_fallback(self, tmp_path):
        settings = Settings(app_data_dir=tmp_path, log_source="auto")
        source, note = await resolve_source(settings, env=K8S_ENV, sa_dir=tmp_path / "missing")
        assert isinstance(source, FileLogSource)
        assert note == "Kubernetes logs unavailable (no service account token); showing this pod's file only"

    async def test_explicit_file(self, tmp_path):
        settings = Settings(app_data_dir=tmp_path, log_source="file")
        source, note = await resolve_source(settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path))
        assert isinstance(source, FileLogSource)
        assert note is None

    async def test_selector_setting_passed_through(self, tmp_path):
        fake = FakeK8s(pods=[_pod("x-1", app="other")], logs={"x-1": [_k8s_line(1)]})
        settings = Settings(app_data_dir=tmp_path, log_source="kubernetes", log_k8s_selector="app=other")
        source, note = await resolve_source(
            settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path), transport=httpx.MockTransport(fake.handler)
        )
        assert isinstance(source, KubernetesLogSource)
        assert note is None
        records = (await source.recent(10, None, NO_FILTER)).records
        assert _msgs(records) == ["m1"]

    async def test_off_returns_none(self, tmp_path):
        settings = Settings(app_data_dir=tmp_path, log_source="off")
        assert await resolve_source(settings, env=K8S_ENV, sa_dir=_sa_dir(tmp_path)) == (None, None)
