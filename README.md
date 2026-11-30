# Zero-Touch App Understanding

Point it at an Android app and get back a structured **App Knowledge Pack**: every screen, what it's for, its UI elements, how screens connect, and the app's design language. No one has to record flows by hand.

Everything runs **on your own laptop by default**. A local vision model (Ollama) reads the screens, so nothing is uploaded anywhere. The tooling is built to run safely even on a **personal phone**: it stays inside the target app, never taps risky buttons, and blurs personal details before any model sees a screen.

---

## How it works

```text
 Phone (USB)                         Laptop
┌──────────────────┐   adb pull   ┌──────────────────────────────────────────────┐
│ AppExplorer.kt   │ ───────────► │ privacy.py    blur status bar, inputs, PII   │
│ (UiAutomator)    │              │ perceiver.py  vision model → JSON per screen │
│ screenshot +     │              │ synthesizer   screens + journeys + design    │
│ accessibility    │              │ report / viewer / rebuild test               │
│ tree per screen  │              └──────────────────────────────────────────────┘
└──────────────────┘
```

1. **Explore:** an Android instrumented test drives the target app. For each new screen, it saves a screenshot, the accessibility tree, and the move that led there.
2. **Redact:** each screen is masked locally. If a screen can't be parsed reliably, it is blocked rather than sent to a model.
3. **Perceive:** a vision model turns each screen into JSON: `purpose`, `screen_type`, `elements[]`, `form_fields[]`, `tone_of_voice_sample`.
4. **Synthesize:** screens and transitions are merged into `app_knowledge_pack.json`, plus a markdown report, an HTML viewer and a rebuild test.

### Two exploration modes
| Mode | What it does | Use it when |
|---|---|---|
| `observe` | **You** navigate; it only records each new screen. No taps, typing or scrolling. | First run on any phone, or on apps with risky flows |
| `explore` | Taps, scrolls and fills forms with **fake** test data by itself, using a depth-first search | Demo apps or logged-out apps |

---

## Safety model

This tool may run on a personal phone, so these protections are built in. Full checklist: [SAFETY.md](SAFETY.md).

- **Target lock:** it only captures or touches the one target app. If another app comes to the front, nothing is captured; it goes back to the target, or stops.
- **Sensitive apps are refused:** banking, payments, UPI, messaging, email, social, photos, settings and similar apps are rejected up front.
- **Dangerous buttons are never tapped:** pay, buy, send, transfer, delete, logout, call, post, share, subscribe, confirm and so on. Each skipped button is logged to `safety_log.jsonl`.
- **Time and step limits:** every run stops after at most N steps or M minutes.
- **Private storage:** captures go only to the explorer's own app folder (`Android/data/com.revrag.explorer/`). It's hidden from the gallery and removed when the explorer is uninstalled.
- **Redaction before any model sees a screen,** and it fails closed.
- **No upload by default:** the local Ollama backend is the default. The cloud backend (Gemini) is opt-in, and needs `--upload`.
- **Nothing is overwritten:** every run goes into a new `knowledge_pack/runs/<timestamp>/` folder.
- **Dark-mode checks always restore** your phone's original setting.
- **Every device action asks y/N first,** and requires exactly one connected device.

---

## Requirements

