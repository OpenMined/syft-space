"""The search profile of an endpoint's dataset, and the file check.

The profile is what a retrieval measurement must record to be comparable
with another: how the corpus was chunked and embedded, how it is searched,
and which corpus it is. Its fingerprint hashes the comparable part, so two
measurements with one fingerprint searched the same corpus the same way.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from importlib import metadata as importlib_metadata
from typing import Any, Final

from fastapi import HTTPException
from pydantic import BaseModel

from syft_space.components.dataset_types.interfaces import BaseDatasetType
from syft_space.components.dataset_types.registry import DatasetTypeRegistry
from syft_space.components.datasets.entities import Dataset
from syft_space.components.datasets.repository import DatasetRepository
from syft_space.components.endpoints.entities import Endpoint, ResponseType
from syft_space.components.endpoints.repository import EndpointRepository
from syft_space.components.endpoints.schemas import QueryEndpointRequest
from syft_space.components.search_profile.schemas import (
    CheckedDocument,
    CheckedFile,
    CorpusProfile,
    DatasetRef,
    FileCheckResponse,
    IndexProfile,
    SearchProfile,
    SearchProfileResponse,
)
from syft_space.components.tenants.entities import Tenant

# The store this Space indexes itself; its modules load chromadb, so they are
# imported on first use, as the dataset types are.
CHROMA_STORE: Final = "chromadb_local"

# The profile fields the fingerprint covers. Identity (endpoint, dataset id
# and name) and the filterable fields are left out: they do not change what a
# query without filters retrieves.
FINGERPRINT_FIELDS: Final = (
    "dataset_type",
    "space_version",
    "index",
    "search",
    "corpus",
)

# The configuration section that holds search-time dataset settings.
SEARCH_SECTION: Final = "search"


def space_version() -> str:
    try:
        return importlib_metadata.version("syft_space")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def profile_fingerprint(comparable: dict[str, Any]) -> str:
    """sha256 of the canonical JSON (sorted keys, no spaces, UTF-8)."""
    canonical = json.dumps(
        comparable, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _section_settings(config: BaseModel, section: str) -> dict[str, Any]:
    """The config fields flagged with ``section``, keyed as the schema prints them."""
    found: dict[str, Any] = {}
    for name, info in type(config).model_fields.items():
        extra = info.json_schema_extra
        if isinstance(extra, dict) and extra.get("section") == section:
            found[info.alias or name] = getattr(config, name)
    return found


def _search_defaults() -> tuple[int, float]:
    fields = QueryEndpointRequest.model_fields
    return int(fields["limit"].default), float(fields["similarity_threshold"].default)


class SearchProfileHandler:
    """Builds the search profile and runs the file check for an endpoint."""

    def __init__(
        self,
        endpoint_repository: EndpointRepository,
        dataset_repository: DatasetRepository,
        dataset_registry: DatasetTypeRegistry,
    ) -> None:
        self.endpoints = endpoint_repository
        self.datasets = dataset_repository
        self.registry = dataset_registry

    async def _resolve(
        self, slug: str, tenant: Tenant
    ) -> tuple[Endpoint, Dataset, BaseDatasetType]:
        endpoint = await self.endpoints.get_by_slug(slug, tenant.id)
        if endpoint is None:
            raise HTTPException(status_code=404, detail=f"Endpoint '{slug}' not found")
        if endpoint.dataset_id is None:
            raise HTTPException(
                status_code=409, detail=f"Endpoint '{slug}' has no dataset"
            )
        dataset = await self.datasets.get_by_id(endpoint.dataset_id, tenant.id)
        if dataset is None:
            raise HTTPException(status_code=404, detail="Dataset not found")
        try:
            dataset_type_cls = self.registry.get_dataset_type(dataset.dtype)
        except KeyError:
            raise HTTPException(
                status_code=400, detail=f"Dataset type '{dataset.dtype}' not registered"
            ) from None
        return endpoint, dataset, dataset_type_cls(dataset.configuration)

    async def search_profile(self, slug: str, tenant: Tenant) -> SearchProfileResponse:
        endpoint, dataset, instance = await self._resolve(slug, tenant)
        store = instance.vector_store
        top_k, threshold = _search_defaults()
        search = SearchProfile(
            top_k_default=top_k,
            similarity_threshold_default=threshold,
            dataset_settings=_section_settings(store.config, SEARCH_SECTION)
            if isinstance(getattr(store, "config", None), BaseModel)
            else {},
        )
        index: IndexProfile | None = None
        corpus: CorpusProfile | None = None
        hybrid_index: dict[str, Any] | None = None
        if store.name() == CHROMA_STORE:
            from syft_space.components.search_profile.chroma_profile import (
                chroma_profile,
            )
            from syft_space.components.vector_stores.chromadb_local import hybrid

            search.hybrid = store.config.hybrid_profile()
            try:
                hybrid_index = await asyncio.to_thread(hybrid.index_status, store)
                index, corpus, search.ef_search = await chroma_profile(store)
            except Exception as e:
                raise HTTPException(
                    status_code=503,
                    detail=f"ChromaDB unavailable: {type(e).__name__}: {e}",
                ) from e

        version = space_version()
        comparable = {
            "dataset_type": dataset.dtype,
            "space_version": version,
            "index": index.model_dump(mode="json") if index else None,
            "search": search.model_dump(mode="json"),
            "corpus": (
                corpus.model_dump(
                    mode="json", include={"documents", "chunks", "fingerprint"}
                )
                if corpus
                else None
            ),
        }
        return SearchProfileResponse(
            endpoint=endpoint.slug,
            response_type=ResponseType(endpoint.response_type).value,
            dataset=DatasetRef(
                id=dataset.id,
                name=dataset.name,
                type=dataset.dtype,
                vector_store=store.name(),
            ),
            space_version=version,
            index=index,
            search=search,
            filterable_fields=dataset.filterable_fields,
            pending_index_settings=getattr(dataset, "pending_index_settings", None),
            corpus=corpus,
            hybrid_index=hybrid_index,
            fingerprint=profile_fingerprint(comparable),
            settings_fingerprint=profile_fingerprint(
                {k: v for k, v in comparable.items() if k != "corpus"}
            ),
            fingerprint_fields=list(FINGERPRINT_FIELDS),
        )

    async def check_files(
        self, slug: str, files: list[str], tenant: Tenant
    ) -> FileCheckResponse:
        endpoint, dataset, instance = await self._resolve(slug, tenant)
        store = instance.vector_store
        if store.name() != CHROMA_STORE:
            raise HTTPException(
                status_code=422,
                detail=f"The file check does not support vector store '{store.name()}'",
            )
        from syft_space.components.search_profile import chroma_corpus
        from syft_space.components.search_profile.chroma_profile import open_collection

        try:
            collection = await open_collection(store)
            docs = (
                await chroma_corpus.matching_documents(collection, files)
                if collection is not None
                else []
            )
        except Exception as e:
            raise HTTPException(
                status_code=503,
                detail=f"ChromaDB unavailable: {type(e).__name__}: {e}",
            ) from e
        checked = []
        for file in files:
            matches = [
                CheckedDocument(
                    doc_id=doc.doc_id,
                    file_name=doc.file_name,
                    absolute_path=doc.absolute_path,
                    chunks=doc.chunks,
                    content_sha256=doc.content_sha256,
                    fingerprint_source=doc.fingerprint_source,  # type: ignore[arg-type]
                )
                for doc in docs
                if file in (doc.file_name, doc.absolute_path)
            ]
            single = matches[0] if len(matches) == 1 else None
            checked.append(
                CheckedFile(
                    file=file,
                    present=bool(matches),
                    chunks=single.chunks if single else None,
                    content_sha256=single.content_sha256 if single else None,
                    documents=matches,
                )
            )
        return FileCheckResponse(
            endpoint=endpoint.slug,
            dataset_id=dataset.id,
            scheme=chroma_corpus.FINGERPRINT_SCHEME,
            files=checked,
        )
