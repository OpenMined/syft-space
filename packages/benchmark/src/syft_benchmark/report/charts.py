"""The charts of the run's summary document, as PNG bytes.

Every value drawn is passed in: a chart computes nothing of its own, so a
picture cannot diverge from the figures beside it. Figures are built without
``pyplot``, which keeps global state the request handler must not share.
"""

from __future__ import annotations

import io
from collections.abc import Sequence

from matplotlib.figure import Figure

# The summary document's charts: one palette, one font, sized for a page and a
# slide. Blue is "with your data", grey is "on its own"; orange marks a loss.
# The pair blue/orange stays apart under every common colour-vision deficiency.
WITH_COLOUR = "#257de0"
ALONE_COLOUR = "#a3a3a3"
LOSS_COLOUR = "#f47230"
LIGHT_BLUE = "#9dc8f7"
LIGHT_GREY = "#dcdcdc"
INK = "#191919"
INK_MUTED = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"

# What your data changed, in the order the bars stack.
CHANGE_COLOUR: dict[str, str] = {
    "fixed": WITH_COLOUR,
    "either": LIGHT_BLUE,
    "still": LIGHT_GREY,
    "worse": LOSS_COLOUR,
}
# Text inside a segment: white on the strong fills, ink on the light ones.
_ON_FILL = {WITH_COLOUR: "white", LOSS_COLOUR: "white"}

_SLIDE_WIDTH = 7.0
_FONT_SIZE = 10.0
_PREFERRED_FONTS = ("Arial", "Liberation Sans", "Helvetica", "DejaVu Sans")


def _font() -> str:
    """The first preferred font installed; matplotlib's own one otherwise."""
    from matplotlib import font_manager

    installed = {f.name for f in font_manager.fontManager.ttflist}
    return next((f for f in _PREFERRED_FONTS if f in installed), "DejaVu Sans")


def _canvas(rows: float, *, extra: float = 0.9) -> Figure:
    """A white figure of slide width, its height following the rows."""
    height = max(1.9, rows * 0.5 + extra)
    fig = Figure(figsize=(_SLIDE_WIDTH, height), dpi=220, layout="constrained")
    fig.set_facecolor("white")
    return fig


def _clean(axes: object, *, font: str) -> None:
    """No box, no ticks; a hairline grid behind the bars."""
    from matplotlib.axes import Axes

    assert isinstance(axes, Axes)
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.spines["bottom"].set_color(AXIS)
    axes.tick_params(length=0, labelsize=_FONT_SIZE, colors=INK_MUTED, pad=6)
    for label in axes.get_yticklabels():
        label.set_color(INK)
        label.set_fontfamily(font)
    for label in axes.get_xticklabels():
        label.set_fontfamily(font)
    axes.grid(axis="x", color=GRID, linewidth=0.8)
    axes.set_axisbelow(True)


def _top_legend(axes: object, columns: int, *, font: str) -> None:
    from matplotlib.axes import Axes

    assert isinstance(axes, Axes)
    axes.legend(
        loc="lower left",
        bbox_to_anchor=(0, 1.0),
        ncols=columns,
        frameon=False,
        prop={"family": font, "size": _FONT_SIZE},
        handlelength=1.0,
        handleheight=1.0,
        borderaxespad=0.3,
        labelcolor=INK,
    )


def _save(fig: Figure) -> bytes:
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", facecolor="white", pad_inches=0.08)
    return buffer.getvalue()


def _points_text(value: float) -> str:
    n = round(value)
    return f"+{n}" if n > 0 else ("0" if n == 0 else f"\u2212{-n}")


def paired(
    labels: Sequence[str],
    alone: Sequence[float | None],
    with_: Sequence[float | None],
) -> bytes:
    """Share of right answers per row: on its own (grey) and with your data
    (blue), one pair of bars per row. ``None`` draws no bar and says so."""
    font = _font()
    fig = _canvas(len(labels) * 1.25)
    axes = fig.add_subplot()
    thickness = 0.36
    gap = 0.03
    for offset, values, colour, name in (
        (-(thickness + gap) / 2, with_, WITH_COLOUR, "With your data"),
        ((thickness + gap) / 2, alone, ALONE_COLOUR, "On their own"),
    ):
        for index, value in enumerate(values):
            position = index + offset
            if value is None:
                axes.text(
                    0.005,
                    position,
                    "not graded",
                    va="center",
                    fontsize=_FONT_SIZE - 1,
                    color=INK_MUTED,
                    fontfamily=font,
                )
                continue
            axes.text(
                value + 0.012,
                position,
                f"{value:.0%}",
                va="center",
                fontsize=_FONT_SIZE,
                color=INK,
                fontweight="bold" if colour == WITH_COLOUR else "normal",
                fontfamily=font,
            )
        drawn = [(i + offset, v) for i, v in enumerate(values) if v is not None]
        axes.barh(
            [p for p, _ in drawn],
            [v for _, v in drawn],
            height=thickness,
            color=colour,
            label=name,
        )
    axes.set_yticks(list(range(len(labels))), list(labels))
    # Top to bottom, every row in view even where nothing is drawn.
    axes.set_ylim(len(labels) - 0.5, -0.5)
    axes.set_xlim(0, 1.1)
    axes.set_xticks([0, 0.25, 0.5, 0.75, 1.0])
    axes.xaxis.set_major_formatter(lambda x, _: f"{x:.0%}")
    _clean(axes, font=font)
    _top_legend(axes, 2, font=font)
    return _save(fig)


