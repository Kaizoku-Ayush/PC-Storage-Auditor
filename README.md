# PC Storage Auditor

A Windows desktop app that shows what fills your drives, explains what might be safe to remove, and moves only the files you approve to the Recycle Bin.

It is not an automatic cleaner. It never deletes anything for good, never empties the Recycle Bin, and has no network code.

## Start

1. Install [uv](https://docs.astral.sh/uv/) if you don't have it: `winget install astral-sh.uv`
2. Open `start.cmd`. The first start downloads the app's Python packages; later starts need no internet.
3. Open `verify.cmd` once. Cleanup stays switched off until the safety tests pass on your PC.

Start the app normally, not as administrator. Cleanup refuses to run with administrator rights.

For a desktop icon, right-click `start.cmd`, then **Show more options > Send to > Desktop (create shortcut)**.

## Use

1. **Dashboard**: run the scans in order. Phase 1 covers your own and temporary folders, Phase 2 all of C:, and Phase 3 is a list of sizes on Z:. Scanning only reads. You can stop and carry on later.
2. **Review workspace**: look at each suggestion and its reason, then approve it, by button or by dragging it to the queue. This only records your choice.
3. **Duplicates**: compare files with identical content. You choose which copy to remove.
4. **Final review**: everything approved is checked again and listed. **Move N files to Recycle Bin** asks for confirmation, with Cancel as the default.
5. **History**: what was moved, what was skipped and why, with before and after figures.

**To undo a cleanup**, open the Recycle Bin, select the files and choose Restore.

Moving files to the Recycle Bin does not free space. Emptying it does, and then the files can't be restored. Windows can also clear old items itself: see Settings > System > Storage > Storage Sense.

## What the safety levels mean

| Level | Meaning | Can be approved |
|---|---|---|
| High confidence | A known kind of temporary or cache file in a known place, and old enough | Yes, also as a group |
| Review required | Yours to judge, such as old installers and archives | Yes |
| Protected | Windows, programs, settings, games, saves, databases, keys, recent temporary files | No |
| Unknown | No rule recognises it | No |

OneDrive files are approved one at a time with a warning, because removing them also affects the cloud and your other devices. Online-only files can't be approved.

## What is checked before each file is moved

The app skips the file and says why if any of these fail:

- You approved this exact file, and its identity, size and date are unchanged.
- Its path has not become a link or moved elsewhere, and is inside the scanned folders.
- The safety rules, applied again, still allow it.
- No program is using it, and it is not marked read-only.
- It fits in the Recycle Bin without pushing older items out.

The file is then held so no program can change it during the move, and the app confirms it arrived in the Recycle Bin. If anything unexpected happens, the whole cleanup stops.

A cleanup can start only if the safety tests passed for this exact version of the code, the latest scan is finished, the app is not running as administrator, and a trial file was just recycled and restored.

## Settings

Optional. Create `data\settings.json`, then restart the app. A mistake in the file stops the app with an explanation instead of being ignored.

```json
{
  "drives": {"C:": "analyze", "Z:": "inventory"},
  "exclusions": ["C:\\Users\\me\\Work"],
  "cleanup_folders": []
}
```

- `drives`: the only drives the app may scan. `analyze` allows suggestions; `inventory` only lists sizes.
- `exclusions`: folders that are never scanned or suggested.
- `cleanup_folders`: folders on an inventory drive where suggestions are allowed.

## Commands

These only read your files. Close the window first.

```
start.cmd scan --phase 1
start.cmd resume
start.cmd duplicates
start.cmd report
```

## Where things are kept

| Place | Contents |
|---|---|
| `data\audit.db` | Scan lists, hashes, your decisions and the full log. Never file contents. About 300 MB per million files |
| `data\reports\` | Scan and cleanup reports |
| `data\errors.log` | Unexpected errors, if there were any |
| `data\recycle-test\` | The app's own trial file |
| `%USERPROFILE%\.venvs\pc-storage-auditor` | The app's Python packages |

When a newer scan replaces an older one, the older file list is dropped and its space reused. Decisions, cleanups and the log are kept.

To remove the app, delete its folder and the Python packages folder above.

## Limits

- Cleanup only works on the drive that holds the app's folder, because the Recycle Bin is only tried out there. Keep the app on C: to clean C:.
- "In use" means right now. A program may still want an unlocked file later.
- Folders that need administrator rights are reported as not readable, and skipped.
- OneDrive is recognised. Other sync services, such as Dropbox or Google Drive, are not, so removing a file there may also remove it elsewhere.
- Windows' last-opened dates are shown but never used as evidence.
- Each cleanup leaves one record of about 0.5 KB in the Recycle Bin's hidden folder, from restoring the trial file.
- The safety checks guard against mistakes and changed files. They can't protect against malicious software already running under your account.

## For developers

```
uv run pytest              # the normal suite
uv run pytest -m slow -s   # window speed with a million files
```

Only `cleanup/recycle.py` may take a file from its place. `tests/test_source_safety.py` fails if deletion, network or registry-writing code appears anywhere else.
