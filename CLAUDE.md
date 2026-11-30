# CLAUDE.md — read this first, every session

## What this project is
**Zero-Touch App Understanding**: an autonomous explorer (`android/explorer/.../AppExplorer.kt`,
UiAutomator instrumented test) drives an Android app, captures screenshot + accessibility XML per
unique screen, then a Python pipeline (`perceiver.py` → `synthesizer.py` → `report.py` /
`build_viewer.py` / `rebuild_test.py`) turns that into `knowledge_pack/app_knowledge_pack.json`
plus an HTML viewer. Side tools: `compare_packs.py` (stability), `dark_mode_check.py`.

The owner built v1 on free tiers; many features are broken or shallow. Goal of upcoming sessions:
**rebuild/fix it from every angle** (correctness, robustness, features, UX of outputs, docs).

## ⚠️ PRIME DIRECTIVE: the owner's personal phone and data are sacred
The owner may connect their **personal Android phone over USB** so the explorer can run on it and
screenshots can be pulled to the laptop. **No personal data may ever be lost, altered, leaked,
or sent anywhere.** Full protocol: [SAFETY.md](SAFETY.md). Non-negotiable rules:

1. **Never run anything on the device without asking first** — this includes `./gradlew
   connectedAndroidTest`, `run_pipeline.sh`, `dark_mode_check.py` steps, and any `adb shell`.
   State exactly what will run, on which package, and what it can touch.
2. **Never** run destructive device commands: `adb uninstall`, `pm uninstall`, `pm clear`,
   `adb shell rm` (outside our own `/sdcard/knowledge_pack*` dirs, and even then ask), `reboot`,
   `wipe`, `fastboot`, `settings put`, `adb root`, `disable-verity`, `adb backup/restore`,
   `adb push` over existing files. These are blocked in `.claude/settings.json`; don't work around it.
3. **The explorer taps every clickable element and types into every text field.** On a personal
   phone that could send messages, make payments/calls, delete content, post publicly, change
   account settings or log out. Before it ever runs on a real phone, the explorer MUST have:
   a hard package allowlist (never leave the target app), a dangerous-action denylist
   (pay/buy/send/delete/remove/call/post/share/logout/transfer/confirm/subscribe…), and the target
   should be a test/demo app or a test account — never banking, UPI, messaging, email, social, photos.
4. **Screenshots contain personal data.** Treat `knowledge_pack/raw/`, `screenshots/`,
   `perceived/` as sensitive: they are gitignored — keep it that way, never commit, upload,
   paste into artifacts/web tools, or print image contents into chat beyond what's needed.
5. **Cloud upload = publishing.** Backends: **local Ollama is the DEFAULT** (owner decision 2026-11-30); **Gemini** is opt-in only. Local
   **Ollama qwen2.5vl:3b** (`--backend ollama`; ~11-12s/screen warm (30-50s first run) on the Radeon 680M iGPU, plugged in + Best performance (AMD driver 26.11.2, OLLAMA_IGPU_ENABLE=1, Vulkan; ROCm unsupported for 680M so the "driver too old" log warning is expected), ~90-120s on CPU; weaker output). (7b was too slow
   to download on their Lenovo ThinkBook, Ryzen 7 7735HS.) For Gemini every screen
   is redacted by `privacy.py` first (fail-closed); `perceiver.py` only uploads with `--upload`.
   Never weaken redaction or make upload the default.
6. **Never delete local data.** Runs go to `knowledge_pack/runs/<timestamp>/`; legacy
   `knowledge_pack/raw|screenshots|perceived` from v1 must stay untouched.
7. Secrets live only in `.env` (gitignored). Never echo, log, or commit keys. Template: `.env.example`.
8. Git: work on a feature branch, small commits, never force-push / `reset --hard` / `git clean`
   without asking. Don't commit generated packs, APKs, `.tar` backups, or `.claude/settings.local.json`.

## How it runs now (safety layer done 2026-11-30)
- Entry point: `python run_pipeline.py doctor|explore|pull|process|darkmode|cleanup` (Windows-friendly;
  `run_pipeline.sh` is just a wrapper). Every device action asks y/N; one device or `ANDROID_SERIAL`.
- Explorer (`AppExplorer.kt`): instrumentation args `target_package` (default `org.wikipedia.alpha`),
  `mode` explore|observe, `max_steps`, `max_minutes`, `raw_subdir`. Refuses sensitive packages,
  never taps DANGEROUS_ACTION labels, captures only when the target is foreground, logs to
  `safety_log.jsonl`. Writes ONLY to `/sdcard/Android/data/com.revrag.explorer/files/knowledge_pack/`
  (no gallery, removed on uninstall). `gradle.properties` keeps APKs installed after the test so
  the data can be pulled; `run_pipeline.py cleanup` uninstalls them.
- Dark mode: `run_pipeline.py darkmode` restores the original UI mode in `finally`.
- v1 leftovers on the phone (`/sdcard/knowledge_pack_screenshots`) removed only by `cleanup --legacy`.
- Gotcha: v1 tree.xml files are UTF-16 (PowerShell redirect) -- use `privacy.read_tree()`.
  Never write device dumps through PowerShell `>`.

## Known gaps (backlog -- confirm priorities with the owner)
- Quality pass done 2026-11-30 on Cricbuzz run `knowledge_pack/runs/20261130-204416` (44 screens):
  elements now come from the tree (perceiver.tree_elements), model only gives purpose/type/key_actions;
  form_fields capped by real EditText count; journeys = BFS shortest paths + `navigation[]` edges;
  viewer uses JPEG previews (16 MB -> 2.7 MB). Older outputs kept in that run's `_previous_v1/`.
- Remaining: model sometimes mislabels purpose; key_actions sparse; observe mode can't name tapped
  element ("manual navigation"); transition frames become near-empty screens (could be filtered).
- Explore (automatic) mode not yet run on the real phone (Samsung SM-E146B, Android 15).
- Gemini (opt-in) uses deprecated `google.generativeai`; migrate to `google-genai` only if still wanted.
- adb is NOT on PATH: it lives in %LOCALAPPDATA%/Android/Sdk/platform-tools; run_pipeline.find_adb() handles it.
- No unit tests yet (privacy, perceiver.sanitize/tree_elements, synthesizer.build_journeys).

## Working agreements
- Ask before anything hardware/cloud/destructive; otherwise proceed with sensible defaults.
- Verify changes by running Python pipeline on **fixture/demo data**, not the phone, when possible.
- Keep [SAFETY.md](SAFETY.md) and this file updated when behaviour changes.
