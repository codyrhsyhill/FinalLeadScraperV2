"""Lightweight JSON cache helpers with TTL support.

This module stores cache entries inside ``cache/<namespace>`` relative to the
project root. Entries are serialized as JSON and wrapped with metadata so we can
validate freshness quickly. The helpers are intentionally simple so they can be
used from the GUI threads without bringing in heavier dependencies.
"""
from __future__ import annotations

import json
import threading
import time
from hashlib import sha1
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "load_json_cache",
    "store_json_cache",
    "prune_json_cache",
    "clear_json_cache",
]

_CACHE_ROOT = Path(__file__).resolve().parent.parent / "cache"
_LOCK = threading.Lock()


def _namespace_dir(namespace: str) -> Path:
    if not namespace:
        raise ValueError("namespace must be a non-empty string")
    path = _CACHE_ROOT / namespace
    path.mkdir(parents=True, exist_ok=True)
    return path


def _key_to_path(namespace: str, key: str) -> Path:
    digest = sha1(key.encode("utf-8")).hexdigest()
    return _namespace_dir(namespace) / f"{digest}.json"


def load_json_cache(namespace: str, key: Any, max_age_s: float) -> Optional[Any]:
    """Return cached value if it exists and is not older than ``max_age_s``.

    ``key`` can be any JSON-serialisable object. ``None`` is returned when the
    entry is missing, expired or corrupted. ``max_age_s`` < 0 disables expiry.
    """
    try:
        key_txt = json.dumps(key, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("cache key must be JSON serialisable") from exc

    path = _key_to_path(namespace, key_txt)
    if not path.exists():
        return None

    try:
        with path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        # Corrupted cache entry; remove it so future reads don't keep failing.
        try:
            path.unlink()
        finally:
            return None

    if not isinstance(payload, dict) or "ts" not in payload:
        try:
            path.unlink()
        finally:
            return None

    if max_age_s >= 0 and (time.time() - float(payload["ts"])) > max_age_s:
        try:
            path.unlink()
        finally:
            return None

    return payload.get("value")


def store_json_cache(namespace: str, key: Any, value: Any) -> None:
    """Persist ``value`` for ``key`` in ``namespace``.

    The write is protected by a file-level lock to avoid concurrent writers from
    racing when the GUI triggers parallel scraper threads.
    """
    try:
        key_txt = json.dumps(key, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("cache key must be JSON serialisable") from exc

    path = _key_to_path(namespace, key_txt)
    payload = {"ts": time.time(), "value": value}

    with _LOCK:
        tmp_path = path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        tmp_path.replace(path)


def prune_json_cache(namespace: str, max_age_s: float) -> int:
    """Remove entries older than ``max_age_s`` and return the number removed."""
    if max_age_s < 0:
        return 0

    removed = 0
    threshold = time.time() - max_age_s
    directory = _namespace_dir(namespace)
    for path in directory.glob("*.json"):
        try:
            with path.open("r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except Exception:
            payload = None

        stale = True
        if isinstance(payload, dict) and "ts" in payload:
            try:
                stale = float(payload["ts"]) < threshold
            except Exception:
                stale = True

        if stale:
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
    return removed


def clear_json_cache(namespace: str) -> int:
    """Delete all entries for ``namespace`` and return the number removed."""
    removed = 0
    directory = _namespace_dir(namespace)
    for path in directory.glob("*.json"):
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            continue
    return removed
