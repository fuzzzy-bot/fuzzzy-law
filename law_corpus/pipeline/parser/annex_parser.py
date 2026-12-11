"""
Read the annexes (დანართი) printed after a law's articles on matsne.gov.ge.

An annex starts at its label ("დანართი №2") and runs to the next annex label,
a heading matsne marks as an article, or the end of the document. matsne marks the label with the ``danartixml``
class, or with a document-part anchor on older pages; a short paragraph that
holds nothing but such a label is read as one too. Inside an annex every line
of text is kept as printed, amendment notes aside, and a table is read row by
row: each cell keeps its own lines, cells that span rows or columns are given
to every row and column they cover, and each column is labelled from the
table's header rows. A row of bare column numbers (1, 2, 3 …) under the header
is left out of the labels; a row that is one cell across the whole table is a
section heading for the rows under it.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from bs4 import Tag

from pipeline.models.legal_annex import AnnexBlock, AnnexRow, AnnexTable, LegalAnnex
from pipeline.utils.georgian_text import normalise_superscripts

_SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_BLOCK_TAGS = ["p", "div", "td", "table"]

# "დანართი №2", "დანართი N 3", "დანართი №1¹", "[დანართი №4 (ამოღებულია)]", "დანართი".
ANNEX_LABEL_RE = re.compile(
    r"^\[?\s*დანართი\s*(?:(?:№|N)\s*(\d+[" + _SUP + r"]*))?\s*(.*?)\]?$",
    re.UNICODE,
)
# A label standing alone, without matsne's mark: a number is required and only
# a bracketed note may follow it ("დანართი №1 (ამოღებულია)").
_BARE_LABEL_RE = re.compile(
    r"^\[?\s*დანართი\s*(?:№|N)\s*\d+[" + _SUP + r"]*\s*(?:\([^)]*\))?\s*\]?$",
    re.UNICODE,
)
ANNEX_CLASSES = {"danartixml"}
# A row's own number in its first column: "1", "12.", "1¹", "3.2".
_ROW_NUMBER_RE = re.compile(r"^\d+[" + _SUP + r"]*(?:\.\d+[" + _SUP + r"]*)*\.?$")
REPEALED_WORDS = ("ამოღებულია", "ძალადაკარგულია")

TextOf = Callable[[Tag], str]


def is_annex_label(text: str, classes: set[str] | frozenset[str], anchored: bool) -> bool:
    """Whether a line of a matsne page is the label that opens an annex."""
    if len(text) > 200:
        return False
    if classes & ANNEX_CLASSES or anchored:
        return bool(ANNEX_LABEL_RE.match(text)) and text.lstrip("[ ").startswith("დანართი")
    return bool(_BARE_LABEL_RE.match(text))


def _is_leaf(el: Tag) -> bool:
    return el.find(_BLOCK_TAGS) is None and el.find_parent("p") is None


def _could_be_label(el: Tag) -> bool:
    """Cheap test before reading an element's text: may it be an annex label?"""
    if el.name not in ("p", "div") or el.find_parent("table") is not None:
        return False
    classes = {c.lower() for c in (el.get("class") or [])}
    if classes & ANNEX_CLASSES:
        return True
    if not _is_leaf(el):
        return False
    return el.get_text()[:40].lstrip("  \n\t[").startswith("დანართ")


def label_of(el: Tag, text_of: TextOf) -> str | None:
    """The annex label text when ``el`` opens an annex, else ``None``."""
    if not _could_be_label(el):
        return None
    classes = {c.lower() for c in (el.get("class") or [])}
    anchored = el.find("a", class_="oldStyleDocumentPart") is not None
    text = text_of(el)
    return text if text and is_annex_label(text, classes, anchored) else None


def cell_lines(cell: Tag, text_of: TextOf) -> list[str]:
    """A table cell's lines as printed: each paragraph in it, or the cell's own text."""
    leaves = [el for el in cell.find_all(["p", "div", "td"]) if _is_leaf(el)]
    if not leaves:
        text = text_of(cell)
        return [text] if text else []
    return [text for el in leaves if (text := text_of(el))]


def _span(value: object) -> int:
    """A rowspan or colspan attribute as a count; anything unreadable is 1."""
    text = str(value or "1").strip()
    return max(1, min(int(text), 1000)) if text.isdigit() else 1


def _own_rows(table: Tag) -> list[Tag]:
    return [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]


