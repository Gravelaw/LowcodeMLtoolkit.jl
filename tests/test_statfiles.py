"""Files from SAS, SPSS and Stata: rows, texts of columns, names for codes and codes for "no answer" (IM-08)."""

import datetime as dt
from pathlib import Path

import polars as pl
import pyreadstat
import pytest
from playwright.sync_api import expect
from test_add_data import adding  # noqa: F401
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import statfiles
from lowcodeml.cli import main
from lowcodeml.look import look
from lowcodeml.portable import PipelineError

TITLES = {"q1": "How satisfied are you?"}
NAMES = {"q1": {1: "low", 2: "high", 99: "refused"}}
WRITERS = {
    "sav": pyreadstat.write_sav,
    "zsav": lambda df, path, **more: pyreadstat.write_sav(df, path, compress=True, **more),
    "por": pyreadstat.write_por,
    "sas7bdat": pyreadstat.write_sas7bdat,
    "xpt": pyreadstat.write_xport,
    "dta": pyreadstat.write_dta,
}
WITH_NAMES = ("sav", "zsav", "dta")


def answers(rows: int = 4) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "id": range(1, rows + 1),
            "q1": [(1.0, 99.0, None, 2.0)[i % 4] for i in range(rows)],
            "weight": [(1.5, 2.0, None, 3.0)[i % 4] for i in range(rows)],
            "site": [("North", "", None, "South")[i % 4] for i in range(rows)],
            "day": [
                (dt.date(2024, 1, 1), None, dt.date(2024, 1, 3), dt.date(1950, 1, 1))[i % 4]
                for i in range(rows)
            ],
        },
        schema_overrides={"id": pl.Int64},
    )


def survey(folder: Path, kind: str = "sav", rows: int = 4, name: str = "survey", **more) -> Path:
    path = folder / f"{name}.{kind}"
    if kind in WITH_NAMES:
        more = {"variable_value_labels": NAMES, **more}
    WRITERS[kind](answers(rows), str(path), column_labels=TITLES, **more)
    return path


@pytest.fixture
def project(tmp_path):
    return lc.create(tmp_path / "lab")


@pytest.mark.parametrize("kind", WRITERS)
def test_each_kind_gives_its_rows_and_what_it_says_of_them(project, tmp_path, kind):
    path = survey(tmp_path, kind)
    seen = look(path)
    done = project.add(path)
    frame = project.frame("survey")
    names = {c.lower(): c for c in frame.columns}  # an SPSS portable file has capitals only
    assert frame[names["id"]].to_list() == [1, 2, 3, 4]
    assert frame[names["q1"]].to_list() == [1, 99, None, 2]
    assert frame[names["weight"]].to_list() == [1.5, 2.0, None, 3.0]
    assert frame[names["site"]].to_list() == ["North", None, None, "South"]
    assert frame[names["day"]].to_list() == answers()["day"].to_list()
    assert done["types"][names["q1"]] == "integer" and done["types"][names["day"]] == "date"

    assert [c["name"] for c in seen["columns"]] == [c for c in frame.columns if c != "__row"]
    assert {c["name"]: c["type"] for c in seen["columns"]} == done["types"]
    if kind != "xpt":
        assert seen["rows_in_file"] == 4
    entry = project.store.manifest()["tables"]["survey"]
    if kind != "por":
        assert entry["titles"] == TITLES
        assert next(c for c in seen["columns"] if c["name"] == "q1")["title"] == TITLES["q1"]
    if kind in WITH_NAMES:
        assert entry["codes"]["q1"]["names"] == {"1": "low", "2": "high", "99": "refused"}


def test_codes_marked_as_missing_become_blanks_or_stay(project, tmp_path):
    path = survey(tmp_path, missing_ranges={"q1": [99]})
    done = project.add(path)
    assert project.frame("survey")["q1"].to_list() == [1, None, None, 2]
    assert "q1: 1 answer marked as missing (99 = refused)." in done["notes"]
    assert project.store.manifest()["tables"]["survey"]["codes"]["q1"]["names"] == {"1": "low", "2": "high"}

    project.add(path, "kept", missing_codes="keep")
    assert project.frame("kept")["q1"].to_list() == [1, 99, None, 2]
    assert "99" in project.store.manifest()["tables"]["kept"]["codes"]["q1"]["names"]

    survey(tmp_path, name="range", missing_ranges={"q1": [{"lo": 2, "hi": 99}]})
    project.add(tmp_path / "range.sav")
    assert project.frame("range")["q1"].to_list() == [1, None, None, None]
    with pytest.raises(PipelineError, match="missing_codes"):
        project.add(path, "odd", missing_codes="maybe")