- Windows, macOS or Linux; Python 3.10+
- Android Studio (for Gradle and the Android SDK). `adb` is found automatically in the SDK folder.
- An Android phone (Android 8+) or emulator with **USB debugging** enabled
- [Ollama](https://ollama.com) with a vision model:
  ```
  ollama pull qwen2.5vl:3b
  ```
- *Optional:* a Google Gemini API key, only if you want the cloud backend

### GPU tip: AMD integrated graphics (e.g. Radeon 680M)
By default, Ollama ignores integrated GPUs and runs on the CPU. Turn the GPU on (PowerShell, then restart Ollama):
```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_IGPU_ENABLE", "1", "User")
```
Check with `ollama ps`: it should show `100% GPU`. On a Ryzen 7 7735HS this took per-screen time from about 100 s to about 12–50 s. For best speed, keep the laptop plugged in and set Windows power mode to **Best performance**. Ollama's log may still say "AMD driver is too old". That message refers to AMD's ROCm, which doesn't support this GPU, and can be ignored.

---

## Setup

```bash
git clone <this repo> && cd appknowledge
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # Windows: copy .env.example .env
```

`.env` settings (this file is gitignored and never committed):

| Key | Default | Purpose |
|---|---|---|
| `VISION_BACKEND` | `ollama` | `ollama` (local) or `gemini` (cloud, opt-in) |
| `OLLAMA_MODEL` | `qwen2.5vl:3b` | Local vision model |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `TARGET_PACKAGE` | `org.wikipedia.alpha` | App to explore |
| `ANDROID_SERIAL` | *(auto)* | Pin a device if more than one is connected |
| `GEMINI_API_KEY` | – | Only for `--backend gemini` (`pip install google-generativeai`) |

On the phone: go to *Settings → About phone*, tap **Build number** 7 times, then turn on *Developer options →* **USB debugging**. Connect with a data cable and tap **Allow**.

---

## Usage

Everything goes through `run_pipeline.py`. On macOS/Linux, `./run_pipeline.sh` is the same thing.

```bash
# 1. Check adb, the device, Ollama and the model
python run_pipeline.py doctor

# 2. Capture (installs the explorer, runs it, pulls into a new run folder)
python run_pipeline.py explore --target com.example.app --mode observe --max-minutes 5
python run_pipeline.py explore --target com.example.app --mode explore --max-steps 100 --max-minutes 10

# 3. Process: redact → vision model → pack → report, viewer, rebuild test
python run_pipeline.py process knowledge_pack/runs/<timestamp>

# 4. When you're done with the phone: uninstall the explorer
#    (add --legacy once to remove old v1 folders from /sdcard)
python run_pipeline.py cleanup
```

Find an app's package name with `adb shell pm list packages <name>`, or from its Play Store URL (`?id=...`). Add `--yes` before the subcommand (`run_pipeline.py --yes explore ...`) to skip the y/N prompts.

**Cloud backend (opt-in):**
```bash
python run_pipeline.py process knowledge_pack/runs/<ts> --backend gemini          # dry run: writes the redacted images only
python run_pipeline.py process knowledge_pack/runs/<ts> --backend gemini --upload # sends ONLY the redacted images
```
Review `knowledge_pack/runs/<ts>/redacted/` before uploading; it is exactly what would be sent.

---

## Outputs

Each run folder `knowledge_pack/runs/<timestamp>/` contains:

| Path | What it is |
|---|---|
| `raw/` | Screenshots, accessibility trees, `transitions.jsonl`, `safety_log.jsonl`, `run_info.json` |
| `redacted/` | Blurred screenshots, the only images shown in outputs or ever uploaded |
| `perceived/` | One JSON description per screen |
| `app_knowledge_pack.json` | The pack: `screens[]`, `journeys[]`, `design{colors, fonts, tone_of_voice_samples, supports_dark_mode}` |
| `button_report.md` | Human-readable report, screen by screen |
| `viewer.html` | App map: each screen next to its profile |
| `rebuild_test.html` | Screens rebuilt from the pack alone, next to the real ones |

All of `knowledge_pack/` is gitignored, because captures can contain personal data.

### Extra checks
- **Stability:** run twice, then `python compare_packs.py --pack-a <run1>/app_knowledge_pack.json --pack-b <run2>/app_knowledge_pack.json`
- **Dark mode:** `python run_pipeline.py darkmode --target <pkg>` captures a light pass and a dark pass, then restores your setting. Process both runs, then merge with `dark_mode_check.py` (usage is in the file's docstring).

---

## Repo layout

```text
android/explorer/…/AppExplorer.kt   On-device explorer (safety rails, explore/observe modes)
run_pipeline.py                     Orchestrator: doctor / explore / pull / process / darkmode / cleanup
privacy.py                          Redaction (fail-closed) applied before any model call
perceiver.py                        Screen → JSON via Ollama (default) or Gemini (opt-in)
synthesizer.py                      Merges screens + transitions + design into the pack
report.py, build_viewer.py          Markdown report and HTML viewer
rebuild_test.py                     Rebuild-from-pack comparison
compare_packs.py, dark_mode_check.py  Stability and dark-mode passes
SAFETY.md                           Device and data safety protocol
CLAUDE.md                           Project context and rules for AI coding sessions
```

---

## How screens are understood

- **Elements come from the accessibility tree, not the model.** Every button, tab and input is read directly from the app's UI structure, including labels inside clickable containers, so they are exact and never invented.
- **The vision model only adds understanding:** the screen's `purpose`, `screen_type`, what the main actions do (`key_actions`), form fields and tone of voice. It gets a compact element list (about 70× smaller than raw XML), which keeps local inference at about 20–25 s per screen on a Radeon 680M.
- **Hard checks:** `form_fields` can never exceed the number of real text inputs on the screen.
- **Navigation:** `navigation[]` lists every distinct screen-to-screen link. `journeys[]` gives the shortest route from the start screen to every screen, split into readable segments.

## Known limitations

- **In watch-only mode, journeys can't name the button you tapped** (they show "manual navigation"). Automatic explore mode records the exact element for each move.
- **The small local model still gets some purposes wrong** (for example, a player profile described as a scorecard), and fills in `key_actions` for only some screens.
- **Explore mode is a simple depth-first search;** big apps may not be fully covered within the step limit, and it stops at real login walls (it only types fake data).
- **Transition frames** (captured mid-animation) can appear as near-empty screens.
- **The design palette is a best-effort sample,** and dark-mode detection needs two capture passes.
