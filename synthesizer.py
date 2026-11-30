"""
synthesizer.py

Merges everything the Explorer + Perceiver produced into a single, compact
App Knowledge Pack matching our agreed schema: screens[], journeys[], design{}.

Inputs:
  knowledge_pack/perceived/<hash>.json   (one per unique screen, from perceiver.py)
  knowledge_pack/raw/transitions.jsonl   (one line per tap/back, from AppExplorer.kt)
  knowledge_pack/raw/<hash>/tree.xml     (used only for font/spacing hints, if present)

Output:
  knowledge_pack/app_knowledge_pack.json

Design notes:
- Screenshot references are kept as file PATHS, never inlined bytes, so the pack
  stays compact regardless of how many screens were explored.
- Journeys are reconstructed by walking the transition graph from screens with
  no incoming edges (likely entry points) outward, up to a max depth, so you get
  a handful of readable named paths rather than a full edge dump.
- Colors are clustered from a *sample* of screenshots (not all of them) to keep
  this step fast — full accuracy isn't needed for a brand palette summary.

Requires: pip install pillow scikit-learn
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from PIL import Image
from sklearn.cluster import KMeans

MAX_JOURNEY_DEPTH = 8
MAX_JOURNEYS = 25
COLOR_SAMPLE_SCREENS = 12   # cap how many screenshots we run k-means on
COLOR_CLUSTERS = 6


# ---------- screens ----------

def load_screens(perceived_dir: Path) -> dict:
    """Returns {hash: screen_dict} built directly from perceiver.py output —
    this step trusts that schema rather than re-deriving it."""
    screens = {}
    for f in perceived_dir.glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        screen_hash = data.pop("_screen_hash", f.stem)
        screens[screen_hash] = {
            "id": screen_hash,
            "purpose": data.get("purpose"),
            "screen_type": data.get("screen_type"),
            "elements": data.get("elements", []),
            "form_fields": data.get("form_fields", []),
            "screenshot_ref": data.get("_screenshot_ref"),
        }
    return screens


# ---------- journeys ----------

def load_transitions(raw_dir: Path) -> list[dict]:
    trans_file = raw_dir / "transitions.jsonl"
    if not trans_file.exists():
        return []
    transitions = []
    for line in trans_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line:
            transitions.append(json.loads(line))
    return transitions


def build_navigation(transitions: list[dict], screens: dict) -> dict:
    """Distinct forward edges between known screens: {(from, to): {"via": label, "count": n}}.
    BACK presses and self-loops are dropped; first-seen order is preserved."""
    edges: dict = {}
    for t in transitions:
        f, to = t.get("from_hash"), t.get("to_hash")
        if t.get("element_key") == "BACK" or not f or not to or f == to:
            continue
        if f not in screens or to not in screens:
            continue
        e = edges.setdefault((f, to), {"via": t.get("element_label") or "", "count": 0})
        e["count"] += 1
    return edges


def _short(purpose: str | None, fallback: str) -> str:
    text = (purpose or fallback).strip().rstrip(".")
    if text.lower().startswith("to "):
        text = text[3:]
    # Drop only a lone leading "Displaying/Viewing ..." verb; keep "View and manage ..." intact.
    for prefix in ("Displaying ", "Displays ", "Viewing ", "Shows ", "Showing "):
        if text.startswith(prefix) and not text[len(prefix):].lower().startswith("and "):
            text = text[len(prefix):]
            break
    return (text[:1].upper() + text[1:])[:60]


def build_journeys(edges: dict, screens: dict, first_screen: str | None) -> list[dict]:
    """Shortest route from the entry screen to every reachable screen (BFS tree), reported
    as one journey per leaf so each screen appears on exactly one named path. Screens not
    reachable from the entry get their own BFS from the earliest unvisited source."""
    adj = defaultdict(list)
    for (f, to) in edges:
        adj[f].append(to)

    starts = [first_screen] if first_screen in adj else []
    starts += [f for (f, _) in edges if f not in starts]
    parent: dict = {}
    roots = []
    for s in starts:
        if s in parent:
            continue
        parent[s] = None
        roots.append(s)
        queue = [s]
        while queue:
            cur = queue.pop(0)
            for nxt in adj[cur]:
                if nxt not in parent:
                    parent[nxt] = cur
                    queue.append(nxt)

    children = defaultdict(list)
    for node, par in parent.items():
        if par is not None:
            children[par].append(node)
    leaves = [n for n in parent if not children[n] and parent[n] is not None]

    journeys = []
    for leaf in leaves:
        path = [leaf]
        while parent[path[-1]] is not None:
            path.append(parent[path[-1]])
        path.reverse()
        # Long routes are split into readable, overlapping segments (end of one = start of
        # the next) so every screen stays covered instead of being cut off.
        step = MAX_JOURNEY_DEPTH
        for i in range(0, max(1, len(path) - 1), step):
            seg = path[i: i + step + 1]
            if len(seg) < 2:
                continue
            via = [edges[(a, b)]["via"] for a, b in zip(seg, seg[1:])]
            start_name = _short(screens[seg[0]].get("purpose"), seg[0][:8])
            end_name = _short(screens[seg[-1]].get("purpose"), seg[-1][:8])
            journeys.append({"name": f"{start_name} → {end_name}", "steps": seg, "via": via})

    # Dedupe segments shared by several leaves (same prefix route).
    unique, seen = [], set()
    for j in journeys:
        key = tuple(j["steps"])
        if key not in seen:
            seen.add(key)
            unique.append(j)
    unique.sort(key=lambda j: -len(j["steps"]))
    return unique[:MAX_JOURNEYS]


# ---------- design rollup ----------

def sample_screenshots(screens: dict, limit: int) -> list[Path]:
    paths = [Path(s["screenshot_ref"]) for s in screens.values() if s.get("screenshot_ref")]
    paths = [p for p in paths if p.exists()]
    return paths[:limit]


def extract_colors(screenshots: list[Path]) -> list[str]:
    if not screenshots:
        return []

    pixels = []
    for path in screenshots:
        img = Image.open(path).convert("RGB").resize((50, 50))  # downsample for speed
        pixels.extend(list(img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()))

    if len(pixels) < COLOR_CLUSTERS:
        return []

    kmeans = KMeans(n_clusters=COLOR_CLUSTERS, n_init=4, random_state=0).fit(pixels)
    hex_colors = [
        "#{:02x}{:02x}{:02x}".format(*[max(0, min(255, round(c))) for c in center])
        for center in kmeans.cluster_centers_
    ]
    return hex_colors


def extract_font_hints(raw_dir: Path) -> list[str]:
    """Best-effort: pull distinct text-size-ish attributes if the tree exposes them.
    Many trees won't have explicit font info — this stays empty rather than guessing."""
    sizes = set()
    for tree_file in raw_dir.glob("*/tree.xml"):
        text = tree_file.read_text(encoding="utf-8")
        for m in re.finditer(r'textSize="([\d.]+)"', text):
            sizes.add(m.group(1))
    return sorted(sizes)


