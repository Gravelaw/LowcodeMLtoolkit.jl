"""Names, notes, tags and stars that people give to a run afterwards."""

import hashlib
import json
import time

import pytest
from test_swap import project as orders_project

from lowcodeml import notes, registry, training
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import write_json


@pytest.fixture
def shop(tmp_path):
    p = orders_project(tmp_path, "numbers", "random")
    p.train("ridge")
    p.train("ridge", params={"alpha": 5})
    return p


def sums(p):
    files = sorted(f for f in (p.store.path / "runs").rglob("*") if f.is_file())
    return {str(f): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def test_a_note_leaves_the_run_and_the_words_out_of_the_log(shop, capsys):
    before, usual = sums(shop), shop.runs()[0]["label"]
    made = shop.note(1, "Ann Smith looks odd.", name="Without  postcode", tags=["idea", "Idea", " odd one "])
    assert (
        made["name"] == "Without postcode" and made["tags"] == ["idea", "odd one"] and made["revision"] == 1
    )
    assert shop.note(1)["note"] == "Ann Smith looks odd."
    assert shop.note(1, favourite=True)["note"] == "Ann Smith looks odd."  # what is left out stays
    assert sums(shop) == before
    run = training.get_run(shop.store, 1)
    assert run["label"] == "Without postcode" and run["trained_as"] == usual
    log = (shop.store.path / "audit.jsonl").read_text("utf-8")
    assert "run note changed" in log and not any(w in log for w in ("Smith", "postcode", "odd one"))
    assert shop.note(1, name="")["name"] == "" and shop.runs()[0]["label"] == usual
    revision = shop.note(1)["revision"]
    assert shop.note(1, favourite=True)["revision"] == revision  # nothing new, nothing written


def test_what_cannot_be_kept_is_said(shop):
    for wrong, said in [
        ({"name": "x" * 81}, "has 81 characters. The limit is 80"),
        ({"note": "x" * 2001}, "The limit is 2,000"),
        ({"tags": [str(i) for i in range(11)]}, "can have 10 tags"),
        ({"tags": ["a, b"]}, "Make it two tags"),
        ({"tags": "idea"}, "list of words"),
        ({"favourite": "yes"}, "true or false"),
        ({"colour": "red"}, "has no 'colour'"),
    ]:
        with pytest.raises(PipelineError, match=said):
            notes.write(shop.store, "1", wrong)
    with pytest.raises(PipelineError, match="not found"):
        notes.write(shop.store, "99", {"note": "x"})


def test_the_second_of_two_windows_is_told(shop):
    notes.write(shop.store, "1", {"note": "First."}, seen=0)
    with pytest.raises(PipelineError, match=r"It now has the note “First\.”") as error:
        notes.write(shop.store, "1", {"note": "Second."}, seen=0)
    assert error.value.code == "stale" and error.value.details[0]["now"]["revision"] == 1
    assert notes.write(shop.store, "1", {"note": "Second."}, seen=1)["note"] == "Second."


def test_an_assistant_is_named_and_does_not_replace_a_person(shop):
    def ask(**changes):
        return notes.write(shop.store, "1", changes, assistant=True, replace=False)

    assert ask(note="Good.", favourite=True)["by_assistant"] == ["note"]
    assert ask(note="Better.")["note"] == "Better."  # its own words
    assert shop.note(1, "Mine.", tags=["idea"])["by_assistant"] == []
    with pytest.raises(PipelineError, match="A person wrote the note"):
        ask(note="Other.")
    assert ask(tags=["idea", "late"])["tags"] == ["idea", "late"]  # adding takes nothing away
    assert notes.write(shop.store, "1", {"note": "Other."}, assistant=True)["note"] == "Other."
    assert "by an assistant): Other." in "\n".join(notes.in_words(shop.note(1)))


def test_runs_are_found_by_their_words(shop, capsys):
    folder = str(shop.store.path)
    assert main(["note", "1", "Try again in May.", "--tag", "idea", "--star", "-p", folder]) == 0
    assert "Favourite." in capsys.readouterr().out
    assert main(["note", "2", "--hide", "-p", folder]) == 0
    capsys.readouterr()
    assert main(["runs", "-p", folder]) == 0
    said = capsys.readouterr()
    assert "0002" not in said.out and "[idea]" in said.out and "1 hidden" in said.err
    for asked, ids in [
        (["--tag", "IDEA"], ["0001"]),
        (["may", "ridge"], ["0001"]),
        (["--stars"], ["0001"]),
        (["--hidden"], ["0001", "0002"]),
        (["nothing"], []),
    ]:
        assert main(["runs", *asked, "--json", "-p", folder]) == 0
        assert [r["id"] for r in json.loads(capsys.readouterr().out)] == ids
    assert main(["note", "1", "--untag", "idea", "--no-star", "-p", folder]) == 0
    assert shop.note(1)["tags"] == [] and not shop.note(1)["favourite"]


def test_the_model_card_has_the_note(shop):
    shop.note(1, "Not for new customers.", name="Spring", tags=["final"])
    shop.register(1, "spend")
    card = (registry.resolve(shop.store, "spend@1") / "CARD.md").read_text("utf-8")
    assert (
        "- Note: Not for new customers." in card and "- Tags: final" in card and "Spring predicting" in card
    )


def test_two_hundred_runs_are_sifted_at_once(shop):
    run = training.get_run(shop.store, 1)
    runs = [
        {**run, "id": f"{i:04d}", "about": {**run["about"], "note": "word " * 400, "tags": [f"t{i}"]}}
        for i in range(200)
    ]
    start = time.perf_counter()
    assert len(notes.choose(runs, words="word t199", hidden=False)) == 1
    assert time.perf_counter() - start < 0.1


def test_a_file_of_an_older_or_newer_note_is_read(shop):
    (shop.store.path / "notes").mkdir()
    write_json(shop.store.path / "notes" / "0001.json", {"note": "Old."})
    assert shop.runs()[0]["about"]["tags"] == [] and shop.note(1)["note"] == "Old."
