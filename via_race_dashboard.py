"""
VIA Race III — Ultima Thule Dashboard
Streamlit app for exploring race GPS data, gate compliance, and rider profiles.
"""

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd  # noqa: E402 — must precede OFFICIAL_FINISHER_OVERRIDES constant
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="VIA Race III Dashboard",
    page_icon="🚴",
    layout="wide",
)

# ── Password gate ─────────────────────────────────────────────────────────────
# Password is stored in Streamlit Cloud secrets (Settings → Secrets: APP_PASSWORD = "...").
# If no secret is configured the gate is skipped (safe for local development).

try:
    _required_pw = st.secrets["APP_PASSWORD"]
except (KeyError, FileNotFoundError):
    _required_pw = ""

if _required_pw:
    if not st.session_state.get("authenticated"):
        st.title("VIA Race III — Ultima Thule")
        pw = st.text_input("Password", type="password")
        if st.button("Enter"):
            if pw == _required_pw:
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("Incorrect password")
        st.stop()

# ── Constants ─────────────────────────────────────────────────────────────────

DATA_PATH        = "via_race_26_export.json"
KML_PATH         = "VIA Chapter III - RACE Route & Locations.kml"
ADV_ROUTE_PATH   = "VIA_ADVENTURE_C3_route.gpx"
RADIUS_M         = 1000

STATUS_COLORS = {
    "FINISHED":    "#2ecc71",
    "PARTICIPANT": "#e74c3c",
    "ADVENTURE":   "#f39c12",
}

# Distinct colors for multi-rider route map (up to 5 riders)
RIDER_PALETTE = ["#e74c3c", "#3498db", "#f39c12", "#9b59b6", "#1abc9c"]

# Riders confirmed as official finishers by race organisers, overriding gate check.
# Values are column overrides applied after build_race_df().
OFFICIAL_FINISHER_OVERRIDES = {
    "Bruno Wicht":      {},
    "Adam Bialek":  {
        "total_days":    8.62,
        "race_finish":   pd.Timestamp("2026-08-01 20:23:29"),
        "ride_time_hrs": 162.1,
        "avg_speed_kmh": 21.5,
    },
    "Jair Hoogland": {
        "total_days":    9.49,
        "race_finish":   pd.Timestamp("2026-08-02 17:11:02"),
        "ride_time_hrs": 175.1,
        "avg_speed_kmh": 19.6,
    },
    # GPS tracker logged slightly outside 500m radius at one gate each — confirmed finishers
    "Gert Jan Schilder":  {},
    "Krystian Jakubek":   {},
    "Mathias Mücke":      {},
    "Matthew Downie":     {},
    "Samuel Cibulka":     {},
    "Gernot Stenz":       {},
    "Jan-Willem Bobbink": {},
    "Johann Bollen":      {},
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def haversine_min(lats, lons, gate_lat, gate_lon):
    R = 6_371_000
    dlat = np.radians(gate_lat - lats)
    dlon = np.radians(gate_lon - lons)
    a = (np.sin(dlat / 2) ** 2
         + np.cos(np.radians(lats)) * np.cos(np.radians(gate_lat)) * np.sin(dlon / 2) ** 2)
    return R * 2 * np.arcsin(np.sqrt(a).clip(0, 1)).min()


def first_gate_hit(lats, lons, ts, gate_lat, gate_lon, radius=RADIUS_M):
    R = 6_371_000
    dlat = np.radians(gate_lat - lats)
    dlon = np.radians(gate_lon - lons)
    a = (np.sin(dlat / 2) ** 2
         + np.cos(np.radians(lats)) * np.cos(np.radians(gate_lat)) * np.sin(dlon / 2) ** 2)
    dists = R * 2 * np.arcsin(np.sqrt(a).clip(0, 1))
    hits = np.where(dists <= radius)[0]
    return ts[hits[0]] if len(hits) else None


def _hex_to_rgb(hex_color):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))


def _route_bearing(lat1, lon1, lat2, lon2):
    dlon = np.radians(lon2 - lon1)
    la1, la2 = np.radians(lat1), np.radians(lat2)
    x = np.sin(dlon) * np.cos(la2)
    y = np.cos(la1) * np.sin(la2) - np.sin(la1) * np.cos(la2) * np.cos(dlon)
    return (np.degrees(np.arctan2(x, y)) + 360) % 360


def _geo_destination(lat, lon, bearing_deg, dist_km):
    R = 6371.0
    d = dist_km / R
    lat_r, lon_r, b = np.radians(lat), np.radians(lon), np.radians(bearing_deg)
    lat2 = np.arcsin(np.sin(lat_r) * np.cos(d) + np.cos(lat_r) * np.sin(d) * np.cos(b))
    lon2 = lon_r + np.arctan2(np.sin(b) * np.sin(d) * np.cos(lat_r),
                               np.cos(d) - np.sin(lat_r) * np.sin(lat2))
    return np.degrees(lat2), np.degrees(lon2)


def _seg_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    dlat, dlon = np.radians(lat2 - lat1), np.radians(lon2 - lon1)
    a = np.sin(dlat/2)**2 + np.cos(np.radians(lat1)) * np.cos(np.radians(lat2)) * np.sin(dlon/2)**2
    return 2 * R * np.arcsin(np.sqrt(max(a, 0)))


def add_direction_arrows(fig, track, spacing_km=50, wing_km=8,
                         color="#000000"):
    """V-shape chevrons at geo-intervals showing direction of travel."""
    t = track.dropna(subset=["lat", "lon"]).reset_index(drop=True)
    if len(t) < 2:
        return
    lats, lons = [], []
    cum_dist, next_at = 0.0, spacing_km * 0.4
    for i in range(len(t) - 1):
        seg = _seg_km(t.loc[i, "lat"], t.loc[i, "lon"],
                      t.loc[i+1, "lat"], t.loc[i+1, "lon"])
        if seg == 0:
            continue
        cum_dist += seg
        if cum_dist >= next_at:
            b = _route_bearing(t.loc[i, "lat"], t.loc[i, "lon"],
                               t.loc[i+1, "lat"], t.loc[i+1, "lon"])
            tip_lat, tip_lon = t.loc[i, "lat"], t.loc[i, "lon"]
            l_lat, l_lon = _geo_destination(tip_lat, tip_lon, (b + 150) % 360, wing_km)
            r_lat, r_lon = _geo_destination(tip_lat, tip_lon, (b - 150) % 360, wing_km)
            lats += [l_lat, tip_lat, r_lat, None]
            lons += [l_lon, tip_lon, r_lon, None]
            next_at = cum_dist + spacing_km
    if not lats:
        return
    fig.add_trace(go.Scattermap(
        lat=lats, lon=lons,
        mode="lines",
        line=dict(color=color, width=2),
        hoverinfo="skip",
        showlegend=False,
    ))


def _gradient_color(hex_color, t):
    """Blend hex_color with white: t=0 → very light, t=1 → full color."""
    r, g, b = _hex_to_rgb(hex_color)
    r2 = int(r * t + 220 * (1 - t))
    g2 = int(g * t + 220 * (1 - t))
    b2 = int(b * t + 220 * (1 - t))
    return f"rgb({r2},{g2},{b2})"


