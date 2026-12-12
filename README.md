# VIA Chapter III — Ultima Thule Results Dashboard

**[Live dashboard →](https://viaiiiresults-utnptlvccyczy7pgumcdzd.streamlit.app/)**

A post-race analysis dashboard for **VIA Chapter III — Ultima Thule**, a ~4,000 km ultra-distance cycling race from Amerongen, Netherlands to Volda, Norway. Built in Streamlit from each rider's GPS tracker export, it reconstructs finish status, gate compliance, pacing, and route behavior for the full field — well beyond what the official leaderboard shows.

This is the companion piece to [VIA Route Inspector](https://github.com/jvail1/VIA_ROUTE_INSPECTOR) and the [VIA III Ultima Thule Planner](https://github.com/jvail1/VIA_III_ULTIMA_THULE): those two help riders plan and verify a compliant route before the race, this one tells the story of how the race actually went.

## What It Does

Riders carry GPS trackers throughout the race. This dashboard ingests that raw data and derives, for every rider:

- **Finish status** (finished / DNF / DNS) — computed from actual gate visits, not the tracker platform's own (frequently stale) status field
- **Gate compliance** — which of the 19 mandatory gates each rider hit, in what order, respecting the race's ordering rules (some gates must be visited in sequence, others in any order)
- **Race time and pace** — start-gate-to-finish-gate elapsed time, moving vs. resting time, and gate-to-gate segment speeds
- **Route behavior** — full GPS track visualization, rest-stop clustering, elevation gain, climbing vs. descending speed

## Dashboard Tabs

| Tab | What it shows |
|---|---|
| 🏆 Leaderboard | Finishers ranked by elapsed time, riding vs. rest time breakdown |
| 🚴 Rider Profile | Per-rider KPIs, speed + elevation over the race, gate-by-gate compliance |
| ✅ Gate Compliance | Heatmap of every rider against all 19 gates |
| 🗺️ Route Map | GPS tracks for up to 5 riders at once, with animated direction indicators and gate markers |
| 📋 Gate Order | Each rider's actual visiting sequence, plus a consensus-route view across the field |
| ⚡ Segments | Gate-to-gate speed comparisons for the most-ridden legs, with a top-5 leaderboard per leg |
| 📐 Route Efficiency | Distance efficiency and pace comparison across finishers |
| 🌍 Route Heatmap | Density map of every rider's track overlaid |
| ↩️ Gate Revisits | Flags and categorizes riders who revisited a gate (structural vs. strategic vs. detour) |
| 🏁 Race Positions | Hour-by-hour animated replay of the race, plus a leader-at-each-gate breakdown |
| 💤 Rest Locations | Clustered map of where riders actually stopped to rest |
| ⛰️ Climb vs. Descend | Average speed climbing vs. descending, per rider |

## Key Engineering Decisions

- **Status is derived, not trusted** — the tracker platform's own status field is frequently stale (riders who finished are sometimes still marked "registered"), so finish/DNF/DNS is computed directly from gate-proximity data
- **Distance uses the device odometer, clipped to the race window** — raw first/last odometer readings inflate distance for riders whose trackers kept logging after they'd stopped racing
- **Segment speed is distance ÷ elapsed time, not an average of instantaneous speed readings** — averaging speed samples overstates pace by implicitly excluding rest stops
- **Gate detection uses a 1 km radius** — tuned up from an initial 500 m after that threshold produced false negatives on gates riders had legitimately passed
- **Elevation gain is noise-filtered** — altitude is clipped to a plausible range for the route and smoothed before summing positive changes, to avoid GPS jitter inflating climb totals

## Tech Stack

- Streamlit
- pandas, NumPy
- Plotly (interactive charts and maps)
- Deployed on Streamlit Community Cloud, auto-deploying from `main`

## Running Locally

```bash
pip install -r requirements.txt
streamlit run via_race_dashboard.py --server.port 8501
```

The dashboard reads from a GPS export (rider tracks and gate timestamps) that isn't included here in raw form for size reasons — see below.

## Data & Privacy

- Raw rider GPS tracks and names are not published as a separate open dataset; the dashboard is the intended way to view this data.
- The live dashboard is public with the race organizer's and tracking vendor's approval.
- Riders may opt out of having their GPS track displayed on the map and profile views (they remain in aggregate leaderboard stats); opt-outs are honored at the application level.

## Credits

Race organized by [VIA](https://via-race.com/). GPS tracking data provided by the race's tracking partner. Built to give riders, crews, and dot-watchers a deeper view into how the race unfolded than the official leaderboard alone provides.
