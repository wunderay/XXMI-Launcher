# ZZMI LOD mappings

ZZMI can generate missing level-of-detail (LOD) overrides during [ZIP import](zzmi-mod-inbox.md) when a mod includes a verified mapping. The generated INI reuses the source skin’s meshes, textures, and commands. It uses the authored game draw selectors to apply those replacements at additional distances.

Include exactly one `xxmi-zzmi-lod.json` alongside the source INI or in an ancestor folder within the mod archive. Use 1–256 aliases with integer `lod` values from 1 to 255. If the archive contains multiple mappings, the importer keeps the original LODs and logs a warning. The values below are synthetic. Use the installed Zenless Zone Zero executable’s four-part file version and the hash of the exact source INI bytes, including line endings.

```json
{
  "schema": 1,
  "game_version": "1.2.3.4",
  "source_ini": "skin.ini",
  "source_sha256": "replace with the SHA-256 of skin.ini",
  "aliases": [
    {
      "lod": 1,
      "section": "TextureOverrideBody",
      "target": {
        "hash": "aabbccdd",
        "match_first_index": 12,
        "match_index_count": 3
      }
    }
  ]
}
```

- The source INI needs an explicit `namespace = ...` preamble and a unique `TextureOverride` section for each referenced source draw. Specify exact integer index predicates when the source draw uses them. Map each required vertex or index buffer draw separately.
- Use version-matched selectors and confirm that the target draw slots and skinning accept the source mod’s resources. Capture data or a reviewed mapping supplies the selectors and component correspondence. An agent can help review that mapping and inspect an offline render of the replacement mesh.
- The launcher validates source bytes, version and overlapping exact draw selectors within the archive before writing `xxmi-generated-lods.ini` next to the source INI. Both INIs share the same namespace. Enable or disable the containing mod directory as a unit.
- Verify near, middle and far renders on Windows. Check animation, facial expressions and textures across transitions. Library-wide conflicts and compatibility with arbitrary skeleton layouts require in-game validation.

## After a game update

At ZZMI launch, the launcher checks active imported folders with a `.xxmi-import.json` receipt and a recorded mapping. Disabled folders and manually copied mods without a receipt are outside this check. The launcher keeps the existing overrides when the executable version changes. A matching versioned mapping can confirm the same overrides. Unverified changes and detected problems, such as missing local buffers referenced by the skin commands, create a JSON request in the launcher’s `Performance/ZZMI/LOD-Recovery` folder. Repeated launches update the same request for the same mod, installed game version, and sidecar bytes.

A mod author or agent can use the [offline mesh viewer](zzmi-viewer.md) to check replacement geometry, indices, and base-color textures with the game closed. Validating that the game still issues a particular draw requires draw evidence from that game version. After confirming a newer game version broke an override, review the replacement mapping, update `xxmi-zzmi-lod.json`, and save a local proof alongside the request. For `zzmi-lod-<id>.json` use `zzmi-lod-<id>.proof.json`.

```json
{
  "schema": 1,
  "game_version": "1.2.3.5",
  "sidecar_sha256": "copy the old sidecar SHA-256 from the request",
  "mapping_sha256": "SHA-256 of the reviewed replacement mapping JSON bytes",
  "failed_selector": {
    "hash": "aabbccdd",
    "match_first_index": 12,
    "match_index_count": 3
  }
}
```

Use the exact failed selector from the old sidecar, including each index predicate it declares. The proof records the reviewer’s confirmation. When the proof matches, the launcher can replace the sidecar on the next launch if the current mapping replaces that selector, retains the affected LOD level, and passes the conflict and resource checks. Changes within the same executable version are reported for review. The launcher checks the local files it can resolve and leaves other mods in place during repair.

## Diagnose detected breakage with Codex

Run the optional watcher from a regular, unelevated terminal with an installed Codex CLI. Point it at your configured ZZMI folder and the launcher’s LOD recovery queue.

```powershell
$repairs = 'C:\XXMI Launcher\Performance\ZZMI\LOD-Recovery'
New-Item -ItemType Directory -Path $repairs -Force
New-Item -ItemType File -Path (Join-Path $repairs '.zzmi-lod-watcher-enabled')
python tools/ZZMIViewer/watch_lod_repairs.py --requests $repairs --importer 'C:\XXMI Launcher\ZZMI' --codex (Get-Command codex.exe).Source
```

Only `repair-required` requests start a read-only Codex session. Review the request, mapping and INI text before opting in, since the configured Codex provider can receive these contents. The watcher uses one directory per request and saves the result in `proposals/<request-id>/proposal.md`. A version change that only needs verification does not start an agent. The proposal is separate from the installed mod. An exact draw proof and reviewed replacement mapping are still required for the launcher to rebuild an existing override. Remove the enable marker or stop the watcher to pause dispatch. Use `--once` for one queue check.

See how a published ZZMI modding tool derives target selectors from per-distance `hash.json` metadata. [LOD configuration generator](https://github.com/Satan1c/ZZMI_tools/blob/175bfa280db0f8ed5195b791db88c406e47219af/LoDsGenerator/LoDsGenerator.cs#L10)
