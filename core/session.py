"""Chat session state, one per Slack thread: GATHERING, CONFIRMING, GENERATING, REVIEWING. Persisted to disk, thread-safe."""

import json
import logging
import threading
import time

import config as cfg

log = logging.getLogger(__name__)

_lock = threading.Lock()

_sessions: dict[str, dict] = {}


def make_key(channel: str, thread_ts: str) -> str:
    """The composite key of a session."""
    return f"{channel}:{thread_ts}"

GATHERING = "gathering_info"
CONFIRMING = "confirming"
GENERATING = "generating"
REVIEWING = "reviewing"
DONE = "done"

_STORE_FILE = cfg.STORE_DIR / "chat_sessions.json"

_SET_FIELDS = ("_downloaded_file_ids",)


def _to_jsonable(sess: dict) -> dict:
    out = dict(sess)
    for field in _SET_FIELDS:
        if field in out and isinstance(out[field], set):
            out[field] = sorted(out[field])
    return out


def _save_unlocked() -> None:
    try:
        data = {ts: _to_jsonable(s) for ts, s in _sessions.items()}
        _STORE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STORE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        tmp.replace(_STORE_FILE)
    except Exception as e:
        log.warning("could not persist sessions (ignored; only affects recovery after a restart): %s", e)


def persist() -> None:
    """Write all sessions to disk; for callers that changed a session dict directly."""
    with _lock:
        _save_unlocked()


def load_from_disk() -> int:
    """Restore sessions at startup; sessions stuck in GENERATING are reset."""
    if not _STORE_FILE.exists():
        return 0

    try:
        with open(_STORE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log.error("session file is corrupt, recovery skipped: %s", e)
        return 0

    restored = 0
    fixed_stage = 0
    migrated = 0
    with _lock:
        for stored_key, sess in (data or {}).items():
            if not isinstance(sess, dict):
                continue

            for field in _SET_FIELDS:
                sess[field] = set(sess.get(field) or [])

            channel = sess.get("channel", "")
            thread_ts = sess.get("thread_ts", stored_key)
            key = sess.get("key") or (make_key(channel, thread_ts) if channel else stored_key)
            if key != stored_key:
                migrated += 1
            sess["key"] = key
            sess.setdefault("thread_ts", thread_ts)

            if not sess.get("last_active_at"):
                sess["last_active_at"] = sess.get("created_at") or time.time()

            if sess.get("stage") == GENERATING:
                sess["stage"] = REVIEWING if sess.get("draft") else GATHERING
                fixed_stage += 1

            _sessions[key] = sess
            restored += 1

    log.info("restored %d chat sessions (%d stuck in generating were reset, %d old-format keys migrated)",
             restored, fixed_stage, migrated)
    return restored


def get_or_create(thread_ts: str, channel: str) -> dict:
    """Return the session for a thread, creating it if needed."""
    key = make_key(channel, thread_ts)
    with _lock:
        if key not in _sessions:
            _sessions[key] = {
                "key": key,
                "thread_ts": thread_ts,
                "channel": channel,
                "stage": GATHERING,
                "messages": [],
                "params": {},
                "creative_brief": {},
                "user_image_requests": {},
                "user_images": [],
                "language": "en",
                "draft": {},
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "api_calls": 0,
                    "estimated_cost": 0.0,
                },
                "created_at": time.time(),
                "last_active_at": time.time(),
                "_downloaded_file_ids": set(),
            }
            _save_unlocked()
        return _sessions[key]


def get(key: str) -> dict | None:
    """Return an existing session or None."""
    with _lock:
        return _sessions.get(key)


def update_stage(key: str, stage: str):
    """Move a session to another stage."""
    with _lock:
        if key in _sessions:
            _sessions[key]["stage"] = stage
            _touch_unlocked(_sessions[key])
            _save_unlocked()


def try_begin_generating(key: str) -> bool:
    """Atomically move a session to GENERATING; returns False if it already is."""
    with _lock:
        sess = _sessions.get(key)
        if sess is None:
            return False
        if sess.get("stage") == GENERATING:
            return False
        sess["stage"] = GENERATING
        _touch_unlocked(sess)
        _save_unlocked()
        return True


def _touch_unlocked(sess: dict) -> None:
    sess["last_active_at"] = time.time()


MAX_MESSAGES_PER_THREAD = 20


def add_message(key: str, role: str, content: str):
    """Append a message to the history, dropping the oldest past the limit."""
    with _lock:
        if key in _sessions:
            msgs = _sessions[key]["messages"]
            msgs.append({
                "role": role,
                "content": content,
            })
            if len(msgs) > MAX_MESSAGES_PER_THREAD:
                _sessions[key]["messages"] = msgs[-MAX_MESSAGES_PER_THREAD:]
            _touch_unlocked(_sessions[key])
            _save_unlocked()


def add_user_image(key: str, path: str):
    """Record an uploaded image path, without duplicates."""
    with _lock:
        if key in _sessions:
            if path not in _sessions[key]["user_images"]:
                _sessions[key]["user_images"].append(path)
                _touch_unlocked(_sessions[key])
                _save_unlocked()


def add_usage(key: str, prompt_tokens: int, completion_tokens: int, cost: float):
    """Add token usage to the session totals."""
    with _lock:
        if key in _sessions:
            u = _sessions[key]["usage"]
            u["prompt_tokens"] += prompt_tokens
            u["completion_tokens"] += completion_tokens
            u["api_calls"] += 1
            u["estimated_cost"] = round(u["estimated_cost"] + cost, 6)
            _touch_unlocked(_sessions[key])
            _save_unlocked()


def cleanup_old(max_age_hours: int = 24) -> int:
    """Remove sessions idle for longer than the given age."""
    cutoff = time.time() - max_age_hours * 3600
    with _lock:
        expired = [
            k for k, s in _sessions.items()
            if (s.get("last_active_at") or s.get("created_at") or 0) < cutoff
        ]
        for ts in expired:
            del _sessions[ts]
        if expired:
            _save_unlocked()
    if expired:
        log.info("removed %d sessions older than %dh", len(expired), max_age_hours)
    return len(expired)
