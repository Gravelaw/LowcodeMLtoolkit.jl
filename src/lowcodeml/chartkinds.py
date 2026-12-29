"""The kinds of chart that can be drawn, what each needs, and the names other programs give them.

A chart of a kind that is not drawn yet has a substitute. When a kind is built, its line moves from `LATER` to `KINDS`.
"""

from __future__ import annotations

import re
from typing import NamedTuple

NUMBER, LABEL, DATE = "number", "label", "date"


class Kind(NamedTuple):
    title: str  # the name that most people know, which is all a list shows
    says: str  # what is drawn, the first line of its explanation
    question: str
    needs: str  # in words, for somebody whose columns do not fit
    group: str  # the heading it stands under when all kinds are listed
    also: str  # other names, for people
    names: str  # the names in other programs, for the search


KINDS: dict[str, Kind] = {
    # Compare amounts
    "bars": Kind(
        "Bar chart", "One bar for each group, as long as its amount.",
        "How large is each group?", "a label", "Compare amounts",
        "column chart, countplot", "bar barplot countplot column mark_bar px.bar",
    ),
    "beside": Kind(
        "Grouped bar chart", "Bars of a second label beside each other.",
        "How do two labels go together?", "two labels", "Compare amounts",
        "clustered bars", "grouped bars clustered bars barmode=group dodge hue xOffset",
    ),
    "lollipop": Kind(
        "Lollipop chart", "A dot on a thin line, calmer than bars for many groups.",
        "How large is each of many groups?", "a label", "Compare amounts",
        "stem plot", "lollipop dot plot stem",
    ),
    "gaps": Kind(
        "Dumbbell chart", "Two dots for each group and the distance between them.",
        "How far apart are two values?", "a label, and a second label or two numbers", "Compare amounts",
        "connected dot plot", "dumbbell ranged dot plot connected dot plot",
    ),
    "averages": Kind(
        "Error bar chart", "The average of each group, with the range it most likely lies in.",
        "How sure is each average?", "a number, and a label or a date", "Compare amounts",
        "point plot, confidence interval", "pointplot errorbar error bars error band confidence interval mark_errorbar mark_errorband error_y ci forest",
    ),
    "lean": Kind(
        "Likert chart", "Answers on a scale, laid out left and right of the middle one.",
        "How do answers lean?", "a label, and answers on a scale", "Compare amounts",
        "diverging bars", "likert diverging bars",
    ),
    # Parts of a whole
    "pie": Kind(
        "Pie chart", "A circle cut into shares. Best with up to five. Small differences are easier to see in a bar chart.",
        "Is it about half, or a quarter?", "a label, and rows or a total", "Parts of a whole",
        "circle chart", "pie px.pie mark_arc",
    ),
    "donut": Kind(
        "Doughnut chart", "A pie chart with the total in the middle. Best with up to five shares.",
        "Is it about half, or a quarter?", "a label, and rows or a total", "Parts of a whole",
        "ring chart", "donut doughnut ring hole wedgeprops",
    ),
    "stacked": Kind(
        "Stacked bar chart", "Each bar is built from its parts.",
        "What makes up each group?", "two labels, and rows or a total", "Parts of a whole",
        "", "barmode=stack barmode=relative stack stacked bar",
    ),
    "share": Kind(
        "100% stacked bar chart", "All bars are equally long, so shares can be compared.",
        "Which share has each part?", "two labels, and rows or a total", "Parts of a whole",
        "normalized bars", "barnorm=percent normalize 100% stacked percent bar proportion",
    ),
    "treemap": Kind(
        "Treemap", "Boxes as large as their amount.",
        "Which parts are large?", "a label, and rows or a total", "Parts of a whole",
        "", "treemap px.treemap",
    ),
    # Spread of the values
    "histogram": Kind(
        "Histogram", "Counts how many rows fall into each range of values.",
        "Which values are common?", "a number", "Spread of the values",
        "distribution plot", "hist histplot displot distribution px.histogram bin",
    ),
    "curve": Kind(
        "Density plot", "A histogram drawn as a smooth line.",
        "What shape do the values have?", "a number", "Spread of the values",
        "KDE plot", "kde kdeplot rug rugplot distplot create_distplot transform_density density",
    ),
    "cumulative": Kind(
        "ECDF plot", "Rises from 0 to 100% as the values grow.",
        "Which share lies below a value?", "a number", "Spread of the values",
        "cumulative distribution", "ecdf ecdfplot px.ecdf cumulative",
    ),
    "box": Kind(
        "Box plot", "The box holds the middle half of the rows, the line is the median.",
        "Where do most values lie?", "a number", "Spread of the values",
        "box and whisker", "box boxplot catplot mark_boxplot px.box whisker",
    ),
    "steps": Kind(
        "Boxen plot", "A box plot with more steps, for large groups.",
        "How do large groups spread?", "a number", "Spread of the values",
        "letter-value plot", "boxenplot boxen letter value plot",
    ),
    "violin": Kind(
        "Violin plot", "Wide where many rows are, narrow where few are.",
        "What shape does each group have?", "a number, and a label for the groups", "Spread of the values",
        "", "violin violinplot px.violin catplot",
    ),
    "ridges": Kind(
        "Ridgeline plot", "One curve for each group, one above the other.",
        "How do the shapes of many groups differ?", "a number, and a label for the groups", "Spread of the values",
        "joy plot", "ridgeline ridgeplot joyplot kdeplot",
    ),
    "strip": Kind(
        "Strip plot", "Every row is a dot in the strip of its group.",
        "Where is every row?", "a number, and a label for the groups", "Spread of the values",
        "jitter plot", "strip stripplot px.strip jitter mark_tick",
    ),
    "swarm": Kind(
        "Swarm plot", "Every row is a dot, and no two dots overlap.",
        "Where is every row, and where are many?", "a number, and a label for the groups", "Spread of the values",
        "beeswarm", "swarm swarmplot beeswarm",
    ),
    # Two or three numbers
    "scatter": Kind(
        "Scatter plot", "One dot for each row.",
        "Do two numbers go together?", "two numbers", "Two or three numbers",
        "", "scatter scatterplot relplot dots mark_point mark_circle px.scatter",
    ),
    "trend": Kind(
        "Regression plot", "A scatter plot with the straight line that fits best.",
        "Which direction does it take?", "two numbers", "Two or three numbers",
        "trend line, regplot", "regplot lmplot trendline trendline=ols transform_regression regression line",
    ),
    "smooth": Kind(
        "LOWESS plot", "A scatter plot with a line that may bend.",
        "Does the direction change?", "two numbers", "Two or three numbers",
        "smoothed scatter plot", "lowess loess trendline=lowess transform_loess smooth",
    ),
    "distance": Kind(
        "Residual plot", "How far each row lies from the straight line.",
        "What does a straight line miss?", "two numbers", "Two or three numbers",
        "", "residplot residuals residual plot distance from the line",
    ),
    "density": Kind(
        "2D histogram", "Squares, stronger in colour where more rows are.",
        "Where do most rows lie?", "two numbers", "Two or three numbers",
        "density heatmap", "density_heatmap 2d histogram histogram2d hist2d px.density_heatmap mark_rect",
    ),
    "hexagons": Kind(
        "Hexbin plot", "Hexagons, stronger in colour where more rows are.",
        "Where do most rows lie?", "two numbers", "Two or three numbers",
        "", "hexbin hexbin_mapbox create_hexbin",
    ),
    "contours": Kind(
        "Contour plot", "Lines like on a hiking map: the inner ones hold the most rows.",
        "Where are the hills?", "two numbers", "Two or three numbers",
        "2D density plot", "contour density_contour px.density_contour contourf kdeplot",
    ),
    "bubbles": Kind(
        "Bubble chart", "A scatter plot where a third number sets the size.",
        "Do three numbers go together?", "three numbers", "Two or three numbers",
        "", "bubble size scatter with size",
    ),
    # Places
    "map": Kind(
        "Choropleth map", "Countries, regions or districts, coloured by a figure.",
        "Where is it high, and where is it low?", "a label with places, and a file with their borders", "Places",
        "filled map, heat map of places", "map choropleth px.choropleth geoshape mark_geoshape geoplot scatter_geo",
    ),
    # Over time
    "line": Kind(
        "Line chart", "A line from one moment to the next.",
        "How does it change?", "a date or steps such as visits", "Over time",
        "time series", "line lineplot time series timeline mark_line px.line trend",
    ),
    "area": Kind(
        "Area chart", "A line chart with the parts stacked and filled.",
        "What makes up the total over time?", "a date, and rows or a total", "Over time",
        "", "area px.area mark_area stackplot stackgroup",
    ),
    "slope": Kind(
        "Slope chart", "One line for each group, from the first moment to the last.",
        "Who rose and who fell?", "a date and a label", "Over time",
        "slopegraph", "slope slopegraph pointplot",
    ),
    "calendar": Kind(
        "Calendar heatmap", "One square for each day, stronger in colour for more.",
        "Which days stand out?", "a date", "Over time",
        "", "calendar weather heatmap calmap",
    ),
    # Many columns or labels at once
    "heatmap": Kind(
        "Heatmap", "A grid of two labels, stronger in colour for more.",
        "Which pair stands out?", "two labels", "Many columns or labels at once",
        "cross table", "heatmap imshow px.imshow cross table crosstab matrix",
    ),
    "together": Kind(
        "Correlation clustermap", "Columns that move together stand beside each other.",
        "Which columns are alike?", "several columns", "Many columns or labels at once",
        "correlation matrix, dendrogram", "clustermap correlation matrix corr dendrogram create_dendrogram",
    ),
    "groups": Kind(
        "Group clustermap", "Groups compared on many columns, with similar groups beside each other.",
        "Which groups are alike?", "a label and several columns", "Many columns or labels at once",
        "clustermap", "clustermap groups z-score standard_scale",
    ),
    "matrix": Kind(
        "Scatter matrix", "A small scatter plot for every pair of numbers.",
        "Which pairs are worth a look?", "three to five numbers", "Many columns or labels at once",
        "pair plot, SPLOM", "scatter matrix pairplot pairgrid splom scatter_matrix px.scatter_matrix",
    ),
}  # fmt: skip

