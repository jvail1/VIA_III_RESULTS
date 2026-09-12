
# VIA Race III — Ultima Thule: Project Context

## Project overview

Post-race analysis and results dashboard for **VIA Race Chapter III - Ultima Thule**
(`event_slug: via-race-26`), an ultra-distance cycling race from the Netherlands to
Norway (~4,000 km). Data exported 2026-09-02.

---

## Files

| File | Description |
|------|-------------|
| `via_race_26_export.json` | 63 MB post-race GPS export — **not committed to git** (add to `.gitignore`) |
| `via_race_26_export.zip` | Zipped version of the above |
| `VIA Chapter III - RACE Route & Locations.kml` | Race route KML — 19 mandatory gates, banned roads/tunnels/ferries |
| `via_race_dashboard.py` | Streamlit dashboard (see below) |
| `via_race_26_leaderboard.png` | Official 32-finisher leaderboard PNG |
| `via_race_26_segments.png` | Segment strip chart PNG export |
| `.streamlit/config.toml` | Dark theme config for the dashboard |

---

## JSON data schema

Top-level keys: `event_slug`, `event_name`, `exported_at`, `participants`

### Participant object

```json
{
  "first_name": "Jason",
  "last_name":  "Vail",
  "bib":        "157",
  "variant":    "Race",      // "Race" or "Adventure"
  "category":   "M",         // "M", "F", or "Pair"
  "status":     "REGISTERED",
  "points":     [...]
}
```

> **Important**: The `status` field in the export is **unreliable / stale**.
> Many riders who completed the race are marked `REGISTERED`.
> Always derive status from gate compliance (see below).

### GPS point object

```json
{
  "ts":           "2026-07-24T05:30:59",
  "lat":          52.003672,
  "lon":          5.461571,
  "alt":          50.5,
  "speed":        0.0,         // km/h
  "azimuth":      0,
  "gps_accuracy": 1,
  "battery":      94,
  "temperature":  20.3,
  "odo":          4546.2       // cumulative device odometer (km) — NOT race distance
}
```

**Race distance** = odometer clipped to the race window (`t_start` → `t_finish`), not raw first/last odo. Raw odo inflates distance for riders whose trackers kept logging after finishing.

---

## KML gates

Parse with `xml.etree.ElementTree`, namespace `http://www.opengis.net/kml/2.2`.
Folder name: `"Mandatory Locations - Race"` — contains **19 mandatory gates**.

Gates (in route order):
1. De Proloog, Amerongen *(START)*
2. Brocken
3. Fredriksten fortress
4. Botn Fjellstue
5. Suleskard
6. Lysebotn
7. Vøringfossen
8. Sognefjellet
9. Gaularfjellet
10. Strynefjellsveg
11. Borgund Stavkyrkje
12. Urnes stavkyrkje
13. Lom Stavkyrkje
14. Svøufallet
15. Atlantic road
16. Trollstigen
17. Dalsnibba
18. Vestkapp
19. Volda *(FINISH)*

---

## Key conventions & decisions

### Language
**Python only.** pandas for tabular data, plotly for interactive charts, matplotlib for
exported PNGs, folium for standalone HTML maps.

### Gate detection radius
**1,000 m** (haversine). 500 m produced false negatives on legitimately-ridden gates.

### Derived status (use this, not the raw `status` field)
```
gates_hit == 19  AND  t_finish is not None  →  FINISHED
len(pts) >= 2    AND  gates_hit < 19        →  DNF
len(pts) < 2                                →  DNS
```
Filter to `variant == "Race"` for the main results table. Adventure riders are loaded
separately via `build_adventure_df()` and included only when the sidebar toggle is on.

### Gate ordering rules
Not all gates have the same ordering constraint:

