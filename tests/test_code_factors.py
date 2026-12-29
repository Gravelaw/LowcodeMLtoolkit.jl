"""Codes of which somebody said that they are labels, as factors of the tests that hold others equal."""

import json
import re

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import counted
from lowcodeml.project import ACTOR

CALLS = {
    "regression": lambda p, f: p.regression("t", "score", [f, "age"]),
    "huber": lambda p, f: p.regression("t", "score", [f, "age"], model="huber"),
    "fills": lambda p, f: p.regression("t", "score", [f, "gaps"], fill_blanks=True),
    "yes or no": lambda p, f: p.regression("t", "ended", [f, "age"]),
    "survey": lambda p, f: p.survey_estimates("t", "score", factors=[f, "age"], weight="w"),
    "survival": lambda p, f: p.survival_factors("t", "months", "ended", [f, "age"], happened="yes"),
}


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
        }
    )
    frame.write_parquet(folder / "t.parquet")
    p = lc.create(folder / "p", task="analysis")
    p.add(folder / "t.parquet", "t")
    p.names("t", site={"kind": "labels"})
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


@pytest.mark.parametrize("name", CALLS)
def test_a_code_of_a_few_people_is_not_told(coded, name):
    who = ACTOR.set("an assistant")
    try:
        found = CALLS[name](coded, "site")
    finally:
        ACTOR.reset(who)
    told = json.dumps({k: v for k, v in found.items() if k != "code"}, default=str)
    assert "site = 3" in told and not re.search(r"(?<![\w.])4077(?![\w.])", told)
