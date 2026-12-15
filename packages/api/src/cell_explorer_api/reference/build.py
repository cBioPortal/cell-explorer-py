"""Rebuild the vendored reference files from each publisher's pinned release.

    python -m cell_explorer_api.reference.build [--compare] [--only NAME]

Downloads are cached and checked against the pinned ``download_sha256``. All
outputs are staged in a temp directory and moved into place only after every
source has been built, so a failure leaves ``data/`` untouched. With
``--compare`` nothing is written; the report lists what differs from the
files currently in the output directory.
"""

import argparse
import csv
import dataclasses
import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import zstandard

from cell_explorer_api.reference.convert import (
    convert_obo_graph,
    gene_rows_from_gtf,
    normalise_oncotree,
)
from cell_explorer_api.reference.releases import REFERENCES, ReferenceFile

ZSTD_LEVEL = 19
GZIP_LEVEL = 9
EXAMPLES = 5
DEFAULT_CACHE = Path("~/.cache/cell-explorer/reference").expanduser()
DATA_DIR = Path(__file__).parent / "data"
_LICENCE_PREDS = ("dc/terms/license", "dc/elements/1.1/license")


class BuildError(Exception):
    pass


@dataclass
class SourceDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    label_changed: list[str] = field(default_factory=list)
    deprecated_changed: list[str] = field(default_factory=list)
    synonyms_changed: list[str] = field(default_factory=list)
    ancestors_changed: list[str] = field(default_factory=list)
    distance_changed: list[str] = field(default_factory=list)

    def lists(self) -> dict[str, list[str]]:
        return {f.name: getattr(self, f.name) for f in dataclasses.fields(self)}


@dataclass
class BuildReport:
    per_source: dict[str, SourceDiff] = field(default_factory=dict)

    def render(self) -> str:
        lines = []
        for name, diff in self.per_source.items():
            lines.append(name)
            for label, ids in diff.lists().items():
                examples = ", ".join(ids[:EXAMPLES])
                lines.append(
                    f"  {label}: {len(ids)}" + (f" ({examples})" if ids else "")
                )
        return "\n".join(lines)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(obj) -> bytes:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _zstd(data: bytes) -> bytes:
    return zstandard.ZstdCompressor(level=ZSTD_LEVEL, write_checksum=False).compress(
        data
    )


def _gzip(data: bytes) -> bytes:
    return gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)


def _unzstd(data: bytes) -> bytes:
    return zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data)).read()


def _licence_from_graph(doc: dict) -> tuple[str | None, str | None]:
    graph = doc["graphs"][0]
    meta = graph.get("meta") or {}
    value = None
    for prop in meta.get("basicPropertyValues", []):
        if prop.get("pred", "").endswith(_LICENCE_PREDS):
            value = prop.get("val")
            break
    if value is None:
        lic = meta.get("license")
        value = lic.get("val") if isinstance(lic, dict) else lic
    if not value:
        return None, None
    return value, value if value.startswith("http") else None


@dataclass
class _Built:
    ref: ReferenceFile
    data: bytes
    download_sha256: str
    term_count: int
    licence: str | None
    licence_url: str | None
    view: dict[str, dict]  # comparable per-id view of the output


def _view_ontology_terms(terms: dict[str, dict]) -> dict[str, dict]:
    return {
        k: {
            "label": v.get("label", ""),
            "deprecated": bool(v.get("deprecated")),
            "synonyms": sorted(v.get("synonyms") or ()),
            "ancestors": dict(v.get("ancestors") or {}),
        }
        for k, v in terms.items()
    }


def _view_oncotree(nodes: list[dict]) -> dict[str, dict]:
    by_code = {n["code"]: n for n in nodes}
    view = {}
    for code, node in by_code.items():
        ancestors, parent, dist = {}, node.get("parent"), 1
        while (
            parent
            and parent != "TISSUE"
            and parent in by_code
            and parent not in ancestors
        ):
            ancestors[parent] = dist
            parent, dist = by_code[parent].get("parent"), dist + 1
        view[code] = {
            "label": node["name"],
            "deprecated": False,
            "synonyms": [],
            "ancestors": ancestors,
        }
    return view


