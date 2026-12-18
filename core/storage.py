"""
SwarmRoute persistence.

Deliberately small: three tables, one connection, no ORM, no migrations
framework. Everything that references a model stores `provider` and `model_id`
separately so a second provider needs no schema change.

Tables:
  discovered_models  what each provider offers (cache across restarts)
  model_stats        success/failure/latency/cooldown per provider+model
  provider_status    provider-wide cooldown and disable flags
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import aiosqlite

from core.models import ErrorType, ModelInfo, ModelStats, ProviderStatus

log = logging.getLogger("swarmroute.storage")

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS discovered_models (
    provider           TEXT    NOT NULL,
    model_id           TEXT    NOT NULL,
    namespaced_id      TEXT    NOT NULL,
    display_name       TEXT,
    context_length     INTEGER,
    supports_tools     INTEGER NOT NULL DEFAULT 0,
    supports_streaming INTEGER NOT NULL DEFAULT 1,
    is_free            INTEGER NOT NULL DEFAULT 0,
    is_available       INTEGER NOT NULL DEFAULT 1,
    quality_score      REAL    NOT NULL DEFAULT 0.0,
    raw_json           TEXT,
    discovered_at      REAL    NOT NULL,
    updated_at         REAL    NOT NULL,
    PRIMARY KEY (provider, model_id)
);

CREATE TABLE IF NOT EXISTS model_stats (
    provider             TEXT    NOT NULL,
    model_id             TEXT    NOT NULL,
    success_count        INTEGER NOT NULL DEFAULT 0,
    failure_count        INTEGER NOT NULL DEFAULT 0,
    average_latency_ms   REAL,
    last_success_at      REAL,
    last_failure_at      REAL,
    model_cooldown_until REAL,
    last_error_type      TEXT,
    updated_at           REAL    NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, model_id)
);

CREATE TABLE IF NOT EXISTS provider_status (
    provider           TEXT PRIMARY KEY,
    cooldown_until     REAL,
    disabled           INTEGER NOT NULL DEFAULT 0,
    last_error_type    TEXT,
    last_error_message TEXT,
    updated_at         REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_models_provider ON discovered_models (provider);
CREATE INDEX IF NOT EXISTS idx_stats_cooldown ON model_stats (model_cooldown_until);
"""

# Exponentially weighted latency: new value counts 30%.
_LATENCY_ALPHA = 0.3
# Hard ceiling for any cooldown, regardless of Retry-After.
_MAX_COOLDOWN_SECONDS = 3600.0


