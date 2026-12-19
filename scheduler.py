"""Per-merchant posting schedule on APScheduler: "auto on 09:00 14:00" registers daily jobs, restored after a restart."""

import json
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

import config as cfg

log = logging.getLogger(__name__)


_scheduler: BackgroundScheduler | None = None

_slack_client = None

_schedule_state: dict[str, dict] = {}

_STORE_FILE = cfg.STORE_DIR / "schedules.json"


def _save_state() -> None:
    try:
        _STORE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STORE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_schedule_state, f, ensure_ascii=False, indent=2)
        tmp.replace(_STORE_FILE)
    except Exception as e:
        log.warning("could not persist the schedule (ignored; only affects recovery after a restart): %s", e)


def _restore_state() -> int:
    if not _STORE_FILE.exists():
        return 0

    try:
        with open(_STORE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception as e:
        log.error("schedule file is corrupt, recovery skipped: %s", e)
        return 0

    restored = 0
    for merchant_id, state in data.items():
        if not isinstance(state, dict):
            continue
        _schedule_state[merchant_id] = state
        times = state.get("times") or []
        channel_id = state.get("channel_id") or ""
        if state.get("active") and times and channel_id:
            _register_jobs(merchant_id, channel_id, times)
            restored += 1
            log.info("[%s] schedule restored from disk: %s -> channel %s", merchant_id, times, channel_id)

    return restored


def init(slack_client) -> None:
    """Start the scheduler and restore saved schedules. Called once at startup."""
    global _scheduler, _slack_client
    _slack_client = slack_client

    _scheduler = BackgroundScheduler(timezone=cfg.TIMEZONE)
    _scheduler.start()
    log.info("scheduler started (timezone=%s)", cfg.TIMEZONE)

    from core.session import cleanup_old
    _scheduler.add_job(
        cleanup_old,
        trigger="interval",
        hours=1,
        id="session_cleanup",
        kwargs={"max_age_hours": 24},
        replace_existing=True,
    )
    log.info("session cleanup job registered: hourly, sessions older than 24h")

    restored = _restore_state()
    if restored:
        log.info("schedules restored: jobs re-registered for %d merchants", restored)


def _job_callback(merchant_id: str, channel_id: str) -> None:
    from core.merchant_config import get_merchant
    from pipeline.blog_generator import generate_single_blog
    from slack_ui.blocks import build_blog_result_blocks

    log.info("[%s] scheduled job fired, generating a blog", merchant_id)

    merchant_cfg = get_merchant(merchant_id)
    if not merchant_cfg:
        log.error("[%s] merchant config not found, skipped", merchant_id)
        return

    try:
        store_name = merchant_cfg.get("store_name", merchant_id)
        if _slack_client:
            _slack_client.chat_postMessage(
                channel=channel_id,
                text=f":clock3: Scheduled blog generation started for {store_name}...",
            )

        result = generate_single_blog(merchant_id, merchant_cfg)

        if _slack_client:
            if result.get("success"):
                blocks = build_blog_result_blocks(result, index=1, total=1)
                _slack_client.chat_postMessage(
                    channel=channel_id,
                    text=f"Blog generated: {result.get('title', 'N/A')}",
                    blocks=blocks,
                )
            else:
                _slack_client.chat_postMessage(
                    channel=channel_id,
                    text=f":warning: Scheduled generation skipped: {result.get('error', 'Unknown')}",
                )
    except Exception as exc:
        log.exception("[%s] scheduled generation failed: %s", merchant_id, exc)
        if _slack_client:
            _slack_client.chat_postMessage(
                channel=channel_id,
                text=f":x: Scheduled blog generation failed: {exc}",
            )


def _register_jobs(merchant_id: str, channel_id: str, times: list[str]) -> None:
    if not _scheduler:
        return

    _remove_jobs(merchant_id)

    for t in times:
        try:
            hour, minute = t.split(":")
            job_id = f"blog_{merchant_id}_{t.replace(':', '')}"

            _scheduler.add_job(
                _job_callback,
                trigger=CronTrigger(
                    hour=int(hour),
                    minute=int(minute),
                    timezone=cfg.TIMEZONE,
                ),
                id=job_id,
                args=[merchant_id, channel_id],
                replace_existing=True,
                misfire_grace_time=300,
            )
            log.info("[%s] job registered: %s", merchant_id, t)
        except Exception as exc:
            log.error("[%s] could not register job (%s): %s", merchant_id, t, exc)


def _remove_jobs(merchant_id: str) -> None:
    if not _scheduler:
        return

    prefix = f"blog_{merchant_id}_"
    for job in _scheduler.get_jobs():
        if job.id.startswith(prefix):
            job.remove()
            log.info("[%s] job removed: %s", merchant_id, job.id)


def schedule_on(merchant_id: str, channel_id: str, times: list[str] | None = None) -> list[str]:
    """Turn on a merchant's schedule with the given times."""
    if not times:
        from core.merchant_config import get_merchant
        merchant_cfg = get_merchant(merchant_id) or {}
        times = merchant_cfg.get("default_post_times")
        if not times:
            times = [t.strip() for t in cfg.DEFAULT_POST_TIMES.split(",") if t.strip()]

    _register_jobs(merchant_id, channel_id, times)

    _schedule_state[merchant_id] = {
        "active": True,
        "times": times,
        "channel_id": channel_id,
    }
    _save_state()

    log.info("[%s] schedule on: %s", merchant_id, times)
    return times


def schedule_off(merchant_id: str) -> None:
    """Turn off a merchant's schedule."""
    _remove_jobs(merchant_id)

    if merchant_id in _schedule_state:
        _schedule_state[merchant_id]["active"] = False
        _save_state()

    log.info("[%s] schedule off", merchant_id)


def get_schedule_status(merchant_id: str) -> dict:
    """The merchant's current schedule."""
    return _schedule_state.get(merchant_id, {"active": False, "times": [], "channel_id": ""})
