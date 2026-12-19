import json

import pytest

from channels import derive
from eval.deterministic import check_channel_content

BRAND = ("belly", "flattering for", "slimming")
CATALOG = {
    "currency": "USD",
    "products": [
        {"sku": "DS-TEE", "name": "Classic Crew Neck Tee", "price_usd": 32.0,
         "attributes": {"fabric": "cotton blend", "fit": "tapered", "sizes": ["S", "M"]},
         "url": "https://example.test/tee"},
    ],
}
MCFG = {
    "merchant_id": "demo_shop",
    "brand_voice": {"forbidden_terms": list(BRAND)},
    "channels": ["email", "social"],
}
BLOG = {
    "title": "How to Find Your T-Shirt Size",
    "excerpt": "x" * 155,
    "content_html": "<p>THIS_IS_THE_ARTICLE_BODY_AND_MUST_NEVER_REACH_THE_PROMPT</p>",
}
TOPIC = {"primary_keyword": "t shirt size", "secondary_keywords": []}


def test_channel_checks_reuse_the_blog_check_functions():
    rep = check_channel_content(
        {"subject": "Find your size"}, {"body": "Plain body."},
        brand_terms=BRAND, catalog=CATALOG,
    )
    names = {c.name for c in rep.checks}
    assert names == {
        "brand_voice_headline",
        "brand_voice_body",
        "forbidden_claims",
        "catalog_grounding",
        "no_emoji",
    }
    for blog_only in ("h2_count", "image_placeholders", "internal_links", "excerpt_length"):
        assert blog_only not in names


def test_emoji_is_hard_in_email_but_allowed_in_social():
    fields = ({"caption": "New drop 🔥"}, {})
    blocked = check_channel_content(*fields, brand_terms=BRAND, catalog=CATALOG,
                                    allow_emoji=False)
    allowed = check_channel_content(*fields, brand_terms=BRAND, catalog=CATALOG,
                                    allow_emoji=True)
    assert not blocked.hard_ok and "no_emoji" in {c.name for c in blocked.checks}
    assert allowed.hard_ok and "no_emoji" not in {c.name for c in allowed.checks}


def test_invented_price_blocks_a_channel_atom():
    rep = check_channel_content(
        {"subject": "Tees are just $19 today"}, {"body": "Body."},
        brand_terms=BRAND, catalog=CATALOG,
    )
    assert not rep.hard_ok
    assert any("$19" in f for f in rep.hard_failures)


def test_brand_term_in_subject_is_hard_but_in_body_is_soft():
    hard = check_channel_content({"subject": "Hide your belly"}, {"body": "Body."},
                                 brand_terms=BRAND, catalog=CATALOG)
    soft = check_channel_content({"subject": "Find your size"},
                                 {"body": "Measured above the belly button."},
                                 brand_terms=BRAND, catalog=CATALOG)
    assert not hard.hard_ok
    assert soft.hard_ok and soft.soft_failures


class _R:
    def __init__(self, text):
        self.text, self.cost = text, 0.0005
        self.prompt_tokens, self.completion_tokens = 500, 200


@pytest.fixture
def fake_llm(monkeypatch):
    box: dict = {"replies": [], "prompts": [], "tasks": []}

    class _C:
        def complete(self, *, system, user, **kw):
            box["prompts"].append(user)
            return _R(box["replies"].pop(0) if box["replies"] else "{}")

    monkeypatch.setattr(derive, "route", lambda task, cfg: (box["tasks"].append(task) or _C()))
    monkeypatch.setattr(derive.merchant_config, "get_merchant", lambda m: {"merchant_id": m})
    monkeypatch.setattr(derive, "load_catalog", lambda m: CATALOG)
    return box


def _email_reply(subject="Your size in two minutes", preview="No tape measure needed",
                 body="Short body copy that fits the limit."):
    return json.dumps({"subject": subject, "preview_text": preview, "body": body})


def test_article_body_never_reaches_the_prompt(fake_llm):
    fake_llm["replies"] = [_email_reply()]
    derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    sent = fake_llm["prompts"][0]
    assert "THIS_IS_THE_ARTICLE_BODY_AND_MUST_NEVER_REACH_THE_PROMPT" not in sent
    assert BLOG["title"] in sent
    assert "Classic Crew Neck Tee" in sent


def test_uses_the_cheap_channel_routing_key(fake_llm):
    fake_llm["replies"] = [_email_reply()]
    derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert fake_llm["tasks"] == ["channel"]
    import config as cfg
    assert cfg.DEFAULT_ROUTING["channel"] == "gpt-4.1-mini"


def test_hard_failure_triggers_one_targeted_retry(fake_llm):
    fake_llm["replies"] = [
        _email_reply(subject="Tees for just $19"),
        _email_reply(),
    ]
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert atom.attempts == 2 and not atom.blocked
    assert "previous attempt was rejected" in fake_llm["prompts"][1]
    assert "$19" in fake_llm["prompts"][1]
    assert atom.cost == pytest.approx(0.001)


def test_still_failing_marks_blocked_without_affecting_the_article(fake_llm):
    fake_llm["replies"] = [_email_reply(subject="Only $19"), _email_reply(subject="Still $19")]
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert atom.blocked and atom.attempts == 2
    assert atom.report and not atom.report.hard_ok
    assert BLOG["content_html"].startswith("<p>THIS_IS_THE_ARTICLE_BODY")


def test_over_long_subject_is_sent_back_not_truncated(fake_llm):
    fake_llm["replies"] = [_email_reply(subject="x" * 120), _email_reply()]
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert atom.attempts == 2 and not atom.blocked
    assert "over the limit of 50" in fake_llm["prompts"][1]


@pytest.mark.parametrize("bad", ["not json", "[1,2]", '{"subject": "only this"}'])
def test_malformed_reply_retries_then_blocks(fake_llm, bad):
    fake_llm["replies"] = [bad, bad]
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert atom.blocked


def test_llm_exception_does_not_propagate(fake_llm, monkeypatch):
    def _boom(task, cfg):
        raise RuntimeError("budget exceeded")
    monkeypatch.setattr(derive, "route", _boom)
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "email", merchant_cfg=MCFG)
    assert atom.blocked and atom.content == {}


def test_no_channels_configured_means_no_calls(fake_llm):
    atoms = derive.derive_all("kestrel_bikes", BLOG, TOPIC,
                              merchant_cfg={"merchant_id": "kestrel_bikes"})
    assert atoms == []
    assert fake_llm["tasks"] == []


def test_derive_all_runs_every_configured_channel(fake_llm):
    fake_llm["replies"] = [
        _email_reply(),
        json.dumps({"caption": "Fit that actually works 👌", "hashtags": "#fit #tees #mensstyle #basics"}),
    ]
    atoms = derive.derive_all("demo_shop", BLOG, TOPIC, merchant_cfg=MCFG)
    assert [a.channel for a in atoms] == ["email", "social"]
    assert all(not a.blocked for a in atoms), [a.report.hard_failures for a in atoms if a.blocked]
    assert "👌" in atoms[1].content["caption"]


def test_unknown_channel_is_skipped_not_crashed(fake_llm):
    atom = derive.derive_channel("demo_shop", BLOG, TOPIC, "carrier_pigeon",
                                 merchant_cfg=MCFG)
    assert atom.blocked and fake_llm["tasks"] == []