class Storage:
    """Async SQLite store. Call `init()` once before use, `close()` at shutdown."""

    def __init__(self, path: str = "swarmroute.sqlite3", max_cooldown_seconds: float = _MAX_COOLDOWN_SECONDS) -> None:
        self.path = path
        self.max_cooldown_seconds = max_cooldown_seconds
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def init(self) -> None:
        if self._db is not None:
            return

        if self.path not in {":memory:", ""}:
            parent = Path(self.path).expanduser().resolve().parent
            parent.mkdir(parents=True, exist_ok=True)

        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        # WAL keeps concurrent reads from blocking on the writer.
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")
        await db.execute("PRAGMA busy_timeout=5000")
        await db.executescript(_SCHEMA)

        row = await _fetchone(db, "SELECT version FROM schema_version LIMIT 1")
        if row is None:
            await db.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        elif int(row["version"]) != SCHEMA_VERSION:
            # Early-stage database: stats are disposable, so rebuild rather than
            # carry migration machinery. Discovery refills within one refresh.
            log.warning(
                "SwarmRoute database schema %s != %s. Resetting stats tables.",
                row["version"],
                SCHEMA_VERSION,
            )
            await db.executescript(
                "DROP TABLE IF EXISTS discovered_models;"
                "DROP TABLE IF EXISTS model_stats;"
                "DROP TABLE IF EXISTS provider_status;"
            )
            await db.executescript(_SCHEMA)
            await db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))

        await db.commit()
        self._db = db

    async def close(self) -> None:
        async with self._lock:
            if self._db is not None:
                await self._db.close()
                self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Storage.init() must be awaited before use")
        return self._db

    # ------------------------------------------------------------------
    # Model discovery
    # ------------------------------------------------------------------

    async def upsert_models(self, models: list[ModelInfo]) -> None:
        if not models:
            return
        now = time.time()
        rows = [
            (
                m.provider,
                m.model_id,
                m.namespaced_id,
                m.display_name,
                m.context_length,
                int(m.supports_tools),
                int(m.supports_streaming),
                int(m.is_free),
                int(m.is_available),
                float(m.quality_score),
                json.dumps(m.raw)[:20000] if m.raw else None,
                now,
                now,
            )
            for m in models
        ]
        async with self._lock:
            await self.db.executemany(
                """
                INSERT INTO discovered_models (
                    provider, model_id, namespaced_id, display_name, context_length,
                    supports_tools, supports_streaming, is_free, is_available,
                    quality_score, raw_json, discovered_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, model_id) DO UPDATE SET
                    namespaced_id      = excluded.namespaced_id,
                    display_name       = excluded.display_name,
                    context_length     = excluded.context_length,
                    supports_tools     = excluded.supports_tools,
                    supports_streaming = excluded.supports_streaming,
                    is_free            = excluded.is_free,
                    is_available       = excluded.is_available,
                    quality_score      = excluded.quality_score,
                    raw_json           = excluded.raw_json,
                    updated_at         = excluded.updated_at
                """,
                rows,
            )
            await self.db.commit()

    async def mark_models_unavailable(self, provider: str, keep_model_ids: list[str]) -> None:
        """Models that vanished from discovery are flagged, never deleted."""
        async with self._lock:
            if keep_model_ids:
                placeholders = ",".join("?" for _ in keep_model_ids)
                await self.db.execute(
                    f"""
                    UPDATE discovered_models SET is_available=0, updated_at=?
                    WHERE provider=? AND model_id NOT IN ({placeholders})
                    """,
                    (time.time(), provider, *keep_model_ids),
                )
            else:
                await self.db.execute(
                    "UPDATE discovered_models SET is_available=0, updated_at=? WHERE provider=?",
                    (time.time(), provider),
                )
            await self.db.commit()

    async def get_models(self, provider: str | None = None, available_only: bool = True) -> list[ModelInfo]:
        """Cached discovery, used at startup before the first live refresh."""
        sql = "SELECT * FROM discovered_models WHERE 1=1"
        params: list[Any] = []
        if provider:
            sql += " AND provider=?"
            params.append(provider)
        if available_only:
            sql += " AND is_available=1"
        sql += " ORDER BY is_free DESC, context_length DESC, model_id ASC"

        rows = await _fetchall(self.db, sql, tuple(params))
        return [
            ModelInfo(
                provider=r["provider"],
                model_id=r["model_id"],
                display_name=r["display_name"],
                context_length=r["context_length"],
                supports_tools=bool(r["supports_tools"]),
                supports_streaming=bool(r["supports_streaming"]),
                is_free=bool(r["is_free"]),
                is_available=bool(r["is_available"]),
                quality_score=float(r["quality_score"] or 0.0),
                raw=json.loads(r["raw_json"]) if r["raw_json"] else {},
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Model stats
    # ------------------------------------------------------------------

    async def get_stats(self, provider: str, model_id: str) -> ModelStats:
        row = await _fetchone(
            self.db,
            "SELECT * FROM model_stats WHERE provider=? AND model_id=?",
            (provider, model_id),
        )
        if row is None:
            return ModelStats(provider=provider, model_id=model_id)
        return _row_to_stats(row)

    async def get_all_stats(self) -> dict[tuple[str, str], ModelStats]:
        rows = await _fetchall(self.db, "SELECT * FROM model_stats")
        out: dict[tuple[str, str], ModelStats] = {}
        for row in rows:
            stat = _row_to_stats(row)
            out[(stat.provider, stat.model_id)] = stat
        return out

    async def record_success(self, provider: str, model_id: str, latency_ms: float) -> None:
        now = time.time()
        async with self._lock:
            row = await _fetchone(
                self.db,
                "SELECT average_latency_ms FROM model_stats WHERE provider=? AND model_id=?",
                (provider, model_id),
            )
            previous = row["average_latency_ms"] if row else None
            average = (
                float(latency_ms)
                if previous is None
                else (1 - _LATENCY_ALPHA) * float(previous) + _LATENCY_ALPHA * float(latency_ms)
            )
            await self.db.execute(
                """
                INSERT INTO model_stats (
                    provider, model_id, success_count, failure_count, average_latency_ms,
                    last_success_at, model_cooldown_until, last_error_type, updated_at
                ) VALUES (?, ?, 1, 0, ?, ?, NULL, NULL, ?)
                ON CONFLICT(provider, model_id) DO UPDATE SET
                    success_count        = success_count + 1,
                    average_latency_ms   = ?,
                    last_success_at      = ?,
                    model_cooldown_until = NULL,
                    last_error_type      = NULL,
                    updated_at           = ?
                """,
                (provider, model_id, average, now, now, average, now, now),
            )
            await self.db.commit()

    async def record_failure(
        self,
        provider: str,
        model_id: str,
        error_type: ErrorType,
        cooldown_seconds: float | None = None,
    ) -> float | None:
        """Increment failures and optionally start a model cooldown. Returns the deadline."""
        now = time.time()
        cooldown_until: float | None = None
        if cooldown_seconds is not None:
            cooldown_until = now + min(float(cooldown_seconds), self.max_cooldown_seconds)

        async with self._lock:
            await self.db.execute(
                """
                INSERT INTO model_stats (
                    provider, model_id, success_count, failure_count, average_latency_ms,
                    last_failure_at, model_cooldown_until, last_error_type, updated_at
                ) VALUES (?, ?, 0, 1, NULL, ?, ?, ?, ?)
                ON CONFLICT(provider, model_id) DO UPDATE SET
                    failure_count        = failure_count + 1,
                    last_failure_at      = ?,
                    model_cooldown_until = ?,
                    last_error_type      = ?,
                    updated_at           = ?
                """,
                (
                    provider, model_id, now, cooldown_until, error_type.value, now,
                    now, cooldown_until, error_type.value, now,
                ),
            )
            await self.db.commit()
        return cooldown_until

    async def clear_model_cooldown(self, provider: str, model_id: str) -> None:
        async with self._lock:
            await self.db.execute(
                "UPDATE model_stats SET model_cooldown_until=NULL, updated_at=? WHERE provider=? AND model_id=?",
                (time.time(), provider, model_id),
            )
            await self.db.commit()

    async def cooling_models(self) -> dict[str, float]:
        """Namespaced ID -> seconds remaining. Used by /health."""
        now = time.time()
        rows = await _fetchall(
            self.db,
            "SELECT provider, model_id, model_cooldown_until FROM model_stats WHERE model_cooldown_until > ?",
            (now,),
        )
        return {f"{r['provider']}/{r['model_id']}": round(r["model_cooldown_until"] - now, 1) for r in rows}

    # ------------------------------------------------------------------
    # Provider status
    # ------------------------------------------------------------------

    async def get_provider_status(self, provider: str) -> ProviderStatus:
        row = await _fetchone(self.db, "SELECT * FROM provider_status WHERE provider=?", (provider,))
        if row is None:
            return ProviderStatus(provider=provider)
        return ProviderStatus(
            provider=row["provider"],
            cooldown_until=row["cooldown_until"],
            disabled=bool(row["disabled"]),
            last_error_type=ErrorType(row["last_error_type"]) if row["last_error_type"] else None,
            last_error_message=row["last_error_message"],
        )

    async def set_provider_status(
        self,
        provider: str,
        cooldown_seconds: float | None = None,
        disabled: bool = False,
        error_type: ErrorType | None = None,
        message: str | None = None,
    ) -> ProviderStatus:
        now = time.time()
        cooldown_until = (
            now + min(float(cooldown_seconds), self.max_cooldown_seconds) if cooldown_seconds is not None else None
        )
        # Error messages can echo upstream text; never persist a key-like string.
        safe_message = _redact(message)[:500] if message else None

        async with self._lock:
            await self.db.execute(
                """
                INSERT INTO provider_status (
                    provider, cooldown_until, disabled, last_error_type, last_error_message, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    cooldown_until     = excluded.cooldown_until,
                    disabled           = excluded.disabled,
                    last_error_type    = excluded.last_error_type,
                    last_error_message = excluded.last_error_message,
                    updated_at         = excluded.updated_at
                """,
                (provider, cooldown_until, int(disabled), error_type.value if error_type else None, safe_message, now),
            )
            await self.db.commit()

        return ProviderStatus(
            provider=provider,
            cooldown_until=cooldown_until,
            disabled=disabled,
            last_error_type=error_type,
            last_error_message=safe_message,
        )

    async def clear_provider_cooldown(self, provider: str, force: bool = False) -> None:
        """Clear an expired cooldown. `force` also re-enables a disabled provider."""
        status = await self.get_provider_status(provider)
        expired = status.cooldown_until is not None and status.cooldown_until <= time.time()
        if not force and not expired:
            return
        async with self._lock:
            await self.db.execute(
                "UPDATE provider_status SET cooldown_until=NULL, disabled=?, updated_at=? WHERE provider=?",
                (0 if force else int(status.disabled), time.time(), provider),
            )
            await self.db.commit()

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------

    async def reset_stats(self) -> None:
        async with self._lock:
            await self.db.execute("DELETE FROM model_stats")
            await self.db.execute("DELETE FROM provider_status")
            await self.db.commit()

    async def snapshot(self) -> dict[str, Any]:
        models = await _fetchone(self.db, "SELECT COUNT(*) AS c FROM discovered_models WHERE is_available=1")
        stats = await _fetchone(self.db, "SELECT COUNT(*) AS c FROM model_stats")
        return {
            "db_path": self.path,
            "available_models": models["c"] if models else 0,
            "tracked_models": stats["c"] if stats else 0,
            "cooling_models": await self.cooling_models(),
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _fetchone(db: aiosqlite.Connection, sql: str, params: tuple = ()) -> aiosqlite.Row | None:
    async with db.execute(sql, params) as cursor:
        return await cursor.fetchone()


async def _fetchall(db: aiosqlite.Connection, sql: str, params: tuple = ()) -> list[aiosqlite.Row]:
    async with db.execute(sql, params) as cursor:
        return list(await cursor.fetchall())


def _row_to_stats(row: aiosqlite.Row) -> ModelStats:
    return ModelStats(
        provider=row["provider"],
        model_id=row["model_id"],
        success_count=row["success_count"],
        failure_count=row["failure_count"],
        average_latency_ms=row["average_latency_ms"],
        last_success_at=row["last_success_at"],
        last_failure_at=row["last_failure_at"],
        model_cooldown_until=row["model_cooldown_until"],
        last_error_type=ErrorType(row["last_error_type"]) if row["last_error_type"] else None,
    )


def _redact(text: str) -> str:
    import re

    text = re.sub(r"sk-or-[a-zA-Z0-9_-]{8,}", "sk-or-***", text)
    text = re.sub(
        r"\b(?:rqst|vaay|cfut|zb_l|gsk_)[a-zA-Z0-9._-]{8,}",
        "***",
        text,
    )
    text = re.sub(r"AQ\.[a-zA-Z0-9._-]{8,}", "***", text)
    return text