def add_gradient_route(fig, track, hex_color, name, n_segs=15):
    """Draw a route as gradient-colored segments: light at start → full color at finish."""
    t = track.dropna(subset=["lat", "lon"]).reset_index(drop=True)
    if len(t) < 2:
        return
    seg_size = max(1, len(t) // n_segs)
    for i in range(n_segs):
        start = i * seg_size
        end   = start + seg_size + 1  # +1 for overlap so no gaps between segments
        seg   = t.iloc[start:end]
        if len(seg) < 2:
            continue
        frac  = i / max(n_segs - 1, 1)
        color = _gradient_color(hex_color, 0.15 + 0.85 * frac)
        fig.add_trace(go.Scattermap(
            lat=seg["lat"], lon=seg["lon"],
            mode="lines",
            line=dict(color=color, width=2.5),
            name=name,
            legendgroup=name,
            showlegend=(i == n_segs - 1),  # only last segment in legend (full color)
            hoverinfo="name",
        ))


def compute_elev_gain(pts, valid_range=(-100, 2500), step_threshold=5):
    alts = np.array([p["alt"] for p in pts], dtype=float)
    alts[(alts < valid_range[0]) | (alts > valid_range[1])] = np.nan
    alts = pd.Series(alts).ffill().bfill().values
    return float(np.diff(alts)[np.diff(alts) > step_threshold].sum())


# ── Cached data loaders ───────────────────────────────────────────────────────

@st.cache_data
def load_raw():
    if not Path(DATA_PATH).exists():
        zip_path = DATA_PATH.replace(".json", ".zip")
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(".")
    with open(DATA_PATH) as f:
        return json.load(f)


@st.cache_data
def load_gates():
    tree = ET.parse(KML_PATH)
    root = tree.getroot()
    ns = {"kml": "http://www.opengis.net/kml/2.2"}
    gates = []
    for folder in root.findall(".//kml:Folder", ns):
        if "Mandatory" in (folder.findtext("kml:name", namespaces=ns) or ""):
            for pm in folder.findall("kml:Placemark", ns):
                name = pm.findtext("kml:name", namespaces=ns)
                coords = pm.findtext(".//kml:coordinates", namespaces=ns)
                if coords:
                    lon, lat, *_ = map(float, coords.strip().split(","))
                    gates.append({"gate": name, "lat": lat, "lon": lon})
    return pd.DataFrame(gates)


@st.cache_data
def load_adventure_route(max_pts=1500):
    """Parse the planned Adventure route GPX into a downsampled lat/lon DataFrame."""
    if not Path(ADV_ROUTE_PATH).exists():
        return pd.DataFrame()
    tree = ET.parse(ADV_ROUTE_PATH)
    root = tree.getroot()
    ns   = {"gpx": "http://www.topografix.com/GPX/1/1"}
    pts  = root.findall(".//gpx:trkpt", ns)
    lats = [float(p.attrib["lat"]) for p in pts]
    lons = [float(p.attrib["lon"]) for p in pts]
    idx  = np.round(np.linspace(0, len(lats) - 1, min(max_pts, len(lats)))).astype(int)
    return pd.DataFrame({"lat": [lats[i] for i in idx], "lon": [lons[i] for i in idx]})


@st.cache_data
def build_race_df(_raw, _gates):
    gate_list = _gates["gate"].tolist()
    start_g   = _gates[_gates["gate"] == "De Proloog, Amerongen"].iloc[0]
    finish_g  = _gates[_gates["gate"] == "Volda"].iloc[0]

    rows = []
    for rider in _raw["participants"]:
        if rider["variant"] != "Race":
            continue

        pts  = rider["points"]
        name = f"{rider['first_name']} {rider['last_name']}"
        base = {"name": name, "bib": rider["bib"]}

        if len(pts) < 2:
            continue  # no GPS data — exclude from dashboard

        lats   = np.array([p["lat"] for p in pts])
        lons   = np.array([p["lon"] for p in pts])
        ts     = pd.to_datetime([p["ts"] for p in pts])
        speeds = np.array([p["speed"] for p in pts])

        # Gate distances & hit count
        gate_dists = {
            g["gate"]: round(haversine_min(lats, lons, g["lat"], g["lon"]))
            for _, g in _gates.iterrows()
        }
        gates_hit = sum(1 for d in gate_dists.values() if d <= RADIUS_M)

        # Race window: start = first hit of start gate
        # finish = first hit of Volda AFTER all other 18 gates have been visited
        # (prevents early Volda pass-throughs from being counted as the finish)
        t_start = first_gate_hit(lats, lons, ts, start_g["lat"], start_g["lon"])

        other_gates = _gates[_gates["gate"] != "Volda"]
        last_other = None
        for _, og in other_gates.iterrows():
            t_og = first_gate_hit(lats, lons, ts, og["lat"], og["lon"])
            if t_og is not None and (last_other is None or t_og > last_other):
                last_other = t_og

        if last_other is not None:
            after_mask = ts >= last_other
            lats_a, lons_a, ts_a = lats[after_mask], lons[after_mask], ts[after_mask]
            t_finish = first_gate_hit(lats_a, lons_a, ts_a, finish_g["lat"], finish_g["lon"])
        else:
            t_finish = None

        # Distance & elevation clipped to race window where possible
        # (raw odo includes post-finish tracker movement if device kept logging)
        if t_start and t_finish:
            in_race     = (ts >= t_start) & (ts <= t_finish)
            ts_r, spd_r = ts[in_race], speeds[in_race]
            odos_r      = np.array([p["odo"] for p in pts])[in_race]
            total_dist  = round(float(odos_r[-1] - odos_r[0]), 1) if len(odos_r) >= 2 else round(pts[-1]["odo"] - pts[0]["odo"], 1)
            elev_gain   = round(compute_elev_gain([p for p, m in zip(pts, in_race) if m]))
            total_days  = (t_finish - t_start).total_seconds() / 86400
            if len(ts_r) >= 2:
                dt_sec   = np.diff(ts_r).astype("timedelta64[s]").astype(float)
                ride_hrs = dt_sec[spd_r[:-1] > 2].sum() / 3600
            else:
                ride_hrs = None
            avg_speed = round(total_dist / ride_hrs, 1) if ride_hrs else None
        else:
            in_race    = slice(None)
            total_dist = round(pts[-1]["odo"] - pts[0]["odo"], 1)
            elev_gain  = round(compute_elev_gain(pts))
            total_days = ride_hrs = avg_speed = None

        status = (
            "FINISHED" if gates_hit == 19 and t_finish is not None
            else "PARTICIPANT"
        )

        row = {
            **base,
            "status":        status,
            "gates_hit":     gates_hit,
            "total_dist_km": total_dist,
            "elev_gain_m":   elev_gain,
            "avg_speed_kmh": avg_speed,
            "total_days":    round(total_days, 6) if total_days else None,
            "ride_time_hrs": round(ride_hrs, 1) if ride_hrs else None,
            "race_start":    t_start,
            "race_finish":   t_finish,
        }
        row.update(gate_dists)
        rows.append(row)

    df = pd.DataFrame(rows)

    # Apply official finisher overrides
    for name, extras in OFFICIAL_FINISHER_OVERRIDES.items():
        mask = df["name"] == name
        if mask.any():
            df.loc[mask, "status"]    = "FINISHED"
            df.loc[mask, "gates_hit"] = 19
            for col, val in extras.items():
                df.loc[mask, col] = val

    return df, gate_list


@st.cache_data
def build_adventure_df(_raw):
    rows = []
    for rider in _raw["participants"]:
        if rider["variant"] != "Adventure":
            continue
        pts  = rider["points"]
        name = f"{rider['first_name']} {rider['last_name']}"
        if len(pts) < 2:
            continue
        total_dist = round(pts[-1]["odo"] - pts[0]["odo"], 1)
        ts     = pd.to_datetime([p["ts"] for p in pts])
        speeds = np.array([p["speed"] for p in pts])
        odos   = np.array([p["odo"] for p in pts])
        dt_sec = np.diff(ts).astype("timedelta64[s]").astype(float)
        moving = speeds[:-1] > 2
        ride_hrs  = round(dt_sec[moving].sum() / 3600, 1) if moving.any() else None
        avg_speed = round(total_dist / ride_hrs, 1) if ride_hrs else None
        rows.append({
            "name": name, "bib": rider["bib"], "status": "ADVENTURE",
            "total_dist_km": total_dist, "ride_time_hrs": ride_hrs,
            "avg_speed_kmh": avg_speed,
        })
    return pd.DataFrame(rows)


GATE_SHORT = {
    "De Proloog, Amerongen": "Start",
    "Brocken":               "Brocken",
    "Fredriksten fortress":  "Fredriksten",
    "Botn Fjellstue":        "Botn",
    "Suleskard":             "Suleskard",
    "Lysebotn":              "Lysebotn",
    "Vøringfossen":          "Vøringfossen",
    "Sognefjellet":          "Sognefjellet",
    "Gaularfjellet":         "Gaularfjellet",
    "Strynefjellsveg":       "Strynefjell",
    "Borgund Stavkyrkje":    "Borgund",
    "Urnes stavkyrkje":      "Urnes",
    "Lom Stavkyrkje":        "Lom",
    "Svøufallet":            "Svøufallet",
    "Atlantic road":         "Atlantic Rd",
    "Trollstigen":           "Trollstigen",
    "Dalsnibba":             "Dalsnibba",
    "Vestkapp":              "Vestkapp",
    "Volda":                 "Volda",
}

ORDERED_GATES = [
    "De Proloog, Amerongen",
    "Brocken",
    "Fredriksten fortress",
    "Suleskard",
    "Lysebotn",          # gate 5 — ordered, not free
]
REFUGE_GATE = "Botn Fjellstue"

# Gates where road topology forces an out-and-back — not navigator error
STRUCTURAL_GATES = {"Suleskard", "Dalsnibba", "Lysebotn"}

# Named locations not in the KML (hotels, refuges) used to label rest clusters.
# Format: "Display Name": (lat, lon)
NAMED_LOCATIONS = {
    "Hotel Grotli":              (62.0139, 7.6326),
    "Turtagrø Hotell":           (61.5050, 7.8018),
    "Sitla Motel & Apartment":   (61.3094, 7.8136),
    "Lysefjorden Turisthytte":   (59.0549, 6.6475),
    "Suleskard Fjellstue":       (59.0124, 6.9375),
    "Seljord Hotel":             (59.2119, 7.5336),
    "Tyholmen Hotel":            (59.1192, 11.3913),
    "Leikanger Fjordhotel":      (61.2153, 6.5642),
    "Raubergstulen":             (61.8382, 8.5694),
    "Thon Hotel Horten":         (59.4137, 10.4869),
    "B&B Hotel Lübeck-Hbf":      (53.8726, 10.6670),
    "Sunndalsøra Hotel":         (62.7680, 8.0640),
    "Dombås Hotel":              (62.6741, 8.5657),
}

GATE_TYPE = {}  # populated after gate_cols is known


def gate_type_label(gate):
    if gate in ORDERED_GATES:
        return "🔵 Ordered"
    if gate == REFUGE_GATE:
        return "🟡 Refuge"
    return "⚪ Free"


@st.cache_data
def build_gate_visit_order(_raw, _gates, radius=RADIUS_M):
    """For every Race rider, return each gate's first-hit timestamp."""
    gate_list = _gates["gate"].tolist()
    rows = []
    for rider in _raw["participants"]:
        if rider["variant"] != "Race":
            continue
        pts = rider["points"]
        name = f"{rider['first_name']} {rider['last_name']}"
        if len(pts) < 2:
            continue
        lats   = np.array([p["lat"] for p in pts])
        lons   = np.array([p["lon"] for p in pts])
        ts     = pd.to_datetime([p["ts"] for p in pts])
        R_m    = 6_371_000
        for _, gate in _gates.iterrows():
            dlat  = np.radians(gate["lat"] - lats)
            dlon  = np.radians(gate["lon"] - lons)
            a     = (np.sin(dlat / 2) ** 2
                     + np.cos(np.radians(lats)) * np.cos(np.radians(gate["lat"]))
                     * np.sin(dlon / 2) ** 2)
            dists = R_m * 2 * np.arcsin(np.sqrt(a).clip(0, 1))
            within = np.where(dists <= radius)[0]
            if len(within):
                rows.append({
                    "name":       name,
                    "gate":       gate["gate"],
                    "visited_at": ts[within[0]],
                })

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    # Add visit order per rider (1 = first gate hit)
    df = df.sort_values(["name", "visited_at"])
    df["visit_order"] = df.groupby("name").cumcount() + 1
    return df


@st.cache_data
def build_gate_popularity(_visit_df, finisher_names, all_gate_cols, short_map):
    """For each stop position 1-19, count how many finishers visited each gate."""
    fin_visits = _visit_df[_visit_df["name"].isin(finisher_names)].copy()
    n = len(finisher_names)

    pop = (fin_visits
           .groupby(["visit_order", "gate"])
           .size()
           .reset_index(name="count")
           .rename(columns={"visit_order": "stop"}))

    # Consensus: most common gate per stop
    consensus = (pop.sort_values("count", ascending=False)
                    .groupby("stop", as_index=False)
                    .first()[["stop", "gate", "count"]]
                    .sort_values("stop")
                    .reset_index(drop=True))
    consensus["pct"] = (consensus["count"] / n * 100).round(0).astype(int)

    # Popularity pivot: stop × gate → rider count
    # Order columns by mean visit position across finishers
    col_mean_order = (fin_visits.groupby("gate")["visit_order"]
                      .mean()
                      .reindex(all_gate_cols)
                      .sort_values()
                      .index.tolist())

    pop_pivot = (pop.pivot(index="stop", columns="gate", values="count")
                    .fillna(0).astype(int)
                    .reindex(columns=all_gate_cols, fill_value=0))
    pop_pivot.columns = [short_map.get(c, c) for c in pop_pivot.columns]
    col_order_short = [short_map.get(g, g) for g in col_mean_order]
    pop_pivot = pop_pivot.reindex(columns=col_order_short, fill_value=0)

    return consensus, pop_pivot, n


@st.cache_data
def build_segments(_raw, _visit_df, _gates, finisher_names, radius=RADIUS_M):
    """Gate-to-gate elapsed time and avg speed (odo distance ÷ elapsed time) for each finisher."""
    seg_rows = []
    for rname in finisher_names:
        rider_raw = next(
            r for r in _raw["participants"]
            if f"{r['first_name']} {r['last_name']}" == rname
        )
        pts    = rider_raw["points"]
        ts_all  = pd.to_datetime([p["ts"] for p in pts])
        odo_all = np.array([p["odo"] for p in pts])

        visits = (
            _visit_df[_visit_df["name"] == rname]
            .sort_values("visit_order")
            .reset_index(drop=True)
        )
        for i in range(len(visits) - 1):
            t_from  = visits.loc[i,   "visited_at"]
            t_to    = visits.loc[i+1, "visited_at"]
            g_from  = visits.loc[i,   "gate"]
            g_to    = visits.loc[i+1, "gate"]
            elapsed = (t_to - t_from).total_seconds() / 3600
            in_seg  = (ts_all >= t_from) & (ts_all <= t_to)
            odos    = odo_all[in_seg]
            if len(odos) >= 2 and elapsed > 0:
                seg_dist = float(odos[-1] - odos[0])
                avg_spd  = round(seg_dist / elapsed, 1)
            else:
                avg_spd = None
            seg_rows.append({
                "rider":         rname,
                "from_gate":     g_from,
                "to_gate":       g_to,
                "elapsed_hrs":   round(elapsed, 2),
                "avg_speed_kmh": avg_spd,
            })

    df = pd.DataFrame(seg_rows)
    df["leg"] = df["from_gate"].map(lambda g: GATE_SHORT.get(g, g)) + \
                " → " + \
                df["to_gate"].map(lambda g: GATE_SHORT.get(g, g))

    # Keep only legs shared by more than 5 finishers
    counts = df.groupby(["from_gate", "to_gate"]).size().reset_index(name="n")
    common = counts[counts["n"] > 5]
    common_keys = set(zip(common["from_gate"], common["to_gate"]))
    df = df[df.apply(lambda r: (r["from_gate"], r["to_gate"]) in common_keys, axis=1)].copy()

    # Per-leg summary
    stats = (df.groupby("leg").agg(
        n_riders     =("rider",         "count"),
        median_speed =("avg_speed_kmh", "median"),
        min_speed    =("avg_speed_kmh", "min"),
        max_speed    =("avg_speed_kmh", "max"),
        median_hrs   =("elapsed_hrs",   "median"),
    ).reset_index())

    fastest = (df.dropna(subset=["avg_speed_kmh"])
               .sort_values("avg_speed_kmh", ascending=False)
               .groupby("leg", as_index=False).first()
               [["leg","rider","avg_speed_kmh","elapsed_hrs"]]
               .rename(columns={"rider":"fast_rider","avg_speed_kmh":"fast_kmh","elapsed_hrs":"fast_hrs"}))
    slowest = (df.dropna(subset=["avg_speed_kmh"])
               .sort_values("avg_speed_kmh")
               .groupby("leg", as_index=False).first()
               [["leg","rider","avg_speed_kmh","elapsed_hrs"]]
               .rename(columns={"rider":"slow_rider","avg_speed_kmh":"slow_kmh","elapsed_hrs":"slow_hrs"}))

    summary = stats.merge(fastest, on="leg").merge(slowest, on="leg")

    # Order legs by median visit position of the from_gate
    gate_pos = (_visit_df[_visit_df["name"].isin(finisher_names)]
                .groupby("gate")["visit_order"].median())
    summary["_sort"] = summary["leg"].apply(
        lambda l: gate_pos.get(l.split(" → ")[0], 99)
    )
    summary = summary.sort_values("_sort").drop(columns="_sort").reset_index(drop=True)

    return df, summary


@st.cache_data
def get_rider_track(_raw, rider_name):
    for r in _raw["participants"]:
        if f"{r['first_name']} {r['last_name']}" == rider_name:
            if not r["points"]:
                return pd.DataFrame()
            df = pd.DataFrame(r["points"])
            df["ts"] = pd.to_datetime(df["ts"])
            return df.sort_values("ts").reset_index(drop=True)
    return pd.DataFrame()


def break_gaps(df, gap_hours=6):
    """Insert None rows at time gaps so Plotly doesn't draw straight lines across them."""
    if df.empty or len(df) < 2 or "ts" not in df.columns:
        return df
    diffs = pd.to_datetime(df["ts"]).diff()
    threshold = pd.Timedelta(hours=gap_hours)
    # Use enumerate for positional (iloc) indices — df.index may not be 0..N after downsampling
    gap_positions = [i for i, d in enumerate(diffs) if pd.notna(d) and d > threshold]
    if not gap_positions:
        return df
    none_row = {c: None for c in df.columns}
    parts = []
    prev = 0
    for pos in gap_positions:
        parts.append(df.iloc[prev:pos])
        parts.append(pd.DataFrame([none_row]))
        prev = pos
    parts.append(df.iloc[prev:])
    return pd.concat(parts, ignore_index=True)


@st.cache_data
def get_all_finisher_tracks(_raw, finisher_names, n_pts=200):
    """Return dict of name → downsampled DataFrame for all finishers with tracks."""
    tracks = {}
    for r in _raw["participants"]:
        name = f"{r['first_name']} {r['last_name']}"
        if name not in finisher_names or not r.get("points"):
            continue
        df = pd.DataFrame(r["points"])
        df["ts"] = pd.to_datetime(df["ts"])
        df = df.sort_values("ts").reset_index(drop=True)
        if len(df) > n_pts:
            idx = np.round(np.linspace(0, len(df) - 1, n_pts)).astype(int)
            df = df.iloc[idx].reset_index(drop=True)
        tracks[name] = break_gaps(df)
    return tracks


@st.cache_data
def build_revisit_analysis(_raw, _gates, finisher_names, radius=RADIUS_M):
    """
    For every finisher, find gates visited more than once and classify each revisit:
      structural    — road topology forces out-and-back (Suleskard, Dalsnibba, Lysebotn)
      strategic_loop — rider collected ≥1 other gate between the two visits
      detour_error   — no other gate collected between visits
    Returns a DataFrame of revisit incidents.
    """

    def find_episodes(inside, ts_arr, odos_arr, min_time_gap_s=900, min_odo_gap_km=2.0):
        raw_eps, in_ep = [], False
        for i, ins in enumerate(inside):
            if ins and not in_ep:
                ep_start = i; in_ep = True
            elif not ins and in_ep:
                raw_eps.append((ep_start, i - 1)); in_ep = False
        if in_ep:
            raw_eps.append((ep_start, len(inside) - 1))
        if len(raw_eps) <= 1:
            return raw_eps
        merged = [raw_eps[0]]
        for curr in raw_eps[1:]:
            prev = merged[-1]
            gap_s  = float((ts_arr[curr[0]] - ts_arr[prev[1]]) / np.timedelta64(1, "s"))
            gap_km = float(odos_arr[curr[0]] - odos_arr[prev[1]])
            if gap_s < min_time_gap_s or gap_km < min_odo_gap_km:
                merged[-1] = (prev[0], curr[1])
            else:
                merged.append(curr)
        return merged

    R_m = 6_371_000
    rows = []

    for rider in _raw["participants"]:
        name = f"{rider['first_name']} {rider['last_name']}"
        if name not in finisher_names or len(rider["points"]) < 2:
            continue

        pts    = rider["points"]
        lats   = np.array([p["lat"] for p in pts])
        lons   = np.array([p["lon"] for p in pts])
        ts_arr = np.array(pd.to_datetime([p["ts"] for p in pts]))
        odos   = np.array([p["odo"] for p in pts])

        # First-hit odo for every gate (to detect which gates lie between episodes)
        gate_first_odo = {}
        for _, gate in _gates.iterrows():
            dlat  = np.radians(gate["lat"] - lats)
            dlon  = np.radians(gate["lon"] - lons)
            a     = np.sin(dlat/2)**2 + np.cos(np.radians(lats)) * np.cos(np.radians(gate["lat"])) * np.sin(dlon/2)**2
            dists = R_m * 2 * np.arcsin(np.sqrt(a).clip(0, 1))
            within = np.where(dists <= radius)[0]
            if len(within):
                gate_first_odo[gate["gate"]] = float(odos[within[0]])

        for _, gate in _gates.iterrows():
            gname = gate["gate"]
            dlat  = np.radians(gate["lat"] - lats)
            dlon  = np.radians(gate["lon"] - lons)
            a     = np.sin(dlat/2)**2 + np.cos(np.radians(lats)) * np.cos(np.radians(gate["lat"])) * np.sin(dlon/2)**2
            dists = R_m * 2 * np.arcsin(np.sqrt(a).clip(0, 1))
            inside = (dists <= radius)

            eps = find_episodes(inside, ts_arr, odos)
            if len(eps) <= 1:
                continue

            ep1_end_odo      = float(odos[eps[0][1]])
            last_ep_start_odo = float(odos[eps[-1][0]])
            extra_km = round(last_ep_start_odo - ep1_end_odo, 1)
            if extra_km <= 0:
                continue

            gates_between = [
                g for g, go in gate_first_odo.items()
                if g != gname and ep1_end_odo < go < last_ep_start_odo
            ]

            if gname in STRUCTURAL_GATES:
                category = "structural"
            elif len(gates_between) > 0:
                category = "strategic_loop"
            else:
                continue  # no gates collected between visits — skip

            rows.append({
                "rider":           name,
                "gate":            gname,
                "gate_short":      GATE_SHORT.get(gname, gname),
                "visits":          len(eps),
                "extra_km":        extra_km,
                "category":        category,
                "gates_between":   ", ".join(GATE_SHORT.get(g, g) for g in gates_between),
                "n_gates_between": len(gates_between),
            })

    return pd.DataFrame(rows)


@st.cache_data
def build_gate_arrivals(_raw, _gates_df, finisher_names):
    """
    For each finisher, find elapsed hours from race start to first arrival at each gate.
    Returns DataFrame: index=rider name, columns=gate names (KML order), values=elapsed_hrs.
    """
    gate_list = _gates_df["gate"].tolist()
    start_gate_row = _gates_df[_gates_df["gate"] == "De Proloog, Amerongen"].iloc[0]

    result = {}
    for rider in _raw["participants"]:
        if rider["variant"] != "Race":
            continue
        name = f"{rider['first_name']} {rider['last_name']}"
        if name not in finisher_names:
            continue
        pts = rider["points"]
        if len(pts) < 2:
            continue

        lats = np.array([p["lat"] for p in pts])
        lons = np.array([p["lon"] for p in pts])
        ts   = pd.to_datetime([p["ts"] for p in pts])

        t_start = first_gate_hit(lats, lons, ts, start_gate_row["lat"], start_gate_row["lon"])
        if t_start is None:
            continue

        row_data = {}
        for _, gate in _gates_df.iterrows():
            t_hit = first_gate_hit(lats, lons, ts, gate["lat"], gate["lon"])
            if t_hit is not None:
                row_data[gate["gate"]] = (t_hit - t_start).total_seconds() / 3600
            else:
                row_data[gate["gate"]] = float("nan")

        # Patch Volda arrival for riders who missed the gate by ~1,700 m
        # but have a confirmed official finish timestamp.
        ovr_finish = OFFICIAL_FINISHER_OVERRIDES.get(name, {}).get("race_finish")
        if ovr_finish is not None and pd.isna(row_data.get("Volda", float("nan"))):
            row_data["Volda"] = (ovr_finish - t_start).total_seconds() / 3600

        result[name] = row_data

    if not result:
        return pd.DataFrame()

    df = pd.DataFrame(result).T
    df = df.reindex(columns=gate_list)
    return df


@st.cache_data
def find_rest_stops(_raw, finisher_names, _race_df):
    """
    Find contiguous speed < 2 km/h runs lasting >= 45 minutes for each finisher.
    Returns DataFrame: name, lat, lon, duration_hrs, elapsed_hrs_into_race.
    """
    rows = []
    for rider in _raw["participants"]:
        if rider["variant"] != "Race":
            continue
        name = f"{rider['first_name']} {rider['last_name']}"
        if name not in finisher_names:
            continue
        pts = rider["points"]
        if len(pts) < 2:
            continue

        rider_row = _race_df[_race_df["name"] == name]
        if rider_row.empty:
            continue
        t_start  = rider_row.iloc[0]["race_start"]
        t_finish = rider_row.iloc[0]["race_finish"]
        if pd.isna(t_start):
            continue

        df_pts = pd.DataFrame(pts)
        df_pts["ts"] = pd.to_datetime(df_pts["ts"])
        df_pts = df_pts.sort_values("ts").reset_index(drop=True)
        df_pts = df_pts[df_pts["ts"] >= t_start].reset_index(drop=True)
        if pd.notna(t_finish):
            df_pts = df_pts[df_pts["ts"] <= t_finish].reset_index(drop=True)

        if len(df_pts) < 2:
            continue

        slow_mask = df_pts["speed"] < 2
        in_stop   = False
        stop_start_idx = None

        for i in range(len(df_pts)):
            if slow_mask.iloc[i] and not in_stop:
                in_stop = True
                stop_start_idx = i
            elif not slow_mask.iloc[i] and in_stop:
                stop_end_idx = i - 1
                t0 = df_pts.loc[stop_start_idx, "ts"]
                t1 = df_pts.loc[stop_end_idx,   "ts"]
                dur_hrs = (t1 - t0).total_seconds() / 3600
                if dur_hrs >= 0.75:  # 45 minutes
                    stop_pts = df_pts.iloc[stop_start_idx:stop_end_idx + 1]
                    rows.append({
                        "name":                 name,
                        "lat":                  float(stop_pts["lat"].mean()),
                        "lon":                  float(stop_pts["lon"].mean()),
                        "duration_hrs":         round(dur_hrs, 2),
                        "elapsed_hrs_into_race": round((t0 - t_start).total_seconds() / 3600, 2),
                    })
                in_stop = False

        # Handle stop that runs to end of race window
        if in_stop and stop_start_idx is not None:
            stop_end_idx = len(df_pts) - 1
            t0 = df_pts.loc[stop_start_idx, "ts"]
            t1 = df_pts.loc[stop_end_idx,   "ts"]
            dur_hrs = (t1 - t0).total_seconds() / 3600
            if dur_hrs >= 0.75:
                stop_pts = df_pts.iloc[stop_start_idx:stop_end_idx + 1]
                rows.append({
                    "name":                 name,
                    "lat":                  float(stop_pts["lat"].mean()),
                    "lon":                  float(stop_pts["lon"].mean()),
                    "duration_hrs":         round(dur_hrs, 2),
                    "elapsed_hrs_into_race": round((t0 - t_start).total_seconds() / 3600, 2),
                })

    return pd.DataFrame(rows)


def cluster_rest_stops(rest_df, radius_m=600, gates_df=None):
    """
    Group nearby rest stops into location clusters.
    Returns one row per cluster with rider count, centroid, and rider list.
    """
    if rest_df.empty:
        return pd.DataFrame()

    def _haversine(lat1, lon1, lat2, lon2):
        R = 6371000
        phi1, phi2 = np.radians(lat1), np.radians(lat2)
        dphi = np.radians(lat2 - lat1)
        dlam = np.radians(lon2 - lon1)
        a = np.sin(dphi / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlam / 2) ** 2
        return R * 2 * np.arcsin(np.sqrt(a))

    lats = rest_df["lat"].values
    lons = rest_df["lon"].values
    cluster_ids   = np.full(len(rest_df), -1, dtype=int)
    cluster_lats  = []
    cluster_lons  = []
    cluster_sizes = []

    for i in range(len(rest_df)):
        best_cid, best_d = -1, float("inf")
        for cid in range(len(cluster_lats)):
            d = _haversine(lats[i], lons[i], cluster_lats[cid], cluster_lons[cid])
            if d < best_d:
                best_d, best_cid = d, cid
        if best_d <= radius_m:
            cluster_ids[i] = best_cid
            n = cluster_sizes[best_cid]
            cluster_lats[best_cid] = (cluster_lats[best_cid] * n + lats[i]) / (n + 1)
            cluster_lons[best_cid] = (cluster_lons[best_cid] * n + lons[i]) / (n + 1)
            cluster_sizes[best_cid] += 1
        else:
            cluster_ids[i] = len(cluster_lats)
            cluster_lats.append(lats[i])
            cluster_lons.append(lons[i])
            cluster_sizes.append(1)

    rest_df = rest_df.copy()
    rest_df["cluster"] = cluster_ids

    # Label each cluster: named locations first, then KML gates.
    def _nearest_gate_label(lat, lon):
        """Return (gate_name, km) for the closest mandatory gate."""
        if gates_df is None or gates_df.empty:
            return "", 0.0
        glats = gates_df["lat"].values
        glons = gates_df["lon"].values
        dlat  = np.radians(glats - lat)
        dlon  = np.radians(glons - lon)
        a     = np.sin(dlat / 2) ** 2 + np.cos(np.radians(lat)) * np.cos(np.radians(glats)) * np.sin(dlon / 2) ** 2
        dists = 6_371_000 * 2 * np.arcsin(np.sqrt(a.clip(0, 1)))
        idx   = int(np.argmin(dists))
        return gates_df.iloc[idx]["gate"], dists[idx] / 1000

    def _location_label(lat, lon):
        gate_name, gate_km = _nearest_gate_label(lat, lon)
        gate_str = f"~{int(round(gate_km))} km from {GATE_SHORT.get(gate_name, gate_name)}"

        # Check named locations (hotels etc.) within 800 m
        for loc_name, (loc_lat, loc_lon) in NAMED_LOCATIONS.items():
            dlat = np.radians(loc_lat - lat)
            dlon = np.radians(loc_lon - lon)
            a    = np.sin(dlat / 2) ** 2 + np.cos(np.radians(lat)) * np.cos(np.radians(loc_lat)) * np.sin(dlon / 2) ** 2
            d_km = 6_371_000 * 2 * np.arcsin(np.sqrt(max(0.0, min(1.0, a)))) / 1000
            if d_km <= 0.8:
                return f"{loc_name} · {gate_str}"

        # Fall back to gate label
        if gate_km <= 1.5:
            return gate_name
        return gate_str

    rows = []
    for cid in range(len(cluster_lats)):
        cdf = rest_df[rest_df["cluster"] == cid]
        riders = sorted(cdf["name"].unique().tolist())
        rows.append({
            "lat":         cluster_lats[cid],
            "lon":         cluster_lons[cid],
            "n_riders":    len(riders),
            "n_stops":     len(cdf),
            "avg_dur_hrs": round(cdf["duration_hrs"].mean(), 2),
            "riders":      riders,
            "riders_str":  ", ".join(r.split()[-1] for r in riders),
            "nearest_gate": _location_label(cluster_lats[cid], cluster_lons[cid]),
        })

    return pd.DataFrame(rows).sort_values("n_riders", ascending=False).reset_index(drop=True)


@st.cache_data
def build_climb_descend(_raw, finisher_names, _race_df):
    """
    For each finisher, compute average speed on climbing vs descending segments.
    Returns DataFrame: name, avg_climb_kmh, avg_descend_kmh, climb_ratio, rank.
    """
    finisher_rank = (
        _race_df[_race_df["status"] == "FINISHED"]
        .dropna(subset=["total_days"])
        .sort_values("total_days")
        .reset_index(drop=True)
    )
    finisher_rank["rank"] = range(1, len(finisher_rank) + 1)
    rank_map = dict(zip(finisher_rank["name"], finisher_rank["rank"]))

    rows = []
    for rider in _raw["participants"]:
        if rider["variant"] != "Race":
            continue
        name = f"{rider['first_name']} {rider['last_name']}"
        if name not in finisher_names:
            continue
        pts = rider["points"]
        if len(pts) < 2:
            continue

        rider_row = _race_df[_race_df["name"] == name]
        if rider_row.empty:
            continue
        t_start  = rider_row.iloc[0]["race_start"]
        t_finish = rider_row.iloc[0]["race_finish"]

        df_pts = pd.DataFrame(pts)
        df_pts["ts"] = pd.to_datetime(df_pts["ts"])
        df_pts = df_pts.sort_values("ts").reset_index(drop=True)

        if pd.notna(t_start) and pd.notna(t_finish):
            df_pts = df_pts[(df_pts["ts"] >= t_start) & (df_pts["ts"] <= t_finish)].reset_index(drop=True)
        elif pd.notna(t_start):
            df_pts = df_pts[df_pts["ts"] >= t_start].reset_index(drop=True)

        if len(df_pts) < 2:
            continue

        alts = df_pts["alt"].values.astype(float)
        alts = np.where((alts < -100) | (alts > 2500), np.nan, alts)
        alts = pd.Series(alts).ffill().bfill().values

        speeds    = df_pts["speed"].values
        odos      = df_pts["odo"].values.astype(float)
        ts_vals   = df_pts["ts"].values
        elev_diff = np.diff(alts)
        spd_pairs = speeds[:-1]
        odo_diff  = np.diff(odos)
        dt_hrs    = np.diff(ts_vals).astype("timedelta64[s]").astype(float) / 3600

        moving = spd_pairs > 2

        climb_dist = odo_diff[moving & (elev_diff > 2)].sum()
        climb_time = dt_hrs[moving & (elev_diff > 2)].sum()
        desc_dist  = odo_diff[moving & (elev_diff < -2)].sum()
        desc_time  = dt_hrs[moving & (elev_diff < -2)].sum()

        if climb_dist <= 0 or climb_time <= 0 or desc_dist <= 0 or desc_time <= 0:
            continue

        avg_climb   = round(climb_dist / climb_time,  2)
        avg_descend = round(desc_dist  / desc_time,   2)

        rows.append({
            "name":            name,
            "avg_climb_kmh":   avg_climb,
            "avg_descend_kmh": avg_descend,
            "climb_ratio":     round(avg_climb / avg_descend, 3) if avg_descend > 0 else None,
            "rank":            rank_map.get(name),
            "status":          _race_df.loc[_race_df["name"] == name, "status"].iloc[0],
        })

    return pd.DataFrame(rows)


def load_optouts(path="optouts.txt"):
    """Return set of rider names who have opted out of GPS track display."""
    try:
        lines = Path(path).read_text().splitlines()
        return {l.strip() for l in lines if l.strip() and not l.startswith("#")}
    except FileNotFoundError:
        return set()


@st.cache_data
def build_replay_data(_raw, _race_df):
    """Return (DataFrame, max_hours) where DataFrame[hour][rider] = km from start."""
    starts = _race_df["race_start"].dropna()
    if starts.empty:
        return pd.DataFrame(), 0
    race_epoch = starts.min()

    ends = _race_df["race_finish"].dropna()
    last_ts = ends.max() if not ends.empty else starts.max() + pd.Timedelta(hours=240)
    max_hours = max(1, int((last_ts - race_epoch).total_seconds() / 3600) + 1)

    result = {}
    for _, rider_row in _race_df.iterrows():
        name    = rider_row["name"]
        r_start = rider_row["race_start"]
        if pd.isna(r_start):
            continue

        pts = next(
            (r["points"] for r in _raw["participants"]
             if f"{r['first_name']} {r['last_name']}" == name),
            []
        )
        if len(pts) < 2:
            continue

        ts_h  = np.array([(pd.Timestamp(p["ts"]) - race_epoch).total_seconds() / 3600
                           for p in pts])
        odo   = np.array([p["odo"] for p in pts])
        order = np.argsort(ts_h)
        ts_h, odo = ts_h[order], odo[order]

        rider_start_h = (r_start - race_epoch).total_seconds() / 3600
        odo_at_start  = float(np.interp(rider_start_h, ts_h, odo))

        hours      = np.arange(0, max_hours + 1, dtype=float)
        odo_interp = np.interp(hours, ts_h, odo, left=odo_at_start, right=odo[-1])
        km         = (odo_interp - odo_at_start).clip(min=0)
        km[hours < rider_start_h] = 0.0

        result[name] = km

    if not result:
        return pd.DataFrame(), 0
    return pd.DataFrame(result, index=range(max_hours + 1)), max_hours


@st.cache_data
def build_gates_replay_data(_arrivals_df, _race_df, max_hours):
    """Return DataFrame[hour][rider] = gates hit by that race hour."""
    starts = _race_df["race_start"].dropna()
    if starts.empty or _arrivals_df.empty:
        return pd.DataFrame()
    race_epoch = starts.min()

    result = {}
    for name in _arrivals_df.index:
        row = _race_df[_race_df["name"] == name]
        if row.empty:
            continue
        r_start = row.iloc[0]["race_start"]
        if pd.isna(r_start):
            continue
        rider_start_h = (r_start - race_epoch).total_seconds() / 3600
        gate_arrivals = _arrivals_df.loc[name].dropna()

        counts = []
        for h in range(max_hours + 1):
            rider_elapsed = h - rider_start_h
            counts.append(0 if rider_elapsed < 0 else int((gate_arrivals <= rider_elapsed).sum()))
        result[name] = counts

    return pd.DataFrame(result, index=range(max_hours + 1))


# ── Load data ─────────────────────────────────────────────────────────────────

raw                = load_raw()
gates              = load_gates()
race_df, gate_cols = build_race_df(raw, gates)
adventure_df       = build_adventure_df(raw)
adv_route          = load_adventure_route()
visit_order_df     = build_gate_visit_order(raw, gates)
optouts            = load_optouts()
replay_df, max_replay_hours = build_replay_data(raw, race_df)

# ── Session state defaults ────────────────────────────────────────────────────

if "status_filter" not in st.session_state:
    st.session_state["status_filter"] = ["FINISHED", "PARTICIPANT"]
if "show_adventure" not in st.session_state:
    st.session_state["show_adventure"] = False
if "replay_t" not in st.session_state:
    st.session_state["replay_t"] = 0
if "replay_playing" not in st.session_state:
    st.session_state["replay_playing"] = False
if "replay_speed" not in st.session_state:
    st.session_state["replay_speed"] = 4

_sf0   = st.session_state["status_filter"] or ["FINISHED", "PARTICIPANT"]
_pool0 = sorted(race_df[race_df["status"].isin(_sf0)]["name"].tolist()) or sorted(race_df["name"].tolist())
if st.session_state.get("show_adventure"):
    _pool0 = sorted(_pool0 + adventure_df["name"].tolist())
_default_rider = next((r for r in ("Adam Bialek", "Jason Vail") if r in _pool0), _pool0[0])
if "selected_rider" not in st.session_state or st.session_state["selected_rider"] not in _pool0:
    st.session_state["selected_rider"] = _default_rider

# ── Sidebar ───────────────────────────────────────────────────────────────────

with st.sidebar:
    hero = Path("assets/gate-photos/via-race.png")
    if hero.exists():
        st.image(str(hero), use_container_width=True)
    elif Path("icon-192.png").exists():
        st.image("icon-192.png", width=72)
    st.title("VIA Race III")
    st.caption("Ultima Thule · NL → NO · ~4,000 km")
    st.divider()
    st.checkbox(
        f"Include Adventure Riders ({len(adventure_df)})",
        key="show_adventure",
        help="Adventure riders follow a different route. When enabled they appear in Rider Profile and Route Map.",
    )
    st.divider()
    _sb_pool = sorted(race_df[race_df["status"].isin(_sf0)]["name"].tolist()) or sorted(race_df["name"].tolist())
    if st.session_state.get("show_adventure"):
        _sb_pool = sorted(_sb_pool + adventure_df["name"].tolist())
    if st.session_state.get("selected_rider") not in _sb_pool:
        st.session_state["selected_rider"] = _sb_pool[0]
    st.selectbox(
        "Rider",
        _sb_pool,
        key="selected_rider",
        help=(
            "Drives 🚴 Rider Profile, the per-rider view in 📋 Gate Order, "
            "and the default selection in 🗺️ Route Map."
        ),
    )
    st.divider()
    col_a, col_b = st.columns(2)
    col_a.metric("Riders", len(race_df))
    col_b.metric("Finishers", (race_df["status"] == "FINISHED").sum())
    col_a.metric("Participants", (race_df["status"] == "PARTICIPANT").sum())

_sf          = st.session_state["status_filter"] or ["FINISHED", "PARTICIPANT"]
filtered_df  = race_df[race_df["status"].isin(_sf)]
selected_rider = st.session_state["selected_rider"]
finisher_names   = race_df[race_df["status"] == "FINISHED"]["name"].tolist()
all_rider_names  = race_df["name"].tolist()
arrivals_all     = build_gate_arrivals(raw, gates, all_rider_names)
gates_replay_df  = build_gates_replay_data(arrivals_all, race_df, max_replay_hours)

# ── Tabs ──────────────────────────────────────────────────────────────────────

tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8, tab9, tab10, tab11, tab12 = st.tabs([
    "🏆 Leaderboard",
    "🚴 Rider Profile",
    "✅ Gate Compliance",
    "🗺️ Route Map",
    "📋 Gate Order",
    "⚡ Segments",
    "📐 Route Efficiency",
    "🌍 Route Heatmap",
    "↩️ Gate Revisits",
    "🏁 Race Positions",
    "💤 Rest Locations",
    "⛰️ Climb vs Descend",
])

# ── TAB 1: Leaderboard ────────────────────────────────────────────────────────

with tab1:
    # ── Status filter (persists via session_state) ────────────────────────────
    st.multiselect(
        "Status filter",
        options=["FINISHED", "PARTICIPANT"],
        key="status_filter",
        help=(
            "Filters the ✅ Gate Compliance matrix and the 🗺️ Route Map rider list. "
            "The 🏆 Leaderboard, ⚡ Segments, and 📋 Gate Order tabs always show "
            "finishers only and are unaffected by this filter."
        ),
    )
    st.divider()

    st.subheader("Finisher Leaderboard — Elapsed Race Time")

    finishers = race_df[race_df["status"] == "FINISHED"].copy()
    finishers["elapsed_hrs"] = finishers["total_days"] * 24
    finishers["rest_hrs"]    = finishers["elapsed_hrs"] - finishers["ride_time_hrs"]
    finishers = finishers.sort_values("elapsed_hrs", ascending=True).reset_index(drop=True)
    finishers["rank"]  = range(1, len(finishers) + 1)
    finishers["label"] = finishers.apply(lambda r: f"#{int(r['rank'])}  {r['name']}", axis=1)

    fig_lb = go.Figure()
    fig_lb.add_trace(go.Bar(
        y=finishers["label"],
        x=finishers["ride_time_hrs"],
        orientation="h",
        name="Riding",
        marker_color="#3498db",
        customdata=finishers[[
            "name", "total_days", "ride_time_hrs",
            "total_dist_km", "elev_gain_m", "avg_speed_kmh",
        ]].values,
        hovertemplate=(
            "<b>%{customdata[0]}</b><br>"
            "Elapsed: %{customdata[1]:.1f} days<br>"
            "Riding: %{customdata[2]:.1f} hrs<br>"
            "Distance: %{customdata[3]:,.0f} km<br>"
            "Elevation gain: %{customdata[4]:,.0f} m<br>"
            "Avg speed: %{customdata[5]:.1f} km/h"
            "<extra></extra>"
        ),
    ))
    fig_lb.add_trace(go.Bar(
        y=finishers["label"],
        x=finishers["rest_hrs"],
        orientation="h",
        name="Rest / Sleep",
        marker_color="#5d6d7e",
        hovertemplate="Rest: %{x:.1f} hrs<extra></extra>",
    ))

    for _, row in finishers.iterrows():
        fig_lb.add_annotation(
            y=row["label"], x=row["elapsed_hrs"] + 1.5,
            text=f"{row['total_days']:.1f}d",
            showarrow=False, xanchor="left",
            font=dict(size=10, color="#cccccc"),
        )

    max_hrs = finishers["elapsed_hrs"].max()
    fig_lb.update_layout(
        barmode="stack",
        xaxis=dict(
            tickvals=list(range(0, int(max_hrs) + 50, 48)),
            ticktext=[f"{v // 24}d" for v in range(0, int(max_hrs) + 50, 48)],
            title="Elapsed Time",
        ),
        yaxis=dict(
            categoryorder="array",
            categoryarray=finishers["label"].tolist()[::-1],
        ),
        legend=dict(orientation="h", x=0.4, xanchor="center", y=-0.06),
        height=750,
        template="plotly_dark",
        margin=dict(l=220, r=80, t=20, b=40),
    )
    st.plotly_chart(fig_lb, use_container_width=True)

    st.divider()
    st.subheader("Participants — Distance Covered")

    parts = race_df[race_df["status"] == "PARTICIPANT"].copy()
    parts = parts.sort_values(
        ["gates_hit", "total_dist_km"], ascending=[False, False]
    ).reset_index(drop=True)
    parts["label"] = parts.apply(
        lambda r: f"{r['name']}  ·  {int(r['gates_hit'])}/19 gates", axis=1
    )

    fig_parts = go.Figure()
    fig_parts.add_trace(go.Bar(
        y=parts["label"],
        x=parts["total_dist_km"],
        orientation="h",
        name="Distance",
        marker_color="#e67e22",
        customdata=parts[[
            "name", "gates_hit", "total_dist_km", "elev_gain_m", "avg_speed_kmh",
        ]].values,
        hovertemplate=(
            "<b>%{customdata[0]}</b><br>"
            "Gates: %{customdata[1]:.0f}/19<br>"
            "Distance: %{customdata[2]:,.0f} km<br>"
            "Elevation gain: %{customdata[3]:,.0f} m<br>"
            "Avg speed: %{customdata[4]:.1f} km/h"
            "<extra></extra>"
        ),
    ))

    for _, row in parts.iterrows():
        if row["total_dist_km"]:
            fig_parts.add_annotation(
                y=row["label"], x=row["total_dist_km"] + 15,
                text=f"{row['total_dist_km']:,.0f} km",
                showarrow=False, xanchor="left",
                font=dict(size=10, color="#cccccc"),
            )

    fig_parts.update_layout(
        xaxis=dict(title="Distance (km)"),
        yaxis=dict(
            categoryorder="array",
            categoryarray=parts["label"].tolist()[::-1],
        ),
        height=max(400, len(parts) * 28),
        template="plotly_dark",
        margin=dict(l=260, r=100, t=20, b=40),
        showlegend=False,
    )
    st.plotly_chart(fig_parts, use_container_width=True)
    st.caption("ℹ️ The Madcap.cc tracker may undercount total distance by ~10%. For more accurate figures, consult your personal GPS device or head unit data.")


# ── TAB 2: Rider Profile ──────────────────────────────────────────────────────

with tab2:
    if not st.session_state.get("show_adventure") and not adventure_df.empty:
        st.info(
            f"Adventure riders are not shown. Enable **Include Adventure Riders** in the sidebar to view their profiles.",
            icon="🧭",
        )
    _is_adventure = selected_rider not in race_df["name"].values
    if _is_adventure:
        rider_row = adventure_df[adventure_df["name"] == selected_rider].iloc[0]
    else:
        rider_row = race_df[race_df["name"] == selected_rider].iloc[0]
    track = get_rider_track(raw, selected_rider)

    st.subheader(f"{selected_rider}  ·  Bib {rider_row['bib']}")

    # KPI cards
    if _is_adventure:
        c1, c2, c3 = st.columns(3)
        c1.metric("Status", "Adventure")
        c2.metric("Distance", f"{rider_row['total_dist_km']:,.0f} km" if rider_row["total_dist_km"] else "—")
        c3.metric("Avg Speed", f"{rider_row['avg_speed_kmh']:.1f} km/h" if rider_row.get("avg_speed_kmh") else "—")
    else:
        c1, c2, c3, c4, c5, c6 = st.columns(6)
        c1.metric("Status", rider_row["status"])
        c2.metric("Gates Hit", f"{int(rider_row['gates_hit'])}/19")
        c3.metric("Distance", f"{rider_row['total_dist_km']:,.0f} km" if rider_row["total_dist_km"] else "—")
        c4.metric("Elevation", f"{rider_row['elev_gain_m']:,.0f} m" if rider_row["elev_gain_m"] else "—")
        c5.metric("Elapsed", f"{rider_row['total_days']:.1f} d" if rider_row["total_days"] else "—")
        c6.metric("Avg Speed", f"{rider_row['avg_speed_kmh']:.1f} km/h" if rider_row["avg_speed_kmh"] else "—")
    st.caption("ℹ️ The Madcap.cc tracker may undercount total distance by ~10%. For more accurate figures, consult your personal GPS device or head unit data.")

    st.divider()

    if selected_rider in optouts:
        st.info("GPS track data for this rider is not displayed at their request.")
    elif not track.empty:
        # Clip to race window (adventure riders have no start/finish times)
        t_start  = rider_row.get("race_start")  if not _is_adventure else None
        t_finish = rider_row.get("race_finish") if not _is_adventure else None
        if t_start is not None and t_finish is not None and pd.notna(t_start) and pd.notna(t_finish):
            track_race = track[(track["ts"] >= t_start) & (track["ts"] <= t_finish)].copy()
        else:
            track_race = track.copy()

        # Downsample for chart performance
        if len(track_race) > 600:
            idx = np.round(np.linspace(0, len(track_race) - 1, 600)).astype(int)
            track_plot = track_race.iloc[idx].copy()
        else:
            track_plot = track_race.copy()

        track_plot["speed_smooth"] = track_plot["speed"].rolling(8,  min_periods=1).mean()
        track_plot["speed_trend"]  = track_plot["speed"].rolling(60, min_periods=1).mean()
        track_plot["alt_clean"]    = track_plot["alt"].clip(-100, 2500)
        track_plot["alt_smooth"]   = track_plot["alt_clean"].rolling(8, min_periods=1).mean()

        fig_combined = go.Figure()

        # Elevation — filled area on secondary y-axis (drawn first so it sits behind)
        fig_combined.add_trace(go.Scatter(
            x=track_plot["ts"],
            y=track_plot["alt_smooth"],
            name="Elevation",
            fill="tozeroy",
            fillcolor="rgba(46,204,113,0.12)",
            line=dict(color="#2ecc71", width=1),
            yaxis="y2",
            hovertemplate="Elev: %{y:.0f} m<extra></extra>",
        ))

        # Speed line
        fig_combined.add_trace(go.Scatter(
            x=track_plot["ts"],
            y=track_plot["speed_smooth"],
            name="Speed",
            line=dict(color="#3498db", width=1.5),
            hovertemplate="Speed: %{y:.1f} km/h<extra></extra>",
        ))

        # Speed trend line (60-point rolling — smooths short stops and sprints)
        fig_combined.add_trace(go.Scatter(
            x=track_plot["ts"],
            y=track_plot["speed_trend"],
            name="Speed trend",
            line=dict(color="#f39c12", width=2.5),
            hovertemplate="Trend: %{y:.1f} km/h<extra></extra>",
        ))

        fig_combined.update_layout(
            title="Speed & Elevation",
            template="plotly_dark",
            yaxis=dict(title="Speed (km/h)", side="left"),
            yaxis2=dict(
                title="Elevation (m)", side="right",
                overlaying="y", showgrid=False,
            ),
            legend=dict(orientation="h", y=-0.15, x=0.5, xanchor="center"),
            hovermode="x unified",
            margin=dict(t=40, b=60),
            height=320,
        )
        st.plotly_chart(fig_combined, use_container_width=True)

        # Gate table — race riders only
        if not _is_adventure:
            st.subheader("Gate Compliance")
            gate_rows = []
            for g in gate_cols:
                dist = rider_row.get(g)
                hit  = dist is not None and dist <= RADIUS_M
                gate_rows.append({
                    "Gate":             g,
                    "Closest Approach": f"{dist:,.0f} m" if dist is not None else "—",
                    "Result":           "✅  Hit" if hit else "❌  Missed",
                })
            st.dataframe(
                pd.DataFrame(gate_rows),
                hide_index=True,
                use_container_width=True,
                column_config={"Result": st.column_config.TextColumn(width="small")},
            )

    else:
        st.info("No GPS tracking data available for this rider.")

    # ── Participant context block ─────────────────────────────────────────────
    if not _is_adventure and rider_row["status"] == "PARTICIPANT":
        st.divider()
        st.subheader("Race Context")

        # Last gate reached (by route order)
        gates_hit_list = [g for g in gate_cols if pd.notna(rider_row.get(g)) and rider_row.get(g) <= RADIUS_M]
        last_gate      = gates_hit_list[-1] if gates_hit_list else None
        last_gate_idx  = gate_cols.index(last_gate) + 1 if last_gate else 0

        # Position at last gate among all riders
        pos_at_last = None
        if last_gate and not arrivals_all.empty and last_gate in arrivals_all.columns:
            col_data     = arrivals_all[last_gate].dropna()
            if selected_rider in col_data.index:
                pos_at_last  = int(col_data.rank(method="min")[selected_rider])
                n_at_gate    = len(col_data)

        pc1, pc2, pc3 = st.columns(3)
        pc1.metric("Last Gate Reached", f"{GATE_SHORT.get(last_gate, last_gate) if last_gate else '—'}")
        pc2.metric("Gate Number", f"{last_gate_idx}/19" if last_gate else "—")
        pc3.metric(
            "Position at Last Gate",
            f"#{pos_at_last} of {n_at_gate}" if pos_at_last is not None else "—",
        )

        # Speed vs finisher distribution
        fin_speeds = race_df[race_df["status"] == "FINISHED"]["avg_speed_kmh"].dropna()
        my_speed   = rider_row.get("avg_speed_kmh")
        if my_speed and not fin_speeds.empty:
            st.markdown("**Avg Moving Speed vs. Finisher Field**")
            pct_rank = int((fin_speeds < my_speed).sum() / len(fin_speeds) * 100)
            fig_spd_dist = go.Figure()
            fig_spd_dist.add_trace(go.Histogram(
                x=fin_speeds,
                nbinsx=20,
                name="Finishers",
                marker_color="#3498db",
                opacity=0.7,
            ))
            fig_spd_dist.add_vline(
                x=my_speed,
                line_color="#e67e22",
                line_width=2,
                annotation_text=f"{selected_rider.split()[-1]} ({my_speed:.1f} km/h · faster than {pct_rank}% of finishers)",
                annotation_position="top right",
                annotation_font_color="#e67e22",
            )
            fig_spd_dist.update_layout(
                xaxis_title="Avg Moving Speed (km/h)",
                yaxis_title="Finisher count",
                height=260,
                template="plotly_dark",
                showlegend=False,
                margin=dict(l=50, r=20, t=30, b=40),
            )
            st.plotly_chart(fig_spd_dist, use_container_width=True)

# ── TAB 3: Gate Compliance ────────────────────────────────────────────────────

with tab3:
    st.subheader("Gate Compliance Matrix — All Race Riders")
    st.caption(f"Detection radius: {RADIUS_M:,} m  ·  Green = hit, Red = missed, Grey = no data")

    # Sort by gates_hit desc, then name
    matrix_df = filtered_df.sort_values(
        ["gates_hit", "status"], ascending=[False, True]
    ).reset_index(drop=True)

    # Build numeric matrix: 1=hit, 0=miss, NaN=no data
    hit_matrix = pd.DataFrame(index=matrix_df["name"])
    for g in gate_cols:
        hit_matrix[g] = matrix_df[g].apply(
            lambda d: 1.0 if (d is not None and d <= RADIUS_M)
            else (np.nan if d is None else 0.0)
        ).values

    # Row labels with status
    hit_matrix.index = (
        matrix_df["name"] + "  [" + matrix_df["status"] + "]  "
        + matrix_df["gates_hit"].astype(str) + "/19"
    )

    fig_heat = px.imshow(
        hit_matrix,
        color_continuous_scale=[
            [0.0, "#c0392b"],
            [0.5, "#c0392b"],
            [0.5, "#27ae60"],
            [1.0, "#27ae60"],
        ],
        range_color=[0, 1],
        aspect="auto",
        template="plotly_dark",
    )
    fig_heat.update_coloraxes(showscale=False)
    fig_heat.update_layout(
        height=max(500, len(hit_matrix) * 20 + 120),
        xaxis=dict(tickangle=-40, tickfont=dict(size=10)),
        yaxis=dict(tickfont=dict(size=9)),
        margin=dict(l=220, t=20, b=120),
    )
    fig_heat.update_traces(
        hovertemplate="Rider: %{y}<br>Gate: %{x}<br>Result: %{z}<extra></extra>"
    )
    st.plotly_chart(fig_heat, use_container_width=True)

# ── TAB 4: Route Map ──────────────────────────────────────────────────────────

with tab4:
    st.subheader("GPS Route Map")

    if not st.session_state.get("show_adventure") and not adventure_df.empty:
        st.info(
            f"Adventure riders are not shown. Enable **Include Adventure Riders** in the sidebar to add them to the map.",
            icon="🧭",
        )

    map_col1, map_col2 = st.columns([3, 1])
    with map_col2:
        _race_map_options = sorted(filtered_df["name"].tolist())
        _adv_map_options  = sorted(adventure_df["name"].tolist()) if st.session_state.get("show_adventure") else []
        map_options = _race_map_options + _adv_map_options

        # Purge stale session state values whenever the options list changes
        # (e.g. user changes the status filter, removing a previously-selected rider)
        _MAP_KEY = "map_riders_select"
        if _MAP_KEY in st.session_state:
            clean = [r for r in st.session_state[_MAP_KEY] if r in map_options]
            if clean != st.session_state[_MAP_KEY]:
                st.session_state[_MAP_KEY] = clean

        map_riders = st.multiselect(
            "Riders to display (max 5)",
            options=map_options,
            default=[selected_rider] if selected_rider in _race_map_options else _race_map_options[:1],
            key=_MAP_KEY,
            max_selections=5,
        )
        show_gates     = st.toggle("Show mandatory gates", value=True)
        show_adv_route = st.toggle(
            "Show Adventure route", value=st.session_state.get("show_adventure", False),
            disabled=adv_route.empty,
        )
        max_pts    = st.slider("Track resolution (points per rider)", 100, 500, 250, step=50)

    with map_col1:
        fig_map = go.Figure()

        for i, rname in enumerate(map_riders):
            if rname in optouts:
                continue
            track = get_rider_track(raw, rname)
            if track.empty:
                continue
            _rs = race_df[race_df["name"] == rname]["status"]
            if len(_rs):
                r_status = _rs.values[0]
            else:
                _as = adventure_df[adventure_df["name"] == rname]["status"]
                r_status = _as.values[0] if len(_as) else "ADVENTURE"
            color    = RIDER_PALETTE[i % len(RIDER_PALETTE)]

            if len(track) > max_pts:
                idx   = np.round(np.linspace(0, len(track) - 1, max_pts)).astype(int)
                track = track.iloc[idx]

            track_plot = break_gaps(track)
            fig_map.add_trace(go.Scattermap(
                lat=track_plot["lat"], lon=track_plot["lon"],
                mode="lines",
                line=dict(color=color, width=2.5),
                name=f"{rname} ({r_status})",
                hoverinfo="name",
            ))
            add_direction_arrows(fig_map, track)

        if show_adv_route and not adv_route.empty:
            fig_map.add_trace(go.Scattermap(
                lat=adv_route["lat"], lon=adv_route["lon"],
                mode="lines",
                line=dict(color=STATUS_COLORS["ADVENTURE"], width=1.5, dash="dot"),
                name="Adventure Route (planned)",
                hoverinfo="name",
                opacity=0.7,
            ))

        if show_gates:
            fig_map.add_trace(go.Scattermap(
                lat=gates["lat"], lon=gates["lon"],
                mode="markers+text",
                marker=dict(size=10, color="#f39c12"),
                text=gates["gate"],
                textposition="top right",
                name="Mandatory Gates",
                hovertext=gates["gate"],
                hoverinfo="text",
            ))

        fig_map.update_layout(
            map_style="open-street-map",
            map=dict(center=dict(lat=58, lon=9), zoom=4),
            height=580,
            template="plotly_dark",
            margin=dict(l=0, r=0, t=0, b=0),
            legend=dict(
                bgcolor="rgba(20,20,20,0.7)",
                bordercolor="#444",
                borderwidth=1,
                font=dict(size=10),
            ),
        )
        st.plotly_chart(fig_map, use_container_width=True)

# ── TAB 5: Gate Order ─────────────────────────────────────────────────────────

with tab5:
    st.subheader("Gate Visit Order")
    st.caption(
        "🔵 Ordered — must be visited in sequence (Start → Brocken → Fredriksten → Suleskard)  "
        "·  🟡 Refuge — required, any time (Botn Fjellstue)  "
        "·  ⚪ Free — any order"
    )

    # ── Per-rider sequence ────────────────────────────────────────────────────
    st.markdown(f"#### {selected_rider} — Gate Sequence")

    rider_visits = visit_order_df[visit_order_df["name"] == selected_rider].copy()

    if rider_visits.empty:
        st.info("No gate visit data available for this rider.")
    else:
        rider_visits = rider_visits.sort_values("visit_order").reset_index(drop=True)

        # Leg time = time since previous gate
        rider_visits["leg_time"] = rider_visits["visited_at"].diff()
        rider_visits["leg_hrs"]  = rider_visits["leg_time"].dt.total_seconds() / 3600

        table_rows = []
        for _, r in rider_visits.iterrows():
            leg_str = (
                f"{int(r['leg_hrs'] // 24)}d {int(r['leg_hrs'] % 24)}h"
                if pd.notna(r["leg_hrs"]) and r["leg_hrs"] >= 24
                else f"{r['leg_hrs']:.1f} hrs"
                if pd.notna(r["leg_hrs"])
                else "—"
            )
            table_rows.append({
                "Stop #":      int(r["visit_order"]),
                "Gate":        r["gate"],
                "Type":        gate_type_label(r["gate"]),
                "Visited At":  r["visited_at"].strftime("%d %b  %H:%M"),
                "Leg Time":    leg_str,
            })

        st.dataframe(
            pd.DataFrame(table_rows),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Stop #":     st.column_config.NumberColumn(width="small"),
                "Type":       st.column_config.TextColumn(width="small"),
                "Leg Time":   st.column_config.TextColumn(width="small"),
                "Visited At": st.column_config.TextColumn(width="medium"),
            },
        )

    st.divider()

    # ── Gate order popularity ─────────────────────────────────────────────────
    gate_short = {
        "De Proloog, Amerongen": "Start",
        "Brocken":               "Brocken",
        "Fredriksten fortress":  "Fredriksten",
        "Botn Fjellstue":        "Botn 🟡",
        "Suleskard":             "Suleskard",
        "Lysebotn":              "Lysebotn",
        "Vøringfossen":          "Vøringfossen",
        "Sognefjellet":          "Sognefjellet",
        "Gaularfjellet":         "Gaularfjellet",
        "Strynefjellsveg":       "Strynefjell",
        "Borgund Stavkyrkje":    "Borgund",
        "Urnes stavkyrkje":      "Urnes",
        "Lom Stavkyrkje":        "Lom",
        "Svøufallet":            "Svøufallet",
        "Atlantic road":         "Atlantic Rd",
        "Trollstigen":           "Trollstigen",
        "Dalsnibba":             "Dalsnibba",
        "Vestkapp":              "Vestkapp",
        "Volda":                 "Volda",
    }

    finisher_names_ordered = (
        race_df[race_df["status"] == "FINISHED"]
        .sort_values("total_days")["name"]
        .tolist()
    )

    consensus, pop_pivot, n_fin = build_gate_popularity(
        visit_order_df, finisher_names_ordered, gate_cols, gate_short
    )

    col_left, col_right = st.columns([1, 2])

    # Consensus table
    with col_left:
        st.markdown("#### Consensus Route")
        st.caption("Most common gate visited at each stop across all finishers.")

        def gate_type_tag(gate):
            if gate in ORDERED_GATES:
                return "🔵"
            if gate == REFUGE_GATE:
                return "🟡"
            return "⚪"

        con_rows = []
        for _, r in consensus.iterrows():
            con_rows.append({
                "Stop": int(r["stop"]),
                " ":    gate_type_tag(r["gate"]),
                "Gate": gate_short.get(r["gate"], r["gate"]),
                "Riders": f"{int(r['count'])}/{n_fin}",
                "%": f"{r['pct']}%",
            })
        st.dataframe(
            pd.DataFrame(con_rows),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Stop":   st.column_config.NumberColumn(width="small"),
                " ":      st.column_config.TextColumn(width="small"),
                "Riders": st.column_config.TextColumn(width="small"),
                "%":      st.column_config.TextColumn(width="small"),
            },
        )

    # Popularity heatmap
    with col_right:
        st.markdown("#### Stop × Gate Popularity")
        st.caption(
            "How many of the 32 finishers visited each gate at each stop. "
            "Darker = more riders. Bright diagonal = high consensus."
        )
        fig_pop = px.imshow(
            pop_pivot,
            text_auto=True,
            color_continuous_scale="Blues",
            range_color=[0, n_fin],
            aspect="auto",
            labels=dict(x="Gate", y="Stop #", color="Riders"),
            template="plotly_dark",
        )
        fig_pop.update_coloraxes(showscale=False)
        fig_pop.update_traces(
            textfont=dict(size=8),
            hovertemplate="Stop %{y} · %{x}<br>%{z} riders<extra></extra>",
        )
        fig_pop.update_layout(
            height=560,
            xaxis=dict(tickangle=-40, tickfont=dict(size=9), side="top"),
            yaxis=dict(tickfont=dict(size=9), autorange="reversed"),
            margin=dict(l=40, r=20, t=120, b=20),
        )
        st.plotly_chart(fig_pop, use_container_width=True)

    st.divider()

    # ── All-finisher visit order comparison ───────────────────────────────────
    st.markdown("#### All Finishers — Individual Gate Visit Order")
    st.caption("Numbers show each rider's visit sequence (1 = first gate reached). Colour = position — earlier is darker.")

    pivot = (
        visit_order_df[visit_order_df["name"].isin(finisher_names_ordered)]
        .pivot(index="name", columns="gate", values="visit_order")
        .reindex(index=finisher_names_ordered, columns=gate_cols)
    )
    pivot.columns = [gate_short.get(c, c) for c in pivot.columns]
    pivot.index   = [f"#{i+1}  {n}" for i, n in enumerate(finisher_names_ordered)]

    fig_ord = px.imshow(
        pivot,
        text_auto=True,
        color_continuous_scale="Blues",
        range_color=[1, 19],
        aspect="auto",
        template="plotly_dark",
    )
    fig_ord.update_coloraxes(showscale=False)
    fig_ord.update_traces(
        textfont=dict(size=9),
        hovertemplate="Rider: %{y}<br>Gate: %{x}<br>Visit order: %{z}<extra></extra>",
    )
    fig_ord.update_layout(
        height=max(500, len(finisher_names_ordered) * 22 + 140),
        xaxis=dict(tickangle=-40, tickfont=dict(size=10), side="top"),
        yaxis=dict(tickfont=dict(size=9)),
        margin=dict(l=200, t=120, b=20),
    )
    st.plotly_chart(fig_ord, use_container_width=True)

