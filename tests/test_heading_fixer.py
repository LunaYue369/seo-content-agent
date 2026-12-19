import json

import pytest

from agents import heading_fixer

TOPIC = {"primary_keyword": "slim fit vs regular fit t shirt"}

BODY = """
<p>Opening paragraph about fit.</p>
<h2>What is a slim fit vs regular fit t shirt</h2>
<p>Body one.</p>
<h2 class="blog-section">How to pick a regular fit t shirt</h2>
<p>Body two.</p>
<h2>Is a regular fit t shirt better for layering</h2>
<p>Body three.</p>
<h2>When to size up in a regular fit t shirt</h2>
<p>Body four.</p>
<div class="faq-section">
  <h2>Frequently Asked Questions</h2>
  <div class="faq-item"><h3>Does it shrink?</h3><p>A little.</p></div>
</div>
"""

METRIC = {"regular fit t": [1, 2, 3, 4]}


class _FakeResult:
    def __init__(self, text):
        self.text = text
        self.cost = 0.0003
        self.prompt_tokens = 300
        self.completion_tokens = 100


class _FakeClient:

    def __init__(self, reply, box):
        self._reply = reply
        self._box = box

    def complete(self, *, system, user, **kw):
        self._box["system"] = system
        self._box["user"] = user
        self._box["kwargs"] = kw
        return _FakeResult(self._reply)


@pytest.fixture
def fake_llm(monkeypatch):
    box: dict = {"reply": json.dumps({
        "1": "How a tapered cut changes the way a shirt hangs",
        "2": "Picking between two cuts when you shop online",
        "3": "Layering: which cut sits better under a jacket",
    })}

    def _fake_route(task, mcfg):
        box["task"] = task
        return _FakeClient(box["reply"], box)

    monkeypatch.setattr(heading_fixer, "route", _fake_route)
    monkeypatch.setattr(heading_fixer.merchant_config, "get_merchant",
                        lambda mid: {"merchant_id": mid})
    return box


def _blog():
    return {"title": "T", "content_html": BODY}


def _headings(html):
    return [t for _, t in heading_fixer._extract_headings(html)]


def test_all_headings_are_sent_as_a_set(fake_llm):
    blog = _blog()
    before = _headings(blog["content_html"])
    changed, note = heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)

    assert changed
    after = _headings(blog["content_html"])
    assert len(after) == len(before), "the number of headings must not change"
    sent = fake_llm["user"]
    for _, text in [(i, x) for i, x in enumerate(before) if i < 4]:
        assert text in sent, f"heading {text!r} was not sent to the model (it needs the full set to deduplicate)"
    assert after[0] != before[0] and after[1] != before[1] and after[2] != before[2]
    assert after[3] == before[3], "the heading the model did not return must stay as it was"
    assert "Targeted fix" in note and "body untouched" in note


def test_body_text_is_untouched(fake_llm):
    blog = _blog()
    heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    for para in ("Body one.", "Body two.", "Body three.", "Body four.",
                 "Opening paragraph about fit.", "Does it shrink?"):
        assert para in blog["content_html"], f"body fragment {para!r} was changed"


def test_h2_attributes_are_preserved(fake_llm):
    blog = _blog()
    heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert '<h2 class="blog-section">' in blog["content_html"]


def test_faq_heading_is_never_rewritten(fake_llm):
    blog = _blog()
    heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert "<h2>Frequently Asked Questions</h2>" in blog["content_html"]
    assert "Frequently Asked Questions" not in fake_llm["user"]


@pytest.mark.parametrize("bad_reply", [
    "not json at all",
    '["a", "b", "c"]',
    '{"1": "Only one heading rewritten"}',
    '{"1": "", "2": "  ", "3": null}',
    '{"1": "What is a slim fit vs regular fit t shirt", "2": "How to pick a regular fit t shirt", "3": "Is a regular fit t shirt better for layering"}',
])
def test_malformed_reply_keeps_original_headings(fake_llm, bad_reply):
    fake_llm["reply"] = bad_reply
    blog = _blog()
    before = blog["content_html"]
    changed, note = heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert changed is False
    assert note == ""
    assert blog["content_html"] == before, "on failure both body and headings must stay untouched"


def test_llm_exception_is_swallowed(fake_llm, monkeypatch):
    def _boom(task, mcfg):
        raise RuntimeError("budget exceeded")
    monkeypatch.setattr(heading_fixer, "route", _boom)
    blog = _blog()
    before = blog["content_html"]
    changed, _ = heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert changed is False and blog["content_html"] == before


def test_too_long_reply_is_rejected(fake_llm):
    fake_llm["reply"] = json.dumps({str(i): "x" * 200 for i in (1, 2, 3)})
    blog = _blog()
    changed, _ = heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert changed is False


