"""The python-docx building blocks of the run's summary document."""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence

from docx.document import Document as Doc
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor

MUTED = RGBColor(0x55, 0x55, 0x55)


def heading(doc: Doc, text: str, level: int = 1) -> None:
    doc.add_heading(text, level=level)


def para(doc: Doc, text: str, *, bold: bool = False, italic: bool = False) -> None:
    run = doc.add_paragraph().add_run(text)
    run.bold = bold
    run.italic = italic


def note(doc: Doc, text: str) -> None:
    """An explanation under a section: what the quantity means and what it is not."""
    run = doc.add_paragraph().add_run(text)
    run.italic = True
    run.font.size = Pt(9)
    run.font.color.rgb = MUTED


def image(doc: Doc, png: bytes, width: float = 6.0) -> None:
    doc.add_picture(io.BytesIO(png), width=Inches(width))
    doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER


# The summary document's look: one sans font, quiet greys, one accent.
FONT = "Arial"
INK = RGBColor(0x19, 0x19, 0x19)
ACCENT = RGBColor(0x1B, 0x64, 0xBE)
TILE_FILL = "F2F6FC"
HEADER_FILL = "F2F2F2"
RULE = "C2C2C2"


def _shade(cell: object, fill: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    props = cell._tc.get_or_add_tcPr()  # type: ignore[attr-defined]
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    props.append(shading)


def _borders(table: object, *, inner: bool) -> None:
    """Horizontal hairlines only: under the header and between rows."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    props = table._tbl.tblPr  # type: ignore[attr-defined]
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement(f"w:{side}")
        shown = side in ("bottom", "insideH") and inner
        edge.set(qn("w:val"), "single" if shown else "nil")
        if shown:
            edge.set(qn("w:sz"), "4")
            edge.set(qn("w:color"), RULE)
        borders.append(edge)
    props.append(borders)


def set_look(doc: Doc) -> None:
    """Margins, the body font and the heading styles of the summary."""
    from docx.oxml.ns import qn
    from docx.shared import Cm

    for section in doc.sections:
        section.left_margin = section.right_margin = Cm(2.2)
        section.top_margin = section.bottom_margin = Cm(2.0)
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = INK
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15
    for name, size, before in (
        ("Title", 24, 0),
        ("Heading 1", 15, 18),
        ("Heading 2", 12, 12),
    ):
        style = doc.styles[name]
        style.font.name = FONT
        fonts = style.element.rPr.rFonts
        for theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{theme}"), None)
        style.font.size = Pt(size)
        style.font.bold = name != "Title"
        style.font.color.rgb = INK if name != "Heading 2" else ACCENT
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_with_next = True


def lead(doc: Doc, text: str) -> None:
    """The headline sentence: larger, ink."""
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(12)
    run = paragraph.add_run(text)
    run.font.size = Pt(13)


def muted(doc: Doc, text: str) -> None:
    """A quiet line: the run's date, a source note."""
    run = doc.add_paragraph().add_run(text)
    run.font.size = Pt(9.5)
    run.font.color.rgb = MUTED


def tiles(doc: Doc, figures: Sequence[tuple[str, str, str]]) -> None:
    """Key figures in a row: (value, label, detail) per tile."""
    grid = doc.add_table(rows=1, cols=len(figures))
    grid.autofit = False
    _borders(grid, inner=False)
    for cell, (value, label, detail) in zip(grid.rows[0].cells, figures, strict=True):
        _shade(cell, TILE_FILL)
        top = cell.paragraphs[0]
        top.paragraph_format.space_before = Pt(6)
        top.paragraph_format.space_after = Pt(0)
        run = top.add_run(value)
        run.bold = True
        run.font.size = Pt(20)
        run.font.color.rgb = ACCENT
        middle = cell.add_paragraph()
        middle.paragraph_format.space_after = Pt(0)
        run = middle.add_run(label)
        run.font.size = Pt(9)
        run.bold = True
        if detail:
            bottom = cell.add_paragraph()
            bottom.paragraph_format.space_after = Pt(6)
            run = bottom.add_run(detail)
            run.font.size = Pt(8.5)
            run.font.color.rgb = MUTED
        else:
            middle.paragraph_format.space_after = Pt(6)
    doc.add_paragraph()


def clean_table(
    doc: Doc,
    headers: Sequence[str],
    rows: Iterable[Sequence[str]],
    *,
    numeric_from: int = 1,
) -> None:
    """A light table: shaded bold header, hairlines between rows, numbers
    aligned right from column ``numeric_from``."""
    grid = doc.add_table(rows=1, cols=len(headers))
    _borders(grid, inner=True)
    for index, (cell, name) in enumerate(zip(grid.rows[0].cells, headers, strict=True)):
        _shade(cell, HEADER_FILL)
        cell.text = name
        run = cell.paragraphs[0].runs[0]
        run.bold = True
        if index >= numeric_from:
            cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for row in rows:
        cells = grid.add_row().cells
        for index, (cell, value) in enumerate(zip(cells, row, strict=True)):
            cell.text = value
            if index >= numeric_from:
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for row in grid.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_before = Pt(3)
                paragraph.paragraph_format.space_after = Pt(3)
                for run in paragraph.runs:
                    run.font.size = Pt(9)
    doc.add_paragraph()