# ── TAB 6: Segments ───────────────────────────────────────────────────────────

with tab6:
    st.subheader("Gate-to-Gate Segment Analysis")
    st.caption("Avg speed (km/h) per leg = GPS odometer distance ÷ elapsed time · legs shared by >5 finishers · hover for rider details")

    finisher_names_seg = (
        race_df[race_df["status"] == "FINISHED"]
        .sort_values("total_days")["name"]
        .tolist()
    )
    df_segs, leg_summary = build_segments(raw, visit_order_df, gates, finisher_names_seg)

    # Append selected rider's segments if they're a participant (not already in df_segs)
    if selected_rider not in set(df_segs["rider"]):
        try:
            _pr = next(
                r for r in raw["participants"]
                if f"{r['first_name']} {r['last_name']}" == selected_rider
            )
            _pts    = _pr["points"]
            _ts     = pd.to_datetime([p["ts"] for p in _pts])
            _odo    = np.array([p["odo"] for p in _pts])
            _visits = (
                visit_order_df[visit_order_df["name"] == selected_rider]
                .sort_values("visit_order").reset_index(drop=True)
            )
            _common_legs = set(df_segs["leg"].unique())
            _extra = []
            for _i in range(len(_visits) - 1):
                _g_from = _visits.loc[_i,   "gate"]
                _g_to   = _visits.loc[_i+1, "gate"]
                _leg    = GATE_SHORT.get(_g_from, _g_from) + " → " + GATE_SHORT.get(_g_to, _g_to)
                if _leg not in _common_legs:
                    continue
                _t_from  = _visits.loc[_i,   "visited_at"]
                _t_to    = _visits.loc[_i+1, "visited_at"]
                _elapsed = (_t_to - _t_from).total_seconds() / 3600
                _odos    = _odo[(_ts >= _t_from) & (_ts <= _t_to)]
                if len(_odos) >= 2 and _elapsed > 0:
                    _avg = round(float(_odos[-1] - _odos[0]) / _elapsed, 1)
                else:
                    _avg = None
                _extra.append({
                    "rider": selected_rider, "from_gate": _g_from, "to_gate": _g_to,
                    "elapsed_hrs": round(_elapsed, 2), "avg_speed_kmh": _avg, "leg": _leg,
                })
            if _extra:
                df_segs = pd.concat([df_segs, pd.DataFrame(_extra)], ignore_index=True)
        except StopIteration:
            pass

    leg_order = leg_summary["leg"].tolist()

    # ── Interactive strip chart ───────────────────────────────────────────────
    fast_map = dict(zip(leg_summary["leg"], leg_summary["fast_rider"]))
    slow_map = dict(zip(leg_summary["leg"], leg_summary["slow_rider"]))
    med_map  = dict(zip(leg_summary["leg"], leg_summary["median_speed"]))

    fig_seg = go.Figure()

    for _, row in df_segs.dropna(subset=["avg_speed_kmh"]).iterrows():
        is_selected = row["rider"] == selected_rider
        is_fast     = row["rider"] == fast_map.get(row["leg"])
        is_slow     = row["rider"] == slow_map.get(row["leg"])
        if is_selected:
            color, size, symbol = "#f1c40f", 13, "diamond"
        elif is_fast:
            color, size, symbol = "#e74c3c", 12, "star"
        elif is_slow:
            color, size, symbol = "#3498db", 12, "square"
        else:
            color, size, symbol = "rgba(160,160,160,0.5)", 7, "circle"

        fig_seg.add_trace(go.Scatter(
            x=[row["avg_speed_kmh"]],
            y=[row["leg"]],
            mode="markers",
            marker=dict(color=color, size=size, symbol=symbol,
                        line=dict(width=1, color="rgba(255,255,255,0.2)")),
            showlegend=False,
            hovertemplate=(
                f"<b>{row['rider']}</b><br>"
                f"Leg: {row['leg']}<br>"
                f"Avg speed: {row['avg_speed_kmh']} km/h<br>"
                f"Elapsed: {row['elapsed_hrs']:.1f} h"
                "<extra></extra>"
            ),
        ))

    # Median ticks
    for leg, med in med_map.items():
        fig_seg.add_trace(go.Scatter(
            x=[med], y=[leg], mode="markers",
            marker=dict(color="#f39c12", size=14, symbol="line-ns",
                        line=dict(width=3, color="#f39c12")),
            showlegend=False,
            hovertemplate=f"Median: {med:.1f} km/h<extra></extra>",
        ))

    # Legend traces
    fig_seg.add_trace(go.Scatter(x=[None], y=[None], mode="markers",
        marker=dict(color="#f1c40f", size=11, symbol="diamond"), name=selected_rider))
    fig_seg.add_trace(go.Scatter(x=[None], y=[None], mode="markers",
        marker=dict(color="#e74c3c", size=10, symbol="star"), name="Fastest on leg"))
    fig_seg.add_trace(go.Scatter(x=[None], y=[None], mode="markers",
        marker=dict(color="#3498db", size=10, symbol="square"), name="Slowest on leg"))
    fig_seg.add_trace(go.Scatter(x=[None], y=[None], mode="markers",
        marker=dict(color="#f39c12", size=12, symbol="line-ns",
                    line=dict(width=3, color="#f39c12")), name="Median"))

    fig_seg.update_layout(
        xaxis_title="Avg Moving Speed (km/h)",
        yaxis=dict(
            categoryorder="array",
            categoryarray=leg_order[::-1],
            tickfont=dict(size=11),
        ),
        legend=dict(orientation="h", y=-0.12, x=0.5, xanchor="center"),
        height=max(520, len(leg_order) * 32 + 100),
        template="plotly_dark",
        margin=dict(l=180, r=40, t=20, b=60),
    )
    st.plotly_chart(fig_seg, use_container_width=True)

    # ── Summary table ─────────────────────────────────────────────────────────
    st.subheader("Leg Summary")
    tbl = leg_summary[[
        "leg", "n_riders", "median_speed", "min_speed", "max_speed",
        "fast_rider", "fast_kmh",
    ]].copy()
    tbl.columns = [
        "Leg", "Riders", "Median (km/h)", "Min (km/h)", "Max (km/h)",
        "Fastest Rider", "Fast (km/h)",
    ]
    tbl["Median (km/h)"] = tbl["Median (km/h)"].round(1)
    st.dataframe(tbl, hide_index=True, use_container_width=True)

    # ── Top 5 per leg ─────────────────────────────────────────────────────────
    st.subheader("Top 5 Per Leg")
    _leg_idx = {l: i for i, l in enumerate(leg_order)}
    top5 = (
        df_segs.dropna(subset=["avg_speed_kmh"])
        .sort_values(["leg", "avg_speed_kmh"], ascending=[True, False])
        .copy()
    )
    top5["rank"] = top5.groupby("leg").cumcount() + 1
    top5 = top5[top5["rank"] <= 5].copy()
    top5["_leg_idx"] = top5["leg"].map(_leg_idx)
    top5 = top5.sort_values(["_leg_idx", "rank"]).drop(columns="_leg_idx")
    top5_disp = top5[["leg", "rank", "rider", "avg_speed_kmh", "elapsed_hrs"]].copy()
    top5_disp.columns = ["Leg", "Rank", "Rider", "Avg Speed (km/h)", "Elapsed (h)"]
    top5_disp["Avg Speed (km/h)"] = top5_disp["Avg Speed (km/h)"].round(1)
    top5_disp["Elapsed (h)"] = top5_disp["Elapsed (h)"].round(2)
    st.dataframe(top5_disp, hide_index=True, use_container_width=True)

