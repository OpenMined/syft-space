"""Reading the indexed chunks from one Space ChromaDB.

ChromaDB runs as a subprocess inside the Space container and listens on its
own port on 0.0.0.0. Hence two transports:

  * **http** — when ``chroma_host:chroma_port`` is reachable (published, or on
    the shared docker network). The main path: fast and without docker in the
    chain;
  * **docker exec** — the fallback: the same HTTP request executed by python
    inside the container, when the port is not reachable.

The transport is chosen once, on the first call.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import subprocess
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from syft_benchmark.config import Settings, SpaceConfig, get_settings

# There is no curl inside the container, but there is python — that is what we
# call ChromaDB with.
_STUB = """
import json, sys, urllib.error, urllib.request
req = json.loads(sys.stdin.read())
data = json.dumps(req["body"]).encode() if req["body"] is not None else None
url = "http://localhost:%d%s" % (req["port"], req["path"])
r = urllib.request.Request(url, data=data, method=req["method"],
                           headers={"Content-Type": "application/json"})
try:
    sys.stdout.write(urllib.request.urlopen(r, timeout=req["timeout"]).read().decode())
except urllib.error.HTTPError as e:
    sys.stderr.write("HTTP %s: %s" % (e.code, e.read().decode()[:500]))
    sys.exit(2)
except Exception as e:
    sys.stderr.write("%s: %s" % (type(e).__name__, e))
    sys.exit(3)
