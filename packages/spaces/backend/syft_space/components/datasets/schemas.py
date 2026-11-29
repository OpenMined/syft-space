"""Dataset API schemas for request/response models."""

from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from syft_space.components.dataset_types.redaction import redact_config
from syft_space.components.datasets.entities import ProvisionerStatus
from syft_space.components.datasets.reingest_state import ReingestMode, ReingestState
from syft_space.components.shared.domain_types import HealthcheckStatus
from syft_space.components.sources.interfaces import SourceItem

if TYPE_CHECKING:
    from syft_space.components.datasets.entities import (
        Dataset,
        DatasetSelection,
        ProvisionerState,
    )


class DatasetTypeInfoResponse(BaseModel):
    """Response model for dataset type information."""

    name: str = Field(..., description="Name of the dataset type")
    description: str = Field(..., description="Description of the dataset type")
    config_schema: dict[str, Any] = Field(
        ..., description="Configuration schema for the dataset type"
    )
    icon: str = Field(..., description="Icon for the dataset type")
    enabled: bool = Field(..., description="Whether the dataset type is enabled")
    browse_schema: dict[str, Any] = Field(
        ...,
        description="JSON schema for the browse-time connect form (credentials)",
    )
    browsable: bool = Field(
        ...,
        description="Whether this type's source can be browsed in the picker",
    )


class SelectionItemRequest(BaseModel):
    """One pick to add to a dataset's selection."""

    item_id: str = Field(
        ...,
        min_length=1,
        description="Item id in the picker id-space (path | '{post_type}:{id}')",
    )
    description: str | None = Field(
        None, description="Optional user-provided description"
    )


class CreateDatasetRequest(BaseModel):
    """Request model for creating a dataset."""

    name: str = Field(..., description="Unique name for the dataset")
    dtype: str = Field(..., description="Dataset type name")
    configuration: dict[str, Any] = Field(
        ..., description="Filled configuration schema"
    )
    selected_items: list[SelectionItemRequest] = Field(
        default_factory=list,
        description=(
            "Picker selection for the dataset (stored in the "
            "dataset_selection table, not inside configuration)"
        ),
    )
    summary: str = Field(default="", description="Brief summary of the dataset")
    tags: str = Field(
        default="", description="Comma-separated tags (e.g., 'legal,documents')"
    )
    filterable_fields: list[str] | None = Field(
        default=None,
        description=(
            "Metadata fields a query may filter on. Null means every field the "
            "type declares filterable; an empty list means none."
        ),
    )

    class Config:
        """Pydantic config."""

        json_schema_extra = {
            "example": {
                "name": "legal-docs",
                "dtype": "weaviate",
                "configuration": {
                    "httpPort": 8080,
                    "grpcPort": 50051,
                    "collectionName": "LegalDocuments",
                    "ingestionPath": "/data/legal",
                },
                "summary": "Legal documents for RAG analysis",
                "tags": "legal,documents,analysis",
            }
        }


class UpdateDatasetRequest(BaseModel):
    """Request model for updating a dataset (partial update).

    ``configuration`` holds only the keys to change, spelled as the type's
    schema prints them, and only keys the schema flags ``editable``. A key
    set to ``null`` is removed; a key left out keeps its stored value. A
    secret dict (Weaviate ``headers``) is merged per entry: ``null`` keeps
    that entry, a string replaces it, a missing entry is removed. Index
    settings (schema ``section: index``) are edited against the pending ones
    when a re-ingest is already due, and are saved as pending; edits that
    bring them back to the applied values clear the pending state.
    """

    name: str | None = Field(
        None, description="New dataset name (must be unique per tenant)"
    )
    summary: str | None = Field(None, description="Updated summary")
    tags: str | None = Field(None, description="Updated tags (e.g., 'legal,documents')")
    configuration: dict[str, Any] | None = Field(
        None, description="Editable configuration keys to change"
    )
    filterable_fields: list[str] | None = Field(
        None,
        description=(
            "Metadata fields a query may filter on. Send null to allow every "
            "filterable field, an empty list to allow none; omit to leave as is."
        ),
    )

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> "UpdateDatasetRequest":
        """Ensure at least one field is provided for update."""
        if (
            self.name is None
            and self.summary is None
            and self.tags is None
            and self.configuration is None
            and "filterable_fields" not in self.model_fields_set
        ):
            raise ValueError(
                "At least one field (name, summary, tags, configuration or "
                "filterable_fields) must be provided"
            )
        return self

    class Config:
        """Pydantic config."""

        json_schema_extra = {
            "example": {
                "name": "legal-docs-updated",
                "summary": "Updated legal documents for RAG analysis",
                "tags": "legal,documents,analysis,updated",
                "configuration": {"pollIntervalSeconds": 900},
            }
        }


