import json

import pytest

from eval.deterministic import check_seo
from retrieval.catalog import build_catalog_brief, load_catalog, retrieve

CATALOG = {
    "currency": "USD",
    "products": [
        {"sku": "DS-TEE-CREW", "name": "Classic Crew Neck Tee", "price_usd": 32.0,
         "attributes": {"fabric": "cotton blend", "fit": "tapered through the waist",
         "sizes": ["S", "M", "L"]}, "url": "https://example.test/crew"},
        {"sku": "DS-POLO", "name": "Classic Polo", "price_usd": 56.0,
         "attributes": {"fabric": "pique cotton blend", "fit": "structured collar",
         "sizes": ["S", "M", "L"]}, "url": "https://example.test/polo"},
        {"sku": "DS-HOODIE", "name": "Pullover Hoodie", "price_usd": 78.0,
         "attributes": {"fabric": "brushed fleece", "fit": "relaxed body",
         "sizes": ["S", "M", "L"]}, "url": "https://example.test/hoodie"},
    ],
}


def _blog(body: str, **over) -> dict:
    d = {"title": "T", "excerpt": "x" * 155, "content_html": f"<p>{body}</p>"}
    d.update(over)
    return d


def _grounding(blog: dict, catalog=CATALOG):
    rep = check_seo(blog, {}, catalog=catalog)
    return next(c for c in rep.checks if c.name == "catalog_grounding")


@pytest.mark.parametrize("price", ["$24.99", "$29", "$100", "$1,299", "USD 45"])
def test_invented_price_is_hard_blocked(price):
    hit = _grounding(_blog(f"Our tee is just {price} today."))
    assert not hit.ok
    assert hit.severity == "hard"
    assert "$32" in hit.detail and "$56" in hit.detail


@pytest.mark.parametrize("price", ["$32", "$32.00", "$56", "$78", "USD 32"])
def test_catalog_price_passes(price):
    hit = _grounding(_blog(f"The crew neck tee is {price}."))
    assert hit.ok, hit.detail


def test_price_in_title_or_excerpt_is_also_checked():
    hit = _grounding(_blog("Body text with no prices.",
                           title="The $19 Tee That Changed Everything"))
    assert not hit.ok
    assert "title" in hit.detail


def test_mixed_grounded_and_invented_only_reports_the_invented():
    hit = _grounding(_blog("The tee is $32 and the hoodie is $99."))
    assert not hit.ok
    assert "$99" in hit.detail
    assert hit.metric == [99.0]


def test_no_prices_at_all_passes():
    hit = _grounding(_blog("Priced for buying several at once, without a number in sight."))
    assert hit.ok
    assert "No prices mentioned" in hit.detail


@pytest.mark.parametrize("text", [
    "Made from 40% cotton and 60% modal.",
    "The boxer brief has a 6-inch inseam.",
    "Sizes run from S to 4XL, and 42 is a common chest measurement.",
    "Expect 2-4 years of regular wear.",
    "Wash at 30 degrees, tumble dry on low for 20 minutes.",
])
def test_bare_numbers_are_not_treated_as_prices(text):
    hit = _grounding(_blog(text))
    assert hit.ok, hit.detail


def test_no_catalog_means_skipped_not_passed():
    hit = _grounding(_blog("Our tune-up service is $199."), catalog=None)
    assert hit.ok
    assert "Skipped" in hit.detail and "catalog.json" in hit.detail


def test_retrieval_ranks_by_keyword_overlap():
    picked = retrieve({"title": "How to wear a polo", "primary_keyword": "polo collar",
                       "secondary_keywords": []}, CATALOG, top_n=2)
    assert picked[0]["sku"] == "DS-POLO"


def test_retrieval_falls_back_when_query_is_empty():
    picked = retrieve({}, CATALOG, top_n=2)
    assert len(picked) == 2


def test_retrieval_on_empty_catalog_returns_nothing():
    assert retrieve({"title": "anything"}, {}, top_n=3) == []


def test_brief_states_the_rules_and_gives_an_out():
    brief = build_catalog_brief({"title": "polo guide", "primary_keyword": "polo"}, CATALOG)
    assert "ONLY source of truth" in brief
    assert "automated check" in brief
    assert "qualitatively" in brief
    assert "$" not in brief or "USD 56" in brief


def test_service_merchant_has_no_catalog():
    assert load_catalog("greenline_lawn") == {}
