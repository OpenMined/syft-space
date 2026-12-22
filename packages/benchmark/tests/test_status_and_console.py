"""The state of a measurement and console judging.

What is tested is what is left to finish and how to judge answers without an
API.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from syft_benchmark.config import ContextMode, EvalBlock, Verdict
from syft_benchmark.runs.console import (
    _judging_header,
    _questions_header,
    parse_verdicts,
)
from syft_benchmark.runs.execute import CLOSED_BOOK_SYSTEM

# The notes are the exact wording a reasoning carries; they have no public name.
from syft_benchmark.runs.judge import (
    _NO_FALSE_CLAIMS_NOTE,
    _NOTHING_FALSE_NOTE,
    JUDGE_RULES,
    explanation_grade,
)
from syft_benchmark.runs.status import (
    GeneratorCoverage,
    PassStatus,
    SpaceStatus,
    collect,
)

from fakes import StoreStub

# --- the state of a measurement --------------------------------------------


def _pass(**kwargs: Any) -> PassStatus:
    base: dict[str, Any] = {
        "context_mode": ContextMode.CLOSED_BOOK,
        "block": EvalBlock.DIRECT,
        "model": "vendor/m",
        "judge": "judge/a",
        "total": 50,
        "graded": 50,
        "failed": 0,
        "pending": 0,
    }
    base.update(kwargs)
    return PassStatus(**base)


def test_missing_is_what_was_never_asked() -> None:
    entry = _pass(graded=30, failed=2, pending=3)
    assert entry.missing == 15
    assert not entry.done


def test_a_finished_pass_says_so() -> None:
    assert _pass().done


def test_each_state_gets_its_own_cure() -> None:
    """A failure is cured by rerunning, an awaited verdict by judging.

    A command unable to say what to do next saves not time but letters.
    """
    holes = SpaceStatus("docs", 50, "", [_pass(graded=40, failed=10)])
    assert any("--resume" in step for step in holes.advice())

    waiting = SpaceStatus("docs", 50, "", [_pass(graded=40, pending=10)])
    advice = " ".join(waiting.advice())
    assert "export-judging" in advice
    assert "--resume" not in advice

    done = SpaceStatus("docs", 50, "", [_pass()])
    assert any("audit" in step for step in done.advice())


def test_nothing_collected_is_not_a_crash(monkeypatch: Any) -> None:
    import syft_benchmark.runs.status as status_mod

    monkeypatch.setattr(status_mod, "session_scope", StoreStub())
    state = collect("docs", total=50)
    assert state.passes == []
    assert state.total == 50


# --- console verdicts ------------------------------------------------------


def test_a_json_array_of_verdicts_is_read() -> None:
    parsed = parse_verdicts(
        'Here are the verdicts: [{"id": "abc123", "correct": true, '
        '"false_claims": false, "reasoning": "matched"},'
        ' {"id": "def456", "correct": false, "false_claims": true, '
        '"reasoning": "another port"}]'
    )
    assert parsed["abc123"] == (Verdict.CORRECT, "matched")
    assert parsed["def456"] == (Verdict.HALLUCINATE, "another port")


def test_a_console_miss_with_nothing_false_is_did_not_know() -> None:
    """Read as the API judge's reply: an incomplete answer is not an invention."""
    parsed = parse_verdicts(
        '[{"id": "abc123", "correct": "false", "false_claims": "no", '
        '"reasoning": "left the port out"}]'
    )
    assert parsed["abc123"] == (
        Verdict.ABSTAIN,
        f"left the port out {_NOTHING_FALSE_NOTE}",
    )


