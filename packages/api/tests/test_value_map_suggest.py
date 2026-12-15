from cell_explorer_api.services.value_map.suggest import Suggestion, suggest


def test_crc_medical_condition():
    s = suggest("disease", ["colorectal cancer", "colorectal polyp", "healthy"], None)
    assert s["colorectal cancer"] == Suggestion("MONDO:0005575", "term_match")
    assert s["colorectal polyp"] == Suggestion("MONDO:0021392", "term_match")
    assert s["healthy"] == Suggestion("PATO:0000461", "placeholder")


def test_crc_cancer_type():
    s = suggest("cancer_type", ["COAD", "READ", "COAD polyp", "normal", "NA", "unknown"], None)
    assert s["COAD"].target == "COAD" and s["READ"].target == "READ"
    assert "COAD polyp" not in s
    assert s["normal"] == Suggestion("na", "placeholder")
    assert s["NA"].target == "na" and s["unknown"].target == "unknown"


def test_placeholder_falls_back_to_unknown():
    assert suggest("tissue", ["NA"], None)["NA"] == Suggestion("unknown", "placeholder")
    assert suggest("organism", ["unknown"], None) == {}


def test_file_ids_win_and_conflicts_skip():
    s = suggest(
        "cell_type",
        ["T", "Mono", "X"],
        {"T": ["CL:0000084"], "Mono": ["CL:0000576", "CL:0000860"], "X": ["UBERON:0000029"]},
    )
    assert s["T"] == Suggestion("CL:0000084", "file_ids")
    assert "Mono" not in s or s["Mono"].source != "file_ids"
    assert "X" not in s


def test_is_primary():
    s = suggest("is_primary", ["True", "False", "maybe"], None)
    assert s["True"].target == "true" and s["False"].target == "false" and "maybe" not in s


def test_is_primary_file_ids_and_custom_field():
    s = suggest("is_primary", ["a"], {"a": ["yes"]})
    assert s["a"] == Suggestion("true", "file_ids")
    assert suggest("my_custom_field", ["x"], None) == {}