def rollup_design(screens: dict, raw_dir: Path) -> dict:
    # tone_of_voice_sample lives on the raw perceived dict, not the trimmed screen dict
    # (load_screens doesn't copy it over), so it's re-pulled directly from source files.
    tone_samples = []
    for f in (raw_dir.parent / "perceived").glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        if data.get("tone_of_voice_sample"):
            tone_samples.append(data["tone_of_voice_sample"])

    screenshots = sample_screenshots(screens, COLOR_SAMPLE_SCREENS)

    return {
        "colors": extract_colors(screenshots),
        "fonts": extract_font_hints(raw_dir),
        "spacing_scale": [],
        "components": sorted({el.get("role") for scr in screens.values() for el in scr.get("elements", []) if el.get("role")}),
        "tone_of_voice_samples": tone_samples[:20],
        # Not inferable from a single exploration pass -- set by dark_mode_check.py
        # when both a light-mode and a dark-mode raw dump are available (see that
        # script and README for how to run the two passes).
        "supports_dark_mode": None,
    }


# ---------- main ----------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--perceived-dir", default="knowledge_pack/perceived")
    parser.add_argument("--raw-dir", default="knowledge_pack/raw")
    parser.add_argument("--out-file", default="knowledge_pack/app_knowledge_pack.json")
    args = parser.parse_args()

    perceived_dir = Path(args.perceived_dir)
    raw_dir = Path(args.raw_dir)

    screens = load_screens(perceived_dir)
    print(f"Loaded {len(screens)} screens.")

    transitions = load_transitions(raw_dir)
    edges = build_navigation(transitions, screens)
    first = next((t["from_hash"] for t in transitions if t.get("from_hash") in screens), None)
    journeys = build_journeys(edges, screens, first)
    reached = {h for j in journeys for h in j["steps"]}
    print(f"Built {len(journeys)} journeys covering {len(reached)}/{len(screens)} screens "
          f"from {len(transitions)} transitions ({len(edges)} distinct links).")

    design = rollup_design(screens, raw_dir)
    print(f"Design rollup: {len(design['colors'])} colors, "
          f"{len(design['tone_of_voice_samples'])} tone samples.")

    pack = {
        "screens": list(screens.values()),
        "journeys": journeys,
        # Full screen-to-screen map, so an agent can route between any two screens.
        "navigation": [{"from": f, "to": to, "via": e["via"], "count": e["count"]}
                       for (f, to), e in edges.items()],
        "design": design,
    }

    out_file = Path(args.out_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(pack, indent=2), encoding="utf-8")

    size_kb = out_file.stat().st_size / 1024
    print(f"\nWrote {out_file} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