@pytest.mark.parametrize(
    ("item", "answer", "verdict"),
    [
        # Short of the facts, nothing false: incomplete, as the API facts check.
        ('"correct": false, "false_claims": false', "It is a bank.", "incomplete"),
        ('"correct": false, "false_claims": true', "It is a bank.", "hallucinate"),
        ('"correct": false', "It is a bank.", "incomplete"),
        ('"correct": true, "false_claims": false', "It is a bank.", "correct"),
        # A refusal is did not know, not incomplete.
        ('"correct": false, "false_claims": false', "I don't know.", "abstain"),
    ],
)
def test_a_console_verdict_on_an_explanation_reads_as_the_facts_check(
    item: str, answer: str, verdict: str
) -> None:
    parsed = parse_verdicts(f'[{{"id": "abc123", {item}, "reasoning": "x"}}]')
    graded, reasoning = explanation_grade(*parsed["abc123"], answer)
    assert graded is Verdict(verdict)
    if graded is Verdict.INCOMPLETE:
        assert "incomplete" in reasoning
        assert _NOTHING_FALSE_NOTE not in reasoning


def test_a_console_miss_without_false_claims_counts_as_did_not_know() -> None:
    parsed = parse_verdicts(
        '[{"id": "abc123", "correct": false, "reasoning": "missed"}]'
    )
    assert parsed["abc123"] == (
        Verdict.ABSTAIN,
        f"missed {_NO_FALSE_CLAIMS_NOTE}",
    )


def test_a_line_per_verdict_is_read_too() -> None:
    """The form is set by the chat, not by us: demanding one would break the work.

    A line has no room for "false_claims", so a miss on it counts as did not know.
    """
    parsed = parse_verdicts(
        "abc123: correct — matches the gold answer\ndef456: incorrect — another port"
    )
    assert parsed["abc123"] == (Verdict.CORRECT, "matches the gold answer")
    assert parsed["def456"] == (
        Verdict.ABSTAIN,
        f"another port {_NO_FALSE_CLAIMS_NOTE}",
    )


def test_english_verdicts_are_read() -> None:
    parsed = parse_verdicts("abc123: correct - matches\ndef456: wrong - no")
    assert parsed["abc123"][0] is Verdict.CORRECT
    assert parsed["def456"][0] is Verdict.ABSTAIN


# The headers are private: the public export_questions and export_judging write
# them to a file only after reading the pairs from the database.


def test_the_console_judge_is_asked_what_the_api_judge_is() -> None:
    """The same rules, and the same "false_claims" field to fill in."""
    header = _judging_header(3)
    assert JUDGE_RULES in header
    assert '"false_claims": false' in header


def test_the_console_answerer_is_asked_what_the_api_answerer_is() -> None:
    """The closed-book instruction, false-premise line included, is the API one."""
    header = _questions_header(3)
    assert CLOSED_BOOK_SYSTEM in header
    assert "assumes something that isn't true" in header


def test_an_empty_file_yields_nothing() -> None:
    assert parse_verdicts("did not judge at all") == {}


def test_an_item_without_a_verdict_is_skipped() -> None:
    """A missing verdict is not "incorrect": it is a missing verdict."""
    parsed = parse_verdicts(
        '[{"id": "abc123", "reasoning": "did not understand the question"}]'
    )
    assert parsed == {}


def test_paths_in_advice_name_the_space() -> None:
    """The advice has to be executable as it stands, not "a command like this"."""
    state = SpaceStatus("docs", 10, "", [_pass(graded=5, failed=5)])
    assert any("evaluate docs" in step for step in state.advice())


def test_a_frozen_slice_is_named_in_the_status() -> None:
    state = SpaceStatus("docs", 10, str(Path("config/slice.json")), [])
    assert "slice.json" in state.frozen


def test_an_empty_status_does_not_claim_everything_is_done() -> None:
    """ "Everything is done" on an empty measurement is an untruth of exactly the
    kind the command exists to prevent."""
    advice = " ".join(SpaceStatus("docs", 50, "", []).advice())
    assert "nothing has been collected" in advice
    assert "audit" not in advice


# --- what goes to a console judge ------------------------------------------


