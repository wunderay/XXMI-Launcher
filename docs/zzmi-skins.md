# Curated ZZMI texture outfits

The outfit generator registers one set of texture overrides per known Zenless Zone Zero character. A character’s **Ctrl+Alt** shortcut cycles through the original appearance and the outfits in its profile, without an INI reload after registration. Each character has its own selection. The launcher does not need to stay open for the hotkeys.

## Set up the profile

1. In a separate authoring folder, assemble the replacement DDS textures and identify the exact indexed draw targets from a matching ZZMI capture. Use the stock ZZMI texture binding support. The profile format covers diffuse, normal, light, and material maps. It works with texture-only outfits and explicit draw mappings.
2. Create `Profile.json` next to the textures. Use a character-specific index buffer hash, first index, and index count for every affected draw, including each verified distance variant. An outfit can leave any draw alone by omitting that draw from its list. The sample hash and index values are illustrative.

   ```json
   {
     "version": 1,
     "characters": [
       {
         "id": "character1",
         "key": "F1",
         "outfits": [
           {
             "id": "blue",
             "draws": [
               {
                 "hash": "0123abcd",
                 "first_index": 0,
                 "index_count": 300,
                 "textures": {"diffuse": "Textures/Blue.dds"}
               }
             ]
           }
         ]
       }
     ]
   }
   ```

3. Run `python tools/ZZMISkins/build.py path/to/Profile.json`. Place the profile folder, with its generated `Outfits.ini` and DDS files, inside the configured ZZMI `Mods` directory. Keep the original variant INIs for these same characters disabled to avoid conflicting overrides. Install one generated profile with all managed characters inside it. Start the game or press **F10** once to register new or updated profile files.
4. Press **Ctrl+Alt+F1** for the sample character. Selection `0` leaves the draw untouched. Each option corresponds to the order in `outfits`, and the selection is remembered by ZZMI. Return to the original appearance before reordering outfits in an existing profile. Choose a different unused key for each character. Keys can be letters, digits, or F1–F12 except F10.

Use letters, numbers and underscores in DDS paths where possible. Directories and filenames are relative to the profile and use `/` separators. Rebuilds update the generated INI atomically and leave unrelated INIs alone.

The generator is for manually curated texture sets. Arbitrary mod INIs, geometry replacements, custom shaders, and textures requiring custom draw logic need their own compatibility work. The first use of an outfit can still incur resource preparation on a cold cache. The fixtures exercise independent cycling commands, vanilla selection, and conflict rejection. Visual results and switch latency need a ZZMI session on Windows with the selected textures and draw targets.
