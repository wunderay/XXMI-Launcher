# Release qualification status

No importer or game version is release-qualified by this tooling. The reported
collector 0.1.6 baseline has not supplied its original raw local files here.
Synthetic examples explicitly fail actual-game qualification.

The launcher supports ordinary authenticated updates, recovery and repair. The fork also supports an opt-in [development DLL](../NORMAL-INSTALLATION.md#optional-fork-dll) identified by two exact file hashes. Selecting a build does not qualify an importer or authorize publisher distribution.

## Historical checks

The [full Windows run](https://github.com/wunderay/XXMI-Launcher/actions/runs/40231123585)
passed at launcher `c7749bfc00e47bdebf10d0d95d045e413ea2473d` and native
`58a87cbce73c8888c0df88cd6fa175fff2efbb16`: 101 lifecycle/qualification tests,
9 distribution/real-GUI tests, 4 capability CLI tests and the complete native
synthetic/parser/runtime/WARP suites. Downloaded source and payload artifacts
were verified. These are automated development checks, not game acceptance.

The fork later implemented a [development MSI](../../Installer/README.md) and tested its lifecycle with inert fixtures. The [historical download was withdrawn](../../../development-builds/installer/1202392c4aea/SECURITY-STATUS.md) after a reported Defender detection. The [v1.4.6 native build](../COMPLETION-STATUS.md#fork-builds) has separate Windows fixture evidence.

## Still required

Original baseline inspection, paired actual-game scenarios, independent visual and timing acceptance, real recovery observations, full matrix evidence and authorized publisher signing remain open. The fork's launcher ZIP and synthetic tests do not satisfy these requirements. See the [evidence protocol](README.md).
