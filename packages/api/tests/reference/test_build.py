import dataclasses
import gzip
import hashlib
import io
import json

import pytest
import zstandard

from cell_explorer_api.reference.build import BuildError, build
from cell_explorer_api.reference.releases import ReferenceFile

from .test_convert import GRAPH

LICENCE = "http://creativecommons.org/licenses/by/4.0/"
OBO_URL = "https://example.org/tt.json"
ONCO_URL = "https://example.org/onco"
GTF_URL = "https://example.org/genes.gtf.gz"

ONCO_NODES = [
    {"code": "BRCA", "name": "Breast", "parent": "BREAST"},
    {"code": "BREAST", "name": "Breast tissue", "parent": "TISSUE"},
]
GTF = (
    'chr1\tH\tgene\t1\t10\t.\t+\t.\tgene_id "ENSG00000000002.5"; gene_type "lncRNA"; gene_name "B";\n'
    'chr1\tH\tgene\t20\t30\t.\t+\t.\tgene_id "ENSG00000000001.12"; gene_type "protein_coding"; gene_name "A";\n'
)


def _obo_bytes(graph=GRAPH, licence=True):
    g = dict(graph)
    if licence:
        g["meta"] = {
            "basicPropertyValues": [
                {"pred": "http://purl.org/dc/terms/license", "val": LICENCE}
            ]
        }
    return json.dumps({"graphs": [g]}).encode()


def _ref(**kw):
    base = {
        "kind": "ontology",
        "name": "TT",
        "organism": None,
        "version": "v1",
        "filename": "TT-ontology-v1.json.zst",
        "sha256": "0" * 64,
        "full_name": "Test Ontology",
        "publisher": "Tester",
        "licence": None,
        "licence_url": None,
        "download_url": OBO_URL,
        "download_sha256": None,
        "term_url": None,
        "term_count": None,
        "built": None,
    }
    base.update(kw)
    return ReferenceFile(**base)


REFS = (
    _ref(),
    _ref(
        name="OncoTree",
        filename="oncotree_x.json.gz",
        download_url=ONCO_URL,
        licence="CC BY 4.0",
        licence_url="https://example.org/licence",
    ),
    _ref(
        kind="genes",
        name="GENCODE",
        organism="human",
        filename="genes_homo_sapiens.csv.gz",
        download_url=GTF_URL,
        licence="Open access",
        licence_url="https://example.org/open",
    ),
)


def _fetch_for(obo=None, onco=None):
    files = {
        OBO_URL: obo if obo is not None else _obo_bytes(),
        ONCO_URL: json.dumps(onco if onco is not None else ONCO_NODES).encode(),
        GTF_URL: gzip.compress(GTF.encode()),
    }
    return lambda url: files[url]


def _run(tmp_path, out="out", **kw):
    out_dir = tmp_path / out
    out_dir.mkdir(exist_ok=True)
    kw.setdefault("fetch", _fetch_for())
    report = build(out_dir, tmp_path / "cache", references=REFS, **kw)
    return out_dir, report


def _read_zst(path):
    raw = (
        zstandard.ZstdDecompressor().stream_reader(io.BytesIO(path.read_bytes())).read()
    )
    return json.loads(raw)


def _sources(out_dir):
    return {
        (e["kind"], e["name"]): e
        for e in json.loads((out_dir / "sources.json").read_text())
    }


def test_build_writes_same_format_files(tmp_path):
    out_dir, _ = _run(tmp_path)
    terms = _read_zst(out_dir / "TT-ontology-v1.json.zst")
    assert terms["TT:0000004"]["ancestors"] == {
        "TT:0000002": 1,
        "TT:0000003": 1,
        "TT:0000001": 2,
    }
    assert set(terms["TT:0000006"]) == {
        "label",
        "synonyms",
        "deprecated",
        "replaced_by",
        "description",
        "ancestors",
    }
    onco = json.loads(gzip.decompress((out_dir / "oncotree_x.json.gz").read_bytes()))
    assert [n["code"] for n in onco] == ["BRCA", "BREAST"]
    genes = (
        gzip.decompress((out_dir / "genes_homo_sapiens.csv.gz").read_bytes())
        .decode()
        .splitlines()
    )
    assert [g.split(",")[0] for g in genes] == ["ENSG00000000001", "ENSG00000000002"]


