"""The retrieval metrics module: matching, ranks, figures, statistics, arm C.

Expected values are worked out by hand in the comments, so a change to a
definition shows up here as a changed number rather than slipping through.
"""

from __future__ import annotations

import math

import pytest

from syft_benchmark.retrieval import (
    KS,
    METRICS_VERSION,
    ArmCRecord,
    BootstrapConfig,
    Gold,
    MatchRule,
    QuestionRanks,
    QuestionSearch,
    SearchResult,
    Status,
    bootstrap_mean,
    compare_variants,
    found_and_shown,
    mcnemar_exact,
    normalize_text,
    rank_question,
    ranks_from_arm_c,
    summarize,
)
from syft_benchmark.retrieval.matching import passage_in_chunk, same_file, tokens
from syft_benchmark.retrieval.stats import percentile


def _ranks(
    qid: str,
    article: tuple[int, ...] = (),
    answer: tuple[int, ...] | None = (),
    *,
    kind: str = "fact",
    status: Status = Status.MEASURED,
    depth: int = 20,
    control: bool = False,
) -> QuestionRanks:
    return QuestionRanks(
        question_id=qid,
        kind=kind,
        status=status,
        depth=depth,
        article_ranks=article,
        answer_ranks=answer,
        control=control,
    )


# --- Matching -------------------------------------------------------------


def test_normalization_folds_case_punctuation_whitespace_and_unicode() -> None:
    assert normalize_text("  The  “Fed”\nraised\trates—again! ") == (
        "the fed raised rates again"
    )
    # NFKC: the "fi" ligature and a full-width digit; NFD accents compose.
    assert normalize_text("ﬁnal ２") == "final 2"
    assert normalize_text("Montevidéo") == normalize_text("Montevidéo")
    # A soft hyphen sits inside a word; a hyphen separates words on both sides.
    assert normalize_text("eco­nomy co-founder") == "economy co founder"


def test_whole_passage_matches_despite_formatting() -> None:
    passage = tokens("The minister said: 'Inflation will fall to 3%.'")
    chunk = tokens("... THE MINISTER SAID — inflation will fall to 3 % — on Monday")
    assert passage_in_chunk(passage, chunk, MatchRule(overlap=1.0))


def test_words_never_match_inside_other_words() -> None:
    assert not passage_in_chunk(
        tokens("cat"), tokens("concatenate"), MatchRule(overlap=1.0)
    )


def test_split_passage_matches_on_the_larger_part() -> None:
    passage = tokens(
        "one two three four five six seven eight nine ten eleven twelve "
        "thirteen fourteen fifteen sixteen"
    )
    head = tokens("intro one two three four five six seven eight nine ten")
    tail = tokens("eleven twelve thirteen fourteen fifteen sixteen outro")
    rule = MatchRule(overlap=0.5, min_tokens=4)
    # 16 tokens: the head holds 10 (>= 8), the tail 6 (< 8).
    assert passage_in_chunk(passage, head, rule)
    assert not passage_in_chunk(passage, tail, rule)
    assert not passage_in_chunk(passage, head, MatchRule(overlap=1.0))


def test_partial_run_needs_min_tokens() -> None:
    passage = tokens("a b c d e f")
    chunk = tokens("x a b c y")
    # 3 of 6 tokens is one half, but under the floor of 4.
    assert not passage_in_chunk(passage, chunk, MatchRule(overlap=0.5, min_tokens=4))
    assert passage_in_chunk(passage, chunk, MatchRule(overlap=0.5, min_tokens=3))


def test_scattered_tokens_are_not_a_run() -> None:
    passage = tokens("alpha beta gamma delta")
    chunk = tokens("alpha x beta x gamma x delta")
    assert not passage_in_chunk(passage, chunk, MatchRule(overlap=0.5, min_tokens=2))


def test_match_rule_rejects_bad_values() -> None:
    with pytest.raises(ValueError):
        MatchRule(overlap=0)
    with pytest.raises(ValueError):
        MatchRule(min_tokens=0)


