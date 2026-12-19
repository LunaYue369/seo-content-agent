import pytest

from eval.deterministic import check_seo

WEBSITE = "https://kestrelbikes.example/"
SLOTS = ("hero", "mid", "end")

TOPIC = {
    "primary_keyword": "bike fitting Boulder",
    "secondary_keywords": ["wheel building", "cleat setup"],
}


def _excerpt(n: int = 155) -> str:
    base = (
        "Bike fitting Boulder riders trust: what a real fit session costs, "
        "how long it takes, and how to pick a certified fitter near you. "
    )
    s = (base * 4)[:n]
    if s.endswith(" "):
        s = s[:-1] + "."
    return s


def _good_blog(**overrides) -> dict:
    blog = {
        "title": "Bike Fitting Boulder: A Practical Owner's Guide",
        "excerpt": _excerpt(155),
        "image_alts": {
            "hero": "Bike fitting Boulder technician adjusting a saddle",
            "mid": "Wheel building stand with a freshly laced rim",
            "end": "Finished road bike with cleat setup in a clean shop",
        },
        "content_html": """
<p>Bike fitting Boulder owners ask about it first, and for good reason: it changes
how long you can ride and how your knees feel after three seasons.</p>
<!-- BLOG_IMAGE:hero -->
<h2>How bike fitting compares with wheel building</h2>
<p>A fitting adjusts the rider; wheel building changes the bike itself. Read our
<a href="/services/">services overview</a> to see which one fits your riding.</p>
<h2>What cleat setup adds to the package</h2>
<p>Cleat setup reduces knee strain and stops foot numbness. See the
<a href="https://kestrelbikes.example/about/">shop background</a> for certifications.</p>
<!-- BLOG_IMAGE:mid -->
<h2>How long an adjustment realistically lasts in Boulder County</h2>
<p>Expect the position to stay comfortable for two to four years with regular
follow-up checks, according to
<a href="https://www.epa.gov/">published environmental guidance</a>.</p>
<h2>What it costs and how to book</h2>
<p>Pricing depends on the bike type and session length. Use our
<a href="/contact/">contact page</a> for a walk-through quote.</p>
<!-- BLOG_IMAGE:end -->
<div class="faq-section">
  <h2>Frequently Asked Questions</h2>
  <div class="faq-item"><h3>Does a fitting fix knee pain?</h3>
  <p>Often, but not always. Persistent pain needs a medical opinion first.</p></div>
</div>
""",
    }
    blog.update(overrides)
    return blog


def _run(blog: dict, topic: dict | None = None):
    return check_seo(blog, topic if topic is not None else TOPIC,
                     website=WEBSITE, expected_slots=SLOTS)


def _failed_names(report) -> set[str]:
    return {c.name for c in report.checks if not c.ok}


def test_severity_table_covers_every_check():
    from eval.deterministic import _SEVERITY

    names = {c.name for c in _run(_good_blog()).checks}
    missing = names - set(_SEVERITY)
    extra = set(_SEVERITY) - names
    assert not missing, f"checks with no tier in _SEVERITY (they would default to hard): {missing}"
    assert not extra, f"_SEVERITY names checks that no longer exist: {extra}"
    assert set(_SEVERITY.values()) <= {"hard", "soft"}


def test_hard_checks_are_the_break_things_ones():
    from eval.deterministic import _SEVERITY

    assert {k for k, v in _SEVERITY.items() if v == "hard"} == {
        "no_h1",
        "no_img_tags",
        "image_placeholders",
        "no_emoji",
        "forbidden_claims",
        "brand_voice_headline",
        "catalog_grounding",
    }


def test_good_blog_passes_everything():
    report = _run(_good_blog())
    assert report.hard_ok, f"the baseline draft should pass everything, failed: {report.failures}"
    assert report.failures == []
    assert len(report.passed_checks) == len(report.checks)


def test_metrics_are_reported_for_golden_assertions():
    m = _run(_good_blog()).metrics
    assert m["excerpt_chars"] == 155
    assert m["h2_count"] == 5
    assert m["internal_links"] == 3
    assert m["external_links"] == 1
    assert m["no_h1"] == 0
    assert m["no_img_tags"] == 0
    assert m["body_word_count"] > 100


