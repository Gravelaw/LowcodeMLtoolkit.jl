"""Practice data: the same rows on every system, with what a first project should meet."""

import hashlib

import pytest

import lowcodeml as lc
from lowcodeml import made_up, overview
from lowcodeml.cli import main


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    return lc.practice(tmp_path_factory.mktemp("home") / "practice")


def test_the_tables_are_the_same_everywhere(tmp_path):
    """The guide names numbers from them. After a wanted change of made_up.py, take the new sums."""
    sums = {n: hashlib.sha256(f.read_bytes()).hexdigest()[:16] for n, f in made_up.write(tmp_path).items()}
    assert sums == {"customers": "f38e469d0351fcbd", "orders": "1c6c4ab57637d3e8"}


def test_it_holds_what_a_first_project_meets(project):
    df = project.query("SELECT * FROM customers")
    assert df.height == 3000 and 0.12 < df["left"].mean() < 0.18
    assert 0 < df["age"].null_count() < 300
    assert 0 < (df["city"] == "Tartu").sum() < 60
    bought = project.query("SELECT count(*) AS n FROM orders JOIN customers USING (customer_id)")
    assert bought["n"][0] == 9000


def test_the_overview_names_what_matters_and_the_app_warns(project):
    found = overview.overview(project.store, "customers", "left")
    named = {c for link in found["with"] for c in link["columns"]} - {"left"}
    assert named == {"contract", "support_calls", "closing_fee"}
    assert not any("newsletter" in f["columns"] for f in found["findings"])
    project.roles("customers", left="target")
    told = project.profile("customers")["warnings"]
    assert [w["column"] for w in told if w["kind"] == "answer"] == ["closing_fee"]


def test_a_tree_and_a_network_beat_the_simple_guess(tmp_path):
    p = lc.practice(tmp_path / "practice")
    p.roles("customers", left="target", closing_fee="ignore")
    p.split("customers")
    for model in ("lightgbm", "neural_network"):
        run = p.train(model)
        assert run["summary"]["log_loss"]["mean"] < run["baseline"]["log_loss"]["mean"], model


def test_it_is_opened_and_not_made_again(tmp_path):
    p = lc.practice(tmp_path / "practice")
    p.roles("customers", left="target")
    p.save_copy("orders", "mine")
    again = lc.practice(tmp_path / "practice")
    assert again.store.manifest()["tables"]["customers"]["roles"] == {"left": "target"}
    assert set(again.store.manifest()["tables"]) == {"customers", "orders", "mine"}

    # One that was cut off while it was made gets its tables.
    store = lc.create(tmp_path / "cut").store
    store.update(lambda m: m.update(practice=True))
    assert set(lc.practice(tmp_path / "cut").store.manifest()["tables"]) == {"customers", "orders"}


def test_a_project_of_your_own_is_never_touched(tmp_path):
    lc.create(tmp_path / "practice")
    with pytest.raises(lc.PipelineError, match="project of your own"):
        lc.practice(tmp_path / "practice")
    assert lc.open(tmp_path / "practice").store.manifest()["tables"] == {}


def test_the_command(tmp_path, capsys):
    for made in ("True", "False"):
        assert main(["practice", str(tmp_path / "practice")]) == 0
        assert f"made: {made}" in capsys.readouterr().out