class HealthcheckRequest(BaseModel):
    """Dry-run healthcheck: the stored configuration with these edits applied.

    Same merge rules as ``UpdateDatasetRequest.configuration``. Nothing is
    persisted; the response says whether the merged configuration connects.
    """

    configuration: dict[str, Any] = Field(
        default_factory=dict, description="Editable configuration keys to try"
    )

    class Config:
        """Pydantic config."""

        json_schema_extra = {
            "example": {"configuration": {"feedUrls": "https://a.example/feed"}}
        }


class ProvisionerStateResponse(BaseModel):
    """Response model for provisioner state."""

    status: ProvisionerStatus = Field(
        default=ProvisionerStatus.STOPPED, description="Provisioner status"
    )
    state: dict[str, Any] | None = Field(None, description="Provisioner state")
    started_at: datetime | None = Field(None, description="Start time")
    stopped_at: datetime | None = Field(None, description="Stop time")
    error: str | None = Field(None, description="Error message")

    class Config:
        """Pydantic config."""

        from_attributes = True


class EndpointListItem(BaseModel):
    """Response model for endpoint in list view.

    ``published`` and ``published_to`` let a client republish the endpoints
    attached to a dataset after its configuration changed.
    """

    id: UUID = Field(..., description="Unique identifier")
    name: str = Field(..., description="Endpoint name")
    slug: str = Field(..., description="Unique URL slug")
    published: bool = Field(default=False, description="Whether it is published")
    published_to: list[str] = Field(
        default_factory=list, description="Marketplace ids it is published to"
    )

    class Config:
        """Pydantic config."""

        from_attributes = True


class ProvisionerStatusResponse(BaseModel):
    """Response model for dataset provisioner status."""

    status: ProvisionerStatus = Field(..., description="Provisioner status")
    error: str | None = Field(None, description="Error message")

    class Config:
        """Pydantic config."""

        from_attributes = True


class SelectedItemResponse(BaseModel):
    """One selection pick of a dataset (a ``dataset_selection`` row)."""

    item_id: str = Field(
        ..., description="Item id in the picker id-space (path | '{post_type}:{id}')"
    )
    description: str | None = Field(
        None, description="Optional user-provided description"
    )
    added_at: datetime = Field(..., description="When the item was selected")

    class Config:
        """Pydantic config."""

        from_attributes = True


class AddSelectionRequest(BaseModel):
    """Request body for adding picks to a dataset's selection."""

    items: list[SelectionItemRequest] = Field(..., min_length=1)


class RemoveSelectionRequest(BaseModel):
    """Request body for removing picks from a dataset's selection."""

    item_ids: list[str] = Field(..., min_length=1)


class SelectionResponse(BaseModel):
    """The dataset's full selection after an add/remove operation."""

    selected_items: list[SelectedItemResponse] = Field(
        ..., description="Current selection picks"
    )


class SelectionPageResponse(BaseModel):
    """A page of a dataset's selection picks.

    The full selection is no longer embedded in the dataset/endpoint payloads;
    clients fetch it here on demand and page through it, so a dataset watching
    hundreds of hand-picked leaves does not bloat every list/detail response.
    """

    items: list[SelectedItemResponse] = Field(
        ..., description="Selection picks for the requested page"
    )
    total: int = Field(..., description="Total number of selection picks")