# ── TAB 7: Route Efficiency ───────────────────────────────────────────────────

with tab7:
    st.subheader("Route Efficiency — Distance vs. Finish Time")
    st.caption(
        "Each dot is a Race finisher. X = total km ridden · Y = elapsed race time. "
        "Bottom-left = fastest AND shortest. Colour = finish rank. "
        "ℹ️ The Madcap.cc tracker may undercount total distance by ~10%. For more accurate figures, consult your personal GPS device or head unit data."
    )

    eff_df = (
        race_df[race_df["status"] == "FINISHED"]
        .dropna(subset=["total_dist_km", "total_days"])
        .copy()
    )
    eff_df["elapsed_hrs"] = eff_df["total_days"] * 24
    eff_df = eff_df.sort_values("elapsed_hrs").reset_index(drop=True)
    eff_df["rank"] = range(1, len(eff_df) + 1)

    # Efficiency score: average of distance rank and time rank (lower = more efficient)
    eff_df["dist_rank"] = eff_df["total_dist_km"].rank().astype(int)
    eff_df["time_rank"] = eff_df["elapsed_hrs"].rank().astype(int)
    eff_df["efficiency_score"] = ((eff_df["dist_rank"] + eff_df["time_rank"]) / 2).round(1)

    # Rest metrics (total non-riding time = elapsed - ride_time)
    eff_df["rest_hrs"] = (eff_df["elapsed_hrs"] - eff_df["ride_time_hrs"]).round(1)
    eff_df["rest_pct"] = (eff_df["rest_hrs"] / eff_df["elapsed_hrs"] * 100).round(1)

    # Reference lines: median distance and median time
    med_dist = eff_df["total_dist_km"].median()
    med_time = eff_df["elapsed_hrs"].median()

    fig_eff = go.Figure()

    # Quadrant shading
    x_max = eff_df["total_dist_km"].max() * 1.02
    y_max = eff_df["elapsed_hrs"].max() * 1.05
    x_min = eff_df["total_dist_km"].min() * 0.98
    y_min = eff_df["elapsed_hrs"].min() * 0.97

    fig_eff.add_shape(type="rect", x0=x_min, x1=med_dist, y0=y_min, y1=med_time,
        fillcolor="rgba(46,204,113,0.07)", line_width=0, layer="below")
    fig_eff.add_shape(type="rect", x0=med_dist, x1=x_max, y0=med_time, y1=y_max,
        fillcolor="rgba(231,76,60,0.07)", line_width=0, layer="below")

    fig_eff.add_shape(type="line", x0=med_dist, x1=med_dist, y0=y_min, y1=y_max,
        line=dict(color="rgba(255,255,255,0.25)", dash="dot", width=1))
    fig_eff.add_shape(type="line", x0=x_min, x1=x_max, y0=med_time, y1=med_time,
        line=dict(color="rgba(255,255,255,0.25)", dash="dot", width=1))

    fig_eff.add_annotation(x=x_min + 10, y=y_min + 1, text="Short & Fast",
        showarrow=False, font=dict(color="rgba(46,204,113,0.7)", size=11), xanchor="left")
    fig_eff.add_annotation(x=x_max - 10, y=y_max - 1, text="Long & Slow",
        showarrow=False, font=dict(color="rgba(231,76,60,0.7)", size=11), xanchor="right")

    fig_eff.add_trace(go.Scatter(
        x=eff_df["total_dist_km"],
        y=eff_df["elapsed_hrs"],
        mode="markers+text",
        text=eff_df["name"].apply(lambda n: n.split()[-1]),
        textposition="middle right",
        textfont=dict(size=9, color="rgba(220,220,220,0.9)"),
        marker=dict(
            color=eff_df["rank"],
            colorscale="RdYlGn_r",
            size=12,
            colorbar=dict(title="Finish Rank", thickness=14, len=0.7),
            line=dict(width=1, color="rgba(255,255,255,0.3)"),
        ),
        customdata=eff_df[[
            "name", "rank", "total_dist_km", "elapsed_hrs",
            "ride_time_hrs", "avg_speed_kmh", "elev_gain_m",
            "dist_rank", "time_rank", "efficiency_score",
        ]].values,
        hovertemplate=(
            "<b>%{customdata[0]}</b><br>"
            "Finish rank: #%{customdata[1]}<br>"
            "Distance: %{customdata[2]:,.0f} km (ranked #%{customdata[7]} shortest)<br>"
            "Elapsed: %{customdata[3]:.1f} hrs (ranked #%{customdata[8]} fastest)<br>"
            "Ride time: %{customdata[4]:.1f} hrs<br>"
            "Avg speed: %{customdata[5]:.1f} km/h<br>"
            "Elev gain: %{customdata[6]:,.0f} m<br>"
            "Efficiency score: %{customdata[9]} (lower = better)"
            "<extra></extra>"
        ),
        showlegend=False,
    ))

    fig_eff.update_layout(
        xaxis=dict(title="Total Distance Ridden (km)", tickformat=","),
        yaxis=dict(title="Elapsed Race Time (hrs)"),
        height=580,
        template="plotly_dark",
        margin=dict(l=60, r=120, t=20, b=60),
    )
    st.plotly_chart(fig_eff, use_container_width=True)

    # ── Efficiency ranking table ──────────────────────────────────────────────
    st.subheader("Efficiency Ranking")
    st.caption("Efficiency score = average of distance rank and time rank. Score of 1 = perfectly short and fast.")

    tbl_eff = eff_df[[
        "rank", "name", "total_dist_km", "elapsed_hrs",
        "ride_time_hrs", "rest_hrs", "rest_pct",
        "avg_speed_kmh", "elev_gain_m", "dist_rank", "time_rank", "efficiency_score",
    ]].copy()
    tbl_eff.columns = [
        "Finish Rank", "Rider", "Distance (km)", "Elapsed (hrs)",
        "Ride (hrs)", "Rest (hrs)", "Rest %",
        "Avg Speed (km/h)", "Elev Gain (m)", "Distance Rank", "Time Rank", "Efficiency Score",
    ]
    tbl_eff["Distance (km)"] = tbl_eff["Distance (km)"].map("{:,.0f}".format)
    tbl_eff["Elapsed (hrs)"] = tbl_eff["Elapsed (hrs)"].round(1)
    tbl_eff["Elev Gain (m)"] = tbl_eff["Elev Gain (m)"].map("{:,.0f}".format)
    tbl_eff["Rest %"] = tbl_eff["Rest %"].map("{:.1f}%".format)
    tbl_eff = tbl_eff.sort_values("Efficiency Score")
    st.dataframe(tbl_eff, hide_index=True, use_container_width=True)

    # ── Rest & Riding Balance ─────────────────────────────────────────────────
    st.divider()
    st.subheader("Rest & Riding Balance")
    st.caption(
        "Normalised to 100% of elapsed race time per rider, sorted by finish rank. "
        "Rest = all non-moving time (eating, sleeping, mechanicals, etc.)."
    )

    rest_sorted = eff_df.sort_values("rank")
    rest_sorted["label"] = rest_sorted.apply(
        lambda r: f"#{int(r['rank'])}  {r['name']}", axis=1
    )
    ride_pct = (rest_sorted["ride_time_hrs"] / rest_sorted["elapsed_hrs"] * 100).round(1)

    fig_rest = go.Figure()
    fig_rest.add_trace(go.Bar(
        y=rest_sorted["label"],
        x=ride_pct,
        orientation="h",
        name="Riding",
        marker_color="#3498db",
        customdata=rest_sorted[["name", "rank", "ride_time_hrs", "rest_hrs", "rest_pct"]].values,
        hovertemplate=(
            "<b>%{customdata[0]}</b> · Rank #%{customdata[1]}<br>"
            "Riding: %{customdata[2]:.1f} hrs (%{x:.1f}%)<br>"
            "Rest: %{customdata[3]:.1f} hrs (%{customdata[4]:.1f}%)"
            "<extra></extra>"
        ),
    ))
    fig_rest.add_trace(go.Bar(
        y=rest_sorted["label"],
        x=rest_sorted["rest_pct"],
        orientation="h",
        name="Rest",
        marker_color="#5d6d7e",
        hovertemplate="Rest: %{x:.1f}%<extra></extra>",
    ))
    fig_rest.update_layout(
        barmode="stack",
        xaxis=dict(title="% of Elapsed Race Time", range=[0, 100]),
        yaxis=dict(
            categoryorder="array",
            categoryarray=rest_sorted["label"].tolist()[::-1],
        ),
        legend=dict(orientation="h", x=0.4, xanchor="center", y=-0.06),
        height=750,
        template="plotly_dark",
        margin=dict(l=220, r=40, t=20, b=40),
    )
    st.plotly_chart(fig_rest, use_container_width=True)

