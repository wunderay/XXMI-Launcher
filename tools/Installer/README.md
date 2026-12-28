# Original XXMI Launcher installer

XXMI Launcher manages model importers for Windows games. This WiX project builds a development MSI from the [launcher payload](../PreparedLoading/LAUNCHER-PACKAGING.md). The fork's release ZIP uses a separate workflow.

**The historical development MSI was withdrawn after a Defender detection.** Keep it quarantined. See the [security status](../../development-builds/installer/1202392c4aea/SECURITY-STATUS.md).

## Build and inspect

From the repository root, use an elevated PowerShell 7 on Windows x64 with Python 3.12 x64 and preinstalled WiX 3.14. Pass `-WixBin` to the MSI script if it cannot find `candle.exe` and `light.exe`. Use fresh output directories. A rebuild removes prior MSI output and receipts. Use the same version in both steps, with numeric components up to `255.255.65535`. The version below is an example.

```powershell
./tools/PreparedLoading/build-launcher.ps1 -OutputDirectory ./work/launcher-package -Version 2.4.10
./tools/Installer/build-msi.ps1 -Payload ./work/launcher-package/install-payload -Version 2.4.10 -OutputDirectory ./work/installer -Python ./work/launcher-package/build/venv/Scripts/python.exe
```

The builder validates the clean source, exact payload hashes and numeric version,
generates original authoring, compiles with default ICE validation, then inspects
the MSI database and embedded cabinet without installing or running the payload.
Build, authoring and validation receipts accompany the MSI and its SHA-256.
No build tool is downloaded by the MSI helper.

The installer preserves XXMI's UpgradeCode, machine registration and writable
application layout. It honors `APPDIR` and `CREATE_SHORTCUTS`, uses the registered
installation directory on upgrade, and removes only installer-owned files and
empty directories. Configuration, Mods and unrelated files are retained. It
does not launch the launcher or a game after installation.

The `Original launcher MSI` workflow builds the real MSI but never installs it.
Separate inert fixtures use unique product/registry identities to test install,
upgrade, repair and uninstall on an already privileged disposable Windows runner.
These tests cannot request elevation and are disabled for ordinary local runs.
The updater tests cover standard MSI windows, legacy installer descendants, fast
completion, failure and numerical version ordering.

Development builds are unsigned and identify XXMI Launcher contributors as the
manufacturer. They are not an official SpectrumQT release, and do not bypass
publisher verification for native library updates. Real-game visual/performance
qualification is independent of installer qualification.