class SelectionIdsResponse(BaseModel):
    """Every selected item id for a dataset (unpaged).

    For the "add source" picker, which pre-checks already-selected items and so
    needs the complete id set, not a page. Ids only — cheap to ship in full.
    """

    item_ids: list[str] = Field(..., description="All selected item ids")


class IndexState(str, Enum):
    """Whether the collection is built with the dataset's index settings."""

    CURRENT = "current"
    # Index settings were edited: ingest and search keep the ones in
    # ``configuration`` until a re-ingest applies ``pending_index_settings``.
    REINGEST_REQUIRED = "reingest_required"
    # A new collection is being built; search uses the old one until the swap.
    REINGESTING = "reingesting"
    # The build ended without being swapped in; search uses the old collection.
    REINGEST_FAILED = "reingest_failed"

    @classmethod
    def of(cls, dataset: "Dataset") -> "IndexState":
        if dataset.reingest_state == ReingestState.REINGESTING.value:
            return cls.REINGESTING
        if dataset.reingest_state == ReingestState.FAILED.value:
            return cls.REINGEST_FAILED
        return cls.REINGEST_REQUIRED if dataset.pending_index_settings else cls.CURRENT


class ReingestProgress(BaseModel):
    """How far a dataset's re-ingest got."""

    mode: ReingestMode = Field(
        ...,
        description=(
            "rebuild: every item is fetched and chunked again; reembed: the "
            "stored chunks are embedded again"
        ),
    )
    started_at: datetime | None = Field(None, description="When it started")
    done: int = Field(0, description="Items (rebuild) or documents (reembed) done")
    total: int = Field(0, description="Items or documents to do")
    error: str | None = Field(None, description="Why it was not swapped in")

    @classmethod
    def of(cls, dataset: "Dataset") -> "ReingestProgress | None":
        job = dataset.reingest_job
        if not dataset.reingest_state or not job:
            return None
        return cls(
            mode=job.get("mode", ReingestMode.REBUILD.value),
            started_at=job.get("started_at"),
            done=job.get("done", 0),
            total=job.get("total", 0),
            error=job.get("error"),
        )


class DatasetResponse(BaseModel):
    """Response model for dataset details."""

    id: UUID = Field(..., description="Unique identifier")
    name: str = Field(..., description="Dataset name")
    dtype: str = Field(..., description="Dataset type name")
    configuration: dict[str, Any] = Field(..., description="Configuration")
    summary: str = Field(..., description="Dataset summary")
    tags: str = Field(..., description="Comma-separated tags")
    filterable_fields: list[str] | None = Field(
        default=None,
        description="Fields a query may filter on; null means every filterable field",
    )
    index_state: IndexState = Field(
        default=IndexState.CURRENT, description="Whether a re-ingest is due"
    )
    pending_index_settings: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Index settings saved but not applied yet; ``configuration`` holds "
            "the ones ingest and search use"
        ),
    )
    reingest: ReingestProgress | None = Field(
        default=None, description="The running or failed re-ingest, if any"
    )
    provisioner_state: ProvisionerStateResponse | None = Field(
        None, description="Provisioner state"
    )
    created_at: datetime = Field(..., description="Creation timestamp")
    updated_at: datetime = Field(..., description="Last update timestamp")
    connected_endpoints: list[EndpointListItem] = Field(
        ..., description="Connected endpoints"
    )

    class Config:
        """Pydantic config."""

        from_attributes = True

    @classmethod
    def from_dataset(
        cls,
        dataset: "Dataset",
        provisioner_state: Optional["ProvisionerState"] = None,
    ) -> "DatasetResponse":
        """Create DatasetResponse from Dataset entity.

        The selection is no longer embedded here — clients fetch it via
        ``GET /datasets/{name}/selection`` (paged). See ``SelectionPageResponse``.

        Args:
            dataset: Dataset entity
            provisioner_state: Optional ProvisionerState entity

        Returns:
            DatasetResponse with provisioner_state populated if provided
        """
        provisioner_state_response = None
        if provisioner_state:
            provisioner_state_response = ProvisionerStateResponse.model_validate(
                provisioner_state
            )

        return cls(
            id=dataset.id,
            name=dataset.name,
            dtype=dataset.dtype,
            configuration=redact_config(dataset.configuration, dataset.dtype),
            summary=dataset.summary,
            tags=dataset.tags,
            filterable_fields=dataset.filterable_fields,
            index_state=IndexState.of(dataset),
            pending_index_settings=dataset.pending_index_settings,
            reingest=ReingestProgress.of(dataset),
            provisioner_state=provisioner_state_response,
            created_at=dataset.created_at,
            updated_at=dataset.updated_at,
            connected_endpoints=dataset.endpoints,
        )


