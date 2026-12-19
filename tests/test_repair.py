import config as cfg
import pytest

from eval.repair import repair_all, repair_excerpt


def _blog(excerpt: str) -> dict:
    return {"excerpt": excerpt, "content_html": "<p>body</p>", "title": "T"}


def _text(n: int) -> str:
    base = "Bike fitting sets the saddle and bars so every ride feels easy for years on end. "
    s = (base * 6)[:n]
    return s[:-1] + "." if s.endswith(" ") else s


@pytest.mark.parametrize("length", [161, 175, 240, 400])
def test_over_long_excerpt_is_trimmed_into_range(length):
    blog = _blog(_text(length))
    rec = repair_excerpt(blog)

    assert rec is not None, "an over-long excerpt should be repaired"
    after = len(blog["excerpt"])
    assert cfg.EVAL_EXCERPT_MIN_CHARS <= after <= cfg.EVAL_EXCERPT_MAX_CHARS, \
        f"the trimmed length should fall inside the range, got {after}"
    assert rec.before_len == length
    assert rec.after_len == after
    assert str(length) in rec.note and str(after) in rec.note


def test_trim_happens_at_a_word_boundary():
    blog = _blog(_text(200))
    repair_excerpt(blog)
    tail = blog["excerpt"].split()[-1]
    assert tail in _text(200).split(), f"the last word {tail!r} was cut"


def test_dangling_punctuation_is_cleaned():
    long_excerpt = ("Our bike fitting sets your saddle height, corrects cleat angle, "
                    "and removes knee strain, numb hands, and lower back pain for years, "
                    "which is why owners in Boulder keep coming back, again and again, truly.")
    blog = _blog(long_excerpt)
    rec = repair_excerpt(blog)
    assert rec is not None
    assert not blog["excerpt"].endswith((",", ";", ":", "-", " "))


@pytest.mark.parametrize("length", [0, 20, 100, 149])
def test_short_excerpt_is_never_touched(length):
    original = _text(length)
    blog = _blog(original)
    rec = repair_excerpt(blog)
    assert rec is None
    assert blog["excerpt"] == original


def test_in_range_excerpt_is_untouched():
    original = _text(155)
    blog = _blog(original)
    assert repair_excerpt(blog) is None
    assert blog["excerpt"] == original


def test_gives_up_when_trimming_would_fall_below_minimum():
    blog = _blog("x" * 140 + " " + "y" * 60)
    assert repair_excerpt(blog) is None
    assert len(blog["excerpt"]) == 201


def test_gives_up_when_there_is_no_word_boundary():
    blog = _blog("x" * 300)
    assert repair_excerpt(blog) is None
    assert len(blog["excerpt"]) == 300


def test_whitespace_only_difference_is_normalized():
    inner = _text(155)
    blog = _blog(f"   {inner}   ")
    rec = repair_excerpt(blog)
    assert rec is not None
    assert blog["excerpt"] == inner


def test_non_string_excerpt_does_not_crash():
    for bad in (None, 123, {"a": 1}, []):
        blog = {"excerpt": bad}
        assert repair_excerpt(blog) is None
        assert blog["excerpt"] == bad


def test_repair_all_returns_records_and_is_idempotent():
    blog = _blog(_text(300))
    first = repair_all(blog)
    assert len(first) == 1
    second = repair_all(blog)
    assert second == []