def test_file_names_compare_composed_and_exact_case() -> None:
    assert same_file("Montevidéo.md", "Montevidéo.md")
    assert not same_file("A.md", "a.md")
    assert not same_file("", "")


# --- Ranks ----------------------------------------------------------------


def _search(results: list[tuple[str, str]], **fields: object) -> QuestionSearch:
    base: dict[str, object] = {
        "question_id": "q",
        "kind": "fact",
        "gold": Gold(file_names=("gold.md",), passages=("the answer is 42",)),
        "results": tuple(SearchResult(f, t) for f, t in results),
    }
    base.update(fields)
    return QuestionSearch(**base)  # type: ignore[arg-type]


def test_ranks_by_article_and_by_answer_are_independent() -> None:
    q = _search(
        [
            ("other.md", "The answer is 42, says another article."),
            ("gold.md", "Background with no answer."),
            ("gold.md", "Indeed THE ANSWER is: 42."),
        ]
    )
    r = rank_question(q)
    assert r.article_ranks == (2, 3)
    assert r.answer_ranks == (1, 3)
    assert r.first("article") == 2
    assert r.first("answer") == 1


def test_results_beyond_depth_are_ignored() -> None:
    q = _search([("x.md", "")] * 3 + [("gold.md", "the answer is 42")])
    r = rank_question(q, depth=3)
    assert r.article_ranks == ()
    assert r.answer_ranks == ()
    assert r.depth == 3


def test_no_passage_means_not_measured_by_answer() -> None:
    q = _search([("gold.md", "x")], gold=Gold(file_names=("gold.md",)))
    r = rank_question(q)
    assert r.answer_ranks is None
    assert r.counts_in("article")
    assert not r.counts_in("answer")


def test_unmeasured_status_has_no_ranks() -> None:
    q = _search([("gold.md", "the answer is 42")], status=Status.SEARCH_ERROR)
    r = rank_question(q)
    assert r.status is Status.SEARCH_ERROR
    assert r.article_ranks == ()
    assert not r.counts_in("article")


def test_any_gold_file_counts() -> None:
    q = _search(
        [("x.md", ""), ("b.md", "")],
        gold=Gold(file_names=("a.md", "b.md")),
    )
    assert rank_question(q).article_ranks == (2,)


# --- Figures --------------------------------------------------------------


def test_hand_computed_figures() -> None:
    # First ranks 1, 2, 4 and a miss.
    rows = [_ranks("a", (1,)), _ranks("b", (2, 7)), _ranks("c", (4,)), _ranks("d")]
    s = summarize(rows).by_article
    assert s.measured == 4
    assert s.hits == {1: 1, 3: 2, 5: 3, 10: 3, 20: 3}
    assert s.recall == {1: 0.25, 3: 0.5, 5: 0.75, 10: 0.75, 20: 0.75}
    # (1 + 1/2 + 1/4 + 0) / 4
    assert s.mrr == pytest.approx(0.4375)
    # nDCG@3 = (1/log2(2) + 1/log2(3)) / 4; @5 adds 1/log2(5).
    assert s.ndcg[1] == pytest.approx(0.25)
    assert s.ndcg[3] == pytest.approx((1 + 1 / math.log2(3)) / 4)
    assert s.ndcg[3] == pytest.approx(0.4077324)
    assert s.ndcg[5] == pytest.approx((1 + 1 / math.log2(3) + 1 / math.log2(5)) / 4)
    assert s.ndcg[20] == s.ndcg[5]


def test_several_chunks_of_the_gold_count_once() -> None:
    once = summarize([_ranks("a", (2,))]).by_article
    many = summarize([_ranks("a", (2, 3, 4))]).by_article
    assert many.ndcg == once.ndcg
    assert many.mrr == once.mrr == 0.5
    assert many.ndcg[3] == pytest.approx(1 / math.log2(3))