class DatasetListItem(BaseModel):
    """Response model for dataset in list view."""

    id: UUID = Field(..., description="Unique identifier")
    name: str = Field(..., description="Dataset name")
    dtype: str = Field(..., description="Dataset type name")
    summary: str = Field(..., description="Dataset summary")
    tags: str = Field(..., description="Comma-separated tags")
    filterable_fields: list[str] | None = Field(
        default=None, description="Fields a query may filter on; null means all"
    )
    index_state: IndexState = Field(
        default=IndexState.CURRENT, description="Whether a re-ingest is due"
    )
    pending_index_settings: dict[str, Any] | None = Field(
        default=None, description="Index settings saved but not applied yet"
    )
    reingest: ReingestProgress | None = Field(
        default=None, description="The running or failed re-ingest, if any"
    )
    created_at: datetime = Field(..., description="Creation timestamp")
    connected_endpoints: list[EndpointListItem] = Field(
        ..., description="Connected endpoints"
    )
    provisioner_status: ProvisionerStatusResponse | None = Field(
        None, description="Provisioner status"
    )
    configuration: dict[str, Any] = Field(..., description="Dataset configuration")
    # The list view shows a count + a short preview instead of the full array,
    # so a dataset with many picks never bloats the list payload. The full,
    # paged list lives at ``GET /datasets/{name}/selection``.
    selected_items_count: int = Field(
        default=0, description="Total number of selection picks"
    )
    selected_items_preview: list[SelectedItemResponse] = Field(
        default_factory=list,
        description="First few selection picks, for an at-a-glance preview",
    )

    # How many picks the list preview shows before collapsing to "+N more".
    PREVIEW_LIMIT: ClassVar[int] = 3

    @classmethod
    def from_dataset(
        cls,
        dataset: "Dataset",
        provisioner_state: Optional["ProvisionerState"] = None,
        selected_items_count: int = 0,
        selected_items_preview: list["DatasetSelection"] | None = None,
    ) -> "DatasetListItem":
        """Create DatasetListItem from Dataset entity.

        The selection count and preview are supplied by the caller (computed
        in the DB — a bulk count plus a small per-dataset page), so the full
        selection is never loaded just to show a badge and a few chips.
        """
        provisioner_status_response = None
        if provisioner_state:
            provisioner_status_response = ProvisionerStatusResponse.model_validate(
                provisioner_state
            )

        return cls(
            id=dataset.id,
            name=dataset.name,
            dtype=dataset.dtype,
            summary=dataset.summary,
            tags=dataset.tags,
            filterable_fields=dataset.filterable_fields,
            index_state=IndexState.of(dataset),
            pending_index_settings=dataset.pending_index_settings,
            reingest=ReingestProgress.of(dataset),
            created_at=dataset.created_at,
            connected_endpoints=dataset.endpoints,
            provisioner_status=provisioner_status_response,
            configuration=redact_config(dataset.configuration, dataset.dtype),
            selected_items_count=selected_items_count,
            selected_items_preview=[
                SelectedItemResponse.model_validate(s)
                for s in (selected_items_preview or [])
            ],
        )


class IngestFileResponse(BaseModel):
    """Response for file ingestion."""

    filename: str = Field(..., description="Uploaded filename")
    message: str = Field(..., description="Success message")


class HealthcheckResponse(BaseModel):
    """Response for healthcheck."""

    # dataset type status and provisioner status
    dataset_type_status: HealthcheckStatus = Field(
        ..., description="Dataset type health status"
    )
    provisioner_status: HealthcheckStatus | None = Field(
        None, description="Provisioner health status"
    )
    message: str = Field(..., description="Health message")


