# XXMI libraries, optional fork builds and recovery

XXMI Launcher manages game model importers on Windows. The launcher application, its XXMI libraries and your mods are separate. Installing a launcher ZIP does not install a prepared-loading DLL.

Use the normal library updater for publisher releases. The importer settings show which preparation features the installed library supports. **Diagnostics** refreshes the runtime report. A ready state alone cannot establish in-game performance.

## Installation, update and recovery

The normal XXMI package path snapshots its authenticated prior package before
download replaces the manifest. A durable protected update record is written
before mutation. Deployment and recovery require the configured game processes
to be stopped and use protected staging handles. Interrupted operations retain
the recovery barrier until they are repaired.

The ordinary library recovery action restores the previous authenticated package
and managed preparation settings. It preserves Mods, nvapi and unrelated INI
content. A failed first installation offers Repair through the existing updater
when no previous version exists. Replayed preattempt bytes preserve original
files; they never grant publisher trust or permit loading unauthenticated code.

## Optional fork DLL

**Fork XXMI DLL → Install from ZIP...** is a separate, experimental option in the selected importer's settings. It requires an existing library installation that can be restored. Complete any pending repair first. Only an exact DLL and capability-file pair in [the launcher's built-in list](../../src/xxmi_launcher/core/fork_builds.py) is accepted. This checkout lists [`1.4.6-prepared.1`](../../development-builds/prepared-loading/73df9d35cc4d/BUILD-INFO.json). The ordinary updater still requires publisher authentication.

Selection stages the build for the next launch. Until rollback, XXMI library updates and repairs are paused and other importers cannot launch. Setting preparation to **Off** leaves the build selected.

Stop the game and use **XXMI libraries recovery → Status and rollback → Roll back** in the same importer.

| When you roll back | Result |
| --- | --- |
| Before deployment | Clears the selection. No game files change. |
| After deployment | Restores the previous libraries and **the entire `d3dx.ini` saved when you selected the build**. Save any later edits separately first. |

Both paths leave mods in place. This differs from normal package recovery, which restores managed settings while preserving unrelated INI edits.

## Native package producer

For the v1.4.6 port, [`build-native.ps1`](build-native.ps1) runs the patched
`tools/preparation-capabilities.py` against the built `d3d11.dll`.
[`package-development.py`](package-development.py) includes the DLL and
`PreparationCapabilities.json` in the development ZIP. The
metadata declares `release_stage: development`. The native tag workflow in
the archived v1.4.6 source packages DLLs only. Its ZIP alone cannot supply
the launcher's capability file.

The authorized native release owner must use the existing private release
process to sign the exact capability-file bytes, add its signature to
`Manifest.json`, sign the required DLLs, and authenticate the final outer ZIP
through the existing release signature. The public workflow does not possess
that signing authority. Adding an unsigned marker does not enable the feature.
The metadata must bind the exact deployed DLL hash.

## Launcher installation payload

`build-launcher.ps1 -OutputDirectory <task-folder> [-Version X.Y.Z]` produces
`install-payload/` with the established layout:

```text
Resources/Bin/XXMI Launcher.exe
Resources/Bin/_internal/...
Themes/...
Locale/...
LICENSE
LAUNCHER-BUILD.json
```

The helper only stages files. The fork's [release workflow](../../.github/workflows/release.yml) packages that tree as `XXMI-Launcher-X.Y.Z-win-x64.zip` with a separate checksum. The [installer project](../Installer/README.md) takes the same tree as input for a development MSI. See [packaging](LAUNCHER-PACKAGING.md) for prerequisites and verification.

Version `0.0.0` disables launcher self-update. Nonzero builds use the upstream launcher update channel. A version number does not add a signature.

The staging smoke test copies the exact payload to a separate path containing
spaces and runs its executable with only Windows System32 on PATH. It verifies
the PE version, every packaged file, bundled native dependencies, localization,
images and hidden CTk/Tkhtml widgets. It does not start Application, access the
network, invoke Windows Installer or launch a game. The executable's manifest requests
administrator rights (`requireAdministrator`), so the build and this smoke test run from an
elevated shell, and the packager refuses a build without that request. Additional
Windows tests construct the actual Importer settings and normal update buttons.

## Remaining release prerequisites

The upstream installed channel uses the regular launcher MSI. The
public launcher source does not contain its maintained MSI authoring/build
project, and `SpectrumQT/XXMI-Installer` is deprecated. The existing normal
updater already selects the MSI asset for an MSI installation and authenticates
downloads before installation.

The [original MSI project](../Installer/README.md) builds a development installer
from the standard payload with XXMI's existing scope, registry and upgrade
identity. It does not use GPMI packaging code or the unpublished upstream `.aip`.
The workflow compiles with default ICE validation, inspects the real MSI without
installing it, and tests install/upgrade/repair/uninstall using isolated inert
fixtures. [Windows qualification passed](https://github.com/wunderay/XXMI-Launcher/actions/runs/40268228471)
for producer `1202392c4aea7a682da81e63b8e41b6c98fbcc07`; the
[development MSI receipts](../../development-builds/installer/1202392c4aea/README.md)
remain available, but the download recommendation is withdrawn after a reported
Defender `Trojan:Script/Wacatac.B!ml` detection. See the
[security status](../../development-builds/installer/1202392c4aea/SECURITY-STATUS.md).
Those functional/integrity checks did not establish antivirus clearance.
The real MSI has not been installed by this work.

Official delivery still requires the release owner to build a compatible MSI,
include the normal launcher payload and publish the authenticated native package
described above. Windows Authenticode and project updater ECDSA signatures are
separate; the original build project supplies neither the existing publisher
private key nor authority to publish an accepted upstream update.

Real-game performance, complete first-eligible-frame appearance, recovery
observations and independent acceptance remain separate qualification gates.
Automated fixtures cannot establish that those gates have passed. See the
[qualification status](qualification/release-status.md) for the remaining evidence.
