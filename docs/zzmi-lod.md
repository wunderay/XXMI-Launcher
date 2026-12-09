# ZZMI LOD mappings

ZZMI can generate missing distance overrides during archive import when a mod includes a verified mapping. The generated INI reuses the source skin’s meshes, textures, and commands. It uses the authored game draw selectors to apply those replacements at additional distances.

Include one `xxmi-zzmi-lod.json` alongside the source INI or in an ancestor folder within the mod archive. The values below are synthetic. Use the installed Zenless Zone Zero executable’s four-part file version and the hash of the exact source INI bytes, including line endings.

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
- Use version-matched selectors and confirm that the target draw slots and skinning accept the source mod’s resources. Capture data or a reviewed mapping supplies the selectors and component correspondence. An agent can help review that mapping and inspect rendered captures.
- The launcher validates source bytes, version and overlapping exact draw selectors within the archive before writing `xxmi-generated-lods.ini` next to the source INI. Both INIs share the same namespace. Enable or disable the containing mod directory as a unit. When the launcher starts the game, it checks generated sidecars again. It can complete a deferred import once the installed version is known, or disable an outdated generated sidecar while preserving its bytes. Review the mapping again after a game or source mod update.
- Verify near, middle and far renders on Windows. Check animation, facial expressions and textures across transitions. Library-wide conflicts and compatibility with arbitrary skeleton layouts require in-game validation.

See how a published ZZMI modding tool derives target selectors from per-distance `hash.json` metadata. [LOD configuration generator](https://github.com/Satan1c/ZZMI_tools/blob/175bfa280db0f8ed5195b791db88c406e47219af/LoDsGenerator/LoDsGenerator.cs#L10)
