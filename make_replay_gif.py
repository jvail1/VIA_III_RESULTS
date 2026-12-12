#!/usr/bin/env python3
"""Render the Race Replay as an animated GIF for social sharing."""

import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import imageio
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import numpy as np
import pandas as pd

HERE     = Path(__file__).parent
OUT_PATH = HERE / "race_replay.mp4"

RADIUS_M  = 1000
MAX_GATES = 19
STEP_HRS  = 2    # hours per frame
FPS       = 12   # frames per second in output GIF
MAX_BARS  = 30   # riders shown per frame
BG        = "#0d1117"
FG        = "#e6edf3"


# ── Load raw data ──────────────────────────────────────────────────────────────
print("Loading data…")
with open(HERE / "via_race_26_export.json") as f:
    raw = json.load(f)


# ── Load gates ─────────────────────────────────────────────────────────────────
tree = ET.parse(HERE / "VIA Chapter III - RACE Route & Locations.kml")
root = tree.getroot()
ns   = {"kml": "http://www.opengis.net/kml/2.2"}
gate_rows = []
for folder in root.findall(".//kml:Folder", ns):
    if "Mandatory" in (folder.findtext("kml:name", namespaces=ns) or ""):
        for pm in folder.findall("kml:Placemark", ns):
            gname  = pm.findtext("kml:name", namespaces=ns)
            coords = pm.findtext(".//kml:coordinates", namespaces=ns)
            if coords:
                lon, lat, *_ = map(float, coords.strip().split(","))
                gate_rows.append({"gate": gname, "lat": lat, "lon": lon})
gates_df = pd.DataFrame(gate_rows)
start_g  = gates_df[gates_df["gate"] == "De Proloog, Amerongen"].iloc[0]


# ── Helpers ────────────────────────────────────────────────────────────────────
def _first_gate_hit(lats, lons, ts, glat, glon):
    R    = 6_371_000
    dlat = np.radians(glat - lats)
    dlon = np.radians(glon - lons)
    a    = (np.sin(dlat / 2) ** 2
            + np.cos(np.radians(lats)) * np.cos(np.radians(glat)) * np.sin(dlon / 2) ** 2)
    d    = R * 2 * np.arcsin(np.sqrt(a).clip(0, 1))
    hits = np.where(d <= RADIUS_M)[0]
    return ts[hits[0]] if len(hits) else None


# ── Find race start for each rider ─────────────────────────────────────────────
print("Computing race starts…")
riders = []
for rider in raw["participants"]:
    if rider["variant"] != "Race":
        continue
    pts  = rider["points"]
    name = f"{rider['first_name']} {rider['last_name']}"
    if len(pts) < 2:
        continue
    lats = np.array([p["lat"] for p in pts])
    lons = np.array([p["lon"] for p in pts])
    ts   = pd.to_datetime([p["ts"] for p in pts])
    t0   = _first_gate_hit(lats, lons, ts, start_g["lat"], start_g["lon"])
    if t0 is None:
        continue
    riders.append({"name": name, "race_start": t0, "points": pts})

race_epoch = min(r["race_start"] for r in riders)
max_hours  = 240


# ── Build km-per-hour table ────────────────────────────────────────────────────
print("Building replay table…")
km_table = {}
for rider in riders:
    name   = rider["name"]
    r_start = rider["race_start"]
    pts    = rider["points"]

    ts_h   = np.array([(pd.Timestamp(p["ts"]) - race_epoch).total_seconds() / 3600
                       for p in pts])
    odo    = np.array([p["odo"] for p in pts])
    order  = np.argsort(ts_h)
    ts_h, odo = ts_h[order], odo[order]

    start_h      = (r_start - race_epoch).total_seconds() / 3600
    odo_at_start = float(np.interp(start_h, ts_h, odo))

    hours      = np.arange(0, max_hours + 1, dtype=float)
    odo_interp = np.interp(hours, ts_h, odo, left=odo_at_start, right=odo[-1])
    km         = (odo_interp - odo_at_start).clip(min=0)
    km[hours < start_h] = 0.0
    km_table[name] = km

replay_df = pd.DataFrame(km_table, index=range(max_hours + 1))
global_max_km = replay_df.max().max()


# ── Colormap ───────────────────────────────────────────────────────────────────
ylgn = plt.cm.get_cmap("YlGn")

def bar_color(km, max_km):
    t = max(0.2, km / max_km) if max_km > 0 else 0.2
    return ylgn(t)


# ── Render frames ──────────────────────────────────────────────────────────────
print("Rendering frames…")
fig, ax = plt.subplots(figsize=(10, 10), facecolor=BG)
hours_range = list(range(0, max_hours + 1, STEP_HRS))
frames      = []

for i, t in enumerate(hours_range):
    ax.clear()
    ax.set_facecolor(BG)
    fig.patch.set_facecolor(BG)

    km_at_t = replay_df.iloc[t].dropna()
    active  = km_at_t[km_at_t > 0].sort_values(ascending=True)

    if len(active) > MAX_BARS:
        active = active.iloc[-MAX_BARS:]

    names   = active.index.tolist()
    km_vals = active.values
    colors  = [bar_color(v, global_max_km) for v in km_vals]

    if names:
        ax.barh(names, km_vals, color=colors, height=0.72, edgecolor="none")
        ax.set_xlim(0, global_max_km * 1.06)

        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.xaxis.set_tick_params(colors="#555555", labelsize=9)
        ax.yaxis.set_tick_params(colors=FG, labelsize=9, length=0)
        ax.set_xlabel("km from start", color="#888888", fontsize=9, labelpad=6)
        ax.tick_params(axis="x", colors="#555555")
        ax.grid(axis="x", color="#1e2a38", linewidth=0.5, zorder=0)

    days = t / 24
    ax.set_title(
        f"VIA Chapter III  ·  Race Replay",
        color=FG, fontsize=14, fontweight="bold", pad=14, loc="left",
    )

    day_str = f"Day {days:.1f}"
    ax.text(
        1.0, 1.015, day_str,
        transform=ax.transAxes, ha="right", va="bottom",
        fontsize=18, fontweight="bold", color="#4ade80",
    )

    fig.subplots_adjust(left=0.22, right=0.97, top=0.93, bottom=0.06)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=108, facecolor=BG)
    buf.seek(0)
    img = plt.imread(buf)
    frames.append((img * 255).astype(np.uint8))

    if i % 20 == 0 or i == len(hours_range) - 1:
        print(f"  {i+1}/{len(hours_range)}  (hour {t}, {len(names)} riders)")

plt.close(fig)


# ── Save GIF ───────────────────────────────────────────────────────────────────
print(f"Saving {len(frames)} frames → {OUT_PATH}")
writer = imageio.get_writer(str(OUT_PATH), fps=FPS, codec="libx264",
                            quality=8, macro_block_size=1)
for frame in frames:
    writer.append_data(frame)
writer.close()
size_mb = OUT_PATH.stat().st_size / 1_048_576
print(f"Done — {size_mb:.1f} MB  →  {OUT_PATH}")
