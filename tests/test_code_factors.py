"""Codes of which somebody said that they are labels, as factors of the tests that hold others equal."""

import contextlib
import io
import json
import os
import re

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import counted, report, stats
from lowcodeml.project import ACTOR

CALLS = {
    "regression": lambda p, f: p.regression("t", "score", [f, "age"]),
    "huber": lambda p, f: p.regression("t", "score", [f, "age"], model="huber"),
    "fills": lambda p, f: p.regression("t", "score", [f, "gaps"], fill_blanks=True),
    "yes or no": lambda p, f: p.regression("t", "ended", [f, "age"]),
    "survey": lambda p, f: p.survey_estimates("t", "score", factors=[f, "age"], weight="w"),
    "survival": lambda p, f: p.survival_factors("t", "months", "ended", [f, "age"], happened="yes"),
}


def held(p, f):
    return p.relate("t", "score", "second", factors=[f, "age"])


@pytest.fixture(scope="module")
def coded(tmp_path_factory):
    folder, rng, n = tmp_path_factory.mktemp("coded"), np.random.default_rng(3), 300
    site = rng.integers(1, 4, n)
    site[:3] = 4077  # three people
    frame = pl.DataFrame(
        {
            "site": site,
            "word": [f"s{s}" for s in site],
            "score": rng.normal(size=n) + site % 5,
            "age": rng.normal(50, 9, n),
            "gaps": [None if i % 12 == 5 else float(v) for i, v in enumerate(rng.normal(size=n))],
            "w": rng.uniform(1, 3, n),
            "months": rng.exponential(9, n) + 0.1,
            "ended": rng.choice(["yes", "no"], n),
            "second": rng.normal(size=n) + site % 5,
            "ward": (wards := rng.integers(100, 140, n)),
            "ward_word": [f"w{w}" for w in wards],
        }
    )
    frame.write_parquet(folder / "t.parquet")
    p = lc.create(folder / "p", task="analysis")
    p.add(folder / "t.parquet", "t")
    p.names("t", site={"kind": "labels"}, ward={"kind": "labels"})
    counted.as_it_looks(p.store)
    return p


def _figures(found: dict) -> list:
    rows = found.get("rows") or found.get("terms") or found.get("factors")
    return [[v for v in row.values() if isinstance(v, float)] for row in rows]


@pytest.mark.parametrize("name", CALLS)
def test_codes_that_are_labels_count_like_words(coded, name):
    code, word = CALLS[name](coded, "site"), CALLS[name](coded, "word")
    assert "site = 3" in json.dumps(code.get("rows", code), default=str)
    np.testing.assert_allclose(np.ravel(_figures(code)), np.ravel(_figures(word)))


def test_a_link_that_the_labels_explain_is_not_reported(coded):
    code, word = held(coded, "site"), held(coded, "word")
    assert code["sentence"].startswith("No clear link") and coded.relate("t", "score", "second")["p"] < 1e-6
    for key in ("estimate", "p", "df", "interval"):
        np.testing.assert_allclose(code[key], word[key])
    # The code that the app shows gives the same numbers, for codes and for words.
    for found in (code, word):
        shown = _printed(coded, found["code"])
        np.testing.assert_allclose([shown[0], shown[-1]], [found["estimate"], found["p"]], rtol=1e-6)


def _printed(p, code):
    before, out = os.getcwd(), io.StringIO()
    os.chdir(p.store.path.parent)
    try:
        with contextlib.redirect_stdout(out):
            exec(code, {})
    finally:
        os.chdir(before)
    return [float(x) for x in re.findall(r"-?\d+\.\d+(?:e-?\d+)?", out.getvalue())]


@pytest.mark.parametrize("who", [None, "an assistant"])
def test_codes_that_are_labels_have_no_correlation(coded, who):
    before = ACTOR.set(who) if who else None
    try:
        for pair in (("site", "score"), ("score", "site")):
            for ask in (report.relate, stats.relate_numbers):
                with pytest.raises(lc.PipelineError, match="to compare 'score' between the groups of 'site'"):
                    ask(coded.store, "t", *pair)
        with pytest.raises(lc.PipelineError, match="as two sets of labels"):
            stats.relate_numbers(coded.store, "t", "site", "ward")
    finally:
        if before:
            ACTOR.reset(before)
    with pytest.raises(lc.PipelineError, match="'Is a difference real\\?'"):
        coded.relate("t", "site", "score")
    codes, words = coded.relate("t", "site", "ended"), coded.relate("t", "word", "ended")
    assert codes["method"] == "Pearson chi-squared test" and codes["p"] == pytest.approx(words["p"])


def test_many_codes_that_are_labels_are_no_number_either(coded):
    """More labels than a test takes: it says so, and does not go on with them as an amount."""
    for call in (*CALLS.values(), held):
        for ward in ("ward", "ward_word"):
            with pytest.raises(lc.PipelineError, match="at most 30"):
                call(coded, ward)


@pytest.mark.parametrize("name", [*CALLS, "held equal"])
def test_a_code_of_a_few_people_is_not_told(coded, name):
    who = ACTOR.set("an assistant")
    try:
        found = CALLS.get(name, held)(coded, "site")
    finally:
        ACTOR.reset(who)
    told = json.dumps({k: v for k, v in found.items() if k != "code"}, default=str)
    assert name == "held equal" or "site = 3" in told
    assert not re.search(r"(?<![\w.])4077(?![\w.])", told)
