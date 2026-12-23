# XXMI-Launcher

- When working alongside Avalon, follow its branch, commit, decision-log, and
  roster rules. This checkout remains the standalone XXMI fork.
- Keep the project work and validation status in `agents/STATUS.md`.

## Working on the owner's computer

- Keep work, temporary files and test outputs under the projects directory on C:.
  Read only project files and the specific installation paths the owner identifies.
  Do not browse personal folders, personal files or other drives.
- Treat live installations as read-only. Never start ZZMI or Zenless Zone Zero
  directly, through the launcher or in tests. Inspect their DLLs statically.
  Use isolated tests with synthetic data and mocked process calls.
- Limit diagnostics to the fields needed for the task. Keep personal data,
  machine-specific paths, local settings, logs and captures out of commits and
  shared reports. Stage named files and check the staged diff before pushing.
- Preserve existing work. When finished, remove only the temporary files and
  checkouts created for the task.

## Validation

- The launcher is Windows-only; the GUI cannot run on Linux.
- Fast check (Linux, needs the `cryptography`, `psutil` and `pillow` pins from `requirements.txt`):
  `PYTHONPATH=src/xxmi_launcher python3 -m unittest discover -s tests -q`
  Expect OK with about 31 skips (Windows-only, plus tests needing packages not installed). Without `PYTHONPATH`, 3 modules fail with `No module named core`.
- CI runs the same command in `.github/workflows/linux-tests.yml` (PRs and main).
- Exact-byte evidence: never edit, re-encode, normalize line endings in, or regenerate anything under
  `development-builds/`, tracked binaries, or `.gitattributes`-protected files
  (e.g. `tools/PreparedLoading/native.patch`). Hashes and MSI/payload bytes are verified exactly.
