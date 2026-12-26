"""One measure of how columns go together, and lists of links that stay empty when nothing is there."""

import numpy as np
import pytest
import scipy.stats as st

from lowcodeml import links


def labels(x, shares):
    """Normal values cut into labels with these shares."""
    return np.minimum(np.searchsorted(np.cumsum(shares), st.norm.cdf(x)), len(shares) - 1)


def person_plus_row(rng, people, person=0.5):
    """A value that rows of one person share in part."""
    own = rng.normal(size=people.max() + 1)[people]
    return np.sqrt(person) * own + np.sqrt(1 - person) * rng.normal(size=len(people))


def unrelated(rng, n, p, draw=None):
    """Columns of many shapes that have nothing to do with each other: normal, long tails, counts, many zeros, dates,
    and labels of even and very uneven sizes."""
    columns, numbers = [], []
    for j in range(p):
        x = draw(j) if draw else rng.normal(size=n)
        shape = j % 12
        if shape < 4:
            c = x
        elif shape == 4:
            c = np.exp(x)
        elif shape == 5:
            c = np.round(np.exp(x))
        elif shape == 6:
            c = np.maximum(x - 1, 0)
        elif shape == 7:
            c = np.floor(1000 * st.norm.cdf(x))
        else:
            sizes = [[0.5, 0.5], [0.95, 0.05], [0.4, 0.3, 0.2, 0.1], rng.dirichlet(np.ones(9))][shape - 8]
            c = labels(x, np.asarray(sizes))
        columns.append(np.asarray(c, dtype=float if shape < 8 else int))
        numbers.append(shape < 8)
    return columns, numbers


def stands_out(table):
    found = links.between(table)
    return found, links.listed(found.strength, found.p, found.counts)