def test_nothing_to_do_when_fewer_than_two_targets(fake_llm):
    blog = {"title": "T", "content_html":
            "<h2>Only one real heading</h2><p>Body.</p>"
            "<h2>Frequently Asked Questions</h2><p>Q.</p>"}
    changed, _ = heading_fixer.fix_stuffed_headings(
        "demo_shop", blog, {"phrase": [0, 1]}, TOPIC)
    assert changed is False
    assert "task" not in fake_llm, "no model call should be made"


def test_prompt_contains_headings_only_never_the_body(fake_llm):
    blog = _blog()
    heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    sent = fake_llm["user"]

    assert "How to pick a regular fit t shirt" in sent
    assert "regular fit t" in sent
    assert TOPIC["primary_keyword"] in sent

    for para in ("Body one.", "Body two.", "Opening paragraph about fit.", "Does it shrink?"):
        assert para not in sent, f"body fragment {para!r} leaked into the prompt, which would multiply the cost"
    assert "<p>" not in sent, "the prompt must not contain body HTML"


def test_uses_the_cheap_routing_key(fake_llm):
    blog = _blog()
    heading_fixer.fix_stuffed_headings("demo_shop", blog, METRIC, TOPIC)
    assert fake_llm["task"] == "headings"

    import config as cfg
    assert cfg.DEFAULT_ROUTING["headings"] == "gpt-4.1-mini"


def test_listicle_numbering_is_preserved(fake_llm):
    blog = {"title": "7 Tips", "content_html":
            "<h2>4. Pick the right fit for men</h2><p>A.</p>"
            "<h2>5. Check the fit for men again</h2><p>B.</p>"
            "<h2>6. Compare the fit for men</h2><p>C.</p>"}
    fake_llm["reply"] = json.dumps({
        "1": "Start with the cut that matches your build",
        "2": "Measure across the shoulders before you buy",
        "3": "Weigh fabric weight against how you will wear it",
    })
    changed, _ = heading_fixer.fix_stuffed_headings(
        "demo_shop", blog, {"fit for men": [0, 1, 2]}, TOPIC)

    assert changed
    heads = _headings(blog["content_html"])
    assert heads[0].startswith("4. "), heads[0]
    assert heads[1].startswith("5. "), heads[1]
    assert heads[2].startswith("6. "), heads[2]
    assert "Start with the cut" in heads[0]
    sent = fake_llm["user"]
    assert "4. Pick" not in sent and "5. Check" not in sent and "6. Compare" not in sent
    assert "Pick the right fit for men" in sent


@pytest.mark.parametrize("prefix", [
    "1. ", "2) ", "3、", "Step 1: ", "Step 2 - ", "STEP 3: ", "Part 4: ", "Tip 5. ", "#6: ",
])
def test_all_structural_prefix_shapes_are_preserved(fake_llm, prefix):
    blog = {"title": "T", "content_html":
            f"<h2>{prefix}Alpha fit for men</h2><p>A.</p>"
            f"<h2>{prefix}Beta fit for men</h2><p>B.</p>"}
    fake_llm["reply"] = json.dumps({"1": "Rewritten alpha", "2": "Rewritten beta"})
    changed, _ = heading_fixer.fix_stuffed_headings(
        "demo_shop", blog, {"fit for men": [0, 1]}, TOPIC)
    assert changed
    heads = _headings(blog["content_html"])
    assert heads[0] == f"{prefix}Rewritten alpha", heads[0]
    assert heads[1] == f"{prefix}Rewritten beta", heads[1]


@pytest.mark.parametrize("heading", [
    "5 Ways to Save Money on Basics",
    "2026 in Review: What Sold",
    "How to Wash a Tee for Men",
])
def test_non_prefix_numbers_are_not_mistaken_for_structure(fake_llm, heading):
    blog = {"title": "T", "content_html":
            f"<h2>{heading}</h2><p>A.</p><h2>Another fit for men heading</h2><p>B.</p>"}
    fake_llm["reply"] = json.dumps({"1": "Clean rewrite one", "2": "Clean rewrite two"})
    changed, _ = heading_fixer.fix_stuffed_headings(
        "demo_shop", blog, {"fit for men": [0, 1]}, TOPIC)
    assert changed
    heads = _headings(blog["content_html"])
    assert heads[0] == "Clean rewrite one", f"no prefix should be added, got: {heads[0]!r}"


def test_model_added_numbering_is_stripped_before_reattaching(fake_llm):
    blog = {"title": "3 Tips", "content_html":
            "<h2>1. Alpha fit for men</h2><p>A.</p>"
            "<h2>2. Beta fit for men</h2><p>B.</p>"}
    fake_llm["reply"] = json.dumps({"1": "1. Rewritten alpha", "2": "2) Rewritten beta"})
    changed, _ = heading_fixer.fix_stuffed_headings(
        "demo_shop", blog, {"fit for men": [0, 1]}, TOPIC)
    assert changed
    heads = _headings(blog["content_html"])
    assert heads[0] == "1. Rewritten alpha", heads[0]
    assert heads[1] == "2. Rewritten beta", heads[1]
