#!/usr/bin/env python3
"""Generate Instagram caption for the Race Replay video.

Fill in Instagram handles in rider_handles.json, then run this script.
Riders with no handle are listed by name only.
Outputs caption.txt (copy-paste into Instagram).
"""

import json
from pathlib import Path

HERE = Path(__file__).parent

HASHTAGS = (
    "#VIA #VIArace #VIAadventure #VIAchapterIII "
    "#bikepacking #ultracycling #randonneuring #adventurecycling"
)

CAPTION_TEMPLATE = """\
VIA Chapter III — Race Replay 🚴

{rider_line}

#VIA #VIArace #VIAadventure #VIAchapterIII \
#bikepacking #ultracycling #randonneuring #adventurecycling\
"""

with open(HERE / "rider_handles.json", encoding="utf-8") as f:
    handles: dict[str, str] = json.load(f)

tags = []
for name, handle in handles.items():
    h = handle.strip().lstrip("@")
    tags.append(f"@{h}" if h else name)

rider_line = "  ".join(tags)

caption = CAPTION_TEMPLATE.format(rider_line=rider_line)

out = HERE / "caption.txt"
out.write_text(caption, encoding="utf-8")
print(caption)
print(f"\n→ Saved to {out}")
