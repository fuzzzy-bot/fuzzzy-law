#!/usr/bin/env python3
"""
Build the deterministic article store (SQLite + FTS5) from parsed law JSON.

Pipeline output step: reads data/georgian_laws/parsed/*.json (produced by the
existing parse step) and writes data/georgian_laws/article_store.db — the
backend's exact-lookup grounding source (mechanism A of the grounding plan).

The DB is opened read-only (immutable) by the backend, so it is built with
journal_mode=DELETE — no WAL sidecar files that would break a read-only mount.

Schema version 2 (PRAGMA user_version) adds provenance columns at the end of
``codes`` and ``articles`` — matsne version date, publication number, versioned
URL, retrieval time, the article's real matsne anchor, and whether a row is a
future wording not yet in force. Readers that select columns by name keep
working on both versions.

Schema version 3 adds a law's annexes (დანართი): ``annexes`` holds each annex
with its text in page order, ``annex_rows`` each row of its tables with the
cells paired to their columns, and ``annex_rows_fts`` searches the rows.

Usage:
    python scripts/build_article_store.py [--parsed-dir DIR] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PARSED_DIR = PROJECT_DIR / "data" / "georgian_laws" / "parsed"
DEFAULT_OUT = PROJECT_DIR / "data" / "georgian_laws" / "article_store.db"

SCHEMA = """
CREATE TABLE codes (
    document_id   TEXT PRIMARY KEY,
    code_name     TEXT NOT NULL,
    title_en      TEXT,
    document_number TEXT,
    source_url    TEXT NOT NULL,
    article_count INTEGER NOT NULL,
    publication_id TEXT,                   -- matsne consolidated publication number
    version_date  TEXT,                    -- ISO date of that consolidated version
    version_url   TEXT,                    -- source_url?publication=N (exact text held)
    retrieved_at  TEXT,                    -- ISO UTC time the page was fetched
    content_sha256 TEXT                    -- hash of the fetched page
);

CREATE TABLE articles (
    article_id    TEXT PRIMARY KEY,
    document_id   TEXT NOT NULL REFERENCES codes(document_id),
    code_name     TEXT NOT NULL,
    article_number TEXT NOT NULL,          -- "მუხლი 48"
    article_norm  TEXT NOT NULL,           -- "48" (bare number, from article_id)
    article_title TEXT,
    book          TEXT,
    part          TEXT,
    chapter       TEXT,
    content_ka    TEXT NOT NULL,
    paragraphs_json TEXT NOT NULL,         -- JSON: [{number, text, sub_points}]
    cross_references_json TEXT NOT NULL,   -- JSON: ["labour_code.article_47", ...]
    article_url   TEXT NOT NULL,           -- source_url#article_<norm>
    is_repealed   INTEGER NOT NULL DEFAULT 0,
    effective_date TEXT,
    in_force      INTEGER NOT NULL DEFAULT 1, -- 0: future wording ("ამოქმედდეს …")
    matsne_anchor TEXT,                    -- in-page anchor on matsne ("part_476")
    official_url  TEXT,                    -- source_url#<matsne_anchor>: opens the article
    version_date  TEXT                     -- the code's consolidated version date
);

CREATE INDEX idx_articles_doc_norm  ON articles(document_id, article_norm);
CREATE INDEX idx_articles_code_norm ON articles(code_name, article_norm);

CREATE VIRTUAL TABLE articles_fts USING fts5(
    article_id UNINDEXED,
    code_name,
    article_number,
    article_title,
    content_ka
);

CREATE TABLE annexes (
    annex_id      TEXT PRIMARY KEY,        -- "narcotics_law.annex_2"
    document_id   TEXT NOT NULL REFERENCES codes(document_id),
    code_name     TEXT NOT NULL,
    annex_number  TEXT NOT NULL,           -- "დანართი №2"
    annex_norm    TEXT NOT NULL,           -- "2"
    title         TEXT,
    position      INTEGER NOT NULL,        -- order on the page, from 1
    content_ka    TEXT NOT NULL,           -- every line in page order, cells included
    blocks_json   TEXT NOT NULL,           -- JSON: [{kind: text|table, text, table}]
    row_count     INTEGER NOT NULL,
    is_repealed   INTEGER NOT NULL DEFAULT 0,
    matsne_anchor TEXT,
    official_url  TEXT NOT NULL,           -- source_url#<matsne_anchor>, else source_url
    version_date  TEXT
);

