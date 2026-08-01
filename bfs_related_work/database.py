from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self._transaction_depth = 0
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS papers (
              paper_id TEXT PRIMARY KEY,
              id_type TEXT,
              arxiv_id TEXT,
              slug TEXT,
              title TEXT,
              authors_json TEXT,
              year INTEGER,
              venue TEXT,
              doi TEXT,
              depth_first_seen INTEGER,
              first_seen_from TEXT,
              source_status TEXT,
              relevance_score REAL,
              relevance_category TEXT,
              relevance_confidence REAL,
              relevance_reason TEXT,
              visited INTEGER DEFAULT 0,
              expand_allowed INTEGER DEFAULT 0,
              paper_dir TEXT,
              metadata_path TEXT,
              analysis_path TEXT,
              note_path TEXT,
              created_at TEXT,
              updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS mentions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              source_paper_id TEXT,
              target_paper_id TEXT,
              target_id_type TEXT,
              source_depth INTEGER,
              target_depth INTEGER,
              raw_citation TEXT,
              citation_key TEXT,
              context TEXT,
              section TEXT,
              relation TEXT,
              resolution_method TEXT,
              confidence REAL,
              created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS edges (
              src_paper_id TEXT,
              dst_paper_id TEXT,
              relation TEXT,
              resolution_method TEXT,
              confidence REAL,
              created_at TEXT,
              PRIMARY KEY (src_paper_id, dst_paper_id, relation)
            );

            CREATE TABLE IF NOT EXISTS resolution_attempts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              source_paper_id TEXT,
              raw_citation TEXT,
              parsed_title TEXT,
              parsed_authors_json TEXT,
              parsed_year INTEGER,
              parsed_venue TEXT,
              parsed_doi TEXT,
              candidate_arxiv_id TEXT,
              candidate_title TEXT,
              candidate_year INTEGER,
              method TEXT,
              status TEXT,
              confidence REAL,
              evidence_json TEXT,
              created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS skipped_refs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              source_paper_id TEXT,
              raw_citation TEXT,
              parsed_title TEXT,
              reason TEXT,
              created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS external_refs (
              external_id TEXT PRIMARY KEY,
              title TEXT,
              authors_json TEXT,
              year INTEGER,
              venue TEXT,
              doi TEXT,
              paper_dir TEXT,
              reason_not_arxiv TEXT,
              created_at TEXT,
              updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS paper_facts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              paper_id TEXT,
              fact_type TEXT,
              content TEXT,
              evidence TEXT,
              section TEXT,
              created_at TEXT
            );
            """
        )
        self._ensure_column("papers", "relevance_category", "TEXT")
        self._ensure_column("papers", "relevance_confidence", "REAL")
        self._ensure_column("papers", "relevance_reason", "TEXT")
        self._commit()

    @contextmanager
    def transaction(self):
        self._transaction_depth += 1
        try:
            yield
            if self._transaction_depth == 1:
                self.conn.commit()
        except Exception:
            if self._transaction_depth == 1:
                self.conn.rollback()
            raise
        finally:
            self._transaction_depth -= 1

    def _commit(self) -> None:
        if self._transaction_depth == 0:
            self.conn.commit()

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def is_seen(self, paper_id: str) -> bool:
        row = self.conn.execute("SELECT paper_id FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        return row is not None

    def is_visited(self, paper_id: str) -> bool:
        row = self.conn.execute("SELECT visited FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        return bool(row and row["visited"])

    def count_visited_arxiv(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM papers WHERE id_type = 'arxiv' AND visited = 1").fetchone()
        return int(row["n"])

    def get_depth(self, paper_id: str) -> Optional[int]:
        row = self.conn.execute("SELECT depth_first_seen FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        return int(row["depth_first_seen"]) if row and row["depth_first_seen"] is not None else None

    def unvisited_arxiv(self, max_depth: int) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT paper_id, depth_first_seen, first_seen_from, title
                FROM papers
                WHERE id_type = 'arxiv'
                  AND visited = 0
                  AND depth_first_seen IS NOT NULL
                  AND depth_first_seen <= ?
                ORDER BY depth_first_seen, paper_id
                """,
                (max_depth,),
            )
        )

    def upsert_paper(self, paper: Dict[str, Any]) -> None:
        created = now_iso()
        existing = self.conn.execute("SELECT created_at, depth_first_seen FROM papers WHERE paper_id = ?", (paper["paper_id"],)).fetchone()
        if existing:
            created = existing["created_at"]
            if existing["depth_first_seen"] is not None and paper.get("depth_first_seen") is not None:
                paper["depth_first_seen"] = min(int(existing["depth_first_seen"]), int(paper["depth_first_seen"]))
            current = self.conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper["paper_id"],)).fetchone()
            if current and paper.get("source_status") == "pending":
                for key in [
                    "title",
                    "authors",
                    "year",
                    "venue",
                    "doi",
                    "source_status",
                    "relevance_score",
                    "relevance_category",
                    "relevance_confidence",
                    "relevance_reason",
                    "visited",
                    "expand_allowed",
                    "paper_dir",
                    "metadata_path",
                    "analysis_path",
                    "note_path",
                ]:
                    db_key = "authors_json" if key == "authors" else key
                    if key == "authors":
                        try:
                            paper[key] = json.loads(current[db_key] or "[]")
                        except Exception:
                            paper[key] = []
                    elif key == "visited" and current["source_status"] not in (None, "", "pending"):
                        paper[key] = bool(current[db_key])
                    elif key == "expand_allowed" and current["source_status"] not in (None, "", "pending"):
                        paper[key] = bool(current[db_key])
                    elif key in current.keys() and current[db_key] not in (None, ""):
                        paper[key] = current[db_key]
        values = {
            "paper_id": paper.get("paper_id"),
            "id_type": paper.get("id_type"),
            "arxiv_id": paper.get("arxiv_id"),
            "slug": paper.get("slug"),
            "title": paper.get("title"),
            "authors_json": json.dumps(paper.get("authors", []), ensure_ascii=False),
            "year": paper.get("year"),
            "venue": paper.get("venue"),
            "doi": paper.get("doi"),
            "depth_first_seen": paper.get("depth_first_seen"),
            "first_seen_from": paper.get("first_seen_from"),
            "source_status": paper.get("source_status"),
            "relevance_score": paper.get("relevance_score"),
            "relevance_category": paper.get("relevance_category"),
            "relevance_confidence": paper.get("relevance_confidence"),
            "relevance_reason": paper.get("relevance_reason"),
            "visited": int(bool(paper.get("visited", False))),
            "expand_allowed": int(bool(paper.get("expand_allowed", False))),
            "paper_dir": paper.get("paper_dir"),
            "metadata_path": paper.get("metadata_path"),
            "analysis_path": paper.get("analysis_path"),
            "note_path": paper.get("note_path"),
            "created_at": created,
            "updated_at": now_iso(),
        }
        columns = list(values)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{col}=excluded.{col}" for col in columns if col != "paper_id")
        self.conn.execute(
            f"INSERT INTO papers ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT(paper_id) DO UPDATE SET {updates}",
            [values[col] for col in columns],
        )
        self._commit()

    def insert_mention(self, mention: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO mentions (
              source_paper_id, target_paper_id, target_id_type, source_depth, target_depth,
              raw_citation, citation_key, context, section, relation, resolution_method,
              confidence, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mention.get("source_paper_id"),
                mention.get("target_paper_id"),
                mention.get("target_id_type"),
                mention.get("source_depth"),
                mention.get("target_depth"),
                mention.get("raw_citation"),
                mention.get("citation_key"),
                mention.get("context"),
                mention.get("section"),
                mention.get("relation"),
                mention.get("resolution_method"),
                mention.get("confidence"),
                now_iso(),
            ),
        )
        self._commit()

    def insert_edge(self, edge: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO edges (
              src_paper_id, dst_paper_id, relation, resolution_method, confidence, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                edge.get("src_paper_id"),
                edge.get("dst_paper_id"),
                edge.get("relation", "cites"),
                edge.get("resolution_method"),
                edge.get("confidence"),
                now_iso(),
            ),
        )
        self._commit()

    def insert_resolution_attempt(self, attempt: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO resolution_attempts (
              source_paper_id, raw_citation, parsed_title, parsed_authors_json, parsed_year,
              parsed_venue, parsed_doi, candidate_arxiv_id, candidate_title, candidate_year,
              method, status, confidence, evidence_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt.get("source_paper_id"),
                attempt.get("raw_citation"),
                attempt.get("parsed_title"),
                json.dumps(attempt.get("parsed_authors", []), ensure_ascii=False),
                attempt.get("parsed_year"),
                attempt.get("parsed_venue"),
                attempt.get("parsed_doi"),
                attempt.get("candidate_arxiv_id"),
                attempt.get("candidate_title"),
                attempt.get("candidate_year"),
                attempt.get("method"),
                attempt.get("status"),
                attempt.get("confidence"),
                json.dumps(attempt.get("evidence", {}), ensure_ascii=False),
                now_iso(),
            ),
        )
        self._commit()

    def insert_skipped_ref(self, source_paper_id: str, raw_citation: str, title: str, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO skipped_refs (source_paper_id, raw_citation, parsed_title, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (source_paper_id, raw_citation, title, reason, now_iso()),
        )
        self._commit()

    def upsert_external_ref(self, ref: Dict[str, Any]) -> None:
        created = now_iso()
        existing = self.conn.execute("SELECT created_at FROM external_refs WHERE external_id = ?", (ref["external_id"],)).fetchone()
        if existing:
            created = existing["created_at"]
        self.conn.execute(
            """
            INSERT INTO external_refs (
              external_id, title, authors_json, year, venue, doi, paper_dir,
              reason_not_arxiv, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(external_id) DO UPDATE SET
              title=excluded.title,
              authors_json=excluded.authors_json,
              year=excluded.year,
              venue=excluded.venue,
              doi=excluded.doi,
              paper_dir=excluded.paper_dir,
              reason_not_arxiv=excluded.reason_not_arxiv,
              updated_at=excluded.updated_at
            """,
            (
                ref.get("external_id"),
                ref.get("title"),
                json.dumps(ref.get("authors", []), ensure_ascii=False),
                ref.get("year"),
                ref.get("venue"),
                ref.get("doi"),
                ref.get("paper_dir"),
                ref.get("reason_not_arxiv"),
                created,
                now_iso(),
            ),
        )
        self._commit()

    def insert_facts(self, paper_id: str, fact_type: str, items: Iterable[Any]) -> None:
        for item in items:
            if isinstance(item, dict):
                content = item.get("name") or item.get("limitation") or item.get("equation_tex") or json.dumps(item, ensure_ascii=False)
                evidence = item.get("evidence") or item.get("context") or item.get("description") or ""
                section = item.get("section") or ""
            else:
                content = str(item)
                evidence = ""
                section = ""
            self.conn.execute(
                "INSERT INTO paper_facts (paper_id, fact_type, content, evidence, section, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (paper_id, fact_type, content, evidence, section, now_iso()),
            )
        self._commit()

    def rows(self, table: str) -> List[sqlite3.Row]:
        allowed = {"papers", "mentions", "edges", "skipped_refs", "external_refs", "resolution_attempts"}
        if table not in allowed:
            raise ValueError(f"unsupported table: {table}")
        return list(self.conn.execute(f"SELECT * FROM {table}"))
