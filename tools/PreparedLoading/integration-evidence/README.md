# Normal integration verification

XXMI Launcher installs and updates model importers for Windows games. This [verification record](verification.json) covers an earlier test of prepared loading, updates and recovery. The Windows results apply to the recorded revisions. See [current build status](../COMPLETION-STATUS.md) for the v1.4.6 port.

The source-only `native-history.bundle` preserves the native branch through
`58a87cbce73c8888c0df88cd6fa175fff2efbb16`, based on public upstream
`a7847eae82aaac32175c9a7d199673d5c9323bcd`. Verify/fetch it in a clone
containing that base; `native-candidate.json` and `native.patch` bind the same
commit/tree. The bundle is source history, not a deployable package.

Publisher signing, the maintained MSI release workflow and actual-game
qualification remain external requirements. See [installation and recovery](../NORMAL-INSTALLATION.md).
