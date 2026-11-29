"""Test sets: frozen questions with gold, taken from any run's generation.

What a set takes (filters, exclusions, repeats), the gold each item gets by
what its pair carries, that a set never changes, that it travels between
installations as JSON, and that the service routes keep the texts to the
console.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from syft_benchmark.db.models import (
    CombinedMember,
    Job,
    QaPair,
    TestSet,
    TestSetItem,
)
from syft_benchmark.db.session import session_scope
from syft_benchmark.generation import gold
from syft_benchmark.generation.extractive import FILL_IN_PREFIX
from syft_benchmark.generation.pipeline import question_hash
from syft_benchmark.retrieval import testset

from support import AUTH, add_rows, console_auth

KEY = "pytest-testset"
KEY2 = "pytest-testset-other"
JOB = "pytest-ts-job-a"
OTHER_JOB = "pytest-ts-job-b"
COMBINED = "pytest-ts-combined"
NAME = "pytest-ts"

T0 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
CHUNK = (
    "The council met on Monday. Revenue rose to 4.2 billion pesos in 2025, "
    "the ministry said. Officials expect more growth next year."
)


def _pair(
    pair_id: str,
    *,
    space: str = KEY,
    job: str | None = JOB,
    generator: str = "qa",
    question: str | None = None,
    answer: str = "an answer",
    status: str = "active",
    file_name: str = "article-1.md",
    meta: dict[str, Any] | None = None,
    context: str = CHUNK,
    created: datetime = T0,
    expected: str = "answer",
    cohort: str = "",
) -> QaPair:
    asked = question or f"What happened in {pair_id}?"
    return QaPair(
        id=pair_id,
        space=space,
        collection="corpus-a",
        cohort=cohort,
        job_id=job,
        generator=generator,
        chunk_id="chunk-1",
        doc_id="doc-1",
        file_name=file_name,
        question=asked,
        answer=answer,
        context=context,
        meta=meta or {},
        expected_behavior=expected,
        status=status,
        model="writer/model",
        question_hash=question_hash(asked),
        created_at=created,
    )


STORED_GOLD = {
    "version": 1,
    "control": False,
    "articles": [
        {
            "file_name": "article-2.md",
            "fingerprint": {"scheme": "sha256-nfkc-nows", "sha256": "ab" * 32},
        }
    ],
    "evidence": [
        {
            "role": "answer",
            "target": "x",
            "match": "exact",
            "coverage": 1.0,
            "passages": [{"text": "x", "chunk_id": "c"}],
        }
    ],
}
MASKED = f"{FILL_IN_PREFIX} Revenue rose to ______ in 2025, the ministry said."


def _drop_sets() -> None:
    with session_scope() as session:
        session.execute(delete(TestSet).where(TestSet.name.like(f"{NAME}%")))


@pytest.fixture
def seeded(clean: Any) -> Iterator[None]:
    """Two jobs of KEY, one of KEY2, a combined job over the first two."""
    _drop_sets()
    add_rows(
        Job(id=JOB, target=KEY, created_at=T0),
        Job(id=OTHER_JOB, target=KEY, created_at=T0),
        Job(id=COMBINED, target=KEY, kind="combined", created_at=T0),
        CombinedMember(combined_job_id=COMBINED, member_job_id=JOB, position=0),
        CombinedMember(combined_job_id=COMBINED, member_job_id=OTHER_JOB, position=1),
        _pair("ts-full", meta={gold.META: STORED_GOLD}),
        _pair(
            "ts-mask",
            generator="numeric_masking",
            question=MASKED,
            answer="4.2 billion pesos",
            created=T0 + timedelta(minutes=1),
        ),
        _pair("ts-old", created=T0 + timedelta(minutes=2)),
        _pair(
            "ts-repeat",
            job=OTHER_JOB,
            question="What happened in ts-old?",
            cohort="rebuilt",
            created=T0 + timedelta(minutes=3),
        ),
        _pair("ts-rejected", status="rejected", created=T0 + timedelta(minutes=4)),
        _pair("ts-nofile", file_name="", created=T0 + timedelta(minutes=5)),
        _pair(
            "ts-control",
            job=OTHER_JOB,
            generator="unanswerable_property",
            expected="abstain",
            created=T0 + timedelta(days=2),
        ),
        _pair("ts-elsewhere", space=KEY2, job=None),
    )
    yield
    _drop_sets()
    with session_scope() as session:
        session.execute(delete(QaPair).where(QaPair.space == KEY2))
        session.execute(delete(Job).where(Job.id == COMBINED))


# --- gold by what the pair carries ------------------------------------------


def test_stored_gold_is_taken_whole() -> None:
    level, found = testset.gold_of(  # type: ignore[misc]
        _pair("p", meta={gold.META: STORED_GOLD}), derive=True
    )
    assert level is testset.GoldLevel.FULL
    assert found == STORED_GOLD


def test_an_old_question_gets_its_article_by_file_name() -> None:
    level, found = testset.gold_of(_pair("p"), derive=False)  # type: ignore[misc]
    assert level is testset.GoldLevel.ARTICLE_ONLY
    assert found["articles"][0]["file_name"] == "article-1.md"
    assert found["articles"][0]["fingerprint"] is None
    assert found["evidence"] == []
    assert found["control"] is False


def test_a_masked_sentence_found_verbatim_is_derived_evidence() -> None:
    pair = _pair(
        "p", generator="numeric_masking", question=MASKED, answer="4.2 billion pesos"
    )
    level, found = testset.gold_of(pair, derive=True)  # type: ignore[misc]
    assert level is testset.GoldLevel.DERIVED
    (item,) = found["evidence"]
    assert item["match"] == gold.EXACT
    assert item["passages"][0]["text"].startswith("Revenue rose to 4.2 billion")


def test_only_a_verbatim_quote_of_a_quoting_kind_is_derived() -> None:
    reworded = _pair(
        "p",
        generator="mcq",
        question="How much did revenue grow?\nA) ...",
        answer="B) Roughly four billion",
    )
    free = _pair("q", generator="qa", answer="4.2 billion pesos")
    for pair in (reworded, free):
        level, found = testset.gold_of(pair, derive=True)  # type: ignore[misc]
        assert level is testset.GoldLevel.ARTICLE_ONLY
        assert found["evidence"] == []


def test_a_pair_without_a_file_name_has_no_gold() -> None:
    assert testset.gold_of(_pair("p", file_name=" "), derive=True) is None


def test_a_control_kind_is_marked_without_stored_gold() -> None:
    pair = _pair("p", generator="unanswerable_property", expected="abstain")
    _, found = testset.gold_of(pair, derive=False)  # type: ignore[misc]
    assert found["control"] is True


# --- creating a set ----------------------------------------------------------


@pytest.mark.needs_db
def test_a_set_takes_the_selection_and_counts_what_it_left_out(seeded: Any) -> None:
    with session_scope() as session:
        row = testset.create(
            session,
            NAME,
            testset.Selection(target=KEY, derive_evidence=True),
            notes="first",
        )
        session.flush()
        items = testset.items_of(session, row.id)
        assert [item.qa_id for item in items] == [
            "ts-full",
            "ts-mask",
            "ts-old",
            "ts-control",
        ]
        assert row.version == 1
        assert row.corpus == "corpus-a"
        assert row.counts["gold"] == {"full": 1, "derived": 1, "article_only": 2}
        assert row.counts["control"] == 1
        assert row.counts["selected"] == 6
        assert row.counts["duplicates"] == 1
        assert row.counts["no_article"] == 1
        assert row.source["targets"] == [KEY]
        assert items[0].gold == STORED_GOLD
        assert items[1].gold_level == "derived"


@pytest.mark.needs_db
def test_filters_narrow_the_set(seeded: Any) -> None:
    with session_scope() as session:
        by_job = testset.create(
            session,
            NAME,
            testset.Selection(
                jobs=[OTHER_JOB], statuses=["active", "rejected"], kinds=["qa"]
            ),
        )
        by_date = testset.create(
            session,
            NAME,
            testset.Selection(
                target=KEY,
                created_from=T0 + timedelta(days=1),
                exclude=["ts-old"],
            ),
        )
        excluded = testset.create(
            session,
            NAME,
            testset.Selection(target=KEY, exclude=["ts-old", "ts-full"]),
        )
        session.flush()

        def ids(row: TestSet) -> list[str | None]:
            return [item.qa_id for item in testset.items_of(session, row.id)]

        assert ids(by_job) == ["ts-repeat"]
        assert ids(by_date) == ["ts-control"]
        # With ts-old left out, its repeat from the other job is taken.
        assert ids(excluded) == ["ts-mask", "ts-repeat", "ts-control"]
        assert excluded.counts["excluded"] == 2
        assert [by_job.version, by_date.version, excluded.version] == [1, 2, 3]


@pytest.mark.needs_db
def test_a_combined_job_stands_for_its_members(seeded: Any) -> None:
    with session_scope() as session:
        row = testset.create(session, NAME, testset.Selection(jobs=[COMBINED]))
        assert row.item_count == 4
        assert row.source["selection"]["member_jobs"] == [JOB, OTHER_JOB]


@pytest.mark.needs_db
def test_refusals(seeded: Any) -> None:
    with session_scope() as session:
        with pytest.raises(testset.Refused, match="target or at least one job"):
            testset.create(session, NAME, testset.Selection())
        with pytest.raises(testset.Refused, match="no such job"):
            testset.create(session, NAME, testset.Selection(jobs=["nope"]))
        with pytest.raises(testset.Refused, match="no questions"):
            testset.create(session, NAME, testset.Selection(target=KEY, kinds=["x"]))
        testset.create(session, NAME, testset.Selection(target=KEY), version=3)
        with pytest.raises(testset.Conflict):
            testset.create(session, NAME, testset.Selection(target=KEY), version=3)
        assert testset.create(session, NAME, testset.Selection(target=KEY)).version == 4


@pytest.mark.needs_db
def test_a_set_never_changes(seeded: Any) -> None:
    with session_scope() as session:
        set_id = testset.create(session, NAME, testset.Selection(target=KEY)).id
    for statement in (
        "update test_set_items set question = 'changed' where test_set_id = :id",
        "update test_sets set notes = 'changed' where id = :id",
    ):
        with pytest.raises(DBAPIError, match="frozen"), session_scope() as session:
            session.execute(text(statement), {"id": set_id})
    with session_scope() as session:
        session.execute(delete(QaPair).where(QaPair.id == "ts-old"))
        assert len(testset.items_of(session, set_id)) == 4
        testset.delete(session, session.get(TestSet, set_id))  # type: ignore[arg-type]
    with session_scope() as session:
        assert session.get(TestSet, set_id) is None
        assert testset.items_of(session, set_id) == []


# --- export and import -------------------------------------------------------


@pytest.mark.needs_db
def test_a_set_travels_as_json(seeded: Any) -> None:
    with session_scope() as session:
        row = testset.create(
            session, NAME, testset.Selection(target=KEY, derive_evidence=True)
        )
        document = json.loads(json.dumps(testset.export_set(session, row)))
        original = (row.id, row.digest)
    assert document["format"] == testset.FORMAT
    assert len(document["items"]) == 4

    with session_scope() as session:
        again, created = testset.import_set(session, document)
        assert (again.id, created) == (original[0], False)
        copy, created = testset.import_set(session, document, name=f"{NAME}-copy")
        assert created
        assert copy.id != original[0]
        assert copy.digest == original[1]
        assert copy.source["imported"]["id"] == original[0]
        assert not testset.from_target(copy, KEY)
        items = testset.items_of(session, copy.id)
        assert [item.gold_level for item in items] == [
            "full",
            "derived",
            "article_only",
            "article_only",
        ]

    tampered = json.loads(json.dumps(document))
    tampered["items"][0]["question"] = "changed"
    with session_scope() as session:
        with pytest.raises(testset.Refused, match="digest"):
            testset.import_set(session, tampered)
        tampered["test_set"]["digest"] = ""
        with pytest.raises(testset.Conflict, match="other items"):
            testset.import_set(session, tampered)
        with pytest.raises(testset.Refused, match="format"):
            testset.import_set(session, {**document, "format": "x"})


# --- the routes --------------------------------------------------------------


def _create_body(**extra: Any) -> dict[str, Any]:
    return {"name": NAME, "derive_evidence": True, **extra}


@pytest.mark.needs_db
def test_service_routes_carry_no_texts(client: TestClient, seeded: Any) -> None:
    made = client.post("/test-sets", json=_create_body(target=KEY), headers=AUTH)
    assert made.status_code == 201, made.text
    set_id = made.json()["id"]
    assert made.json()["counts"]["gold"]["derived"] == 1

    listed = client.get("/test-sets", headers=AUTH).json()
    assert set_id in [item["id"] for item in listed]

    shown = client.get(f"/test-sets/{set_id}", headers=AUTH)
    assert shown.status_code == 200
    body = json.dumps(shown.json())
    assert "ts-old" in body
    assert "What happened" not in body
    assert "Revenue rose" not in body
    assert shown.json()["items"][0]["articles"][0]["file_name"] == "article-2.md"

    clash = client.post(
        "/test-sets", json=_create_body(target=KEY, version=1), headers=AUTH
    )
    assert clash.status_code == 409
    empty = client.post("/test-sets", json=_create_body(jobs=["nope"]), headers=AUTH)
    assert empty.status_code == 422
    assert client.get("/test-sets/nope", headers=AUTH).status_code == 404
    assert client.delete(f"/test-sets/{set_id}", headers=AUTH).status_code == 204
    assert client.get(f"/test-sets/{set_id}", headers=AUTH).status_code == 404


@pytest.mark.needs_db
def test_the_console_sees_its_own_targets_sets_with_texts(
    client: TestClient, seeded: Any
) -> None:
    auth = console_auth(client, KEY)
    made = client.post("/console/test-sets", json=_create_body(), headers=auth)
    assert made.status_code == 201, made.text
    set_id = made.json()["id"]
    other = client.post("/test-sets", json=_create_body(target=KEY2), headers=AUTH)
    assert other.status_code == 201, other.text

    listed = client.get("/console/test-sets", headers=auth).json()
    assert [item["id"] for item in listed] == [set_id]
    shown = client.get(f"/console/test-sets/{set_id}", headers=auth).json()
    assert shown["items"][1]["question"] == MASKED
    assert shown["items"][1]["gold"]["evidence"][0]["match"] == "exact"
    other_id = other.json()["id"]
    assert client.get(f"/console/test-sets/{other_id}", headers=auth).status_code == 404

    exported = client.get(f"/console/test-sets/{set_id}/export", headers=auth).json()
    imported = client.post(
        "/test-sets/import",
        json={"document": exported, "name": f"{NAME}-moved"},
        headers=AUTH,
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["digest"] == made.json()["digest"]
    again = client.post(
        "/test-sets/import",
        json={"document": exported, "name": f"{NAME}-moved"},
        headers=AUTH,
    )
    assert again.status_code == 200
    assert again.json()["id"] == imported.json()["id"]

    gone = client.delete(f"/console/test-sets/{set_id}", headers=auth)
    assert gone.status_code == 204


# --- the CLI -----------------------------------------------------------------


@pytest.mark.needs_db
def test_the_cli_creates_lists_exports_and_imports(seeded: Any, tmp_path: Path) -> None:
    from syft_benchmark.cli import app

    runner = CliRunner()
    skip = tmp_path / "skip.txt"
    skip.write_text("# reviewed 17.11\nts-old\n", "utf-8")
    made = runner.invoke(
        app,
        [
            "test-set",
            "create",
            NAME,
            "--target",
            KEY,
            "--exclude-file",
            str(skip),
            "--to",
            "2026-10-01",
        ],
    )
    assert made.exit_code == 0, made.output
    assert "items 3" in made.output
    assert "excluded 1" in made.output

    listed = runner.invoke(app, ["test-set", "list"])
    assert f"{NAME} v1" in listed.output

    out = tmp_path / "set.json"
    exported = runner.invoke(
        app, ["test-set", "export", f"{NAME}@1", "--out", str(out)]
    )
    assert exported.exit_code == 0, exported.output
    imported = runner.invoke(
        app, ["test-set", "import", str(out), "--name", f"{NAME}-cli"]
    )
    assert imported.exit_code == 0, imported.output
    assert f"{NAME}-cli v1" in imported.output

    refused = runner.invoke(app, ["test-set", "create", NAME, "--job", "nope"])
    assert refused.exit_code == 1
    assert "no such job" in refused.output

    deleted = runner.invoke(app, ["test-set", "delete", f"{NAME}-cli"])
    assert deleted.exit_code == 0, deleted.output
    with session_scope() as session:
        assert session.query(TestSetItem).count() >= 3