def test_letters_of_stata_are_blanks_with_a_reason(project, tmp_path):
    frame = pl.DataFrame({"q": pl.Series(["a", 1, 2, "b"], dtype=pl.Object), "w": [1.0, 2.5, 3.0, 4.0]})
    try:
        pyreadstat.write_dta(
            frame,
            str(tmp_path / "s.dta"),
            missing_user_values={"q": ["a", "b"]},
            variable_value_labels={"q": {"a": "refused", 1: "yes", 2: "no"}},
        )
    except (pyreadstat.PyreadstatError, pl.exceptions.PolarsError) as error:
        pytest.skip(f"the writer cannot make such a file: {error}")
    done = project.add(tmp_path / "s.dta")
    assert project.frame("s")["q"].to_list() == [None, 1, 2, None]
    assert any(n.startswith("q: 2 answers marked as missing (a = refused") for n in done["notes"])
    assert project.store.manifest()["tables"]["s"]["codes"]["q"]["names"] == {"1": "yes", "2": "no"}


def test_the_names_of_a_sas_catalog(project, tmp_path, monkeypatch):
    """No free program writes such a catalog, so the reader is given the names that it would find there."""
    path = survey(tmp_path, "sas7bdat")
    (tmp_path / "names.sas7bcat").write_bytes(b"stand-in")
    real, given = pyreadstat.read_sas7bdat, []

    def read(source, catalog_file=None, **more):
        frame, meta = real(source, **more)
        if catalog_file:
            given.append(Path(catalog_file).name)
            meta.variable_value_labels = {"q1": {1.0: "low", 2.0: "high"}}
        return frame, meta

    monkeypatch.setattr(pyreadstat, "read_sas7bdat", read)
    project.add(path, "plain")
    project.add(path, "named", catalog=str(tmp_path / "names.sas7bcat"))
    assert not project.store.manifest()["tables"]["plain"].get("codes")
    assert project.store.manifest()["tables"]["named"]["codes"]["q1"]["names"] == {"1": "low", "2": "high"}
    tables = project.store.manifest()["tables"]
    assert (
        tables["plain"]["snapshot"] == tables["named"]["snapshot"]
    )  # names change no rows, so a split stays
    assert set(given) == {"names.sas7bcat"}
    (tmp_path / "names.sas7bcat").rename(tmp_path / "formats.sas7bcat")
    assert "Names for codes come from formats.sas7bcat." in project.add(path, "beside")["notes"]
    with pytest.raises(PipelineError, match="sas7bcat"):
        project.add(survey(tmp_path), "s", catalog=str(tmp_path / "formats.sas7bcat"))


def test_a_file_in_several_pieces(project, tmp_path, monkeypatch):
    monkeypatch.setattr(statfiles, "AT_ONCE", 100)
    for kind in ("sav", "xpt"):
        for rows in (199, 200, 201):
            name = f"{kind}{rows}"
            done = project.add(survey(tmp_path, kind, rows, name))
            assert done["rows"] == rows
            assert project.frame(name)["id"].to_list() == list(range(1, rows + 1))
    assert not list((project.store.path / ".tmp").glob("*"))


def test_a_file_that_is_none_and_one_without_rows(project, tmp_path):
    (tmp_path / "x.sav").write_bytes(b"no survey at all")
    for read in (look, project.add):
        with pytest.raises(PipelineError, match=r"x\.sav is no SPSS file that can be read"):
            read(tmp_path / "x.sav")
    pyreadstat.write_sav(answers().head(0), str(tmp_path / "none.sav"))
    with pytest.raises(PipelineError):
        project.add(tmp_path / "none.sav")
    assert not project.store.manifest()["tables"]


def test_next_month_keeps_the_names_that_somebody_gave(project, tmp_path):
    project.add(survey(tmp_path))
    project.names("survey", q1={1: "unhappy", 2: "happy"})
    done = project.add(survey(tmp_path, rows=8), "survey")
    assert done["rows"] == 8
    entry = project.store.manifest()["tables"]["survey"]
    assert entry["codes"]["q1"]["names"] == {"1": "unhappy", "2": "happy"}
    assert entry["titles"] == TITLES


def test_texts_follow_a_new_name_a_copy_and_a_stack(project, tmp_path):
    for month, rows in (("may", 4), ("june", 8)):
        survey(tmp_path, name=month, rows=rows)
    project.add([tmp_path / "may.sav", tmp_path / "june.sav"], "both", as_one=True)
    entry = project.store.manifest()["tables"]["both"]
    assert entry["titles"] == TITLES and entry["codes"]["q1"]["names"]["2"] == "high"
    project.rename("both", {"q1": "satisfied"})
    entry = project.store.manifest()["tables"]["both"]
    assert entry["titles"] == {"satisfied": TITLES["q1"]} and "satisfied" in entry["codes"]