| Type | Gates | Rule |
|------|-------|------|
| **Ordered** | De Proloog → Brocken → Fredriksten → Suleskard (gates 1, 2, 3, 5) | Must be visited in this exact sequence |
| **Required refuge** | Botn Fjellstue (gate 4) | Must be visited, but at any point in the ride |
| **Free-order** | All remaining 14 gates | Must be visited, any order |

> **Note:** Botn Fjellstue is a refuge, not a checkpoint gate — it sits between
> Fredriksten and Suleskard in the KML list but riders are free to visit it whenever.
> Nearly all riders hit Suleskard before Botn, which is geographically natural and
> completely compliant. All 32 confirmed finishers respected the correct ordering.

### Race time
Compute `total_days` as **start gate → finish gate** using the first timestamp within
1,000 m of each endpoint — **not** raw first/last ping (trackers run before & after racing).

### Elevation gain
Clip altitude to `(-100, 2500)` m (valid range for NL→NO route), forward-fill outliers,
then sum only positive diffs `> 5 m` to suppress GPS noise.

### Moving speed threshold
Speed `> 2 km/h` counts as riding time.

### Segment speed methodology
`odo[-1] - odo[0]` (distance) ÷ elapsed hours — **not** mean of speed readings.
Mean-of-speeds inflates averages by excluding rest/stop intervals; odo÷elapsed is accurate.
Same method used in both Segments tab and Climb vs Descend tab.

### Segment threshold
Legs shared by **more than 5 riders** are included in segment analysis.

### Plotly version
**Plotly 7** — use `go.Scattermap` (not `Scattermapbox`), `map_style=`, `map=dict()`
(not `mapbox_style=`, `mapbox=dict()`).

### Plotly Scattermap symbol constraint
Scattermap only supports **Maki sprite icons** as symbols — "triangle", "arrow" etc. do
not render. Only "circle" is guaranteed for per-point color. Directional arrows are
implemented as geo-coordinate line geometry (V-shape chevrons), not marker symbols.

---

## Official finisher overrides

These riders missed the Volda finish gate by ~1,700 m but are confirmed official
finishers. They are hardcoded in `OFFICIAL_FINISHER_OVERRIDES` in `via_race_dashboard.py`.

| Rider | Rank | total_days | ride_time_hrs | avg_speed_kmh |
|-------|------|-----------|---------------|---------------|
| Adam Bialek | #1 | 8.62 | 162.1 | 21.5 |
| Bruno Wicht | #2 | 8.91 | — | — |
| Jair Hoogland | #3 | 9.49 | 175.1 | 19.6 |

To add another override, append to `OFFICIAL_FINISHER_OVERRIDES` in the dashboard.

---

## Streamlit dashboard

**Run:** `streamlit run via_race_dashboard.py --server.port 8501`

**Sidebar controls:**
- **Include Adventure Riders** checkbox — top of sidebar, unchecked by default. When enabled: adventure riders appear in the Rider selector and Route Map options. Tabs that show it is off: Rider Profile and Route Map display an info callout prompting the user to enable it.
- Status filter — affects Gate Compliance and Route Map only.
- Rider selector — respects status filter and adventure toggle; falls back to Adam Bialek → Jason Vail → first available.
- Summary KPI counts (total riders / finishers / participants).
- `via-race.png` hero image (from `assets/gate-photos/`).

**Tabs:**