# Kinds that come later: what to use until then.
LATER: dict[str, tuple[str, str]] = {
    "Waterfall": ("waterfall", "bars"),
    "Funnel": ("funnel px.funnel", "bars"),
    "Pyramid": ("pyramid population pyramid", "beside"),
    "Bullet": ("bullet indicator bullet", "bars"),
    "Quantile plot": ("qq q-q probplot quantile plot", "histogram"),
    "Joint plot": ("jointplot jointgrid marginal_x marginal_y", "density"),
    "Parallel coordinates": ("parallel_coordinates px.parallel_coordinates andrews curves", "groups"),
    "Flows": ("sankey parallel_categories alluvial px.parallel_categories", "heatmap"),
    "Volcano": ("volcano manhattan", "scatter"),
    "Steps, bump or horizon": ("step bump bumpchart horizon line_shape", "line"),
    "Candlestick": ("candlestick ohlc", "line"),
    "Gantt": ("gantt px.timeline create_gantt", "bars"),
    "Mosaic": ("mosaic marimekko mekko", "share"),
}

# Kinds that are left out for good: why, and what shows the same better.
LEFT_OUT: dict[str, tuple[str, str, str]] = {
    "3D chart": ("3d scatter_3d surface mesh3d line_3d isosurface volume cone", "the front hides the back", "density"),
    "Animation": ("animation animation_frame", "frames cannot be compared or printed", "line"),
    "Radar or polar": (
        "radar polar spider wind rose windrose line_polar bar_polar", "the order of the axes makes the shape", "groups"
    ),
    "Two vertical axes": ("secondary_y twinx dual axis two axes", "the scales create the pattern", "line"),
    "Sunburst or icicle": ("sunburst icicle px.sunburst px.icicle", "its rings cannot be compared", "treemap"),
    "Gauge": ("gauge indicator speedometer", "it takes much room for one number", "bars"),
    "Funnel area": ("funnel_area px.funnel_area", "its areas are hard to compare", "bars"),
    "Street map": ("mapbox tiles scatter_map scatter_mapbox density_map density_mapbox", "its pictures come from a network", "map"),
    "Streamgraph": ("streamgraph stream graph", "it has no base line", "line"),
    "Ternary and physics": ("ternary smith carpet quiver streamline", "it is made for physics", "scatter"),
    "Network graph": ("network graph node link force directed", "it cannot be read when it is large", "together"),
}  # fmt: skip


