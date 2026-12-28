# Import downloaded ZZMI mods

1. In **Settings → ZZMI → Mod downloads**, select an absolute path for trusted downloads and save the settings. The inbox and the existing ZZMI `Mods` directory must be separate. Neither can contain the other.
2. Save a `.zip` directly in the inbox. The launcher checks every two seconds while available, skipping subfolders. It waits for the file to remain unchanged across two scans.
3. The completed mod appears under the configured ZZMI `Mods` folder. ZZMI reads it the next time it loads its configuration. If the game is open, use ZZMI’s reload key, normally **F10**, when ready.

The launcher keeps the original ZIP. It preserves the archive’s directory layout inside a folder named for the download. A ZIP needs a mod INI and can contain up to 20,000 entries and 8 GiB of uncompressed data. Encrypted archives, links, unsafe names, `d3dx.ini` and unsupported files such as programs are rejected. Import results and rejection reasons appear in `XXMI Launcher Log.txt`.

The launcher checks `TextureOverride` and `ShaderOverride` hashes in active INIs up to 2 MiB each. A matching override type and hash installs the new mod in a `DISABLED_` folder. ZZMI skips that folder. This check protects common conflicts and can also catch legitimately shared overrides. Texture, mesh, and INI combinations should be verified together before activation.

Keep the generated `.xxmi-import.json` receipt. The launcher uses it to recognize a previously imported ZIP and manage [distance overrides](zzmi-lod.md). It never overwrites a matching active or disabled folder. If a different archive has the same name, review the existing folder before retrying.

Clear **Download folder** to turn off importing. Keep the launcher open during play if you want it to watch continuously. The launcher’s **Close Launcher After Game Start** setting controls whether the window closes after starting the game.