# ============== Admin Provisioner Schemas ==============


class ProvisionerInfoResponse(BaseModel):
    """Response model for provisioner information (admin endpoints).

    Used by list_provisioners() and get_provisioner_status_by_dtype().
    Extends ProvisionerStateResponse with additional computed fields.
    """

    id: UUID = Field(..., description="Provisioner state ID")
    vector_store_type: str = Field(
        ..., description="Vector store this provisioner serves"
    )
    status: str = Field(
        ..., description="Database status (starting/running/stopped/error)"
    )
    actual_status: str | None = Field(
        None, description="Live status from provisioner (e.g., container running)"
    )
    dataset_count: int = Field(
        ..., description="Number of datasets using this provisioner"
    )
    state: dict[str, Any] = Field(
        default_factory=dict,
        description="Provisioner state (ports, container_id, etc.)",
    )
    started_at: datetime | None = Field(
        None, description="When provisioner was started"
    )
    stopped_at: datetime | None = Field(
        None, description="When provisioner was stopped"
    )
    error: str | None = Field(None, description="Error message if status is ERROR")

    class Config:
        """Pydantic config."""

        from_attributes = True

    @classmethod
    def from_state(
        cls,
        state: "ProvisionerState",
        actual_status: str | None,
        dataset_count: int,
    ) -> "ProvisionerInfoResponse":
        """Create ProvisionerInfoResponse from ProvisionerState entity.

        Args:
            state: ProvisionerState entity
            actual_status: Live status from provisioner (computed)
            dataset_count: Number of datasets using this provisioner (computed)

        Returns:
            ProvisionerInfoResponse with all fields populated
        """
        return cls(
            id=state.id,
            vector_store_type=state.vector_store_type,
            status=state.status,
            actual_status=actual_status,
            dataset_count=dataset_count,
            state=state.state,
            started_at=state.started_at,
            stopped_at=state.stopped_at,
            error=state.error,
        )


class ProvisionerActionResponse(BaseModel):
    """Response model for provisioner actions (start/stop/delete).

    Used by start_provisioner_by_dtype(), stop_provisioner_by_dtype(),
    and delete_provisioner_by_dtype().
    """

    message: str = Field(..., description="Human-readable result message")
    status: str = Field(
        ...,
        description="Action result status (running/stopped/deleted/not_found/error)",
    )


# ============== Source Browser Schemas ==============


class DatasetBrowseRequest(BaseModel):
    """Request model for browsing an existing dataset's source.

    Unlike ``SourceBrowseRequest``, the caller supplies no credentials: the
    server reads them from the dataset's stored configuration. Used by the
    "add source" picker — API responses redact credentials, so the client
    could not supply them anyway.
    """

    parent_id: str | None = Field(
        default=None,
        description="Container id to list. Null lists the source's top level.",
    )
    cursor: str | None = Field(
        default=None,
        description="Opaque resume token from a prior response's next_cursor.",
    )


class SourceBrowseRequest(BaseModel):
    """Request model for source-typed browsing.

    Drives the picker pre-create: caller picks a source type, supplies the
    same configuration shape the source uses at ingestion time, and walks
    its containers by passing back ``parent_id`` from prior responses.
    """

    dtype: str = Field(..., description="Source type registered in SOURCE_REGISTRY")
    configuration: dict[str, Any] = Field(
        default_factory=dict,
        description="Source-specific configuration (credentials, options)",
    )
    parent_id: str | None = Field(
        default=None,
        description="Container id to list. Null lists the source's top level.",
    )
    cursor: str | None = Field(
        default=None,
        description=(
            "Opaque resume token from a prior response's next_cursor. Null "
            "fetches the first page of the requested level."
        ),
    )


class SourceBrowseResponse(BaseModel):
    """Response model for source-typed browsing."""

    parent_id: str | None = Field(
        default=None, description="Echoes the requested parent_id"
    )
    items: list[SourceItem] = Field(
        default_factory=list,
        description="Containers and leaves at the requested level",
    )
    next_cursor: str | None = Field(
        default=None,
        description="Opaque cursor for sources that page. Null when exhausted.",
    )