@pytest.mark.parametrize("length", [120, 149, 161, 220])
def test_excerpt_length_out_of_range_is_soft(length):
    report = _run(_good_blog(excerpt=_excerpt(length)))
    assert report.hard_ok, "excerpt length is soft and must not block"
    assert _failed_names(report) == {"excerpt_length"}
    assert report.soft_failures == report.failures
    assert report.hard_failures == []
    assert str(length) in report.failures[0]


def test_h1_in_body_is_hard_fail():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "<h2>What it costs and how to book</h2>",
        "<h1>What it costs and how to book</h1>",
    )
    report = _run(blog)
    assert _failed_names(report) == {"no_h1"}


def test_h2_count_too_many():
    blog = _good_blog()
    blog["content_html"] += "<h2>Extra section one</h2><h2>Extra section two</h2>" \
                            "<h2>Extra section three</h2>"
    report = _run(blog)
    assert _failed_names(report) == {"h2_count"}
    assert "8" in report.failures[0]


def test_h2_keyword_stuffing_is_caught():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "<h2>How bike fitting compares with wheel building</h2>",
        "<h2>How to know your bike fitting cost</h2>",
    ).replace(
        "<h2>What cleat setup adds to the package</h2>",
        "<h2>How to get your bike fitting cost estimate</h2>",
    ).replace(
        "<h2>How long an adjustment realistically lasts in Boulder County</h2>",
        "<h2>How to figure out bike fitting cost by bike type</h2>",
    )
    report = _run(blog)
    assert "h2_keyword_stuffing" in _failed_names(report)
    hit = next(c for c in report.checks if c.name == "h2_keyword_stuffing")
    assert "bike fitting cost" in hit.detail
    assert "3 h2" in hit.detail
    assert hit.severity == "soft"
    assert report.hard_ok


def test_h2_sharing_a_phrase_twice_is_allowed():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "<h2>What cleat setup adds to the package</h2>",
        "<h2>How bike fitting compares with frame sizing</h2>",
    )
    report = _run(blog)
    assert "h2_keyword_stuffing" not in _failed_names(report)


def test_h2_stuffing_counts_singular_and_plural_as_one_phrase():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "<h2>How bike fitting compares with wheel building</h2>",
        "<h2>What makes a good bike fitting package</h2>",
    ).replace(
        "<h2>What cleat setup adds to the package</h2>",
        "<h2>Picking the best bike fitting packages</h2>",
    ).replace(
        "<h2>How long an adjustment realistically lasts in Boulder County</h2>",
        "<h2>Comparing bike fitting package prices</h2>",
    )
    report = _run(blog)
    hit = next(c for c in report.checks if c.name == "h2_keyword_stuffing")
    assert not hit.ok, "singular package and plural packages must count as the same phrase"
    assert "bike fitting package" in hit.detail
    assert "3 h2" in hit.detail


@pytest.mark.parametrize("word,expected", [
    ("shirts", "shirt"), ("tees", "tee"), ("sizes", "size"), ("details", "detail"),
    ("business", "business"), ("status", "status"),
    ("analysis", "analysis"), ("canvas", "canvas"),
])
def test_singularize_is_conservative(word, expected):
    from eval.deterministic import _singularize
    assert _singularize(word) == expected


def test_h2_stuffing_skipped_when_too_few_headings():
    blog = _good_blog(content_html="<h2>Only one heading</h2><p>Body text here.</p>")
    report = check_seo(blog, {}, website=WEBSITE, expected_slots=None)
    hit = next(c for c in report.checks if c.name == "h2_keyword_stuffing")
    assert hit.ok and "Skipped" in hit.detail and "1 h2" in hit.detail


def test_missing_secondary_keyword_names_the_word():
    topic = dict(TOPIC, secondary_keywords=["wheel building", "headlight restoration"])
    report = _run(_good_blog(), topic=topic)
    assert _failed_names(report) == {"secondary_keywords"}
    assert "headlight restoration" in report.failures[0]
    assert "wheel building" not in report.failures[0]


