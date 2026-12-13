"""Read the API's own log lines back for the admin Logs page.

Two sources share one interface (:class:`LogSource`):

- :class:`FileLogSource` reads this process's rotating JSON-lines file (and its
  rotated siblings for "load older") from the end, and tails it for live view.
- :class:`KubernetesLogSource` reads every API pod's log through the Kubernetes
  API with the pod's service-account token, merges them by time and tags each
  record with its pod.

:func:`resolve_source` picks one from ``LOG_SOURCE`` (``auto`` probes
Kubernetes and falls back to the file with a note saying why).

Lines that are not JSON objects (alembic at container start, third-party
prints) come back as ``{"lvl": "INFO", "kind": "raw", "msg": <line>}``.

Cursors are opaque to callers: base64url of a small JSON object. A malformed
cursor raises ``ValueError``.

- file: ``{"s": "file", "i": <inode>, "o": <byte offset>}`` — the next page
  is the lines that end before that offset in the file with that inode, then
  older rotated files. The inode, not the name, identifies the file, so a
  cursor survives the live file being renamed by a rotation.
- kubernetes: ``{"s": "k8s", "t": <ISO time>, "k": <n>}`` — the next page is
  records at or before that time, skipping the first ``n`` records stamped
  exactly that time (already returned; the merge order is deterministic).
"""

import asyncio
import base64
import binascii
import json
import os
import re
import socket
import ssl
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Literal, NamedTuple, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, field_validator

from cell_explorer_api.config import Settings

_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_MIN_TIME = datetime.min.replace(tzinfo=timezone.utc)


