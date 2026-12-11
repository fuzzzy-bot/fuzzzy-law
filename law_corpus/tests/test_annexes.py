"""Annexes (დანართი): read from the page, stored row by row, checked against the page."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_article_store  # noqa: E402
import verify_article_store  # noqa: E402

from pipeline.models.legal_document import LegalDocument  # noqa: E402
from pipeline.models.scrape_result import ContentFormat, ScrapeResult  # noqa: E402
from pipeline.parser.annex_parser import is_annex_label  # noqa: E402
from pipeline.parser.html_parser import HtmlLegalParser  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "matsne_annex_layout.html"
DOC = "test_law"


def _parse(html: str | None = None) -> LegalDocument:
    content = (html or FIXTURE.read_text("utf-8")).encode("utf-8")
    result = ScrapeResult(
        url="https://matsne.gov.ge/ka/document/view/1", document_id=DOC, content=content,
        content_format=ContentFormat.HTML, encoding="utf-8",
    )
    return HtmlLegalParser().parse(result, {
        "document_id": DOC, "title_ka": "საცდელი კანონი",
        "url": "https://matsne.gov.ge/ka/document/view/1",
        "publication_id": "12", "version_date": "2026-06-24",
        "scraped_at": "2026-06-25T01:17:00Z", "content_hash": "h",
    })


def _store(tmp_path: Path, html: str | None = None) -> Path:
    parsed = tmp_path / "parsed"
    parsed.mkdir(exist_ok=True)
    (parsed / f"{DOC}.json").write_text(
        _parse(html).model_dump_json(exclude={"raw_html", "raw_text"}), encoding="utf-8")
    out = tmp_path / "article_store.db"
    build_article_store.build(parsed, out)
    return out


@pytest.fixture()
def pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(verify_article_store, "SPOT_CHECKS", [])
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / f"{DOC}.html").write_text(FIXTURE.read_text("utf-8"), encoding="utf-8")
    return raw


# ── Reading the page ─────────────────────────────────────────


def test_annex_text_is_not_glued_onto_the_last_article() -> None:
    doc = _parse()
    assert [a.article_number for a in doc.articles] == ["მუხლი 1", "მუხლი 2"]
    assert doc.articles[-1].content_ka == "ეს კანონი ამოქმედდეს გამოქვეყნებისთანავე."


def test_numbered_paragraph_written_as_a_bare_div_is_article_text() -> None:
    first = _parse().articles[0]
    assert "2. ოდენობები განისაზღვრება ამ კანონის №2 დანართით." in first.content_ka
    assert [p.number for p in first.paragraphs] == ["1", "2"]


def test_annexes_are_read_in_order_with_numbers_and_removal() -> None:
    annexes = _parse().annexes
    assert [(a.annex_id, a.annex_number, a.is_repealed) for a in annexes] == [
        ("test_law.annex_1", "დანართი №1", True),
        ("test_law.annex_2", "დანართი №2", False),
    ]
    assert annexes[1].matsne_anchor == "part_4"
    assert annexes[1].title == "საცდელ ნივთიერებათა ოდენობების ნუსხა"


def test_table_rows_pair_each_cell_with_its_column_and_section() -> None:
    table = _parse().annexes[1].tables[0]
    assert table.caption == "საცდელ ნივთიერებათა ოდენობების ნუსხა"
    assert table.columns == [
        "№", "დასახელება", "ოდენობა (გრამებში) / მცირე", "ოდენობა (გრამებში) / დიდი",
        "ოდენობა (გრამებში) / განსაკუთრებით დიდი",
    ]
    rows = {row.number: row for row in table.rows}
    assert list(rows) == ["1", "2", "3", "4"]          # column numbers 1..5 are not a row
    assert rows["2"].cells == ["2", "ბეტანის ფისი", "0,05", "0,5", "5"]
    assert rows["2"].section == "საცდელი საშუალებები"
    assert rows["4"].section == "საცდელი ნივთიერებები"
    assert rows["3"].cells[1:] == ["გამანი\n− მშრალი\n− ნედლი", "5\n10", "70\n140", "250\n500"]


def test_annex_keeps_its_notes_and_skips_amendment_lines() -> None:
    lines = _parse().annexes[1].lines
    assert "შენიშვნები:" in lines
    assert "2. ოდენობები მოცემულია შემავსებლების გარეშე." in lines
    assert not any("ვებგვერდი" in line for line in lines)


def test_annex_label_needs_the_word_and_a_number_when_unmarked() -> None:
    assert is_annex_label("დანართი №3", frozenset(), anchored=False)
    assert is_annex_label("დანართი №1 (ამოღებულია)", frozenset(), anchored=False)
    assert is_annex_label("დანართი", frozenset({"danartixml"}), anchored=False)
    assert not is_annex_label("დანართი №2-ით განსაზღვრული ოდენობა", frozenset(), anchored=False)
    assert not is_annex_label("დანართი", frozenset(), anchored=False)


def test_a_marked_article_after_an_annex_is_read_again() -> None:
    html = FIXTURE.read_text("utf-8").replace(
        '<p class="abzacixml">შენიშვნები:</p>',
        '<p class="muxlixml"><a class="oldStyleDocumentPart" name="part_9">მუხლი 3. '
        'გარდამავალი დებულება</a></p><p class="abzacixml">1. ტექსტი.</p>'
        '<p class="abzacixml">შენიშვნები:</p>',
    )
    doc = _parse(html)
    assert [a.article_number for a in doc.articles][-1] == "მუხლი 3"
    assert "შენიშვნები:" not in doc.annexes[1].lines


# ── The store ────────────────────────────────────────────────


def test_store_holds_annexes_rows_and_a_row_index(tmp_path: Path) -> None:
    conn = sqlite3.connect(_store(tmp_path))
    conn.row_factory = sqlite3.Row
    annex = conn.execute("SELECT * FROM annexes WHERE annex_norm = '2'").fetchone()
    assert annex["annex_number"] == "დანართი №2" and annex["row_count"] == 4
    assert annex["official_url"] == "https://matsne.gov.ge/ka/document/view/1#part_4"
    assert annex["version_date"] == "2026-06-24"
    assert "ბეტანის ფისი" in annex["content_ka"]
    row = conn.execute(
        "SELECT r.* FROM annex_rows_fts f JOIN annex_rows r ON r.row_id = f.row_id "
        "WHERE annex_rows_fts MATCH 'ბეტანის'").fetchone()
    assert row["row_id"] == "test_law.annex_2.t1.r2" and row["row_number"] == "2"
    assert json.loads(row["cells_json"])[3] == {
        "column": "ოდენობა (გრამებში) / დიდი", "text": "0,5"}
    assert conn.execute("SELECT COUNT(*) FROM annexes").fetchone()[0] == 2


# ── Checking against the page ────────────────────────────────


def test_store_built_from_the_page_passes(tmp_path: Path, pages: Path) -> None:
    report = verify_article_store.verify(_store(tmp_path), pages)
    assert report["failures"] == []
    info = report["codes"][DOC]
    assert info["annexes"] == 2 and info["annexes_on_matsne"] == 2
    assert info["annex_rows"] == 4 and report["annex_rows_total"] == 4


def test_annex_row_that_differs_from_the_page_fails(tmp_path: Path, pages: Path) -> None:
    store = _store(tmp_path)
    conn = sqlite3.connect(store)
    conn.execute("UPDATE annexes SET content_ka = replace(content_ka, 'ბეტანის ფისი', "
                 "'ბეტანის ფისი და ზეთი') WHERE annex_norm = '2'")
    conn.commit()
    conn.close()
    report = verify_article_store.verify(store, pages)
    assert report["codes"][DOC]["annex_lines_not_word_for_word"] >= 1
    assert any("stored annex lines differ" in f for f in report["failures"])


def test_annex_missing_from_the_store_fails(tmp_path: Path, pages: Path) -> None:
    store = _store(tmp_path)
    conn = sqlite3.connect(store)
    conn.execute("DELETE FROM annexes WHERE annex_norm = '2'")
    conn.commit()
    conn.close()
    report = verify_article_store.verify(store, pages)
    assert any("the page has 2 annexes, the store 1" in f for f in report["failures"])
    assert any("lines of the matsne text are not in the store" in f for f in report["failures"])


def test_annex_table_cells_do_not_count_as_article_headings(tmp_path: Path, pages: Path) -> None:
    html = FIXTURE.read_text("utf-8").replace("<p>დელტანი</p>", "<p>მუხლი 9. დელტანი</p>")
    (pages / f"{DOC}.html").write_text(html, encoding="utf-8")
    report = verify_article_store.verify(_store(tmp_path, html), pages)
    assert report["failures"] == []
    assert report["codes"][DOC]["headings_on_matsne"] == 2