# ── TAB 8: Route Heatmap ──────────────────────────────────────────────────────

with tab8:
    st.subheader("Route Heatmap — All Rider Tracks")
    st.caption(
        "Every rider's GPS track overlaid. "
        "Finishers coloured by rank (green #1 → red last). "
        "Participants shown in grey."
    )

    hm_col1, hm_col2 = st.columns([4, 1])

    with hm_col2:
        hm_res = st.slider(
            "Track resolution (pts/rider)", 100, 500, 250, step=50,
            help="Higher = smoother lines but slower to render",
        )
        hm_show_gates = st.toggle("Show mandatory gates", value=True, key="hm_gates")
        hm_colorby = st.radio(
            "Colour tracks by",
            ["Finish rank", "Elapsed time (days)"],
            index=0,
            key="hm_colorby",
        )

    with hm_col1:
        finisher_rank_df = (
            race_df[race_df["status"] == "FINISHED"]
            .dropna(subset=["total_days"])
            .sort_values("total_days")
            .reset_index(drop=True)
        )
        finisher_rank_df["rank"] = range(1, len(finisher_rank_df) + 1)
        finisher_names_hm = [n for n in finisher_rank_df["name"].tolist() if n not in optouts]
        n_fin = len(finisher_names_hm)

        participant_names_hm = [
            n for n in race_df[race_df["status"] == "PARTICIPANT"]["name"].tolist()
            if n not in optouts
        ]

        all_tracks      = get_all_finisher_tracks(raw, set(finisher_names_hm), n_pts=hm_res)
        part_tracks     = get_all_finisher_tracks(raw, set(participant_names_hm), n_pts=hm_res)

        # Build a continuous colour scale mapped to rank (1=best=green, n=worst=red)
        import plotly.colors as pc
        colorscale = pc.get_colorscale("RdYlGn")

        def rank_to_color(rank, n):
            # rank 1 → 1.0 (green end), rank n → 0.0 (red end)
            t = 1.0 - (rank - 1) / max(n - 1, 1)
            return pc.sample_colorscale(colorscale, t)[0]

        fig_hm = go.Figure()

        for name in finisher_names_hm:
            track = all_tracks.get(name)
            if track is None or track.empty:
                continue

            row = finisher_rank_df[finisher_rank_df["name"] == name].iloc[0]
            rank = int(row["rank"])
            days = float(row["total_days"])

            if hm_colorby == "Finish rank":
                color = rank_to_color(rank, n_fin)
                label = f"#{rank} {name}"
            else:
                color = rank_to_color(rank, n_fin)  # still rank-ordered, days in hover
                label = f"{name} ({days:.1f}d)"

            fig_hm.add_trace(go.Scattermap(
                lat=track["lat"],
                lon=track["lon"],
                mode="lines",
                line=dict(color=color, width=2),
                name=label,
                hovertemplate=(
                    f"<b>{name}</b><br>"
                    f"Finish rank: #{rank}<br>"
                    f"Elapsed: {days:.2f} days"
                    "<extra></extra>"
                ),
                showlegend=True,
            ))

        # Participant tracks (grey, behind finishers)
        first_part = True
        for name in participant_names_hm:
            track = part_tracks.get(name)
            if track is None or track.empty:
                continue
            fig_hm.add_trace(go.Scattermap(
                lat=track["lat"],
                lon=track["lon"],
                mode="lines",
                line=dict(color="rgba(160,160,160,0.5)", width=1.5),
                name=name,
                legendgroup="participants",
                legendgrouptitle=dict(text="Participants") if first_part else None,
                hovertemplate=f"<b>{name}</b> (participant)<extra></extra>",
                showlegend=True,
            ))
            first_part = False

        if hm_show_gates:
            fig_hm.add_trace(go.Scattermap(
                lat=gates["lat"],
                lon=gates["lon"],
                mode="markers+text",
                marker=dict(size=10, color="#f39c12"),
                text=gates["gate"].map(lambda g: GATE_SHORT.get(g, g)),
                textposition="top right",
                name="Mandatory Gates",
                hovertext=gates["gate"],
                hoverinfo="text",
                showlegend=True,
            ))

        # Colourbar legend via a dummy scatter (Scattermap doesn't support colorbar)
        fig_hm.add_trace(go.Scatter(
            x=[None], y=[None],
            mode="markers",
            marker=dict(
                colorscale="RdYlGn",
                cmin=n_fin, cmax=1,
                color=[1],
                colorbar=dict(
                    title="Finish Rank",
                    thickness=14,
                    len=0.5,
                    tickvals=[1, n_fin // 2, n_fin],
                    ticktext=["#1", f"#{n_fin // 2}", f"#{n_fin}"],
                    x=1.01,
                ),
                showscale=True,
            ),
            showlegend=False,
        ))

        fig_hm.update_layout(
            map_style="carto-darkmatter",
            map=dict(center=dict(lat=58, lon=9), zoom=4),
            height=650,
            template="plotly_dark",
            margin=dict(l=0, r=0, t=0, b=0),
            legend=dict(
                bgcolor="rgba(20,20,20,0.75)",
                bordercolor="#444",
                borderwidth=1,
                font=dict(size=9),
                x=0.01, y=0.99,
                xanchor="left", yanchor="top",
                itemclick="toggle",
                itemdoubleclick="toggleothers",
            ),
        )

        st.plotly_chart(fig_hm, use_container_width=True)

    st.caption(
        f"Showing {len(all_tracks)} finisher tracks + {len(part_tracks)} participant tracks · "
        f"double-click a legend entry to isolate that rider's route"
    )

# ── TAB 9: Gate Revisits ──────────────────────────────────────────────────────

with tab9:
    st.subheader("Gate Revisits — Backtracking & Loop Analysis")
    st.caption(
        "Analysis of every instance where a finisher entered a gate's 1 km radius more than once. "
        "Classified into three categories based on road topology and gates collected between visits."
    )

    with st.expander("Category definitions", expanded=False):
        st.markdown(
            "**🔩 Structural** — Gates where road topology forces an out-and-back: "
            "Suleskard (dead-end spur to Lysebotn), Dalsnibba (dead-end toll road above Geiranger), "
            "and Lysebotn (fjord-bottom dead end). All finishers must do these.\n\n"
            "**🔄 Strategic loop** — The rider visited ≥ 1 other gate between the two passes. "
            "A deliberate circuit to collect multiple gates efficiently."
        )

    finisher_names_set = set(
        race_df[race_df["status"] == "FINISHED"]["name"].tolist()
    )
    revisit_df = build_revisit_analysis(raw, gates, finisher_names_set)

    if revisit_df.empty:
        st.info("No gate revisits found among finishers.")
    else:
        # ── Field-wide summary callout ────────────────────────────────────────
        total_structural = revisit_df[revisit_df["category"] == "structural"]["extra_km"].sum()
        total_loop       = revisit_df[revisit_df["category"] == "strategic_loop"]["extra_km"].sum()

        mc1, mc2 = st.columns(2)
        mc1.metric("🔩 Structural km (all riders)", f"{total_structural:,.0f} km",
                   help="Road topology forces this — not avoidable")
        mc2.metric("🔄 Strategic loop km (all riders)", f"{total_loop:,.0f} km",
                   help="Deliberate loops to collect multiple gates")

        st.divider()

        # ── Per-rider stacked bar ─────────────────────────────────────────────
        cat_pivot = (
            revisit_df.groupby(["rider", "category"])["extra_km"]
            .sum()
            .unstack(fill_value=0)
        )
        for col in ("structural", "strategic_loop"):
            if col not in cat_pivot.columns:
                cat_pivot[col] = 0

        cat_pivot["total"] = cat_pivot[["structural", "strategic_loop"]].sum(axis=1)
        cat_pivot = cat_pivot.sort_values("total", ascending=True)

        fig_rev = go.Figure()
        for col, label, color in [
            ("structural",    "🔩 Structural",     "#5d6d7e"),
            ("strategic_loop","🔄 Strategic loop", "#3498db"),
        ]:
            fig_rev.add_trace(go.Bar(
                y=cat_pivot.index,
                x=cat_pivot[col],
                orientation="h",
                name=label,
                marker_color=color,
                hovertemplate=f"{label}: %{{x:.0f}} km<extra></extra>",
            ))

        fig_rev.update_layout(
            barmode="stack",
            xaxis_title="Extra km from revisits",
            height=max(350, len(cat_pivot) * 26 + 80),
            template="plotly_dark",
            legend=dict(orientation="h", x=0.5, xanchor="center", y=-0.1),
            margin=dict(l=200, r=40, t=10, b=60),
        )
        st.plotly_chart(fig_rev, use_container_width=True)

        st.divider()

        # ── Detail table ──────────────────────────────────────────────────────
        st.subheader("Revisit Incidents")

        CAT_LABELS = {
            "structural":    "🔩 Structural",
            "strategic_loop": "🔄 Strategic loop",
        }

        disp = revisit_df[[
            "rider", "gate_short", "visits", "extra_km", "category", "n_gates_between", "gates_between"
        ]].copy()
        disp["category"] = disp["category"].map(CAT_LABELS)
        disp = disp.sort_values(["category", "extra_km"], ascending=[True, False])
        disp.columns = [
            "Rider", "Gate", "Visits", "Extra km", "Category",
            "Gates between visits", "Gates (names)",
        ]

        cat_filter = st.multiselect(
            "Filter by category",
            options=list(CAT_LABELS.values()),
            default=list(CAT_LABELS.values()),
            key="revisit_cat_filter",
        )
        disp = disp[disp["Category"].isin(cat_filter)]
        st.dataframe(disp, hide_index=True, use_container_width=True)

# ── Race Replay fragment ──────────────────────────────────────────────────────

@st.fragment(run_every=1)
def race_replay_fragment(replay_df, gates_replay_df, max_hours):
    playing = st.session_state.get("replay_playing", False)
    t       = int(st.session_state.get("replay_t", 0))
    speed   = int(st.session_state.get("replay_speed", 4))

    if playing:
        t = min(t + speed, max_hours)
        st.session_state["replay_t"] = t
        if t >= max_hours:
            st.session_state["replay_playing"] = False

    ctrl_col, chart_col = st.columns([1, 5])

    with ctrl_col:
        btn_label = "⏸ Pause" if playing else "▶ Play"
        if st.button(btn_label, key="replay_play_btn"):
            st.session_state["replay_playing"] = not playing
            st.rerun(scope="fragment")

        new_speed = st.selectbox(
            "Speed (hrs/sec)", [1, 2, 4, 8], index=[1,2,4,8].index(speed),
            key="replay_speed_sel",
        )
        st.session_state["replay_speed"] = new_speed

        new_t = st.slider("Hours into race", 0, max_hours, value=t)
        if not playing:
            st.session_state["replay_t"] = new_t
            t = new_t

        days = t / 24
        st.metric("Race time", f"Day {days:.1f}  ({t}h)")

    with chart_col:
        t_idx = min(t, len(replay_df) - 1)

        km_at_t    = replay_df.iloc[t_idx].dropna()
        gates_at_t = gates_replay_df.iloc[t_idx] if not gates_replay_df.empty else pd.Series(dtype=float)

        # Only show riders who have started
        active = km_at_t[km_at_t > 0].index
        if len(active) == 0:
            st.info("No riders have started yet at this point in the race.")
            return

        # Composite score: gates dominate, km breaks ties within same gate count
        scores = pd.Series(
            {n: gates_at_t.get(n, 0) * 10_000 + km_at_t[n] for n in active}
        ).sort_values(ascending=True)  # ascending so leader ends up at top of chart

        names      = scores.index.tolist()
        km_vals    = [km_at_t[n] for n in names]
        gate_vals  = [int(gates_at_t.get(n, 0)) for n in names]

        # Color bars by gates hit (YlGn: few gates = yellow, many = dark green)
        import plotly.colors as _pc
        _cs = _pc.get_colorscale("YlGn")
        max_gates = 19
        bar_colors = [
            _pc.sample_colorscale(_cs, [max(0.15, g / max_gates)])[0]
            for g in gate_vals
        ]

        hover = [
            f"<b>{n}</b><br>Gates: {gate_vals[i]}/19<br>km: {km_vals[i]:,.0f}"
            for i, n in enumerate(names)
        ]

        fig_replay = go.Figure(go.Bar(
            x=km_vals,
            y=names,
            orientation="h",
            marker_color=bar_colors,
            text=[f"G{g}" for g in gate_vals],
            textposition="inside",
            textfont=dict(size=8, color="black"),
            hovertemplate="%{customdata}<extra></extra>",
            customdata=hover,
        ))
        fig_replay.update_layout(
            title=f"Race Replay — Day {days:.1f}  (Hour {t}) · sorted by gates then km",
            xaxis_title="km traveled from start",
            height=max(420, len(names) * 14 + 80),
            template="plotly_dark",
            margin=dict(l=10, r=20, t=40, b=40),
            yaxis=dict(tickfont=dict(size=9)),
        )
        st.plotly_chart(fig_replay, use_container_width=True, key=f"replay_{t}")


# ── TAB 10: Race Positions ────────────────────────────────────────────────────

with tab10:
    st.subheader("🎬 Race Replay")
    st.caption("Sorted by gates hit (primary) then km traveled (tiebreaker). Bar color = gates hit (yellow → green). Label shows gate count. Hover for details.")

    if replay_df.empty:
        st.info("No replay data available.")
    else:
        race_replay_fragment(replay_df, gates_replay_df, max_replay_hours)

    st.divider()
    st.subheader("Race Positions — F1-style Gate-by-Gate")
    st.caption("Position at each mandatory gate, ranked by first arrival. Lines crossing = position changes.")

    finisher_names_pos = race_df[race_df["status"] == "FINISHED"]["name"].tolist()
    all_pos_names      = race_df["name"].tolist()

    arrivals_df = build_gate_arrivals(raw, gates, all_pos_names)

    if arrivals_df.empty:
        st.info("No gate arrival data available.")
    else:
        gate_list_pos = gates["gate"].tolist()

        # Rank all riders at each gate (participants included so leaders show correctly)
        rank_df = arrivals_df.rank(axis=0, method="min")

        # Final finish rank based on Volda arrival — finishers only
        finish_gate = "Volda"
        if finish_gate in arrivals_df.columns:
            finish_elapsed = arrivals_df.loc[finisher_names_pos, finish_gate]
        else:
            finish_elapsed = arrivals_df.loc[finisher_names_pos].iloc[:, -1]

        final_rank = finish_elapsed.rank(method="min")
        n_finishers = len(finisher_names_pos)

        x_labels  = [GATE_SHORT.get(g, g) for g in gate_list_pos]
        x_indices = list(range(len(gate_list_pos)))

        import plotly.colors as pc_pos
        cs_pos = pc_pos.get_colorscale("RdYlGn")

        def rank_to_color_pos(rank_val, n):
            t = float(1.0 - (rank_val - 1) / max(n - 1, 1))
            t = max(0.0, min(1.0, t))
            return pc_pos.sample_colorscale(cs_pos, [t])[0]

        fig_pos = go.Figure()

        # Draw participants first so finisher lines render on top
        first_participant = True
        for rider_name in arrivals_df.index:
            if rider_name in finisher_names_pos:
                continue

            y_vals, x_vals, hover_texts = [], [], []
            for xi, gate in enumerate(gate_list_pos):
                elapsed = arrivals_df.loc[rider_name, gate]
                pos     = rank_df.loc[rider_name, gate] if not pd.isna(elapsed) else None
                if pd.isna(elapsed) or pos is None:
                    y_vals.append(None)
                    x_vals.append(xi)
                    hover_texts.append(None)
                else:
                    y_vals.append(int(pos))
                    x_vals.append(xi)
                    elapsed_d = elapsed / 24
                    hover_texts.append(
                        f"<b>{rider_name}</b> (participant)<br>"
                        f"Gate: {GATE_SHORT.get(gate, gate)}<br>"
                        f"Position: #{int(pos)}<br>"
                        f"Elapsed: {elapsed:.1f} hrs ({elapsed_d:.2f} days)"
                    )

            fig_pos.add_trace(go.Scatter(
                x=x_vals,
                y=y_vals,
                mode="lines+markers",
                name=rider_name,
                line=dict(color="#888888", width=1, dash="dash"),
                marker=dict(size=4, color="#888888"),
                hovertemplate="%{text}<extra></extra>",
                text=hover_texts,
                connectgaps=False,
                legendgroup="participants",
                legendgrouptitle=dict(text="Participants") if first_participant else dict(),
            ))
            first_participant = False

        # Draw finishers on top
        first_finisher = True
        for rider_name in arrivals_df.index:
            if rider_name not in finisher_names_pos:
                continue
            r_final = final_rank.get(rider_name, n_finishers)
            color   = rank_to_color_pos(r_final, n_finishers)

            y_vals, x_vals, hover_texts = [], [], []
            for xi, gate in enumerate(gate_list_pos):
                elapsed = arrivals_df.loc[rider_name, gate]
                pos     = rank_df.loc[rider_name, gate] if not pd.isna(elapsed) else None
                if pd.isna(elapsed) or pos is None:
                    y_vals.append(None)
                    x_vals.append(xi)
                    hover_texts.append(None)
                else:
                    y_vals.append(int(pos))
                    x_vals.append(xi)
                    elapsed_d = elapsed / 24
                    hover_texts.append(
                        f"<b>{rider_name}</b><br>"
                        f"Gate: {GATE_SHORT.get(gate, gate)}<br>"
                        f"Position: #{int(pos)}<br>"
                        f"Elapsed: {elapsed:.1f} hrs ({elapsed_d:.2f} days)"
                    )

            fig_pos.add_trace(go.Scatter(
                x=x_vals,
                y=y_vals,
                mode="lines+markers",
                name=f"#{int(r_final)} {rider_name}",
                line=dict(color=color, width=1.5),
                marker=dict(size=5, color=color),
                hovertemplate="%{text}<extra></extra>",
                text=hover_texts,
                connectgaps=False,
                legendgroup="finishers",
                legendgrouptitle=dict(text="Finishers") if first_finisher else dict(),
            ))
            first_finisher = False

        fig_pos.update_layout(
            xaxis=dict(
                tickmode="array",
                tickvals=x_indices,
                ticktext=x_labels,
                tickangle=-40,
                tickfont=dict(size=9),
                title="Gate",
            ),
            yaxis=dict(
                title="Position",
                autorange="reversed",
                dtick=1,
                tickfont=dict(size=9),
            ),
            height=600,
            template="plotly_dark",
            legend=dict(
                bgcolor="rgba(20,20,20,0.7)",
                bordercolor="#444",
                borderwidth=1,
                font=dict(size=8),
                x=1.01,
                y=1,
                xanchor="left",
                yanchor="top",
            ),
            margin=dict(l=60, r=180, t=20, b=100),
        )
        st.plotly_chart(fig_pos, use_container_width=True)

        # ── Leader at each gate ───────────────────────────────────────────────
        st.subheader("Leader at Each Gate")
        leader_rows = []
        for gate in gate_list_pos:
            if gate == "De Proloog, Amerongen":
                continue
            col_data = arrivals_df[gate].dropna()
            if col_data.empty:
                continue
            leader_name    = col_data.idxmin()
            leader_elapsed = col_data.min()
            leader_rows.append({
                "Gate":         GATE_SHORT.get(gate, gate),
                "Leader":       leader_name,
                "Elapsed (hrs)": round(leader_elapsed, 1),
                "Elapsed (days)": round(leader_elapsed / 24, 2),
            })
        if leader_rows:
            st.dataframe(
                pd.DataFrame(leader_rows),
                hide_index=True,
                use_container_width=True,
                column_config={
                    "Gate":           st.column_config.TextColumn(width="small"),
                    "Elapsed (hrs)":  st.column_config.NumberColumn(width="small"),
                    "Elapsed (days)": st.column_config.NumberColumn(width="small"),
                },
            )

# ── TAB 11: Rest Locations ────────────────────────────────────────────────────

with tab11:
    st.subheader("Rest Locations — Where Riders Stopped")
    st.caption("Stops where speed < 2 km/h for >= 45 minutes, clipped to race window. Includes all riders.")

    rest_df = find_rest_stops(raw, all_rider_names, race_df)

    # Strip stops at the Volda finish — riders slowing to a halt at the line
    # inflate that cluster and aren't meaningful rest locations.
    volda_row = gates[gates["gate"] == "Volda"]
    if not rest_df.empty and not volda_row.empty:
        vlat, vlon = volda_row.iloc[0]["lat"], volda_row.iloc[0]["lon"]
        _lats = rest_df["lat"].values
        _lons = rest_df["lon"].values
        _dlat = np.radians(vlat - _lats)
        _dlon = np.radians(vlon - _lons)
        _a = np.sin(_dlat / 2) ** 2 + np.cos(np.radians(_lats)) * np.cos(np.radians(vlat)) * np.sin(_dlon / 2) ** 2
        _dist_to_volda = 6_371_000 * 2 * np.arcsin(np.sqrt(_a.clip(0, 1)))
        rest_df = rest_df[_dist_to_volda > 8000].reset_index(drop=True)

    if rest_df.empty:
        st.info("No rest stop data available.")
    else:
        # ── Field-wide summary ────────────────────────────────────────────────
        total_stops   = len(rest_df)
        median_dur    = rest_df["duration_hrs"].median()
        longest_idx   = rest_df["duration_hrs"].idxmax()
        longest_row   = rest_df.loc[longest_idx]

        sc1, sc2, sc3 = st.columns(3)
        sc1.metric("Total Rest Stops (all riders)", total_stops)
        sc2.metric("Median Stop Duration", f"{median_dur:.2f} hrs")
        sc3.metric(
            "Longest Stop",
            f"{longest_row['duration_hrs']:.2f} hrs — {longest_row['name']}",
        )

        # ── Popular rest locations (clustered) ───────────────────────────────
        st.divider()
        st.subheader("Popular Rest Locations")
        st.caption("Stops within 600 m of each other are grouped. Circle size = number of riders.")

        clust_df = cluster_rest_stops(rest_df, radius_m=600, gates_df=gates)
        shared   = clust_df[clust_df["n_riders"] > 1].reset_index(drop=True)

        if not shared.empty:
            fig_clust = go.Figure(go.Scattermap(
                lat=shared["lat"],
                lon=shared["lon"],
                mode="markers",
                marker=dict(
                    size=8 + shared["n_riders"] * 5,
                    color=shared["n_riders"],
                    colorscale="YlOrRd",
                    colorbar=dict(title="Riders", thickness=14, len=0.6),
                    opacity=0.85,
                ),
                customdata=shared[["n_riders", "n_stops", "avg_dur_hrs", "nearest_gate"]].values,
                hovertemplate=(
                    "<b>%{customdata[3]}</b><br>"
                    "Riders: %{customdata[0]}<br>"
                    "Total stops: %{customdata[1]}<br>"
                    "Avg duration: %{customdata[2]:.2f} hrs"
                    "<extra></extra>"
                ),
            ))
            fig_clust.update_layout(
                map_style="open-street-map",
                map=dict(center=dict(lat=58, lon=9), zoom=4),
                height=500,
                template="plotly_dark",
                margin=dict(l=0, r=0, t=0, b=0),
            )
            st.plotly_chart(fig_clust, use_container_width=True)

            st.subheader("Shared Locations — Rider List")
            tbl_rows = []
            for _, cr in shared.iterrows():
                last_names = [r.split()[-1] for r in cr["riders"]]
                preview    = ", ".join(last_names[:3])
                if len(last_names) > 3:
                    preview += f"  +{len(last_names) - 3} more"
                tbl_rows.append({
                    "Location":       cr["nearest_gate"],
                    "Riders":         cr["n_riders"],
                    "Avg Stay (hrs)": round(cr["avg_dur_hrs"], 2),
                    "Who stopped":    preview,
                })
            st.dataframe(
                pd.DataFrame(tbl_rows),
                hide_index=True,
                use_container_width=True,
                column_config={
                    "Location":       st.column_config.TextColumn(width="medium"),
                    "Riders":         st.column_config.NumberColumn(width="small"),
                    "Avg Stay (hrs)": st.column_config.NumberColumn(width="small"),
                    "Who stopped":    st.column_config.TextColumn(width="large"),
                },
            )
            with st.expander("Full rider list by location"):
                for _, cr in shared.iterrows():
                    st.markdown(f"**{cr['nearest_gate']}** ({cr['n_riders']} riders): {cr['riders_str']}")
        else:
            st.info("No locations with multiple riders found at this clustering radius.")

        # ── Individual stops map ──────────────────────────────────────────────
        st.divider()
        st.subheader("All Individual Rest Stops")

        # Scale marker sizes by duration
        dur_min = rest_df["duration_hrs"].min()
        dur_max = rest_df["duration_hrs"].max()
        dur_range = dur_max - dur_min if dur_max > dur_min else 1.0
        marker_sizes = 6 + (rest_df["duration_hrs"] - dur_min) / dur_range * 24

        fig_rest_map = go.Figure()
        fig_rest_map.add_trace(go.Scattermap(
            lat=rest_df["lat"],
            lon=rest_df["lon"],
            mode="markers",
            marker=dict(
                size=marker_sizes,
                color=rest_df["elapsed_hrs_into_race"],
                colorscale="Viridis",
                colorbar=dict(
                    title="Hours into Race",
                    thickness=14,
                    len=0.6,
                ),
                opacity=0.8,
            ),
            customdata=rest_df[["name", "duration_hrs", "elapsed_hrs_into_race", "lat", "lon"]].values,
            hovertemplate=(
                "<b>%{customdata[0]}</b><br>"
                "Duration: %{customdata[1]:.2f} hrs<br>"
                "Hours into race: %{customdata[2]:.1f}<br>"
                "Lat: %{customdata[3]:.4f}  Lon: %{customdata[4]:.4f}"
                "<extra></extra>"
            ),
            name="Rest stops",
        ))

        fig_rest_map.update_layout(
            map_style="open-street-map",
            map=dict(center=dict(lat=58, lon=9), zoom=4),
            height=600,
            template="plotly_dark",
            margin=dict(l=0, r=0, t=0, b=0),
        )
        st.plotly_chart(fig_rest_map, use_container_width=True)

        # ── Top 20 longest stops table ────────────────────────────────────────
        st.subheader("Longest Rest Stops (Top 20)")
        top20 = (
            rest_df.sort_values("duration_hrs", ascending=False)
            .head(20)
            .reset_index(drop=True)
        )
        top20_disp = top20[["name", "duration_hrs", "elapsed_hrs_into_race", "lat", "lon"]].copy()
        top20_disp.columns = ["Rider", "Duration (hrs)", "Hours into Race", "Lat", "Lon"]
        top20_disp["Duration (hrs)"]   = top20_disp["Duration (hrs)"].round(2)
        top20_disp["Hours into Race"]  = top20_disp["Hours into Race"].round(1)
        top20_disp["Lat"]              = top20_disp["Lat"].round(4)
        top20_disp["Lon"]              = top20_disp["Lon"].round(4)
        st.dataframe(top20_disp, hide_index=True, use_container_width=True)

# ── TAB 12: Climb vs Descend ──────────────────────────────────────────────────

with tab12:
    st.subheader("Climb vs Descend Speed — All Riders")
    st.caption(
        "Avg speed = GPS odometer distance ÷ elapsed time for climbing vs descending intervals. "
        "Climbing = elev diff > 2 m/point · Descending = elev diff < −2 m/point · Moving = speed > 2 km/h. "
        "Participants shown as grey markers."
    )

    cd_df = build_climb_descend(raw, all_rider_names, race_df)

    if cd_df.empty:
        st.info("No climb/descend data available.")
    else:
        # ── Scatter plot ──────────────────────────────────────────────────────
        cd_fin   = cd_df[cd_df["status"] == "FINISHED"].sort_values("rank").reset_index(drop=True)
        cd_parts = cd_df[cd_df["status"] == "PARTICIPANT"].reset_index(drop=True)

        fig_cd = go.Figure()

        # Reference diagonal (x=y)
        xy_min = min(cd_df["avg_climb_kmh"].min(), cd_df["avg_descend_kmh"].min()) * 0.95
        xy_max = max(cd_df["avg_climb_kmh"].max(), cd_df["avg_descend_kmh"].max()) * 1.05
        fig_cd.add_trace(go.Scatter(
            x=[xy_min, xy_max],
            y=[xy_min, xy_max],
            mode="lines",
            line=dict(color="rgba(255,255,255,0.25)", dash="dot", width=1.5),
            showlegend=False,
            hoverinfo="skip",
        ))
        fig_cd.add_annotation(
            x=xy_max * 0.97, y=xy_max * 0.97,
            text="Equal climb/descend speed",
            showarrow=False,
            font=dict(color="rgba(200,200,200,0.6)", size=10),
            xanchor="right",
        )

        # Participants (grey, behind finishers)
        if not cd_parts.empty:
            fig_cd.add_trace(go.Scatter(
                x=cd_parts["avg_climb_kmh"],
                y=cd_parts["avg_descend_kmh"],
                mode="markers+text",
                name="Participants",
                text=cd_parts["name"].apply(lambda n: n.split()[-1]),
                textposition="top center",
                textfont=dict(size=8, color="rgba(150,150,150,0.7)"),
                marker=dict(
                    color="#888888",
                    size=8,
                    symbol="circle-open",
                    line=dict(width=1.5, color="#888888"),
                ),
                customdata=cd_parts[["name", "avg_climb_kmh", "avg_descend_kmh", "climb_ratio"]].values,
                hovertemplate=(
                    "<b>%{customdata[0]}</b> (participant)<br>"
                    "Avg climb speed: %{customdata[1]:.2f} km/h<br>"
                    "Avg descend speed: %{customdata[2]:.2f} km/h<br>"
                    "Climb/descend ratio: %{customdata[3]:.3f}"
                    "<extra></extra>"
                ),
            ))

        # Finishers (colored by rank)
        fig_cd.add_trace(go.Scatter(
            x=cd_fin["avg_climb_kmh"],
            y=cd_fin["avg_descend_kmh"],
            mode="markers+text",
            name="Finishers",
            text=cd_fin["name"].apply(lambda n: n.split()[-1]),
            textposition="top center",
            textfont=dict(size=8, color="rgba(200,200,200,0.7)"),
            marker=dict(
                color=cd_fin["rank"],
                colorscale="RdYlGn_r",
                size=12,
                colorbar=dict(title="Finish Rank", thickness=14, len=0.6),
                line=dict(width=1, color="rgba(255,255,255,0.3)"),
            ),
            customdata=cd_fin[["name", "rank", "avg_climb_kmh", "avg_descend_kmh", "climb_ratio"]].values,
            hovertemplate=(
                "<b>%{customdata[0]}</b><br>"
                "Finish rank: #%{customdata[1]}<br>"
                "Avg climb speed: %{customdata[2]:.2f} km/h<br>"
                "Avg descend speed: %{customdata[3]:.2f} km/h<br>"
                "Climb/descend ratio: %{customdata[4]:.3f}"
                "<extra></extra>"
            ),
            showlegend=True,
        ))

        fig_cd.add_annotation(
            x=xy_min + (xy_max - xy_min) * 0.05,
            y=xy_max * 0.98,
            text="Faster descenders (above line)",
            showarrow=False,
            font=dict(color="rgba(100,180,255,0.6)", size=9),
            xanchor="left",
        )
        fig_cd.add_annotation(
            x=xy_max * 0.98,
            y=xy_min + (xy_max - xy_min) * 0.05,
            text="Faster climbers (below line)",
            showarrow=False,
            font=dict(color="rgba(100,255,150,0.6)", size=9),
            xanchor="right",
        )

        fig_cd.update_layout(
            xaxis=dict(title="Avg Climb Speed (km/h)"),
            yaxis=dict(title="Avg Descend Speed (km/h)"),
            height=500,
            template="plotly_dark",
            margin=dict(l=60, r=100, t=20, b=60),
        )
        st.plotly_chart(fig_cd, use_container_width=True)

        # ── Side-by-side bar charts ───────────────────────────────────────────
        bar_top = 15
        col_climb, col_desc = st.columns(2)

        with col_climb:
            top_climb = cd_fin.nlargest(bar_top, "avg_climb_kmh").sort_values("avg_climb_kmh")
            fig_climb = go.Figure(go.Bar(
                y=top_climb["name"].apply(lambda n: n.split()[-1] + f" (#{int(top_climb.loc[top_climb['name']==n,'rank'].iloc[0])})"),
                x=top_climb["avg_climb_kmh"],
                orientation="h",
                marker_color="#3498db",
                customdata=top_climb[["name", "rank", "avg_climb_kmh"]].values,
                hovertemplate=(
                    "<b>%{customdata[0]}</b> · Rank #%{customdata[1]}<br>"
                    "Avg climb speed: %{customdata[2]:.2f} km/h"
                    "<extra></extra>"
                ),
            ))
            fig_climb.update_layout(
                title=f"Top {bar_top} — Climb Speed",
                xaxis_title="Avg Climb Speed (km/h)",
                height=450,
                template="plotly_dark",
                margin=dict(l=130, r=20, t=50, b=40),
            )
            st.plotly_chart(fig_climb, use_container_width=True)

        with col_desc:
            top_desc = cd_fin.nlargest(bar_top, "avg_descend_kmh").sort_values("avg_descend_kmh")
            fig_desc = go.Figure(go.Bar(
                y=top_desc["name"].apply(lambda n: n.split()[-1] + f" (#{int(top_desc.loc[top_desc['name']==n,'rank'].iloc[0])})"),
                x=top_desc["avg_descend_kmh"],
                orientation="h",
                marker_color="#3498db",
                customdata=top_desc[["name", "rank", "avg_descend_kmh"]].values,
                hovertemplate=(
                    "<b>%{customdata[0]}</b> · Rank #%{customdata[1]}<br>"
                    "Avg descend speed: %{customdata[2]:.2f} km/h"
                    "<extra></extra>"
                ),
            ))
            fig_desc.update_layout(
                title=f"Top {bar_top} — Descend Speed",
                xaxis_title="Avg Descend Speed (km/h)",
                height=450,
                template="plotly_dark",
                margin=dict(l=130, r=20, t=50, b=40),
            )
            st.plotly_chart(fig_desc, use_container_width=True)


