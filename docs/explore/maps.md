# Maps

A map colours countries, regions or districts by a figure. The app has no borders of its own and loads nothing from the internet, so you add a file with them once per project.

1. Get a GeoJSON file, up to 20 MB. Statistics offices offer them.
2. On **Explore**, make a chart with the column of places across, and choose the map under **Kind of chart**.
3. Add the file. It stays in your project.

```python
p.add_borders("regions.geojson", "Regions")
p.chart("trips", "region", "price", kind="map", options={"borders": "Regions"})
```

```
ithax-ml borders --add regions.geojson
ithax-ml chart trips --across region --up price --kind map --borders regions
```

## Names that don't match

Capitals, accents and zeros in front make no difference. The app takes the column of the file that fits your names or codes best; change it under **Names to match**. Places that aren't in the file are listed below the map, with a similar name if there is one.

## Read it right

- **Averages or shares.** Totals mostly show where the most rows are. You can still choose them, and the chart says so.
- **Five colours**, from pale to dark, with as many places in each. You can choose equally wide steps instead. Where values lie below and above zero, each side has its own colour.
- **Empty** means that there is no value, which is not the same as zero.
- **Areas have their true size** compared with each other, so countries far north look flatter than on street maps.
- The numbers stand in a table beside the map.
