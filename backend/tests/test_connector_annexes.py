"""
Annexes (დანართი) through the connector: get_annex, annex rows in search_law,
the search/fetch pair, the MCP tool and the REST mirror.

The rows are copied from annex No. 2 of the narcotics law on matsne.gov.ge
(document 1670322), with the annex's own notes, in the store layout of
law_corpus/scripts/build_article_store.py (schema version 3).
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from app.routes.connector_mcp import build_connector_mcp_server
from tests.conftest import build_connector_article_store

# Same annex schema as law_corpus/scripts/build_article_store.py.
_ANNEX_DDL = """
CREATE TABLE annexes (annex_id TEXT PRIMARY KEY, document_id TEXT NOT NULL,
    code_name TEXT NOT NULL, annex_number TEXT NOT NULL, annex_norm TEXT NOT NULL, title TEXT,
    position INTEGER NOT NULL, content_ka TEXT NOT NULL, blocks_json TEXT NOT NULL,
    row_count INTEGER NOT NULL, is_repealed INTEGER NOT NULL DEFAULT 0, matsne_anchor TEXT,
    official_url TEXT NOT NULL, version_date TEXT);
CREATE TABLE annex_rows (row_id TEXT PRIMARY KEY, annex_id TEXT NOT NULL,
    document_id TEXT NOT NULL, table_index INTEGER NOT NULL, row_index INTEGER NOT NULL,
    row_number TEXT, section TEXT, cells_json TEXT NOT NULL, row_text TEXT NOT NULL);
