"""The lexical index of one Chroma collection: SQLite FTS5 and sparse weights.

One SQLite file per collection under the Space home
(``~/.syft-space/lexical/<collection>.sqlite3``, beside ``chromadb`` and
``page_images``), named after the collection so a re-ingest's staging build
gets its own file and is swapped in with the collection.

Tables:

- ``chunks``: one row per chunk (Chroma id, ``doc_id``, whether it has
  sparse weights). Its integer ``id`` is the rowid of the other two.
- ``chunks_fts``: FTS5 over the chunk text, ``unicode61`` with
  ``remove_diacritics 2`` (``sesión`` matches ``sesion``). FTS5 ships no
  stemmer for Spanish, so words match as written, case and accents aside;
  ``bm25()`` ranks.
- ``sparse``: token id -> weight per chunk, for models with lexical weights
  (bge-m3); keyed by token so a query reads only its own tokens' rows.
- ``meta``: ``state`` is ``ready`` once the index holds every chunk of the
  collection, ``building`` while a backfill fills it, ``stale`` when it may
  have missed writes.

Metadata is not copied here: a query's filters are applied by Chroma, which
gets the lexical candidates by id with the query's ``where`` (``hybrid``).

Every method is synchronous and opens its own short connection; callers run
them in a thread. The default rollback journal keeps each index one file, so
a swap is a rename.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from syft_space.components.embeddings.sparse import SparseWeights

LEXICAL_BASE_DIR = Path.home() / ".syft-space" / "lexical"

READY: Final = "ready"
BUILDING: Final = "building"
STALE: Final = "stale"

TOKENIZER: Final = "unicode61 remove_diacritics 2"

# FTS5 query terms per query; a pasted paragraph is cut here.
_MAX_QUERY_TERMS = 64
_SQL_BATCH = 500

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    doc_id TEXT NOT NULL,
    has_sparse INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5 (text, tokenize='{TOKENIZER}');
CREATE TABLE IF NOT EXISTS sparse (
    token INTEGER NOT NULL,
    chunk INTEGER NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (token, chunk)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sparse_chunk ON sparse (chunk);
"""


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    doc_id: str
    text: str
    sparse: SparseWeights | None = None


@dataclass(frozen=True)
class IndexStats:
    state: str | None
    chunks: int
    sparse_chunks: int


def fts5_available() -> bool:
    """Whether this Python's SQLite has FTS5 with the tokenizer we use."""
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(
                f"CREATE VIRTUAL TABLE t USING fts5 (x, tokenize='{TOKENIZER}')"
            )
        return True
    except sqlite3.OperationalError:
        return False


def match_expression(query: str) -> str | None:
    """The query's words as an FTS5 ``OR`` of quoted terms; None without any.

    Quoting keeps FTS5 syntax (``AND``, ``NEAR``, ``*``, ``-``) inert.
    """
    terms = list(dict.fromkeys(re.findall(r"\w+", query.lower())))
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in terms[:_MAX_QUERY_TERMS])


def path_for(collection_name: str) -> Path:
    return LEXICAL_BASE_DIR / f"{collection_name}.sqlite3"