# What is no kind of its own but a setting of the others: where to find it.
SETTINGS: dict[str, tuple[str, str, str]] = {
    "Small multiples": (
        "facet facetgrid facet_row facet_col small multiples trellis row column", "bars",
        "Choose a column under “A chart for each”. It works with most kinds.",
    ),
}  # fmt: skip


_NO_NAME = {"plot", "chart", "graph", "diagram"}  # words that many names have and that tell no kind


def _plain(text: str) -> str:
    text = re.sub(r"^(px|sns|alt|go|ff|plt|plotly|seaborn|altair)\.", "", text.strip().lower())
    return re.sub(r"^mark_", "", text).replace("_", "").replace("-", "").replace(" ", "")


def _words(text: str) -> list[str]:
    """The words that tell something, each in the singular and without "plot" or "chart" at its end."""
    out = []
    for word in map(_plain, text.split()):
        one = re.sub(r"(?<=x)es$|(?<=[^suxi])s$", "", word) if len(word) > 3 else word
        one = re.sub(r"(?<=..)(plot|chart|graph|diagram)$", "", one)
        if one and one not in _NO_NAME:
            out.append(one)
    return out


def _fit(text: str, title: str, names: str, also: str = "") -> float:
    """How well a name fits: 6 it is the title, 5 a name as it is written, 3 or 4 but for a plural or "graph" in place
    of "chart", 2 every word begins one of the names, 1 to 2 some of them do, 0 not at all."""
    asked, words = _plain(text), _words(text)
    key, own = "".join(words), [*_words(title), *_words(also), *_words(names)]
    others = [a for a in also.split(",") if a]
    written = [_plain(w) for w in [title, names, *others, *names.split()]]
    if asked == _plain(title) or (key and key == "".join(_words(title))):
        return 6
    if asked in written and asked not in _NO_NAME:
        return 5
    if key and key in ("".join(_words(a)) for a in others):
        return 4
    if key and key in own:
        return 3
    if key and (any(w.startswith(key) for w in own) or all(any(o.startswith(w) for o in own) for w in words)):
        return 2
    if held := sum(len(w) > 2 and any(o.startswith(w) for o in own) for w in words):
        return 1 + held / len(words) / 2
    within = any(asked in w for w in written) or any(len(w) > 3 and w in key for w in own)
    return int(len(asked) > 2 and within)


