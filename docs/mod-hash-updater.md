# Mod hash updates

ZZMI can update mod INIs when a game patch changes asset hashes. **Settings → ZZMI → Mod hash updates → Update mod hashes after game patches** is on by default. The launcher only applies entries from a reviewed catalog. The [catalog in this checkout](../Catalogs/ZZMI/mod-hash-catalog.json) has no patches yet, so a fresh installation using that catalog has no fixes to apply.

`mod_hash_catalog_url` defaults to the catalog on this fork's `main` branch. It also accepts a local file path. Network sources require HTTPS.

## When it runs

- At launch, after the mods optimizer, on a background thread. Launching never waits for it and its errors are only logged.
- It requests the catalog at most once per rolling 24 hours, failures included.
- Once a run marks the installed version up to date, the launcher skips catalog requests and scans until the game version changes. This also applies to mods added later.
- If the catalog has no entry for the installed version yet, it tries again the next day.
- A run that is stopped or killed partway (launcher closed, PC shut down) carries on next time. Progress is saved per file before each write, so no patch is ever applied to the same file twice.
- The updated-for-this-version mark is set only when every mod folder and file could be read and written. Otherwise the run is `partial` and is tried again.
- Each file is replaced atomically. The launcher stages locked files for a later run. It checks staged writes before the version and 24-hour checks and applies them only if the original bytes still match.
- Results: `Mod Hash Updates/ZZMI/last-run.json` in the launcher folder, and the launcher log.

## Notices

A normal startup checks the **active importer** for a pending report when the launcher is idle. It retries for about two minutes if settings, a dialog, a launch or other work is still open. Quick launch (`--nogui`) leaves the report for a normal start.

The notice lists updated files and hashes, mods needing manual work and files waiting for another attempt. It does not block launches. Quiet runs leave a pending `notice.json` intact beside `last-run.json`. The launcher records the last shown result in `notified.json` to avoid repeating it.

## What changes

Only the eight hexadecimal digits on matching `hash =` lines change. The updater preserves the surrounding bytes. INIs over 16 MiB, UTF-16 files, generated LOD sidecars (`xxmi-generated-lods.ini`), symlinked or hard-linked files, and linked folders are not edited. Nothing from a mod is run and no mod is downloaded.

Mods move forward from the catalog entry they were last updated for. On the first run, only the installed patch's entry applies: it fixes mods that worked before that patch. The scan includes disabled mods. Each loose INI in `Mods` counts separately. Below that, the first folder containing an INI and all its descendants count as one mod. For example, `Mods/Agents/Anby` and `Mods/Agents/Ellen` count separately if `Agents` has no INI. A mod that holds a `manual` hash is left alone and listed in the report.

## Catalog format

```json
{
  "format": 1,
  "importer": "ZZMI",
  "patches": [
    {
      "game_version": "3.4",
      "rules": [
        {"old": "0123abcd", "new": "89ef4567", "note": "Agent hair", "requires_any": ["deadbeef"]}
      ],
      "manual": [
        {"hash": "13572468", "reason": "Needs a bone remap, not only a hash change"}
      ]
    }
  ]
}
```

- `game_version` covers every game file version that starts with it (`3.4` covers `3.4.0.12345`). List every reviewed patch, even with no rules: an entry is what tells the launcher the patch was reviewed.
- Within one patch, a `new` hash may not also be an `old` hash (no swaps or chains): applying the patch to an already updated mod must change nothing. List such hashes under `manual`. Across patches they are applied in order, so a hash that changes and later changes back ends up right.
- `requires_any` limits a rule to mods that also hold one of those hashes, for values shared between assets.
- The whole catalog is rejected on any error: a bad hash, the same `old` twice in one patch, `old` equal to `new`, a hash in both `rules` and `manual`, a swap or chain inside one patch, an unknown key, or a repeated `game_version` (`3.4` and `3.4.0` are the same).