def test_a_model_scores_a_survey_file(tmp_path):
    project = lc.create(tmp_path / "scores", task="classification")
    rows = 80
    frame = answers(rows).with_columns(good=pl.Series([i % 4 == 0 for i in range(rows)]).cast(pl.Int64))
    pyreadstat.write_sav(frame, str(tmp_path / "s.sav"), missing_ranges={"q1": [99]})
    project.add(tmp_path / "s.sav")
    project.roles("s", good="target")
    project.split("s")
    run = project.train("logistic")
    done = project.predict(run, tmp_path / "s.sav", tmp_path / "out.csv")
    assert done["rows"] == rows
    assert pl.read_csv(tmp_path / "out.csv").height == rows


def test_the_command_line(tmp_path, capsys):
    path = survey(tmp_path, missing_ranges={"q1": [99]})
    lc.create(tmp_path / "lab")
    main(["add", "-p", str(tmp_path / "lab"), str(path), "--look"])
    assert "How satisfied are you?" in capsys.readouterr().out
    main(["add", "-p", str(tmp_path / "lab"), str(path), "--missing-codes", "keep"])
    assert lc.open(tmp_path / "lab").frame("survey")["q1"].to_list() == [1, 99, None, 2]


def test_the_window_shows_texts_and_names(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    dialog = start()
    page.set_input_files("input[type=file]", survey(tmp_path, missing_ranges={"q1": [99]}))
    shown = dialog.get_by_role("region", name="First rows of survey.sav")
    expect(shown.locator("thead")).to_contain_text("How satisfied are you?")
    expect(shown).to_contain_text("low (1)")
    expect(dialog).to_contain_text("q1: 1 answer marked as missing (99 = refused).")
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    expect(page.locator("main")).to_contain_text("How satisfied are you?")
    assert p.frame("survey")["q1"].null_count() == 2


def test_the_window_takes_a_catalog_beside_the_sas_files(page, workbench, tmp_path):  # noqa: F811
    """The app has no way to write a real catalog, so this one cannot be read, and the window says so."""
    p = lc.create(tmp_path / "projects" / "lab")
    page.goto(workbench)
    page.get_by_role("link", name="lab").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog", name="Add data")
    (tmp_path / "names.sas7bcat").write_bytes(b"stand-in")
    page.set_input_files("input[type=file]", [survey(tmp_path, "sas7bdat"), tmp_path / "names.sas7bcat"])
    expect(dialog).to_contain_text("names.sas7bcat gives the names for the codes of the SAS files.")
    expect(dialog).to_contain_text("names.sas7bcat is no SAS catalog that can be read")
    dialog.get_by_role("button", name="Leave it out").click()
    expect(dialog.get_by_role("region", name="First rows of survey.sas7bdat")).to_be_visible()
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert list(p.store.manifest()["tables"]) == ["survey"]
    assert not list((p.store.path / ".tmp").glob("upload-*"))


@pytest.mark.parametrize(
    "kind, formats",
    [
        ("sav", {"slept": "TIME8", "clock": "TIME8", "away": "DTIME14", "month": "MOYR8"}),
        ("sas7bdat", {"slept": "TIME8.", "clock": "TIME8.", "away": "MMSS8.", "month": "MONYY7."}),
        ("xpt", {"slept": "TIME8.", "clock": "TIME8.", "away": "MMSS8.", "month": "MONYY7."}),
    ],
)
def test_lengths_of_time_keep_their_days(project, tmp_path, kind, formats):
    """26:30 is 26.5 hours, as from Excel, and not half past two. A time of day stays one."""
    day = (dt.date(2023, 5, 1) - (dt.date(1582, 10, 14) if kind == "sav" else dt.date(1960, 1, 1))).days
    rows = {
        "slept": [95400.0, 3600.0, None],
        "clock": [9000.0, 60.0, None],
        "away": [60.0, 5400.0, None],
        "month": [day * (86400.0 if kind == "sav" else 1.0)] * 3,
    }
    WRITERS[kind](pl.DataFrame(rows), str(tmp_path / f"t.{kind}"), variable_format=formats)
    added = project.add(tmp_path / f"t.{kind}")
    frame = project.frame("t")
    assert frame["slept"].to_list() == [26.5, 1.0, None]
    assert frame["away"].to_list() == [pytest.approx(1 / 60, abs=1e-6), 1.5, None]
    assert [str(v)[:5] for v in project.frame("t", exact=True)["clock"].to_list()[:2]] == ["02:30", "00:01"]
    assert frame["month"].to_list() == [dt.date(2023, 5, 1)] * 3
    (note,) = [n for n in added["notes"] if "lengths of time" in n]
    assert note.startswith("away, slept:")