def _view_genes(rows) -> dict[str, dict]:
    return {
        r[0]: {"label": r[1], "deprecated": False, "synonyms": [], "ancestors": {}}
        for r in rows
    }


def _build_one(ref: ReferenceFile, raw: bytes) -> _Built:
    if ref.kind == "genes":
        rows = gene_rows_from_gtf(gzip.decompress(raw).decode().splitlines())
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(rows)
        return _Built(
            ref,
            _gzip(buf.getvalue().encode()),
            _sha(raw),
            len(rows),
            None,
            None,
            _view_genes(rows),
        )
    if ref.name == "OncoTree":
        nodes = normalise_oncotree(json.loads(raw))
        content = _json_bytes(nodes)
        return _Built(
            ref,
            _gzip(content),
            _sha(content),
            len(nodes),
            None,
            None,
            _view_oncotree(nodes),
        )
    doc = json.loads(raw)
    terms = convert_obo_graph(doc["graphs"][0], ref.name)
    licence, licence_url = _licence_from_graph(doc)
    return _Built(
        ref,
        _zstd(_json_bytes(terms)),
        _sha(raw),
        len(terms),
        licence,
        licence_url,
        _view_ontology_terms(terms),
    )


def _read_view(ref: ReferenceFile, out_dir: Path) -> dict[str, dict]:
    path = out_dir / ref.filename
    if not path.exists():
        return {}
    data = path.read_bytes()
    if ref.kind == "genes":
        text = gzip.decompress(data).decode()
        return _view_genes([r for r in csv.reader(io.StringIO(text)) if r])
    if ref.name == "OncoTree":
        return _view_oncotree(json.loads(gzip.decompress(data)))
    return _view_ontology_terms(json.loads(_unzstd(data)))


def _diff(old: dict[str, dict], new: dict[str, dict]) -> SourceDiff:
    d = SourceDiff(
        added=sorted(new.keys() - old.keys()), removed=sorted(old.keys() - new.keys())
    )
    for k in sorted(old.keys() & new.keys()):
        a, b = old[k], new[k]
        if a["label"] != b["label"]:
            d.label_changed.append(k)
        if a["deprecated"] != b["deprecated"]:
            d.deprecated_changed.append(k)
        if a["synonyms"] != b["synonyms"]:
            d.synonyms_changed.append(k)
        if a["ancestors"].keys() != b["ancestors"].keys():
            d.ancestors_changed.append(k)
        elif a["ancestors"] != b["ancestors"]:
            d.distance_changed.append(k)
    return d


def _readme(refs: Sequence[ReferenceFile]) -> str:
    rows = [
        "# Vendored reference files",
        "",
        (
            "Rebuilt from each publisher's pinned release by "
            "`python -m cell_explorer_api.reference.build`; pins live in `sources.json`."
        ),
        "",
        "| file | reference | version | source URL | licence | sha256 |",
        "|---|---|---|---|---|---|",
    ]
    for r in refs:
        name = r.name if r.organism is None else f"{r.name} ({r.organism})"
        licence = r.licence or ""
        if r.licence_url and r.licence_url != r.licence:
            licence = f"[{licence or 'licence'}]({r.licence_url})"
        rows.append(
            f"| {r.filename} | {name} | {r.version} | {r.download_url} | {licence} | {r.sha256} |"
        )
    return "\n".join(rows) + "\n"


def _sources_json(refs: Sequence[ReferenceFile]) -> str:
    return (
        json.dumps([dataclasses.asdict(r) for r in refs], indent=2, ensure_ascii=False)
        + "\n"
    )


def _today() -> str:
    return date.today().isoformat()


def _cache_path(ref: ReferenceFile, cache_dir: Path) -> Path:
    return cache_dir / (_sha(ref.download_url.encode())[:16] + "-" + ref.filename)


def _download(
    ref: ReferenceFile, cache_dir: Path, fetch: Callable[[str], bytes]
) -> bytes:
    cached = _cache_path(ref, cache_dir)
    if cached.exists():
        return cached.read_bytes()
    raw = fetch(ref.download_url)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = cached.with_suffix(cached.suffix + ".part")
    tmp.write_bytes(raw)
    os.replace(tmp, cached)
    return raw


