"""The review loop shared by both pipelines: deterministic repair, deterministic checks, reviewer, rewrite."""

import logging

import config as cfg
from agents.copywriter import rewrite_blog
from agents.heading_fixer import fix_stuffed_headings
from agents.reviewer import review_blog
from eval.deterministic import DeterministicReport, check_seo
from eval.repair import repair_all
from retrieval.catalog import load_catalog

log = logging.getLogger(__name__)


class _TargetedFix:

    __slots__ = ("note",)

    def __init__(self, note: str) -> None:
        self.note = note


def _expected_slots(mode: str, image_count: int) -> tuple[str, ...]:
    if mode == "chat":
        return tuple(f"img_{i}" for i in range(1, max(1, image_count) + 1))
    return ("hero", "mid", "end")


def run_review_loop(
    merchant_id: str,
    blog_data: dict,
    topic: dict,
    *,
    merchant_cfg: dict,
    mode: str = "auto",
    image_count: int = 3,
    progress_cb=None,
) -> tuple[int, int, DeterministicReport]:
    """Run check, review and rewrite rounds until the draft passes or the rounds run out."""
    max_rounds = cfg.REVIEWER_MAX_ROUNDS
    min_score = cfg.REVIEWER_MIN_SCORE

    website = (merchant_cfg or {}).get("website") or (merchant_cfg or {}).get("wordpress_url") or ""
    expected_slots = _expected_slots(mode, image_count)
    brand_terms = ((merchant_cfg or {}).get("brand_voice") or {}).get("forbidden_terms") or []
    catalog = load_catalog(merchant_id)

    review_score = 0
    review_rounds = 0
    report: DeterministicReport | None = None

    def _emit(stage: str, extra: str = "") -> None:
        if not progress_cb:
            return
        try:
            progress_cb(stage, extra)
        except Exception:
            log.warning("[%s] progress callback failed (stage=%s), ignored", merchant_id, stage)

    all_repairs: list = []

    for round_num in range(1, max_rounds + 1):
        review_rounds = round_num

        for r in repair_all(blog_data):
            all_repairs.append(r)
            log.info("[%s][%s] deterministic repair (round %d): %s", merchant_id, mode, round_num, r.note)

        report = check_seo(
            blog_data, topic,
            website=website, expected_slots=expected_slots, brand_terms=brand_terms,
            catalog=catalog,
        )
        log.info(
            "[%s][%s] deterministic checks (round %d/%d): %s | excerpt %s chars / body %s words",
            merchant_id, mode, round_num, max_rounds, report.summary_line(),
            report.metrics.get("excerpt_chars"), report.metrics.get("body_word_count"),
        )
        for f in report.hard_failures:
            log.warning("[%s][%s]   HARD FAIL: %s", merchant_id, mode, f)
        for f in report.soft_failures:
            log.info("[%s][%s]   soft: %s", merchant_id, mode, f)

        hard_blocked = (not report.hard_ok) and cfg.EVAL_HARD_GATE

        if hard_blocked:
            feedback = report.as_feedback()
            review_score = 0
            _emit("review", f"{len(report.hard_failures)} hard check(s) failed — skipping AI review")
            log.info(
                "[%s][%s] %d HARD checks failed -> reviewer skipped (one call saved), sent back for a rewrite",
                merchant_id, mode, len(report.hard_failures),
            )
            passed_all = False
        else:
            _emit("review", f"Review round {round_num}/{max_rounds}")
            log.info("[%s][%s] Reviewer (round %d/%d)...",
                     merchant_id, mode, round_num, max_rounds)

            feedback, _ = review_blog(merchant_id, blog_data, topic, round_num)
            review_score = feedback.get("score", 0)

            if report.soft_failures and not feedback.get("passed", False):
                feedback["issues"] = list(feedback.get("issues") or []) + report.soft_failures
                log.info("[%s][%s] %d soft issues folded into this rewrite (no extra cost)",
                         merchant_id, mode, len(report.soft_failures))

            passed_all = (
                report.hard_ok
                and feedback.get("passed", False)
                and review_score >= min_score
            )
            if passed_all:
                soft_note = f" ({len(report.soft_failures)} soft, recorded only)" if report.soft_failures else ""
                log.info("[%s][%s] passed: %d/100 and all HARD checks (round %d)%s",
                         merchant_id, mode, review_score, round_num, soft_note)
                break

        if round_num < max_rounds:
            _emit("rewrite", f"Score {review_score}/100 — revising (round {round_num})")
            log.info("[%s][%s] not passed (%s), sent back for a rewrite...", merchant_id, mode,
                     "HARD checks" if hard_blocked else f"{review_score}/100")
            revised, _ = rewrite_blog(
                merchant_id, blog_data, feedback, round_num,
                mode=mode, image_count=image_count,
            )
            blog_data.update(revised)
        else:
            log.warning("[%s][%s] still not passed after the last round (%s), continuing with this version",
                        merchant_id, mode,
                        "HARD checks failed" if hard_blocked else f"{review_score}/100")

    if report is None:
        log.error("[%s][%s] REVIEWER_MAX_ROUNDS=%s means the loop never ran; "
                  "running the deterministic checks once so the return value is usable", merchant_id, mode, max_rounds)
        report = check_seo(blog_data, topic, website=website,
                           expected_slots=expected_slots, brand_terms=brand_terms,
                           catalog=catalog)

    if not report.hard_ok and review_score:
        log.warning("[%s][%s] final draft fails HARD checks, score %d reset to zero (a score must belong to this version)",
                    merchant_id, mode, review_score)
        review_score = 0

    if cfg.EVAL_TARGETED_FIX:
        stuffing = report.metrics.get("h2_keyword_stuffing")
        if stuffing:
            _before_html = blog_data.get("content_html")
            _before_report = report

            changed, note = fix_stuffed_headings(merchant_id, blog_data, stuffing, topic)
            if changed:
                report = check_seo(blog_data, topic, website=website,
                                   expected_slots=expected_slots, brand_terms=brand_terms,
                                   catalog=catalog)

                still_stuffed = any(c.name == "h2_keyword_stuffing" and not c.ok
                                    for c in report.checks)
                if still_stuffed:
                    blog_data["content_html"] = _before_html
                    report = _before_report
                    log.warning("[%s][%s] targeted fix did not remove the stuffing -> headings rolled back"
                                " (that call is paid for, but the draft is no worse)",
                                merchant_id, mode)
                else:
                    all_repairs.append(_TargetedFix(note))
                    log.info("[%s][%s] re-checked after the targeted fix: %s",
                             merchant_id, mode, report.summary_line())

    report.repairs = [r.note for r in all_repairs]
    if all_repairs:
        log.info("[%s][%s] %d deterministic repairs in total (free, no model call)",
                 merchant_id, mode, len(all_repairs))

    return review_score, review_rounds, report
