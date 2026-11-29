"""
Per-Agent Input-Addressed Cache (`backend/agents/agent_io_cache.py`)
====================================================================
Persists the exact input payload, deterministic SHA-256 `input_hash`, and
evaluated output payload of every specialist agent in PostgreSQL (`agent_io_cache`)
with an in-memory mirror.

Core Rule:
  - Before any agent calls the LLM (`client.chat.complete`), it computes a canonical
    fingerprint of its fetched input data (`compute_input_hash(input_payload)`).
  - If `input_hash` matches the stored `input_hash` for `(ticker, agent_name)` in
    PostgreSQL, the agent skips the LLM call completely (0 tokens used, <5ms) and
    returns the cached `output_payload`.
  - If the input data has changed (e.g. a new news article arrived, a new daily bar
    closed, fundamentals updated, or an upstream sub-agent output changed), only
    that specific agent re-runs its LLM inference and updates `(input_payload,
    input_hash, output_payload)` in PostgreSQL.
"""

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from loguru import logger
from agents.db import query
from agents.metrics import cache_hits

_cache_table_lock = threading.Lock()
_cache_table_ready = False

# Fast in-memory mirror: (ticker, agent_name) -> {"input_hash": str, "input_payload": dict, "output_payload": dict, "updated_at": str}
_MEM_AGENT_IO_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def ensure_agent_io_cache_table() -> None:
    """Idempotently creates the `agent_io_cache` table in PostgreSQL."""
    global _cache_table_ready
    if _cache_table_ready:
        return
    with _cache_table_lock:
        if _cache_table_ready:
            return
        try:
            query(
                """
                CREATE TABLE IF NOT EXISTS agent_io_cache (
                    id SERIAL PRIMARY KEY,
                    ticker VARCHAR(24) NOT NULL,
                    agent_name VARCHAR(64) NOT NULL,
                    input_hash VARCHAR(64) NOT NULL,
                    input_payload JSONB NOT NULL,
                    output_payload JSONB NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (ticker, agent_name)
                );
                CREATE INDEX IF NOT EXISTS idx_agent_io_cache_lookup
                    ON agent_io_cache (ticker, agent_name, input_hash);
                """
            )
            _cache_table_ready = True
        except Exception as exc:
            logger.debug(f"[AgentIO Cache] Table init skipped (using memory mirror): {exc}")


def _canonicalize_for_hash(obj: Any) -> Any:
    """
    Normalizes volatile fields (such as runtime timestamps, evaluation IDs, or
    floating-point jitter) so identical logical inputs produce the exact same SHA-256 hash.
    """
    VOLATILE_KEYS = {
        "created_at",
        "updated_at",
        "as_of",
        "date",
        "duration_ms",
        "latency_ms",
        "_cache_hit",
        "_cached_at",
        "_input_hash",
    }
    if isinstance(obj, dict):
        return {
            str(k): _canonicalize_for_hash(v)
            for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))
            if str(k) not in VOLATILE_KEYS
        }
    if isinstance(obj, (list, tuple)):
        return [_canonicalize_for_hash(x) for x in obj]
    if isinstance(obj, float):
        # Round floats to 4 decimal places so minor intraday tick noise doesn't invalidate fundamentals/risk unnecessarily
        return round(obj, 4)
    return obj