def test_no_hits_gives_zeros_not_none() -> None:
    s = summarize([_ranks("a"), _ranks("b")]).by_article
    assert s.recall == {k: 0.0 for k in KS}
    assert s.mrr == 0.0
    assert s.ndcg == {k: 0.0 for k in KS}


def test_errors_and_exclusions_stay_out_of_denominators() -> None:
    rows = [
        _ranks("hit", (1,)),
        _ranks("miss"),
        _ranks("err", status=Status.SEARCH_ERROR),
        _ranks("gone", status=Status.ARTICLE_MISSING),
        _ranks("edit", status=Status.ARTICLE_CHANGED),
        _ranks("edit2", status=Status.ARTICLE_CHANGED),
        _ranks("ctl", (1,), control=True),
        _ranks("ctl-err", status=Status.SEARCH_ERROR, control=True),
    ]
    s = summarize(rows)
    assert s.version == METRICS_VERSION
    assert s.total == 8
    assert s.control == 2
    assert s.search_errors == 1
    assert s.excluded == {"article_missing": 1, "article_changed": 2}
    assert s.by_article.measured == 2
    assert s.by_article.recall[1] == 0.5


def test_all_excluded_and_empty_sets_have_no_figures() -> None:
    for rows in (
        [_ranks("a", status=Status.ARTICLE_MISSING), _ranks("b", control=True)],
        [],
    ):
        s = summarize(rows, bootstrap_config=BootstrapConfig(resamples=10))
        for view in (s.by_article, s.by_answer):
            assert view.measured == 0
            assert view.recall == {k: None for k in KS}
            assert view.mrr is None
            assert view.ci == {}


def test_answer_view_skips_questions_without_passage() -> None:
    rows = [_ranks("a", (1,), (3,)), _ranks("b", (2,), None)]
    s = summarize(rows)
    assert s.no_passage == 1
    assert s.by_article.measured == 2
    assert s.by_answer.measured == 1
    assert s.by_answer.mrr == pytest.approx(1 / 3)


def test_breakdown_by_kind() -> None:
    rows = [
        _ranks("a", (1,), kind="fill_in"),
        _ranks("b", (), kind="fill_in"),
        _ranks("c", (3,), kind="abstractive"),
        _ranks("d", kind="abstractive", status=Status.SEARCH_ERROR),
    ]
    s = summarize(rows)
    assert sorted(s.by_kind) == ["abstractive", "fill_in"]
    assert s.by_kind["fill_in"].by_article.recall[1] == 0.5
    assert s.by_kind["abstractive"].by_article.measured == 1
    assert s.by_kind["abstractive"].search_errors == 1
    assert s.by_kind["abstractive"].by_kind == {}


def test_cutoff_counts_only_what_was_shown() -> None:
    rows = [_ranks("a", (1,), depth=5), _ranks("b", (4,), depth=5)]
    found = summarize(rows)
    shown = summarize(rows, cutoff=3)
    assert found.depth == 5
    assert found.ks == (1, 3, 5)
    assert found.by_article.recall[5] == 1.0
    assert found.by_article.mrr == pytest.approx((1 + 1 / 4) / 2)
    assert shown.depth == 3
    assert shown.ks == (1, 3)
    assert shown.by_article.recall[3] == 0.5
    assert shown.by_article.mrr == 0.5


def test_found_and_shown() -> None:
    r = _ranks("a", (4,), depth=5)
    assert found_and_shown(r, shown=3) == (True, False)
    assert found_and_shown(r, shown=5) == (True, True)
    assert found_and_shown(_ranks("b", depth=5), shown=3) == (False, False)


def test_duplicates_and_mixed_depths_are_refused() -> None:
    with pytest.raises(ValueError, match="more than once"):
        summarize([_ranks("a"), _ranks("a")])
    with pytest.raises(ValueError, match="different depths"):
        summarize([_ranks("a", depth=5), _ranks("b", depth=20)])


