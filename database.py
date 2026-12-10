"""Async database layer supporting Supabase PostgreSQL (`DATABASE_URL`), MongoDB Atlas (`MONGO_URI`), and in-memory fallback."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from config import get_settings

logger = logging.getLogger("virtual_ai_office.database")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    return str(obj)


def _decode_row(row: asyncpg.Record) -> dict[str, Any]:
    raw = row["data"]
    data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    data["_id"] = row["id"]
    return data


class _PostgresCursor:
    def __init__(self, pool: asyncpg.Pool, table: str, query: dict[str, Any]):
        self._pool = pool
        self._table = table
        self._query = query
        self._sort_key: Optional[str] = None
        self._sort_desc: bool = True
        self._limit: Optional[int] = None

    def sort(self, key: str, direction: int = DESCENDING) -> "_PostgresCursor":
        self._sort_key = key
        self._sort_desc = direction == DESCENDING
        return self

    def limit(self, count: int) -> "_PostgresCursor":
        self._limit = count
        return self

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        where_clauses = []
        params: list[Any] = []
        for idx, (k, v) in enumerate(self._query.items(), start=1):
            if k == "_id":
                where_clauses.append(f"id = ${idx}")
                params.append(str(v))
            else:
                where_clauses.append(f"data->>'{k}' = ${idx}")
                params.append(str(v))

        sql = f"SELECT id, data FROM {self._table}"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)

        if self._sort_key == "created_at":
            sql += f" ORDER BY created_at {'DESC' if self._sort_desc else 'ASC'}"
        elif self._sort_key:
            sql += f" ORDER BY data->>'{self._sort_key}' {'DESC' if self._sort_desc else 'ASC'}"

        lim = self._limit if self._limit is not None else length
        if lim is not None:
            sql += f" LIMIT {int(lim)}"

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(sql, *params)
        return [_decode_row(r) for r in rows]


class _PostgresInsertResult:
    def __init__(self, inserted_id: str):
        self.inserted_id = inserted_id


class _PostgresUpdateResult:
    def __init__(self, matched_count: int, modified_count: int):
        self.matched_count = matched_count
        self.modified_count = modified_count


class _PostgresCollection:
    def __init__(self, pool: asyncpg.Pool, table: str):
        self._pool = pool
        self._table = table

    async def create_index(self, keys: Any, unique: bool = False, **kwargs: Any) -> None:
        if unique and isinstance(keys, str):
            idx_name = f"ux_{self._table}_{keys}"
            sql = (
                f"CREATE UNIQUE INDEX IF NOT EXISTS {idx_name} "
                f"ON {self._table} ((data->>'{keys}')) "
                f"WHERE data->>'{keys}' IS NOT NULL"
            )
            async with self._pool.acquire() as conn:
                await conn.execute(sql)

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        items = await _PostgresCursor(self._pool, self._table, query).limit(1).to_list(1)
        return items[0] if items else None

    def find(self, query: Optional[dict[str, Any]] = None) -> _PostgresCursor:
        return _PostgresCursor(self._pool, self._table, query or {})

    async def insert_one(self, doc: dict[str, Any]) -> _PostgresInsertResult:
        item = dict(doc)
        doc_id = str(item.pop("_id", None) or uuid.uuid4().hex)
        created_at = item.get("created_at")
        if not isinstance(created_at, datetime):
            created_at = datetime.now(timezone.utc)
        payload = json.dumps(item, default=_json_default)

        try:
            async with self._pool.acquire() as conn:
                await conn.execute(
                    f"INSERT INTO {self._table} (id, data, created_at) VALUES ($1, $2::jsonb, $3)",
                    doc_id,
                    payload,
                    created_at,
                )
            return _PostgresInsertResult(doc_id)
        except asyncpg.UniqueViolationError as exc:
            raise DuplicateKeyError(str(exc)) from exc

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> _PostgresUpdateResult:
        existing = await self.find_one(query)
        if existing:
            doc_id = str(existing.pop("_id"))
            if "$set" in update:
                existing.update(update["$set"])
            payload = json.dumps(existing, default=_json_default)
            async with self._pool.acquire() as conn:
                await conn.execute(
                    f"UPDATE {self._table} SET data = $1::jsonb WHERE id = $2",
                    payload,
                    doc_id,
                )
            return _PostgresUpdateResult(1, 1)

        if upsert:
            new_doc = dict(query)
            if "$set" in update:
                new_doc.update(update["$set"])
            await self.insert_one(new_doc)
            return _PostgresUpdateResult(0, 1)

        return _PostgresUpdateResult(0, 0)


class _PostgresDatabase:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        self.opportunities = _PostgresCollection(pool, "opportunities")
        self.product_specs = _PostgresCollection(pool, "product_specs")
        self.quick_leads = _PostgresCollection(pool, "quick_leads")
        self.live_products = _PostgresCollection(pool, "live_products")
        self.revenue_events = _PostgresCollection(pool, "revenue_events")
        self.agent_states = _PostgresCollection(pool, "agent_states")
        self.agent_logs = _PostgresCollection(pool, "agent_logs")
        self.team_messages = _PostgresCollection(pool, "team_messages")
        self.missions = _PostgresCollection(pool, "missions")
        self.media_jobs = _PostgresCollection(pool, "media_jobs")
        self.rellybee_projects = _PostgresCollection(pool, "rellybee_projects")
        self.rellybee_agents = _PostgresCollection(pool, "rellybee_agents")
        self.coding_builds = _PostgresCollection(pool, "coding_builds")

    async def init_schema(self) -> None:
        tables = [
            "opportunities",
            "product_specs",
            "quick_leads",
            "live_products",
            "revenue_events",
            "agent_states",
            "agent_logs",
            "team_messages",
            "missions",
            "media_jobs",
            "rellybee_projects",
            "rellybee_agents",
            "coding_builds",
        ]
        async with self.pool.acquire() as conn:
            for tbl in tables:
                await conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {tbl} (
                        id TEXT PRIMARY KEY,
                        data JSONB NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE INDEX IF NOT EXISTS ix_{tbl}_created_at ON {tbl} (created_at DESC);
                    """
                )