"""

_PAGE = 500  # how many chunks we pull in one request


class ChromaError(RuntimeError):
    """An error calling the Space ChromaDB."""


@dataclass(frozen=True, slots=True)
class Chunk:
    """One indexed chunk — the unit a question grows out of."""

    chunk_id: str
    doc_id: str
    chunk_index: int
    text: str
    file_name: str
    headings: str
    # The source file's path, as the Space's local file source records it
    # ("" for other sources).
    absolute_path: str = ""
    # Dates the Space wrote into the chunk metadata (ISO strings, "" when absent).
    published: str = ""
    indexed_at: str = ""
    # The document header the Space lifted into the chunk metadata: its
    # `doc_<key>` entries, keyed without the prefix. Empty for collections
    # indexed with the header left in the text of chunk 0.
    doc_meta: dict[str, str] = field(default_factory=dict, hash=False)


@dataclass(frozen=True, slots=True)
class Document:
    """A document assembled from its chunks."""

    doc_id: str
    title: str
    url: str
    source: str
    file_name: str
    chunks: list[Chunk]
    # Publication date: the ETL header's published_date, else the Space
    # source's "published". A date without a time names its whole day.
    published_at: datetime | None = None
    published_whole_day: bool = False
    # When the Space indexed the file (see load_documents for the source).
    indexed_at: datetime | None = None
    # The ETL header's ingested_at: when the scraper fetched the page.
    ingested_at: datetime | None = None
    # The ETL header's author ("" when absent).
    author: str = ""
    absolute_path: str = ""
    # The text fingerprint over all its chunks (text_fingerprint).
    fingerprint: str = ""
    # The article saver's optional header keys ("" when absent): "opinion"
    # from the page's opinion disclaimer, the outlet or agency a reprint came
    # from, the credited contributors.
    kind: str = ""
    reprint_of: str = ""
    contributors: str = ""
    # The material type named before generation (generation/material.py);
    # "" — not named.
    material_type: str = ""

    @property
    def dated_at(self) -> datetime | None:
        """The date the time window reads; see article_date."""
        return article_date(self)


def article_date(doc: Document) -> datetime | None:
    """The single rule for "is this article in the time window".

    The article's date is its publication date; without one, the time its file
    was indexed by the Space; the ETL scrape time only when neither is known.
    A publication date without a time stands for the whole day (UTC), so the
    day's last moment is returned: the article is in the window when any
    moment of that day is.
    """
    if doc.published_at is not None:
        if doc.published_whole_day:
            return doc.published_at + timedelta(days=1) - timedelta(microseconds=1)
        return doc.published_at
    return doc.indexed_at or doc.ingested_at


class ChromaClient:
    """A minimal ChromaDB v2 client for one Space."""

    def __init__(
        self,
        space: SpaceConfig,
        settings: Settings | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.space = space
        self.settings = settings or get_settings()
        self.timeout = timeout
        self.transport: str | None = None
        self._base = (
            f"/api/v2/tenants/{self.settings.chroma_tenant}"
            f"/databases/{self.settings.chroma_database}/collections"
        )

    # --- the transport ----------------------------------------------------
    def _http(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        url = f"http://{self.space.chroma_host}:{self.space.chroma_port}{path}"
        resp = httpx.request(method, url, json=body, timeout=self.timeout)
        if resp.status_code >= 400:
            raise ChromaError(
                f"{method} {path} -> {resp.status_code}: {resp.text[:400]}"
            )
        return resp.json()

    def _docker(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        if not self.space.container:
            raise ChromaError(
                f"Space {self.space.key!r} has no container set — "
                f"the fallback transport is unavailable"
            )
        payload = json.dumps(
            {
                "method": method,
                "path": path,
                "body": body,
                "port": self.settings.chroma_internal_port,
                "timeout": self.timeout,
            }
        )
        proc = subprocess.run(  # noqa: S603 - fixed command, name from the config
            ["docker", "exec", "-i", self.space.container, "python", "-c", _STUB],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=self.timeout + 30,
            check=False,
        )
        if proc.returncode != 0:
            raise ChromaError(
                f"docker exec {self.space.container}: "
                f"{(proc.stderr or '').strip()[:400]}"
            )
        return json.loads(proc.stdout)

    def _pick_transport(self) -> str:
        """Try HTTP, and on failure fall back to docker exec."""
        if self.space.chroma_port:
            try:
                self._http("GET", "/api/v2/heartbeat", None)
                return "http"
            except Exception:  # noqa: BLE001 - any failure means "try the fallback"
                pass
        try:
            self._docker("GET", "/api/v2/heartbeat", None)
            return "docker"
        except Exception as exc:
            raise ChromaError(
                f"the ChromaDB of node {self.space.key!r} is unreachable both at "
                f"{self.space.chroma_host}:{self.space.chroma_port} and through "
                f"container {self.space.container or '—'}: {exc}"
            ) from exc

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Any:
        if self.transport is None:
            self.transport = self._pick_transport()
        if self.transport == "http":
            return self._http(method, path, body)
        return self._docker(method, path, body)

    # --- collections ------------------------------------------------------
    def collections(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] | None = self.request("GET", self._base)
        return result or []

    def collection_id(self, collection_name: str) -> str | None:
        """The Space stores it under the name Collection_<collectionName>."""
        wanted = {collection_name, f"Collection_{collection_name}"}
        for coll in self.collections():
            if coll.get("name") in wanted:
                return str(coll["id"])
        return None

    def count(self, collection_id: str) -> int:
        return int(self.request("GET", f"{self._base}/{collection_id}/count"))

    def iter_chunks(self, collection_id: str) -> Iterator[Chunk]:
        """Return all the chunks of a collection, page by page."""
        offset = 0
        while True:
            page = self.request(
                "POST",
                f"{self._base}/{collection_id}/get",
                {
                    "limit": _PAGE,
                    "offset": offset,
                    "include": ["documents", "metadatas"],
                },
            )
            ids: list[str] = page.get("ids") or []
            if not ids:
                return
            documents: list[str] = page.get("documents") or []
            metadatas: list[dict[str, Any]] = page.get("metadatas") or []
            for i, chunk_id in enumerate(ids):
                meta = metadatas[i] if i < len(metadatas) else {}
                yield Chunk(
                    chunk_id=chunk_id,
                    doc_id=str(meta.get("doc_id") or chunk_id.rsplit("_", 1)[0]),
                    chunk_index=int(meta.get("chunk_index") or 0),
                    text=(documents[i] if i < len(documents) else "") or "",
                    file_name=str(meta.get("file_name") or ""),
                    headings=_text(meta.get("headings"), " > "),
                    absolute_path=str(meta.get("absolute_path") or ""),
                    published=str(meta.get("published") or ""),
                    indexed_at=_indexed_at(meta),
                    doc_meta=_doc_meta(meta),
                )
            if len(ids) < _PAGE:
                return
            offset += len(ids)

    def doc_ids_by_path(self, collection_id: str, paths: list[str]) -> dict[str, str]:
        """The document id of each of ``paths`` the collection holds, matched
        on the chunks' ``absolute_path``; paths it does not hold are left out."""
        wanted = list(dict.fromkeys(paths))
        lookup = set(wanted)
        found: dict[str, str] = {}
        if not wanted:
            return found
        offset = 0
        while True:
            page = self.request(
                "POST",
                f"{self._base}/{collection_id}/get",
                {
                    "where": {"absolute_path": {"$in": wanted}},
                    "limit": _PAGE,
                    "offset": offset,
                    "include": ["metadatas"],
                },
            )
            ids: list[str] = page.get("ids") or []
            metadatas: list[dict[str, Any]] = page.get("metadatas") or []
            for i, chunk_id in enumerate(ids):
                meta = (metadatas[i] if i < len(metadatas) else None) or {}
                path = str(meta.get("absolute_path") or "")
                if path in lookup:
                    doc_id = str(meta.get("doc_id") or chunk_id.rsplit("_", 1)[0])
                    found.setdefault(path, doc_id)
            if len(ids) < _PAGE:
                return found
            offset += len(ids)


