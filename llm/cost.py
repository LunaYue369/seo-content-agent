"""Per-generation budget gate on top of the usage ledger."""

from __future__ import annotations

import logging

from services import usage_tracker

log = logging.getLogger(__name__)


class BudgetExceeded(RuntimeError):
    """This generation has reached the merchant's budget."""


def _resolve_budget(merchant_cfg: dict) -> float | None:
    eval_cfg = merchant_cfg.get("eval") or {}
    budget = eval_cfg.get("budget_usd", merchant_cfg.get("budget_usd"))
    if budget in (None, "", 0):
        return None
    try:
        return float(budget)
    except (TypeError, ValueError):
        log.warning("budget value cannot be parsed, treated as unlimited: %r", budget)
        return None


def check_budget(merchant_cfg: dict, about_to_call: str = "") -> None:
    """Raise BudgetExceeded when the current session has spent its budget; otherwise do nothing."""
    budget = _resolve_budget(merchant_cfg)
    if budget is None:
        return

    session_id = usage_tracker.get_current_session()
    if not session_id:
        return

    spent = usage_tracker.get_session_summary(session_id).get("total_cost", 0.0)
    if spent >= budget:
        raise BudgetExceeded(
            f"this generation has spent ${spent:.4f}, at or over the budget of ${budget:.4f}"
            f" (blocked: {about_to_call or 'the next LLM call'})"
        )
