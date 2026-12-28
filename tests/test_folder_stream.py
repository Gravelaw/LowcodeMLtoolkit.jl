"""A stream that follows a pattern of files, such as one per day: every row once, in order, also across a restart."""

import json
import threading

import pytest
from conftest import people, until

from lowcodeml import PipelineError, registry
from lowcodeml.cli import main
from lowcodeml.scoring import Scorer
from lowcodeml.stream import FileSource, FolderSource, JsonlSink, run_stream

ROWS = people(60, 9).select("id", "age", "income", "city").to_dicts()


def put(folder, name, rows, end="\n"):
    with open(folder / name, "a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(json.dumps(r) for r in rows) + end)


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "in").mkdir()
    return tmp_path / "in"


@pytest.fixture
def scorer(split):
    split.register(split.train("logistic"), "churn")
    return Scorer(registry.resolve(split.store, "churn@1"))


def written(out):
    return [json.loads(line) for line in out.read_text().splitlines()] if out.is_file() else []


def test_three_files_one_of_them_added_meanwhile_give_every_row_once(scorer, folder, tmp_path):
    out, stop = tmp_path / "out.jsonl", threading.Event()
    put(folder, "events-9.jsonl", ROWS[:20], end="")  # finished without a last line end: its last row counts
    put(folder, "events-10.jsonl", ROWS[20:30])
    source = FolderSource(folder / "events-*.jsonl", tmp_path / "at.json")
    sinks = JsonlSink(out), JsonlSink(tmp_path / "no.jsonl")
    work = threading.Thread(
        target=run_stream, args=(scorer, source, *sinks), kwargs={"stop": stop, "max_wait": 0.05}
    )
    work.start()
    try:
        until(lambda: len(written(out)) == 30)
        put(folder, "events-10.jsonl", ROWS[30:40])  # still the newest, so it can grow
        until(lambda: len(written(out)) == 40)
        put(folder, "events-11.jsonl", ROWS[40:])
        until(lambda: len(written(out)) == 60)
    finally:
        stop.set()
        work.join()
    rows = written(out)
    assert [r["id"] for r in rows] == [r["id"] for r in ROWS]
    assert len({(r["source"], r["offset"]) for r in rows}) == 60
    assert [r["source"] for r in rows[::20]] == ["events-9.jsonl", "events-10.jsonl", "events-11.jsonl"]
    assert json.loads((tmp_path / "at.json").read_text())["file"] == "events-11.jsonl"


def test_it_goes_on_where_it_was_also_when_old_files_are_gone(folder, tmp_path, capsys):
    pattern, at = folder / "e-*.jsonl", tmp_path / "at.json"
    put(folder, "e-1.jsonl", ROWS[:3])
    first = FolderSource(pattern, at)
    first.commit(first.poll(2, 0)[-1].next)
    put(folder, "e-2.jsonl", ROWS[3:5])
    again = FolderSource(pattern, at)
    assert (again.name, len(again.poll(10, 0))) == ("e-1.jsonl", 1)  # the row that was not confirmed
    assert (len(again.poll(10, 0)), again.name) == (2, "e-2.jsonl")
    put(folder, "e-1.jsonl", ROWS[:1])
    assert again.poll(10, 0) == []
    assert (
        "e-1.jsonl got more rows after a later file had begun. 1 row is not scored" in capsys.readouterr().err
    )
    (folder / "e-1.jsonl").unlink()
    gone = FolderSource(pattern, at)
    assert (len(gone.poll(10, 0)), gone.name) == (2, "e-2.jsonl")
    assert "e-1.jsonl is gone" in capsys.readouterr().err


def test_what_cannot_work_is_refused(split, folder, tmp_path, capsys):
    with pytest.raises(PipelineError, match="No file fits"):
        FolderSource(folder / "e-*.jsonl", tmp_path / "at.json")
    with pytest.raises(PipelineError, match="not their folder"):
        FolderSource(tmp_path / "*" / "e-*.jsonl", tmp_path / "at.json")
    put(folder, "e-1.jsonl", ROWS[:3])
    for one, other in ((FolderSource, FileSource), (FileSource, FolderSource)):
        at = tmp_path / f"{one.__name__}.json"
        names = {FolderSource: folder / "e-*.jsonl", FileSource: folder / "e-1.jsonl"}
        source = one(names[one], at)
        source.commit(source.poll(10, 0)[-1].next)
        if other is FolderSource:
            with pytest.raises(PipelineError, match="position in a single file"):
                other(names[other], at)
    put(folder, "f.jsonl", ROWS[:3])
    with pytest.raises(PipelineError, match="position in another file"):
        FileSource(folder / "f.jsonl", tmp_path / "FolderSource.json")
    split.register(split.train("logistic"), "churn")
    order = ["stream", "-p", str(split.store.path), "--model", "churn@1", "--once"]
    assert main([*order, "--in", str(folder / "*.jsonl"), "--out", str(folder / "out.jsonl")]) == 2
    assert "would read what it writes" in capsys.readouterr().err
    assert main([*order, "--in", str(folder / "e-*.jsonl"), "--out", str(tmp_path / "out.jsonl")]) == 0
    assert len(written(tmp_path / "out.jsonl")) == 3


def test_rows_that_come_too_late_are_named_and_counted_also_after_a_restart(folder, tmp_path, capsys):
    def run():
        source, rows = FolderSource(folder / "e-*.jsonl", tmp_path / "at.json"), []
        while batch := source.poll(100, 0):
            rows += [json.loads(r.value)["id"] for r in batch]
            source.commit(batch[-1].next)
        return rows, capsys.readouterr().err

    put(folder, "e-2.jsonl", ROWS[:3])
    put(folder, "e-3.jsonl", ROWS[3:6])
    assert run() == ([r["id"] for r in ROWS[:6]], "")
    assert run() == ([], "")
    put(folder, "e-1.jsonl", ROWS[6:8], end="")  # earlier than all, and its last row has no line end
    put(folder, "e-2.jsonl", ROWS[8:13])
    for _ in range(2):
        rows, said = run()
        assert rows == [] and said.count("warning") == 2
        assert "e-1.jsonl came after a later file had begun. 2 rows are not scored." in said
        assert "e-2.jsonl got more rows after a later file had begun. 5 rows are not scored." in said
        assert "a file whose name comes after e-3.jsonl" in said


def test_after_a_replaced_file_the_advice_scores_only_that_file(folder, tmp_path):
    pattern, at = folder / "e-*.jsonl", tmp_path / "at.json"
    put(folder, "e-1.jsonl", ROWS[:3])
    put(folder, "e-2.jsonl", ROWS[3:6])
    source = FolderSource(pattern, at)
    for _ in range(2):
        source.commit(source.poll(10, 0)[-1].next)
    (folder / "e-2.jsonl").unlink()
    put(folder, "e-2.jsonl", ROWS[10:14])
    with pytest.raises(PipelineError, match=r"a later name, such as e-2_b\.jsonl") as error:
        FolderSource(pattern, at)
    assert "Do not delete the checkpoint" in str(error.value)
    (folder / "e-2.jsonl").rename(folder / "e-2_b.jsonl")
    put(folder, "e-3.jsonl", ROWS[14:15])
    source = FolderSource(pattern, at)
    assert (len(source.poll(10, 0)), source.name) == (4, "e-2_b.jsonl")
    assert (len(source.poll(10, 0)), source.name) == (1, "e-3.jsonl")