def test_build_is_deterministic(tmp_path):
    a, _ = _run(tmp_path, out="a")
    b, _ = _run(tmp_path, out="b")
    names = sorted(p.name for p in a.iterdir())
    assert names == sorted(p.name for p in b.iterdir())
    for name in names:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_oncotree_order_does_not_change_output_or_hash(tmp_path):
    a, _ = _run(tmp_path, out="a")
    b, _ = _run(tmp_path, out="b", fetch=_fetch_for(onco=list(reversed(ONCO_NODES))))
    assert (a / "oncotree_x.json.gz").read_bytes() == (
        b / "oncotree_x.json.gz"
    ).read_bytes()
    assert (
        _sources(a)[("ontology", "OncoTree")]["download_sha256"]
        == _sources(b)[("ontology", "OncoTree")]["download_sha256"]
    )


def test_first_build_records_download_sha(tmp_path):
    out_dir, _ = _run(tmp_path)
    src = _sources(out_dir)
    tt = src[("ontology", "TT")]
    assert tt["download_sha256"] == hashlib.sha256(_obo_bytes()).hexdigest()
    built = (out_dir / "TT-ontology-v1.json.zst").read_bytes()
    assert tt["sha256"] == hashlib.sha256(built).hexdigest()
    assert tt["term_count"] == 7
    assert tt["built"]
    assert tt["licence"] == LICENCE
    assert tt["licence_url"] == LICENCE
    assert src[("genes", "GENCODE")]["term_count"] == 2
    assert src[("ontology", "OncoTree")]["licence"] == "CC BY 4.0"


def test_build_sha_mismatch_writes_nothing(tmp_path):
    refs = (dataclasses.replace(REFS[0], download_sha256="ab" * 32),) + REFS[1:]
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "keep.txt").write_text("x")
    with pytest.raises(BuildError) as exc:
        build(out_dir, tmp_path / "cache", _fetch_for(), references=refs)
    msg = str(exc.value)
    assert "TT-ontology-v1.json.zst" in msg
    assert "ab" * 32 in msg
    assert hashlib.sha256(_obo_bytes()).hexdigest() in msg
    assert [p.name for p in out_dir.iterdir()] == ["keep.txt"]


def test_later_failure_leaves_out_dir_unchanged(tmp_path):
    refs = REFS[:2] + (dataclasses.replace(REFS[2], download_sha256="cd" * 32),)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(BuildError):
        build(out_dir, tmp_path / "cache", _fetch_for(), references=refs)
    assert list(out_dir.iterdir()) == []


def test_compare_reports_differences(tmp_path):
    out_dir, _ = _run(tmp_path)
    path = out_dir / "TT-ontology-v1.json.zst"
    current = _read_zst(path)
    current["TT:0000007"]["label"] = "old gland"
    del current["TT:0000004"]["ancestors"]["TT:0000001"]
    current["TT:0000005"]["ancestors"]["TT:0000004"] = 9
    path.write_bytes(
        zstandard.ZstdCompressor(level=3).compress(json.dumps(current).encode())
    )
    before = {p.name: p.read_bytes() for p in out_dir.iterdir()}

    _, report = _run(tmp_path, compare=True)

    diff = report.per_source["TT"]
    assert diff.label_changed == ["TT:0000007"]
    assert diff.ancestors_changed == ["TT:0000004"]
    assert diff.distance_changed == ["TT:0000005"]
    assert (
        diff.added
        == diff.removed
        == diff.deprecated_changed
        == diff.synonyms_changed
        == []
    )
    assert "TT:0000007" in report.render()
    assert {p.name: p.read_bytes() for p in out_dir.iterdir()} == before


