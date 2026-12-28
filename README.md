<h1 align="center">XXMI Launcher</h1>

<p align="center">XXMI Launcher is a Windows app that installs and manages model importers and mods for six games.</p>

This fork adds tools for the Zenless Zone Zero Model Importer (ZZMI), including ZIP imports, backups and an offline model viewer. The guides describe the source on `main`. For example, the [v2.5.2 release](https://github.com/wunderay/XXMI-Launcher/releases/tag/v2.5.2) predates **Mod hash updates** and **Fork XXMI DLL**.

[Installation](#installation) · [Features](#features) · [Model importers](#included-model-importers) · [Development](#development) · [Credits](#support-this-project) · [License](#license)

## Installation

### This fork on Windows x64

1. Get `XXMI-Launcher-X.Y.Z-win-x64.zip` and its `.sha256` file from [this fork's releases](https://github.com/wunderay/XXMI-Launcher/releases). Choose the Windows ZIP labeled `win-x64`.
2. Compare the ZIP's SHA-256 with the release digest. For example, in PowerShell run `Get-FileHash .\XXMI-Launcher-2.5.2-win-x64.zip`, substituting your version. The executable is unsigned and requests administrator rights. A matching hash confirms file integrity only.
3. Extract the entire `XXMI Launcher` folder to a writable location. Keep `Themes`, `Locale` and `Resources` together. Open `Resources\Bin\XXMI Launcher.exe`.
4. Select a game tile, open its importer icon and choose **Install**. The launcher downloads the importer and libraries separately.

**Updates.** Launcher self-updates use [SpectrumQT's upstream channel](src/xxmi_launcher/core/packages/launcher_package.py). A newer upstream version can replace the fork. To keep the fork, open **Settings → Launcher → Updates**, turn off **Auto Update** and use this fork's releases for launcher upgrades. Turning off automatic updates also affects importer updates.

**Security.** Leave blocked downloads quarantined. The experimental [development MSI was withdrawn](development-builds/installer/1202392c4aea/SECURITY-STATUS.md) after a Defender detection. Do not restore it or disable protection. Files in `development-builds/` record specific builds and checks. Use the release channel for the launcher.

### Upstream distribution

[SpectrumQT's releases](https://github.com/SpectrumQT/XXMI-Launcher/releases/latest) provide the upstream launcher. Its online MSI offers **Quick Installation** (default `%AppData%\XXMI Launcher`) and **Custom Installation**. For the upstream portable ZIP, install the [Visual C++ x64 Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe) and extract the whole folder before opening the executable under `Resources\Bin`. Fork features can differ.

The Google Play Games edition of Wuthering Waves is unsupported. The launcher runs on Windows. Linux supports the automated tests below. Wine compatibility of this fork is unverified.

## Features

Choose an importer to manage its installation, game path, launch settings and updates. ZZMI uses **Direct** when an older configuration selects **Hook**. **Skip** remains available. Other importers keep their own settings.

| In Settings → ZZMI | What it does |
| --- | --- |
| [Mod backups](docs/mod-backups.md) | Saves and restores the **entire launcher folder**, including other contained importers and saved choices. |
| [Mod downloads](docs/zzmi-mod-inbox.md) | Watches a folder for completed ZIPs. Imports with known override conflicts start disabled. |
| [Mod hash updates](docs/mod-hash-updater.md) | Applies reviewed fixes in the background when the catalog covers the installed patch. |
| [Performance recording](docs/zzmi-performance.md) | Records local frame timings with a compatible PresentMon installation. |

The [outfit builder](docs/zzmi-skins.md), [offline viewer](docs/zzmi-viewer.md) and [fit optimizer](docs/zzmi-fit-optimizer.md) are separate tools. See [distance mappings](docs/zzmi-lod.md) for missing levels of detail. [Prepared loading](tools/PreparedLoading/NORMAL-INSTALLATION.md) is experimental. Review the rollback limits before selecting a fork DLL. No in-game speedup is established.

![XXMI Launcher game selection](public-media/XXMI%20Launcher.jpg)

## Included Model Importers

| Game | Package |
| --- | --- |
| Arknights: Endfield | [EFMI](https://github.com/SpectrumQT/EFMI-Package) |
| Wuthering Waves | [WWMI](https://github.com/SpectrumQT/WWMI-Package) |
| Zenless Zone Zero | [ZZMI](https://github.com/leotorrez/ZZMI-Package) |
| Honkai: Star Rail | [SRMI](https://github.com/SpectrumQT/SRMI-Package) |
| Genshin Impact | [GIMI](https://github.com/SilentNightSound/GIMI-Package) |
| Honkai Impact 3rd | [HIMI](https://github.com/leotorrez/HIMI-Package) |

## Development

Build the [Windows launcher payload](tools/PreparedLoading/LAUNCHER-PACKAGING.md) with 64-bit Python 3.12. The [installer project](tools/Installer/README.md) and [native prepared-loading build](tools/PreparedLoading/README.md) have separate prerequisites and outputs.

For the [Linux tests](.github/workflows/linux-tests.yml), use a Python 3.12 virtual environment at the repository root. Install only the Linux test dependencies from [requirements.txt](requirements.txt). The full file includes Windows packages.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install $(grep -E '^(cryptography|psutil|pillow)==' requirements.txt)
PYTHONPATH=src/xxmi_launcher python3 -m unittest discover -s tests -q
```

Windows integration tests and tests needing optional packages can skip. See the [offline evidence checks](tools/PreparedLoading/qualification/README.md) for what a synthetic test can prove.

## Support This Project

The upstream launcher and importer teams maintain the projects this fork builds on. You can support them below.

### XXMI Launcher
- **Creator & Maintainer**: [SpectrumQT](https://github.com/SpectrumQT) ([Patreon](https://patreon.com/SpectrumQT))
### ZZMI
- **Creator**: [LeoTorrez](https://github.com/leotorrez) ([Ko-Fi](https://ko-fi.com/leotorrez)), [Scyll](https://gamebanana.com/members/2644630) ([Ripe](https://gamebanana.com/members/2644630)), [SilentNightSound](https://github.com/SilentNightSound) ([Ko-Fi](https://ko-fi.com/silentnightsound))
- **Maintainers**: [SinsOfSeven](https://github.com/SinsOfSeven) ([Ko-Fi](https://ko-fi.com/sinsofseven)), [LeoTorrez](https://github.com/leotorrez) ([Ko-Fi](https://ko-fi.com/leotorrez)), [Gustav0](https://github.com/Seris0) ([Ko-Fi](https://ko-fi.com/gustav0_)), [Scyll](https://gamebanana.com/members/2644630) ([Ripe](https://gamebanana.com/members/2644630)), [Satan1c](https://gamebanana.com/members/2789093) ([Patreon](https://patreon.com/Satan1cL))
### SRMI
- **Creator**: [SilentNightSound](https://github.com/SilentNightSound) ([Ko-Fi](https://ko-fi.com/silentnightsound))
- **Maintainers**: [SinsOfSeven](https://github.com/SinsOfSeven) ([Ko-Fi](https://ko-fi.com/sinsofseven)), [LeoTorrez](https://github.com/leotorrez) ([Ko-Fi](https://ko-fi.com/leotorrez)), [Scyll](https://gamebanana.com/members/2644630) ([Ripe](https://gamebanana.com/members/2644630)), [Gustav0](https://github.com/Seris0) ([Ko-Fi](https://ko-fi.com/gustav0_))
### GIMI
- **Creator**: [SilentNightSound](https://github.com/SilentNightSound) ([Ko-Fi](https://ko-fi.com/silentnightsound))
- **Maintainers**: [LeoTorrez](https://github.com/leotorrez) ([Ko-Fi](https://ko-fi.com/leotorrez)), [SinsOfSeven](https://github.com/SinsOfSeven) ([Ko-Fi](https://ko-fi.com/sinsofseven)), [Gustav0](https://github.com/Seris0) ([Ko-Fi](https://ko-fi.com/gustav0_)), [Nurarihyon](https://github.com/NurarihyonMaou) ([Ko-Fi](https://ko-fi.com/nurarihyonmaou))
### HIMI
- **Creator**: [SilentNightSound](https://github.com/SilentNightSound) ([Ko-Fi](https://ko-fi.com/silentnightsound))
- **Maintainers**: [LeoTorrez](https://github.com/leotorrez) ([Ko-Fi](https://ko-fi.com/leotorrez)), [SinsOfSeven](https://github.com/SinsOfSeven) ([Ko-Fi](https://ko-fi.com/sinsofseven))
### WWMI
- **Creator & Maintainer**: [SpectrumQT](https://github.com/SpectrumQT) ([Patreon](https://patreon.com/SpectrumQT))
### EFMI
- **Creator & Maintainer**: [SpectrumQT](https://github.com/SpectrumQT) ([Patreon](https://patreon.com/SpectrumQT))

## License

XXMI Launcher is licensed under the [GNU General Public License v3](LICENSE).
