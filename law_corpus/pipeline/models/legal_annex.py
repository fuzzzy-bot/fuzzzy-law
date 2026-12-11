"""
Model for an annex (დანართი) of a law: lists and tables printed after the
articles, such as the drug quantity table of the narcotics law.

Every text is kept exactly as matsne prints it. A table keeps each cell's
own lines; a row pairs each cell with its column, whose label is the table's
header cells for that column joined with " / ".
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class AnnexRow(BaseModel):
    """One row of an annex table."""

    number: Optional[str] = Field(
        default=None, description="The row's own number as printed in its first column."
    )
    section: Optional[str] = Field(
        default=None, description="The section heading row this row stands under, if any."
    )
    cells: list[str] = Field(
        default_factory=list, description="One text per column, as printed (lines joined by newline).",
    )


class AnnexTable(BaseModel):
    """A table inside an annex."""

    caption: Optional[str] = Field(
        default=None, description="The text line printed just above the table, if any."
    )
    columns: list[str] = Field(default_factory=list, description="Column labels from the header.")
    rows: list[AnnexRow] = Field(default_factory=list)
    lines: list[str] = Field(
        default_factory=list,
        description="Every line of every cell in page order, header included.",
    )


class AnnexBlock(BaseModel):
    """A piece of an annex in reading order: a line of text or a table."""

    kind: Literal["text", "table"]
    text: Optional[str] = None
    table: Optional[AnnexTable] = None


class LegalAnnex(BaseModel):
    """One annex of a law, as printed after its articles."""

    annex_id: str = Field(..., description="'<document_id>.annex_<norm>'")
    document_id: str
    code_name: str
    annex_number: str = Field(..., description="As printed, e.g. 'დანართი №2'.")
    annex_norm: str = Field(..., description="Lookup form of the number: '2', '1-1'.")
    title: Optional[str] = None
    blocks: list[AnnexBlock] = Field(default_factory=list)
    is_repealed: bool = False
    matsne_anchor: Optional[str] = None

    @property
    def lines(self) -> list[str]:
        """Every line of the annex in page order: text lines and table cell lines."""
        out: list[str] = []
        for block in self.blocks:
            if block.kind == "text" and block.text:
                out.append(block.text)
            elif block.table is not None:
                out.extend(block.table.lines)
        return out

    @property
    def content_ka(self) -> str:
        return "\n".join(self.lines)

    @property
    def tables(self) -> list[AnnexTable]:
        return [b.table for b in self.blocks if b.table is not None]
