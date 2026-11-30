"""
run_pipeline.py -- cross-platform (Windows/Linux/macOS) orchestrator with safety rails.

Subcommands:
  doctor                       check adb, device, python deps, .env (no secrets printed)
  explore  [--target PKG] [--mode explore|observe] [--max-steps N] [--max-minutes M]
                               run AppExplorer on the phone, then pull into a NEW run folder
  pull     [--subdir NAME]     pull the last on-device capture into a NEW run folder
  process  RUN_DIR [--backend ollama|gemini] [--upload]
                               redact -> vision model -> pack -> report/viewer/rebuild
                               (default ollama = local, no upload; gemini is opt-in and needs --upload)
  darkmode [--target PKG]      light pass + dark pass; the phone's original UI mode is ALWAYS restored
  cleanup  [--legacy]          uninstall ONLY the explorer APKs (removes their capture folder);
                               --legacy also deletes the old /sdcard/knowledge_pack* folders

Safety:
  * Every device-touching command shows what it will do and asks y/N (skip with --yes).
  * Exactly one device must be connected, or ANDROID_SERIAL must be set.
  * Runs are written to knowledge_pack/runs/<timestamp>/ -- nothing local is ever deleted.
  * Nothing is uploaded unless `process --upload` is given (redacted images only).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ANDROID_DIR = ROOT / "android"
RUNS_DIR = ROOT / "knowledge_pack" / "runs"
EXPLORER_PKG = "com.revrag.explorer"
EXPLORER_PKGS = [EXPLORER_PKG, EXPLORER_PKG + ".test"]
DEVICE_BASE = f"/sdcard/Android/data/{EXPLORER_PKG}/files/knowledge_pack"
LEGACY_DEVICE_DIRS = ["/sdcard/knowledge_pack_screenshots", "/sdcard/knowledge_pack"]
DEFAULT_TARGET = "org.wikipedia.alpha"
PY = sys.executable


# ---------- helpers ----------

def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def run(cmd: list[str], cwd: Path | None = None, check: bool = True, capture: bool = False):
    print("  $ " + " ".join(cmd))
    return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                          capture_output=capture)


def confirm(msg: str, assume_yes: bool) -> None:
    print("\n" + msg)
    if assume_yes:
        print("  (--yes given, proceeding)")
        return
    if input("Proceed? [y/N] ").strip().lower() != "y":
        sys.exit("Aborted by user.")


def adb(*args: str, capture: bool = True, check: bool = True):
    return run([find_adb() or "adb", *args], capture=capture, check=check)


def find_adb() -> str | None:
    """adb from PATH, else from the Android SDK (ANDROID_HOME / default Windows/macOS/Linux spots)."""
    found = shutil.which("adb")
    if found:
        return found
    exe = "adb.exe" if os.name == "nt" else "adb"
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"),
             os.path.expanduser("~/Library/Android/sdk"), os.path.expanduser("~/Android/Sdk")]
    for root in filter(None, roots):
        cand = Path(root) / "platform-tools" / exe
        if cand.exists():
            return str(cand)
    return None


def require_single_device() -> str:
    if not find_adb():
        sys.exit("adb not found on PATH (install Android platform-tools).")
    out = adb("devices").stdout
    devices = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]
    serial = os.environ.get("ANDROID_SERIAL")
    if serial:
        if serial not in devices:
            sys.exit(f"ANDROID_SERIAL={serial} is not connected/authorized. Connected: {devices}")
        return serial
    if len(devices) != 1:
        sys.exit(f"Expected exactly one authorized device, found {len(devices)}: {devices}. "
                 "Set ANDROID_SERIAL in .env to pick one.")
    os.environ["ANDROID_SERIAL"] = devices[0]   # pin it for adb + gradle
    return devices[0]


def new_run_dir(label: str = "") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{label}" if label else "")
    d = RUNS_DIR / stamp
    i = 1
    while d.exists():
        d = RUNS_DIR / f"{stamp}_{i}"
        i += 1
    d.mkdir(parents=True)
    return d


def gradlew() -> list[str]:
    return [str(ANDROID_DIR / ("gradlew.bat" if os.name == "nt" else "gradlew"))]


def night_mode() -> str:
    out = adb("shell", "cmd", "uimode", "night").stdout.strip()   # "Night mode: no"
    return out.split(":")[-1].strip() or "no"


# ---------- steps ----------

def run_explorer(target: str, mode: str, max_steps: int, max_minutes: int, subdir: str | None) -> None:
    prefix = "-Pandroid.testInstrumentationRunnerArguments."
    cmd = gradlew() + [
        "connectedAndroidTest",
        f"{prefix}target_package={target}",
        f"{prefix}mode={mode}",
        f"{prefix}max_steps={max_steps}",
        f"{prefix}max_minutes={max_minutes}",
    ]
    if subdir:
        cmd.append(f"{prefix}raw_subdir={subdir}")
    run(cmd, cwd=ANDROID_DIR)


def pull(subdir: str | None, label: str = "") -> Path:
    src = f"{DEVICE_BASE}/raw" + (f"_{subdir}" if subdir else "")
    run_dir = new_run_dir(label or (subdir or ""))
    res = adb("pull", src, str(run_dir), capture=True, check=False)
    pulled = run_dir / Path(src).name
    if res.returncode != 0 or not pulled.exists():
        sys.exit(f"Pull failed ({res.stderr.strip()}). Did the explorer run finish?")
    pulled.rename(run_dir / "raw")
    print(f"  Pulled to {run_dir / 'raw'}")
    return run_dir


def process(run_dir: Path, upload: bool, backend: str) -> Path | None:
    raw, perceived = run_dir / "raw", run_dir / "perceived"
    cmd = [PY, "perceiver.py", "--raw-dir", str(raw), "--out-dir", str(perceived), "--backend", backend]
    run(cmd + (["--upload"] if upload else []), cwd=ROOT)
    if backend == "gemini" and not upload:
        print(f"\nDry run finished. Review {run_dir / 'redacted'} then re-run with --upload.")
        return None
    pack = run_dir / "app_knowledge_pack.json"
    run([PY, "synthesizer.py", "--perceived-dir", str(perceived), "--raw-dir", str(raw),
         "--out-file", str(pack)], cwd=ROOT)
    run([PY, "report.py", "--pack-file", str(pack), "--out-file", str(run_dir / "button_report.md")], cwd=ROOT)
    run([PY, "build_viewer.py", "--pack-file", str(pack), "--out-file", str(run_dir / "viewer.html")], cwd=ROOT)
    run([PY, "rebuild_test.py", "--pack-file", str(pack), "--out-file", str(run_dir / "rebuild_test.html"),
         "--count", "3"], cwd=ROOT)
    print(f"\nDone. Outputs in {run_dir}")
    return pack


# ---------- commands ----------

def cmd_doctor(_a) -> None:
    load_env()
    ok = True
    print("adb:", find_adb() or "MISSING"); ok &= bool(find_adb())
    if find_adb():
        print(adb("devices").stdout.strip())
    for mod in ("PIL", "numpy", "sklearn"):
        try:
            __import__(mod); print(f"python {mod}: ok")
        except ImportError:
            print(f"python {mod}: MISSING"); ok = False
    import json, urllib.request
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    model = os.environ.get("OLLAMA_MODEL", "qwen2.5vl:3b")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=3) as r:
            names = [m["name"] for m in json.loads(r.read())["models"]]
        print(f"ollama: running, model {model}:", "ok" if model in names else f"NOT PULLED (have {names})")
        ok &= model in names
    except OSError:
        print("ollama: NOT RUNNING (start the Ollama app)"); ok = False
    print("backend:", os.environ.get("VISION_BACKEND", "ollama"),
          "| gemini key (optional):", "set" if os.environ.get("GEMINI_API_KEY") else "not set")
    print("ANDROID_SERIAL:", os.environ.get("ANDROID_SERIAL") or "(not pinned)")
    print("Status:", "OK" if ok else "issues found")


def cmd_explore(a) -> None:
    load_env()
    target = a.target or os.environ.get("TARGET_PACKAGE") or DEFAULT_TARGET
    serial = require_single_device()
    action = ("ONLY CAPTURE screens while YOU navigate (no taps/typing)" if a.mode == "observe"
              else "TAP buttons, SCROLL and TYPE FAKE data inside that app (dangerous buttons are skipped)")
    confirm(f"About to install the explorer on device {serial} and run it against '{target}'.\n"
            f"It will {action}, for at most {a.max_steps} steps / {a.max_minutes} min.\n"
            "Keep the phone unlocked and watch it; unplug the cable to stop at any time.", a.yes)
    run_explorer(target, a.mode, a.max_steps, a.max_minutes, a.subdir)
    run_dir = pull(a.subdir)
    print(f"\nNext: python run_pipeline.py process {run_dir.relative_to(ROOT)}   (local Ollama by default)")


def cmd_pull(a) -> None:
    load_env(); require_single_device()
    pull(a.subdir)


def cmd_process(a) -> None:
    load_env()
    a.backend = a.backend or os.environ.get("VISION_BACKEND", "ollama").lower()
    if a.upload and a.backend == "gemini":
        confirm("--upload: REDACTED screenshots + redacted tree text will be sent to Google Gemini.", a.yes)
    process(Path(a.run_dir).resolve(), a.upload, a.backend)


def cmd_darkmode(a) -> None:
    load_env()
    target = a.target or os.environ.get("TARGET_PACKAGE") or DEFAULT_TARGET
    serial = require_single_device()
    original = night_mode()
    confirm(f"Dark-mode check on {serial} for '{target}': two explorer passes. The phone's dark mode "
            f"(currently '{original}') will be switched and then RESTORED to '{original}'.", a.yes)
    runs = {}
    try:
        for subdir, val in (("light", "no"), ("dark", "yes")):
            adb("shell", "cmd", "uimode", "night", val)
            run_explorer(target, "explore", a.max_steps, a.max_minutes, subdir)
            runs[subdir] = pull(subdir)
    finally:
        adb("shell", "cmd", "uimode", "night", original, check=False)
        print(f"  Restored dark mode to '{original}'.")
    print("\nCaptures:", {k: str(v) for k, v in runs.items()})
    print("Process each with `process <dir> --upload`, then run dark_mode_check.py on the two packs.")


def cmd_cleanup(a) -> None:
    load_env()
    serial = require_single_device()
    msg = (f"On {serial}: uninstall ONLY {', '.join(EXPLORER_PKGS)} "
           f"(this also removes {DEVICE_BASE}). No other app or file is touched.")
    if a.legacy:
        listing = adb("shell", "ls", "-d", *LEGACY_DEVICE_DIRS, check=False).stdout.strip()
        msg += f"\nAlso DELETE old capture folders from v1 (found: {listing or 'none'})."
        msg += "\nMake sure you have pulled anything you want to keep from them first."
    confirm(msg, a.yes)
    installed = adb("shell", "pm", "list", "packages", EXPLORER_PKG).stdout
    for pkg in EXPLORER_PKGS:
        if f"package:{pkg}\n" in installed + "\n":
            adb("uninstall", pkg, check=False)
    if a.legacy:
        for d in LEGACY_DEVICE_DIRS:   # fixed, known paths only -- never user input
            adb("shell", "rm", "-r", d, check=False)
    print("Cleanup done. Remember: turn off USB debugging and revoke authorizations.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", action="store_true", help="skip confirmation prompts")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)

    e = sub.add_parser("explore")
    e.add_argument("--target"); e.add_argument("--mode", choices=["explore", "observe"], default="explore")
    e.add_argument("--max-steps", type=int, default=100); e.add_argument("--max-minutes", type=int, default=10)
    e.add_argument("--subdir"); e.set_defaults(fn=cmd_explore)

    pl = sub.add_parser("pull"); pl.add_argument("--subdir"); pl.set_defaults(fn=cmd_pull)

    pr = sub.add_parser("process"); pr.add_argument("run_dir"); pr.add_argument("--upload", action="store_true")
    pr.add_argument("--backend", choices=["gemini", "ollama"], help="default: VISION_BACKEND in .env")
    pr.set_defaults(fn=cmd_process)

    d = sub.add_parser("darkmode"); d.add_argument("--target")
    d.add_argument("--max-steps", type=int, default=60); d.add_argument("--max-minutes", type=int, default=8)
    d.set_defaults(fn=cmd_darkmode)

    c = sub.add_parser("cleanup"); c.add_argument("--legacy", action="store_true"); c.set_defaults(fn=cmd_cleanup)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
