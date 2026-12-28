"""The kinds of chart that can be drawn, what each needs, and the names other programs give them.

A chart of a kind that is not drawn yet has a substitute. When a kind is built, its line moves from `LATER` to `KINDS`.
"""

from __future__ import annotations

import re
from typing import NamedTuple

NUMBER, LABEL, DATE = "number", "label", "date"


class Kind(NamedTuple):
    title: str
    question: str
    needs: str  # in words, for somebody whose columns do not fit
    names: str  # what others call it


KINDS: dict[str, Kind] = {
    "bars": Kind("Bars", "How large is each group?", "a label", "bar barplot countplot column mark_bar px.bar"),
    "line": Kind("Line", "How does it change?", "a date or steps such as visits", "line lineplot time series timeline mark_line px.line trend"),
    "beside": Kind(
        "Bars beside each other", "How do two labels go together?", "two labels",
        "grouped bars clustered bars barmode=group dodge hue xOffset",
    ),
    "stacked": Kind(
        "Stacked bars", "What makes up each group?", "two labels, and rows or a total",
        "barmode=stack barmode=relative stack stacked bar",
    ),
    "share": Kind(
        "Shares of 100%", "Which share has each part?", "two labels, and rows or a total",
        "barnorm=percent normalize 100% stacked percent bar proportion",
    ),
    "histogram": Kind(
        "Histogram", "Which values are common?", "a number", "hist histplot displot distribution px.histogram bin"
    ),
    "curve": Kind(
        "Density curve", "Which shape have the values?", "a number",
        "kde kdeplot rug rugplot distplot create_distplot transform_density density",
    ),
    "cumulative": Kind(
        "Cumulative curve", "Which share lies below a value?", "a number", "ecdf ecdfplot px.ecdf cumulative"
    ),
    "box": Kind("Box plot", "Where do most values lie?", "a number", "box boxplot catplot mark_boxplot px.box whisker"),
    "steps": Kind(
        "Box with many steps", "How do large groups spread?", "a number", "boxenplot boxen letter value plot"
    ),
    "violin": Kind(
        "Violins", "Which shape has each group?", "a number, and a label for the groups",
        "violin violinplot px.violin catplot",
    ),
    "ridges": Kind(
        "Ridges", "How do the shapes of many groups differ?", "a number, and a label for the groups",
        "ridgeline ridgeplot joyplot kdeplot",
    ),
    "strip": Kind(
        "Rows in strips", "Where is every row?", "a number, and a label for the groups",
        "strip stripplot px.strip jitter mark_tick",
    ),
    "swarm": Kind(
        "Rows side by side", "Where is every row, and where are many?", "a number, and a label for the groups",
        "swarm swarmplot beeswarm",
    ),
    "averages": Kind(
        "Averages with their range", "How sure is each average?", "a number, and a label or a date",
        "pointplot errorbar error bars error band confidence interval mark_errorbar mark_errorband error_y ci",
    ),
    "scatter": Kind(
        "Points", "Do two numbers go together?", "two numbers",
        "scatter scatterplot relplot dots mark_point mark_circle px.scatter",
    ),
    "trend": Kind(
        "Points with a trend line", "Which direction does it take?", "two numbers",
        "regplot lmplot trendline trendline=ols transform_regression regression line",
    ),
    "smooth": Kind(
        "Points with a smooth line", "Does the direction change?", "two numbers",
        "lowess loess trendline=lowess transform_loess smooth",
    ),
    "distance": Kind(
        "Distance from the line", "What does a straight line miss?", "two numbers",
        "residplot residuals residual plot distance from the line",
    ),
    "density": Kind(
        "Density grid", "Where do most rows lie?", "two numbers",
        "density_heatmap 2d histogram histogram2d hist2d px.density_heatmap mark_rect",
    ),
    "hexagons": Kind("Hexagons", "Where do most rows lie?", "two numbers", "hexbin hexbin_mapbox create_hexbin"),
    "contours": Kind(
        "Contour lines", "Where are the hills?", "two numbers",
        "contour density_contour px.density_contour contourf kdeplot",
    ),
    "heatmap": Kind(
        "Heatmap", "Which pair stands out?", "two labels", "heatmap imshow px.imshow cross table crosstab matrix"
    ),
    "together": Kind(
        "Columns that move together", "Which columns are alike?", "several columns",
        "clustermap correlation matrix corr dendrogram create_dendrogram",
    ),
    "area": Kind(
        "Area", "What makes up the total over time?", "a date, and rows or a total",
        "area px.area mark_area stackplot stackgroup",
    ),
    "slope": Kind("Slope", "Who rose and who fell?", "a date and a label", "slope slopegraph pointplot"),
    "gaps": Kind(
        "Two dots with their distance", "How far apart are two values?",
        "a label, and a second label or two numbers", "dumbbell ranged dot plot connected dot plot",
    ),
    "lollipop": Kind(
        "Dots on a line from zero", "How large is each of many groups?", "a label", "lollipop dot plot stem"
    ),
    "lean": Kind(
        "Answers around a middle", "How do answers lean?", "a label, and answers on a scale",
        "likert diverging bars",
    ),
    "bubbles": Kind(
        "Bubbles", "Do three numbers go together?", "three numbers", "bubble size scatter with size"
    ),
    "calendar": Kind("Calendar", "Which days stand out?", "a date", "calendar weather heatmap calmap"),
    "treemap": Kind("Treemap", "Which parts are large?", "a label, and rows or a total", "treemap px.treemap"),
    "map": Kind(
        "Map", "Where is it high, and where is it low?", "a label with places, and a file with their borders",
        "map choropleth px.choropleth scatter_geo mark_geoshape geoshape geoplot",
    ),
    "matrix": Kind(
        "Every pair of numbers", "Which pairs are worth a look?", "three to five numbers",
        "scatter matrix pairplot pairgrid splom scatter_matrix px.scatter_matrix",
    ),
    "groups": Kind(
        "Groups compared on many columns", "Which groups are alike?", "a label and several columns",
        "clustermap groups z-score standard_scale",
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
    "Donut": ("donut doughnut", "share"),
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
    "Pie": (
        "pie px.pie mark_arc sunburst icicle funnel_area gauge", "angles are hard to compare", "share"
    ),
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


def _plain(text: str) -> str:
    text = re.sub(r"^(px|sns|alt|go|ff|plt|plotly|seaborn|altair)\.", "", text.strip().lower())
    return re.sub(r"^mark_", "", text).replace("_", "").replace("-", "").replace(" ", "")


def _fit(asked: str, title: str, names: str) -> int:
    """How well a name fits: 3 the same, 2 begins with it, 1 holds it, 0 not at all."""
    words = [_plain(w) for w in names.split()]
    whole = [_plain(title), _plain(names), *words]
    if asked in whole:
        return 3
    if any(w.startswith(asked) for w in whole):
        return 2
    return int(
        len(asked) > 2 and (any(asked in w for w in whole) or any(len(w) > 3 and w in asked for w in words))
    )


def find_kind(text: str) -> list[dict]:
    """The kinds of chart that go by this name here, in Plotly, in Seaborn or in Altair, the best first. For a kind
    that is not drawn, `kind` is the substitute and `why` says so."""
    asked = _plain(text)
    if not asked:
        return []
    found = [
        (
            _fit(asked, k.title, f"{key} {k.names}"),
            1,
            {"kind": key, "title": k.title, "why": f"Needs {k.needs}."},
        )
        for key, k in KINDS.items()
    ]
    for title, (names, instead) in LATER.items():
        why = f"Not drawn yet. Until then: {KINDS[instead].title.lower()}."
        found.append((_fit(asked, title, names), 0, {"kind": instead, "title": title, "why": why}))
    for title, (names, reason, instead) in LEFT_OUT.items():
        why = f"Left out, because {reason}. Instead: {KINDS[instead].title.lower()}."
        found.append((_fit(asked, title, names), 0, {"kind": instead, "title": title, "why": why}))
    for title, (names, kind, why) in SETTINGS.items():
        found.append((_fit(asked, title, names), 0, {"kind": kind, "title": title, "why": why}))
    best = sorted((f for f in found if f[0]), key=lambda f: (-f[0], -f[1]))
    exact = [f for f in best if f[0] == 3]
    return [one for *_, one in (exact or best)[:6]]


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
            *(["treemap"] if adds_up else []),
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
