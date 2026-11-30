# Device & Data Safety Protocol

This project drives a real Android phone over USB. These steps protect the owner's personal data.

## Before plugging in the phone
1. **Back up the phone** (Google One / Photos backup, or your OEM backup) — cheap insurance.
2. Prefer an **emulator** or a **spare/test phone**. If using the personal phone, consider a
   separate Android user profile or work profile with no personal accounts.
3. Pick a **safe target app**: a demo/open-source app (e.g. Wikipedia) or an app logged in with a
   **test account**. Never target banking, UPI/payments, messaging, email, social, photos, or
   contacts apps.
4. Turn on airplane mode + Wi-Fi only if the target app doesn't need mobile data (prevents SMS/calls).

## USB debugging hygiene
- Enable Developer options → USB debugging **only for the session**; revoke authorizations and
  turn it off afterwards (Developer options → *Revoke USB debugging authorizations*).
- Only accept the RSA prompt for **this laptop**. Keep the phone unlocked and **watch it** while
  the explorer runs; unplug the cable immediately if it leaves the target app.
- Check `adb devices` shows exactly one, expected device before any command.

## What the tooling may and may not do on the phone
| Allowed (after you confirm) | Never |
|---|---|
| Install/run the explorer test APK | Uninstall apps, `pm clear`, wipe, reboot, fastboot |
| Launch the allowlisted target app | Interact with any other app |
| Write/read **only** `/sdcard/Android/data/com.revrag.explorer/` | Delete or overwrite anything else on storage |
| `adb pull` those folders to the laptop | `adb push` over existing files, `adb backup/restore` |
| Toggle dark mode **and restore it** | Change other settings (`settings put`, permissions) |

These are enforced for Claude Code in [.claude/settings.json](.claude/settings.json).

## Captured data on the laptop
- `knowledge_pack/raw|perceived|screenshots|runs` are **gitignored** — never commit or upload them.
- Screenshots go to Gemini only via `process --upload`, and only the **redacted** copies
  (`<run>/redacted/`, review them first). Unparsable screens are blocked, never sent.
- New runs go to a new timestamped folder; nothing is deleted without a backup.

## After a session
1. `python run_pipeline.py cleanup` — uninstalls only `com.revrag.explorer*`, which also removes
   its capture folder. Add `--legacy` once to remove v1's `/sdcard/knowledge_pack*` folders.
2. Dark mode is restored automatically by `darkmode`; still glance at it.
3. Turn off USB debugging; revoke authorizations.
4. Review new files in `knowledge_pack/` and delete any capture you don't want kept.