CREATE VIRTUAL TABLE annex_rows_fts USING fts5(row_id UNINDEXED, section, row_text);
"""

LAW = (
    "ნარკოტიკული საშუალებების, ფსიქოტროპული ნივთიერებების, პრეკურსორებისა და "
    "ნარკოლოგიური დახმარების შესახებ"
)
URL = "https://matsne.gov.ge/ka/document/view/1670322"
COLUMNS = [
    "№", "მცენარის, ნივთიერებისა და პრეპარატის დასახელება", "ოდენობა (გრამებში) / მცირე",
    "ოდენობა (გრამებში) / დიდი", "ოდენობა (გრამებში) / განსაკუთრებით დიდი",
]
SECTION = "ნარკოტიკული საშუალებები"
ROWS = [
    ["1", "ალილპროდინი", "-", "1", "1"],
    ["76", "კანაფის ფისი", "0,05", "0,5", "5"],
    ["92", "მარიხუანა\n− გამომშრალი\n− ნედლი", "5\n10", "70\n140", "250\n500"],
]
TITLE = (
    "უკანონო მფლობელობიდან ან ბრუნვიდან ამოღებული ნარკოტიკული საშუალებებისა და "
    "ფსიქოტროპული ნივთიერებების მცირე , დიდი და განსაკუთრებით დიდი ოდენობების ნუსხა"
)
NOTES = [
    "შენიშვნები:",
    "1. ამ ნუსხის ცხრილის მე-3, მე-4 და მე-5 ვერტიკალურ გრაფებში ნაჩვენები ოდენობები "
    "განისაზღვრება შემდეგნაირად:",
    "ა) მე-3 ვერტიკალურ გრაფაში მითითებულ ოდენობამდე (მითითებული ოდენობის ჩათვლით) "
    "ითვლება მცირე ოდენობად;",
]


def add_narcotics_annex(path) -> None:
    """Add the narcotics law and annex No. 2 (three of its rows) to a store."""
    conn = sqlite3.connect(path)
    conn.executescript(_ANNEX_DDL)
    conn.execute(
        "INSERT INTO codes (document_id, code_name, title_en, document_number, source_url, "
        "article_count) VALUES (?, ?, ?, ?, ?, ?)",
        ("narcotics_law", LAW, None, "6245-Iს", URL, 40))
    table = {"caption": TITLE, "columns": COLUMNS,
             "rows": [{"number": r[0], "section": SECTION, "cells": r} for r in ROWS],
             "lines": [line for r in ROWS for cell in r for line in cell.split("\n")]}
    blocks = [{"kind": "text", "text": TITLE}, {"kind": "table", "table": table},
              *({"kind": "text", "text": n} for n in NOTES)]
    conn.execute(
        "INSERT INTO annexes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("narcotics_law.annex_2", "narcotics_law", LAW, "დანართი №2", "2", TITLE, 2,
         "\n".join([TITLE, *table["lines"], *NOTES]), json.dumps(blocks, ensure_ascii=False),
         len(ROWS), 0, "part_57", f"{URL}#part_57", "2026-11-25"))
    conn.execute(
        "INSERT INTO annexes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("narcotics_law.annex_1", "narcotics_law", LAW, "დანართი №1", "1", "სია I", 1,
         "სია I", json.dumps([{"kind": "text", "text": "სია I"}]), 0, 0, "part_58",
         f"{URL}#part_58", "2026-11-25"))
    for n, row in enumerate(ROWS, start=1):
        row_id = f"narcotics_law.annex_2.t1.r{n}"
        cells = [{"column": c, "text": t} for c, t in zip(COLUMNS, row, strict=True)]
        text = "\n".join(row)
        conn.execute("INSERT INTO annex_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (row_id, "narcotics_law.annex_2", "narcotics_law", 1, n, row[0], SECTION,
                      json.dumps(cells, ensure_ascii=False), text))
        conn.execute("INSERT INTO annex_rows_fts VALUES (?, ?, ?)", (row_id, SECTION, text))
    conn.commit()
    conn.close()


@pytest.fixture
def annex_service(tmp_path, monkeypatch):
    from app.services import connector_rate_limiter
    from app.services import law_connector_service as module
    from app.services.article_store_service import ArticleStoreService

    monkeypatch.setattr(connector_rate_limiter, "_limiter",
                        connector_rate_limiter.SlidingWindowLimiter())
    path = build_connector_article_store(tmp_path / "store.db")
    add_narcotics_annex(path)
    service = module.LawConnectorService(store=ArticleStoreService(db_path=path))
    monkeypatch.setattr(module, "_connector_service", service)
    return service


class TestGetAnnex:
    def test_lists_a_laws_annexes(self, annex_service):
        result = annex_service.get_annex("narcotics_law")
        assert result.found and result.code_name == LAW
        assert [a.annex_number for a in result.annexes] == ["დანართი №1", "დანართი №2"]
        assert result.annexes[1].row_count == 3
        assert result.annexes[1].source_url == f"{URL}#part_57"

    @pytest.mark.parametrize("asked", ["2", "№2", "დანართი №2", "N 2"])
    def test_reads_one_annex_with_its_notes_and_rows(self, annex_service, asked):
        result = annex_service.get_annex("narcotics_law", asked)
        assert result.found and result.annex.annex_number == "დანართი №2"
        assert "ითვლება მცირე ოდენობად" in result.annex.text
        assert "[table 1: 3 rows]" in result.annex.text
        assert result.annex.tables[0].columns == COLUMNS
        assert result.annex.version_date == "2026-11-25"
        assert result.total_rows == 3 and [r.row_number for r in result.rows] == ["1", "76", "92"]

    def test_finds_a_row_by_the_annexs_own_words(self, annex_service):
        result = annex_service.get_annex("narcotics_law", query="კანაფის ფისი")
        assert result.found and result.annex.annex_number == "დანართი №2"
        row = result.rows[0]
        assert row.row_number == "76" and row.section == SECTION
        assert [(c.column, c.text) for c in row.cells][2:] == [
            ("ოდენობა (გრამებში) / მცირე", "0,05"),
            ("ოდენობა (გრამებში) / დიდი", "0,5"),
            ("ოდენობა (გრამებში) / განსაკუთრებით დიდი", "5"),
        ]
        assert row.id == "annex:narcotics_law:2"
        assert "notes" in result.message

    def test_keeps_the_lines_inside_a_cell(self, annex_service):
        row = annex_service.get_annex("narcotics_law", "2", query="მარიხუანა").rows[0]
        assert row.cells[2].text == "5\n10"

    def test_everyday_word_not_in_the_annex_says_to_use_its_words(self, annex_service):
        result = annex_service.get_annex("narcotics_law", query="ჰაშიში")
        assert not result.found and "კანაფის ფისი" in result.message

    def test_pages_through_rows(self, annex_service):
        result = annex_service.get_annex("narcotics_law", "2", offset=1, limit=1)
        assert [r.row_number for r in result.rows] == ["76"]
        assert "offset=2" in result.message

    def test_unknown_annex_names_the_ones_held(self, annex_service):
        result = annex_service.get_annex("narcotics_law", "7")
        assert not result.found and "დანართი №1, დანართი №2" in result.message

    def test_law_without_annexes(self, annex_service):
        result = annex_service.get_annex("labour_code")
        assert not result.found and "No annex" in result.message

    def test_store_without_annex_tables(self, connector_service):
        result = connector_service.get_annex("labour_code")
        assert not result.found
        assert all(c.annex_count == 0 for c in connector_service.list_codes().codes)


class TestAnnexesElsewhere:
    def test_coverage_page_names_the_annexes(self, annex_service):
        from app.services.connector_coverage_page import render_coverage_page

        page = render_coverage_page(
            annex_service.get_coverage(), annex_service.legal_aid(), "https://example.test")
        assert "2 annexes" in page

    def test_counts_in_list_codes_and_coverage(self, annex_service):
        counts = {c.code: c.annex_count for c in annex_service.list_codes().codes}
        assert counts["narcotics_law"] == 2 and counts["labour_code"] == 0
        laws = {law.code: law for law in annex_service.get_coverage().laws}
        assert laws["narcotics_law"].annex_count == 2

    def test_search_law_finds_annex_rows_for_an_everyday_word(self, annex_service):
        result = annex_service.search_law("ჰაშიში რამდენი გრამია მცირე ოდენობა")
        assert "კანაფის ფისი" in result.also_searched
        assert result.found
        assert result.annex_rows[0].row_number == "76"

    def test_search_and_fetch_pair(self, annex_service):
        items = annex_service.search("კანაფის ფისი").results
        assert any(item.id == "annex:narcotics_law:2" for item in items)
        fetched = annex_service.fetch("annex:narcotics_law:2")
        assert fetched.url == f"{URL}#part_57"
        assert "[table 1] 76 | კანაფის ფისი | 0,05 | 0,5 | 5" in fetched.text
        assert "ითვლება მცირე ოდენობად" in fetched.text
        assert annex_service.fetch("annex:narcotics_law:9") is None


class TestAnnexOverTheWire:
    async def test_mcp_tool(self, annex_service):
        async with Client(build_connector_mcp_server(annex_service)) as client:
            result = await client.call_tool(
                "get_annex", {"code": "narcotics_law", "annex": 2, "query": "კანაფის ფისი"})
        assert not result.is_error, result.content
        data = result.structured_content
        assert json.loads(result.content[0].text) == data
        assert data["rows"][0]["cells"][3] == {"column": "ოდენობა (გრამებში) / დიდი",
                                               "text": "0,5"}

    def test_rest_mirror(self, annex_service):
        from app.connector_main import create_connector_app

        with TestClient(create_connector_app()) as client:
            response = client.get("/api/v1/connector/annexes",
                                  params={"code": "narcotics_law", "query": "კანაფის ფისი"})
        assert response.status_code == 200
        assert response.json()["rows"][0]["row_number"] == "76"