def read_table(table: Tag, text_of: TextOf, caption: str | None = None) -> AnnexTable:
    """One table, row by row, with column labels from its header rows."""
    # Lay the cells out on a grid; a spanning cell fills every slot it covers.
    grid: list[dict[int, int]] = []
    cells: list[list[str]] = []
    carried: dict[int, list[int]] = {}               # column -> [cell index, rows left]
    for tr in _own_rows(table):
        row = {column: index for column, (index, _) in carried.items()}
        for column in list(carried):
            carried[column][1] -= 1
            if carried[column][1] <= 0:
                del carried[column]
        column = 0
        for td in tr.find_all(["td", "th"], recursive=False):
            while column in row:
                column += 1
            across = _span(td.get("colspan"))
            down = _span(td.get("rowspan"))
            index = len(cells)
            cells.append(cell_lines(td, text_of))
            for offset in range(across):
                row[column + offset] = index
                if down > 1:
                    carried[column + offset] = [index, down - 1]
            column += across
        grid.append(row)

    width = max((max(r) + 1 for r in grid if r), default=0)
    lines = [line for cell in cells for line in cell]

    def text(index: int) -> str:
        return "\n".join(cells[index])

    def distinct(row: dict[int, int]) -> list[int]:
        seen: list[int] = []
        for col in sorted(row):
            if row[col] not in seen:
                seen.append(row[col])
        return seen

    def is_numbering(row: dict[int, int]) -> bool:
        values = [text(i).strip() for i in distinct(row)]
        return len(values) >= 3 and values == [str(n) for n in range(1, len(values) + 1)]

    def is_section(row: dict[int, int]) -> bool:
        ids = distinct(row)
        return len(ids) == 1 and len(row) == width and width > 1 and bool(text(ids[0]).strip())

    def first_text(row: dict[int, int]) -> str:
        return text(row[min(row)]).strip() if row else ""

    first_data = next(
        (n for n, row in enumerate(grid)
         if row and not is_numbering(row) and not is_section(row)
         and _ROW_NUMBER_RE.match(first_text(row))),
        None,
    )
    if first_data is None:
        first_data = 1 if len(grid) > 1 else 0
    header = [row for row in grid[:first_data] if not is_numbering(row) and not is_section(row)]

    labels: list[str] = []
    for col in range(width):
        parts: list[str] = []
        for row in header:
            if col in row:
                label = " ".join(cells[row[col]]).strip()
                if label and (not parts or parts[-1] != label):
                    parts.append(label)
        labels.append(" / ".join(parts) or str(col + 1))
    # Adjacent columns under one label are one column (a cell spanning two slots).
    groups: list[tuple[str, list[int]]] = []
    for col, label in enumerate(labels):
        if groups and groups[-1][0] == label:
            groups[-1][1].append(col)
        else:
            groups.append((label, [col]))

    rows: list[AnnexRow] = []
    section: str | None = None
    for position, row in enumerate(grid):
        if not row or is_numbering(row):
            continue
        if is_section(row):
            section = " ".join(cells[distinct(row)[0]]).strip()
            continue
        if position < first_data:
            continue
        values: list[str] = []
        for _, cols in groups:
            ids: list[int] = []
            for col in cols:
                if col in row and row[col] not in ids:
                    ids.append(row[col])
            values.append("\n".join(text(i) for i in ids if text(i)))
        if not any(values):
            continue
        number = first_text(row)
        rows.append(AnnexRow(
            number=number if _ROW_NUMBER_RE.match(number) else None,
            section=section,
            cells=values,
        ))
    return AnnexTable(caption=caption, columns=[g[0] for g in groups], rows=rows, lines=lines)


def annex_norm(number: str | None, position: int) -> str:
    """Lookup form of an annex number: "2", "1-1"; the position when unnumbered."""
    if not number:
        return str(position)
    return normalise_superscripts(number)


def read_annexes(
    root: Tag,
    document_id: str,
    code_name: str,
    text_of: TextOf,
    is_note: Callable[[str], bool],
    is_marked_article: Callable[[Tag], bool] = lambda el: False,
) -> list[LegalAnnex]:
    """Every annex on the page, in order, with its text lines and tables.

    An annex ends at the next annex label, at a heading matsne marks as an
    article (``is_marked_article``) or at the end of the document.
    """
    annexes: list[LegalAnnex] = []
    current: LegalAnnex | None = None
    last_line: str | None = None
    read_tables: list[Tag] = []

    def inside_read_table(el: Tag) -> bool:
        parent = el.find_parent("table")
        while parent is not None:
            if any(parent is t for t in read_tables):
                return True
            parent = parent.find_parent("table")
        return False

    for el in root.find_all(_BLOCK_TAGS):
        if current is None or el.name in ("p", "div"):
            label = label_of(el, text_of)
            if label is not None:
                m = ANNEX_LABEL_RE.match(label)
                number = m.group(1) if m else None
                rest = (m.group(2) if m else "").strip()
                norm = annex_norm(number, len(annexes) + 1)
                current = LegalAnnex(
                    annex_id=f"{document_id}.annex_{norm}",
                    document_id=document_id,
                    code_name=code_name,
                    annex_number=f"დანართი №{number}" if number else "დანართი",
                    annex_norm=norm,
                    title=rest if rest and not rest.startswith("(") else None,
                    is_repealed=any(w in label for w in REPEALED_WORDS),
                    matsne_anchor=(a.get("name") if (a := el.find(
                        "a", class_="oldStyleDocumentPart")) else None),
                )
                annexes.append(current)
                last_line = None
                continue
        if current is None or inside_read_table(el):
            continue
        if el.name in ("p", "div") and is_marked_article(el):
            current = None
            continue
        if el.name == "table":
            current.blocks.append(AnnexBlock(kind="table", table=read_table(el, text_of, last_line)))
            read_tables.append(el)
            last_line = None
            continue
        if el.name == "td" or not _is_leaf(el):
            continue
        text = text_of(el)
        if not text or is_note(text):
            continue
        current.blocks.append(AnnexBlock(kind="text", text=text))
        last_line = text
        if current.title is None and not any(b.kind == "table" for b in current.blocks):
            if text.strip("() ").startswith(REPEALED_WORDS):
                current.is_repealed = True
            else:
                current.title = text
    # Keep the first of two annexes with one number; a later one gets a suffix.
    seen: dict[str, int] = {}
    for annex in annexes:
        seen[annex.annex_id] = seen.get(annex.annex_id, 0) + 1
        if seen[annex.annex_id] > 1:
            annex.annex_id = f"{annex.annex_id}.{seen[annex.annex_id]}"
    return annexes
