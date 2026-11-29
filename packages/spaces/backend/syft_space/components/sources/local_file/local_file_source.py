"""Local filesystem source implementation."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path as SyncPath
from typing import Any

from anyio import Path as AsyncPath
from anyio import to_thread
from pydantic import BaseModel, Field, ValidationError

from syft_space.components.ingestion.utils import rglob_visible
from syft_space.components.shared.config_flags import Visibility, cfg_flags
from syft_space.components.shared.ingest_types import IngestFile
from syft_space.components.shared.metadata_types import (
    MetadataField,
    MetadataFields,
    MetadataType,
)
from syft_space.components.shared.utils import ConfigSchemaGenerator
from syft_space.components.sources.interfaces import (
    SourceChangeEvent,
    SourceItem,
    SourcePage,
)
from syft_space.components.sources.local_file.local_file_watcher import (
    get_local_file_watcher,
)
from syft_space.components.sources.local_file.markdown_front_matter import (
    article_metadata,
    front_matter_metadata,
    split_front_matter,
    with_title_heading,
)

DEFAULT_ALLOWED_EXTENSIONS = [
    ".pdf",
    ".txt",
    ".html",
    ".xlsx",
    ".docx",
    ".md",
    ".csv",
    ".json",
]


class LocalFileBrowseConfig(BaseModel):
    """Picker-time configuration for the local filesystem source.

    Holds only the fields needed to enumerate the user's home
    directory. Ingest-time fields are added by
    ``LocalFileDatasetConfig`` below.
    """

    show_hidden: bool = Field(
        default=False,
        alias="showHidden",
        description="Whether the picker includes dotfiles. Ingestion ignores hidden paths regardless.",
        json_schema_extra=cfg_flags(visibility=Visibility.INTERNAL),
    )

    model_config = {"populate_by_name": True}


class LocalFileDatasetConfig(LocalFileBrowseConfig):
    """Full dataset configuration for the local filesystem source.

    Extends the browse configuration with the file extensions to admit.
    The paths to watch are NOT part of the configuration — they live in
    the ``dataset_selection`` table and arrive via ``change_stream``.
    """

    allowed_extensions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_EXTENSIONS),
        alias="ingestFileTypeOptions",
        description="File extensions to ingest, including the leading dot",
    )


class LocalFileBrowser:
    """Picker-time access to the local filesystem.

    Built by ``LocalFileProvider.for_browse``. Exposes a single
    ``list_items`` that returns one level of directory contents under
    the user's home directory.
    """

    def __init__(self, config: LocalFileBrowseConfig) -> None:
        self.config = config

    async def list_items(
        self, parent_id: str | None = None, cursor: str | None = None
    ) -> SourcePage:
        """List one level of directory contents under the user's home.

        ``parent_id=None`` lists the home directory; otherwise
        ``parent_id`` is a directory path that must resolve under the
        home directory. Dotfiles are included only when ``show_hidden``
        is set. Folders come first, then files, each group sorted
        alphabetically.

        Returns the whole level in one page (``next_cursor=None``); the
        ``cursor`` argument is accepted for protocol conformance but
        unused. Offset-chunking pathological directories is a future
        follow-up.
        """
        home = SyncPath.home()
        try:
            resolved = (
                home
                if parent_id is None
                else SyncPath(parent_id).expanduser().resolve()
            )
        except OSError as e:
            raise ValueError(f"Invalid path: {parent_id!r}") from e

        try:
            resolved.relative_to(home)
        except ValueError as e:
            raise ValueError("Path must be within home directory") from e

        target = AsyncPath(resolved)
        if not await target.exists():
            raise FileNotFoundError(str(target))
        if not await target.is_dir():
            raise NotADirectoryError(str(target))

        items: list[SourceItem] = []
        async for entry in target.iterdir():
            if not self.config.show_hidden and entry.name.startswith("."):
                continue
            try:
                stat = await entry.stat()
                is_dir = await entry.is_dir()
            except (PermissionError, OSError):
                continue
            extension = (
                entry.suffix.lstrip(".") if (not is_dir and entry.suffix) else None
            )
            items.append(
                SourceItem(
                    external_id=str(entry),
                    display_name=entry.name,
                    parent_id=str(target),
                    is_container=is_dir,
                    is_leaf=not is_dir,
                    size_bytes=None if is_dir else stat.st_size,
                    metadata={
                        "modified": datetime.fromtimestamp(
                            stat.st_mtime, tz=timezone.utc
                        ).isoformat(),
                        "extension": extension,
                    },
                )
            )

        items.sort(key=lambda i: (not i.is_container, i.display_name.lower()))
        return SourcePage(items=items, next_cursor=None)


class LocalFileSource:
    """Ingest-time access to the local filesystem.

    Built by ``LocalFileProvider.for_ingest`` from a validated dataset
    configuration. Provides discovery, fetching, fingerprinting, and a
    change stream backed by the shared filesystem watcher.
    """

    def __init__(self, config: LocalFileDatasetConfig) -> None:
        self.config = config
        self._allowed_extensions: set[str] = set(config.allowed_extensions)

    async def list_items(
        self, parent_id: str | None = None, cursor: str | None = None
    ) -> SourcePage:
        """List directory contents using the picker's home-rooted walk.

        Delegates to a transient ``LocalFileBrowser`` so the directory
        listing rules stay defined in one place. The browse config is
        derived from this source's ``show_hidden``.
        """
        browser = LocalFileBrowser(
            LocalFileBrowseConfig.model_validate(
                {"show_hidden": self.config.show_hidden}
            )
        )
        return await browser.list_items(parent_id, cursor)

    def allowed_extensions(self) -> set[str]:
        """Allowed file extensions (including the leading dot)."""
        return self._allowed_extensions

    async def _enumerate_paths(self, paths: list[str]) -> list[SourceItem]:
        """Walk every ingestable file under the given paths (dirs expanded).

        Used by ``change_stream`` to seed the ingestion manager with
        ``created`` events for files already on disk. A directory pick
        (branch) is expanded to its files; a file pick (leaf) is emitted
        directly.
        """
        items: list[SourceItem] = []
        for raw in paths:
            root = AsyncPath(raw)
            if await root.is_file():
                if root.suffix in self._allowed_extensions:
                    items.append(await self._to_source_item(root))
                continue
            if await root.is_dir():
                async for path in rglob_visible(root):
                    if await path.is_file() and path.suffix in self._allowed_extensions:
                        items.append(await self._to_source_item(path))
        return items

    @asynccontextmanager
    async def fetch(self, external_id: str) -> AsyncIterator[IngestFile]:
        """Yield an ``IngestFile`` for the file.

        A Markdown file with a front matter header yields a temp file holding
        the body under a ``# title`` heading, removed on exit; the header
        fields join the metadata as ``doc_*`` keys and the article keys,
        below the source's own. Any other file yields its on-disk path.
        """
        path = SyncPath(external_id)
        stat = path.stat()
        metadata: dict[str, Any] = {
            "source": LocalFileProvider.NAME,
            "updated": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
            "absolute_path": str(path),
        }
        file = IngestFile(
            external_id=external_id,
            path=path,
            filename=path.name,
            file_size=stat.st_size,
            metadata=metadata,
        )
        split = (
            await to_thread.run_sync(_split_markdown, path)
            if path.suffix.lower() == ".md"
            else None
        )
        if split is None:
            yield file
            return

        fields, body = split
        article = article_metadata(fields)
        body = with_title_heading(article.get("title", ""), body)
        # The source folder may be read-only, so the body goes to a temp file.
        fd, tmp_name = tempfile.mkstemp(suffix=".md")
        tmp_path = SyncPath(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(body.encode("utf-8"))
            yield file.model_copy(
                update={
                    "path": tmp_path,
                    "metadata": {
                        **front_matter_metadata(fields),
                        **article,
                        **metadata,
                    },
                }
            )
        finally:
            tmp_path.unlink(missing_ok=True)

    def fingerprint(self, external_id: str) -> str:
        """Return a ``{size, mtime_ns}`` token used for change detection.

        Serialized without separator whitespace so it round-trips
        byte-equal through SQLite's ``json_object()``, which the
        fingerprint backfill migration relies on.
        """
        stat = SyncPath(external_id).stat()
        return json.dumps(
            {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
            separators=(",", ":"),
        )

    def change_stream(
        self, selected_ids: list[str]
    ) -> AsyncIterator[SourceChangeEvent]:
        """Yield filesystem change events for the given picks.

        The manager supplies the dataset's pick ids read from the selection
        table; classification is live and local — a directory pick is watched
        and expanded to its files, a file pick is watched and emitted
        directly. The watchdog subscription is opened before the initial scan
        so events that fire during the scan are buffered; the scan emits
        ``created`` for files already on disk, then the watchdog stream
        (create/update/delete) takes over.
        """
        return self._change_stream_impl(selected_ids)

    async def _change_stream_impl(
        self, paths: list[str]
    ) -> AsyncIterator[SourceChangeEvent]:
        watcher = get_local_file_watcher()
        sub_iter = await watcher.subscribe(paths, self._allowed_extensions)
        try:
            for item in await self._enumerate_paths(paths):
                yield SourceChangeEvent(
                    event_type="created",
                    external_id=item.external_id,
                    fingerprint=self.fingerprint(item.external_id),
                )
            async for event in sub_iter:
                yield event
        finally:
            await sub_iter.aclose()

    async def _to_source_item(self, path: AsyncPath) -> SourceItem:
        stat = await path.stat()
        # Resolved, so the initial scan and the watchdog (whose events carry
        # OS-resolved paths) agree on one external_id per file even when the
        # configured pick traverses a symlink.
        path = await path.resolve()
        return SourceItem(
            external_id=str(path),
            display_name=path.name,
            parent_id=str(path.parent) if str(path.parent) != str(path) else None,
            is_container=False,
            is_leaf=True,
            size_bytes=stat.st_size,
            metadata={},
        )


def _split_markdown(path: SyncPath) -> tuple[dict[str, Any], str] | None:
    """Header fields and body of a Markdown file; None when it is not
    UTF-8 or has no header."""
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None
    fields, body = split_front_matter(text)
    if fields is None:
        return None
    return fields, body


class LocalFileMetadataFields(MetadataFields):
    """Keys ``LocalFileSource.fetch`` writes. The owner's path stays inside,
    as do the undeclared ``doc_*`` header keys."""

    fields = (
        MetadataField(name="title", type=MetadataType.STRING),
        # Links and labels: returned with results, never offered as filters.
        MetadataField(name="url", type=MetadataType.STRING, filterable=False),
        MetadataField(name="author", type=MetadataType.STRING),
        MetadataField(name="published", type=MetadataType.DATETIME),
        # One value per dataset (the provider name): returned, never a filter.
        MetadataField(name="source", type=MetadataType.STRING, filterable=False),
        MetadataField(name="updated", type=MetadataType.DATETIME),
        MetadataField(name="absolute_path", type=MetadataType.STRING, hidden=True),
    )


class LocalFileProvider:
    """Description of the local filesystem source for the registry.

    Holds metadata, the browse and dataset configuration schemas, and
    the factories that build a ``LocalFileBrowser`` or
    ``LocalFileSource`` from a raw configuration dict.
    """

    NAME = "local_file"
    METADATA_FIELDS = LocalFileMetadataFields
    CONFIG_MODEL = LocalFileDatasetConfig
    # The files stay on disk, so a re-ingest can chunk every item again.
    ITEMS_REFETCHABLE = True

    @classmethod
    def name(cls) -> str:
        """Get the name of the source."""
        return cls.NAME

    @classmethod
    def type(cls) -> str:
        """Get the type identifier of the source."""
        return cls.NAME

    @classmethod
    def description(cls) -> str:
        """Get the description of the source."""
        return "Local filesystem source"

    @classmethod
    def icon(cls) -> str:
        """Get the icon for the source."""
        return "📁"

    @classmethod
    def enabled(cls) -> bool:
        """Check if this source is enabled."""
        return True

    @classmethod
    def browse_schema(cls) -> dict[str, Any]:
        """Return JSON schema for the browse-time configuration."""
        return LocalFileBrowseConfig.model_json_schema(
            schema_generator=ConfigSchemaGenerator
        )

    @classmethod
    def configuration_schema(cls) -> dict[str, Any]:
        """Return JSON schema for the full dataset configuration."""
        return LocalFileDatasetConfig.model_json_schema(
            schema_generator=ConfigSchemaGenerator
        )

    @classmethod
    def selection_covers(cls, item_id: str, external_id: str) -> bool:
        """A path pick covers itself and, for directories, everything under it.

        Both sides resolve first: job external_ids are stored resolved, while
        a pick keeps the form the user selected, which may traverse a symlink.
        """
        pick = os.path.realpath(item_id)
        external = os.path.realpath(external_id)
        if external == pick:
            return True
        return external.startswith(pick.rstrip(os.sep) + os.sep)

    @classmethod
    async def validate_browse_config(cls, configuration: dict[str, Any]) -> None:
        """Validate a picker-time payload against ``LocalFileBrowseConfig``.

        Raises:
            ValueError: If the payload is malformed.
        """
        try:
            LocalFileBrowseConfig.model_validate(configuration)
        except ValidationError as e:
            raise ValueError(f"Invalid browse configuration: {e}") from e

    @classmethod
    async def validate_configuration(
        cls, configuration: dict[str, Any], *, previous: dict[str, Any] | None = None
    ) -> None:
        """Validate a full dataset configuration payload.

        The paths to ingest are not part of the configuration (they live in
        the selection table); the picker only offers existing paths, and the
        scan skips anything that has since disappeared.

        Raises:
            ValueError: If the payload is malformed.
        """
        try:
            LocalFileDatasetConfig.model_validate(configuration)
        except ValidationError as e:
            raise ValueError(f"Invalid configuration: {e}") from e

    @classmethod
    async def validate_selection(cls, item_ids: list[str]) -> None:
        """Validate the selected paths.

        - Reject picks whose path does not exist on disk.
        - Reject picks whose path is not a file or directory.

        Raises:
            ValueError: If any selected path does not exist on disk.
        """
        missing = [
            item_id for item_id in item_ids if not await AsyncPath(item_id).exists()
        ]
        if missing:
            raise ValueError("Selected path(s) do not exist: " + ", ".join(missing))

    @classmethod
    def for_browse(cls, configuration: dict[str, Any]) -> LocalFileBrowser:
        """Build a browser from a raw browse configuration dict."""
        return LocalFileBrowser(LocalFileBrowseConfig.model_validate(configuration))

    @classmethod
    def for_ingest(cls, configuration: dict[str, Any]) -> LocalFileSource:
        """Build a source from a raw dataset configuration dict."""
        return LocalFileSource(LocalFileDatasetConfig.model_validate(configuration))
