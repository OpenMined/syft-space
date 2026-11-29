"""A dataset's re-ingest: its states, modes and the configurations it builds with.

A re-ingest builds a new collection beside the one search uses (the staging
collection) and swaps it in when the build is done, so search keeps answering
from the old index meanwhile. ``Dataset.reingest_state`` says where it is and
``Dataset.reingest_job`` (a ``ReingestJob``) holds what it builds and how far
it got.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from syft_space.components.dataset_types.interfaces import BaseDatasetType
    from syft_space.components.datasets.entities import Dataset


class ReingestState(StrEnum):
    # Building the staging collection; search uses the old one.
    REINGESTING = "reingesting"
    # The build ended without being swapped in; search still uses the old
    # collection. A rebuild keeps its staging collection and resumes when its
    # failed items are retried; a re-embed dropped it.
    FAILED = "failed"


class ReingestMode(StrEnum):
    # Every item is fetched and chunked again through the ingestion jobs.
    REBUILD = "rebuild"
    # The stored chunks are embedded again; for sources whose items cannot
    # all be fetched again (a feed keeps no archive).
    REEMBED = "reembed"


class ReingestJob(TypedDict, total=False):
    mode: str
    # Index settings the build uses, as the schema prints the keys.
    settings: dict[str, Any]
    # ``pending_index_settings`` when the build started.
    pending: dict[str, Any] | None
    started_at: str
    # FAILED jobs when a rebuild started: more than these at the end and the
    # build is not swapped in.
    baseline_failed: int
    done: int
    total: int
    error: str | None


STAGING_SUFFIX = "_reingest"


def staging_collection_name(collection_name: str) -> str:
    return f"{collection_name}{STAGING_SUFFIX}"


def build_configuration(
    binding_cls: type[BaseDatasetType],
    configuration: dict[str, Any],
    settings: dict[str, Any],
    *,
    staging: bool,
) -> dict[str, Any]:
    """``configuration`` with the build's index settings; ``staging`` points
    it at the staging collection. A ``None`` setting means the default."""
    merged = {**binding_cls.canonical_configuration(configuration), **settings}
    merged = {k: v for k, v in merged.items() if v is not None}
    if staging:
        merged["collectionName"] = staging_collection_name(merged["collectionName"])
    return merged


def is_rebuilding(dataset: Dataset) -> bool:
    """Whether ingest writes to the staging collection."""
    job = dataset.reingest_job or {}
    return (
        dataset.reingest_state is not None
        and job.get("mode") == ReingestMode.REBUILD.value
    )


def ingest_configuration(
    binding_cls: type[BaseDatasetType], dataset: Dataset
) -> dict[str, Any]:
    """The configuration ingest writes with: the staging build's during a
    rebuild, the dataset's otherwise."""
    if not is_rebuilding(dataset):
        return dataset.configuration
    settings = (dataset.reingest_job or {}).get("settings") or {}
    return build_configuration(
        binding_cls, dataset.configuration, settings, staging=True
    )
