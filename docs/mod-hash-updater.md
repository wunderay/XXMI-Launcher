# Mod hash updates

After a game patch changes asset hashes, the launcher rewrites the matching `hash = ` values in installed mods from one reviewed catalog: `Catalogs/ZZMI/mod-hash-catalog.json` on this fork's `main` (setting `mod_hash_catalog_url`; a local file path also works). It is ZZMI-only for now (setting **Update mod hashes after game patches**, on by default).

## When it runs

- At launch, after the mods optimizer, on a background thread. Launching never waits for it and its errors are only logged.
- It requests the catalog at most once per rolling 24 hours, failures included.
- When every mod is up to date for the installed game version, nothing is requested or scanned again until the game version changes.
- If the catalog has no entry for the installed version yet, it tries again the next day.
- A run that is stopped or killed partway (launcher closed, PC shut down) carries on next time. Progress is saved per file before each write, so no patch is ever applied to the same file twice.
- The updated-for-this-version mark is set only when every mod folder and file could be read and written. Otherwise the run is `partial` and is tried again.
- Each file is replaced atomically. A file another program holds open is staged and written on a later run, if it still has the bytes the update was planned from.
- Results: `Mod Hash Updates/ZZMI/last-run.json` in the launcher folder, and the launcher log.

## Notices

The next time the launcher window opens normally and is idle (no launch, update, dialogue or other task running), it shows once what the last update did: how many mod files were updated (and hash changes), which mods need a manual fix and why (a few listed, then "and N more"), and how many files were in use or changed and wait for a later launch. Runs with nothing to tell (up to date, skipped, waiting, failed) show nothing. The message is non-modal, so showing it never delays a launch, and quick launch (`--nogui`) never shows it; it waits for the next normal start. A report worth telling is kept in `notice.json` beside `last-run.json` until shown, so later quiet runs don't replace it; `notified.json` records the content key of the last one shown, so the same outcome is never shown twice. A damaged file only means no notice.

## What changes

Only the 8-digit value of `hash = ` lines, keeping its letter case. Every other byte stays the same. UTF-16 files, generated LOD sidecars (`xxmi-generated-lods.ini`), symlinked or hard-linked files, and linked folders are not edited. Nothing from a mod is run and no mod is downloaded.

Mods move forward from the catalog entry they were last updated for. On the first run, only the installed patch's entry applies: it fixes mods that worked before that patch. A mod is the shallowest folder that directly holds an `.ini` file, so folders that only group mods (`Mods/Agents/Anby`) count as separate mods. A mod that holds a `manual` hash is left alone and listed in the report.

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
- The whole catalog is rejected on any error: a bad hash, the same `old` twice in one patch, `old` equal to `new`, a hash in both `rules` and `manual`, a swap or chain inside one patch, an unknown key, or a repeated `game_version` (`3.4` and `3.4.0` are the same). The catalog must be fetched over HTTPS.
