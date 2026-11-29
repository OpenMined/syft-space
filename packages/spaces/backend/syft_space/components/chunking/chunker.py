"""Shared document chunking pipeline using Docling.

Parses an ``IngestFile`` into a sequence of text chunks plus
per-page images, then leaves storage and retrieval to whichever
``IngestableVectorStore`` invoked it.

Conversion runs through a pluggable backend: in-process docling by
default (``docling_local``), or a docling-serve instance when
``SYFT_DOCLING_SERVE_URL`` is set (``docling_remote``). Both backends
funnel into the same extraction + chunking helpers here, so they
produce identical chunks.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from syft_space.components.embeddings.hf_imports import ensure_transformers
from syft_space.components.embeddings.registry import (
    DEFAULT_EMBEDDING_MODEL,
    get_embedding_model,
)
from syft_space.components.shared.ingest_types import IngestFile
from syft_space.config import app_settings

logger = logging.getLogger(__name__)

# Page images stored at ~/.syft-space/page_images/{collection_name}/{doc_id}/
PAGE_IMAGES_BASE_DIR = Path.home() / ".syft-space" / "page_images"

# API route prefix for serving document images
IMAGE_ENDPOINT_PREFIX = "/api/v1/datasets"

# Tabular sources docling models as one giant table item. They use the fast
# heuristic tokenizer (which never wedges); everything else uses the accurate
# HF tokenizer. See _build_hybrid_chunker.
_TABULAR_EXTS = {".csv", ".xls", ".xlsx"}


@dataclass(frozen=True)
class ChunkingSpec:
    """How one dataset's documents are cut into chunks.

    ``model`` names the tokenizer that sizes them: the dataset's embedding
    model, so the size means the same to the chunker and the embedder, except
    for a legacy dataset, which keeps the original chunker's.
    ``chunk_tokens`` includes ``overlap_tokens``: each chunk after the first
    starts with the tail of the one before it.
    """

    model: str
    chunk_tokens: int
    overlap_tokens: int = 0

    @classmethod
    def for_model(
        cls, model: str, chunk_tokens: int | None = None, overlap_tokens: int = 0
    ) -> ChunkingSpec:
        spec = get_embedding_model(model)
        return cls(
            model=spec.name,
            chunk_tokens=chunk_tokens or spec.default_chunk_tokens,
            overlap_tokens=overlap_tokens,
        )

    @property
    def split_tokens(self) -> int:
        """What the splitter aims for, leaving room for the overlap."""
        return self.chunk_tokens - self.overlap_tokens


def default_chunking() -> ChunkingSpec:
    return ChunkingSpec.for_model(DEFAULT_EMBEDDING_MODEL)


def _heuristic_count_tokens(text: str) -> int:
    """Approximate token count (~4 chars/token) — no model, no network.

    Good enough to size chunks to the embedder's window; the embedder
    does the real, truncating embedding downstream. Defined at module scope so
    it is a stable, hashable callable (docling's prose splitter memoises on it).
    """
    return max(1, len(text) // 4)


def _extract_pictures_and_chunks(
    doc: Any,
    chunker: Any,
    images_dir: Path,
    doc_id: str,
    filename: str,
    file_size: int,
) -> list[dict[str, Any]]:
    """Extract pictures and chunk a docling Document.

    Shared by every conversion path — the in-process converter, the PDF
    subprocess worker, and the remote docling-serve backend — to
    guarantee they all produce identical chunk dicts.
    """
    picture_page_map: dict[int, list[str]] = {}
    images_dir_created = False
    for picture in doc.pictures:
        pil_image = picture.get_image(doc)
        if pil_image:
            if not images_dir_created:
                images_dir.mkdir(parents=True, exist_ok=True)
                images_dir_created = True
            pic_filename = f"{uuid4().hex}.png"
            pil_image.save(images_dir / pic_filename, "PNG")
            if picture.prov:
                for prov in picture.prov:
                    picture_page_map.setdefault(prov.page_no, []).append(pic_filename)

    chunks: list[dict[str, Any]] = []
    for chunk in chunker.chunk(doc):
        page_numbers = sorted(
            {
                prov.page_no
                for item in chunk.meta.doc_items
                for prov in (item.prov or [])
            }
        )
        chunk_picture_ids: list[str] = []
        for pn in page_numbers:
            chunk_picture_ids.extend(picture_page_map.get(pn, []))
        chunk_picture_ids = sorted(set(chunk_picture_ids))

        chunks.append(
            {
                "text": chunk.text,
                "embedding_text": chunker.contextualize(chunk),
                "doc_id": doc_id,
                "page_numbers": page_numbers,
                "headings": chunk.meta.headings or [],
                "picture_ids": chunk_picture_ids,
                "file_name": filename,
                "file_type": Path(filename).suffix.lower(),
                "file_size": file_size,
            }
        )
    return chunks


def _heuristic_tokenizer(max_tokens: int):
    """A dependency-free ~4-chars/token counter — no model, no network."""
    from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer

    class _HeuristicTokenizer(BaseTokenizer):
        max_tokens: int

        def count_tokens(self, text: str) -> int:
            return _heuristic_count_tokens(text)

        def get_max_tokens(self) -> int:
            return self.max_tokens

        def get_tokenizer(self):
            # Docling's prose splitter (semchunk) calls this and uses the
            # result as a token-counter callable, so return the counter itself.
            return _heuristic_count_tokens

    return _HeuristicTokenizer(max_tokens=max_tokens)


def _build_prose_tokenizer(model: str, max_tokens: int):
    """Load ``model``'s tokenizer for chunking, or None if it cannot be had.

    ``max_tokens`` is passed explicitly so docling does not fetch the config
    to read it. Never attaches a credential: the repo is public, so a token
    buys nothing, while an expired one makes the Hub answer 401 — which
    transformers re-raises as a fatal RepositoryNotFoundError even when every
    file is already cached.
    """
    ensure_transformers()
    from docling_core.transforms.chunker.tokenizer.huggingface import (
        HuggingFaceTokenizer,
    )

    extra = _hf_options(model)

    def load(local_files_only: bool):
        return HuggingFaceTokenizer.from_pretrained(
            model_name=model,
            max_tokens=max_tokens,
            token=False,
            local_files_only=local_files_only,
            **extra,
        )

    try:
        return load(local_files_only=True)
    except Exception:
        # An empty cache is the ordinary first-run case, so this is not yet a
        # problem — but record why, since a corrupt cache lands here too.
        logger.error(
            "Prose tokenizer %s not loadable from cache.", model, exc_info=True
        )

    try:
        return load(local_files_only=False)
    except Exception:
        logger.warning(
            "Prose tokenizer %s unavailable; chunking with the heuristic "
            "counter, which sizes chunks approximately.",
            model,
            exc_info=True,
        )
        return None


def _hf_options(model: str) -> dict[str, Any]:
    try:
        return get_embedding_model(model).hf_options()
    except ValueError:
        return {}


def _build_hybrid_chunker(heuristic: bool, spec: ChunkingSpec | None = None):
    """Build a HybridChunker with either the accurate or the heuristic tokenizer.

    Two tokenizers, picked by content kind:

    - ``heuristic=False`` (prose: PDF/DOCX/HTML/...) — the embedding model's
      own tokenizer, from the local HF cache when it is warm. Accurate token
      sizing, so no chunk gets silently truncated at embed time. Wedge-safe
      here because only a single multi-megabyte *table* item is
      pathologically slow to tokenise, and prose documents don't contain one.
      Falls back to the heuristic counter if the tokenizer cannot be loaded, so
      a Hub problem costs chunk precision rather than the whole ingestion.

    - ``heuristic=True`` (tabular: CSV/XLSX) — a dependency-free ~4-chars/token
      counter. Docling models a whole sheet as one giant table item; tokenising
      its serialisation with a real tokenizer wedges (600s+), so the heuristic
      keeps it fast. Tabular text runs well above 4 chars/token, so the count
      over-estimates and never under-splits into truncated chunks.
    """
    from docling_core.transforms.chunker import HybridChunker

    spec = spec or default_chunking()
    if not heuristic:
        tokenizer = _build_prose_tokenizer(spec.model, spec.split_tokens)
        if tokenizer is not None:
            return HybridChunker(tokenizer=tokenizer)

    return HybridChunker(tokenizer=_heuristic_tokenizer(spec.split_tokens))


def _tail(text: str, n_tokens: int, hf_tokenizer: Any | None) -> str:
    """The last ``n_tokens`` of ``text``, cut on a token boundary.

    Without a fast tokenizer (offsets) the heuristic ~4 chars/token applies.
    """
    if n_tokens <= 0 or not text:
        return ""
    if hf_tokenizer is not None and getattr(hf_tokenizer, "is_fast", False):
        offsets = hf_tokenizer(
            text, add_special_tokens=False, return_offsets_mapping=True
        )["offset_mapping"]
        if len(offsets) <= n_tokens:
            return text
        return text[offsets[-n_tokens][0] :].lstrip()
    return text[-n_tokens * 4 :].lstrip()


def _apply_overlap(
    chunks: list[dict[str, Any]], n_tokens: int, hf_tokenizer: Any | None
) -> list[dict[str, Any]]:
    """Start each chunk after the first with the tail of the one before it.

    The tail goes after the headings in ``embedding_text``, where the
    chunk's own text starts.
    """
    if n_tokens <= 0:
        return chunks
    previous = [chunk["text"] for chunk in chunks]
    for i in range(1, len(chunks)):
        tail = _tail(previous[i - 1], n_tokens, hf_tokenizer)
        if not tail:
            continue
        chunk = chunks[i]
        text = chunk["text"]
        joined = f"{tail}\n{text}"
        embedding_text = chunk["embedding_text"]
        if embedding_text.endswith(text):
            embedding_text = embedding_text[: len(embedding_text) - len(text)] + joined
        else:
            embedding_text = f"{tail}\n{embedding_text}"
        chunk["text"] = joined
        chunk["embedding_text"] = embedding_text
    return chunks


def _get_pdf_page_count(pdf_path: Path) -> int:
    """Get total page count from a PDF file using pypdfium2."""
    import pypdfium2

    pdf_doc = pypdfium2.PdfDocument(pdf_path)
    try:
        return len(pdf_doc)
    finally:
        pdf_doc.close()


def build_image_urls(
    dataset_id: str, doc_id: str, picture_ids: list[str] | str
) -> list[str]:
    """Build image endpoint URLs from chunk metadata.

    Uses dataset_id (not collection_name) in URLs to avoid leaking
    internal collection names in public-facing responses.

    Args:
        dataset_id: Dataset identifier (public-facing key)
        doc_id: Hash-based document identifier
        picture_ids: Picture filenames (e.g. "ab12cd34ef56.png"); a
            comma-joined string from a chunk written before arrays

    Returns:
        List of URI paths like
        ["/api/v1/datasets/{dataset_id}/images/{doc_id}/{uuid_hex}.png", ...]
    """
    urls: list[str] = []
    if not doc_id or not dataset_id:
        return urls
    if isinstance(picture_ids, str):
        picture_ids = picture_ids.split(",")
    for pic in picture_ids:
        if pic.strip():
            urls.append(
                f"{IMAGE_ENDPOINT_PREFIX}/{dataset_id}/images/{doc_id}/{pic.strip()}"
            )
    return urls


class DoclingBackend(Protocol):
    """Strategy that converts one document into chunk dicts.

    Implementations own the conversion transport (in-process docling,
    docling-serve, ...) but must write picture PNGs to ``images_dir``
    and return the chunk dict shape documented on
    ``DocumentChunker.parse_document``.
    """

    def convert_to_chunks(
        self,
        file: IngestFile,
        images_dir: Path,
        doc_id: str,
        get_chunker: Callable[[], Any],
        chunking: ChunkingSpec | None = None,
    ) -> list[dict[str, Any]]:
        """Convert ``file`` into chunk dicts, saving pictures to ``images_dir``.

        ``get_chunker`` lazily returns the HybridChunker appropriate for
        the file's content kind. A backend that chunks elsewhere — the PDF
        subprocess worker — builds its own from ``chunking`` instead.
        """
        ...


def _resolve_backend() -> DoclingBackend:
    """Pick the conversion backend from ``SYFT_DOCLING_SERVE_URL``.

    Unset: documents are converted in-process with the docling library
    (PDFs in isolated subprocesses). Set: conversion is delegated to
    that docling-serve instance; extraction and chunking still run
    locally.
    """
    if app_settings.docling_serve_url:
        from syft_space.components.chunking.docling_remote import (
            RemoteDoclingBackend,
        )
        from syft_space.components.chunking.docling_serve_client import (
            DoclingServeClient,
        )

        return RemoteDoclingBackend(
            DoclingServeClient(str(app_settings.docling_serve_url))
        )

    from syft_space.components.chunking.docling_local import LocalDoclingBackend

    return LocalDoclingBackend()


def derive_doc_id(external_id: str) -> str:
    """Stable document id for a source item.

    Derived rather than random so re-ingesting an edited item overwrites its
    chunks instead of adding a second copy, and so a tombstoned item's vectors
    can still be found from its external_id alone. Sixteen lowercase hex
    characters, which is the shape the image route already validates.
    """
    return hashlib.sha256(external_id.encode()).hexdigest()[:16]


class DocumentChunker:
    """Shared docling conversion + HybridChunker pipeline for all dataset types.

    Handles document conversion (through the resolved ``DoclingBackend``),
    tokenizer-aware chunking, and image extraction. The backend and the
    chunkers are lazily initialized and shared across instances; chunkers
    are cached per ``ChunkingSpec``, so datasets with different models or
    sizes share a process.

    Usage:
        chunker = DocumentChunker(ChunkingSpec.for_model(model))
        chunks = chunker.parse_document(file)
        # Each chunk is a dict with: text, embedding_text, doc_id,
        # page_numbers, headings, picture_ids, file_name, file_type, file_size
    """

    _backend_lock = threading.Lock()
    _chunker_lock = threading.Lock()

    # Shared across all instances
    _backend: DoclingBackend | None = None
    # Keyed by (spec, tabular): the accurate HF tokenizer for prose, the fast
    # heuristic for tabular sources (see _build_hybrid_chunker).
    _chunkers: dict[tuple[ChunkingSpec, bool], Any] = {}

    def __init__(self, spec: ChunkingSpec | None = None) -> None:
        self.spec = spec or default_chunking()

    def _get_backend(self) -> DoclingBackend:
        """Lazily resolve+cache the conversion backend (see _resolve_backend).

        Thread-safe via double-checked locking.
        """
        if DocumentChunker._backend is None:
            with self._backend_lock:
                if DocumentChunker._backend is None:
                    DocumentChunker._backend = _resolve_backend()
        return DocumentChunker._backend

    def _get_chunker(self, tabular: bool):
        """Lazily build+cache the HybridChunker for this spec and content kind.

        ``tabular`` selects the fast heuristic tokenizer (CSV/XLSX); otherwise
        the model's HF tokenizer (prose). Thread-safe via double-checked
        locking.
        """
        key = (self.spec, tabular)
        chunker = DocumentChunker._chunkers.get(key)
        if chunker is None:
            with self._chunker_lock:
                chunker = DocumentChunker._chunkers.get(key)
                if chunker is None:
                    chunker = _build_hybrid_chunker(heuristic=tabular, spec=self.spec)
                    DocumentChunker._chunkers[key] = chunker
        return chunker

    @staticmethod
    def get_page_images_dir(collection_name: str, doc_id: str) -> Path:
        """Get the directory for storing page images for a document."""
        return PAGE_IMAGES_BASE_DIR / collection_name / doc_id

    def parse_document(
        self, file: IngestFile, collection_name: str
    ) -> list[dict[str, Any]]:
        """Parse document into chunks with metadata and save images to disk.

        Uses docling for PDFs and other rich formats (DOCX, XLSX, HTML,
        etc.) with HybridChunker for tokenizer-aware chunking — via the
        in-process backend or a remote docling-serve instance, depending
        on ``SYFT_DOCLING_SERVE_URL``. Plain text/JSON files are handled
        directly without docling overhead.

        Args:
            file: IngestFile to parse
            collection_name: Dataset collection name (used for image storage partitioning)

        Returns:
            List of chunk dicts, each with keys:
                text: clean text for storage/display
                embedding_text: heading-enriched text for embedding
                doc_id: unique document identifier (UUID-based)
                page_numbers: list[int] of referenced pages
                headings: list[str] of section headings
                picture_ids: list[str] of extracted picture filenames
                file_name: original filename
                file_type: MIME type
                file_size: size in bytes
        """
        ext = Path(file.filename).suffix.lower()
        doc_id = derive_doc_id(file.external_id)

        # Simple text files - no docling overhead needed
        if ext in [".json", ".txt"]:
            content = file.path.read_text(encoding="utf-8")
            return [
                {
                    "text": content,
                    "embedding_text": content,
                    "doc_id": doc_id,
                    "page_numbers": [],
                    "headings": [],
                    "picture_ids": [],
                    "file_name": file.filename,
                    "file_type": ext,
                    "file_size": file.file_size or 0,
                }
            ]

        images_dir = self.get_page_images_dir(collection_name, doc_id)
        # doc_id is stable across re-ingests, so last time's pictures would
        # otherwise pile up beside the new ones under the same directory.
        if images_dir.exists():
            shutil.rmtree(images_dir, ignore_errors=True)

        tabular = ext in _TABULAR_EXTS

        def get_chunker():
            return self._get_chunker(tabular=tabular)

        chunks = self._get_backend().convert_to_chunks(
            file, images_dir, doc_id, get_chunker, chunking=self.spec
        )
        if tabular or self.spec.overlap_tokens <= 0:
            return chunks
        tokenizer = self._get_chunker(tabular=False).tokenizer
        hf_tokenizer = getattr(tokenizer, "tokenizer", None)
        return _apply_overlap(chunks, self.spec.overlap_tokens, hf_tokenizer)

    def purge_page_images(self, collection_name: str) -> None:
        """Purge all page images for a collection."""
        page_images_dir = PAGE_IMAGES_BASE_DIR / collection_name
        if page_images_dir.exists():
            shutil.rmtree(page_images_dir)
