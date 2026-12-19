import config as cfg
import pytest
from test_deterministic import SLOTS, TOPIC, _good_blog  # noqa: E402

from pipeline import review_loop

MCFG = {"merchant_id": "kestrel_bikes", "website": "https://kestrelbikes.example/"}


def _hard_broken() -> dict:
    blog = _good_blog()
    blog["content_html"] += '<p><img src="/images/made-up-hero.jpg" alt="hero"></p>'
    return blog


@pytest.fixture
def stub_agents(monkeypatch):
    calls = {"review": [], "rewrite": [], "review_result": {"score": 92, "passed": True}}

    def fake_review(merchant_id, blog_data, topic, round_num=1):
        calls["review"].append(round_num)
        return dict(calls["review_result"]), {"cost": 0.0}

    def fake_rewrite(merchant_id, blog_data, feedback, round_num, mode="auto", image_count=3):
        calls["rewrite"].append(feedback)
        return {"content_html": blog_data["content_html"], "excerpt": "still too short"}, {}

    monkeypatch.setattr(review_loop, "review_blog", fake_review)
    monkeypatch.setattr(review_loop, "rewrite_blog", fake_rewrite)
    return calls


def test_clean_draft_passes_in_one_round(stub_agents):
    blog = _good_blog()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )
    assert (score, rounds) == (92, 1)
    assert report.hard_ok
    assert stub_agents["review"] == [1]
    assert stub_agents["rewrite"] == []


def test_hard_fail_skips_reviewer_entirely(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 2)
    blog = _hard_broken()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )

    assert stub_agents["review"] == []
    assert len(stub_agents["rewrite"]) == 1
    fb = stub_agents["rewrite"][0]
    assert fb["source"] == "deterministic"
    assert fb["passed"] is False
    assert any("<img>" in i for i in fb["issues"])
    assert score == 0
    assert rounds == 2
    assert not report.hard_ok


def test_gate_off_still_calls_reviewer(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "EVAL_HARD_GATE", False)
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 1)
    blog = _hard_broken()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )
    assert stub_agents["review"] == [1]
    assert not report.hard_ok
    assert score == 0


def test_report_describes_the_final_draft(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 3)
    good = _good_blog()

    def fixing_rewrite(merchant_id, blog_data, feedback, round_num, mode="auto", image_count=3):
        stub_agents["rewrite"].append(feedback)
        return {"content_html": good["content_html"]}, {}

    monkeypatch.setattr(review_loop, "rewrite_blog", fixing_rewrite)

    blog = _hard_broken()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )
    assert stub_agents["review"] == [2]
    assert (score, rounds) == (92, 2)
    assert report.hard_ok, report.failures
    assert "<img" not in blog["content_html"]


def test_rewrite_merge_preserves_image_alts(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 2)
    blog = _hard_broken()
    original_alts = dict(blog["image_alts"])

    review_loop.run_review_loop("kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG,
                                mode="auto", image_count=3)

    assert stub_agents["rewrite"], "this case assumes at least one rewrite"
    assert blog["image_alts"] == original_alts


def test_chat_mode_expects_img_slots(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 1)
    blog = _good_blog()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="chat", image_count=2
    )
    assert stub_agents["review"] == []
    failed = {c.name for c in report.checks if not c.ok}
    assert failed == {"image_placeholders"}
    assert "img_1" in report.failures[0]


def test_soft_failure_alone_does_not_block_and_does_not_rewrite(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 3)
    blog = _good_blog()
    blog["content_html"] += ('<p><a href="/blog/">more guides</a>'
                            '<a href="/reviews/">customer reviews</a>'
                            '<a href="/faq/">frequently asked questions</a></p>')

    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )

    assert report.hard_ok
    assert report.soft_failures
    assert "internal_links" in {c.name for c in report.checks if not c.ok}
    assert stub_agents["review"] == [1]
    assert stub_agents["rewrite"] == []
    assert (score, rounds) == (92, 1)


def test_soft_failures_ride_along_when_a_rewrite_happens_anyway(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 2)
    stub_agents["review_result"] = {"score": 55, "passed": False,
                                    "issues": ["Opening is generic"], "suggestions": []}
    blog = _good_blog()
    blog["content_html"] += ('<p><a href="/blog/">more guides</a>'
                            '<a href="/reviews/">customer reviews</a>'
                            '<a href="/faq/">frequently asked questions</a></p>')

    review_loop.run_review_loop("kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG,
                                mode="auto", image_count=3)

    assert len(stub_agents["rewrite"]) == 1
    issues = stub_agents["rewrite"][0]["issues"]
    assert "Opening is generic" in issues
    assert any("internal links" in i for i in issues)


def test_over_long_excerpt_is_repaired_not_rewritten(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 3)
    good = _good_blog()
    blog = _good_blog(excerpt=good["excerpt"] + " And a few extra words pushing it over the limit.")
    assert len(blog["excerpt"]) > cfg.EVAL_EXCERPT_MAX_CHARS

    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )

    after = len(blog["excerpt"])
    assert cfg.EVAL_EXCERPT_MIN_CHARS <= after <= cfg.EVAL_EXCERPT_MAX_CHARS
    assert stub_agents["rewrite"] == []
    assert (score, rounds) == (92, 1)
    assert report.repairs and "Excerpt" in report.repairs[0]
    assert "excerpt_length" not in {c.name for c in report.checks if not c.ok}


def test_reviewer_passed_but_low_score_does_not_pass(stub_agents, monkeypatch):
    monkeypatch.setattr(cfg, "REVIEWER_MAX_ROUNDS", 1)
    stub_agents["review_result"] = {"score": 61, "passed": True}
    blog = _good_blog()
    score, rounds, report = review_loop.run_review_loop(
        "kestrel_bikes", blog, TOPIC, merchant_cfg=MCFG, mode="auto", image_count=3
    )
    assert stub_agents["review"] == [1]
    assert score == 61
    assert report.hard_ok