def test_links_of_two_columns_match_scipy_and_each_other():
    rng = np.random.default_rng(0)
    n = 1500
    a = rng.normal(size=n)
    columns = [
        a,
        0.5 * a + rng.normal(size=n),
        a**2 + 0.3 * rng.normal(size=n),
        labels(a, np.full(4, 0.25)),
        labels(-a + rng.normal(size=n), np.array([0.6, 0.3, 0.1])),
    ]
    table = links.Table(columns, [True, True, True, False, False])
    line, curve, groups = links.measure(table, 0, 1), links.measure(table, 0, 2), links.measure(table, 0, 3)
    assert line.strength == pytest.approx(st.spearmanr(columns[0], columns[1]).statistic)
    assert line.form == "line" and curve.form == "curve" and curve.strength > 0.85
    # The groups explain what an analysis of variance of the ranks says.
    ranked = links.ranks(a)
    f = st.f_oneway(*(ranked[columns[3] == k] for k in range(4)))
    assert groups.p == pytest.approx(f.pvalue, abs=1e-12) and 0.9 < groups.strength < 1

    # All pairs at once give the same numbers, also with people who have several rows.
    for people in (None, np.arange(n) // 5):
        table.people = people
        found = links.between(table)
        assert len(found.p) == 10 and not found.too_few
        for i, j, s, p, counts in zip(
            found.first, found.second, found.strength, found.p, found.counts, strict=True
        ):
            one = links.measure(table, i, j)
            assert abs(one.strength) == pytest.approx(abs(s), abs=1e-5)
            assert one.counts == pytest.approx(counts) and one.p == pytest.approx(p, abs=1e-5)


def test_labels_cut_from_numbers_have_nearly_their_strength():
    rng = np.random.default_rng(1)
    x = rng.normal(size=100_000)
    y = 0.8 * x + 0.6 * rng.normal(size=100_000)
    eight = np.full(8, 1 / 8)
    table = links.Table([x, y, labels(x, eight), labels(y, eight)], [True, True, False, False])
    whole, cut = links.measure(table, 0, 1).strength, links.measure(table, 2, 3).strength
    assert whole == pytest.approx(0.78, abs=0.01) and cut == pytest.approx(whole, abs=0.02)


def test_blanks_are_left_out_of_each_pair():
    rng = np.random.default_rng(2)
    n = 3000
    a = rng.normal(size=n)
    b, c = 0.6 * a + rng.normal(size=n), labels(a + rng.normal(size=n), np.full(3, 1 / 3))
    a[rng.random(n) < 0.3], b[rng.random(n) < 0.4], c[rng.random(n) < 0.2] = np.nan, np.nan, -1
    table = links.Table([a, b, c], [True, True, False])
    found = links.between(table)
    for i, j, s, counts in zip(found.first, found.second, found.strength, found.counts, strict=True):
        one = links.measure(table, i, j)
        assert one.rows == counts < 0.75 * n and abs(one.strength) == pytest.approx(abs(s), abs=0.01)


@pytest.mark.parametrize("who", ["rows", "people", "unequal people"])
def test_noise_gives_an_empty_list(who):
    """At most one table in ten may show a link that is not there. A table has 1,770 to 7,140 pairs."""
    false = 0
    for seed in range(60):
        rng = np.random.default_rng(seed)
        if who == "rows":
            columns, numbers = unrelated(rng, 300, 120)
            table = links.Table(columns, numbers)
        else:
            held = np.full(150, 20)
            if who == "unequal people":
                held[0] = 1500  # a third of all rows
            people = np.repeat(np.arange(150), held)
            draw = lambda j: person_plus_row(rng, people, 1.0 if j % 2 else 0.5)  # noqa: B023, E731
            columns, numbers = unrelated(rng, len(people), 60, draw)
            rows, most = links.rows_per_person(people)
            assert (most is None) == (who == "people")
            table = links.Table([c[rows] for c in columns], numbers, people[rows])
        false += stands_out(table)[1].kept.any()
    assert false <= 6


def test_rows_in_time_order_give_an_empty_list():
    false = 0
    for seed in range(60):
        rng = np.random.default_rng(seed)
        steps = rng.normal(size=(1500, 48))
        series = np.empty_like(steps)
        for t in range(len(steps)):  # each keeps 90% from row to row
            series[t] = steps[t] + (0.9 * series[t - 1] if t else 0)
        series = series[500:] / series.std()
        columns, numbers = unrelated(rng, 1000, 48, lambda j: series[:, j])  # noqa: B023
        false += stands_out(links.Table(columns, numbers, in_order=True))[1].kept.any()
    assert false <= 6


def planted(rng, n):
    """Eleven real links of 0.19 to 0.64 behind 200 columns of noise: lines, two curves, labels, and one that falls."""
    columns, numbers = unrelated(rng, n, 200)

    def beside(r, x):
        return r * x + np.sqrt(1 - r * r) * rng.normal(size=n)

    four, three = np.full(4, 0.25), np.full(3, 1 / 3)
    for r in (0.2, 0.3, 0.4, 0.6, -0.5):
        x = rng.normal(size=n)
        columns += [x, np.exp(beside(r, x))]
        numbers += [True, True]
    for r in (0.4, 0.8):
        x = rng.normal(size=n)
        columns += [x, beside(r, (x * x - 1) / np.sqrt(2))]
        numbers += [True, True]
    for r in (0.3, 0.5):
        x = rng.normal(size=n)
        columns += [labels(x, four), beside(r, x)]
        numbers += [False, True]
    for r in (0.4, 0.6):
        x = rng.normal(size=n)
        columns += [labels(x, four), labels(beside(r, x), three)]
        numbers += [False, False]
    return links.Table(columns, numbers), {(200 + 2 * k, 201 + 2 * k) for k in range(11)}


def test_planted_links_are_found_with_their_sign():
    seen, wrong = [], 0
    for seed in range(10):
        table, real = planted(np.random.default_rng(seed), 1000)
        found, shown = stands_out(table)
        pairs = {
            tuple(sorted(p)): s
            for *p, s in zip(
                found.first[shown.kept], found.second[shown.kept], found.strength[shown.kept], strict=True
            )
        }
        seen.append(len(real & set(pairs)))
        wrong += len(set(pairs) - real)
        assert pairs[208, 209] < -0.3
        assert 0.15 < shown.smallest < 0.35
    assert np.mean(seen) >= 8 and wrong <= 2


@pytest.mark.parametrize("shares", [[0.5, 0.5], [0.97, 0.03], [0.6, 0.3, 0.1]])
def test_noise_does_not_go_with_a_target(shares):
    false = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        columns, numbers = unrelated(rng, 1000, 12)
        outcome = labels(rng.normal(size=1000), np.array(shares))
        found = [k for k in links.with_outcomes(links.Table(columns, numbers), outcome) if k.counts]
        assert len(found) >= 10
        shown = links.listed(*(np.array([getattr(k, a) for k in found]) for a in ("strength", "p", "counts")))
        false += shown.kept.any()
    assert false <= 10


def test_what_goes_with_a_rare_yes_does_not_look_weak():
    rng = np.random.default_rng(5)
    n = 20_000
    yes = (rng.random(n) < 0.01).astype(int)
    shifted = rng.normal(size=n) + 1.5 * yes
    # A label with 1% of the rows holds 42% of all yes.
    shop = np.where(rng.random(n) < np.where(yes == 1, 0.42, 0.006), 0, 1 + rng.integers(0, 4, n))
    noise = [rng.normal(size=n) for _ in range(50)]
    found = links.with_outcomes(links.Table([shifted, shop, *noise], [True, False] + [True] * 50), yes)
    shown = links.listed(*(np.array([getattr(k, a) for k in found]) for a in ("strength", "p", "counts")))
    assert shown.kept.tolist() == [True, True] + [False] * 50
    assert found[0].strength == pytest.approx(0.62, abs=0.06) and found[1].strength > 0.4


def test_the_date_of_entry_does_not_go_with_a_time_until_something_happens():
    """Who came late was watched for a short time. That is no link with what happens."""
    false = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        n = 1000
        entry = rng.uniform(0, 5, n)
        until, watched = rng.exponential(8, n), 5 - entry
        time, happened = np.minimum(until, watched), (until <= watched).astype(float)
        table = links.Table([entry, np.floor(entry).astype(int)], [True, False])
        found = links.with_event(table, time, happened)
        shown = links.listed(*(np.array([getattr(k, a) for k in found]) for a in ("strength", "p", "counts")))
        false += shown.kept.any()
    assert false <= 10

    rng = np.random.default_rng(0)
    risk, arm = rng.normal(size=2000), rng.integers(0, 3, 2000)
    until, watched = rng.exponential(np.exp(-0.8 * risk - 1.2 * (arm == 0))), rng.uniform(0, 3, 2000)
    time, happened = np.minimum(until, watched), (until <= watched).astype(float)
    number, label = links.with_event(links.Table([risk, arm], [True, False]), time, happened)
    assert number.strength > 0.2 and label.strength > 0.15 and max(number.p, label.p) < 1e-6
    # Sooner for higher values: the score test of a Cox model says the same.
    assert number.strength > 0


def test_people_are_counted_and_not_rows():
    held = np.full(150, 20)
    held[0] = 1500
    people = np.repeat(np.arange(150), held)
    effective = held.sum() ** 2 / (held**2).sum()
    assert effective < 10
    rows, most = links.rows_per_person(people)
    left = np.bincount(people[rows])
    assert left.max() == most and left.max() / left.sum() <= 0.015
    assert left.sum() ** 2 / (left**2).sum() >= 100
    assert np.array_equal(rows, links.rows_per_person(people)[0])
    assert links.rows_per_person(np.repeat(np.arange(40), 20)) == (None, None)

    # Two columns that are the same for all rows of a person count people.
    rng = np.random.default_rng(1)
    people = np.repeat(np.arange(200), 10)
    a, b = rng.normal(size=200)[people], rng.normal(size=200)[people]
    one = links.measure(links.Table([a, b], [True, True], people), 0, 1)
    assert one.counts == pytest.approx(160, rel=0.02) and one.rows == 2000


def test_words_say_how_sure_a_link_is():
    assert [links.word(True, 0.35), links.word(True, 0.2), links.word(False, 0.5)] == [
        "clear",
        "weak",
        "may be chance",
    ]
    nothing = links.listed(np.zeros(0), np.zeros(0), np.zeros(0))
    assert not nothing.kept.any() and nothing.smallest is None


def test_the_quick_chances_are_those_of_scipy():
    import scipy.stats

    rng = np.random.default_rng(5)
    for _ in range(300):
        (a, b), (c, d) = table = rng.integers(0, rng.choice([5, 60, 3000]), (2, 2))
        ours = links._by_chance(a, a + b, a + c, a + b + c + d)
        assert ours == pytest.approx(scipy.stats.fisher_exact(table)[1], rel=1e-6, abs=1e-12)
    for value, first, second in ((0.3, 2, 40.5), (9.0, 7, 1e5), (400.0, 3, 500.0)):
        assert links._f_beyond(value, first, second) == pytest.approx(scipy.stats.f.sf(value, first, second))
        assert links._chi2_beyond(value, first) == pytest.approx(scipy.stats.chi2.sf(value, first))
        assert links._t_beyond(value, second) == pytest.approx(scipy.stats.t.sf(value, second))
