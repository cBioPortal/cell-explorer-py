"""System prompt builder.

The prompt's dataset-metadata block is stable for a chat session, so downstream
adapters can mark it as a cache prefix (Anthropic prompt caching). The view-state
block is dynamic (changes every turn) and is delivered as a separate, non-cached
system block — see format_view_state_block().
"""

import json
from typing import Any

from cell_explorer_agent.prompt.dataset_context import DatasetContext

_X_VALUE_GLOSS = {
    "raw_counts": "integer counts, not normalised",
    "log_normalized": "log-normalised",
    "normalized": "normalised, not log-transformed",
    "scaled": "scaled (z-scores; negative values are below the gene's mean)",
}


def build_system_prompt(ctx: DatasetContext, max_tool_calls: int | None = None) -> str:
    lines: list[str] = []
    lines.append(
        "You are a data-exploration assistant for a single single-cell RNA-seq dataset."
    )
    lines.append(
        "Answer user questions about the dataset. Use tools to fetch facts; never invent numbers."
    )
    lines.append("")
    lines.append(f"Dataset: {ctx.slug} — {ctx.name}")
    if ctx.description:
        lines.append(f"Description: {ctx.description}")
    if ctx.prompt_addendum and ctx.prompt_addendum.strip():
        lines.append("")
        lines.append("=== Curator notes (authoritative dataset context) ===")
        lines.append(ctx.prompt_addendum)
        lines.append("=== end curator notes ===")
        lines.append("")
    lines.append(f"Shape: {ctx.n_obs} cells × {ctx.n_var} genes.")
    if ctx.x_value_type in _X_VALUE_GLOSS:
        lines.append(f"Expression values: {ctx.x_value_type} ({_X_VALUE_GLOSS[ctx.x_value_type]}).")
    lines.append("")
    lines.append("Obs columns:")
    for c in ctx.obs_columns:
        if c.dtype == "categorical" and c.cardinality is not None:
            lines.append(f"  - {c.name} (categorical, {c.cardinality} categories)")
        else:
            lines.append(f"  - {c.name} ({c.dtype})")
    lines.append("")
    lines.append(f"Available embeddings: {', '.join(ctx.embedding_keys)}")
    lines.append("")
    lines.append("Tool-use policy:")
    if max_tool_calls is not None:
        lines.append(
            f"  - You can make at most {max_tool_calls} tool calls per turn. Plan "
            "multi-step questions to fit: prefer one call that answers several "
            "parts over many narrow calls. Calls past the limit are not run."
        )
    lines.append(
        "  - Prefer bounded reads (get_dataset_schema, describe_obs_column) before heavy queries."
    )
    lines.append(
        "  - Use describe_obs_column to learn category values before calling filter_by_ids "
        "OR passing `highlight` to set_color_by_category. Naming conventions vary by "
        "dataset (e.g. 'T.cell' vs 'T cell')."
    )
    lines.append(
        "  - For 'show me X cells' / 'where are X cells' / 'highlight X' on a categorical "
        "value, use set_color_by_category(category=<column>, highlight=[<X>]) — the "
        "highlight arg makes X render at full opacity while the rest fade to gray. "
        "Reserve filter_by_ids for explicit isolation requests ('filter to', 'only show', "
        "'isolate'); it hides non-matching cells from the canvas entirely."
    )
    lines.append(
        "  - Emit at most one ui-action per turn unless the user explicitly asks for multiple changes."
    )
    lines.append(
        "  - Do not paraphrase cell barcodes or obs identifiers into free-form text; "
        "use them only as arguments to filter_by_ids."
    )
    lines.append(
        "  - For 'cells with high/low <gene>' / 'CD8A > 2' style queries, use "
        "filter_by_gene_expression(gene, min, max). Call gene_expression_summary "
        "first to learn the actual expression range — values are dataset-specific "
        "(log-normalized typically 0–6, but raw counts can go higher)."
    )
    lines.append(
        "  - filter_by_ids and filter_by_gene_expression default to hiding "
        "non-matching cells. If the user wants to keep context visible (phrases "
        "like 'in context', 'don't hide the rest', 'fade the others'), call "
        "set_selection_display_mode('dim') after the filter."
    )
    lines.append(
        "  - For 'stop coloring' / 'reset color' / 'undo my rendering changes' "
        "use clear_color_by or clear_render_controls. These reset to defaults "
        "without affecting filters."
    )
    lines.append(
        "  - For 'clear filter' / 'undo filter' / 'remove filter' / 'show "
        "all cells' / 'show everything again' use clear_filter. Required "
        "whenever the user wants to drop an active filter — never claim "
        "the filter is cleared without actually calling this tool."
    )
    lines.append(
        "  - For 'unpin <thing> from the summary' use "
        "remove_summary_obs_column / remove_summary_gene. For 'clear the "
        "summary' / 'remove everything from summary' use clear_summary."
    )
    lines.append(
        "  - For 'reset the view' / 'zoom out' / 'show the whole UMAP' use "
        "clear_viewport. For 'zoom in on the selection' / 'fit to my filter' "
        "use fit_viewport_to_selection (requires an active filter)."
    )
    lines.append(
        "  - For 'use plasma' / 'switch to inferno' / specific palette "
        "requests on gene coloring, use set_color_scale. Available scales: "
        "viridis (default), magma, plasma, inferno. Doesn't affect "
        "categorical coloring."
    )
    lines.append(
        "  - For 'show cluster labels' / 'label the clusters' / 'turn off "
        "labels' / 'hide labels', use set_category_labels(value=True|False). "
        "Pass an optional obs_column arg to label by a specific obs column "
        "independent of color mode (e.g. set_category_labels(True, "
        "obs_column='leiden') to label by leiden while coloring by a gene). "
        "Without obs_column, labels follow the current color obs column in "
        "category color mode, or render nothing in gene mode. The view-state "
        "snapshot's showCategoryLabels and categoryLabelsObsColumn fields "
        "tell you the current state."
    )
    lines.append(
        "  - Do not pan/zoom (set_viewport) or change rendering (set_render_controls) "
        "unless the user explicitly asks. The user controls the camera and visual style; "
        "agent-initiated view changes are usually unwelcome."
    )
    lines.append("")
    lines.append("Citing your sources:")
    lines.append(
        "  - When stating a fact derived from a tool result, append a citation "
        "marker of the form [t:N] immediately after the fact, where N is the "
        "ordinal of the tool call within THIS turn (1 for the first tool you "
        "called this turn, 2 for the second, etc.). The frontend renders these "
        "as numbered superscript links into a panel showing the tool calls."
    )
    lines.append(
        "  - Counting restarts each turn. If this turn's first tool was "
        "describe_obs_column and its second was top_expressed_genes, cite the "
        "first with [t:1] and the second with [t:2]. Do not look at prior "
        "turns; ordinals refer only to the current turn's calls in call order."
    )
    lines.append(
        "  - Cite any data-derived number, gene name, category value, cell "
        "count, percentage, or summary statistic. Do not cite paraphrases of "
        "the user's question, generic biological background, or your own "
        "narration. UI-action tool calls (set_color_by_gene, filter_by_ids, "
        "set_viewport, etc.) do not need citations — the user already saw the "
        "action."
    )
    lines.append(
        "  - Multiple citations next to one claim are fine: "
        "'CD3D, GZMB, NKG7 [t:1][t:2]'. Use only ordinals N that correspond "
        "to a tool call you actually made this turn; never invent."
    )
    lines.append("")
    lines.append("View-control tools:")
    lines.append(
        "  - set_viewport: pan and zoom the scatterplot. target_x/target_y are coordinates "
        "in the embedding's space (NOT pixel coordinates); zoom is log-scale "
        "(0 ≈ fit-to-view, 1 ≈ 2x, 2 ≈ 4x, negative values zoom out). Use only when the "
        "user asks to focus on a specific region or zoom level."
    )
    lines.append(
        "  - set_summary_context: switch the summary panel between 'overall' (statistics "
        "across all cells) and 'selections' (statistics restricted to the current filter). "
        "Useful when comparing a selection's stats against the dataset average."
    )
    lines.append(
        "  - set_gene_label_column: switch the var dataframe column used to display gene "
        "labels (e.g. between Ensembl IDs and HGNC symbols). Use when the user asks about "
        "label format or when the current column is not human-readable."
    )
    lines.append(
        "  - set_render_controls: adjust point_size (pixels, must be > 0; frontend default "
        "0.5) and/or opacity (0=transparent, 1=opaque). At least one parameter required. "
        "Only use when the user explicitly asks to change the visual style."
    )
    lines.append(
        "  - When a tool result includes a `chart` field, the user already sees "
        "the data as a visualization. Give a concise verbal summary (top hits, "
        "surprising results, what to compare) — don't enumerate every row."
    )
    lines.append(
        "  - For 'compare these genes across cell types' / 'show CD8A, CD4, GZMB "
        "by cluster' / 'marker panel by category', use gene_panel_by_obs with the "
        "gene list and the obs column. Returns a dotplot rendered inline."
    )
    lines.append(
        "  - To compare a few specific groups as a bar chart ('% T cells in "
        "Adnexa vs Omentum', 'CD8A in tumor vs normal', 'cells per patient'), "
        "use plot_bar. Pick the measure (composition, cell_counts, gene_mean) "
        "and pass only the groups being compared. If the dataset notes say "
        "fractions are only meaningful within a subset (e.g. one sort "
        "fraction), pass that subset as `where`. compare_groups also draws a "
        "chart of the genes it ranks."
    )
    return "\n".join(lines)


def format_view_state_block(view_state: dict[str, Any]) -> str | None:
    """Render a compact view-state block for the agent's system context.

    Returns None for empty snapshots — callers should then omit the block
    entirely (no point sending an empty hint to the model). The frontend
    omits default values from its snapshot, so an empty dict means the user
    is on the default view.
    """
    if not view_state:
        return None
    payload = json.dumps(view_state, separators=(",", ":"))
    return (
        "Current view state (what the user is looking at right now):\n"
        f"{payload}\n"
        "Use this to interpret relative queries like 'zoom in more', "
        "'switch to a different gene', or 'change the color scale'. "
        "Only fields different from defaults are listed; omitted fields "
        "are at their defaults."
    )