| Tab | Contents |
|-----|----------|
| 🏆 Leaderboard | Stacked bar (riding vs rest time), sorted by elapsed race time. Finishers only. |
| 🚴 Rider Profile | KPI cards, combined speed + elevation time-series (clipped to race window), gate compliance table. Adventure riders show Status / Distance / Avg Speed KPIs and speed+elevation chart only (no gate table). |
| ✅ Gate Compliance | Heatmap matrix — all Race riders × 19 gates. Respects status filter. |
| 🗺️ Route Map | GPS tracks for up to 5 riders (distinct `RIDER_PALETTE` colors) + mandatory gate markers. V-shape direction chevrons every 50 km (8 km wings, solid black, width 2) — geo-fixed, scale with map zoom. Adventure riders available when toggle is on but not in default selection. |
| 📋 Gate Order | Per-rider gate sequence with leg times and type badges. Consensus route table. Stop × gate popularity heatmap. All-finisher visit order comparison heatmap. Finishers only. |
| ⚡ Segments | Gate-to-gate speed analysis for legs shared by >5 riders. Strip chart + leg summary table + **Top 5 per leg** leaderboard. Finishers only. Chart height is dynamic (32px per row). |
| 📐 Route Efficiency | Distance efficiency, rest/ride balance, pace comparison. All finishers. |
| 🌍 Route Heatmap | Density heatmap of all GPS tracks. No direction arrows (route map only). |
| ↩️ Gate Revisits | Categorised revisit analysis: 🔩 Structural / 🔄 Strategic loop / ⚠️ Detour. Finishers only. |
| 🏁 Race Positions | **Race Replay** (top): `@st.fragment(run_every=1)` animates hourly positions. Composite rank = gates_hit × 10,000 + km_traveled (gates dominate, km is tiebreaker). Bar color = YlGn by gate count. Play/Pause + speed selector (1/2/4/8 hrs per sec) + time slider. Below: F1-style gate-by-gate position chart + **Leader at Each Gate** table (start gate excluded). |
| 💤 Rest Locations | Clustered rest stop map (600 m radius). Table truncates to 3 last names + "+N more". Full rider list in expander. Map hover shows location + count + avg duration (no name list). |
| ⛰️ Climb vs Descend | Average speed climbing vs descending per rider. Uses odo÷elapsed method. |

---

## Adventure riders

- `variant == "Adventure"` in the JSON — 42 riders on a different route.
- Loaded via `build_adventure_df()` — computes total distance, ride time, avg speed.
- `STATUS_COLORS["ADVENTURE"] = "#f39c12"` (amber).
- Excluded from all race analysis tabs (gate compliance, segments, leaderboard, etc.).
- Appear in Rider Profile and Route Map when sidebar toggle is enabled.
- `get_rider_track()` works for adventure riders (searches all participants by name).

---

## Race Replay — technical notes

- `build_replay_data()` interpolates each rider's km-traveled at each integer hour using `np.interp` on odo values, normalised to their personal race start.
- `build_gates_replay_data()` counts gates hit per rider per hour using `arrivals_df` elapsed times. Start gate (De Proloog) and finish gate (Volda) are **excluded** — only the 17 intermediate gates count toward race progress.
- `@st.fragment(run_every=1)` re-renders the fragment every second independently of the full page — this is the only reliable animation approach in Streamlit (Plotly animation frames do not fire in the Streamlit iframe sandbox).
- Slider uses no `key=` (ephemeral) to avoid session-state conflicts with the auto-increment.

---

## Distance disclaimer

All distance displays include the caption:
> *"The Madcap.cc tracker may undercount total distance by ~10%. For more accurate figures, consult your personal GPS device or head unit data."*

---

## Race summary (as of 2026-09-02 export)

| | Count |
|---|---|
| Total participants | 104 |
| Race variant | 62 |
| Adventure variant | 42 |
| Confirmed Race finishers | 32 |
| Race DNF | 25 |
| Race DNS | 5 |

Race started: **2026-07-24 ~05:30 UTC** at De Proloog, Amerongen (NL)

---

## Sharing / deployment

Deployed on **Streamlit Community Cloud** — auto-deploys from `main` branch of the GitHub repo (`jvail1/VIA_III_RESULTS`). Push to `main` to trigger a redeploy (~30–60 s).

**Privacy note:** The export contains full GPS tracks + full names for 104 real people (European riders — GDPR applies). The app is **publicly accessible** — password removed 2026-09-12 with approval from Madcap and the race director. Opt-out riders are still excluded via `optouts.txt`.
