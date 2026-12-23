"""Async SQLite persistence layer with WAL mode, checkpointing, and safe concurrency."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import aiosqlite

from src.core.logger import get_logger
from src.database.models import (
    Category,
    ComickResult,
    CrawlState,
    CrossPlatformMatch,
    ExecutionRecord,
    KakaoTitle,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
    is_higher_better_metric,
)

logger = get_logger("database")


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 30000;

CREATE TABLE IF NOT EXISTS categories (
    category_id TEXT PRIMARY KEY,
    category_uid INTEGER NOT NULL,
    subcategory_uid INTEGER NOT NULL,
    screen_uid INTEGER NOT NULL,
    category_name TEXT NOT NULL,
    category_name_en TEXT NOT NULL DEFAULT '',
    parent_category_id TEXT,
    total_count_estimate INTEGER,
    is_root INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS titles (
    title_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kakao_id TEXT NOT NULL UNIQUE,
    korean_title TEXT NOT NULL,
    alternative_titles TEXT NOT NULL DEFAULT '[]',
    kakao_url TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL DEFAULT '',
    category_name_en TEXT NOT NULL DEFAULT '',
    root_category_uid INTEGER,
    sub_category_uid INTEGER,
    authors TEXT NOT NULL DEFAULT '',
    view_count_raw TEXT,
    view_count INTEGER,
    episode_count INTEGER,
    is_completed INTEGER,
    age_grade INTEGER,
    discovery_timestamp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS title_categories (
    kakao_id TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL DEFAULT '',
    category_name_en TEXT NOT NULL DEFAULT '',
    execution_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (kakao_id, category_id)
);

CREATE TABLE IF NOT EXISTS execution_titles (
    execution_id TEXT NOT NULL,
    kakao_id TEXT NOT NULL,
    PRIMARY KEY (execution_id, kakao_id)
);

CREATE TABLE IF NOT EXISTS crawl_state (
    execution_id TEXT NOT NULL,
    category_id TEXT NOT NULL,
    current_page INTEGER NOT NULL DEFAULT 0,
    current_cursor TEXT,
    last_completed_page INTEGER NOT NULL DEFAULT -1,
    total_pages_discovered INTEGER,
    expected_total_items INTEGER,
    items_collected INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (execution_id, category_id)
);

CREATE TABLE IF NOT EXISTS comick_results (
    kakao_id TEXT PRIMARY KEY,
    comick_id TEXT,
    comick_hid TEXT,
    comick_slug TEXT,
    comick_title TEXT,
    comick_alt_titles TEXT NOT NULL DEFAULT '[]',
    comick_url TEXT,
    comick_country TEXT,
    match_score REAL NOT NULL DEFAULT 0.0,
    match_status TEXT NOT NULL,
    comick_status_bucket TEXT NOT NULL,
    match_stage TEXT NOT NULL DEFAULT '',
    uncertainty_reason TEXT NOT NULL DEFAULT '',
    latest_chapter TEXT,
    chapter_count INTEGER,
    en_chapter_count INTEGER,
    translation_completed INTEGER,
    available_languages TEXT NOT NULL DEFAULT '[]',
    scanlation_groups TEXT NOT NULL DEFAULT '[]',
    kakao_id_verified INTEGER NOT NULL DEFAULT 0,
    verification_timestamp TEXT NOT NULL,
    raw_error TEXT
);

CREATE TABLE IF NOT EXISTS execution_history (
    execution_id TEXT PRIMARY KEY,
    start_time TEXT NOT NULL,
    end_time TEXT,
    selected_categories TEXT NOT NULL DEFAULT '[]',
    excluded_categories TEXT NOT NULL DEFAULT '[]',
    total_titles INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    output_dir TEXT,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_titles_view_count ON titles(view_count DESC);
CREATE INDEX IF NOT EXISTS idx_titles_category_id ON titles(category_id);
CREATE INDEX IF NOT EXISTS idx_title_categories_cat ON title_categories(category_id);
CREATE INDEX IF NOT EXISTS idx_comick_bucket ON comick_results(comick_status_bucket);
CREATE INDEX IF NOT EXISTS idx_execution_titles_exec ON execution_titles(execution_id);

-- Multi-Platform Unified Schema
CREATE TABLE IF NOT EXISTS platform_categories (
    platform TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    category_name_en TEXT NOT NULL DEFAULT '',
    parent_category_id TEXT,
    total_count_estimate INTEGER,
    is_root INTEGER NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (platform, category_id)
);

CREATE TABLE IF NOT EXISTS platform_titles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    platform_title_id TEXT NOT NULL,
    korean_title TEXT NOT NULL,
    alternative_titles TEXT NOT NULL DEFAULT '[]',
    title_url TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL DEFAULT '',
    category_name_en TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '',
    popularity_raw TEXT,
    popularity_numeric REAL,
    popularity_metric_type TEXT NOT NULL DEFAULT 'unavailable',
    popularity_display TEXT,
    platform_rank INTEGER,
    platform_percentile REAL,
    episode_count INTEGER,
    is_completed INTEGER,
    age_grade INTEGER,
    discovery_timestamp TEXT NOT NULL,
    platform_metadata TEXT NOT NULL DEFAULT '{}',
    work_id TEXT,
    UNIQUE (platform, platform_title_id)
);

CREATE TABLE IF NOT EXISTS platform_title_categories (
    platform TEXT NOT NULL,
    platform_title_id TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL DEFAULT '',
    category_name_en TEXT NOT NULL DEFAULT '',
    execution_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (platform, platform_title_id, category_id)
);

CREATE TABLE IF NOT EXISTS execution_platform_titles (
    execution_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_title_id TEXT NOT NULL,
    PRIMARY KEY (execution_id, platform, platform_title_id)
);

CREATE TABLE IF NOT EXISTS platform_crawl_state (
    execution_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    category_id TEXT NOT NULL,
    current_page INTEGER NOT NULL DEFAULT 0,
    current_cursor TEXT,
    last_completed_page INTEGER NOT NULL DEFAULT -1,
    total_pages_discovered INTEGER,
    expected_total_items INTEGER,
    items_collected INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (execution_id, platform, category_id)
);

CREATE TABLE IF NOT EXISTS cross_platform_matches (
    execution_id TEXT NOT NULL,
    work_id TEXT NOT NULL,
    platform_a TEXT NOT NULL,
    title_id_a TEXT NOT NULL,
    title_a TEXT NOT NULL,
    url_a TEXT NOT NULL,
    authors_a TEXT NOT NULL DEFAULT '',
    platform_b TEXT NOT NULL,
    title_id_b TEXT NOT NULL,
    title_b TEXT NOT NULL,
    url_b TEXT NOT NULL,
    authors_b TEXT NOT NULL DEFAULT '',
    similarity_score REAL NOT NULL,
    match_status TEXT NOT NULL,
    match_reason TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (execution_id, platform_a, title_id_a, platform_b, title_id_b)
);

CREATE TABLE IF NOT EXISTS comick_title_cache (
    normalized_title TEXT PRIMARY KEY,
    comick_id TEXT,
    comick_hid TEXT,
    comick_slug TEXT,
    comick_title TEXT,
    comick_alt_titles TEXT NOT NULL DEFAULT '[]',
    comick_url TEXT,
    comick_country TEXT,
    match_score REAL NOT NULL DEFAULT 0.0,
    match_status TEXT NOT NULL,
    comick_status_bucket TEXT NOT NULL,
    match_stage TEXT NOT NULL DEFAULT '',
    uncertainty_reason TEXT NOT NULL DEFAULT '',
    latest_chapter TEXT,
    chapter_count INTEGER,
    en_chapter_count INTEGER,
    translation_completed INTEGER,
    available_languages TEXT NOT NULL DEFAULT '[]',
    scanlation_groups TEXT NOT NULL DEFAULT '[]',
    kakao_id_verified INTEGER NOT NULL DEFAULT 0,
    verification_timestamp TEXT NOT NULL,
    raw_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_pt_platform ON platform_titles(platform);
CREATE INDEX IF NOT EXISTS idx_pt_work_id ON platform_titles(work_id);
CREATE INDEX IF NOT EXISTS idx_ept_exec ON execution_platform_titles(execution_id);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class AnalyzerDatabase:
    """Async SQLite store managing categories, titles, crawl checkpoints, Comick results, and runs.

    Uses a single asyncio-owned aiosqlite connection protected by an asyncio.Lock for writes,
    avoiding cross-thread sqlite3 sharing and preventing SQLITE_BUSY lock errors.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: Optional[aiosqlite.Connection] = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()
        logger.debug(f"Connected to SQLite database at {self.db_path}")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def __aenter__(self) -> "AnalyzerDatabase":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call await db.connect() first.")
        return self._conn

    # ------------------------------------------------------------------
    # Categories
    # ------------------------------------------------------------------

    async def upsert_categories(self, categories: Iterable[Category]) -> int:
        conn = self._require_conn()
        now = _utc_now_iso()
        rows = [
            (
                c.category_id,
                c.category_uid,
                c.subcategory_uid,
                c.screen_uid,
                c.category_name,
                c.category_name_en,
                c.parent_category_id,
                c.total_count_estimate,
                1 if c.is_root else 0,
                now,
            )
            for c in categories
        ]
        if not rows:
            return 0
        async with self._write_lock:
            await conn.executemany(
                """
                INSERT INTO categories (
                    category_id, category_uid, subcategory_uid, screen_uid,
                    category_name, category_name_en, parent_category_id,
                    total_count_estimate, is_root, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category_id) DO UPDATE SET
                    category_uid = excluded.category_uid,
                    subcategory_uid = excluded.subcategory_uid,
                    screen_uid = excluded.screen_uid,
                    category_name = excluded.category_name,
                    category_name_en = excluded.category_name_en,
                    parent_category_id = excluded.parent_category_id,
                    total_count_estimate = COALESCE(excluded.total_count_estimate, categories.total_count_estimate),
                    is_root = excluded.is_root,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            await conn.commit()
        return len(rows)

    async def get_categories(self) -> list[Category]:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM categories ORDER BY category_uid ASC, is_root DESC, subcategory_uid ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [
            Category(
                category_id=r["category_id"],
                category_uid=r["category_uid"],
                subcategory_uid=r["subcategory_uid"],
                screen_uid=r["screen_uid"],
                category_name=r["category_name"],
                category_name_en=r["category_name_en"],
                parent_category_id=r["parent_category_id"],
                total_count_estimate=r["total_count_estimate"],
                is_root=bool(r["is_root"]),
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Execution history
    # ------------------------------------------------------------------

    async def create_execution(self, record: ExecutionRecord) -> None:
        conn = self._require_conn()
        async with self._write_lock:
            await conn.execute(
                """
                INSERT OR REPLACE INTO execution_history (
                    execution_id, start_time, end_time, selected_categories,
                    excluded_categories, total_titles, status, output_dir, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.execution_id,
                    record.start_time,
                    record.end_time,
                    json.dumps(record.selected_categories, ensure_ascii=False),
                    json.dumps(record.excluded_categories, ensure_ascii=False),
                    record.total_titles,
                    record.status,
                    record.output_dir,
                    record.notes,
                ),
            )
            await conn.commit()

    async def update_execution(
        self,
        execution_id: str,
        *,
        end_time: Optional[str] = None,
        total_titles: Optional[int] = None,
        status: Optional[str] = None,
        output_dir: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        conn = self._require_conn()
        fields: list[str] = []
        values: list[Any] = []
        if end_time is not None:
            fields.append("end_time = ?")
            values.append(end_time)
        if total_titles is not None:
            fields.append("total_titles = ?")
            values.append(total_titles)
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if output_dir is not None:
            fields.append("output_dir = ?")
            values.append(output_dir)
        if notes is not None:
            fields.append("notes = ?")
            values.append(notes)
        if not fields:
            return
        values.append(execution_id)
        async with self._write_lock:
            await conn.execute(
                f"UPDATE execution_history SET {', '.join(fields)} WHERE execution_id = ?",
                values,
            )
            await conn.commit()

    async def get_latest_incomplete_execution(
        self,
        selected_categories: list[str],
        excluded_categories: list[str],
    ) -> Optional[ExecutionRecord]:
        """Find the most recent unfinished execution matching the exact category selection."""
        conn = self._require_conn()
        sel_json = json.dumps(sorted(selected_categories), ensure_ascii=False)
        exc_json = json.dumps(sorted(excluded_categories), ensure_ascii=False)
        async with conn.execute(
            """
            SELECT * FROM execution_history
            WHERE status IN ('running', 'interrupted', 'failed')
            ORDER BY start_time DESC
            LIMIT 20
            """
        ) as cur:
            rows = await cur.fetchall()
        for r in rows:
            stored_sel = json.dumps(sorted(_safe_json_loads(r["selected_categories"], [])), ensure_ascii=False)
            stored_exc = json.dumps(sorted(_safe_json_loads(r["excluded_categories"], [])), ensure_ascii=False)
            if stored_sel == sel_json and stored_exc == exc_json:
                return ExecutionRecord(
                    execution_id=r["execution_id"],
                    start_time=r["start_time"],
                    end_time=r["end_time"],
                    selected_categories=_safe_json_loads(r["selected_categories"], []),
                    excluded_categories=_safe_json_loads(r["excluded_categories"], []),
                    total_titles=r["total_titles"],
                    status=r["status"],
                    output_dir=r["output_dir"],
                    notes=r["notes"],
                )
        return None

    async def list_executions(self, limit: int = 20) -> list[ExecutionRecord]:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM execution_history ORDER BY start_time DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [
            ExecutionRecord(
                execution_id=r["execution_id"],
                start_time=r["start_time"],
                end_time=r["end_time"],
                selected_categories=_safe_json_loads(r["selected_categories"], []),
                excluded_categories=_safe_json_loads(r["excluded_categories"], []),
                total_titles=r["total_titles"],
                status=r["status"],
                output_dir=r["output_dir"],
                notes=r["notes"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Crawl State (Checkpoints)
    # ------------------------------------------------------------------

    async def upsert_crawl_state(self, state: CrawlState) -> None:
        conn = self._require_conn()
        now = state.updated_at or _utc_now_iso()
        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO crawl_state (
                    execution_id, category_id, current_page, current_cursor,
                    last_completed_page, total_pages_discovered, expected_total_items,
                    items_collected, status, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(execution_id, category_id) DO UPDATE SET
                    current_page = excluded.current_page,
                    current_cursor = excluded.current_cursor,
                    last_completed_page = excluded.last_completed_page,
                    total_pages_discovered = COALESCE(excluded.total_pages_discovered, crawl_state.total_pages_discovered),
                    expected_total_items = COALESCE(excluded.expected_total_items, crawl_state.expected_total_items),
                    items_collected = excluded.items_collected,
                    status = excluded.status,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    state.execution_id,
                    state.category_id,
                    state.current_page,
                    state.current_cursor,
                    state.last_completed_page,
                    state.total_pages_discovered,
                    state.expected_total_items,
                    state.items_collected,
                    state.status,
                    state.last_error,
                    now,
                ),
            )
            await conn.commit()

    async def get_crawl_state(self, execution_id: str, category_id: str) -> Optional[CrawlState]:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM crawl_state WHERE execution_id = ? AND category_id = ?",
            (execution_id, category_id),
        ) as cur:
            r = await cur.fetchone()
        if r is None:
            return None
        return CrawlState(
            category_id=r["category_id"],
            execution_id=r["execution_id"],
            current_page=r["current_page"],
            current_cursor=r["current_cursor"],
            last_completed_page=r["last_completed_page"],
            total_pages_discovered=r["total_pages_discovered"],
            expected_total_items=r["expected_total_items"],
            items_collected=r["items_collected"],
            status=r["status"],
            last_error=r["last_error"],
            updated_at=r["updated_at"],
        )

    # ------------------------------------------------------------------
    # Titles & multi-category associations
    # ------------------------------------------------------------------

    async def upsert_titles(
        self,
        titles: Iterable[KakaoTitle],
        *,
        execution_id: str,
        refresh_existing: bool = True,
    ) -> tuple[int, int]:
        """Upsert KakaoPage titles, preserving multi-category associations.

        Returns (inserted_new_count, updated_or_duplicate_count).
        """
        title_list = list(titles)
        if not title_list:
            return 0, 0
        conn = self._require_conn()
        now = _utc_now_iso()

        async with self._write_lock:
            ids = [t.kakao_id for t in title_list]
            placeholders = ",".join("?" for _ in ids)
            async with conn.execute(
                f"SELECT kakao_id FROM titles WHERE kakao_id IN ({placeholders})", ids
            ) as cur:
                existing_ids = {r["kakao_id"] for r in await cur.fetchall()}

            new_count = 0
            dup_count = 0
            title_rows = []
            cat_rows = []
            exec_rows = []

            seen_in_batch: set[str] = set()
            for t in title_list:
                is_existing = t.kakao_id in existing_ids or t.kakao_id in seen_in_batch
                if is_existing:
                    dup_count += 1
                else:
                    new_count += 1
                seen_in_batch.add(t.kakao_id)

                ts = t.discovery_timestamp or now
                alt_json = json.dumps(t.alternative_titles, ensure_ascii=False)
                comp_int = None if t.is_completed is None else (1 if t.is_completed else 0)
                title_rows.append(
                    (
                        t.kakao_id,
                        t.korean_title,
                        alt_json,
                        t.kakao_url,
                        t.category_id,
                        t.category_name,
                        t.category_name_en,
                        t.root_category_uid,
                        t.sub_category_uid,
                        t.authors,
                        t.view_count_raw,
                        t.view_count,
                        t.episode_count,
                        comp_int,
                        t.age_grade,
                        ts,
                    )
                )
                cat_rows.append((t.kakao_id, t.category_id, t.category_name, t.category_name_en, execution_id))
                exec_rows.append((execution_id, t.kakao_id))

            if refresh_existing:
                sql = """
                    INSERT INTO titles (
                        kakao_id, korean_title, alternative_titles, kakao_url,
                        category_id, category_name, category_name_en,
                        root_category_uid, sub_category_uid, authors,
                        view_count_raw, view_count, episode_count, is_completed,
                        age_grade, discovery_timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(kakao_id) DO UPDATE SET
                        korean_title = excluded.korean_title,
                        alternative_titles = CASE
                            WHEN excluded.alternative_titles != '[]' THEN excluded.alternative_titles
                            ELSE titles.alternative_titles
                        END,
                        kakao_url = excluded.kakao_url,
                        authors = CASE WHEN excluded.authors != '' THEN excluded.authors ELSE titles.authors END,
                        view_count_raw = COALESCE(excluded.view_count_raw, titles.view_count_raw),
                        view_count = COALESCE(excluded.view_count, titles.view_count),
                        episode_count = COALESCE(excluded.episode_count, titles.episode_count),
                        is_completed = COALESCE(excluded.is_completed, titles.is_completed),
                        age_grade = COALESCE(excluded.age_grade, titles.age_grade),
                        discovery_timestamp = excluded.discovery_timestamp
                """
            else:
                sql = """
                    INSERT OR IGNORE INTO titles (
                        kakao_id, korean_title, alternative_titles, kakao_url,
                        category_id, category_name, category_name_en,
                        root_category_uid, sub_category_uid, authors,
                        view_count_raw, view_count, episode_count, is_completed,
                        age_grade, discovery_timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """

            await conn.executemany(sql, title_rows)
            await conn.executemany(
                """
                INSERT INTO title_categories (kakao_id, category_id, category_name, category_name_en, execution_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(kakao_id, category_id) DO UPDATE SET
                    category_name = CASE WHEN excluded.category_name != '' THEN excluded.category_name ELSE title_categories.category_name END,
                    category_name_en = CASE WHEN excluded.category_name_en != '' THEN excluded.category_name_en ELSE title_categories.category_name_en END,
                    execution_id = excluded.execution_id
                """,
                cat_rows,
            )
            await conn.executemany(
                "INSERT OR IGNORE INTO execution_titles (execution_id, kakao_id) VALUES (?, ?)",
                exec_rows,
            )
            await conn.commit()

        return new_count, dup_count

    async def get_titles_for_execution(self, execution_id: Optional[str] = None) -> list[KakaoTitle]:
        """Retrieve unique titles for an execution (or all titles if execution_id is None).

        Sorted by view_count DESC with NULL view_counts placed at the bottom.
        """
        conn = self._require_conn()
        if execution_id is not None:
            query = """
                SELECT t.*
                FROM titles t
                INNER JOIN execution_titles et ON et.kakao_id = t.kakao_id
                WHERE et.execution_id = ?
                ORDER BY (t.view_count IS NULL) ASC, t.view_count DESC, t.kakao_id ASC
            """
            params: tuple[Any, ...] = (execution_id,)
        else:
            query = """
                SELECT t.*
                FROM titles t
                ORDER BY (t.view_count IS NULL) ASC, t.view_count DESC, t.kakao_id ASC
            """
            params = ()

        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()

        if not rows:
            return []

        kakao_ids = [r["kakao_id"] for r in rows]
        cat_map: dict[str, list[tuple[str, str, str]]] = {kid: [] for kid in kakao_ids}
        # Chunk IN queries safely below SQLite variable limit
        for i in range(0, len(kakao_ids), 500):
            chunk = kakao_ids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            async with conn.execute(
                f"SELECT kakao_id, category_id, category_name, category_name_en FROM title_categories WHERE kakao_id IN ({ph})",
                chunk,
            ) as cur:
                for cr in await cur.fetchall():
                    cat_map[cr["kakao_id"]].append(
                        (cr["category_id"], cr["category_name"], cr["category_name_en"])
                    )

        results: list[KakaoTitle] = []
        for r in rows:
            kid = r["kakao_id"]
            assoc = cat_map.get(kid) or []
            cat_ids = [c[0] for c in assoc] or [r["category_id"]]
            cat_labels = []
            for cid, cname, cname_en in assoc:
                label = cname or cid
                if cname_en and cname_en not in label:
                    label = f"{label} ({cname_en})"
                if label not in cat_labels:
                    cat_labels.append(label)
            if not cat_labels:
                fallback_label = r["category_name"] or r["category_id"]
                if r["category_name_en"] and r["category_name_en"] not in fallback_label:
                    fallback_label = f"{fallback_label} ({r['category_name_en']})"
                cat_labels.append(fallback_label)

            results.append(
                KakaoTitle(
                    kakao_id=kid,
                    korean_title=r["korean_title"],
                    kakao_url=r["kakao_url"],
                    category_id=r["category_id"],
                    category_name=r["category_name"],
                    category_name_en=r["category_name_en"],
                    root_category_uid=r["root_category_uid"],
                    sub_category_uid=r["sub_category_uid"],
                    alternative_titles=_safe_json_loads(r["alternative_titles"], []),
                    authors=r["authors"],
                    view_count_raw=r["view_count_raw"],
                    view_count=r["view_count"],
                    episode_count=r["episode_count"],
                    is_completed=None if r["is_completed"] is None else bool(r["is_completed"]),
                    age_grade=r["age_grade"],
                    discovery_timestamp=r["discovery_timestamp"],
                    category_ids=cat_ids,
                    category_labels=cat_labels,
                )
            )
        return results

    async def get_titles_missing_views(self, execution_id: str) -> list[KakaoTitle]:
        all_titles = await self.get_titles_for_execution(execution_id)
        return [t for t in all_titles if t.view_count is None]

    # ------------------------------------------------------------------
    # Comick Results & Caching
    # ------------------------------------------------------------------

    async def upsert_comick_results(self, results: Iterable[ComickResult]) -> int:
        items = list(results)
        if not items:
            return 0
        conn = self._require_conn()
        now = _utc_now_iso()
        rows = [
            (
                r.kakao_id,
                r.comick_id,
                r.comick_hid,
                r.comick_slug,
                r.comick_title,
                json.dumps(r.comick_alt_titles, ensure_ascii=False),
                r.comick_url,
                r.comick_country,
                float(r.match_score),
                r.match_status,
                r.comick_status_bucket,
                r.match_stage,
                r.uncertainty_reason,
                r.latest_chapter,
                r.chapter_count,
                r.en_chapter_count,
                None if r.translation_completed is None else (1 if r.translation_completed else 0),
                json.dumps(r.available_languages, ensure_ascii=False),
                json.dumps(r.scanlation_groups, ensure_ascii=False),
                1 if r.kakao_id_verified else 0,
                r.verification_timestamp or now,
                r.raw_error,
            )
            for r in items
        ]
        async with self._write_lock:
            await conn.executemany(
                """
                INSERT INTO comick_results (
                    kakao_id, comick_id, comick_hid, comick_slug, comick_title,
                    comick_alt_titles, comick_url, comick_country, match_score,
                    match_status, comick_status_bucket, match_stage, uncertainty_reason,
                    latest_chapter, chapter_count, en_chapter_count,
                    translation_completed, available_languages, scanlation_groups,
                    kakao_id_verified, verification_timestamp, raw_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(kakao_id) DO UPDATE SET
                    comick_id = excluded.comick_id,
                    comick_hid = excluded.comick_hid,
                    comick_slug = excluded.comick_slug,
                    comick_title = excluded.comick_title,
                    comick_alt_titles = excluded.comick_alt_titles,
                    comick_url = excluded.comick_url,
                    comick_country = excluded.comick_country,
                    match_score = excluded.match_score,
                    match_status = excluded.match_status,
                    comick_status_bucket = excluded.comick_status_bucket,
                    match_stage = excluded.match_stage,
                    uncertainty_reason = excluded.uncertainty_reason,
                    latest_chapter = excluded.latest_chapter,
                    chapter_count = excluded.chapter_count,
                    en_chapter_count = excluded.en_chapter_count,
                    translation_completed = excluded.translation_completed,
                    available_languages = excluded.available_languages,
                    scanlation_groups = excluded.scanlation_groups,
                    kakao_id_verified = excluded.kakao_id_verified,
                    verification_timestamp = excluded.verification_timestamp,
                    raw_error = excluded.raw_error
                """,
                rows,
            )
            await conn.commit()
        return len(rows)

    async def get_comick_results_map(
        self,
        kakao_ids: Optional[Iterable[str]] = None,
        *,
        max_age_days: Optional[int] = None,
        exclude_errors: bool = False,
    ) -> dict[str, ComickResult]:
        """Load cached Comick results keyed by kakao_id."""
        conn = self._require_conn()
        cutoff_iso: Optional[str] = None
        if max_age_days is not None and max_age_days > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()

        rows: list[aiosqlite.Row] = []
        if kakao_ids is None:
            async with conn.execute("SELECT * FROM comick_results") as cur:
                rows = list(await cur.fetchall())
        else:
            id_list = list(kakao_ids)
            for i in range(0, len(id_list), 500):
                chunk = id_list[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                async with conn.execute(
                    f"SELECT * FROM comick_results WHERE kakao_id IN ({ph})", chunk
                ) as cur:
                    rows.extend(await cur.fetchall())

        out: dict[str, ComickResult] = {}
        for r in rows:
            if exclude_errors and r["comick_status_bucket"] == "Error":
                continue
            if cutoff_iso is not None and (r["verification_timestamp"] or "") < cutoff_iso:
                continue
            out[r["kakao_id"]] = ComickResult(
                kakao_id=r["kakao_id"],
                match_status=r["match_status"],
                comick_status_bucket=r["comick_status_bucket"],
                comick_id=r["comick_id"],
                comick_hid=r["comick_hid"],
                comick_slug=r["comick_slug"],
                comick_title=r["comick_title"],
                comick_alt_titles=_safe_json_loads(r["comick_alt_titles"], []),
                comick_url=r["comick_url"],
                comick_country=r["comick_country"],
                match_score=float(r["match_score"]),
                match_stage=r["match_stage"],
                uncertainty_reason=r["uncertainty_reason"],
                latest_chapter=r["latest_chapter"],
                chapter_count=r["chapter_count"],
                en_chapter_count=r["en_chapter_count"],
                translation_completed=None
                if r["translation_completed"] is None
                else bool(r["translation_completed"]),
                available_languages=_safe_json_loads(r["available_languages"], []),
                scanlation_groups=_safe_json_loads(r["scanlation_groups"], []),
                kakao_id_verified=bool(r["kakao_id_verified"]),
                verification_timestamp=r["verification_timestamp"],
                raw_error=r["raw_error"],
            )
        return out

    # ------------------------------------------------------------------
    # Multi-Platform Categories, Titles, Checkpoints, Cross-Platform Matches & Normalized Comick Cache
    # ------------------------------------------------------------------

    async def upsert_platform_categories(self, categories: Iterable[PlatformCategory]) -> int:
        conn = self._require_conn()
        now = _utc_now_iso()
        rows = [
            (
                c.platform,
                c.category_id,
                c.category_name,
                c.category_name_en,
                c.parent_category_id,
                c.total_count_estimate,
                1 if c.is_root else 0,
                json.dumps(c.metadata, ensure_ascii=False),
                now,
            )
            for c in categories
        ]
        if not rows:
            return 0
        async with self._write_lock:
            await conn.executemany(
                """
                INSERT INTO platform_categories (
                    platform, category_id, category_name, category_name_en,
                    parent_category_id, total_count_estimate, is_root, metadata, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, category_id) DO UPDATE SET
                    category_name = excluded.category_name,
                    category_name_en = excluded.category_name_en,
                    parent_category_id = excluded.parent_category_id,
                    total_count_estimate = COALESCE(excluded.total_count_estimate, platform_categories.total_count_estimate),
                    is_root = excluded.is_root,
                    metadata = excluded.metadata,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            await conn.commit()
        return len(rows)

    async def get_platform_categories(self, platform: Optional[str] = None) -> list[PlatformCategory]:
        conn = self._require_conn()
        if platform:
            sql = "SELECT * FROM platform_categories WHERE platform = ? ORDER BY is_root DESC, category_id ASC"
            params: tuple[Any, ...] = (platform,)
        else:
            sql = "SELECT * FROM platform_categories ORDER BY platform ASC, is_root DESC, category_id ASC"
            params = ()
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [
            PlatformCategory(
                platform=r["platform"],
                category_id=r["category_id"],
                category_name=r["category_name"],
                category_name_en=r["category_name_en"],
                parent_category_id=r["parent_category_id"],
                total_count_estimate=r["total_count_estimate"],
                is_root=bool(r["is_root"]),
                metadata=_safe_json_loads(r["metadata"], {}),
            )
            for r in rows
        ]

    async def upsert_platform_crawl_state(self, state: PlatformCrawlState) -> None:
        conn = self._require_conn()
        now = state.updated_at or _utc_now_iso()
        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO platform_crawl_state (
                    execution_id, platform, category_id, current_page, current_cursor,
                    last_completed_page, total_pages_discovered, expected_total_items,
                    items_collected, status, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(execution_id, platform, category_id) DO UPDATE SET
                    current_page = excluded.current_page,
                    current_cursor = excluded.current_cursor,
                    last_completed_page = excluded.last_completed_page,
                    total_pages_discovered = COALESCE(excluded.total_pages_discovered, platform_crawl_state.total_pages_discovered),
                    expected_total_items = COALESCE(excluded.expected_total_items, platform_crawl_state.expected_total_items),
                    items_collected = excluded.items_collected,
                    status = excluded.status,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    state.execution_id,
                    state.platform,
                    state.category_id,
                    state.current_page,
                    state.current_cursor,
                    state.last_completed_page,
                    state.total_pages_discovered,
                    state.expected_total_items,
                    state.items_collected,
                    state.status,
                    state.last_error,
                    now,
                ),
            )
            await conn.commit()

    async def get_platform_crawl_state(
        self, execution_id: str, platform: str, category_id: str
    ) -> Optional[PlatformCrawlState]:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM platform_crawl_state WHERE execution_id = ? AND platform = ? AND category_id = ?",
            (execution_id, platform, category_id),
        ) as cur:
            r = await cur.fetchone()
        if r is None:
            return None
        return PlatformCrawlState(
            execution_id=r["execution_id"],
            platform=r["platform"],
            category_id=r["category_id"],
            current_page=r["current_page"],
            current_cursor=r["current_cursor"],
            last_completed_page=r["last_completed_page"],
            total_pages_discovered=r["total_pages_discovered"],
            expected_total_items=r["expected_total_items"],
            items_collected=r["items_collected"],
            status=r["status"],
            last_error=r["last_error"],
            updated_at=r["updated_at"],
        )

    async def upsert_platform_titles(
        self,
        titles: Iterable[PlatformTitle],
        *,
        execution_id: str,
        refresh_existing: bool = True,
    ) -> tuple[int, int]:
        """Upsert unified multi-platform titles preserving every source record & category link."""
        items = list(titles)
        if not items:
            return 0, 0
        conn = self._require_conn()
        now = _utc_now_iso()

        async with self._write_lock:
            existing_keys: set[tuple[str, str]] = set()
            by_plat: dict[str, list[str]] = {}
            for t in items:
                by_plat.setdefault(t.platform, []).append(t.platform_title_id)
            for plat, id_list in by_plat.items():
                for i in range(0, len(id_list), 400):
                    chunk = id_list[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    async with conn.execute(
                        f"SELECT platform_title_id FROM platform_titles WHERE platform = ? AND platform_title_id IN ({ph})",
                        [plat, *chunk],
                    ) as cur:
                        for row in await cur.fetchall():
                            existing_keys.add((plat, row["platform_title_id"]))

            new_cnt = 0
            dup_cnt = 0
            seen_batch: set[tuple[str, str]] = set()
            pt_rows = []
            cat_rows = []
            exec_rows = []

            for t in items:
                key = (t.platform, t.platform_title_id)
                if key in existing_keys or key in seen_batch:
                    dup_cnt += 1
                else:
                    new_cnt += 1
                seen_batch.add(key)

                ts = t.discovery_timestamp or now
                comp_int = None if t.is_completed is None else (1 if t.is_completed else 0)
                pt_rows.append(
                    (
                        t.platform,
                        t.platform_title_id,
                        t.korean_title,
                        json.dumps(t.alternative_titles, ensure_ascii=False),
                        t.title_url,
                        t.category_id,
                        t.category_name,
                        t.category_name_en,
                        t.authors,
                        t.popularity_raw,
                        t.popularity_numeric,
                        t.popularity_metric_type,
                        t.popularity_display,
                        t.platform_rank,
                        t.platform_percentile,
                        t.episode_count,
                        comp_int,
                        t.age_grade,
                        ts,
                        json.dumps(t.platform_metadata, ensure_ascii=False),
                        t.work_id,
                    )
                )
                cat_rows.append((t.platform, t.platform_title_id, t.category_id, t.category_name, t.category_name_en, execution_id))
                exec_rows.append((execution_id, t.platform, t.platform_title_id))

            if refresh_existing:
                sql = """
                    INSERT INTO platform_titles (
                        platform, platform_title_id, korean_title, alternative_titles, title_url,
                        category_id, category_name, category_name_en, authors,
                        popularity_raw, popularity_numeric, popularity_metric_type, popularity_display,
                        platform_rank, platform_percentile, episode_count, is_completed, age_grade,
                        discovery_timestamp, platform_metadata, work_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(platform, platform_title_id) DO UPDATE SET
                        korean_title = excluded.korean_title,
                        alternative_titles = CASE
                            WHEN excluded.alternative_titles != '[]' THEN excluded.alternative_titles
                            ELSE platform_titles.alternative_titles
                        END,
                        title_url = excluded.title_url,
                        authors = CASE WHEN excluded.authors != '' THEN excluded.authors ELSE platform_titles.authors END,
                        popularity_raw = COALESCE(excluded.popularity_raw, platform_titles.popularity_raw),
                        popularity_numeric = COALESCE(excluded.popularity_numeric, platform_titles.popularity_numeric),
                        popularity_metric_type = CASE
                            WHEN excluded.popularity_metric_type != 'unavailable' THEN excluded.popularity_metric_type
                            ELSE platform_titles.popularity_metric_type
                        END,
                        popularity_display = COALESCE(excluded.popularity_display, platform_titles.popularity_display),
                        platform_rank = COALESCE(excluded.platform_rank, platform_titles.platform_rank),
                        platform_percentile = COALESCE(excluded.platform_percentile, platform_titles.platform_percentile),
                        episode_count = COALESCE(excluded.episode_count, platform_titles.episode_count),
                        is_completed = COALESCE(excluded.is_completed, platform_titles.is_completed),
                        age_grade = COALESCE(excluded.age_grade, platform_titles.age_grade),
                        discovery_timestamp = excluded.discovery_timestamp,
                        platform_metadata = CASE
                            WHEN excluded.platform_metadata != '{}' THEN excluded.platform_metadata
                            ELSE platform_titles.platform_metadata
                        END,
                        work_id = COALESCE(excluded.work_id, platform_titles.work_id)
                """
            else:
                sql = """
                    INSERT OR IGNORE INTO platform_titles (
                        platform, platform_title_id, korean_title, alternative_titles, title_url,
                        category_id, category_name, category_name_en, authors,
                        popularity_raw, popularity_numeric, popularity_metric_type, popularity_display,
                        platform_rank, platform_percentile, episode_count, is_completed, age_grade,
                        discovery_timestamp, platform_metadata, work_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """

            await conn.executemany(sql, pt_rows)
            await conn.executemany(
                """
                INSERT INTO platform_title_categories (
                    platform, platform_title_id, category_id, category_name, category_name_en, execution_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, platform_title_id, category_id) DO UPDATE SET
                    category_name = CASE WHEN excluded.category_name != '' THEN excluded.category_name ELSE platform_title_categories.category_name END,
                    category_name_en = CASE WHEN excluded.category_name_en != '' THEN excluded.category_name_en ELSE platform_title_categories.category_name_en END,
                    execution_id = excluded.execution_id
                """,
                cat_rows,
            )
            await conn.executemany(
                "INSERT OR IGNORE INTO execution_platform_titles (execution_id, platform, platform_title_id) VALUES (?, ?, ?)",
                exec_rows,
            )
            await conn.commit()
        return new_cnt, dup_cnt

    async def get_platform_titles_for_execution(
        self,
        execution_id: Optional[str] = None,
        *,
        platform: Optional[str] = None,
    ) -> list[PlatformTitle]:
        conn = self._require_conn()
        clauses: list[str] = []
        params: list[Any] = []
        if execution_id is not None:
            base_from = (
                "FROM platform_titles pt "
                "INNER JOIN execution_platform_titles ept "
                "ON ept.platform = pt.platform AND ept.platform_title_id = pt.platform_title_id"
            )
            clauses.append("ept.execution_id = ?")
            params.append(execution_id)
        else:
            base_from = "FROM platform_titles pt"

        if platform is not None:
            clauses.append("pt.platform = ?")
            params.append(platform)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT pt.* {base_from} {where_sql} ORDER BY pt.platform ASC, pt.id ASC"
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()

        if not rows:
            return []

        cat_map: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        by_plat: dict[str, list[str]] = {}
        for r in rows:
            by_plat.setdefault(r["platform"], []).append(r["platform_title_id"])
        for plat, ids in by_plat.items():
            for i in range(0, len(ids), 400):
                chunk = ids[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                async with conn.execute(
                    f"SELECT platform, platform_title_id, category_id, category_name, category_name_en "
                    f"FROM platform_title_categories WHERE platform = ? AND platform_title_id IN ({ph})",
                    [plat, *chunk],
                ) as cur:
                    for cr in await cur.fetchall():
                        cat_map.setdefault((cr["platform"], cr["platform_title_id"]), []).append(
                            (cr["category_id"], cr["category_name"], cr["category_name_en"])
                        )

        out: list[PlatformTitle] = []
        for r in rows:
            key = (r["platform"], r["platform_title_id"])
            assoc = cat_map.get(key) or []
            cat_ids = [c[0] for c in assoc] or [r["category_id"]]
            cat_labels: list[str] = []
            for cid, cname, cname_en in assoc:
                label = cname or cid
                if cname_en and cname_en not in label:
                    label = f"{label} ({cname_en})"
                if label not in cat_labels:
                    cat_labels.append(label)
            if not cat_labels:
                fb = r["category_name"] or r["category_id"]
                if r["category_name_en"] and r["category_name_en"] not in fb:
                    fb = f"{fb} ({r['category_name_en']})"
                cat_labels.append(fb)

            out.append(
                PlatformTitle(
                    platform=r["platform"],
                    platform_title_id=r["platform_title_id"],
                    korean_title=r["korean_title"],
                    title_url=r["title_url"],
                    category_id=r["category_id"],
                    category_name=r["category_name"],
                    category_name_en=r["category_name_en"],
                    alternative_titles=_safe_json_loads(r["alternative_titles"], []),
                    authors=r["authors"],
                    popularity_raw=r["popularity_raw"],
                    popularity_numeric=r["popularity_numeric"],
                    popularity_metric_type=r["popularity_metric_type"],
                    popularity_display=r["popularity_display"],
                    platform_rank=r["platform_rank"],
                    platform_percentile=r["platform_percentile"],
                    episode_count=r["episode_count"],
                    is_completed=None if r["is_completed"] is None else bool(r["is_completed"]),
                    age_grade=r["age_grade"],
                    discovery_timestamp=r["discovery_timestamp"],
                    platform_metadata=_safe_json_loads(r["platform_metadata"], {}),
                    category_ids=cat_ids,
                    category_labels=cat_labels,
                    work_id=r["work_id"],
                )
            )
        return out

    async def save_cross_platform_matches(
        self, execution_id: str, matches: Iterable[CrossPlatformMatch]
    ) -> int:
        rows = [
            (
                execution_id,
                m.work_id,
                m.platform_a,
                m.title_id_a,
                m.title_a,
                m.url_a,
                m.authors_a,
                m.platform_b,
                m.title_id_b,
                m.title_b,
                m.url_b,
                m.authors_b,
                float(m.similarity_score),
                m.match_status,
                m.match_reason,
            )
            for m in matches
        ]
        if not rows:
            return 0
        conn = self._require_conn()
        async with self._write_lock:
            await conn.executemany(
                """
                INSERT OR REPLACE INTO cross_platform_matches (
                    execution_id, work_id, platform_a, title_id_a, title_a, url_a, authors_a,
                    platform_b, title_id_b, title_b, url_b, authors_b,
                    similarity_score, match_status, match_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            await conn.commit()
        return len(rows)

    async def upsert_comick_title_cache(self, entries: dict[str, ComickResult]) -> int:
        """Persist normalized-title Comick verification cache for cross-platform reuse."""
        if not entries:
            return 0
        conn = self._require_conn()
        now = _utc_now_iso()
        rows = [
            (
                norm_title,
                r.comick_id,
                r.comick_hid,
                r.comick_slug,
                r.comick_title,
                json.dumps(r.comick_alt_titles, ensure_ascii=False),
                r.comick_url,
                r.comick_country,
                float(r.match_score),
                r.match_status,
                r.comick_status_bucket,
                r.match_stage,
                r.uncertainty_reason,
                r.latest_chapter,
                r.chapter_count,
                r.en_chapter_count,
                None if r.translation_completed is None else (1 if r.translation_completed else 0),
                json.dumps(r.available_languages, ensure_ascii=False),
                json.dumps(r.scanlation_groups, ensure_ascii=False),
                1 if r.kakao_id_verified else 0,
                r.verification_timestamp or now,
                r.raw_error,
            )
            for norm_title, r in entries.items()
            if norm_title and r.comick_status_bucket != "Error"
        ]
        if not rows:
            return 0
        async with self._write_lock:
            await conn.executemany(
                """
                INSERT OR REPLACE INTO comick_title_cache (
                    normalized_title, comick_id, comick_hid, comick_slug, comick_title,
                    comick_alt_titles, comick_url, comick_country, match_score,
                    match_status, comick_status_bucket, match_stage, uncertainty_reason,
                    latest_chapter, chapter_count, en_chapter_count,
                    translation_completed, available_languages, scanlation_groups,
                    kakao_id_verified, verification_timestamp, raw_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            await conn.commit()
        return len(rows)

    async def get_comick_title_cache_map(
        self,
        normalized_titles: Iterable[str],
        *,
        max_age_days: Optional[int] = None,
    ) -> dict[str, ComickResult]:
        keys = [k for k in dict.fromkeys(normalized_titles) if k]
        if not keys:
            return {}
        conn = self._require_conn()
        cutoff_iso: Optional[str] = None
        if max_age_days is not None and max_age_days > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()

        out: dict[str, ComickResult] = {}
        for i in range(0, len(keys), 400):
            chunk = keys[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            async with conn.execute(
                f"SELECT * FROM comick_title_cache WHERE normalized_title IN ({ph})", chunk
            ) as cur:
                for r in await cur.fetchall():
                    if cutoff_iso is not None and (r["verification_timestamp"] or "") < cutoff_iso:
                        continue
                    out[r["normalized_title"]] = ComickResult(
                        kakao_id=r["normalized_title"],
                        match_status=r["match_status"],
                        comick_status_bucket=r["comick_status_bucket"],
                        comick_id=r["comick_id"],
                        comick_hid=r["comick_hid"],
                        comick_slug=r["comick_slug"],
                        comick_title=r["comick_title"],
                        comick_alt_titles=_safe_json_loads(r["comick_alt_titles"], []),
                        comick_url=r["comick_url"],
                        comick_country=r["comick_country"],
                        match_score=float(r["match_score"]),
                        match_stage=r["match_stage"],
                        uncertainty_reason=r["uncertainty_reason"],
                        latest_chapter=r["latest_chapter"],
                        chapter_count=r["chapter_count"],
                        en_chapter_count=r["en_chapter_count"],
                        translation_completed=None
                        if r["translation_completed"] is None
                        else bool(r["translation_completed"]),
                        available_languages=_safe_json_loads(r["available_languages"], []),
                        scanlation_groups=_safe_json_loads(r["scanlation_groups"], []),
                        kakao_id_verified=bool(r["kakao_id_verified"]),
                        verification_timestamp=r["verification_timestamp"],
                        raw_error=r["raw_error"],
                    )
        return out