# ---------------------------------------------------------------------------
# Parsing the chunks
# ---------------------------------------------------------------------------

# The YAML header the ETL puts on every file. The Space strips it before
# indexing and writes its fields into every chunk's metadata as `doc_<key>`
# (see _doc_meta). A collection without those keys has it at the start of
# chunk 0, where strip_header reads it.
_HEADER_KEYS = frozenset(
    {
        "title",
        "source",
        "author",
        "url",
        "published_date",
        "ingested_at",
        "method",
        "tags",
        "category",
        "updated_at",
        "type",
        "feed_id",
        # Optional keys of the article saver (1.5.0).
        "contributors",
        "kind",
        "reprint_of",
    }
)

# The rubbish an article scraper drags along with the text: consent banners,
# footers, invitations to subscribe. Questions about them are meaningless — the
# model honestly asks "why does the site need functional cookies", and such a
# pair clutters the benchmark.
_BOILERPLATE = (
    "cookie",
    "privacy policy",
    "consent",
    "newsletter",
    "subscribe",
    "sign in",
    "all rights reserved",
    "terms of service",
    "advertis",
    "tracking technolog",
    "user agreement",
    "opt out",
    "do not sell",
)

# The screening threshold: we count ALL occurrences of the markers, not how many
# distinct ones there are. A consent banner repeats "cookie" a dozen times,
# whereas an ordinary paragraph mentions a subscription once and stays in work.
_BOILERPLATE_LIMIT = 3


# The date formats found in ETL headers besides ISO. The list is deliberately
# short: an unparsed date is "there is no date", and such a document is not cut
# off by the window but let through with a note. Silently discarding material
# over a format would be worse than any imprecision of the window.
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


def parse_day(raw: str) -> tuple[datetime, bool] | None:
    """The date and whether it names a whole day (no time given), or None.

    Always returned with a time zone (naive means UTC): a naive time cannot be
    compared with the window boundary.
    """
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return None

    whole_day = False
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        whole_day = len(text) <= 10 and "T" not in text and ":" not in text
    except ValueError:
        parsed = None
        for form in _DATE_FORMATS:
            try:
                parsed = datetime.strptime(text, form)
                whole_day = True
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)), whole_day


def parse_date(raw: str) -> datetime | None:
    """The date from the document header, or None if it cannot be parsed."""
    found = parse_day(raw)
    return found[0] if found else None


def _indexed_at(meta: dict[str, Any]) -> str:
    """When the Space indexed the file: its "syft_indexed_at" stamp.

    Without the stamp, a local file falls back to its modification time, which
    that source stores as "updated". For other sources "updated" is the post's
    edit date, not an index time.
    """
    stamped = meta.get("syft_indexed_at")
    if stamped:
        return str(stamped)
    if meta.get("source") == "local_file" and meta.get("updated"):
        return str(meta["updated"])
    return ""


_DOC_PREFIX = "doc_"
# The Space's own chunk key that shares the header prefix.
_NOT_HEADER = frozenset({"doc_id"})


def _text(value: Any, sep: str = ", ") -> str:
    """A metadata value as text. Chroma 1.5 keeps list fields as arrays;
    collections indexed before that hold them comma-joined."""
    if isinstance(value, list):
        return sep.join(str(item).strip() for item in value if str(item).strip())
    return "" if value is None else str(value).strip()


def _doc_meta(meta: dict[str, Any]) -> dict[str, str]:
    """The header fields the Space put into the chunk metadata as `doc_<key>`."""
    found = {
        key[len(_DOC_PREFIX) :]: _text(value)
        for key, value in meta.items()
        if key.startswith(_DOC_PREFIX) and key not in _NOT_HEADER
    }
    return {key: value for key, value in found.items() if value}


