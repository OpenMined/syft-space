"""Search comparisons: a test set searched on several targets, no models.

The pure part (gold, statuses, ranks under a threshold, the summary), the
search call, and a whole comparison job against a fake endpoint: rows,
statuses, ranks, threshold accounting, partial on search errors, stopping,
the test set held by the comparison, the routes, the export and the CLI.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from docx import Document as read_docx
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select
from typer.testing import CliRunner

from syft_benchmark.config import JobState, SpaceConfig
from syft_benchmark.control import comparisons
from syft_benchmark.control import jobs as job_queue
from syft_benchmark.db.models import (
    Job,
    SearchComparison,
    SearchComparisonResult,
    TestSet,
)
from syft_benchmark.db.session import session_scope
from syft_benchmark.retrieval import comparison as scoring
from syft_benchmark.retrieval import testset
from syft_benchmark.retrieval.metrics import Status
from syft_benchmark.runs import comparison as runner
from syft_benchmark.runs import endpoint, space_profile

from support import AUTH, console_auth, register_target

KEY = "pytest-compare-a"
KEY2 = "pytest-compare-b"
NAME = "pytest-compare-set"

PASSAGE_A = "Revenue rose to 4.2 billion pesos in 2025, the ministry said."
PASSAGE_B = "The council met on Monday with the mayor and twelve aldermen present."


def _gold(
    file_name: str,
    sha: str | None,
    passages: Sequence[tuple[str, str]] = (),
    *,
    control: bool = False,
) -> dict[str, Any]:
    return {
        "version": 1,
        "control": control,
        "articles": [
            {
                "file_name": file_name,
                "fingerprint": (
                    {"scheme": "sha256-nfkc-nows", "sha256": sha} if sha else None
                ),
            }
        ],
        "evidence": [
            {"role": role, "match": "exact", "passages": [{"text": text}]}
            for role, text in passages
        ],
    }


def _item(
    position: int, kind: str, question: str, gold: dict[str, Any], **kw: Any
) -> dict[str, Any]:
    return {
        "qa_id": f"qa-{position}",
        "job_id": None,
        "kind": kind,
        "expected_behavior": kw.get("expected", "answer"),
        "control": kw.get("control", False),
        "question": question,
        "answer": "an answer",
        "gold_level": kw.get("level", "full"),
        "gold": gold,
    }


ITEMS = [
    _item(
        0,
        "qa",
        "How much did revenue rise?",
        _gold("a.md", "aa", [("answer", PASSAGE_A)]),
    ),
    _item(
        1,
        "named_entity_masking",
        "Fill in the blank: The council met on ______.",
        _gold("b.md", "bb", [("answer", PASSAGE_B)]),
    ),
    _item(2, "qa", "What happened in c?", _gold("c.md", None), level="article_only"),
    _item(
        3,
        "unanswerable_property",
        "What colour is the moon's passport?",
        _gold("a.md", "aa", control=True),
        control=True,
        expected="abstain",
    ),
    _item(4, "qa", "What happened in d?", _gold("d.md", "dd", [("answer", "d text")])),
]


def _doc(file_name: str, text: str, score: float, chunk: str = "") -> dict[str, Any]:
    return {
        "document_id": chunk or f"{file_name}_0",
        "content": text,
        "metadata": {"file_name": file_name},
        "similarity_score": score,
    }


FILLER = [_doc(f"other-{n}.md", "nothing relevant here", 0.3) for n in range(25)]

# Per target, per question: the documents the fake search returns.
SEARCHES = {
    KEY: {
        ITEMS[0]["question"]: [
            _doc("x.md", "noise", 0.9),
            _doc("a.md", PASSAGE_A, 0.8),
        ],
        ITEMS[1]["question"]: [_doc("b.md", PASSAGE_B, 0.7)],
        ITEMS[2]["question"]: [
            _doc("x.md", "noise", 0.9),
            _doc("y.md", "noise", 0.8),
            _doc("c.md", "c text", 0.6),
        ],
    },
    KEY2: {
        ITEMS[0]["question"]: [
            _doc("a.md", "the article, not the passage", 0.45),
            _doc("z.md", f"Quoted: {PASSAGE_A}", 0.55),
        ],
        ITEMS[2]["question"]: [_doc("c.md", "c text", 0.4)],
        ITEMS[4]["question"]: [_doc("d.md", "d text", 0.9)],
    },
}

CHECKS = {
    KEY: {
        "a.md": {"present": True, "documents": [{"content_sha256": "aa"}]},
        "b.md": {"present": True, "documents": [{"content_sha256": "bb"}]},
        "c.md": {"present": True, "documents": [{"content_sha256": "cc"}]},
        "d.md": {"present": True, "documents": [{"content_sha256": "other"}]},
    },
    KEY2: {
        "a.md": {"present": True, "documents": [{"content_sha256": "aa"}]},
        "b.md": {"present": True, "documents": [{"content_sha256": "bb"}]},
        "c.md": {"present": True, "documents": [{"content_sha256": "cc"}]},
        "d.md": {"present": True, "documents": [{"content_sha256": "dd"}]},
    },
}


def _profile(key: str) -> dict[str, Any]:
    return {
        "endpoint": key,
        "fingerprint": f"{key}-fp",
        "settings_fingerprint": "same-settings",
        "search": {"top_k_default": 5, "similarity_threshold_default": 0.5},
        "corpus": {"fingerprint": "corpus-1" if key == KEY else "corpus-2"},
    }


@dataclass
class FakeSpace:
    """The Space of every test target: profile, file check and search."""

    errors: dict[tuple[str, str], str] = field(default_factory=dict)
    asked: list[tuple[str, str, int, float]] = field(default_factory=list)
    on_search: Any = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            space_profile, "search_profile", lambda space, **_: _profile(space.key)
        )
        monkeypatch.setattr(
            space_profile,
            "check_files",
            lambda space, files, **_: {f: CHECKS[space.key][f] for f in files},
        )
        monkeypatch.setattr(endpoint, "endpoint_mode", lambda space: "raw")
        monkeypatch.setattr(endpoint, "search_endpoint", self.search)

    def search(
        self,
        space: SpaceConfig,
        query: str,
        *,
        limit: int,
        similarity_threshold: float,
        timeout: float = 0,
    ) -> endpoint.SearchReply:
        self.asked.append((space.key, query, limit, similarity_threshold))
        if self.on_search is not None:
            self.on_search()
        error = self.errors.get((space.key, query))
        if error:
            return endpoint.SearchReply([], 0.01, error)
        docs = SEARCHES[space.key].get(query, []) + FILLER
        return endpoint.SearchReply(docs[:limit], 0.02)


# --- the pure part -------------------------------------------------------------


def test_the_answer_view_rests_on_answer_hops_and_key_facts_only() -> None:
    gold = scoring.gold_of(
        _gold(
            "a.md",
            "aa",
            [("answer", "x"), ("hop", "y"), ("key_fact", "z"), ("claim", "w")],
        )
    )

    assert gold.file_names == ("a.md",)
    assert gold.passages == ("x", "y", "z")


def test_an_item_is_missing_changed_or_measured_by_the_file_check() -> None:
    present = {"present": True, "documents": [{"content_sha256": "aa"}]}
    gold = _gold("a.md", "aa")

    assert runner.item_status(gold, {"a.md": present}) is Status.MEASURED
    assert runner.item_status(gold, {}) is Status.ARTICLE_MISSING
    changed = {"a.md": {"present": True, "documents": [{"content_sha256": "zz"}]}}
    assert runner.item_status(gold, changed) is Status.ARTICLE_CHANGED


def test_an_article_without_a_fingerprint_is_only_ever_missing_or_measured() -> None:
    gold = _gold("c.md", None)
    other_text = {"present": True, "documents": [{"content_sha256": "zz"}]}

    assert runner.item_status(gold, {"c.md": other_text}) is Status.MEASURED
    assert runner.item_status(gold, {}) is Status.ARTICLE_MISSING


@dataclass
class Row:
    position: int
    kind: str = "qa"
    control: bool = False
    status: str = "measured"
    article_ranks: list[int] = field(default_factory=list)
    answer_ranks: list[int] | None = None
    latency_ms: float | None = 10.0
    results: list[dict[str, Any]] = field(default_factory=list)


def test_a_threshold_drops_results_and_moves_the_rest_up() -> None:
    row = Row(
        0,
        article_ranks=[2, 3],
        answer_ranks=[3],
        results=[{"score": 0.4}, {"score": 0.6}, {"score": 0.7}],
    )

    ranks = scoring.under_threshold(row, 20, 0.5)

    assert ranks.article_ranks == (1, 2)
    assert ranks.answer_ranks == (2,)
    assert scoring.under_threshold(row, 20, 0.65).article_ranks == (1,)
    # The Space keeps a result only above the threshold.
    assert scoring.under_threshold(row, 20, 0.7).article_ranks == ()


def test_the_summary_counts_statuses_cut_hits_and_pairs_with_the_baseline() -> None:
    hit = [{"score": 0.9}]
    weak = [{"score": 0.3}]
    rows = {
        "a": [
            Row(0, article_ranks=[1], answer_ranks=[1], results=hit),
            Row(1, article_ranks=[1], answer_ranks=[], results=hit),
            Row(2, control=True, status="control"),
        ],
        "b": [
            Row(0, article_ranks=[1], answer_ranks=[1], results=weak),
            Row(1, status="search_error"),
        ],
    }
    targets = [
        scoring.TargetInfo("a", settings={"similarity_threshold": 0.0}),
        scoring.TargetInfo(
            "b",
            settings={"similarity_threshold": 0.0, "context_docs": 3},
            profile={"search": {"similarity_threshold_default": 0.5}},
        ),
    ]

    summary = scoring.summarize_comparison(
        targets,
        rows,
        items=3,
        bootstrap=scoring.BootstrapConfig(resamples=50),
    )

    a, b = summary["targets"]
    assert summary["baseline"] == "a"
    assert a["statuses"] == {
        "measured": 2,
        "search_error": 0,
        "article_missing": 0,
        "article_changed": 0,
        "control": 1,
        "not_run": 0,
    }
    assert b["statuses"]["not_run"] == 1
    assert a["found"]["by_article"]["recall"]["5"] == 1.0
    assert b["shown"]["depth"] == 3
    cut = {t["value"]: t for t in b["thresholds"]}
    assert cut[0.0]["sources"] == ["benchmark"]
    assert cut[0.5]["sources"] == ["space_default"]
    assert cut[0.5]["cut"] == {"article": 1, "answer": 1}
    paired = b["vs_baseline"]["article"]
    # Question 1 failed on b: it leaves the pair rather than counting as a miss.
    assert paired["questions"] == 1
    assert paired["skipped"] == 2
    assert a["vs_baseline"] is None


# --- the search call ---------------------------------------------------------------


SPACE = SpaceConfig(key="s", url="http://space:8081", endpoint="news", token="t")


def _post(monkeypatch: pytest.MonkeyPatch, status: int, body: Any) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def post(url: str, **kwargs: Any) -> httpx.Response:
        seen.update(kwargs, url=url)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    return seen


def test_the_search_asks_preview_at_depth_with_one_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docs = [_doc("a.md", "t", 0.9)]
    seen = _post(monkeypatch, 200, {"references": {"documents": docs}})

    reply = endpoint.search_endpoint(SPACE, "q?", limit=20, similarity_threshold=0.0)

    assert reply.error == "" and reply.documents == docs
    assert seen["url"].endswith("/api/v1/endpoints/news/preview")
    assert seen["json"] == {
        "messages": "q?",
        "limit": 20,
        "similarity_threshold": 0.0,
        "max_tokens": endpoint.RETRIEVAL_ONLY_TOKENS,
    }
    assert seen["headers"] == {"Authorization": "Bearer t"}


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (200, {"search_error": "chroma down", "references": None}, "chroma down"),
        (200, {"summary": {"message": {"content": "x"}}}, "no references"),
        (503, {"detail": "busy"}, "HTTP 503"),
    ],
)
def test_a_failed_search_is_an_error_not_an_empty_result(
    monkeypatch: pytest.MonkeyPatch, status: int, body: Any, error: str
) -> None:
    _post(monkeypatch, status, body)

    reply = endpoint.search_endpoint(SPACE, "q?", limit=20, similarity_threshold=0.0)

    assert error in reply.error
    assert reply.documents == []


# --- a whole comparison -----------------------------------------------------------


def _drop() -> None:
    with session_scope() as session:
        sets = select(TestSet.id).where(TestSet.name.like(f"{NAME}%"))
        jobs = select(SearchComparison.job_id).where(
            SearchComparison.test_set_id.in_(sets)
        )
        session.execute(delete(Job).where(Job.id.in_(jobs)))
        session.execute(
            delete(SearchComparison).where(SearchComparison.test_set_id.in_(sets))
        )
        session.execute(delete(TestSet).where(TestSet.name.like(f"{NAME}%")))


@pytest.fixture
def test_set(client: TestClient, clean: Any) -> Iterator[str]:
    _drop()
    register_target(client, KEY)
    register_target(client, KEY2)
    with session_scope() as session:
        row = testset._store(
            session,
            name=NAME,
            version=1,
            corpus="corpus",
            notes="",
            source={"targets": [KEY]},
            items=ITEMS,
            counts=testset.count(ITEMS),
        )
        set_id = row.id
    yield set_id
    _drop()


def _compare(set_id: str, targets: list[str] | None = None) -> tuple[str, str]:
    with session_scope() as session:
        row = comparisons.create(
            session, test_set_id=set_id, targets=targets or [KEY, KEY2]
        )
        assert row.job_id is not None
        return row.id, row.job_id


def _job(job_id: str) -> Job:
    with session_scope() as session:
        job = session.get(Job, job_id)
        assert job is not None
        session.expunge(job)
        return job


def _rows(comparison_id: str) -> dict[tuple[str, int], SearchComparisonResult]:
    with session_scope() as session:
        rows = session.scalars(
            select(SearchComparisonResult).where(
                SearchComparisonResult.comparison_id == comparison_id
            )
        ).all()
        session.expunge_all()
        return {(r.target, r.position): r for r in rows}


def _summary(comparison_id: str) -> dict[str, Any]:
    with session_scope() as session:
        row = session.get(SearchComparison, comparison_id)
        assert row is not None and row.summary is not None
        return row.summary


@pytest.mark.needs_db
def test_a_comparison_records_statuses_ranks_and_results(
    test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = FakeSpace()
    space.install(monkeypatch)
    comparison_id, job_id = _compare(test_set)

    job_queue.execute(job_id)

    job = _job(job_id)
    assert job.state == JobState.SUCCEEDED.value, job.error
    assert job.kind == "comparison" and job.target == ""
    assert (job.done, job.total) == (2, 2)
    assert job.step_done == job.step_total == 7
    # Control, missing and changed questions are never searched; every search
    # goes at the depth with the threshold at zero and the text as stored.
    assert sorted((k, q) for k, q, _, _ in space.asked) == sorted(
        [(KEY, ITEMS[n]["question"]) for n in (0, 1, 2)]
        + [(KEY2, ITEMS[n]["question"]) for n in (0, 1, 2, 4)]
    )
    assert all(limit == 20 and th == 0.0 for _, _, limit, th in space.asked)

    rows = _rows(comparison_id)
    a0 = rows[KEY, 0]
    assert (a0.status, a0.first_article, a0.first_answer) == ("measured", 2, 2)
    assert len(a0.results) == 20
    assert a0.results[1] == {
        "file_name": "a.md",
        "chunk_id": "a.md_0",
        "score": 0.8,
        "text": PASSAGE_A,
    }
    assert (rows[KEY, 1].first_article, rows[KEY, 1].first_answer) == (1, 1)
    c = rows[KEY, 2]
    assert (c.first_article, c.answer_ranks) == (3, None)
    assert rows[KEY, 3].status == "control"
    assert rows[KEY, 4].status == "article_changed"
    assert rows[KEY2, 4].status == "measured"
    b0 = rows[KEY2, 0]
    # The article is first; the passage only in another file's chunk.
    assert (b0.first_article, b0.first_answer) == (1, 2)

    summary = _summary(comparison_id)
    a, b = summary["targets"]
    assert a["statuses"]["article_changed"] == 1
    assert b["corpora_differ"] is True and b["same_settings"] is True
    cut = {t["value"]: t for t in b["thresholds"]}
    # At 0.5 the article hit of question 0 (0.45) and the c.md hit (0.4) go.
    assert cut[0.5]["cut"]["article"] == 2
    assert b["vs_baseline"]["article"]["questions"] == 3


@pytest.mark.needs_db
def test_search_errors_are_recorded_and_make_the_job_partial(
    test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = FakeSpace(errors={(KEY2, ITEMS[1]["question"]): "chroma down"})
    space.install(monkeypatch)
    comparison_id, job_id = _compare(test_set)

    job_queue.execute(job_id)

    job = _job(job_id)
    assert job.state == JobState.PARTIAL.value
    assert job.error.startswith("search_errors: ")
    assert "chroma down" in job.error
    row = _rows(comparison_id)[KEY2, 1]
    assert (row.status, row.error) == ("search_error", "chroma down")
    assert row.answer_ranks == []
    assert _summary(comparison_id)["targets"][1]["statuses"]["search_error"] == 1


@pytest.mark.needs_db
def test_a_target_the_space_cannot_check_is_not_measured(
    test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeSpace().install(monkeypatch)

    def refuse(space: SpaceConfig, files: Any, **_: Any) -> Any:
        if space.key == KEY2:
            raise space_profile.SpaceProfileError("HTTP 401")
        return {f: CHECKS[space.key][f] for f in files}

    monkeypatch.setattr(space_profile, "check_files", refuse)
    comparison_id, job_id = _compare(test_set)

    job_queue.execute(job_id)

    job = _job(job_id)
    assert job.state == JobState.PARTIAL.value
    assert job.error.startswith(f"target_failed: {KEY2}: the file check failed")
    assert not [key for key in _rows(comparison_id) if key[0] == KEY2]
    assert _summary(comparison_id)["targets"][1]["statuses"]["not_run"] == 5


@pytest.mark.needs_db
def test_stopping_keeps_what_was_searched_and_skips_the_rest(
    test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = FakeSpace()
    space.install(monkeypatch)
    comparison_id, job_id = _compare(test_set)

    def stop() -> None:
        with session_scope() as session:
            job_queue.cancel(session, job_id)

    space.on_search = stop

    job_queue.execute(job_id)

    assert _job(job_id).state == JobState.CANCELLED.value
    rows = _rows(comparison_id)
    searched = [r for r in rows.values() if r.status == "measured"]
    assert 1 <= len(searched) < 3
    assert not [key for key in rows if key[0] == KEY2]
    assert _summary(comparison_id)["targets"][1]["statuses"]["not_run"] == 5


@pytest.mark.needs_db
def test_a_comparison_holds_its_test_set(
    test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeSpace().install(monkeypatch)
    comparison_id, job_id = _compare(test_set, [KEY])
    job_queue.execute(job_id)

    with session_scope() as session, pytest.raises(testset.Conflict):
        row = session.get(TestSet, test_set)
        assert row is not None
        testset.delete(session, row)

    with session_scope() as session:
        found = session.get(SearchComparison, comparison_id)
        assert found is not None
        comparisons.delete(session, found)
    with session_scope() as session:
        assert session.get(Job, job_id) is None
        row = session.get(TestSet, test_set)
        assert row is not None
        testset.delete(session, row)


@pytest.mark.needs_db
def test_creation_refuses_unknown_sets_and_targets(test_set: str) -> None:
    with session_scope() as session:
        for kwargs in (
            {"test_set_id": "nope", "targets": [KEY]},
            {"test_set_id": test_set, "targets": []},
            {"test_set_id": test_set, "targets": [KEY, KEY]},
            {"test_set_id": test_set, "targets": [KEY, "pytest-compare-none"]},
        ):
            with pytest.raises(testset.Refused):
                comparisons.create(session, **kwargs)


# --- the routes, the export and the CLI -----------------------------------------


@pytest.mark.needs_db
def test_the_routes_queue_report_and_keep_texts_to_the_console(
    client: TestClient, test_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeSpace().install(monkeypatch)
    made = client.post(
        "/comparisons",
        json={"test_set_id": test_set, "targets": [KEY, KEY2], "name": "trial"},
        headers=AUTH,
    )
    assert made.status_code == 202, made.text
    comparison_id = made.json()["id"]
    assert made.json()["job"]["state"] == "queued"
    refused = client.delete(f"/comparisons/{comparison_id}", headers=AUTH)
    assert refused.status_code == 409

    job_queue.execute(made.json()["job"]["id"])

    listed = client.get("/comparisons", headers=AUTH).json()
    assert comparison_id in {c["id"] for c in listed}
    detail = client.get(f"/comparisons/{comparison_id}", headers=AUTH).json()
    assert detail["summary"]["baseline"] == KEY
    assert detail["targets"][0]["profile_fingerprint"] == f"{KEY}-fp"
    matrix = client.get(
        f"/comparisons/{comparison_id}/questions",
        params={"returned": "true"},
        headers=AUTH,
    ).json()
    body = str(matrix)
    assert PASSAGE_A not in body and ITEMS[0]["question"] not in body
    assert matrix["items"][0]["targets"][KEY]["returned"][1]["file_name"] == "a.md"

    console = console_auth(client, KEY)
    texts = client.get(
        f"/console/comparisons/{comparison_id}/questions", headers=console
    ).json()
    assert texts["items"][0]["question"] == ITEMS[0]["question"]
    assert texts["items"][0]["targets"][KEY]["returned"][1]["text"] == PASSAGE_A
    report = client.get(
        f"/console/comparisons/{comparison_id}/report.docx", headers=console
    )
    assert report.status_code == 200
    assert "search-quality" in report.headers["content-disposition"]
    document = read_docx(io.BytesIO(report.content))
    written = "\n".join(p.text for p in document.paragraphs) + "\n".join(
        c.text for t in document.tables for r in t.rows for c in r.cells
    )
    assert "Search quality: trial" in written
    assert PASSAGE_A not in written and ITEMS[0]["question"] not in written
    assert detail["targets"][0]["profile"]["fingerprint"] == f"{KEY}-fp"
    export = client.get(
        f"/console/comparisons/{comparison_id}/export.xlsx", headers=console
    )
    assert export.status_code == 200
    book = load_workbook(io.BytesIO(export.content), read_only=True)
    assert book.sheetnames == [
        "Comparison",
        "Summary",
        "Thresholds",
        "By kind",
        "Ranks",
        "Results",
        "Profiles",
    ]
    ranks = list(book["Ranks"].iter_rows(values_only=True))
    assert ranks[0][-4:] == (
        f"{KEY}: article",
        f"{KEY}: answer",
        f"{KEY2}: article",
        f"{KEY2}: answer",
    )
    assert ranks[1][-4:] == (2, 2, 1, 2)
    assert ranks[5][-4:] == ("changed", "changed", 1, 1)

    assert (
        client.delete(f"/comparisons/{comparison_id}", headers=AUTH).status_code == 204
    )
    assert client.get(f"/comparisons/{comparison_id}", headers=AUTH).status_code == 404


@pytest.mark.needs_db
def test_the_console_sees_only_comparisons_of_its_target(
    client: TestClient, test_set: str
) -> None:
    comparison_id, _ = _compare(test_set, [KEY])
    other = console_auth(client, KEY2)

    assert client.get("/console/comparisons", headers=other).json() == []
    found = client.get(f"/console/comparisons/{comparison_id}/questions", headers=other)
    assert found.status_code == 404


@pytest.mark.needs_db
def test_the_cli_runs_shows_exports_and_deletes(
    test_set: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from syft_benchmark.cli import app

    FakeSpace().install(monkeypatch)
    cli = CliRunner()

    ran = cli.invoke(app, ["compare", "run", f"{NAME}@1", KEY, KEY2])

    assert ran.exit_code == 0, ran.output
    assert f"{KEY} *" in ran.output and KEY2 in ran.output
    assert "threshold 0.5 (space_default) would cut" in ran.output
    found = re.search(r"comparison ([0-9a-f]{32})", ran.output)
    assert found is not None
    comparison_id = found.group(1)
    listed = cli.invoke(app, ["compare", "list"])
    assert comparison_id in listed.output
    shown = cli.invoke(app, ["compare", "show", comparison_id[:12]])
    assert shown.exit_code == 0 and "art R@5" in shown.output
    out = tmp_path / "c.xlsx"
    exported = cli.invoke(app, ["compare", "export", comparison_id, "--out", str(out)])
    assert exported.exit_code == 0 and out.exists()
    deleted = cli.invoke(app, ["compare", "delete", comparison_id])
    assert deleted.exit_code == 0, deleted.output
