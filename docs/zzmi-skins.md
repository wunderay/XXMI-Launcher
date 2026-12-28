# Switch ZZMI outfits in game

Build one profile for all characters you want to switch. Each character has an independent hotkey that cycles through vanilla and the outfits in its profile. ZZMI remembers the selection. Start the game or use its INI reload key once after installing or replacing the package. An outfit change from then on uses the selected character’s existing draw commands.

## Package your mods

Use Python 3.12 or later from the repository root. The version 2 builder needs an existing `Mods` directory and a new output folder outside every source folder. Sources cannot overlap. Create the output folder’s parent first.

1. Pick the working outfits for each character. Keep each original mod in its own folder, including its INIs, textures, mesh buffers, and HLSL. Keep the originals outside `Mods` or under a `DISABLED_` folder inside `Mods` to avoid duplicate overrides.
2. Create a `Profile.json` file. Each `source` is a local mod folder. Relative paths are based on the profile’s location. Use a lowercase identifier for each character and outfit. The optional `key` overrides automatic selection. Use a single key or a one-handed chord with a left-side letter or number and one modifier, such as `Alt+X` or `Shift+Q`. A bare key name uses that key alone. Rebuild a previously generated outfit package to update its bindings.

   ```json
   {
     "version": 2,
     "characters": [
       {
         "id": "character1",
         "outfits": [
           {"id": "jacket", "source": "SourceMods/Jacket"},
           {"id": "armour", "source": "SourceMods/Armour"}
         ]
       },
       {
         "id": "character2",
         "outfits": [
           {"id": "uniform", "source": "SourceMods/Uniform"}
         ]
       }
     ]
   }
   ```

3. Run `python tools/ZZMISkins/build.py path/to/Profile.json --mods-dir "path/to/ZZMI/Mods" --output "path/to/ZZMI/Mods/Outfits"`. The tool reads installed bindings and writes a new package with its shortcuts in `Switcher.ini`. It leaves the source mods intact. Keep one generated outfit package enabled. To update, build into a new folder, then disable the old package and enable the new one before reloading.
4. Press the character’s shortcut listed in `Switcher.ini`. The first option is vanilla. The remaining options follow `outfits` in order. Select vanilla before reordering outfits so a remembered position points to your intended appearance.

An explicitly chosen key that overlaps an existing binding fails the build. Omit `key` to let the builder choose. The first automatic choice is **Alt+X**. The builder falls back to another chord when an installed INI could fire on the same keys, including bindings in disabled outfit sources. Automatic fallbacks also stay within reach of the left hand. An audit of 20 upstream and example INIs left the first choice available. [Stock ZZMI](https://github.com/leotorrez/ZZMI-Package/tree/46dc588d0e1fdb8f04bde7959c6aa44b75280004/ZZMI) · [Sigrid example](https://github.com/Satan1c/ZZMI_tools/blob/175bfa280db0f8ed5195b791db88c406e47219af/VersionFixerGenerator/PlayerCharacterData/SigridSportswear/resources/Sigrid.ini)

## Compatibility

Package working ZZMI mesh and texture mods with hash-based overrides. The copied graph retains vertex and index buffers, resources, custom shaders invoked by the mod, and internal merged-mod toggles. Ordinary command-only `ShaderRegex` hooks can be guarded too. Keep required shared ZZMI libraries installed. Hard-coded `Mods` namespace paths, static shader patches, global presets, fuzzy resource selectors, and custom includes require manual adaptation. The tool reports an unsupported section or external asset rather than installing a partial package.

Some mesh mods need larger D3D11 buffers before their commands run. Set `"allow_buffer_resize": true` in the profile to opt in. ZZMI provisions those buffers when it loads the package. Vanilla restores the original draw while the larger capacity remains allocated. Leave the setting off if you want vanilla without that allocation.

The first use of an outfit can still incur resource preparation with a cold cache. Verify mesh deformation, materials, distance variants and shortcut latency in Zenless Zone Zero on Windows with your specific mod set.

## Texture profiles

Version 1 requires a `key` field for each character. A version 1 profile lists material replacements per exact draw instead of copying a source mod. Use this format if you already have authored draw mappings and DDS files. `--mods-dir` adds an installed hotkey scan. The command writes `Outfits.ini` next to the profile, keeps the relative texture paths and refuses to overwrite an unrelated INI.
