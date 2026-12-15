"""Found the answer, not only the article; the archive search a run went by;
the judge's precision rule."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_run_view import JOB, KEY, M1, Seed, _model, _report

from syft_benchmark.config import ContextSource
from syft_benchmark.control import check
from syft_benchmark.generation import gold
from syft_benchmark.retrieval import archive_search
from syft_benchmark.retrieval.answer_hit import answer_shown, holds_answer
from syft_benchmark.runs.endpoint import check_retrieval

from support import console_auth

ANSWER = "Di Komisi VIII DPR, perdebatan soal arah revisi mulai menghangat."


def _gold(*items: tuple[str, list[str]]) -> dict[str, Any]:
    return {
        gold.META: {
            "version": 1,
            "control": False,
            "articles": [],
            "evidence": [
                {
                    "role": role,
                    "target": "",
                    "match": "exact" if texts else "none",
                    "coverage": 1.0,
                    "passages": [{"text": t, "chunk_id": "c"} for t in texts],
                }
                for role, texts in items
            ],
        }
    }


def _chunk(text: str) -> dict[str, Any]:
    return {"file_name": "x.md", "content": text}


# --- the answer passages --------------------------------------------------------


def test_a_chunk_of_the_article_without_the_answer_is_not_the_answer() -> None:
    # Tempo 01.12 #2: the source article's chunk was found, its answer
    # sentence was not.
    meta = _gold((gold.ANSWER, [ANSWER]))
    found = [
        _chunk("Tragedi berdarah di Malang itu memicu alarm darurat di Senayan."),
        _chunk("Lead.  " + ANSWER.upper() + " Next sentence."),
    ]
    assert answer_shown(meta, found[:1], context_docs=5) is False
    assert answer_shown(meta, found, context_docs=5) is True
    assert holds_answer(meta, found) == [False, True]


def test_only_the_chunks_in_the_prompt_count() -> None:
    meta = _gold((gold.ANSWER, [ANSWER]))
    found = [_chunk("other"), _chunk("other"), _chunk(ANSWER)]
    assert answer_shown(meta, found, context_docs=2) is False
    assert answer_shown(meta, found, context_docs=3) is True
    # Over the endpoint's answer the model got what every chunk found gave.
    assert (
        answer_shown(
            meta,
            found,
            context_docs=2,
            context_source=ContextSource.ENDPOINT_ANSWER.value,
        )
        is True
    )


def test_every_hop_must_be_shown() -> None:
    meta = _gold((gold.HOP, ["First fact."]), (gold.HOP, ["Second fact."]))
    assert answer_shown(meta, [_chunk("First fact.")], context_docs=5) is False
    assert (
        answer_shown(
            meta, [_chunk("First fact."), _chunk("Second fact.")], context_docs=5
        )
        is True
    )


def test_no_answer_evidence_is_unknown() -> None:
    assert answer_shown({}, [_chunk("x")], context_docs=5) is None
    # A claim of "two truths, one lie" is not the answer; an item not located
    # has no passages.
    meta = _gold((gold.CLAIM, ["A true claim."]), (gold.ANSWER, []))
    assert answer_shown(meta, [_chunk("A true claim.")], context_docs=5) is None
    assert answer_shown(_gold((gold.ANSWER, [ANSWER])), None, context_docs=5) is None


# --- the archive search ---------------------------------------------------------


def test_the_embedding_model_is_read_from_the_collection() -> None:
    collections = [
        {"name": "other", "metadata": {archive_search.MODEL_KEY: "x/y"}},
        {
            "name": "Collection_tempo",
            "metadata": {archive_search.MODEL_KEY: "BAAI/bge-m3"},
        },
        {"name": "old", "metadata": None},
    ]
    assert archive_search.collection_model(collections, "tempo") == "BAAI/bge-m3"
    assert archive_search.collection_model(collections, "old") is None
    assert archive_search.collection_model(collections, "missing") is None


def test_an_unreachable_index_records_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def __init__(self, *_: Any) -> None:
            pass

        def collections(self) -> list[dict[str, Any]]:
            raise RuntimeError("down")

    monkeypatch.setattr(check, "ChromaClient", Broken)
    space = SimpleNamespace(key="k", collection="")
    conf = SimpleNamespace(
        chunks_asked=lambda: 8, context_docs=5, fragment_max_chars=2000
    )
    model = check.embedding_model(space, conf)  # type: ignore[arg-type]
    assert archive_search.snapshot(conf, model) == {  # type: ignore[arg-type]
        archive_search.ARCHIVE_SEARCH: {
            "embedding_model": None,
            "chunks_asked": 8,
            "chunks_in_prompt": 5,
            "chunk_max_chars": 2000,
        }
    }


def test_an_answer_records_the_chunk_id_and_the_hybrid_ranks() -> None:
    pair = SimpleNamespace(doc_id="d1", file_name="a.md")
    documents = [
        {
            "document_id": "d1_0",
            "content": "text",
            "similarity_score": 0.9,
            "metadata": {
                "doc_id": "d1",
                "file_name": "a.md",
                "lexical_rank": None,
                "vector_rank": 1,
            },
        },
        {"document_id": "d2_3", "content": "t", "metadata": {"doc_id": "d2"}},
    ]
    first, second = check_retrieval(documents, pair)["retrieved"]  # type: ignore[arg-type]
    assert (first["chunk_id"], first["lexical_rank"], first["vector_rank"]) == (
        "d1_0",
        None,
        1,
    )
    assert second["chunk_id"] == "d2_3" and "lexical_rank" not in second


def test_hybrid_summary() -> None:
    summary = archive_search.hybrid_summary
    assert summary([True, True, None])["hybrid"] is True
    assert summary([False, None])["hybrid"] is False
    mixed = summary([True, False])
    assert (mixed["hybrid"], mixed["hybrid_searches"], mixed["searches_recorded"]) == (
        None,
        1,
        2,
    )
    assert summary([None])["hybrid"] is None


# --- the report -----------------------------------------------------------------


@pytest.mark.needs_db
def test_the_report_separates_the_article_from_the_answer(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    meta = _gold((gold.ANSWER, [ANSWER]))
    seed.pair("q1", file_name="a.md", meta=meta)
    seed.pair("q2", file_name="a.md", meta=meta)
    source = {"file_name": "a.md", "chunk_id": "a_1", "content": "Senayan."}
    other = {"file_name": "b.md", "chunk_id": "b_4", "lexical_rank": 2}
    # q1: the article found at 1, the answer only in another article's chunk.
    seed.answer(
        "q1",
        M1,
        "with",
        "correct",
        hit=True,
        rank=1,
        retrieved=[source, {**other, "content": f"x {ANSWER}"}],
    )
    # q2: the article found, the answer nowhere.
    seed.answer(
        "q2",
        M1,
        "with",
        "abstain",
        hit=True,
        rank=1,
        retrieved=[source, {**other, "content": "y"}],
    )
    seed.save(
        params={
            archive_search.ARCHIVE_SEARCH: {
                "embedding_model": "BAAI/bge-m3",
                "chunks_asked": 5,
                "chunks_in_prompt": 2,
                "chunk_max_chars": 2000,
            }
        }
    )

    report = _report(client, auth)
    checks = _model(report, M1)["checks"]
    assert checks["search_found"] == 1.0
    assert (checks["answer_checked"], checks["answer_shown"]) == (2, 0.5)
    search = report["method"]["archive_search"]
    assert search["embedding_model"] == "BAAI/bge-m3"
    assert (search["chunks_asked"], search["chunks_in_prompt"]) == (5, 2)
    assert (search["hybrid"], search["searches_recorded"]) == (True, 2)

    detail = client.get(
        f"/console/report/runs/{JOB}/questions/q1", params={"model": M1}, headers=auth
    ).json()
    retrieval = detail["arms"]["with"]["retrieval"]
    assert (retrieval["hit"], retrieval["answer_shown"]) == (True, True)
    fragments = client.get(
        f"/console/report/runs/{JOB}/questions/q1/fragments",
        params={"model": M1},
        headers=auth,
    ).json()
    assert [(f["is_source"], f["has_answer"]) for f in fragments] == [
        (True, False),
        (False, True),
    ]


@pytest.mark.needs_db
def test_a_run_without_the_record_reports_none(client: TestClient, clean: Any) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct", hit=True, rank=1, retrieved=[_chunk("x")])
    seed.save()
    report = _report(client, auth)
    search = report["method"]["archive_search"]
    assert search["embedding_model"] is None
    assert (search["hybrid"], search["searches_recorded"]) == (None, 0)
    assert search["chunks_in_prompt"] == 2
    checks = _model(report, M1)["checks"]
    assert (checks["answer_checked"], checks["answer_shown"]) == (0, None)


# --- the judge --------------------------------------------------------------------


def test_the_judge_marks_a_range_or_a_part_of_a_period_incorrect() -> None:
    from syft_benchmark.runs.judge import JUDGE_RULES

    rules = " ".join(JUDGE_RULES.split())
    assert "A range where the expected answer gives one number is incorrect" in rules
    assert '("85-90%" for "90%")' in rules
    assert '("2021" for "2021-2024")' in rules
    assert (
        "Neither is a false claim when the expected number lies in the range" in rules
    )


@pytest.mark.needs_db
def test_the_window_is_the_one_the_launch_recorded(
    client: TestClient, clean: Any
) -> None:
    auth = console_auth(client, KEY)
    seed = Seed()
    seed.pair("q1")
    seed.answer("q1", M1, "with", "correct")
    start, end = "2026-08-31T00:00:00+00:00", "2026-09-01T00:00:00+00:00"
    seed.save(params={"window_days": 1, "window_from": start, "window_to": end})
    method = _report(client, auth)["method"]
    assert (method["articles_from"], method["articles_to"]) == (start, end)
