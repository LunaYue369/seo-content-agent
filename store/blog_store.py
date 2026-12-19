"""Draft storage: one JSON file per merchant, thread-safe, with a publish claim that prevents double publishing."""

import json
import logging
import threading
import time
from pathlib import Path

import config as cfg

log = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _get_lock(merchant_id: str) -> threading.Lock:
    with _locks_lock:
        if merchant_id not in _locks:
            _locks[merchant_id] = threading.Lock()
        return _locks[merchant_id]


def _store_path(merchant_id: str) -> Path:
    return cfg.STORE_DIR / f"drafts_{merchant_id}.json"


def _load(merchant_id: str) -> list[dict]:
    path = _store_path(merchant_id)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        log.error("[%s] could not load the draft store: %s", merchant_id, e)
        return []


def _save(merchant_id: str, drafts: list[dict]) -> None:
    path = _store_path(merchant_id)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(drafts, f, indent=2, ensure_ascii=False)
    except OSError as e:
        log.error("[%s] could not save the draft store: %s", merchant_id, e)


def save_draft(
    merchant_id: str,
    title: str,
    filename: str,
    preview_url: str,
    blog_data: dict,
    review_score: int = 0,
    session_id: str = "",
    image_paths: dict[str, str] | None = None,
) -> None:
    """Save one draft record."""
    record = {
        "title": title,
        "filename": filename,
        "preview_url": preview_url,
        "content_html": blog_data.get("content_html", ""),
        "excerpt": blog_data.get("excerpt", ""),
        "tags": blog_data.get("tags", []),
        "seo_slug": blog_data.get("seo_slug", ""),
        "image_alts": blog_data.get("image_alts", {}),
        "review_score": review_score,
        "session_id": session_id,
        "image_paths": image_paths or {},
        "status": "draft",
        "created_at": time.time(),
    }

    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)
        drafts.append(record)
        _save(merchant_id, drafts)

    log.info("[%s] draft saved: %s (score=%d)", merchant_id, title, review_score)


_PUBLISH_LEASE_SECONDS = 600


def _lease_expired(draft: dict, now: float) -> bool:
    started_at = draft.get("publish_started_at") or 0
    return (now - started_at) >= _PUBLISH_LEASE_SECONDS


def try_claim_publish(merchant_id: str, session_id: str) -> tuple[bool, dict]:
    """Atomically claim the right to publish a draft; an expired claim can be taken over."""
    now = time.time()
    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)
        for d in drafts:
            if d.get("session_id") != session_id:
                continue

            status = d.get("status", "draft")

            if status == "published":
                log.info("[%s] publish claim refused (already published): %s", merchant_id, d.get("title", ""))
                return False, dict(d)

            if status == "publishing":
                if not _lease_expired(d, now):
                    log.info("[%s] publish claim refused (publishing in progress, lease not expired): %s",
                             merchant_id, d.get("title", ""))
                    return False, dict(d)
                log.warning("[%s] publishing lease expired %.0f seconds ago, taking over: %s",
                            merchant_id, now - (d.get("publish_started_at") or 0),
                            d.get("title", ""))

            d["status"] = "publishing"
            d["publish_started_at"] = now
            _save(merchant_id, drafts)
            log.info("[%s] publish claim granted: %s", merchant_id, d.get("title", ""))
            return True, dict(d)

        return False, {}


def mark_published(merchant_id: str, session_id: str, wp_result: dict) -> None:
    """Record that a draft was published, with its WordPress id and URL."""
    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)
        for d in drafts:
            if d.get("session_id") == session_id:
                d["status"] = "published"
                d["wp_post_url"] = wp_result.get("post_url", "")
                d["wp_edit_url"] = wp_result.get("edit_url", "")
                d["wp_post_id"] = wp_result.get("post_id", 0)
                d["published_at"] = time.time()
                _save(merchant_id, drafts)
                log.info("[%s] marked as published: %s -> %s",
                         merchant_id, d.get("title", ""), d["wp_post_url"])
                return
    log.warning("[%s] mark_published found no draft: %s", merchant_id, session_id)


def release_publish_claim(merchant_id: str, session_id: str) -> None:
    """Release a claim after a failed publish so the user can retry."""
    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)
        for d in drafts:
            if d.get("session_id") == session_id and d.get("status") == "publishing":
                d["status"] = "draft"
                d.pop("publish_started_at", None)
                _save(merchant_id, drafts)
                log.info("[%s] publish failed, claim released (can retry): %s",
                         merchant_id, d.get("title", ""))
                return


def get_recent_titles(merchant_id: str, limit: int = 10) -> list[str]:
    """Recent titles of a merchant, used to avoid repeating topics."""
    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)

    drafts.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return [d["title"] for d in drafts[:limit]]


def get_drafts(merchant_id: str, limit: int = 20) -> list[dict]:
    """A merchant's drafts."""
    lock = _get_lock(merchant_id)
    with lock:
        drafts = _load(merchant_id)

    drafts.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return drafts[:limit]