def compute_input_hash(input_payload: Any) -> str:
    """Computes a deterministic SHA-256 hex digest of the canonicalized input payload."""
    canonical = _canonicalize_for_hash(input_payload)
    serialized = json.dumps(canonical, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def get_cached_agent_output(
    ticker: str,
    agent_name: str,
    input_payload: Any,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Checks if `(ticker, agent_name)` already has a cached output for the exact
    `input_payload` hash.
    Returns `(cached_output_or_None, computed_input_hash)`.
    """
    clean_t = (ticker or "GENERAL").upper().strip()
    clean_ag = (agent_name or "agent").lower().strip()
    in_hash = compute_input_hash(input_payload)
    key = (clean_t, clean_ag)

    # 1. Check in-memory mirror first
    mem_entry = _MEM_AGENT_IO_CACHE.get(key)
    if mem_entry and mem_entry.get("input_hash") == in_hash:
        out = dict(mem_entry["output_payload"])
        out["_cache_hit"] = True
        out["_input_hash"] = in_hash
        try:
            cache_hits.labels(ticker=clean_t).inc()
        except Exception:
            pass
        logger.info(
            f"[Agent I/O Cache HIT (RAM) | {clean_ag.upper()} | {clean_t}] "
            f"Input unchanged (hash={in_hash[:12]}...) -> Skipping LLM call (0 tokens)."
        )
        return out, in_hash

    # 2. Check PostgreSQL `agent_io_cache`
    ensure_agent_io_cache_table()
    try:
        res = query(
            """SELECT input_hash, input_payload, output_payload, updated_at
               FROM agent_io_cache
               WHERE ticker = %s AND agent_name = %s""",
            [clean_t, clean_ag],
        )
        if res.rows:
            row = res.rows[0]
            stored_hash = row.get("input_hash")
            raw_out = row.get("output_payload")
            parsed_out = json.loads(raw_out) if isinstance(raw_out, str) else raw_out
            raw_in = row.get("input_payload")
            parsed_in = json.loads(raw_in) if isinstance(raw_in, str) else raw_in

            if isinstance(parsed_out, dict):
                _MEM_AGENT_IO_CACHE[key] = {
                    "input_hash": stored_hash,
                    "input_payload": parsed_in,
                    "output_payload": parsed_out,
                    "updated_at": str(row.get("updated_at")),
                }
                if stored_hash == in_hash:
                    try:
                        query(
                            """UPDATE agent_io_cache
                               SET hit_count = hit_count + 1
                               WHERE ticker = %s AND agent_name = %s""",
                            [clean_t, clean_ag],
                        )
                    except Exception:
                        pass
                    try:
                        cache_hits.labels(ticker=clean_t).inc()
                    except Exception:
                        pass
                    out = dict(parsed_out)
                    out["_cache_hit"] = True
                    out["_input_hash"] = in_hash
                    logger.info(
                        f"[Agent I/O Cache HIT (PostgreSQL) | {clean_ag.upper()} | {clean_t}] "
                        f"Input unchanged (hash={in_hash[:12]}...) -> Skipping LLM call (0 tokens)."
                    )
                    return out, in_hash
                else:
                    logger.info(
                        f"[Agent I/O Cache MISS | {clean_ag.upper()} | {clean_t}] "
                        f"Input changed (old={str(stored_hash)[:10]}.. != new={in_hash[:10]}..) -> Running agent LLM."
                    )
    except Exception as exc:
        logger.debug(f"[AgentIO Cache] DB lookup fallback for {clean_ag} ({clean_t}): {exc}")

    return None, in_hash


def save_agent_io_cache(
    ticker: str,
    agent_name: str,
    input_payload: Any,
    output_payload: Dict[str, Any],
    input_hash: Optional[str] = None,
) -> str:
    """
    Saves the agent's `input_payload`, `input_hash`, and `output_payload` into
    PostgreSQL (`agent_io_cache`) and updates the in-memory mirror.
    """
    clean_t = (ticker or "GENERAL").upper().strip()
    clean_ag = (agent_name or "agent").lower().strip()
    in_hash = input_hash or compute_input_hash(input_payload)
    key = (clean_t, clean_ag)

    clean_out = dict(output_payload or {})
    clean_out["_cache_hit"] = False
    clean_out["_input_hash"] = in_hash

    _MEM_AGENT_IO_CACHE[key] = {
        "input_hash": in_hash,
        "input_payload": input_payload,
        "output_payload": clean_out,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    ensure_agent_io_cache_table()
    try:
        in_json = json.dumps(input_payload, ensure_ascii=False, default=str)
        out_json = json.dumps(clean_out, ensure_ascii=False, default=str)
        query(
            """INSERT INTO agent_io_cache (ticker, agent_name, input_hash, input_payload, output_payload, hit_count, updated_at)
               VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, 0, NOW())
               ON CONFLICT (ticker, agent_name) DO UPDATE SET
                   input_hash = EXCLUDED.input_hash,
                   input_payload = EXCLUDED.input_payload,
                   output_payload = EXCLUDED.output_payload,
                   updated_at = NOW()""",
            [clean_t, clean_ag, in_hash, in_json, out_json],
        )
    except Exception as exc:
        logger.debug(f"[AgentIO Cache] DB write skipped for {clean_ag} ({clean_t}): {exc}")

    return in_hash
