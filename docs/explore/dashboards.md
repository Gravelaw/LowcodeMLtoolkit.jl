# Dashboards

A dashboard shows up to eight charts side by side, with filters that act on all of them. Press **Add to dashboard** under any chart, or open **Explore**, **Dashboards** and start there.

- **Filter** above the charts, or click a bar and press **Show only …**. A chart without that column says it isn't filtered.
- **Add a number** makes a tile such as "Rows in May 2024: 1,204, 6% fewer than in Apr 2024".
- **More** on a chart edits, moves, resizes or removes it.
- **Save as a page** makes one HTML file to send. Filters don't work in it.

A dashboard always shows the tables as they are now.

```python
p.add_to_dashboard("Fares", p.chart("passengers", "Pclass", "Fare"))
p.add_to_dashboard("Trips", p.one_number("trips", across="start:month"), width="full")
p.dashboard("Fares", [{"column": "Sex", "values": ["female"]}])
```

```
ithax-ml dashboard Fares --filter Sex=female --filter Age=18..65
```