CREATE INDEX idx_annexes_doc_norm ON annexes(document_id, annex_norm);

CREATE TABLE annex_rows (
    row_id        TEXT PRIMARY KEY,        -- "<annex_id>.t<table>.r<row>"
    annex_id      TEXT NOT NULL REFERENCES annexes(annex_id),
    document_id   TEXT NOT NULL,
    table_index   INTEGER NOT NULL,        -- from 1, in page order
    row_index     INTEGER NOT NULL,        -- from 1 within its table
    row_number    TEXT,                    -- the row's own printed number
    section       TEXT,
    cells_json    TEXT NOT NULL,           -- JSON: [{column, text}]
    row_text      TEXT NOT NULL            -- the cells' text, one per line
);

CREATE INDEX idx_annex_rows_annex ON annex_rows(annex_id, table_index, row_index);

CREATE VIRTUAL TABLE annex_rows_fts USING fts5(
    row_id UNINDEXED,
    section,
    row_text
);
"""


SCHEMA_VERSION = 3

CODE_COLUMNS = (
    "document_id", "code_name", "title_en", "document_number", "source_url",
    "article_count", "publication_id", "version_date", "version_url",
    "retrieved_at", "content_sha256",
)
ANNEX_COLUMNS = (
    "annex_id", "document_id", "code_name", "annex_number", "annex_norm", "title",
    "position", "content_ka", "blocks_json", "row_count", "is_repealed", "matsne_anchor",
    "official_url", "version_date",
)
ANNEX_ROW_COLUMNS = (
    "row_id", "annex_id", "document_id", "table_index", "row_index", "row_number",
    "section", "cells_json", "row_text",
)
ARTICLE_COLUMNS = (
    "article_id", "document_id", "code_name", "article_number", "article_norm",
    "article_title", "book", "part", "chapter", "content_ka", "paragraphs_json",
    "cross_references_json", "article_url", "is_repealed", "effective_date",
    "in_force", "matsne_anchor", "official_url", "version_date",
)


def _insert_sql(table: str, columns: tuple[str, ...]) -> str:
    return (
        f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})"
    )


def _article_norm(article_id: str, article_number: str) -> str:
    """Bare article number used for lookups and the matsne anchor ("259-1" for 259¹)."""
    if "article_" in article_id:
        return article_id.rsplit("article_", 1)[-1].split(".")[0]
    return "".join(ch for ch in article_number if ch.isdigit())


def annex_lines(annex: dict) -> list[str]:
    """Every line of a parsed annex in page order: text lines and table cell lines."""
    lines: list[str] = []
    for block in annex.get("blocks") or []:
        if block.get("kind") == "text" and block.get("text"):
            lines.append(block["text"])
        elif block.get("table"):
            lines.extend(block["table"].get("lines") or [])
    return lines


def _insert_annex(
    conn: sqlite3.Connection, annex: dict, position: int, document_id: str, code_name: str,
    source_url: str, version_date: str | None,
) -> None:
    annex_id = annex["annex_id"]
    anchor = annex.get("matsne_anchor")
    tables = [b["table"] for b in annex.get("blocks") or [] if b.get("table")]
    rows = 0
    for t, table in enumerate(tables, start=1):
        columns = table.get("columns") or []
        for r, row in enumerate(table.get("rows") or [], start=1):
            cells = row.get("cells") or []
            paired = [{"column": columns[i] if i < len(columns) else str(i + 1), "text": text}
                      for i, text in enumerate(cells)]
            row_id = f"{annex_id}.t{t}.r{r}"
            row_text = "\n".join(text for text in cells if text)
            conn.execute(_insert_sql("annex_rows", ANNEX_ROW_COLUMNS), (
                row_id, annex_id, document_id, t, r, row.get("number"), row.get("section"),
                json.dumps(paired, ensure_ascii=False), row_text,
            ))
            conn.execute("INSERT INTO annex_rows_fts VALUES (?, ?, ?)",
                         (row_id, row.get("section") or "", row_text))
            rows += 1
    conn.execute(_insert_sql("annexes", ANNEX_COLUMNS), (
        annex_id, document_id, annex.get("code_name") or code_name, annex["annex_number"],
        annex["annex_norm"], annex.get("title"), position, "\n".join(annex_lines(annex)),
        json.dumps(annex.get("blocks") or [], ensure_ascii=False), rows,
        1 if annex.get("is_repealed") else 0, anchor,
        f"{source_url}#{anchor}" if source_url and anchor else source_url, version_date,
    ))


def build(parsed_dir: Path, out_path: Path) -> dict[str, int]:
    files = sorted(parsed_dir.glob("*.json"))
    if not files:
        raise SystemExit(f"No parsed files found in {parsed_dir}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    conn = sqlite3.connect(out_path)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    stats = {"codes": 0, "articles": 0, "paragraphs": 0, "annexes": 0, "annex_rows": 0}
    for path in files:
        with open(path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        meta = doc.get("metadata", {})
        articles = doc.get("articles", [])
        if not articles:
            print(f"  ⚠ {path.name}: 0 articles — skipped")
            continue

        document_id = meta.get("document_id") or path.stem
        code_name = meta.get("title_ka", "")
        source_url = meta.get("source_url", "")
        publication_id = meta.get("publication_id")
        version_date = meta.get("version_date")
        conn.execute(
            _insert_sql("codes", CODE_COLUMNS),
            (
                document_id,
                code_name,
                meta.get("title_en"),
                meta.get("document_number"),
                source_url,
                len(articles),
                publication_id,
                version_date,
                f"{source_url}?publication={publication_id}" if source_url and publication_id else None,
                meta.get("scraped_at"),
                meta.get("content_hash"),
            ),
        )
        stats["codes"] += 1

        for art in articles:
            norm = _article_norm(art.get("article_id", ""), art.get("article_number", ""))
            paragraphs = art.get("paragraphs") or []
            anchor = art.get("matsne_anchor")
            conn.execute(
                _insert_sql("articles", ARTICLE_COLUMNS),
                (
                    art.get("article_id"),
                    document_id,
                    art.get("code_name") or code_name,
                    art.get("article_number", ""),
                    norm,
                    art.get("article_title"),
                    art.get("book"),
                    art.get("part"),
                    art.get("chapter"),
                    art.get("content_ka") or "",
                    json.dumps(paragraphs, ensure_ascii=False),
                    json.dumps(art.get("cross_references") or [], ensure_ascii=False),
                    f"{source_url}#article_{norm}" if source_url else "",
                    1 if art.get("is_repealed") else 0,
                    art.get("effective_date"),
                    0 if art.get("in_force") is False else 1,
                    anchor,
                    f"{source_url}#{anchor}" if source_url and anchor else source_url,
                    version_date,
                ),
            )
            conn.execute(
                "INSERT INTO articles_fts VALUES (?, ?, ?, ?, ?)",
                (
                    art.get("article_id"),
                    art.get("code_name") or code_name,
                    art.get("article_number", ""),
                    art.get("article_title") or "",
                    art.get("content_ka") or "",
                ),
            )
            stats["articles"] += 1
            stats["paragraphs"] += len(paragraphs)

        for position, annex in enumerate(doc.get("annexes") or [], start=1):
            _insert_annex(conn, annex, position, document_id, code_name, source_url, version_date)
            stats["annexes"] += 1
            stats["annex_rows"] += sum(
                len((b.get("table") or {}).get("rows") or []) for b in annex.get("blocks") or [])

    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--parsed-dir", type=Path, default=DEFAULT_PARSED_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    print(f"Building article store from {args.parsed_dir} → {args.out}")
    stats = build(args.parsed_dir, args.out)
    print(
        f"  ✓ {stats['codes']} codes, {stats['articles']} articles, "
        f"{stats['paragraphs']} paragraphs, {stats['annexes']} annexes with "
        f"{stats['annex_rows']} table rows → {args.out} "
        f"({args.out.stat().st_size / 1024 / 1024:.1f} MB)"
    )


if __name__ == "__main__":
    main()