def strip_header(text: str) -> tuple[str, dict[str, str]]:
    """Cut off lines of the form `key: "value"` and return them separately."""
    header: dict[str, str] = {}
    body: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        key, sep, value = stripped.partition(":")
        if sep and not body and key.strip().lower() in _HEADER_KEYS:
            header[key.strip().lower()] = value.strip().strip('"').strip("'")
            continue
        if not body and stripped in ("---", ""):
            continue
        body.append(line)
    return "\n".join(body).strip(), header


FINGERPRINT_SCHEME = "sha256-nfkc-nows"


def without_overlap(texts: Sequence[str]) -> list[str]:
    """Chunk texts with the overlap cut off.

    A Space chunking with overlap starts each chunk after the first with the
    tail of the one before it and a line break (``tail\\nown text``). The
    longest such prefix that ends the previous chunk is cut.
    """
    found = list(texts[:1])
    for previous, text in itertools.pairwise(texts):
        cut = 0
        at = text.find("\n")
        while 0 < at <= len(previous):
            if previous.endswith(text[:at]):
                cut = at + 1
            at = text.find("\n", at + 1)
        found.append(text[cut:])
    return found


def text_fingerprint(texts: Sequence[str]) -> str:
    """The fingerprint of an article's text, independent of its chunking.

    sha256 (hex) of the article's chunk texts in ``chunk_index`` order, the
    overlap cut off (``without_overlap``), concatenated, NFKC-normalised,
    with every whitespace character removed. Chunk boundaries, the separators
    between chunks and line wrapping fall away; any change to the words or
    punctuation changes it. The texts are the indexed body: the front matter
    the Space lifts into ``doc_*`` metadata is not part of it, and a header
    left at the start of chunk 0 is cut off first (``strip_header``). Every
    chunk counts, boilerplate too.
    """
    joined = unicodedata.normalize("NFKC", "".join(without_overlap(texts)))
    body = "".join(joined.split())
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def is_useful(text: str, min_chars: int) -> bool:
    """Whether the chunk will do as the basis for a question."""
    if len(text) < min_chars:
        return False
    lowered = text.lower()
    hits = sum(lowered.count(marker) for marker in _BOILERPLATE)
    return hits < _BOILERPLATE_LIMIT


def load_documents(
    client: ChromaClient,
    collection_id: str,
    min_chars: int | None = None,
) -> list[Document]:
    """Assemble a collection into documents.

    The metadata comes from the header, the body from the chunks. The header
    is the chunks' `doc_*` metadata when the Space wrote it; then chunk 0 is
    body text and is taken as is. Otherwise the header is cut off the start of
    chunk 0 by strip_header.

    A rig corpus is dozens of documents and hundreds of chunks, so the collection
    fits into memory whole; for a corpus orders of magnitude larger, page-by-page
    processing belongs here.
    """
    threshold = client.settings.min_chunk_chars if min_chars is None else min_chars

    by_doc: dict[str, list[Chunk]] = {}
    for chunk in client.iter_chunks(collection_id):
        by_doc.setdefault(chunk.doc_id, []).append(chunk)

    documents: list[Document] = []
    for doc_id, chunks in by_doc.items():
        chunks.sort(key=lambda c: c.chunk_index)
        lifted = next((c.doc_meta for c in chunks if c.doc_meta), None)
        if lifted is not None:
            first_body, header = chunks[0].text, lifted
        else:
            first_body, header = strip_header(chunks[0].text)

        useful: list[Chunk] = []
        for position, chunk in enumerate(chunks):
            text = first_body if position == 0 else chunk.text
            if is_useful(text, threshold):
                useful.append(replace(chunk, text=text))

        file_name = chunks[0].file_name
        published = parse_day(header.get("published_date", "")) or parse_day(
            chunks[0].published
        )
        documents.append(
            Document(
                doc_id=doc_id,
                title=header.get("title") or file_name,
                url=header.get("url", ""),
                source=header.get("source", ""),
                file_name=file_name,
                chunks=useful,
                published_at=published[0] if published else None,
                published_whole_day=published[1] if published else False,
                indexed_at=parse_date(chunks[0].indexed_at),
                ingested_at=parse_date(header.get("ingested_at", "")),
                author=header.get("author", ""),
                absolute_path=chunks[0].absolute_path,
                fingerprint=text_fingerprint(
                    [first_body, *(chunk.text for chunk in chunks[1:])]
                ),
                kind=header.get("kind", ""),
                reprint_of=header.get("reprint_of", ""),
                contributors=header.get("contributors", ""),
            )
        )

    documents.sort(key=lambda d: d.file_name)
    return documents