def test_secondary_keyword_plural_still_counts():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace("Cleat setup reduces", "Cleat setups reduce")
    report = _run(blog)
    assert report.hard_ok, report.failures


def test_primary_keyword_too_late():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "Bike fitting Boulder owners ask about it first",
        "Owners ask about surface protection first",
    )
    blog["content_html"] += "<p>Book a bike fitting Boulder appointment when you are ready.</p>"
    report = _run(blog)
    assert _failed_names(report) == {"primary_keyword_early"}
    assert "too far down" in report.failures[0]


def test_too_few_internal_links():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace('<a href="/contact/">contact page</a>',
                                                        "contact page")
    blog["content_html"] = blog["content_html"].replace('<a href="/services/">services overview</a>',
                                                        "services overview")
    report = _run(blog)
    assert _failed_names(report) == {"internal_links"}


def test_anchor_and_mailto_do_not_count_as_internal_links():
    blog = _good_blog()
    blog["content_html"] += ('<p><a href="#top">back to top</a>'
                            '<a href="mailto:hi@kestrelbikes.example">email us</a></p>')
    report = _run(blog)
    assert report.metrics["internal_links"] == 3
    assert report.hard_ok, report.failures


def test_subdomain_counts_as_internal():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        'href="https://www.epa.gov/"', 'href="https://blog.kestrelbikes.example/guide/"'
    )
    report = _run(blog)
    assert report.metrics["internal_links"] == 4
    assert _failed_names(report) == {"external_links"}


def test_www_prefix_is_normalized():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        'href="https://kestrelbikes.example/about/"', 'href="https://www.kestrelbikes.example/about/"'
    )
    report = _run(blog)
    assert report.metrics["internal_links"] == 3
    assert report.hard_ok, report.failures


def test_emoji_anywhere_is_hard_fail():
    blog = _good_blog()
    blog["image_alts"]["hero"] = "Shiny bike 🚲 after a fitting"
    report = _run(blog)
    assert _failed_names(report) == {"no_emoji"}
    assert "image_alts.hero" in report.failures[0]


def test_em_dash_and_typography_are_not_emoji():
    blog = _good_blog(title="Bike Fitting Boulder — the owner's guide… 25°C cure")
    report = _run(blog)
    assert report.hard_ok, report.failures


def test_img_tag_is_hard_fail():
    blog = _good_blog()
    blog["content_html"] += '<p><img src="/images/hero.jpg" alt="hero"></p>'
    report = _run(blog)
    assert "no_img_tags" in _failed_names(report)


@pytest.mark.parametrize(
    "broken,expect_keyword",
    [
        ("<!--BLOG_IMAGE:mid-->", "malformed"),
        ("<!-- blog_image:mid -->", "malformed"),
        ("", "missing placeholders"),
    ],
)
def test_malformed_or_missing_placeholder(broken, expect_keyword):
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace("<!-- BLOG_IMAGE:mid -->", broken)
    report = _run(blog)
    assert _failed_names(report) == {"image_placeholders"}
    assert expect_keyword in report.failures[0]


def test_duplicated_placeholder():
    blog = _good_blog()
    blog["content_html"] += "<!-- BLOG_IMAGE:hero -->"
    report = _run(blog)
    assert _failed_names(report) == {"image_placeholders"}
    assert "hero×2" in report.failures[0]


def test_unexpected_slot_name():
    blog = _good_blog()
    blog["content_html"] += "<!-- BLOG_IMAGE:banner -->"
    report = _run(blog)
    assert _failed_names(report) == {"image_placeholders"}
    assert "banner" in report.failures[0]


@pytest.mark.parametrize(
    "claim",
    [
        "We offer 100% guaranteed results on every fit.",
        "This paint finish will never fade or peel.",
        "The finish lasts forever with no upkeep.",
        "Our process is risk-free.",
    ],
)
def test_forbidden_absolute_claims(claim):
    blog = _good_blog()
    blog["content_html"] += f"<p>{claim}</p>"
    report = _run(blog)
    assert "forbidden_claims" in _failed_names(report)