class _InMemoryCursor:
    def __init__(self, docs: list[dict[str, Any]]):
        self._docs = list(docs)

    def sort(self, key: str, direction: int = DESCENDING) -> "_InMemoryCursor":
        reverse = direction == DESCENDING
        self._docs.sort(key=lambda d: d.get(key) or datetime.min.replace(tzinfo=timezone.utc), reverse=reverse)
        return self

    def limit(self, count: int) -> "_InMemoryCursor":
        self._docs = self._docs[:count]
        return self

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        if length is not None:
            return [dict(d) for d in self._docs[:length]]
        return [dict(d) for d in self._docs]


class _InMemoryInsertResult:
    def __init__(self, inserted_id: str):
        self.inserted_id = inserted_id


class _InMemoryUpdateResult:
    def __init__(self, matched_count: int, modified_count: int):
        self.matched_count = matched_count
        self.modified_count = modified_count


class _InMemoryCollection:
    def __init__(self, name: str, unique_keys: Optional[list[str]] = None):
        self.name = name
        self.unique_keys = unique_keys or []
        self._docs: list[dict[str, Any]] = []

    async def create_index(self, keys: Any, unique: bool = False, **kwargs: Any) -> None:
        if unique and isinstance(keys, str) and keys not in self.unique_keys:
            self.unique_keys.append(keys)

    def _matches(self, doc: dict[str, Any], query: dict[str, Any]) -> bool:
        for k, v in query.items():
            if k == "_id":
                if str(doc.get("_id")) != str(v):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        for doc in self._docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: Optional[dict[str, Any]] = None) -> _InMemoryCursor:
        q = query or {}
        matched = [dict(d) for d in self._docs if self._matches(d, q)]
        return _InMemoryCursor(matched)

    async def insert_one(self, doc: dict[str, Any]) -> _InMemoryInsertResult:
        item = dict(doc)
        if "_id" not in item:
            item["_id"] = uuid.uuid4().hex
        for uk in self.unique_keys:
            val = item.get(uk)
            if val is not None and any(d.get(uk) == val for d in self._docs):
                raise DuplicateKeyError(f"Duplicate key on {uk}: {val}")
        self._docs.append(item)
        return _InMemoryInsertResult(str(item["_id"]))

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> _InMemoryUpdateResult:
        for idx, doc in enumerate(self._docs):
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                self._docs[idx] = doc
                return _InMemoryUpdateResult(1, 1)
        if upsert:
            new_doc = dict(query)
            if "$set" in update:
                new_doc.update(update["$set"])
            await self.insert_one(new_doc)
            return _InMemoryUpdateResult(0, 1)
        return _InMemoryUpdateResult(0, 0)


