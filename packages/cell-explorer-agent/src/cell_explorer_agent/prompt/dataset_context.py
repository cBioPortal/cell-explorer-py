"""Dataset context builder — metadata block for the system prompt."""

from dataclasses import dataclass
from typing import Literal

from cell_explorer_agent.tools.zarr_protocol import ZarrAccess


@dataclass
class ObsColumnInfo:
    name: str
    dtype: Literal["categorical", "numeric", "string"]
    cardinality: int | None
    values: list[str] | None = None  # populated only when dtype=="categorical" AND cardinality <= 50


@dataclass
class DatasetContext:
    slug: str
    name: str
    description: str
    n_obs: int
    n_var: int
    obs_columns: list[ObsColumnInfo]
    embedding_keys: list[str]
    prompt_addendum: str | None = None
    x_value_type: str = "unknown"


async def build_dataset_context(
    z: ZarrAccess,
    *,
    slug: str,
    name: str,
    description: str,
    prompt_addendum: str | None = None,
    x_value_type: str = "unknown",
) -> DatasetContext:
    n_obs, n_var = await z.shape()
    obs = await z.obs_columns()
    emb = await z.obsm_keys()
    return DatasetContext(
        slug=slug,
        name=name,
        description=description,
        n_obs=n_obs,
        n_var=n_var,
        obs_columns=[
            ObsColumnInfo(
                name=c.name,
                dtype=c.dtype,
                cardinality=c.cardinality,
                values=c.categories if (c.dtype == "categorical" and c.cardinality is not None and c.cardinality <= 50) else None,
            )
            for c in obs
        ],
        embedding_keys=list(emb),
        prompt_addendum=prompt_addendum,
        x_value_type=x_value_type,
    )
