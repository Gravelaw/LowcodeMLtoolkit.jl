"""Maps on borders that a person brings, and notes on charts (borders.py, chartnotes.py)."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError

COUNTIES = ["Østfold", "Oslo", "Viken", "Innlandet", "Agder", "Rogaland", "Troms", "Nordland", "Vestland"]
TYPED = {"Østfold": "ostfold", "Viken": "VIKEN", "Rogaland": "Rogalnd"}


def square(x, y, side=1.0):
    return [[x, y], [x + side, y], [x + side, y + side], [x, y + side], [x, y]]


def borders_file(folder, name="counties.geojson", places=COUNTIES):
    """Nine square counties in rows of four, each with a name and a code. Oslo has a hole, Agder has two parts."""
    features = []
    for i, county in enumerate(places):
        x, y = 5 + i % 4 * 1.2, 58 + i // 4 * 1.2
        shape = {"type": "Polygon", "coordinates": [square(x, y)]}
        if county == "Oslo":
            shape["coordinates"].append(square(x + 0.4, y + 0.4, 0.2))
        if county == "Agder":
            shape = {
                "type": "MultiPolygon",
                "coordinates": [[square(x, y, 0.4)], [square(x + 0.5, y + 0.5, 0.5)]],
            }
        said = {"name": county, "code": f"{i + 1:02d}", "country": "Norway"}
        features.append({"type": "Feature", "properties": said, "geometry": shape})
    path = folder / name
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
    return path


def patients(rows=900):
    rng = np.random.default_rng(3)
    place = rng.integers(0, 8, rows)  # Vestland has none
    return pl.DataFrame(
        {
            "county": [
                None if i % 50 == 0 else TYPED.get(COUNTIES[k], COUNTIES[k]) for i, k in enumerate(place)
            ],
            "code": place + 1,
            "stay": np.round(5 + place + rng.normal(0, 1, rows), 2),
            "died": np.where(rng.random(rows) < 0.1 + place / 20, "yes", "no"),
            "day": pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 12, 31), eager=True).gather(
                np.arange(rows) % 366
            ),
        }
    )


@pytest.fixture
def atlas(tmp_path):
    p = lc.create(tmp_path / "atlas", task="analysis")
    patients().write_parquet(tmp_path / "patients.parquet")
    p.add(tmp_path / "patients.parquet", "patients")
    p.add_borders(borders_file(tmp_path), "counties")
    return p


def drawn(p, across="county", up="stay", **more):
    return p.chart("patients", across, up, kind="map", **more)


def test_places_are_found_whatever_their_spelling_and_the_rest_is_listed(atlas):
    made = drawn(atlas)
    r = made["result"]
    assert made["settings"]["summary"] == "mean" and r["names_in"] == "name"  # an average, not a total
    df = patients()
    for one in r["places"]:
        own = df.filter(county=one["name"])
        assert one["value"] == pytest.approx(own["stay"].mean()) and one["rows"] == own.height
    assert {p["name"] for p in r["places"]} == {
        "ostfold",
        "VIKEN",
        "Oslo",
        "Innlandet",
        "Agder",
        "Troms",
        "Nordland",
    }
    ((name, near),) = [(o["name"], o["near"]) for o in r["without"]]
    assert (name, near) == ("Rogalnd", "Rogaland")
    said = " ".join(r["notes"])
    assert "not on the map: Rogalnd. Rogalnd may be Rogaland." in said
    assert (
        "2 places of the borders have no value and stay empty." in said and "18 rows without a county" in said
    )
    assert sum(p["rows"] for p in r["places"] + r["without"]) + 18 == df.height


def test_codes_find_the_column_with_codes(atlas):
    r = drawn(atlas, "code")["result"]
    assert r["names_in"] == "code" and len(r["places"]) == 8 and not r["without"]  # 1 is "01"
    with pytest.raises(PipelineError, match="No value of code is a place"):
        drawn(atlas, "code", options={"names_in": "name"})
    with pytest.raises(PipelineError, match=r"have no 'postcode'\. There: name, code"):
        drawn(atlas, "code", options={"names_in": "postcode"})


def test_two_spellings_are_one_place(tmp_path, atlas):
    pl.DataFrame({"county": ["Oslo", "oslo ", "OSLO", "Troms"], "stay": [1.0, 2.0, 6.0, 4.0]}).write_parquet(
        tmp_path / "two.parquet"
    )
    atlas.add(tmp_path / "two.parquet", "two")
    r = atlas.chart("two", "county", "stay", kind="map")["result"]
    assert {(p["rows"], p["value"]) for p in r["places"]} == {(3, 3.0), (1, 4.0)}
    assert "Taken as one place" in " ".join(r["notes"])


def test_the_colours_have_five_steps_of_as_many_places_or_as_wide(atlas):
    r = drawn(atlas, "code")["result"]
    steps = [p["step"] for p in r["places"]]
    assert set(steps) == set(range(5)) and len(r["limits"]) == 4
    assert max(map(steps.count, steps)) - min(map(steps.count, steps)) <= 1
    assert steps == sorted(steps, reverse=True)  # the darkest is the highest
    r = drawn(atlas, "code", options={"classes": "width"})["result"]
    assert np.ptp(np.diff(r["limits"])) == pytest.approx(0, abs=1e-9)


def test_values_around_zero_have_a_step_on_each_side(atlas, tmp_path):
    change = {"Oslo": -8.0, "Agder": -1.0, "Troms": 0.5, "Viken": 1.0, "Innlandet": 6.0, "Nordland": 0.0}
    pl.DataFrame({"county": list(change), "change": list(change.values())}).write_parquet(
        tmp_path / "c.parquet"
    )
    atlas.add(tmp_path / "c.parquet", "c")
    for classes, limits in (("places", [-4.5, 0, 0.25, 3.5]), ("width", [-8 * 2 / 3, -8 / 3, 0, 3])):
        asked = {"kind": "map", "summary": "mean", "options": {"classes": classes}}
        r = atlas.chart("c", "county", "change", **asked)["result"]
        assert r["limits"] == pytest.approx(limits) and r["turns"]
        step = {p["name"]: p["step"] for p in r["places"]}
        assert step["Oslo"] == 0 and step["Innlandet"] == 4
        zero = r["limits"].index(0) + 1
        assert (
            step["Agder"] < zero == step["Nordland"] <= step["Troms"]
        )  # nothing is on the side of zero and above
    assert not drawn(atlas)["result"]["turns"]


def test_a_total_says_what_it_mostly_shows(atlas):
    assert "mostly shows where the rows are" in " ".join(drawn(atlas, up=None)["result"]["notes"])
    share = drawn(atlas, up="died")["result"]
    assert "mostly shows" not in " ".join(share["notes"])


def test_the_outlines_keep_area_neighbours_holes_and_parts(atlas):
    made = drawn(atlas, "code")["result"]["outlines"]
    rings = dict(zip(made["names"], made["rings"], strict=True))
    assert len(rings["02"]) == 2 and len(rings["05"]) == 2  # Oslo's hole, Agder's two parts

    def area(ring):
        x, y = np.array(ring[::2]), np.array(ring[1::2])
        return abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))) / 2

    # A square degree further north is smaller, by the sines of its ends.
    south, north = np.sin(np.radians([58, 59])), np.sin(np.radians([60.4, 61.4]))
    ratio = area(rings["09"][0]) / area(rings["01"][0])
    assert ratio == pytest.approx(np.diff(north)[0] / np.diff(south)[0], abs=0.003)


def test_a_country_on_both_sides_of_the_date_line_stays_in_one_piece(tmp_path):
    p = lc.create(tmp_path / "fiji", task="analysis")
    parts = [("west", square(177, -18)), ("east", square(-180, -18))]
    places = [
        {"type": "Feature", "properties": {"name": n}, "geometry": {"type": "Polygon", "coordinates": [r]}}
        for n, r in parts
    ]
    file = tmp_path / "fiji.json"
    file.write_text(json.dumps({"type": "FeatureCollection", "features": places}))
    p.add_borders(file)
    pl.DataFrame({"isle": ["west", "east"], "rain": [1.0, 2.0]}).write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    made = p.chart("t", "isle", "rain", kind="map")["result"]["outlines"]
    left = {n: min(r[0][::2]) for n, r in zip(made["names"], made["rings"], strict=True)}
    assert left["west"] == 0 and left["east"] == pytest.approx(made["wide"] * 3 / 4, rel=0.01)


@pytest.mark.parametrize(
    ("held", "words"),
    [
        ("not json", "is not a GeoJSON file"),
        ('{"type": "Topology"}', "is TopoJSON"),
        ('{"type": "FeatureCollection", "features": []}', "has no areas"),
        ('{"type": "Point", "coordinates": [1, 2]}', "no places with names"),
        (
            '{"type":"Feature","properties":{"name":"a"},"geometry":{"type":"Polygon","coordinates":[[[0,"x"],[1,1],[1,0],[0,0]]]}}',
            "cannot be read",
        ),
        (
            '{"type":"Feature","properties":null,"geometry":{"type":"Polygon","coordinates":[[[0,0],[1,1],[1,0],[0,0]]]}}',
            "have no names",
        ),
    ],
)
def test_a_file_that_is_no_borders_says_why(atlas, tmp_path, held, words):
    (tmp_path / "x.geojson").write_text(held)
    with pytest.raises(PipelineError, match=words):
        atlas.add_borders(tmp_path / "x.geojson")
    assert [b["name"] for b in atlas.borders()] == ["counties"]


def test_borders_stay_in_the_project_until_they_are_deleted(atlas, tmp_path):
    (one,) = atlas.borders()
    assert one["places"] == 9 and one["file"] == "counties.geojson" and one["names"] == ["name", "code"]
    (tmp_path / "counties.geojson").unlink()  # the project has its own copy
    assert drawn(atlas)["result"]["places"]
    atlas.remove_borders("counties")
    assert not atlas.borders() and not list((atlas.store.path / "borders").iterdir())
    with pytest.raises(PipelineError, match="needs a file with borders"):
        drawn(atlas)
    with pytest.raises(PipelineError, match="No borders named 'counties'"):
        atlas.remove_borders("counties")


def test_a_file_that_is_too_large_is_refused_before_it_is_read(atlas, tmp_path):
    with (tmp_path / "large.geojson").open("wb") as f:
        f.truncate(20 * 1024 * 1024 + 1)
    with pytest.raises(PipelineError, match="simpler outlines") as told:
        atlas.add_borders(tmp_path / "large.geojson")
    assert told.value.code == "too_large"


# ---- notes on charts


def test_notes_are_kept_with_the_chart_and_say_when_their_place_is_gone(atlas):
    notes = [{"text": " New  ward ", "mark": "Oslo"}, {"text": "Closed", "mark": "Berlin"}]
    made = drawn(atlas, notes=notes)
    assert made["settings"]["notes"] == [
        {"text": "New ward", "mark": "Oslo"},
        {"text": "Closed", "mark": "Berlin"},
    ]
    assert "The note “Closed” stands at Berlin, which is not in this chart." in " ".join(
        made["result"]["notes"]
    )
    line = atlas.chart(
        "patients", "day:month", notes=[{"text": "a", "x": "2024-03-15"}, {"text": "b", "x": "2031-01"}]
    )
    said = " ".join(line["result"]["notes"])
    assert "“b” stands at 2031-01" in said and "“a”" not in said


@pytest.mark.parametrize(
    ("note", "words"),
    [
        ({"text": "", "x": 1}, "1 to 200"),
        ({"text": "a"}, "needs a place"),
        ({"text": "a", "x": 1, "mark": "b"}, "needs a place"),
        ({"text": "a", "x": 5, "x_to": 3}, "must end after it starts"),
        ({"text": "a", "x": 5, "x_to": "b"}, "of the same kind"),
        ({"text": "a", "x": "2024-03-15", "x_to": "2024-03-01"}, "must end after it starts"),
        ({"text": "a", "x": float("nan")}, "must be a number"),
        ({"text": "a", "x": 1, "colour": "red"}, "no 'colour'"),
    ],
)
def test_a_note_without_a_sound_place_is_refused(atlas, note, words):
    with pytest.raises(PipelineError, match=words):
        drawn(atlas, notes=[note])


def test_the_command_reads_borders_and_notes(atlas, capsys):
    from lowcodeml.cli import main

    folder = ["--project", str(atlas.store.path)]
    main(["borders", *folder])
    assert "counties" in capsys.readouterr().out
    main(
        [
            "chart",
            "patients",
            "--across",
            "county",
            "--up",
            "stay",
            "--kind",
            "map",
            "--borders",
            "counties",
            "--note",
            "mark=Oslo: New ward",
            *folder,
        ]
    )
    out = capsys.readouterr().out
    assert "Nordland" in out and "not on the map: Rogalnd" in out


def named(tmp_path, names, **more):
    """A project with a file of squares in a row, one for each name."""
    squares = [
        {
            "type": "Feature",
            "properties": {"name": name, "code": f"{i:03}"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[i, 0], [i + 1, 0], [i + 1, 1], [i, 1], [i, 0]]],
            },
        }
        for i, name in enumerate(names)
    ]
    file = tmp_path / "squares.geojson"
    file.write_text(json.dumps({"type": "FeatureCollection", "features": squares}), encoding="utf-8")
    p = lc.create(tmp_path / "squares", task="analysis")
    p.add_borders(file)
    rows = {"place": more.get("rows", names), "figure": [float(i) for i in range(len(names))]}
    pl.DataFrame(rows).write_parquet(tmp_path / "rows.parquet")
    p.add(tmp_path / "rows.parquet", "rows")
    return p


@pytest.mark.parametrize(
    "names",
    [["की", "कि", "कु"], ["C", "C+", "C#"], ["Vara", "Vára", "Bo"], ["กา", "กิ", "กุ"], ["บ้าน", "บาน", "x"]],
)
def test_names_that_only_look_alike_stay_apart(tmp_path, names):
    r = named(tmp_path, names).chart("rows", "place", "figure", kind="map", summary="mean")["result"]
    assert {one["name"]: (one["value"], one["at"]) for one in r["places"]} == {
        name: (float(i), [i]) for i, name in enumerate(names)
    }


def test_accents_and_points_still_do_not_matter(tmp_path):
    p = named(tmp_path, ["Zürich", "St. Gallen", "Łódź"], rows=["ZURICH", "st gallen", "Lodz"])
    r = p.chart("rows", "place", "figure", kind="map", summary="mean")["result"]
    assert sorted(one["at"][0] for one in r["places"]) == [0, 1, 2] and not r["without"]


def test_areas_with_one_name_are_said(tmp_path):
    p = named(tmp_path, ["Washington", "Adams", "Washington"], rows=["Washington", "Adams", "Adams"])
    r = p.chart("rows", "place", "figure", kind="map", summary="mean")["result"]
    (said,) = [n for n in r["notes"] if "more than one area" in n]
    assert "Washington (2)" in said and "Adams" not in said


@pytest.mark.parametrize(
    "broken",
    [
        {"properties": ["a"]},
        {"properties": "a"},
        {"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [int("9" * 400), 1], [0, 0]]]}},
        {"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1e300, 0], [1, 1], [0, 0]]]}},
        {"geometry": {"type": "Polygon", "coordinates": 5}},
    ],
)
def test_a_broken_place_is_said_in_words(tmp_path, broken):
    good = {
        "type": "Feature",
        "properties": {"name": "A"},
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
    }
    file = tmp_path / "broken.geojson"
    file.write_text(json.dumps({"type": "FeatureCollection", "features": [good, good | broken]}))
    p = lc.create(tmp_path / "broken", task="analysis")
    with pytest.raises(PipelineError, match="cannot be read"):
        p.add_borders(file)
    assert not p.borders() and not list((tmp_path / "broken" / "borders").glob("*"))


def test_half_a_character_in_a_name_does_no_harm(tmp_path):
    file = tmp_path / "half.geojson"
    ring = [[0, 0], [1, 0], [1, 1], [0, 0]]
    places = [
        {
            "type": "Feature",
            "properties": {"name": n},
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        }
        for n in ("A\ud800", "B")
    ]
    file.write_text(json.dumps({"type": "FeatureCollection", "features": places}))
    p = lc.create(tmp_path / "half", task="analysis")
    assert p.add_borders(file)["places"] == 2


def test_zero_is_on_the_side_above_it(tmp_path):
    p = named(tmp_path, ["a", "b", "c", "d", "e", "f"])
    pl.DataFrame({"place": list("abcdef"), "figure": [-10.0, -1.0, 0.0, 0.1, 5.0, 100.0]}).write_parquet(
        tmp_path / "zero.parquet"
    )
    p.add(tmp_path / "zero.parquet", "zero")
    for classes in ("places", "width"):
        r = p.chart("zero", "place", "figure", kind="map", summary="mean", options={"classes": classes})[
            "result"
        ]
        zero = r["limits"].index(0) + 1
        assert {one["name"] for one in r["places"] if one["step"] < zero} == {"a", "b"}


def test_without_a_choice_the_borders_that_fit_best_are_taken(atlas, tmp_path):
    other = ["Alba", "Oslo", "Cres", "Dol", "Eton", "Fano", "Gozo", "Hven", "Ios"]
    atlas.add_borders(borders_file(tmp_path, "others.geojson", other), "others")
    assert drawn(atlas)["result"]["borders"] == "counties"
    pl.DataFrame({"isle": other * 2, "n": range(18)}).write_parquet(tmp_path / "isles.parquet")
    atlas.add(tmp_path / "isles.parquet", "isles")
    r = atlas.chart("isles", "isle", "n", kind="map", summary="mean")["result"]
    assert r["borders"] == "others" and len(r["places"]) == 9


def test_places_that_share_the_highest_figure_are_said(atlas, tmp_path):
    frame = pl.DataFrame({"county": COUNTIES[:5], "n": [7, 7, 7, 1, 2]})
    frame.write_parquet(tmp_path / "even.parquet")
    atlas.add(tmp_path / "even.parquet", "even")
    said = atlas.chart("even", "county", "n", kind="map", summary="mean")["result"]["sentence"]
    assert "and 2 other places" in said and "highest in" in said


def test_a_place_with_blanks_only_has_no_total(atlas, tmp_path):
    frame = pl.DataFrame({"county": COUNTIES[:4], "n": [None, 3, 4, 5]})
    frame.write_parquet(tmp_path / "gap.parquet")
    atlas.add(tmp_path / "gap.parquet", "gap")
    r = atlas.chart("gap", "county", "n", kind="map", summary="sum")["result"]
    assert {one["value"] for one in r["places"]} == {3, 4, 5}
