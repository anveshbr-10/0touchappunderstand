"""
privacy.py -- redaction applied to every screen BEFORE anything leaves the laptop.

What gets masked (solid grey boxes on the image, "[REDACTED]" in the tree text):
  * the status-bar band at the top of the screen (notification icons/previews)
  * every node that does not belong to the target app (system UI, overlays, other apps)
  * every editable text field and every password field
  * any node whose text / content-desc looks like PII: emails, phone numbers,
    card/account-like digit runs, UPI ids, OTP-like codes, currency amounts

Masking is deliberately over-eager: the vision model only needs layout + labels to
describe a screen, so losing a few harmless strings is an acceptable cost.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

STATUS_BAR_FRACTION = 0.04
MASK_COLOR = (128, 128, 128)
REDACTED = "[REDACTED]"

PII_PATTERNS = [
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),                 # email
    re.compile(r"[\w.-]+@(ok)?[a-z]{2,}\b", re.I),             # UPI id (name@bank)
    re.compile(r"(\+?\d[\d\s-]{8,}\d)"),                       # phone / long numbers
    re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}(?:[\s-]?\d{1,7})?\b"),  # card/account
    re.compile(r"\b\d{4,8}\b"),                                # OTP / PIN-like codes
    re.compile(r"(₹|rs\.?|inr|\$|€|£)\s?\d", re.I),            # money amounts
]

_NODE_RE = re.compile(r"<node\b[^>]*>")
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf'(?:^|\s){re.escape(name)}="([^"]*)"', tag)
    return m.group(1) if m else None


@dataclass
class Node:
    tag: str
    package: str
    cls: str
    text: str
    desc: str
    password: bool
    box: tuple[int, int, int, int] | None


def parse_nodes(tree_xml: str) -> list[Node]:
    nodes = []
    for m in _NODE_RE.finditer(tree_xml):
        tag = m.group(0)
        b = _BOUNDS_RE.search(_attr(tag, "bounds") or "")
        nodes.append(Node(
            tag=tag,
            package=_attr(tag, "package") or "",
            cls=_attr(tag, "class") or "",
            text=_attr(tag, "text") or "",
            desc=_attr(tag, "content-desc") or "",
            password=_attr(tag, "password") == "true",
            box=tuple(map(int, b.groups())) if b else None,
        ))
    return nodes


def read_tree(path: Path) -> str:
    """Decodes a tree dump whatever its encoding (UTF-8 from the device, or UTF-16
    with BOM if it was ever round-tripped through a PowerShell redirect)."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", errors="replace")
    return data.decode("utf-8", errors="replace")


class RedactionError(Exception):
    """Raised when a screen can't be redacted reliably -- it must not be uploaded."""


def looks_like_pii(s: str) -> bool:
    return bool(s) and any(p.search(s) for p in PII_PATTERNS)


def guess_target_package(raw_dir: Path, nodes: list[Node]) -> str:
    info = raw_dir / "run_info.json"
    if info.exists():
        try:
            return json.loads(info.read_text(encoding="utf-8"))["target_package"]
        except (ValueError, KeyError):
            pass
    pkgs = Counter(n.package for n in nodes if n.package and n.package != "com.android.systemui")
    return pkgs.most_common(1)[0][0] if pkgs else ""


def _sensitive(n: Node, target: str) -> bool:
    if target and n.package and n.package != target:
        return True
    if n.password or "EditText" in n.cls:
        return True
    return looks_like_pii(n.text) or looks_like_pii(n.desc)


def redact(screenshot: Path, tree_xml: str, target: str, out_image: Path) -> tuple[str, int]:
    """Writes a masked copy of the screenshot to out_image and returns
    (redacted_tree_xml, number_of_masked_regions)."""
    nodes = parse_nodes(tree_xml)
    if not any(n.box for n in nodes):
        # Fail closed: without a parsable tree we can't know where PII is.
        raise RedactionError("accessibility tree has no parsable nodes")
    img = Image.open(screenshot).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w, int(h * STATUS_BAR_FRACTION)], fill=MASK_COLOR)

    masked = 0
    redacted_tree = tree_xml
    for n in nodes:
        if not _sensitive(n, target):
            continue
        # Don't paint giant containers from foreign packages over the whole screen
        # unless they really are foreign (e.g. a full-screen system dialog).
        if n.box:
            draw.rectangle(n.box, fill=MASK_COLOR)
            masked += 1
        new_tag = n.tag
        for attr in ("text", "content-desc", "hint"):
            new_tag = re.sub(rf'(\s{attr}=")[^"]*(")', rf"\g<1>{REDACTED}\g<2>", new_tag)
        redacted_tree = redacted_tree.replace(n.tag, new_tag, 1)

    out_image.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_image)
    return redacted_tree, masked
