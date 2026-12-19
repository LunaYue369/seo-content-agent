"""Usage ledger: tokens, images and cost of every model call, by merchant, agent and model."""

import json
import logging
import threading
import time
from pathlib import Path

import config as cfg

log = logging.getLogger(__name__)

_lock = threading.Lock()

_sessions: dict[str, dict] = {}

_thread_local = threading.local()


def set_current_session(session_id: str) -> None:
    """Set the active session id of the current thread."""
    _thread_local.session_id = session_id


def get_current_session() -> str:
    """The active session id of the current thread."""
    return getattr(_thread_local, "session_id", "")

_PRICE_TABLE = {
    "gpt-4.1": {"input": 2.00, "output": 8.00},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},
    "gpt-4.1-nano": {"input": 0.10, "output": 0.40},
    "gpt-5.2": {"input": 2.50, "output": 15.00},
    "claude-sonnet-5": {"input": 3.00, "output": 15.00},
    "claude-opus-4-8": {"input": 5.00, "output": 25.00},
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "doubao-seedream-4-5-251128": {"per_image": 0.02},
}


def _estimate_cost(model: str, prompt_tokens: int = 0,
                   completion_tokens: int = 0, image_count: int = 0) -> float:
    prices = _PRICE_TABLE.get(model, {})

    if "per_image" in prices:
        return prices["per_image"] * image_count

    input_cost = (prompt_tokens / 1_000_000) * prices.get("input", 0)
    output_cost = (completion_tokens / 1_000_000) * prices.get("output", 0)
    return input_cost + output_cost


def record_usage(
    merchant_id: str,
    agent: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    image_count: int = 0,
    session_id: str = "",
) -> dict:
    """Record one model call."""
    if not session_id:
        session_id = get_current_session()

    cost = _estimate_cost(model, prompt_tokens, completion_tokens, image_count)

    record = {
        "merchant_id": merchant_id,
        "agent": agent,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "image_count": image_count,
        "cost": round(cost, 6),
        "timestamp": time.time(),
    }

    with _lock:
        if session_id:
            if session_id not in _sessions:
                _sessions[session_id] = {
                    "merchant_id": merchant_id,
                    "records": [],
                    "total_cost": 0.0,
                    "created_at": time.time(),
                }
            _sessions[session_id]["records"].append(record)
            _sessions[session_id]["total_cost"] += cost

    log.info("[%s] usage: agent=%s model=%s pt=%d ct=%d imgs=%d cost=$%.4f",
             merchant_id, agent, model, prompt_tokens, completion_tokens, image_count, cost)

    return record


def get_session_summary(session_id: str) -> dict:
    """Totals of one generation session."""
    with _lock:
        session = _sessions.get(session_id, {})

    if not session:
        return {"records": [], "total_cost": 0.0}

    records = session.get("records", [])
    total_pt = sum(r["prompt_tokens"] for r in records)
    total_ct = sum(r["completion_tokens"] for r in records)
    total_imgs = sum(r["image_count"] for r in records)
    total_cost = session.get("total_cost", 0.0)

    return {
        "merchant_id": session.get("merchant_id", ""),
        "records": records,
        "total_prompt_tokens": total_pt,
        "total_completion_tokens": total_ct,
        "total_images": total_imgs,
        "total_cost": round(total_cost, 4),
    }


def format_usage_report(session_id: str) -> str:
    """A session's usage as Slack-friendly text."""
    summary = get_session_summary(session_id)
    if not summary["records"]:
        return "No usage data recorded."

    lines = ["*Token Usage Breakdown:*"]
    for r in summary["records"]:
        agent = r["agent"]
        model = r["model"]
        if r["image_count"] > 0:
            lines.append(f"  • `{agent}` ({model}): {r['image_count']} images — ${r['cost']:.4f}")
        else:
            total_tokens = r["prompt_tokens"] + r["completion_tokens"]
            lines.append(f"  • `{agent}` ({model}): {total_tokens:,} tokens — ${r['cost']:.4f}")

    lines.append(f"\n*Total Cost: ${summary['total_cost']:.4f}*")
    lines.append(f"  Tokens: {summary['total_prompt_tokens']:,} in + {summary['total_completion_tokens']:,} out")
    if summary["total_images"] > 0:
        lines.append(f"  Images: {summary['total_images']}")

    return "\n".join(lines)


def save_to_disk() -> None:
    """Persist the ledger to disk."""
    store_path = cfg.STORE_DIR / "usage.json"

    with _lock:
        data = dict(_sessions)

    try:
        existing = {}
        if store_path.exists():
            with open(store_path, "r", encoding="utf-8") as f:
                existing = json.load(f)

        existing.update(data)

        with open(store_path, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2, ensure_ascii=False)

        log.info("usage data saved: %d sessions", len(data))
    except Exception as e:
        log.error("could not save usage data: %s", e)
