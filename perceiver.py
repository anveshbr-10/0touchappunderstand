"""
perceiver.py -- screen understanding, privacy-first, two backends.

Backends (--backend, or VISION_BACKEND in .env):
  ollama  LOCAL model via Ollama (default qwen2.5vl:3b). Nothing leaves the laptop and
          there are no rate limits; slower on CPU. Runs without --upload.
  gemini  Google Gemini (cloud). Each screen is redacted first (privacy.py); ONLY the
          redacted image + tree are sent, and ONLY with --upload. Without it, this is a
          dry run writing redacted images to <out-dir>/../redacted/ for review.

Redacted images are made for both backends; downstream outputs only show those.

Usage:
    python perceiver.py --raw-dir <run>/raw --out-dir <run>/perceived --backend ollama
    python perceiver.py --raw-dir <run>/raw --out-dir <run>/perceived --backend gemini [--upload]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from privacy import RedactionError, guess_target_package, parse_nodes, read_tree, redact

MAX_RETRIES = 4
OLLAMA_MAX_SIDE = 1024      # downscale before local inference: far fewer image tokens on CPU
OLLAMA_TIMEOUT_S = 900

SYSTEM_PROMPT = """You are analyzing a single screen of an unfamiliar Android app to build a
structured knowledge pack for an AI agent that will later act on this app on
a user's behalf. You are given a screenshot and a trimmed accessibility tree.
Grey boxes and "[REDACTED]" mark content hidden for privacy: describe those
regions generically (e.g. "text input", "user's account details"), never guess them.

Rules:
- Base every claim on what is visible in the screenshot or present in the tree.
  Do not invent elements, labels, or behavior that isn't evidenced.
- Ignore raw resource-id strings and android class names as user-facing labels --
  describe elements the way a person looking at the screen would.
- If a field cannot be determined, use null rather than guessing.
- Respond with ONLY valid JSON matching the schema below. No prose, no markdown
  fences, no commentary before or after.

Return JSON with exactly this shape:
{
  "purpose": "<one plain-language sentence: what is this screen for>",
  "screen_type": "<one of: login, form, list, detail, dashboard, confirmation, error, onboarding, settings, other>",
  "elements": [
    {
      "label": "<visible text or plain description if no text>",
      "role": "<one of: button, text_field, checkbox, toggle, dropdown, tab, link, image, static_text, other>",
      "action": "<what happens on interaction, or null if purely informational>"
    }
  ],
  "form_fields": [
    {
      "name": "<inferred field name>",
      "input_type": "<text, email, password, number, date, otp, other>",
      "required": true,
      "validation_hint": "<any visible hint/error text, else null>"
    }
  ],
  "tone_of_voice_sample": "<any 1-2 short copy snippets visible on screen, verbatim, else null>"
}"""


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader (no extra dependency). Never prints values."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def trim_tree(tree_xml: str) -> str:
    kept = []
    for node in re.findall(r"<node[^>]*/?>", tree_xml):
        if 'resource-id=""' not in node or 'text=""' not in node or 'clickable="true"' in node:
            kept.append(node.strip())
    return "\n".join(kept)


def find_screenshot(screen_dir: Path, screenshots_dir: Path | None) -> Path | None:
    shots = sorted(screen_dir.glob("screenshot*.png"))
    if not shots and screenshots_dir and screenshots_dir.exists():
        shots = sorted(screenshots_dir.glob(f"{screen_dir.name}*.png"))
    return shots[0] if shots else None


def make_model():
    import google.generativeai as genai  # imported lazily: dry runs need no key/package
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("GEMINI_API_KEY is not set (put it in .env).")
    genai.configure(api_key=key)
    return genai.GenerativeModel(os.environ.get("GEMINI_MODEL", "gemini-3.6-flash"))


def call_ollama(image_path: Path, trimmed_tree: str) -> dict:
    """Local inference via Ollama's HTTP API (stdlib only). Nothing leaves the laptop."""
    import base64
    import io
    import urllib.error
    import urllib.request

    from PIL import Image

    img = Image.open(image_path).convert("RGB")
    img.thumbnail((OLLAMA_MAX_SIDE, OLLAMA_MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    body = {
        "model": os.environ.get("OLLAMA_MODEL", "qwen2.5vl:3b"),
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 2048, "repeat_penalty": 1.1},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",
             "content": f"ACCESSIBILITY TREE (trimmed):\n{trimmed_tree[:12000]}\n\nReturn the JSON now.",
             "images": [base64.b64encode(buf.getvalue()).decode("ascii")]},
        ],
    }
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT_S) as resp:
            content = json.loads(resp.read())["message"]["content"]
    except urllib.error.HTTPError as e:   # surface Ollama's own message (e.g. "model not found")
        raise RuntimeError(f"Ollama HTTP {e.code} for model '{body['model']}': "
                           f"{e.read().decode('utf-8', 'replace')[:300]}") from None
    return json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))