class LexicalIndex:
    """The lexical index file of one collection."""

    def __init__(self, collection_name: str) -> None:
        self.collection_name = collection_name

    @property
    def path(self) -> Path:
        return path_for(self.collection_name)

    def exists(self) -> bool:
        return self.path.exists()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.execute("PRAGMA foreign_keys = OFF")
        return conn

    # -- lifecycle -----------------------------------------------------

    def create(self, state: str) -> None:
        """Create the file if missing, with ``state`` when it is new."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('state', ?)", (state,)
            )

    def state(self) -> str | None:
        """``ready`` / ``building`` / ``stale``; None without a file."""
        if not self.exists():
            return None
        with closing(self._connect()) as conn:
            try:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'state'"
                ).fetchone()
            except sqlite3.OperationalError:
                return STALE
        return row[0] if row else STALE

    def set_state(self, state: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('state', ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (state,),
            )

    def stats(self) -> IndexStats:
        if not self.exists():
            return IndexStats(state=None, chunks=0, sparse_chunks=0)
        state = self.state()
        with closing(self._connect()) as conn:
            try:
                chunks, sparse = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(has_sparse), 0) FROM chunks"
                ).fetchone()
            except sqlite3.OperationalError:
                return IndexStats(state=STALE, chunks=0, sparse_chunks=0)
        return IndexStats(state=state, chunks=int(chunks), sparse_chunks=int(sparse))

    def drop(self) -> None:
        for path in (self.path, self.path.with_name(self.path.name + "-journal")):
            _retry(lambda p=path: p.unlink(missing_ok=True))

    def move_to(self, other: LexicalIndex) -> None:
        """Make this file ``other``'s, replacing what ``other`` had."""
        other.path.parent.mkdir(parents=True, exist_ok=True)
        _retry(lambda: os.replace(self.path, other.path))

    # -- writes --------------------------------------------------------

    def replace_documents(
        self, doc_ids: Iterable[str], rows: Sequence[ChunkRow]
    ) -> None:
        """Drop every chunk of ``doc_ids``, then write ``rows``."""
        with closing(self._connect()) as conn, conn:
            self._delete_where(conn, "doc_id", list(dict.fromkeys(doc_ids)))
            self._insert(conn, rows)

    def delete_documents(self, doc_ids: Sequence[str]) -> None:
        with closing(self._connect()) as conn, conn:
            self._delete_where(conn, "doc_id", list(doc_ids))

    def delete_chunks(self, chunk_ids: Sequence[str]) -> None:
        with closing(self._connect()) as conn, conn:
            self._delete_where(conn, "chunk_id", list(chunk_ids))

    def upsert_chunks(self, rows: Sequence[ChunkRow]) -> int:
        """Write the rows whose chunk is missing or holds other text; a chunk
        whose text is unchanged keeps its sparse weights. Returns rows written."""
        if not rows:
            return 0
        with closing(self._connect()) as conn, conn:
            stored: dict[str, str] = {}
            for batch in _batches([r.chunk_id for r in rows]):
                marks = ",".join("?" * len(batch))
                stored.update(
                    conn.execute(
                        "SELECT c.chunk_id, f.text FROM chunks c "  # nosec B608 - placeholders only
                        f"JOIN chunks_fts f ON f.rowid = c.id WHERE c.chunk_id IN ({marks})",
                        batch,
                    ).fetchall()
                )
            changed = [r for r in rows if stored.get(r.chunk_id) != r.text]
            self._delete_where(conn, "chunk_id", [r.chunk_id for r in changed])
            self._insert(conn, changed)
        return len(changed)

    def chunk_ids(self) -> set[str]:
        with closing(self._connect()) as conn:
            return {row[0] for row in conn.execute("SELECT chunk_id FROM chunks")}

    @staticmethod
    def _insert(conn: sqlite3.Connection, rows: Sequence[ChunkRow]) -> None:
        for row in rows:
            cursor = conn.execute(
                "INSERT INTO chunks (chunk_id, doc_id, has_sparse) VALUES (?, ?, ?)",
                (row.chunk_id, row.doc_id, int(row.sparse is not None)),
            )
            rowid = cursor.lastrowid
            conn.execute(
                "INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)", (rowid, row.text)
            )
            if row.sparse:
                conn.executemany(
                    "INSERT INTO sparse (token, chunk, weight) VALUES (?, ?, ?)",
                    [(token, rowid, weight) for token, weight in row.sparse.items()],
                )

    @staticmethod
    def _delete_where(conn: sqlite3.Connection, column: str, values: list[str]) -> None:
        for batch in _batches(values):
            marks = ",".join("?" * len(batch))
            rowids = [
                (r[0],)
                for r in conn.execute(
                    f"SELECT id FROM chunks WHERE {column} IN ({marks})",  # nosec B608 - column is one of two literals
                    batch,
                )
            ]
            if not rowids:
                continue
            conn.executemany("DELETE FROM chunks_fts WHERE rowid = ?", rowids)
            conn.executemany("DELETE FROM sparse WHERE chunk = ?", rowids)
            conn.executemany("DELETE FROM chunks WHERE id = ?", rowids)

    # -- reads ---------------------------------------------------------

    def search_bm25(
        self, query: str, limit: int, offset: int = 0
    ) -> list[tuple[str, float]]:
        """``(chunk id, BM25 score)``, best first; higher is better."""
        expression = match_expression(query)
        if expression is None:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT c.chunk_id, bm25(chunks_fts) AS score FROM chunks_fts "
                "JOIN chunks c ON c.id = chunks_fts.rowid "
                "WHERE chunks_fts MATCH ? ORDER BY score, c.id LIMIT ? OFFSET ?",
                (expression, limit, offset),
            ).fetchall()
        # FTS5's bm25() is negated so that ascending order is best first.
        return [(chunk_id, -float(score)) for chunk_id, score in rows]

    def search_sparse(
        self, query: SparseWeights, limit: int, offset: int = 0
    ) -> list[tuple[str, float]]:
        """``(chunk id, lexical matching score)``, best first."""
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


def _batches(values: list[str]) -> Iterable[list[str]]:
    for start in range(0, len(values), _SQL_BATCH):
        yield values[start : start + _SQL_BATCH]


def _retry(action, attempts: int = 5) -> None:
    """Run a file operation, retrying briefly: on Windows a search's open
    connection makes a rename or delete fail for a moment."""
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