def test_compare_writes_nothing_when_out_dir_empty(tmp_path):
    out_dir, report = _run(tmp_path, compare=True)
    assert list(out_dir.iterdir()) == []
    assert len(report.per_source["TT"].added) == 7


def test_render_limits_examples_to_five(tmp_path):
    _, report = _run(tmp_path, compare=True)
    text = report.render()
    assert "added: 7" in text
    assert text.count("TT:00") <= 5


def test_only_builds_one_source(tmp_path):
    out_dir, report = _run(tmp_path, only="TT")
    assert (out_dir / "TT-ontology-v1.json.zst").exists()
    assert not (out_dir / "oncotree_x.json.gz").exists()
    assert list(report.per_source) == ["TT"]


def test_only_unknown_name_raises(tmp_path):
    with pytest.raises(ValueError, match="NOPE"):
        _run(tmp_path, only="NOPE")


def test_readme_regenerated(tmp_path):
    out_dir, _ = _run(tmp_path)
    readme = (out_dir / "README.md").read_text()
    for ref in REFS:
        assert ref.filename in readme
        assert ref.download_url in readme
    assert LICENCE in readme
    assert "CC BY 4.0" in readme
    assert "Open access" in readme
    assert _sources(out_dir)[("ontology", "TT")]["sha256"] in readme


def test_download_is_cached(tmp_path):
    calls = []
    inner = _fetch_for()

    def fetch(url):
        calls.append(url)
        return inner(url)

    _run(tmp_path, out="a", fetch=fetch)
    n = len(calls)
    _run(tmp_path, out="b", fetch=fetch)
    assert len(calls) == n


def test_bad_cached_download_is_dropped(tmp_path):
    good = _obo_bytes()
    refs = (
        dataclasses.replace(REFS[0], download_sha256=hashlib.sha256(good).hexdigest()),
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    cache = tmp_path / "cache"
    with pytest.raises(BuildError, match="cache"):
        build(out_dir, cache, lambda url: good[:-5], references=refs)
    assert list(cache.iterdir()) == []
    build(out_dir, cache, lambda url: good, references=refs)
    assert (out_dir / "TT-ontology-v1.json.zst").exists()


def test_rerun_keeps_built_date(tmp_path, monkeypatch):
    from cell_explorer_api.reference import build as build_mod

    out_dir, _ = _run(tmp_path)
    first = (out_dir / "sources.json").read_text()
    refs = tuple(ReferenceFile(**e) for e in json.loads(first))
    monkeypatch.setattr(build_mod, "_today", lambda: "2099-01-01")
    build(out_dir, tmp_path / "cache", _fetch_for(), references=refs)
    assert (out_dir / "sources.json").read_text() == first


def test_missing_licence_warns(tmp_path, capsys):
    _run(tmp_path, fetch=_fetch_for(obo=_obo_bytes(licence=False)))
    err = capsys.readouterr().err
    assert "TT" in err
    assert "licence" in err.lower()


def test_fetch_retries_connection_errors():
    import urllib.error

    from cell_explorer_api.reference import build as build_mod

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"payload"

    calls, sleeps = [], []

    def opener(req, timeout):
        calls.append(req.full_url)
        if len(calls) < 3:
            raise urllib.error.URLError(ConnectionRefusedError(61, "refused"))
        return _Resp()

    assert (
        build_mod._http_fetch(
            "https://example.org/x", opener=opener, sleep=sleeps.append
        )
        == b"payload"
    )
    assert len(calls) == 3
    assert sleeps == [2, 5]

    calls.clear()

    def always_fail(req, timeout):
        calls.append(1)
        raise urllib.error.URLError(ConnectionRefusedError(61, "refused"))

    with pytest.raises(urllib.error.URLError):
        build_mod._http_fetch(
            "https://example.org/x", opener=always_fail, sleep=lambda s: None
        )
    assert len(calls) == 3