def call_gemini(model, image_path: Path, trimmed_tree: str) -> dict:
    prompt = SYSTEM_PROMPT + f"\n\nACCESSIBILITY TREE (trimmed, redacted):\n{trimmed_tree}\n\nReturn the JSON now."
    response = model.generate_content([
        {"mime_type": "image/png", "data": image_path.read_bytes()},
        prompt,
    ])
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", response.text.strip())
    return json.loads(raw)


def call_with_retry(model, image_path: Path, trimmed: str) -> dict:
    delay = 15
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return call_gemini(model, image_path, trimmed)
        except json.JSONDecodeError:
            if attempt == MAX_RETRIES:
                raise
        except Exception as e:  # noqa: BLE001 -- SDK raises many types
            transient = any(s in str(e) for s in ("429", "500", "503", "deadline", "timeout"))
            if not transient or attempt == MAX_RETRIES:
                raise
            print(f"    transient error, retrying in {delay}s ({attempt}/{MAX_RETRIES})")
            time.sleep(delay)
            delay *= 2
    raise RuntimeError("unreachable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw-dir", default="knowledge_pack/raw")
    parser.add_argument("--out-dir", default="knowledge_pack/perceived")
    parser.add_argument("--screenshots-dir", default=None,
                        help="Fallback folder with <hash>*.png (legacy captures).")
    parser.add_argument("--target-package", default=None)
    parser.add_argument("--backend", choices=["gemini", "ollama"], default=None,
                        help="Vision backend (default: VISION_BACKEND in .env, else ollama).")
    parser.add_argument("--limit", type=int, default=None, help="Process at most N new screens.")
    parser.add_argument("--upload", action="store_true",
                        help="Gemini only -- consent: send REDACTED screens to Google. Omit for a dry run.")
    args = parser.parse_args()
    load_dotenv()
    backend = args.backend or os.environ.get("VISION_BACKEND", "ollama").lower()
    local = backend == "ollama"
    live = local or args.upload

    raw_dir, out_dir = Path(args.raw_dir), Path(args.out_dir)
    redacted_dir = out_dir.parent / "redacted"
    shots_dir = Path(args.screenshots_dir) if args.screenshots_dir else None
    if not raw_dir.exists():
        sys.exit(f"Raw dir not found: {raw_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    screen_dirs = sorted(d for d in raw_dir.iterdir() if d.is_dir())
    mode = ("LOCAL Ollama -- nothing leaves this laptop" if local
            else "UPLOAD redacted screens to Gemini" if args.upload else "DRY RUN (redaction only)")
    print(f"Found {len(screen_dirs)} unique screens. Mode: {mode}")
    model = make_model() if (live and not local) else None

    processed = skipped = failed = attempted = 0
    for screen_dir in screen_dirs:
        if args.limit is not None and attempted >= args.limit:
            break
        h = screen_dir.name
        out_file = out_dir / f"{h}.json"
        if out_file.exists():
            skipped += 1
            continue
        tree_file = screen_dir / "tree.xml"
        shot = find_screenshot(screen_dir, shots_dir)
        if not tree_file.exists() or shot is None:
            print(f"  [skip] {h[:12]}: missing tree.xml or screenshot")
            failed += 1
            continue

        tree_xml = read_tree(tree_file)
        target = args.target_package or guess_target_package(raw_dir, parse_nodes(tree_xml))
        red_img = redacted_dir / f"{h}.png"
        try:
            red_tree, n_masked = redact(shot, tree_xml, target, red_img)
        except RedactionError as e:
            print(f"  [blocked] {h[:12]}: {e} -- NOT uploaded")
            failed += 1
            continue

        if not live:
            print(f"  [redacted] {h[:12]}: {n_masked} regions masked -> {red_img}")
            processed += 1
            continue

        attempted += 1
        started = time.time()
        try:
            if local:   # local model may see the original; it never leaves the laptop
                try:
                    result = call_ollama(shot, trim_tree(tree_xml))
                except (json.JSONDecodeError, RuntimeError) as e:
                    # Small models sometimes cut JSON short or loop ("token repeat limit"); retry once.
                    print(f"    model output unusable ({type(e).__name__}), retrying {h[:12]}")
                    result = call_ollama(shot, trim_tree(tree_xml))
            else:
                result = call_with_retry(model, red_img, trim_tree(red_tree))
        except Exception as e:  # noqa: BLE001
            print(f"  [fail] {h[:12]}: {type(e).__name__}: {str(e)[:200]}")
            failed += 1
            continue

        result["_screen_hash"] = h
        result["_screenshot_ref"] = str(red_img)   # downstream outputs only ever show redacted images
        out_file.write_text(json.dumps(result, indent=2), encoding="utf-8")
        processed += 1
        print(f"  [ok] {h[:12]} via {backend} in {time.time() - started:.0f}s")

    print(f"\nDone. processed={processed} skipped={skipped} failed={failed}")
    if not live:
        print(f"Review the images in {redacted_dir} -- that is exactly what --upload would send.")


if __name__ == "__main__":
    main()
