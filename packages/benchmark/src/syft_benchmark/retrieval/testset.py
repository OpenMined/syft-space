"""Test sets: named, versioned, frozen questions with gold, for retrieval.

A set is taken from the stored questions of any run (``create``) and copies
everything a measurement needs, so it outlives the pairs and moves between
installations as JSON (``export_set`` / ``import_set``).

Gold per item, by what the question carries (``GoldLevel``):

  * ``full`` — ``meta.gold`` written at generation (``generation/gold.py``);
  * ``derived`` — an older question without it, on request: the article by
    ``file_name`` and, for masking and MCQ, the answer sentence found verbatim
    in the stored chunk text (``QaPair.context``); no fingerprint;
  * ``article_only`` — an older question: the article by ``file_name``, no
    evidence, no fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from syft_benchmark.config import ExpectedBehavior, PairStatus
from syft_benchmark.db.models import CombinedMember, Job, QaPair, TestSet, TestSetItem
from syft_benchmark.generation import gold
from syft_benchmark.generation.generators import GENERATORS

FORMAT = "syft-benchmark/test-set"
FORMAT_VERSION = 1


class GoldLevel(StrEnum):
    FULL = "full"
    DERIVED = "derived"
    ARTICLE_ONLY = "article_only"


# The kinds whose gold answer sentence is quoted, not reworded: found verbatim
# in the stored chunk it is evidence; anything looser is not trusted on an
# old question.
DERIVABLE = frozenset(
    {"named_entity_masking", "numeric_masking", "temporal_masking", "mcq"}
)


class Refused(ValueError):
    """The request cannot make a set (nothing selected, unknown job, bad name)."""


class Conflict(Exception):
    """A set with this name and version exists, or the set is in use."""


@dataclass(slots=True)
class Selection:
    """Which stored questions a set is taken from.

    ``jobs`` and ``target`` narrow together; at least one is needed. A
    combined job stands for its member jobs. ``created_to`` is exclusive.
    """

    target: str = ""
    jobs: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=lambda: [PairStatus.ACTIVE.value])
    kinds: list[str] = field(default_factory=list)
    created_from: datetime | None = None
    created_to: datetime | None = None
    exclude: list[str] = field(default_factory=list)
    derive_evidence: bool = False

    def describe(self, jobs: Sequence[str]) -> dict[str, Any]:
        return {
            "target": self.target,
            "jobs": list(self.jobs),
            "member_jobs": [job for job in jobs if job not in self.jobs],
            "statuses": list(self.statuses),
            "kinds": list(self.kinds),
            "created_from": _iso(self.created_from),
            "created_to": _iso(self.created_to),
            "exclude": list(self.exclude),
            "derive_evidence": self.derive_evidence,
        }


def _iso(moment: datetime | None) -> str | None:
    return _utc(moment).isoformat() if moment is not None else None


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _expand_jobs(session: Session, jobs: Sequence[str]) -> list[str]:
    """The jobs as given, a combined one replaced by its members."""
    wanted = list(dict.fromkeys(job.strip() for job in jobs if job.strip()))
    if not wanted:
        return []
    rows = {
        row.id: row for row in session.scalars(select(Job).where(Job.id.in_(wanted)))
    }
    missing = [job for job in wanted if job not in rows]
    if missing:
        raise Refused(f"no such job: {', '.join(missing)}")
    members = session.execute(
        select(CombinedMember.combined_job_id, CombinedMember.member_job_id)
        .where(CombinedMember.combined_job_id.in_(wanted))
        .order_by(CombinedMember.position)
    ).all()
    by_combined: dict[str, list[str]] = {}
    for combined, member in members:
        by_combined.setdefault(combined, []).append(member)
    expanded: list[str] = []
    for job in wanted:
        expanded.extend(by_combined.get(job, [job]))
    return list(dict.fromkeys(expanded))


def select_pairs(
    session: Session, selection: Selection
) -> tuple[list[QaPair], list[str]]:
    """The pairs a selection names, oldest first, exclusions not yet applied;
    and the job ids it was read over."""
    if not selection.target.strip() and not selection.jobs:
        raise Refused("name a target or at least one job")
    jobs = _expand_jobs(session, selection.jobs)
    query = select(QaPair)
    if selection.target.strip():
        query = query.where(QaPair.space == selection.target.strip())
    if jobs:
        query = query.where(QaPair.job_id.in_(jobs))
    if selection.statuses:
        query = query.where(QaPair.status.in_(selection.statuses))
    if selection.kinds:
        query = query.where(QaPair.generator.in_(selection.kinds))
    if selection.created_from is not None:
        query = query.where(QaPair.created_at >= _utc(selection.created_from))
    if selection.created_to is not None:
        query = query.where(QaPair.created_at < _utc(selection.created_to))
    pairs = list(session.scalars(query.order_by(QaPair.created_at, QaPair.id)))
    return pairs, jobs


def _is_control(pair: QaPair) -> bool:
    spec = GENERATORS.get(pair.generator)
    if spec is not None:
        return spec.is_control
    return pair.expected_behavior != ExpectedBehavior.ANSWER.value


def _derived_evidence(pair: QaPair) -> list[dict[str, Any]]:
    """Evidence found verbatim in the stored chunk text, or none."""
    if pair.generator not in DERIVABLE or not pair.context.strip():
        return []
    found = gold.evidence_in_text(
        pair.generator,
        pair.question,
        pair.answer,
        pair.meta or {},
        pair.chunk_id,
        pair.context,
    )
    if found and all(item["match"] == gold.EXACT for item in found):
        return found
    return []


def gold_of(pair: QaPair, *, derive: bool) -> tuple[GoldLevel, dict[str, Any]] | None:
    """A pair's gold for a set; None when it names no article."""
    stored = (pair.meta or {}).get(gold.META)
    if isinstance(stored, dict) and stored.get("articles"):
        return GoldLevel.FULL, stored
    if not pair.file_name.strip():
        return None
    evidence = _derived_evidence(pair) if derive else []
    return (
        GoldLevel.DERIVED if evidence else GoldLevel.ARTICLE_ONLY,
        {
            "version": gold.VERSION,
            "control": _is_control(pair),
            "articles": [
                {
                    "file_name": pair.file_name,
                    "doc_id": pair.doc_id,
                    "fingerprint": None,
                    "chunk_ids": [pair.chunk_id] if pair.chunk_id else [],
                }
            ],
            "evidence": evidence,
        },
    )