class LogFilters(BaseModel):
    """Server-side filters. Unset fields match everything.

    ``level`` is a minimum severity (``WARNING`` also shows ``ERROR``); ``q``
    is a case-insensitive substring of the request ID or the message; the
    rest are exact matches.
    """

    level: str | None = None
    kind: str | None = None
    user_id: str | None = None
    ds: str | None = None
    route: str | None = None
    status_class: Literal["4xx", "5xx"] | None = None
    q: str | None = None

    @field_validator("level")
    @classmethod
    def _known_level(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.upper()
        if v not in _LEVELS:
            raise ValueError(f"level must be one of {', '.join(_LEVELS)}")
        return v

    def matches(self, rec: dict) -> bool:
        if self.level and _LEVELS.get(str(rec.get("lvl", "")).upper(), 20) < _LEVELS[self.level]:
            return False
        for key in ("kind", "user_id", "ds", "route"):
            want = getattr(self, key)
            if want is not None and str(rec.get(key)) != want:
                return False
        if self.status_class:
            status = rec.get("status")
            if not isinstance(status, int) or status // 100 != int(self.status_class[0]):
                return False
        if self.q:
            q = self.q.lower()
            if q not in str(rec.get("req", "")).lower() and q not in str(rec.get("msg", "")).lower():
                return False
        return True


class RecentPage(NamedTuple):
    """One page of :meth:`LogSource.recent`.

    ``searched_to`` is the earliest line time the call read (matching or not),
    so a caller can show how far back a filtered page looked.
    """

    records: list[dict]
    next_cursor: str | None
    searched_to: datetime | None


@runtime_checkable
class LogSource(Protocol):
    name: str

    @property
    def oldest(self) -> datetime | None:
        """Time of the oldest line this source can return, if known."""
        ...

    async def recent(
        self, limit: int, before: str | None, f: LogFilters
    ) -> RecentPage:
        """Up to ``limit`` matching records, newest first, a cursor for older ones (None at the end),
        and the earliest line time read."""
        ...

    def follow(self, f: LogFilters) -> AsyncIterator[dict]:
        """Matching records as they are written, from now on."""
        ...


def parse_line(line: str, pod: str | None) -> dict:
    """One log line as a record. JSON objects pass through; anything else is ``kind: raw``.

    ``pod``, when given, is stamped on the record (the Kubernetes pod name).
    """
    line = line.rstrip("\r\n")
    rec = None
    if line.startswith("{"):
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
    if not isinstance(rec, dict):
        rec = {"lvl": "INFO", "kind": "raw", "msg": line}
    if pod is not None:
        rec["pod"] = pod
    return rec


def _json_record(line: str) -> dict | None:
    """The line as a JSON object, or None when it is anything else."""
    line = line.rstrip("\r\n")
    if line.startswith("{"):
        try:
            rec = json.loads(line)
        except ValueError:
            return None
        if isinstance(rec, dict):
            return rec
    return None


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _encode_cursor(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str, kind: str) -> dict:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid log cursor") from exc
    if not isinstance(data, dict) or data.get("s") != kind:
        raise ValueError("invalid log cursor")
    return data


# --- file --------------------------------------------------------------------

# TimedRotatingFileHandler suffixes: %Y-%m-%d (daily/weekly), %Y-%m-%d_%H (hourly).
_ROTATED_SUFFIX = re.compile(r"^\d{4}-\d{2}-\d{2}(_\d{2}(-\d{2}){0,2})?$")
_MAX_LINE = 1024 * 1024


def _lines_backwards(fh, end: int, block_size: int):
    """Yield ``(start_offset, line_bytes, complete)`` for lines ending at or before ``end``, last line first.

    ``complete`` is True for a newline-terminated line of at most ``_MAX_LINE``
    bytes: not the unterminated last line of a file that doesn't end with a
    newline, and not a piece of a longer line that was split.

    Reads ``block_size`` bytes at a time from the end, so memory stays bounded
    by the block plus one line (lines over 1 MiB are split).
    """
    pos = end
    head = b""  # bytes from pos up to the first newline seen: a line's tail
    next_incomplete = False  # the next line yielded is not newline-terminated
    if end > 0:
        fh.seek(end - 1)
        next_incomplete = fh.read(1) != b"\n"
    while pos > 0:
        step = min(block_size, pos)
        pos -= step
        fh.seek(pos)
        parts = (fh.read(step) + head).split(b"\n")
        head = parts[0]
        offset = pos + len(head) + 1
        complete = []
        for part in parts[1:]:
            complete.append((offset, part))
            offset += len(part) + 1
        for off, part in reversed(complete):
            yield off, part, not next_incomplete and len(part) <= _MAX_LINE
            next_incomplete = False
        if len(head) > _MAX_LINE:
            yield pos, head, False
            head = b""
            next_incomplete = True  # the rest of this line is not newline-terminated
    if head:
        yield 0, head, not next_incomplete and len(head) <= _MAX_LINE


class FileLogSource:
    """This process's log file, plus rotated files for older pages. Sees only this process."""

    name = "file"

    def __init__(
        self,
        log_dir: Path,
        filename: str,
        *,
        block_size: int = 64 * 1024,
        max_scan_bytes: int = 64 * 1024 * 1024,
        poll_interval: float = 0.5,
    ) -> None:
        self._dir = Path(log_dir)
        self._filename = filename
        self._block_size = block_size
        self._max_scan_bytes = max_scan_bytes
        self._poll_interval = poll_interval

    @property
    def _path(self) -> Path:
        return self._dir / self._filename

    def _paths(self) -> list[Path]:
        """Live file first, then rotated files newest first."""
        prefix = self._filename + "."
        rotated = []
        try:
            for entry in self._dir.iterdir():
                name = entry.name
                if name.startswith(prefix) and _ROTATED_SUFFIX.match(name[len(prefix):]):
                    rotated.append(entry)
        except FileNotFoundError:
            return []
        rotated.sort(key=lambda p: p.name, reverse=True)
        return [self._path, *rotated]

    def _stat_files(self) -> list[tuple[Path, int, int]]:
        out = []
        for path in self._paths():
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            out.append((path, st.st_ino, st.st_size))
        return out

    @property
    def oldest(self) -> datetime | None:
        """Time of the first stamped line in the oldest file (reads at most 64 KiB per file)."""
        for path, _, _ in reversed(self._stat_files()):
            try:
                with open(path, "rb") as fh:
                    head = fh.read(64 * 1024)
            except OSError:
                continue
            for raw in head.split(b"\n"):
                if raw.strip():
                    t = _parse_time(parse_line(raw.decode("utf-8", "replace"), None).get("t"))
                    if t is not None:
                        return t
        return None

    async def recent(
        self, limit: int, before: str | None, f: LogFilters
    ) -> RecentPage:
        """Newest-first page. Scans at most ``max_scan_bytes`` per call; when that
        runs out first, returns what matched so far with a cursor to continue.

        History ends at the first complete line that does not start with ``{``
        (files written before JSON logging): nothing older is read. A garbled
        line that does start with ``{`` is shown as a raw record instead."""
        return await asyncio.to_thread(self._recent_sync, limit, before, f)

    def _recent_sync(
        self, limit: int, before: str | None, f: LogFilters
    ) -> RecentPage:
        files = self._stat_files()
        start, end = 0, None
        if before is not None:
            cur = _decode_cursor(before, "file")
            for idx, (_, ino, size) in enumerate(files):
                if ino == cur.get("i"):
                    start, end = idx, min(int(cur.get("o", 0)), size)
                    break
            else:
                return RecentPage([], None, None)  # that file has been deleted by rotation
        out: list[dict] = []
        searched_to: datetime | None = None
        budget = self._max_scan_bytes
        for idx in range(start, len(files)):
            path, ino, size = files[idx]
            last_file = idx == len(files) - 1
            try:
                fh = open(path, "rb")
            except FileNotFoundError:
                continue
            with fh:
                for off, raw, complete in _lines_backwards(fh, size if end is None else end, self._block_size):
                    budget -= len(raw) + 1
                    if raw.strip():
                        text = raw.decode("utf-8", "replace")
                        rec = _json_record(text)
                        if rec is None:
                            if complete and not text.lstrip().startswith("{"):
                                return RecentPage(out, None, searched_to)  # pre-JSON history
                            rec = parse_line(text, None)
                        else:
                            t = _parse_time(rec.get("t"))
                            if t is not None and (searched_to is None or t < searched_to):
                                searched_to = t
                        if f.matches(rec):
                            out.append(rec)
                    if len(out) >= limit or budget <= 0:
                        if off == 0 and last_file:
                            return RecentPage(out, None, searched_to)
                        return RecentPage(out, _encode_cursor({"s": "file", "i": ino, "o": off}), searched_to)
            end = None
        return RecentPage(out, None, searched_to)

    async def follow(self, f: LogFilters) -> AsyncIterator[dict]:
        """Lines appended from now on, polled every ``poll_interval`` seconds.

        Survives rotation: when the name points at a new file, the rest of the
        old one is read through the still-open handle before switching.
        """
        tail = _FileTail(self._path)
        try:
            tail.open_at_end()
            while True:
                for raw in tail.read_lines():
                    if raw.strip():
                        rec = parse_line(raw.decode("utf-8", "replace"), None)
                        if f.matches(rec):
                            yield rec
                await asyncio.sleep(self._poll_interval)
        finally:
            tail.close()


class _FileTail:
    _MAX_READ = 1024 * 1024  # per poll

    def __init__(self, path: Path) -> None:
        self.path = path
        self.fh = None
        self.buf = b""

    def open_at_end(self) -> None:
        try:
            self.fh = open(self.path, "rb")
        except FileNotFoundError:
            return
        self.fh.seek(0, os.SEEK_END)

    def close(self) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None

    def _take(self, data: bytes, final: bool = False) -> list[bytes]:
        self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        if final or len(self.buf) > _MAX_LINE:
            if self.buf:
                lines.append(self.buf)
            self.buf = b""
        return lines

    def read_lines(self) -> list[bytes]:
        if self.fh is None:
            try:
                self.fh = open(self.path, "rb")  # appeared after the follow began
            except FileNotFoundError:
                return []
        data = self.fh.read(self._MAX_READ)
        lines = self._take(data)
        if len(data) == self._MAX_READ:
            return lines  # more to read; check rotation once caught up
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return lines  # mid-rotation: the new file isn't there yet
        if st.st_ino != os.fstat(self.fh.fileno()).st_ino:
            while chunk := self.fh.read(self._MAX_READ):
                lines += self._take(chunk)
            lines += self._take(b"", final=True)
            self.fh.close()
            self.fh = None
            try:
                self.fh = open(self.path, "rb")
            except FileNotFoundError:
                return lines
            lines += self._take(self.fh.read(self._MAX_READ))
        elif st.st_size < self.fh.tell():  # truncated in place
            self.fh.seek(0)
            self.buf = b""
        return lines


# --- kubernetes ----------------------------------------------------------------


class KubernetesUnavailable(Exception):
    """The Kubernetes API can't be used; ``reason`` is safe to show to admins."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _Pod:
    name: str
    container: str | None
    restarted: bool


@dataclass
class _Position:
    """A pod stream's last line: its stamp in ns, and how many lines carried it."""

    ns: int
    count: int


_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$")


def _stamp_ns(stamp: str) -> int | None:
    """An RFC3339Nano timestamp as integer nanoseconds (datetime keeps only microseconds)."""
    m = _STAMP.match(stamp)
    if m is None:
        return None
    base = datetime.fromisoformat(m[1] + ("+00:00" if m[3] == "Z" else m[3]))
    return int(base.timestamp()) * 1_000_000_000 + int((m[2] or "").ljust(9, "0"))


@dataclass
class _Follow:
    task: asyncio.Task
    started: datetime


class KubernetesLogSource:
    """Logs of every API pod, read through the Kubernetes API.

    Pods are those matching ``selector`` (e.g. ``app=cell-explorer``), or when
    it is None, this pod's own ``app`` label. History is what the current pods
    hold, capped at ``max_lines_per_pod`` lines per container log; ``oldest``
    is set by each :meth:`recent` call to the earliest line it could see.
    Pods replaced by a rollout take their logs with them; a container that
    restarted in place contributes its previous log too.

    Raises :class:`KubernetesUnavailable` when the API refuses or can't be
    reached. The token is read from ``token_path`` per call (it rotates) and
    is never logged or returned.
    """

    name = "kubernetes"

    def __init__(
        self,
        api_base: str,
        token_path: Path,
        ca_path: Path,
        namespace: str,
        selector: str | None,
        pod_name: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_lines_per_pod: int = 20000,
        relist_interval: float = 30.0,
        timeout: float = 10.0,
        queue_size: int = 1000,
    ) -> None:
        self._api_base = api_base
        self._token_path = Path(token_path)
        self._ca_path = Path(ca_path)
        self._namespace = namespace
        self._selector = selector
        self._pod_name = pod_name
        self._transport = transport
        self._max_lines = max_lines_per_pod
        self._relist_interval = relist_interval
        self._timeout = timeout
        self._queue_size = queue_size
        self._oldest: datetime | None = None

    def __repr__(self) -> str:
        return f"KubernetesLogSource(namespace={self._namespace!r}, selector={self._selector!r})"

    @property
    def oldest(self) -> datetime | None:
        return self._oldest

    @property
    def _pods_path(self) -> str:
        return f"/api/v1/namespaces/{self._namespace}/pods"

    def _client(self, timeout: httpx.Timeout | float) -> httpx.AsyncClient:
        try:
            token = self._token_path.read_text().strip()
        except OSError as exc:
            raise KubernetesUnavailable("service account token unreadable") from exc
        kwargs: dict = {}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        else:
            try:
                kwargs["verify"] = ssl.create_default_context(cafile=str(self._ca_path))
            except (OSError, ssl.SSLError) as exc:
                raise KubernetesUnavailable("service account CA unreadable") from exc
        return httpx.AsyncClient(
            base_url=self._api_base,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            trust_env=False,
            **kwargs,
        )

    @staticmethod
    def _check(resp: httpx.Response) -> None:
        if resp.status_code in (401, 403):
            raise KubernetesUnavailable("permission denied")
        if resp.status_code >= 400:
            raise KubernetesUnavailable(f"Kubernetes API error (HTTP {resp.status_code})")

    async def _get_json(self, client: httpx.AsyncClient, path: str, params=None) -> dict:
        try:
            resp = await client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise KubernetesUnavailable("Kubernetes API unreachable") from exc
        self._check(resp)
        return resp.json()

    async def _resolve_selector(self, client: httpx.AsyncClient) -> str:
        if self._selector:
            return self._selector
        pod = await self._get_json(client, f"{self._pods_path}/{self._pod_name}")
        app = (pod.get("metadata", {}).get("labels") or {}).get("app")
        if not app:
            raise KubernetesUnavailable("this pod has no app label; set LOG_K8S_SELECTOR")
        self._selector = f"app={app}"
        return self._selector

    async def _list_pods(self, client: httpx.AsyncClient) -> list[_Pod]:
        selector = await self._resolve_selector(client)
        body = await self._get_json(client, self._pods_path, {"labelSelector": selector})
        pods = []
        for item in body.get("items", []):
            containers = (item.get("spec") or {}).get("containers") or []
            container = containers[0].get("name") if containers else None
            statuses = (item.get("status") or {}).get("containerStatuses") or []
            restarted = any(
                s.get("restartCount", 0) > 0 for s in statuses if s.get("name") == container
            )
            pods.append(_Pod(item["metadata"]["name"], container, restarted))
        return pods

    async def probe(self) -> None:
        """List the pods once; raises :class:`KubernetesUnavailable` if that fails."""
        async with self._client(timeout=min(self._timeout, 3.0)) as client:
            await self._list_pods(client)

    def _log_params(self, pod: _Pod, **extra: str) -> dict:
        params = {"timestamps": "true", **extra}
        if pod.container:
            params["container"] = pod.container
        return params

    @staticmethod
    def _parse(line: str, pod: str) -> tuple[dict, datetime, datetime | None]:
        """Record, its sort time, and the Kubernetes timestamp prefix (if any)."""
        stamp, sep, rest = line.partition(" ")
        prefix = _parse_time(stamp) if sep else None
        rec = parse_line(rest if prefix is not None else line, pod)
        if "t" not in rec and prefix is not None:
            rec["t"] = prefix.isoformat()
        key = _parse_time(rec.get("t")) or prefix or _MIN_TIME
        return rec, key, prefix

    # recent -------------------------------------------------------------------

    async def recent(
        self, limit: int, before: str | None, f: LogFilters
    ) -> RecentPage:
        cur_t, cur_k = None, 0
        if before is not None:
            cur = _decode_cursor(before, "k8s")
            cur_t = _parse_time(cur.get("t"))
            cur_k = cur.get("k", 0)
            if cur_t is None or not isinstance(cur_k, int) or cur_k < 0:
                raise ValueError("invalid log cursor")
        keep = limit + cur_k + 1  # +1 tells whether anything is left after this page

        async with self._client(timeout=self._timeout) as client:
            pods = await self._list_pods(client)
            streams = [(pod, prev) for pod in pods for prev in ((True, False) if pod.restarted else (False,))]
            raw = await asyncio.gather(*(self._fetch(client, pod, prev) for pod, prev in streams))
        results = await asyncio.to_thread(
            lambda: [
                self._collect(pod, prev, lines, keep, cur_t, f)
                for (pod, prev), lines in zip(streams, raw)
            ]
        )

        merged = []
        firsts = []
        for kept, first in results:
            merged.extend(kept)
            if first is not None:
                firsts.append(first)
        self._oldest = min(firsts) if firsts else None
        searched_to = self._oldest
        merged.sort(key=lambda item: item[:4], reverse=True)

        if cur_t is not None and cur_k:
            skipped, rest = 0, []
            for item in merged:
                if item[0] == cur_t and skipped < cur_k:
                    skipped += 1
                    continue
                rest.append(item)
            merged = rest

        page = merged[:limit]
        if len(merged) <= limit or not page:
            return RecentPage([item[4] for item in page], None, searched_to)
        last = page[-1][0]
        k = sum(1 for item in page if item[0] == last) + (cur_k if last == cur_t else 0)
        cursor = _encode_cursor({"s": "k8s", "t": last.isoformat(), "k": k})
        return RecentPage([item[4] for item in page], cursor, searched_to)

    def _collect(self, pod: _Pod, previous: bool, lines: list[str], keep: int, cur_t, f):
        """The last ``keep`` matching records at or before ``cur_t`` from one container log,
        and the time of the first line read (for ``oldest``). CPU-bound: run off the loop."""
        kept: deque = deque(maxlen=keep)
        first = None
        i = 0
        for line in lines:
            rec, key, _ = self._parse(line, pod.name)
            i += 1
            if first is None and key is not _MIN_TIME:
                first = key
            if cur_t is not None and key > cur_t:
                continue
            if f.matches(rec):
                kept.append((key, pod.name, 0 if previous else 1, i, rec))
        return list(kept), first

    async def _fetch(self, client, pod: _Pod, previous: bool) -> list[str]:
        """Raw non-blank lines of one container log."""
        extra = {"tailLines": str(self._max_lines)}
        if previous:
            extra["previous"] = "true"
        lines: list[str] = []
        try:
            async with client.stream(
                "GET", f"{self._pods_path}/{pod.name}/log", params=self._log_params(pod, **extra)
            ) as resp:
                if resp.status_code in (401, 403):
                    raise KubernetesUnavailable("permission denied")
                if resp.status_code != 200:
                    return []  # no previous container, or not started yet
                async for line in resp.aiter_lines():
                    if line.strip():
                        lines.append(line)
        except httpx.HTTPError as exc:
            raise KubernetesUnavailable("Kubernetes API unreachable") from exc
        return lines

    # follow -------------------------------------------------------------------

    async def follow(self, f: LogFilters) -> AsyncIterator[dict]:
        """Live lines from every API pod. Re-lists pods every ``relist_interval``
        seconds: new pods (a redeploy) are picked up, and a pod that is gone
        produces one ``kind: "source"`` record saying so. Those markers are
        delivered whatever the filters."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        follows: dict[str, _Follow] = {}
        seen: dict[str, _Position] = {}  # where each pod's stream has got to
        loop = asyncio.get_running_loop()
        async with self._client(timeout=httpx.Timeout(self._timeout, read=None)) as client:
            try:
                pods = await self._list_pods(client)  # a failure here is the caller's to report
                listed_at = datetime.now(timezone.utc)
                for pod in pods:
                    follows[pod.name] = self._start_pump(client, pod, queue, f, seen, None)
                next_list = loop.time() + self._relist_interval
                while True:
                    if loop.time() >= next_list:
                        for marker in await self._relist(client, follows, queue, f, seen, listed_at):
                            # Behind the pod's queued lines when there is room;
                            # never wait on the queue only this loop drains.
                            try:
                                queue.put_nowait(marker)
                            except asyncio.QueueFull:
                                yield marker
                        listed_at = datetime.now(timezone.utc)
                        next_list = loop.time() + self._relist_interval
                    try:
                        rec = await asyncio.wait_for(
                            queue.get(), timeout=max(0.01, next_list - loop.time())
                        )
                    except TimeoutError:
                        continue
                    yield rec
            finally:
                tasks = [fl.task for fl in follows.values()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _relist(self, client, follows, queue, f, seen, listed_at) -> list[dict]:
        """Start and resume pumps to match the pod list; return "pod gone" markers."""
        try:
            pods = await self._list_pods(client)
        except KubernetesUnavailable:
            return []  # keep following the pods we have; try again next time
        names = {pod.name for pod in pods}
        markers = []
        for name in [n for n in follows if n not in names]:
            follows.pop(name).task.cancel()
            seen.pop(name, None)
            markers.append({
                "t": datetime.now(timezone.utc).isoformat(),
                "lvl": "INFO",
                "kind": "source",
                "log": __name__,
                "msg": f"pod {name} is gone; its log stream has ended",
                "pod": name,
            })
        for pod in pods:
            current = follows.get(pod.name)
            if current is None:
                # New since the last list (a redeploy): from that list's time.
                follows[pod.name] = self._start_pump(client, pod, queue, f, seen, listed_at)
            elif current.task.done():
                # Stream ended (container restart, dropped connection): resume.
                follows[pod.name] = self._start_pump(client, pod, queue, f, seen, current.started)
        return markers

    def _start_pump(self, client, pod, queue, f, seen, since) -> _Follow:
        started = datetime.now(timezone.utc)
        task = asyncio.create_task(self._pump(client, pod, queue, f, seen, since))
        return _Follow(task, started)

    async def _pump(self, client, pod: _Pod, queue, f, seen, since: datetime | None) -> None:
        """Stream one pod's log into ``queue``.

        ``since`` None means a first stream (``sinceSeconds=1``). Otherwise the
        stream is new or resumed: when ``seen`` has this pod's position it
        resumes from that line's second (``sinceTime`` is whole seconds and
        inclusive) and skips what was already read — by exact nanosecond stamp,
        counting lines that share the last stamp, so a burst sharing one
        stamp is neither repeated nor lost.
        """
        resume = seen.get(pod.name) if since is not None else None
        if since is None:
            extra = {"follow": "true", "sinceSeconds": "1"}
        else:
            start = since if resume is None else datetime.fromtimestamp(
                resume.ns // 1_000_000_000, tz=timezone.utc
            )
            extra = {"follow": "true", "sinceTime": start.strftime("%Y-%m-%dT%H:%M:%SZ")}
        skipped_at_stamp = 0
        try:
            async with client.stream(
                "GET", f"{self._pods_path}/{pod.name}/log", params=self._log_params(pod, **extra)
            ) as resp:
                if resp.status_code != 200:
                    return
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    ns = _stamp_ns(line.partition(" ")[0])
                    if resume is not None and ns is not None:
                        if ns < resume.ns:
                            continue
                        if ns == resume.ns and skipped_at_stamp < resume.count:
                            skipped_at_stamp += 1
                            continue
                        resume = None  # past what was read before
                    if ns is not None:
                        pos = seen.get(pod.name)
                        if pos is not None and pos.ns == ns:
                            pos.count += 1
                        else:
                            seen[pod.name] = _Position(ns, 1)
                    rec, _, _ = self._parse(line, pod.name)
                    if f.matches(rec):
                        await queue.put(rec)
        except httpx.HTTPError:
            return  # resumed at the next re-list


# --- resolve -------------------------------------------------------------------

SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
_RESOLVE_TTL = 60.0
_PROBE_TIMEOUT = 3.0
_resolve_cache: dict[tuple, tuple[float, tuple]] = {}


def clear_resolve_cache() -> None:
    _resolve_cache.clear()


def _fallback_note(reason: str) -> str:
    return f"Kubernetes logs unavailable ({reason}); showing this pod's file only"


async def resolve_source(
    settings: Settings,
    *,
    env: dict[str, str] | None = None,
    sa_dir: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[LogSource | None, str | None]:
    """The source ``LOG_SOURCE`` asks for, and a note when it had to fall back.

    - ``off`` → ``(None, None)``; ``file`` → the file.
    - ``kubernetes`` → pod logs, without a probe; outside Kubernetes, the file
      with a note.
    - ``auto`` → pod logs when the in-pod service account is present and a
      probe (list the API pods) succeeds within a few seconds; otherwise the
      file, with a note saying why (none when simply not in Kubernetes).

    The result is cached for a minute. ``env``, ``sa_dir`` and ``transport``
    exist for tests.
    """
    mode = settings.log_source
    if mode == "off":
        return None, None
    file_source = FileLogSource(settings.log_dir, settings.log_filename)
    if mode == "file":
        return file_source, None

    env = os.environ if env is None else env
    sa_dir = SERVICE_ACCOUNT_DIR if sa_dir is None else Path(sa_dir)
    host = env.get("KUBERNETES_SERVICE_HOST")
    port = env.get("KUBERNETES_SERVICE_PORT", "443")
    key = (mode, settings.log_k8s_selector, str(settings.log_dir), settings.log_filename,
           host, port, str(sa_dir))
    hit = _resolve_cache.get(key)
    if hit is not None and hit[0] > monotonic():
        return hit[1]

    result: tuple[LogSource | None, str | None]
    token_path = sa_dir / "token"
    try:
        namespace = (sa_dir / "namespace").read_text().strip() if host and token_path.is_file() else None
    except OSError:
        namespace = None
    if not namespace:
        if mode == "kubernetes":
            note = _fallback_note("not in Kubernetes")
        elif host:
            note = _fallback_note("no service account token")
        else:
            note = None
        result = (file_source, note)
    else:
        api_host = f"[{host}]" if ":" in host else host
        source = KubernetesLogSource(
            api_base=f"https://{api_host}:{port}",
            token_path=token_path,
            ca_path=sa_dir / "ca.crt",
            namespace=namespace,
            selector=settings.log_k8s_selector,
            pod_name=env.get("HOSTNAME") or socket.gethostname(),
            transport=transport,
        )
        result = (source, None)
        if mode == "auto":
            try:
                await asyncio.wait_for(source.probe(), _PROBE_TIMEOUT)
            except KubernetesUnavailable as exc:
                result = (file_source, _fallback_note(exc.reason))
            except TimeoutError:
                result = (file_source, _fallback_note("Kubernetes API unreachable"))
    _resolve_cache[key] = (monotonic() + _RESOLVE_TTL, result)
    return result
