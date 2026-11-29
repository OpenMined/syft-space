"""Per-dataset locks around writes to a dataset's index.

The job processor holds a dataset's lock while it ingests one of its items;
a re-ingest holds it while it resets the jobs and while it swaps the staging
collection in. So no item is written to a collection that is being dropped or
renamed, and the job queue is never reset under a running job. One process
per database, as elsewhere in ingestion.
"""

import asyncio
from uuid import UUID


class IndexLocks:
    def __init__(self) -> None:
        self._locks: dict[UUID, asyncio.Lock] = {}

    def __call__(self, dataset_id: UUID) -> asyncio.Lock:
        return self._locks.setdefault(dataset_id, asyncio.Lock())
