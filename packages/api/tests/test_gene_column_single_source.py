"""The gene-symbol candidate list lives in services/descriptors.py only."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ALLOWED = {ROOT / "packages/api/src/cell_explorer_api/services/descriptors.py"}


def test_candidate_list_is_defined_only_in_descriptors():
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "packages").glob("*/src/**/*.py")
        if path not in ALLOWED and "GENE_SYMBOL_COLUMNS" in path.read_text()
    ]
    assert offenders == []