def test_end_to_end_from_search_results() -> None:
    gold = Gold(file_names=("g.md",), passages=("rates rose by half a point",))
    questions = [
        QuestionSearch(
            "q1",
            "fact",
            gold,
            (
                SearchResult("g.md", "In March, rates rose by half a point."),
                SearchResult("x.md", "noise"),
            ),
        ),
        QuestionSearch(
            "q2",
            "fact",
            gold,
            (SearchResult("x.md", "Rates rose by half a point too."),),
        ),
        QuestionSearch("q3", "fact", gold, status=Status.ARTICLE_CHANGED),
    ]
    s = summarize(rank_question(q) for q in questions)
    assert s.by_article.recall[1] == 0.5
    assert s.by_answer.recall[1] == 1.0
    assert s.excluded == {"article_changed": 1}


# --- Statistics -----------------------------------------------------------


def test_percentile_interpolates_linearly() -> None:
    values = [1.0, 2.0, 3.0, 4.0]
    assert percentile(values, 0.5) == 2.5
    # h = 3 * 0.025 = 0.075
    assert percentile(values, 0.025) == pytest.approx(1.075)
    assert percentile(values, 1.0) == 4.0
    assert percentile([7.0], 0.3) == 7.0


def test_bootstrap_is_seeded_and_brackets_the_estimate() -> None:
    rows = [_ranks(str(i), (i % 7 + 1,) if i % 3 else ()) for i in range(60)]
    config = BootstrapConfig(resamples=500, seed=7)
    first = summarize(rows, bootstrap_config=config).by_article.ci
    again = summarize(rows, bootstrap_config=config).by_article.ci
    other = summarize(rows, bootstrap_config=BootstrapConfig(500, seed=8))
    assert first == again
    assert first != other.by_article.ci
    assert set(first) == {f"recall@{k}" for k in KS} | {f"ndcg@{k}" for k in KS} | {
        "mrr"
    }
    for interval in first.values():
        assert interval.low <= interval.estimate <= interval.high
    assert first["recall@5"].low < first["recall@5"].high


def test_constant_values_give_a_degenerate_interval() -> None:
    interval = bootstrap_mean([1.0] * 10, BootstrapConfig(resamples=50))
    assert interval is not None
    assert (interval.estimate, interval.low, interval.high) == (1.0, 1.0, 1.0)
    assert bootstrap_mean([], BootstrapConfig()) is None


def test_bootstrap_config_validation() -> None:
    with pytest.raises(ValueError):
        BootstrapConfig(resamples=0)
    with pytest.raises(ValueError):
        BootstrapConfig(confidence=1.0)


@pytest.mark.parametrize(
    ("only_a", "only_b", "expected"),
    [
        (0, 0, 1.0),
        # n=6: 2 * (C(6,0) + C(6,1)) / 64 = 14/64
        (1, 5, 0.21875),
        (5, 1, 0.21875),
        # n=6: 2 * 1/64
        (0, 6, 0.03125),
        # n=10: 2 * (1 + 10 + 45) / 1024
        (2, 8, 0.109375),
        # n=6: 2 * (1 + 6 + 15 + 20) / 64 > 1, capped
        (3, 3, 1.0),
        # n=1: 2 * 1/2
        (1, 0, 1.0),
    ],
)
def test_mcnemar_exact(only_a: int, only_b: int, expected: float) -> None:
    assert mcnemar_exact(only_a, only_b) == pytest.approx(expected, abs=1e-12)


def test_mcnemar_large_counts_stay_finite() -> None:
    # n=300, all on one side: 2 / 2**300.
    assert mcnemar_exact(0, 300) == pytest.approx(2.0**-299)