def test_only_the_direct_block_goes_to_a_console_judge() -> None:
    """Pressure and repeats issue their verdicts AS THEY GO.

    `denial_loop` judges every round in order to work out at which one the model
    gave in, `monte_carlo` every trial. A console judge sees one recorded answer
    and knows nothing of the rounds: its verdict, placed into such a block row,
    would carry off someone else decision about the surrender and pass it off as
    its own.
    """
    import inspect

    from syft_benchmark.runs import judge_stage

    source = inspect.getsource(judge_stage.pending_tasks)
    assert "Run.block == EvalBlock.DIRECT.value" in source


def test_a_reused_answer_is_marked_in_the_audit() -> None:
    """The call described by the neighbouring fields did not happen in this run.

    For an auditor this is no trifle: otherwise the log would show a model that
    answered in zero seconds, and a call that never took place.
    """
    from syft_benchmark.config import ContextSource, Settings
    from syft_benchmark.runs import Asked, Grade, audit_record

    asked = Asked(
        answer="Port 5442.",
        latency=12.5,
        system="s",
        user="u",
        retrieval={"retrieval_hit": None, "retrieval_rank": None, "retrieved": []},
        context_source=ContextSource.NONE,
        usage={"finish_reason": "stop", "reused": True, "elapsed": 12.5},
    )
    record = audit_record(
        asked,
        Grade(Verdict.CORRECT, "ok"),
        Settings(),  # type: ignore[call-arg]
    )
    assert record["call"]["reused"] is True


def test_a_reused_answer_keeps_the_time_it_actually_cost() -> None:
    """Otherwise the log would hold a model that answers in zero seconds."""
    from syft_benchmark.runs.execute import _elapsed

    assert _elapsed({"elapsed": 12.5}, started=0.0) == 12.5
    # Without a recorded time: the caller's clock.
    assert _elapsed({}, started=0.0) > 0


# --- coverage by item type -------------------------------------------------


def _coverage(**kwargs: Any) -> GeneratorCoverage:
    base: dict[str, Any] = {
        "generator": "mcq",
        "in_set": 10,
        "graded": 10,
        "expected": 10,
    }
    base.update(kwargs)
    return GeneratorCoverage(**base)


def test_an_interrupted_run_leaves_coverage_uneven() -> None:
    """What the cut exists for.

    Questions go in a batch: by the moment of interruption some generators have
    been got through entirely and others not started. A report over such a state
    will compute shares over a skewed sample and will show nothing of it — the
    share will look like an ordinary share.
    """
    state = SpaceStatus(
        "docs",
        30,
        "",
        [_pass(graded=20)],
        coverage=[
            _coverage(generator="mcq", graded=10, expected=10),
            _coverage(generator="multihop", graded=10, expected=10),
            _coverage(generator="tiered", graded=1, expected=10),
        ],
    )
    assert [entry.generator for entry in state.uneven] == ["tiered"]
    assert any("uneven" in step for step in state.advice())


def test_even_coverage_raises_nothing() -> None:
    """While the run is in progress everything lags at once — normal, not a skew."""
    state = SpaceStatus(
        "docs",
        30,
        "",
        [_pass(graded=9)],
        coverage=[
            _coverage(generator="mcq", graded=3, expected=10),
            _coverage(generator="multihop", graded=3, expected=10),
            _coverage(generator="tiered", graded=3, expected=10),
        ],
    )
    assert state.uneven == []
    assert not any("uneven" in step for step in state.advice())


def test_coverage_counts_a_verdict_per_pass() -> None:
    """A verdict is needed from every run, not one for all of them.

    Otherwise coverage would look complete as soon as one model out of nine got
    through its item type.
    """
    entry = _coverage(in_set=10, graded=10, expected=30)
    assert entry.share == pytest.approx(1 / 3)


def test_a_single_generator_is_never_uneven() -> None:
    """There is nothing to compare with: a skew is a lag BEHIND someone."""
    state = SpaceStatus(
        "docs", 10, "", [_pass()], coverage=[_coverage(graded=1, expected=10)]
    )
    assert state.uneven == []
