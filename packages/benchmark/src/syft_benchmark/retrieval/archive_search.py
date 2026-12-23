"""How the archive was searched: the Space's search settings a run went by.

What the benchmark can read, and nothing it would have to guess:

  * **embedding model** — the Space records it on the Chroma collection
    (``syft_embedding_model``); read at launch by ``control.check``, the
    module that may reach the index. None: the index was not reachable or the
    collection does not record it (one from before the Space recorded it);
  * **hybrid search** — a hybrid search returns each chunk with its rank in
    the lexical branch (``lexical_rank``); a vector-only one does not. Read
    from the chunks each answer recorded (``runs/endpoint.py``);
  * **chunks asked for and put into the prompt** — the benchmark's own
    ``Settings.chunks_asked()`` and ``context_docs``.

The chunk size is not exposed by the Space: neither the collection nor the
search results carry it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from syft_benchmark.config import Settings

# Job params key (``report/job_params.py``).
ARCHIVE_SEARCH = "archive_search"

# The Space's collection metadata key naming the embedding model.
MODEL_KEY = "syft_embedding_model"
# Keys a Space hybrid search adds to each chunk's metadata.
LEXICAL_RANK = "lexical_rank"
VECTOR_RANK = "vector_rank"
# Set on every chunk an answer records since the chunk id and the hybrid
# ranks are kept: a row without it predates them.
CHUNK_ID = "chunk_id"


def collection_model(collections: Sequence[Mapping[str, Any]], name: str) -> str | None:
    """The embedding model recorded on collection ``name`` (or the Space's
    ``Collection_<name>``); None — no such collection, or none recorded."""
    wanted = {name, f"Collection_{name}"}
    for coll in collections:
        if coll.get("name") in wanted:
            meta = coll.get("metadata")
            model = meta.get(MODEL_KEY) if isinstance(meta, Mapping) else None
            return str(model) if model else None
    return None


def snapshot(settings: Settings, embedding_model: str | None) -> dict[str, Any]:
    """The archive search settings a launch records in ``jobs.params``;
    ``embedding_model`` as ``control.check.embedding_model`` read it."""
    return {
        ARCHIVE_SEARCH: {
            "embedding_model": embedding_model,
            "chunks_asked": settings.chunks_asked(),
            "chunks_in_prompt": settings.context_docs,
            "chunk_max_chars": settings.fragment_max_chars,
        }
    }


def chunk_ranks(meta: Mapping[str, Any]) -> dict[str, Any]:
    """A found chunk's hybrid ranks, as recorded beside it; empty — the search
    was not hybrid."""
    if LEXICAL_RANK not in meta:
        return {}
    return {LEXICAL_RANK: meta.get(LEXICAL_RANK), VECTOR_RANK: meta.get(VECTOR_RANK)}


def hybrid_summary(flags: Sequence[bool | None]) -> dict[str, Any]:
    """The run's hybrid search: ``hybrid`` true when every recorded search
    was, false when none was, None when mixed or nothing was recorded."""
    known = [f for f in flags if f is not None]
    hybrid = sum(known)
    whole: bool | None = None
    if known and hybrid == len(known):
        whole = True
    elif known and not hybrid:
        whole = False
    return {
        "hybrid": whole,
        "hybrid_searches": hybrid,
        "searches_recorded": len(known),
    }