def chart_kinds() -> dict:
    """Every kind of chart with its explanation, under the headings of the list."""
    about = ("title", "says", "question", "needs", "group", "also")
    return {
        "kinds": [{"kind": key} | {name: getattr(k, name) for name in about} for key, k in KINDS.items()],
        "groups": list(dict.fromkeys(k.group for k in KINDS.values())),
    }


def find_kind(text: str) -> list[dict]:
    """The kinds of chart that go by this name here, in Plotly, in Seaborn or in Altair, the best first. For a kind
    that is not drawn, `drawn` is false, `kind` is the substitute and `why` says so. `drawn` is none for a
    setting, which works with most kinds. `whole` says whether every word was found, and not only some."""
    if not _plain(text):
        return []
    found = [
        (
            _fit(text, k.title, f"{key} {k.names}", k.also),
            1,
            {"kind": key, "title": k.title, "why": f"Needs {k.needs}.", "drawn": True},
        )
        for key, k in KINDS.items()
    ]
    for title, (names, instead) in LATER.items():
        why = f"Not drawn yet. Until then: {KINDS[instead].title}."
        found.append(
            (_fit(text, title, names), 0, {"kind": instead, "title": title, "why": why, "drawn": False})
        )
    for title, (names, reason, instead) in LEFT_OUT.items():
        why = f"Left out, because {reason}. Instead: {KINDS[instead].title}."
        found.append(
            (_fit(text, title, names), 0, {"kind": instead, "title": title, "why": why, "drawn": False})
        )
    for title, (names, kind, why) in SETTINGS.items():
        found.append((_fit(text, title, names), 0, {"kind": kind, "title": title, "why": why, "drawn": None}))
    best = sorted((f for f in found if f[0]), key=lambda f: (-f[0], -f[1]))
    exact = [f for f in best if f[0] >= 3]
    return [one | {"exact": bool(exact), "whole": fits >= 2} for fits, _, one in (exact or best)[:6]]


def fitting(across: str | None, up: str | None, colour: str | None, summary: str | None) -> list[str]:
    """The kinds that these columns can be drawn as. Each argument is what a column holds: number, label or date."""
    adds_up = up is None or summary == "sum"
    if across == DATE and colour:
        return ["line", *(["area"] if adds_up else []), "slope"]
    if across == DATE:
        return ["line", "bars", *(["averages"] if up else []), *(["area"] if adds_up else []), "calendar"]
    if across == LABEL and colour:
        whole = ["stacked", "share", "lean", "treemap"] if adds_up else []
        return ["beside", *whole, "gaps", "heatmap"]
    if across == LABEL:
        return [
            "bars",
            *(["box", "steps", "violin", "ridges", "strip", "swarm", "averages"] if up == NUMBER else []),
            *(["gaps"] if up else []),
            "lollipop",
            *(["treemap", "pie", "donut"] if adds_up else []),
        ]
    if across == NUMBER and up:
        alone = ["trend", "smooth", "distance", "density", "hexagons", "contours"]
        return ["scatter", *(alone if not colour else []), "bubbles"]
    if across == NUMBER:
        return [
            "histogram",
            "curve",
            "cumulative",
            *(["box", "steps", "strip", "swarm", "bars"] if not colour else []),
        ]
    return []
