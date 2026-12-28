---
name: Game Crash Report
about: Help us with game crash investigation
title: "[CRASH]"
labels: 3dmigoto, bug, crash, launcher
assignees: ''

---

⚠️ **Crash reports that do not follow the guidelines below will be removed.** ⚠️

---

## 📌 Read Before Reporting a Crash

Please describe when the crash happens, what changed and whether you can reproduce it. A crash can depend on the specific PC, game version, importer or mod. Change one variable at a time and record each result.

## 🔍 Crash Isolation Checklist

1. **Protect your settings first.** With the game closed, back up your files before repair or isolating mods. For ZZMI, [Mod backups](https://github.com/wunderay/XXMI-Launcher/blob/main/docs/mod-backups.md) covers the entire launcher folder. Keep the archive outside it.
2. **Check the game files.** Restart the computer and use the official game launcher's repair option if appropriate.
3. **Check the selected importer and library.** Record the launcher version, installation channel, importer, game version, library version and any selected fork build. A selected fork DLL blocks library updates and repairs. Read the [rollback instructions](https://github.com/wunderay/XXMI-Launcher/blob/main/tools/PreparedLoading/NORMAL-INSTALLATION.md#optional-fork-dll) before changing it. After deployment, rollback restores the entire saved `d3dx.ini`.
4. **Isolate your mods.** With the game closed, move user mods to a separate folder outside the importer. Keep the originals and their folder layout. Use the importer's normal repair option for managed files. Avoid deleting files from `Core` or `ShaderFixes`.

If moving mods out stops the crash, use the [Halves Method](https://leotorrez.github.io/modding/guides/troubleshooting#the-halves-method) to identify the mod or combination involved.

## 📤 Where to Submit Crash Reports

Report problems with this fork's launcher or library selection here. For game-specific crashes use the matching importer repository below.

### Diagnostics

Include the relevant error and version information from `XXMI Launcher Log.txt` in the installation folder. Remove tokens, private paths, account names and proxy settings before sharing. Do not upload full configurations, backups or captures.

- **EFMI (Arknights: Endfield)**  
  https://github.com/SpectrumQT/EFMI-package/issues

- **WWMI (Wuthering Waves)**  
  https://github.com/SpectrumQT/WWMI-Package/issues

- **ZZMI (Zenless Zone Zero)**  
  https://github.com/leotorrez/ZZMI-package/issues

- **SRMI (Star Rail)**  
  https://github.com/SpectrumQT/SRMI-Package/issues

- **GIMI (Genshin Impact)**  
  https://github.com/SilentNightSound/GIMI-Package/issues

- **HIMI (Honkai Impact)**  
  https://github.com/leotorrez/HIMI-package/issues