def _item(pair: QaPair, level: GoldLevel, found: dict[str, Any]) -> dict[str, Any]:
    return {
        "qa_id": pair.id,
        "job_id": pair.job_id,
        "kind": pair.generator,
        "expected_behavior": pair.expected_behavior,
        "control": bool(found.get("control", _is_control(pair))),
        "question": pair.question,
        "answer": pair.answer,
        "gold_level": level.value,
        "gold": found,
    }


_ITEM_FIELDS = (
    "qa_id",
    "job_id",
    "kind",
    "expected_behavior",
    "control",
    "question",
    "answer",
    "gold_level",
    "gold",
)


def digest(items: Sequence[dict[str, Any]]) -> str:
    """sha256 of the items in order, canonical JSON."""
    body = json.dumps(
        [{key: item[key] for key in _ITEM_FIELDS} for item in items],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def count(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    levels = Counter(item["gold_level"] for item in items)
    return {
        "items": len(items),
        "control": sum(1 for item in items if item["control"]),
        "by_kind": dict(sorted(Counter(item["kind"] for item in items).items())),
        "gold": {level.value: levels.get(level.value, 0) for level in GoldLevel},
    }


def _check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise Refused("a test set needs a name")
    if len(name) > 120:
        raise Refused("a test set name is at most 120 characters")
    return name


def _version(session: Session, name: str, version: int | None) -> int:
    if version is not None:
        if version < 1:
            raise Refused("a version is a positive number")
        return version
    latest = session.scalar(
        select(func.max(TestSet.version)).where(TestSet.name == name)
    )
    return (latest or 0) + 1


def _store(
    session: Session,
    *,
    name: str,
    version: int,
    corpus: str,
    notes: str,
    source: dict[str, Any],
    items: Sequence[dict[str, Any]],
    counts: dict[str, Any],
) -> TestSet:
    row = TestSet(
        id=uuid.uuid4().hex,
        name=name,
        version=version,
        corpus=corpus,
        notes=notes,
        source=source,
        item_count=len(items),
        counts=counts,
        digest=digest(items),
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
            session.add_all(
                TestSetItem(test_set_id=row.id, position=position, **item)
                for position, item in enumerate(items)
            )
            session.flush()
    except IntegrityError as exc:
        raise Conflict(f"test set {name} v{version} already exists") from exc
    return row


def create(
    session: Session,
    name: str,
    selection: Selection,
    *,
    version: int | None = None,
    corpus: str = "",
    notes: str = "",
) -> TestSet:
    """Freeze the selected questions into a new set.

    Excluded ids, repeats of a question already taken (same kind and text)
    and pairs naming no article are left out and counted.
    """
    name = _check_name(name)
    pairs, jobs = select_pairs(session, selection)
    excluded = set(selection.exclude)
    seen: set[tuple[str, str]] = set()
    items: list[dict[str, Any]] = []
    taken: list[QaPair] = []
    left_out = Counter[str]()
    for pair in pairs:
        if pair.id in excluded:
            left_out["excluded"] += 1
            continue
        key = (pair.generator, pair.question_hash)
        if key in seen:
            left_out["duplicates"] += 1
            continue
        found = gold_of(pair, derive=selection.derive_evidence)
        if found is None:
            left_out["no_article"] += 1
            continue
        seen.add(key)
        taken.append(pair)
        items.append(_item(pair, *found))
    if not items:
        raise Refused("the selection holds no questions")
    collections = sorted({pair.collection for pair in taken if pair.collection})
    source = {
        "selection": selection.describe(jobs),
        "targets": sorted({pair.space for pair in taken}),
        "collections": collections,
    }
    counts = {
        **count(items),
        "selected": len(pairs),
        "excluded": left_out["excluded"],
        "duplicates": left_out["duplicates"],
        "no_article": left_out["no_article"],
    }
    return _store(
        session,
        name=name,
        version=_version(session, name, version),
        corpus=corpus.strip() or ", ".join(collections),
        notes=notes,
        source=source,
        items=items,
        counts=counts,
    )


def all_sets(session: Session, *, target: str = "") -> list[TestSet]:
    """Every set by name, then version; ``target`` keeps the
    sets taken from that target's questions."""
    rows = list(
        session.scalars(select(TestSet).order_by(TestSet.name, TestSet.version))
    )
    if target:
        rows = [row for row in rows if from_target(row, target)]
    return rows


def from_target(row: TestSet, target: str) -> bool:
    """Whether a set was taken from this target's questions on this
    installation (an imported one never is)."""
    return "imported" not in row.source and target in row.source.get("targets", [])


def items_of(session: Session, set_id: str) -> list[TestSetItem]:
    return list(
        session.scalars(
            select(TestSetItem)
            .where(TestSetItem.test_set_id == set_id)
            .order_by(TestSetItem.position)
        )
    )


def delete(session: Session, row: TestSet) -> None:
    """Delete a set and its items; a set something refers to stays."""
    try:
        with session.begin_nested():
            session.delete(row)
            session.flush()
    except IntegrityError as exc:
        raise Conflict(f"test set {row.name} v{row.version} is in use") from exc


def summary(row: TestSet) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "corpus": row.corpus,
        "notes": row.notes,
        "source": row.source,
        "item_count": row.item_count,
        "counts": row.counts,
        "digest": row.digest,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def item_view(item: TestSetItem, *, texts: bool) -> dict[str, Any]:
    """One item; without ``texts`` no question, answer or evidence text, only
    what traces it and the articles it rests on."""
    view: dict[str, Any] = {
        "position": item.position,
        "qa_id": item.qa_id,
        "job_id": item.job_id,
        "kind": item.kind,
        "expected_behavior": item.expected_behavior,
        "control": item.control,
        "gold_level": item.gold_level,
    }
    if texts:
        return {
            **view,
            "question": item.question,
            "answer": item.answer,
            "gold": item.gold,
        }
    return {
        **view,
        "articles": [
            {
                "file_name": article.get("file_name", ""),
                "fingerprint": article.get("fingerprint"),
            }
            for article in item.gold.get("articles", [])
        ],
        "evidence_items": len(item.gold.get("evidence", [])),
    }


def export_set(session: Session, row: TestSet) -> dict[str, Any]:
    """The set as a self-contained JSON document."""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "test_set": {
            key: value for key, value in summary(row).items() if key != "item_count"
        },
        "items": [
            {key: getattr(item, key) for key in _ITEM_FIELDS}
            for item in items_of(session, row.id)
        ],
    }


def _read_items(document: dict[str, Any]) -> list[dict[str, Any]]:
    raw = document.get("items")
    if not isinstance(raw, list) or not raw:
        raise Refused("the export holds no items")
    items: list[dict[str, Any]] = []
    for number, item in enumerate(raw):
        if not isinstance(item, dict):
            raise Refused(f"item {number} is not an object")
        missing = [key for key in _ITEM_FIELDS if key not in item]
        if missing:
            raise Refused(f"item {number} lacks {', '.join(missing)}")
        if item["gold_level"] not in set(GoldLevel):
            raise Refused(f"item {number}: unknown gold_level {item['gold_level']!r}")
        if not isinstance(item["gold"], dict):
            raise Refused(f"item {number}: gold is not an object")
        items.append({key: item[key] for key in _ITEM_FIELDS})
    return items


def import_set(
    session: Session,
    document: dict[str, Any],
    *,
    name: str = "",
    version: int | None = None,
) -> tuple[TestSet, bool]:
    """Store an exported set; the row and whether it was created.

    Under its own name and version unless others are given. The same name and
    version with the same items is the set already here (not created again);
    with other items it is a conflict.
    """
    if document.get("format") != FORMAT:
        raise Refused(f"not a test set export (format is not {FORMAT!r})")
    if document.get("format_version") != FORMAT_VERSION:
        raise Refused(
            f"export format version {document.get('format_version')!r} is not "
            f"{FORMAT_VERSION}"
        )
    meta = document.get("test_set")
    if not isinstance(meta, dict):
        raise Refused("the export lacks test_set")
    items = _read_items(document)
    exported_digest = meta.get("digest")
    if exported_digest and exported_digest != digest(items):
        raise Refused("the items do not match the export's digest")
    name = _check_name(name or str(meta.get("name") or ""))
    wanted_version = version if version is not None else meta.get("version")
    if not isinstance(wanted_version, int) or wanted_version < 1:
        raise Refused("the export lacks a version")
    existing = session.scalar(
        select(TestSet).where(TestSet.name == name, TestSet.version == wanted_version)
    )
    if existing is not None:
        if existing.digest == digest(items):
            return existing, False
        raise Conflict(
            f"test set {name} v{wanted_version} exists here with other items"
        )
    source = dict(meta.get("source") or {})
    source["imported"] = {
        "id": meta.get("id"),
        "name": meta.get("name"),
        "version": meta.get("version"),
        "created_at": meta.get("created_at"),
        "exported_at": document.get("exported_at"),
    }
    row = _store(
        session,
        name=name,
        version=wanted_version,
        corpus=str(meta.get("corpus") or ""),
        notes=str(meta.get("notes") or ""),
        source=source,
        items=items,
        counts={**(meta.get("counts") or {}), **count(items)},
    )
    return row, True