def test_paired_comparison() -> None:
    a = [
        _ranks("q1", (1,)),
        _ranks("q2"),
        _ranks("q3", (2,)),
        _ranks("q4", (6,)),
        _ranks("q5"),
        _ranks("q6", (1,)),
        _ranks("q7", (1,)),
    ]
    b = [
        _ranks("q1"),
        _ranks("q2", (1,)),
        _ranks("q3", (3,)),
        _ranks("q4", (1,)),
        _ranks("q5"),
        _ranks("q6", status=Status.SEARCH_ERROR),
        _ranks("q8", (1,)),
    ]
    c = compare_variants(a, b, k=5, bootstrap_config=BootstrapConfig(200, seed=1))
    # q6 errs on B, q7 and q8 are on one side only.
    assert c.questions == 5
    assert c.skipped == 3
    assert (c.both, c.only_a, c.only_b, c.neither) == (1, 1, 2, 1)
    # n=3: 2 * (1 + 3) / 8 > 1
    assert c.mcnemar_p == 1.0
    assert c.difference is not None
    # Recall@5: 2/5 - 3/5
    assert c.difference.estimate == pytest.approx(-0.2)
    assert c.difference.low <= -0.2 <= c.difference.high
    assert c.version == METRICS_VERSION

    mrr = compare_variants(a, b, metric="mrr", bootstrap_config=BootstrapConfig(50))
    # A: 1 + 0 + 1/2 + 1/6 + 0; B: 0 + 1 + 1/3 + 1 + 0; over 5.
    assert mrr.difference is not None
    assert mrr.difference.estimate == pytest.approx(
        ((1 + 0.5 + 1 / 6) - (1 + 1 / 3 + 1)) / 5
    )


def test_identical_variants_tie() -> None:
    rows = [_ranks("a", (1,)), _ranks("b"), _ranks("c", (3,))]
    c = compare_variants(rows, rows, k=3, bootstrap_config=BootstrapConfig(100))
    assert (c.only_a, c.only_b) == (0, 0)
    assert c.mcnemar_p == 1.0
    assert c.difference is not None
    assert (c.difference.low, c.difference.high) == (0.0, 0.0)


def test_paired_comparison_with_nothing_in_common() -> None:
    c = compare_variants([_ranks("a", (1,))], [_ranks("b", (1,))], k=1)
    assert c.questions == 0
    assert c.skipped == 2
    assert c.difference is None
    assert c.mcnemar_p == 1.0


def test_paired_comparison_refuses_k_beyond_depth() -> None:
    with pytest.raises(ValueError, match="outside the depth"):
        compare_variants([_ranks("a", depth=5)], [_ranks("a", depth=20)], k=10)


# --- Arm C ----------------------------------------------------------------


def test_arm_c_ranks_use_the_same_calculation() -> None:
    records = [
        ArmCRecord("q1", "fact", True, 1),
        ArmCRecord("q2", "fact", True, 4),
        ArmCRecord("q3", "fact", False, None),
        ArmCRecord("q4", "fact", None, None),
        ArmCRecord("q5", "fact", None, None, search_failed=True),
        ArmCRecord("q6", "negative", False, None, control=True),
    ]
    ranks = ranks_from_arm_c(records, depth=5)
    found = summarize(ranks)
    assert found.depth == 5
    assert found.ks == (1, 3, 5)
    assert found.by_article.measured == 3
    assert found.by_article.recall == {1: 1 / 3, 3: 1 / 3, 5: 2 / 3}
    assert found.by_article.mrr == pytest.approx((1 + 1 / 4) / 3)
    assert found.search_errors == 1
    assert found.excluded == {"not_checked": 1}
    assert found.control == 1
    assert found.by_answer.measured == 0
    assert found.no_passage == 3

    shown = summarize(ranks, cutoff=3)
    assert shown.by_article.recall == {1: 1 / 3, 3: 1 / 3}

    direct = summarize([_ranks("q1", (1,), depth=5), _ranks("q2", (4,), depth=5)])
    pair = summarize(r for r in ranks if r.question_id in ("q1", "q2"))
    assert pair.by_article == direct.by_article


@pytest.mark.parametrize(
    ("hit", "rank"),
    [(True, None), (False, 2), (True, 6), (True, 0)],
)
def test_arm_c_rejects_inconsistent_records(hit: bool, rank: int | None) -> None:
    with pytest.raises(ValueError):
        ranks_from_arm_c([ArmCRecord("q", "fact", hit, rank)], depth=5)