def test_lifetime_warranty_is_allowed():
    blog = _good_blog()
    blog["content_html"] += "<p>The shop offers a limited lifetime warranty on labor.</p>"
    report = _run(blog)
    assert report.hard_ok, report.failures


BRAND_TERMS = ("belly", "dad bod", "hide your", "flattering for", "slimming")


def _run_brand(blog: dict):
    return check_seo(blog, TOPIC, website=WEBSITE, expected_slots=SLOTS, brand_terms=BRAND_TERMS)


def test_brand_term_in_title_is_hard_fail():
    blog = _good_blog(title="Best Fitting T-Shirts for Men with Belly")
    report = _run_brand(blog)
    assert not report.hard_ok, "a banned brand word in the title must block"
    assert _failed_names(report) == {"brand_voice_headline"}
    assert "belly" in report.hard_failures[0]
    assert "title" in report.hard_failures[0]
    assert "the whole angle has to change" in report.hard_failures[0]


def test_brand_term_in_heading_is_also_hard():
    blog = _good_blog()
    blog["content_html"] = blog["content_html"].replace(
        "<h2>What cleat setup adds to the package</h2>",
        "<h2>How to hide your problem spots</h2>",
    )
    report = _run_brand(blog)
    assert not report.hard_ok
    assert "brand_voice_headline" in _failed_names(report)
    assert "heading" in report.hard_failures[0]


def test_brand_term_in_body_is_soft_only():
    blog = _good_blog()
    blog["content_html"] += "<p>The hem sits just below the belly for a clean line.</p>"
    report = _run_brand(blog)
    assert report.hard_ok, "a banned word in the body is soft and must not block"
    assert _failed_names(report) == {"brand_voice_body"}
    assert report.soft_failures and "belly" in report.soft_failures[0]
    assert "treat the body as a problem to hide" in report.soft_failures[0]


def test_brand_terms_not_configured_means_skipped_not_passed():
    blog = _good_blog(title="Best Fitting T-Shirts for Men with Belly")
    report = _run(blog)
    assert report.hard_ok
    voice = [c for c in report.checks if c.name.startswith("brand_voice_")]
    assert len(voice) == 2
    assert all(c.ok and "Skipped" in c.detail for c in voice)
    assert all("brand_voice.forbidden_terms" in c.detail for c in voice)


def test_brand_term_matching_respects_word_boundaries():
    blog = _good_blog()
    blog["content_html"] += "<p>The slim fit tapers at the waist.</p>"
    report = _run_brand(blog)
    assert report.hard_ok, report.failures
    assert "brand_voice_body" not in _failed_names(report)


def test_placeholder_comment_not_counted_as_body_text():
    blog = _good_blog(content_html="<p>Plain body.</p><!-- BLOG_IMAGE:hero --> WINDOWTINTMARKER")
    report = check_seo(blog, {"primary_keyword": "", "secondary_keywords": ["BLOG_IMAGE"]},
                       website=WEBSITE, expected_slots=("hero",))
    assert "secondary_keywords" in _failed_names(report)


def test_missing_inputs_are_reported_as_skipped_not_passed():
    report = check_seo(_good_blog(), {}, website="", expected_slots=None)
    skipped = [c for c in report.checks if "Skipped" in c.detail]
    names = {c.name for c in skipped}
    assert names == {
        "primary_keyword_early",
        "secondary_keywords",
        "internal_links",
        "external_links",
        "image_placeholders",
        "brand_voice_headline",
        "brand_voice_body",
        "catalog_grounding",
    }
    assert all(c.ok for c in skipped)
    assert all("Skipped" in c.detail for c in skipped)


def test_as_feedback_is_shape_compatible_with_reviewer_output():
    report = _run(_good_blog(excerpt="too short"))
    fb = report.as_feedback()
    assert set(fb) >= {"score", "passed", "issues", "suggestions"}
    assert fb["passed"] is False
    assert fb["score"] == 0
    assert fb["issues"] == report.failures
    assert fb["source"] == "deterministic"


def test_check_seo_does_not_mutate_input():
    blog = _good_blog()
    import copy
    before = copy.deepcopy(blog)
    _run(blog)
    assert blog == before