def _check_download(ref: ReferenceFile, cache_dir: Path, pinned: str, got: str) -> None:
    if pinned != got:
        _cache_path(ref, cache_dir).unlink(missing_ok=True)
        raise BuildError(
            f"{ref.filename}: download hash mismatch for {ref.download_url}: "
            f"pinned {pinned}, got {got}; cache entry removed, rerun to fetch again"
        )


def _selected(refs: Sequence[ReferenceFile], only: str | None) -> list[ReferenceFile]:
    if only is None:
        return list(refs)
    chosen = [r for r in refs if only in (r.name, f"{r.name}:{r.organism}")]
    if not chosen:
        raise ValueError(f"unknown reference {only!r}")
    return chosen


def build(
    out_dir: Path,
    cache_dir: Path,
    fetch: Callable[[str], bytes],
    only: str | None = None,
    compare: bool = False,
    references: Sequence[ReferenceFile] | None = None,
) -> BuildReport:
    refs = list(REFERENCES if references is None else references)
    out_dir, cache_dir = Path(out_dir), Path(cache_dir)
    report = BuildReport()
    built: list[_Built] = []
    for ref in _selected(refs, only):
        raw = _download(ref, cache_dir, fetch)
        pinned = ref.download_sha256
        if pinned and ref.name != "OncoTree":
            # raw bytes are the pinned content; check before parsing
            _check_download(ref, cache_dir, pinned, _sha(raw))
        item = _build_one(ref, raw)
        if pinned and ref.name == "OncoTree":
            _check_download(ref, cache_dir, pinned, item.download_sha256)
        if (
            ref.kind == "ontology"
            and ref.name != "OncoTree"
            and not (item.licence or ref.licence)
        ):
            print(
                f"warning: {ref.name}: release has no licence metadata and none is pinned",
                file=sys.stderr,
            )
        built.append(item)
        label = ref.name if ref.organism is None else f"{ref.name}:{ref.organism}"
        report.per_source[label] = _diff(_read_view(ref, out_dir), item.view)
    if compare:
        return report

    today = _today()
    updated = {}
    for item in built:
        r = item.ref
        updated[(r.kind, r.name, r.organism)] = dataclasses.replace(
            r,
            sha256=_sha(item.data),
            download_sha256=item.download_sha256,
            term_count=item.term_count,
            built=r.built if r.built and r.sha256 == _sha(item.data) else today,
            licence=item.licence or r.licence,
            licence_url=item.licence_url or r.licence_url,
        )
    final = [updated.get((r.kind, r.name, r.organism), r) for r in refs]

    out_dir.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=out_dir, prefix=".build-"))
    try:
        for item in built:
            (stage / item.ref.filename).write_bytes(item.data)
        (stage / "sources.json").write_text(_sources_json(final))
        (stage / "README.md").write_text(_readme(final))
        for path in sorted(stage.iterdir()):
            os.replace(path, out_dir / path.name)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return report


RETRY_BACKOFF = (2, 5)


def _http_fetch(url: str, opener=urllib.request.urlopen, sleep=time.sleep) -> bytes:
    """Fetch a URL, retrying connection errors (not hash mismatches) with backoff."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "cell-explorer-reference-build"}
    )
    for delay in (*RETRY_BACKOFF, None):
        try:
            with opener(req, timeout=600) as resp:
                return resp.read()
        except (urllib.error.URLError, ConnectionError):
            if delay is None:
                raise
            sleep(delay)
    raise AssertionError("unreachable")


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--compare", action="store_true", help="report differences, write nothing"
    )
    p.add_argument("--only", help="build one reference, e.g. CL or GENCODE:human")
    p.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    p.add_argument("--out", type=Path, default=DATA_DIR)
    args = p.parse_args(argv)
    report = build(
        args.out, args.cache, _http_fetch, only=args.only, compare=args.compare
    )
    if args.compare:
        print(report.render())


if __name__ == "__main__":
    main()
