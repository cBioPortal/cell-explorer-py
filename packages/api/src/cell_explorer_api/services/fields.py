"""The dataset schema's fields."""

# (key, label, canonical). The fixed schema fields, seeded by the fields migration
# (which freezes its own copy). Only `is_primary` has a canonical other than its key.
SCHEMA_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("tissue", "Tissue", "tissue"),
    ("cell_type", "Cell type", "cell_type"),
    ("disease", "Disease", "disease"),
    ("assay", "Assay", "assay"),
    ("organism", "Organism", "organism"),
    ("cancer_type", "Cancer type", "cancer_type"),
    ("sex", "Sex", "sex"),
    ("development_stage", "Development stage", "development_stage"),
    ("is_primary", "Is primary data", "is_primary_data"),
)
