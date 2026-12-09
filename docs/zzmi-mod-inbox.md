# Import downloaded ZZMI mods

1. In **Settings → ZZMI → Mod downloads**, browse to a folder you use for trusted mod downloads and save the settings.
2. Save a completed `.zip` there while the launcher is open. The launcher checks every two seconds and waits for the ZIP to stay unchanged between checks.
3. The completed mod appears under the configured ZZMI `Mods` folder. ZZMI reads it the next time it loads its configuration. If the game is open, use ZZMI’s reload key, normally **F10**, when ready.

The launcher keeps the original ZIP. It preserves the archive’s directory layout inside a folder named for the download. Archive paths, mod file types, and size are checked before the mod becomes visible. ZIPs containing programs, loose files without a mod INI, and other archive formats require separate handling. Import results and rejection reasons appear in `XXMI Launcher Log.txt`.

A new mod that shares a recognized override hash with an active mod is installed in a `DISABLED_` folder. ZZMI skips that folder. This check protects common conflicts and can also catch legitimately shared overrides. Texture, mesh, and INI combinations should be verified together before activation.

Clear **Download folder** to turn off importing. Keep the launcher open during play if you want it to watch continuously. The launcher’s **Close Launcher After Game Start** setting controls whether the window closes after starting the game.
