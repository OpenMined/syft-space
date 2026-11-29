"""Search comparisons: a test set searched on several targets, retrieval only."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.cli.testsets import SetRef, _find
from syft_benchmark.config import env_settings
from syft_benchmark.control import comparisons
from syft_benchmark.control import jobs as job_queue
from syft_benchmark.db.models import SearchComparison
from syft_benchmark.db.session import session_scope
from syft_benchmark.report import comparison_xlsx
from syft_benchmark.retrieval.comparison import COMPARE_K
from syft_benchmark.retrieval.testset import Refused

compare_app = typer.Typer(
    help="Search comparisons: a test set searched on several targets, no models"
)

ComparisonRef = Annotated[str, typer.Argument(help="Comparison id or its prefix")]


def _comparison(session: Session, ref: str) -> SearchComparison:
    row = session.get(SearchComparison, ref)
    if row is not None:
        return row
    matches = list(
        session.scalars(
            select(SearchComparison).where(SearchComparison.id.startswith(ref))
        )
    )
    if len(matches) != 1:
        typer.secho(
            f"no search comparison {ref}" if not matches else f"{ref} is ambiguous",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    return matches[0]


def _pct(value: Any) -> str:
    return f"{100 * float(value):5.1f}" if value is not None else "    -"


def _ci(interval: Any) -> str:
    if not isinstance(interval, dict):
        return ""
    return (
        f" [{_pct(interval.get('low')).strip()}-{_pct(interval.get('high')).strip()}]"
    )


def _flag(value: Any, yes: str, no: str) -> str:
    return "?" if value is None else (yes if value else no)


def _recall(view: dict[str, Any], k: int) -> str:
    value = _pct((view.get("recall") or {}).get(str(k)))
    return value + _ci((view.get("ci") or {}).get(f"recall@{k}"))


def _target_line(t: dict[str, Any], k: int) -> str:
    counts = t.get("statuses") or {}
    found = t.get("found") or {}
    art = found.get("by_article") or {}
    ans = found.get("by_answer") or {}
    cd = t.get("context_docs")
    shown = (t.get("shown") or {}).get("by_answer") or {}
    shown_cell = (
        f"@{cd} {_pct((shown.get('recall') or {}).get(str(cd)))}" if cd else "-"
    )
    paired = (t.get("vs_baseline") or {}).get("answer") or {}
    diff = (paired.get("difference") or {}).get("estimate")
    p = paired.get("mcnemar_p")
    base = bool(t.get("baseline"))
    delta = "base" if base else "-"
    if diff is not None:
        delta = f"{100 * diff:+.1f}"
    corpus = "-" if base else _flag(t.get("corpora_differ"), "differs", "same")
    same = "-" if base else _flag(t.get("same_settings"), "same", "differ")
    name = t["target"] + (" *" if base else "")
    p50 = (t.get("latency_ms") or {}).get("p50")
    return (
        f"  {name:<22} {counts.get('measured', 0):>5} "
        f"{counts.get('article_missing', 0):>5} "
        f"{counts.get('article_changed', 0):>4} "
        f"{counts.get('search_error', 0):>4} "
        f"{_recall(art, k):>18} {_recall(ans, k):>18} "
        f"{_pct(ans.get('mrr')):>7} {shown_cell:>11} "
        f"{p50 if p50 is not None else '-':>7} {delta:>10} "
        f"{f'{p:.3f}' if p is not None else '-':>6}  {corpus:<7} {same}"
    )


def _echo_table(view: dict[str, Any]) -> None:
    summary = view.get("summary")
    job = view.get("job") or {}
    test_set = view.get("test_set") or {}
    typer.echo(
        f"{view['name']}  {view['id']}  test set {test_set.get('name')} "
        f"v{test_set.get('version')} ({test_set.get('item_count')} items)  "
        f"depth {view['depth']}  metrics v{view['metrics_version']}  "
        f"job {job.get('state', '-')}"
    )
    if job.get("error"):
        typer.secho(f"  {job['error']}", fg=typer.colors.YELLOW)
    if not summary:
        typer.secho("  no figures yet", dim=True)
        return
    k = COMPARE_K
    typer.echo(
        f"  {'target':<22} {'meas':>5} {'miss':>5} {'chg':>4} {'err':>4} "
        f"{f'art R@{k}':>18} {f'ans R@{k}':>18} {'ans MRR':>7} {'shown':>11} "
        f"{'p50 ms':>7} {f'Δans R@{k}':>10} {'p':>6}  corpus settings"
    )
    for t in summary.get("targets") or []:
        typer.echo(_target_line(t, k))
        if t.get("error"):
            typer.secho(f"    {t['error']}", fg=typer.colors.YELLOW)
        for th in t.get("thresholds") or []:
            cut = th.get("cut") or {}
            if th.get("value"):
                sources = ", ".join(th.get("sources") or [])
                typer.echo(
                    f"    threshold {th['value']:g} ({sources}) would cut "
                    f"{cut.get('article', 0)} article and "
                    f"{cut.get('answer', 0)} answer hits"
                )
    typer.secho(
        "  * baseline. Recall in %, 95% bootstrap CI; 'shown' is answer recall within "
        "context_docs; searched at threshold 0.",
        dim=True,
    )


@compare_app.command("run")
def run(
    test_set: SetRef,
    targets: Annotated[
        list[str], typer.Argument(help="Target keys, the baseline first")
    ],
    name: Annotated[
        str, typer.Option(help="Omitted — the test set's name and version")
    ] = "",
    notes: Annotated[str, typer.Option(help="Free text kept with it")] = "",
    queue: Annotated[
        bool,
        typer.Option(help="Only queue it for the service's worker; do not run here"),
    ] = False,
) -> None:
    """Search a test set on targets and print the figures."""
    conf = env_settings()
    with session_scope(conf) as session:
        found = _find(session, test_set)
        try:
            row = comparisons.create(
                session,
                test_set_id=found.id,
                targets=targets,
                name=name,
                notes=notes,
                trigger="cli",
            )
        except Refused as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        comparison_id, job_id = row.id, row.job_id
    typer.echo(f"comparison {comparison_id}, job {job_id}")
    if queue:
        return
    assert job_id is not None
    job_queue.execute(job_id, conf)
    with session_scope(conf) as session:
        _echo_table(comparisons.view(session, _comparison(session, comparison_id)))


@compare_app.command("list")
def list_cmd() -> None:
    """Every comparison, newest first."""
    with session_scope(env_settings()) as session:
        rows = comparisons.all_comparisons(session)
        if not rows:
            typer.secho("no search comparisons", dim=True)
        for row in rows:
            view = comparisons.view(session, row, with_summary=False)
            job = view.get("job") or {}
            typer.echo(
                f"{row.id}  {row.name}  {', '.join(row.targets)}  "
                f"{job.get('state', '-')}  {row.created_at:%Y-%m-%d %H:%M} UTC"
            )


@compare_app.command("show")
def show(ref: ComparisonRef) -> None:
    """One comparison's figures per target."""
    with session_scope(env_settings()) as session:
        _echo_table(comparisons.view(session, _comparison(session, ref)))


@compare_app.command("export")
def export(
    ref: ComparisonRef,
    out: Annotated[Path, typer.Option(help="The .xlsx file to write")],
) -> None:
    """Write the comparison to Excel. It holds question and chunk texts:
    handle it like the database (docs/privacy.md)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with session_scope(env_settings()) as session:
        comparison_xlsx.write(session, _comparison(session, ref), str(out))
    typer.echo(f"written: {out}")


@compare_app.command("delete")
def delete(ref: ComparisonRef) -> None:
    """Delete a finished comparison and its job."""
    with session_scope(env_settings()) as session:
        row = _comparison(session, ref)
        label = f"{row.name} ({row.id})"
        try:
            comparisons.delete(session, row)
        except comparisons.Busy as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(f"deleted {label}", fg=typer.colors.GREEN)