class _InMemoryDatabase:
    def __init__(self) -> None:
        self.opportunities = _InMemoryCollection("opportunities", ["source_url"])
        self.product_specs = _InMemoryCollection("product_specs")
        self.quick_leads = _InMemoryCollection("quick_leads", ["source_url"])
        self.live_products = _InMemoryCollection("live_products")
        self.revenue_events = _InMemoryCollection("revenue_events")
        self.agent_states = _InMemoryCollection("agent_states", ["agent_id"])
        self.agent_logs = _InMemoryCollection("agent_logs")
        self.team_messages = _InMemoryCollection("team_messages")
        self.missions = _InMemoryCollection("missions")
        self.media_jobs = _InMemoryCollection("media_jobs", ["trailer_url"])
        self.rellybee_projects = _InMemoryCollection("rellybee_projects")
        self.rellybee_agents = _InMemoryCollection("rellybee_agents", ["agent_id"])
        self.coding_builds = _InMemoryCollection("coding_builds", ["spec_id"])


class DatabaseManager:
    def __init__(self) -> None:
        self.client: Optional[AsyncIOMotorClient] = None
        self.pg_pool: Optional[asyncpg.Pool] = None
        self.db: AsyncIOMotorDatabase | _PostgresDatabase | _InMemoryDatabase | None = None
        self.db_mode: str = "memory_fallback"
        self.is_memory_fallback: bool = True

    async def connect(self) -> None:
        settings = get_settings()
        pg_url = (settings.DATABASE_URL or "").strip()
        mongo_uri = (settings.MONGO_URI or "").strip()

        # 1. Prefer Supabase / PostgreSQL if DATABASE_URL is configured
        if pg_url and "<password>" not in pg_url:
            try:
                self.pg_pool = await asyncpg.create_pool(
                    dsn=pg_url,
                    min_size=1,
                    max_size=5,
                    statement_cache_size=0,  # Required for Supabase Transaction Pooler (port 6543)
                )
                pg_db = _PostgresDatabase(self.pg_pool)
                await pg_db.init_schema()
                self.db = pg_db
                self.db_mode = "supabase_postgres"
                self.is_memory_fallback = False
                await self._ensure_indexes()
                logger.info("Connected to Supabase PostgreSQL database.")
                return
            except Exception as exc:
                logger.warning("Supabase PostgreSQL connection failed (%s).", exc)

        # 2. Fallback to MongoDB Atlas if MONGO_URI is configured
        is_mongo_placeholder = not mongo_uri or "<username>" in mongo_uri or "<password>" in mongo_uri
        if not is_mongo_placeholder:
            try:
                self.client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=5000)
                await self.client.admin.command("ping")
                self.db = self.client[settings.MONGO_DB_NAME]
                self.db_mode = "mongodb_atlas"
                self.is_memory_fallback = False
                await self._ensure_indexes()
                logger.info("Connected to MongoDB Atlas (%s)", settings.MONGO_DB_NAME)
                return
            except Exception as exc:
                logger.warning("MongoDB connection failed (%s). Falling back to in-memory store.", exc)

        # 3. Clean in-memory fallback
        self.db = _InMemoryDatabase()
        self.db_mode = "memory_fallback"
        self.is_memory_fallback = True
        await self._ensure_indexes()
        logger.info("Using in-memory database fallback (set DATABASE_URL for Supabase or MONGO_URI for MongoDB).")

    async def _ensure_indexes(self) -> None:
        assert self.db is not None
        await self.db.opportunities.create_index("source_url", unique=True)
        await self.db.opportunities.create_index([("created_at", DESCENDING)])
        await self.db.product_specs.create_index("opportunity_id")
        await self.db.quick_leads.create_index("source_url", unique=True)
        await self.db.quick_leads.create_index([("created_at", DESCENDING)])
        await self.db.live_products.create_index([("created_at", DESCENDING)])
        await self.db.revenue_events.create_index([("created_at", DESCENDING)])
        await self.db.agent_states.create_index("agent_id", unique=True)
        await self.db.agent_logs.create_index([("created_at", DESCENDING)])
        await self.db.agent_logs.create_index([("agent_id", ASCENDING)])
        await self.db.team_messages.create_index([("created_at", DESCENDING)])
        await self.db.missions.create_index([("created_at", DESCENDING)])
        await self.db.media_jobs.create_index("trailer_url", unique=True)
        await self.db.media_jobs.create_index([("created_at", DESCENDING)])
        await self.db.rellybee_projects.create_index([("created_at", DESCENDING)])
        await self.db.rellybee_agents.create_index("agent_id", unique=True)
        await self.db.coding_builds.create_index("spec_id", unique=True)

    async def close(self) -> None:
        if self.pg_pool is not None:
            await self.pg_pool.close()
            self.pg_pool = None
        if self.client is not None:
            self.client.close()
            self.client = None


db_manager = DatabaseManager()


def serialize_doc(doc: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if doc is None:
        return None
    out = dict(doc)
    if "_id" in out:
        out["id"] = str(out.pop("_id"))
    for key, val in list(out.items()):
        if isinstance(val, datetime):
            out[key] = val.isoformat()
    return out
