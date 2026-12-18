# cell-explorer-mcp

MCP server exposing [Cell Explorer](https://cell-explorer.cbioportal.org)
single-cell datasets. Dataset and collection listings come from the Cell
Explorer REST API; expression and metadata queries read the public AnnData zarr
stores directly via `zarr-access`.

## Tools

| Tool | What it returns |
|---|---|
| `list_datasets` | Public datasets (slug, name, collection, cell/gene counts); filter by `collection` or text `query` |
| `list_collections` | Dataset collections |
| `get_dataset_info` | Cell/gene counts, obs columns with types and number of distinct values, var columns, embeddings, `fast_group_by_columns` |
| `search_genes` | Genes matching a symbol/ID substring (exact > prefix > substring) |
| `gene_expression` | Mean + fraction expressing for one gene, overall and per group of a categorical obs column |
| `top_genes` | Top-N genes by mean expression in one group of cells |
| `obs_column_values` | Cell counts per value of an obs column, or numeric summary stats |

## Data-volume limits

The server is shared and datasets reach millions of cells, so queries are
bounded (see `queries.py`):

- Grouped stats use the precomputed coarse strata tables when one exists for
  the column (`fast_group_by_columns`). No per-cell data is read.
- Per-cell gene reads are limited to datasets of up to 6M cells, at most 2
  concurrently.
- Full-matrix scans (`top_genes` on a column without strata) are limited to
  250M cells × genes.
- Columns with more than 65,535 distinct values (per-cell IDs) can't be
  counted or grouped by; free-text columns are counted up to 2M cells.
- Size checks run before any data is read.
- There is no differential-expression tool.

## Running

```bash
# stdio (Claude Desktop / Claude Code)
uv run --package cell-explorer-mcp cell-explorer-mcp

# streamable HTTP
MCP_TRANSPORT=http MCP_HOST=0.0.0.0 MCP_PORT=8000 uv run --package cell-explorer-mcp cell-explorer-mcp
```

Over HTTP one process can serve two addresses:

- **Open** (`MCP_HTTP_PATH`, default `/mcp`): anonymous, public datasets only.
- **Signed in** (`MCP_SIGNED_IN_HTTP_PATH`, default `/signed-in/mcp`): served
  only when `CELL_EXPLORER_MCP_KEY` is set. Clients sign in through Cell
  Explorer (OAuth); every request needs a valid token. Its protected-resource
  metadata names Cell Explorer (`<CELL_EXPLORER_URL>/api/oauth`) as the
  authorization server.

The protected-resource metadata (RFC 9728) is served at the **host root**, at
`/.well-known/oauth-protected-resource` followed by the path of `MCP_PUBLIC_URL`.
For `MCP_PUBLIC_URL=https://mcp.cbioportal.org/cell-explorer/signed-in/mcp` that
is `/.well-known/oauth-protected-resource/cell-explorer/signed-in/mcp`. Clients
find it through the `WWW-Authenticate` challenge, so a reverse proxy in front of
the server must route that path to the MCP Service unchanged (without stripping
a prefix), not just the MCP paths.

Add one address to a client, not both: the signed-in address also serves every
public dataset.

| Variable | Default |
|---|---|
| `MCP_TRANSPORT` | `stdio` (`http`, `sse`; `sse` serves the open address only) |
| `MCP_HOST` / `MCP_PORT` / `MCP_HTTP_PATH` | `127.0.0.1` / `8000` / `/mcp` |
| `CELL_EXPLORER_API_URL` | `https://cell-explorer.cbioportal.org/api` (may be an internal address; tokens are exchanged at `<CELL_EXPLORER_API_URL>/oauth/token-exchange`) |
| `CELL_EXPLORER_URL` | `https://cell-explorer.cbioportal.org` (the website linked from the server instructions and refusals; must be the API's public URL, as clients sign in there) |
| `CELL_EXPLORER_MCP_KEY` | unset (the key Cell Explorer issued for this MCP server; enables the signed-in address) |
| `MCP_SIGNED_IN_HTTP_PATH` | `/signed-in/mcp` (must differ from `MCP_HTTP_PATH`) |
| `MCP_PUBLIC_URL` | unset (public URL of the signed-in address, e.g. `https://mcp.example.org/signed-in/mcp`; required with the key, an absolute http(s) URL ending with `MCP_SIGNED_IN_HTTP_PATH`; register exactly this URL with Cell Explorer) |
| `CELL_EXPLORER_MCP_MAX_DATASETS` | `8` (open stores kept in the LRU cache) |

Docker (build from the repo root):

```bash
docker build -f packages/mcp/Dockerfile -t cell-explorer-mcp .
docker run -p 8000:8000 cell-explorer-mcp   # serves http://localhost:8000/mcp
```

## Tests

```bash
uv run pytest packages/mcp/tests/                 # fixture stores served locally
uv run pytest packages/mcp/tests/ -m integration  # live SPECTRUM dataset
```
