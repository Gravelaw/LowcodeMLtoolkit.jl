"""Texts in pieces of letters: the same numbers as scikit-learn, better than labels with typing errors, one row or many."""

import json

import numpy as np
import polars as pl
import pytest
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import roc_auc_score
from test_trust import project

from lowcodeml import portable as core
from lowcodeml import registry
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

PARTS = [
    "ka",
    "ri",
    "mon",
    "ter",
    "vel",
    "sou",
    "din",
    "pra",
    "lex",
    "tor",
    "bin",
    "gas",
    "hul",
    "fen",
    "ost",
]


def mistyped(word, rng):
    letters = list(word)
    for _ in range(rng.integers(0, 3)):
        at, how, letter = rng.integers(len(letters)), rng.integers(3), chr(97 + rng.integers(26))
        if how == 0 and len(letters) > 3:
            del letters[at]
        elif how == 1:
            letters.insert(at, letter)
        else:
            letters[at] = letter
    return "".join(letters)


def makers(rows, seed, count=40):
    """What a maker is worth decides the answer, and most of the names have a typing error."""
    fixed, rng = np.random.default_rng(99), np.random.default_rng(seed)
    names = [" ".join("".join(fixed.choice(PARTS, n)).capitalize() for n in (3, 2)) for _ in range(count)]
    worth, who = fixed.normal(size=count), rng.integers(0, count, rows)
    return pl.DataFrame(
        {
            "name": [mistyped(names[i], rng) for i in who],
            "luck": rng.normal(size=rows),
            "y": np.where(rng.random(rows) < 1 / (1 + np.exp(-1.2 * worth[who])), "yes", "no"),
        }
    )


def settings(model, text):
    return {
        "task": "classification", "target": "y", "classes": ["no", "yes"], "labels": None, "features": ["name", "luck"],
        "prep": {"text": text}, "model": model, "params": {}, "seed": 0, "threads": 2, "log_target": False,
        "threshold": 0.5,
    }  # fmt: skip


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_names_with_typing_errors(model):
    known, new = makers(4000, 0), makers(6000, 1)
    truth = (new["y"] == "yes").to_numpy()
    found = {}
    for text in ("labels", "pieces"):
        fitted = core.fit_pipeline(known, settings(model, text))
        found[text] = roc_auc_score(truth, core.predict_pipeline(fitted, new)[0])
    assert found["pieces"] > 0.67 and found["pieces"] > found["labels"] + 0.05


def test_the_numbers_are_those_of_scikit_learn():
    texts = makers(1500, 2)["name"]
    s = core._fit_pieces(texts, {})
    ours = core._piece_matrix(texts, s)[0] * s["unit"]
    weigh = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4), vocabulary=s["pieces"])
    theirs = weigh.fit_transform(texts.to_list())
    assert np.abs((core._weigh_pieces(texts, s) - theirs).toarray()).max() < 1e-9
    reduced = TruncatedSVD(30, algorithm="arpack", random_state=0).fit(theirs)
    assert np.abs(reduced.components_.T - core._unpack(s["matrix"])).max() < 6e-7  # rounded to six places
    assert ours == pytest.approx(theirs @ reduced.components_.T, abs=5e-6)
    assert json.dumps(core._fit_pieces(texts, {})) == json.dumps(s)


def test_blanks_and_texts_without_a_known_piece():
    texts = makers(1000, 3)["name"]
    s = core._fit_pieces(pl.concat([texts, pl.Series("name", [None], dtype=pl.String)]), {"piece_columns": 5})
    x, new = core._piece_matrix(pl.Series("name", [None, "", "12", texts[0]]), s)
    assert new == 2 and x.shape == (4, 6) and not x[:3, :5].any() and x[3, :5].any()
    assert x[:, 5].tolist() == [1, 0, 0, 0]
    many = makers(300, 4)["name"]
    together = core._piece_matrix(many, s)[0]
    alone = np.vstack([core._piece_matrix(many[i : i + 1], s)[0] for i in range(300)])
    assert np.array_equal(together, alone)
    # A piece that only one row has could give a name away.
    s = core._fit_pieces(pl.concat([texts, pl.Series("name", ["Qxqzwx"])]), {})
    assert not any("xq" in piece for piece in s["pieces"])


def test_validation_rows_add_no_piece():
    frame = pl.concat([makers(800, 5), makers(200, 6).with_columns(name=pl.lit("Zyzzyxzyzzyx"))])
    mask = np.arange(1000) < 800
    [state] = core.fit_prep(frame, ["name"], {"text": "pieces"}, "ridge", mask)
    assert not any("zy" in piece for piece in state["pieces"])


def test_from_the_question_to_the_model_in_use(tmp_path):
    p = project(tmp_path, makers(1500, 7).with_columns(kind=pl.lit("b")).with_columns(
        kind=pl.when(pl.col("luck") > 0).then(pl.lit("a")).otherwise("kind")))  # fmt: skip
    [asked] = p.suggest_prep()
    assert asked["column"] == "name" and "different spellings, most used once" in asked["text"]
    with pytest.raises(PipelineError, match="only 2 different texts"):
        p.train("logistic", prep={"columns": {"kind": {"text": "pieces"}}})
    with pytest.raises(PipelineError, match="only 2 different texts"):
        p.preview_prep("logistic", {"columns": {"kind": {"text": "pieces"}}})
    with pytest.raises(PipelineError, match="Swap"):
        p.train("logistic", prep={"text": "pieces", "piece_from": 5})
    shown = p.preview_prep("logistic", {"columns": {"name": {"text": "pieces"}}})
    [seen] = shown["pieces"]
    assert seen["columns"] == 30 and seen["alike"] and 0.2 < seen["told"] < 1

    run = p.train(
        "logistic", prep={"columns": asked and {"name": asked["prep"]}}, features=["name", "kind", "luck"]
    )
    terms = {c["term"] for c in run["explanation"]["coefficients"]}
    assert not any("pieces" in t for t in terms)  # one of them means nothing by itself
    row = p.explain_row(run, row=3)
    assert {c["feature"] for c in row["contributions"]} == {"name", "kind", "luck"}
    p.register(run, "makers")
    version = registry.resolve(p.store, "makers@1")
    assert "can be parts of real names" in (version / "CARD.md").read_text(encoding="utf-8")
    assert json.loads((version / "model.json").read_text())["format"] == core.CORRECTED
    said, notes = Scorer(version, "makers@1").records([{"name": "12", "kind": "a", "luck": 0.1}])[:2]
    assert said and any("name" in n for n in notes)
    damaged = json.loads((version / "model.json").read_text())
    entry = next(s for s in damaged["prep"] if s["kind"] == "pieces")
    entry["idf"] = entry["idf"][:-1]
    (version / "model.json").write_text(json.dumps(damaged))
    with pytest.raises(PipelineError):
        Scorer(version, "makers@1").records([{"name": "12", "kind": "a", "luck": 0.1}])