def lifts(
    labels: Sequence[str],
    values: Sequence[float | None],
    ranges: Sequence[tuple[float, float] | None],
) -> bytes:
    """Lift in points per row, from zero; a thin line spans its likely range
    where one is known. A loss is orange."""
    font = _font()
    fig = _canvas(len(labels))
    axes = fig.add_subplot()
    ends = [0.0]
    for index, (value, span) in enumerate(zip(values, ranges, strict=True)):
        if value is None:
            axes.text(
                0,
                index,
                "  not measured",
                va="center",
                fontsize=_FONT_SIZE - 1,
                color=INK_MUTED,
                fontfamily=font,
            )
            continue
        colour = WITH_COLOUR if value >= 0 else LOSS_COLOUR
        axes.barh([index], [value], height=0.56, color=colour)
        ends.extend([value, *(span or ())])
        if span is not None:
            low, high = span
            axes.plot([low, high], [index, index], color=INK, linewidth=1.3)
            for x in (low, high):
                axes.plot(
                    [x, x], [index - 0.13, index + 0.13], color=INK, linewidth=1.3
                )
    reach = max(max(abs(e) for e in ends), 5.0)
    pad = reach * 0.04
    for index, (value, span) in enumerate(zip(values, ranges, strict=True)):
        if value is None:
            continue
        right = value >= 0
        edge = (
            (max(value, span[1]) if right else min(value, span[0])) if span else value
        )
        text = _points_text(value)
        axes.text(
            edge + (pad if right else -pad),
            index,
            text,
            va="center",
            ha="left" if right else "right",
            fontsize=_FONT_SIZE,
            fontweight="bold",
            color=INK,
            fontfamily=font,
        )
    low_end = min(min(ends), 0.0)
    high_end = max(max(ends), 0.0)
    axes.set_xlim(
        low_end - (reach * 0.2 if low_end < 0 else 0),
        high_end + reach * 0.2,
    )
    axes.axvline(0, color=INK_MUTED, linewidth=1.0)
    axes.set_yticks(list(range(len(labels))), list(labels))
    # Top to bottom, every row in view even where nothing is drawn.
    axes.set_ylim(len(labels) - 0.5, -0.5)
    axes.xaxis.set_major_formatter(lambda x, _: _points_text(x))
    axes.set_xlabel("Points added by your data", fontsize=_FONT_SIZE, color=INK_MUTED)
    axes.xaxis.label.set_fontfamily(font)
    _clean(axes, font=font)
    return _save(fig)


def changes(
    labels: Sequence[str],
    counts: Sequence[dict[str, int]],
    names: dict[str, str],
) -> bytes:
    """What your data changed per row, as shares of its questions: fixed,
    right either way, wrong either way, made worse. Counts inside the
    segments wide enough to hold them."""
    font = _font()
    fig = _canvas(len(labels), extra=1.1)
    axes = fig.add_subplot()
    totals = [sum(c.get(g, 0) for g in CHANGE_COLOUR) for c in counts]
    left = [0.0] * len(labels)
    for group, colour in CHANGE_COLOUR.items():
        shares = [
            (c.get(group, 0) / total) if total else 0.0
            for c, total in zip(counts, totals, strict=True)
        ]
        axes.barh(
            range(len(labels)),
            shares,
            left=left,
            height=0.56,
            color=colour,
            edgecolor="white",
            linewidth=1.5,
            label=names[group],
        )
        for index, share in enumerate(shares):
            text = str(counts[index].get(group, 0))
            # A count only where it fits inside its segment.
            if share >= 0.025 * (len(text) + 0.5):
                axes.text(
                    left[index] + share / 2,
                    index,
                    text,
                    ha="center",
                    va="center",
                    fontsize=_FONT_SIZE - 0.5,
                    color=_ON_FILL.get(colour, INK),
                    fontfamily=font,
                )
        left = [a + b for a, b in zip(left, shares, strict=True)]
    axes.set_yticks(list(range(len(labels))), list(labels))
    # Top to bottom, every row in view even where nothing is drawn.
    axes.set_ylim(len(labels) - 0.5, -0.5)
    axes.set_xlim(0, 1)
    axes.set_xticks([0, 0.25, 0.5, 0.75, 1.0])
    axes.xaxis.set_major_formatter(lambda x, _: f"{x:.0%}")
    _clean(axes, font=font)
    axes.grid(False)
    _top_legend(axes, 2, font=font)
    return _save(fig)
