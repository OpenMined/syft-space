"""bge-m3's lexical weights for one Chroma collection: the word-match half of
hybrid search.

One SQLite file per collection under the Space home
(``~/.syft-space/sparse/<collection>.sqlite3``, beside ``chromadb`` and
``page_images``). Chroma keeps the text, vectors and metadata; this file holds
only token id -> weight per chunk, keyed by token so a query reads only its
own tokens' rows.

``meta`` records the id of the Chroma collection the file describes, so a
collection dropped and created again under the same name gets a fresh file,
and a ``state``: ``ready`` while the file holds every chunk of the
collection, ``stale`` once it may have missed one. Hybrid search runs
vector-only on a stale file; a re-ingest of the dataset makes it ready again
once the file holds as many chunks as the collection.

Every method is synchronous and opens its own short connection; callers run
them in a thread.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from syft_space.components.embeddings.sparse import SparseWeights

SPARSE_BASE_DIR = Path.home() / ".syft-space" / "sparse"

READY: Final = "ready"
STALE: Final = "stale"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    doc_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id);
CREATE TABLE IF NOT EXISTS sparse (
    token INTEGER NOT NULL,
    chunk INTEGER NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (token, chunk)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sparse_chunk ON sparse (chunk);
"""


@dataclass(frozen=True)
class ChunkWeights:
    chunk_id: str
    doc_id: str
    weights: SparseWeights


class SparseIndex:
    """The sparse-weights file of one collection."""

    def __init__(self, collection_name: str) -> None:
        self.collection_name = collection_name

    @property
    def path(self) -> Path:
        return SPARSE_BASE_DIR / f"{self.collection_name}.sqlite3"

    def exists(self) -> bool:
        return self.path.exists()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30)

    # -- lifecycle -----------------------------------------------------

    def open_for(self, collection_id: str, collection_empty: bool) -> None:
        """Make the file describe collection ``collection_id``.

        A file of another collection (one dropped and created again) is
        replaced. A new file is ``ready`` when the collection holds nothing
        yet, else ``stale``: the chunks already there have no weights here.
        """
        if self.exists() and self.describes() != collection_id:
            self.drop()
        if self.exists():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(_SCHEMA)
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("collection_id", collection_id),
                    ("state", READY if collection_empty else STALE),
                ],
            )

    def describes(self) -> str | None:
        """The id of the collection the file was built for; None without one."""
        return self._meta("collection_id")

    def state(self) -> str | None:
        """``ready`` / ``stale``; None without a file."""
        if not self.exists():
            return None
        return self._meta("state") or STALE

    def mark_stale(self) -> None:
        self._set_state(STALE)

    def mark_ready(self) -> None:
        self._set_state(READY)

    def _set_state(self, state: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = 'state'", (state,))

    def drop(self) -> None:
        for path in (self.path, self.path.with_name(self.path.name + "-journal")):
            _retry(lambda p=path: p.unlink(missing_ok=True))

    def _meta(self, key: str) -> str | None:
        if not self.exists():
            return None
        with closing(self._connect()) as conn:
            try:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = ?", (key,)
                ).fetchone()
            except sqlite3.OperationalError:
                return None
        return row[0] if row else None

    # -- writes --------------------------------------------------------

    def replace_document(self, doc_id: str, rows: Sequence[ChunkWeights]) -> None:
        """Drop every chunk of ``doc_id``, then write ``rows``."""
        with closing(self._connect()) as conn, conn:
            rowids = [
                (r[0],)
                for r in conn.execute(
                    "SELECT id FROM chunks WHERE doc_id = ?", (doc_id,)
                )
            ]
            conn.executemany("DELETE FROM sparse WHERE chunk = ?", rowids)
            conn.executemany("DELETE FROM chunks WHERE id = ?", rowids)
            for row in rows:
                rowid = conn.execute(
                    "INSERT INTO chunks (chunk_id, doc_id) VALUES (?, ?)",
                    (row.chunk_id, row.doc_id),
                ).lastrowid
                conn.executemany(
                    "INSERT INTO sparse (token, chunk, weight) VALUES (?, ?, ?)",
                    [(int(t), rowid, float(w)) for t, w in row.weights.items()],
                )

    # -- reads ---------------------------------------------------------

    def chunk_count(self) -> int:
        if not self.exists():
            return 0
        with closing(self._connect()) as conn:
            try:
                return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            except sqlite3.OperationalError:
                return 0

    def search(
        self, query: SparseWeights, limit: int, offset: int = 0
    ) -> list[tuple[str, float]]:
        """``(chunk id, lexical matching score)``, best first: the sum over
        the tokens query and chunk share of the product of their weights."""
        terms = [(int(t), float(w)) for t, w in query.items() if w > 0]
        if not terms:
            return []
        values = ",".join("(?, ?)" for _ in terms)
        params: list[float | int] = [v for term in terms for v in term]
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"WITH q (token, weight) AS (VALUES {values}) "  # nosec B608 - placeholders only
                "SELECT c.chunk_id, SUM(s.weight * q.weight) AS score FROM q "
                "JOIN sparse s ON s.token = q.token JOIN chunks c ON c.id = s.chunk "
                "GROUP BY s.chunk ORDER BY score DESC, s.chunk LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [(chunk_id, float(score)) for chunk_id, score in rows]


def _retry(action, attempts: int = 5) -> None:
    """Run a file operation, retrying briefly: on Windows a search's open
    connection makes a delete fail for a moment."""
    for attempt in range(attempts):
        try:
            action()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.1 * (attempt + 1))
