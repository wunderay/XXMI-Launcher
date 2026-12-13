# XXMI-Launcher

- When working alongside Avalon, follow its branch, commit, decision-log, and
  roster rules. This checkout remains the standalone XXMI fork.
- Keep the project work and validation status in `agents/STATUS.md`.

- The launcher is Windows-only; the GUI cannot run on Linux.
- Fast check (Linux, needs the `cryptography`, `psutil` and `pillow` pins from `requirements.txt`):
  `PYTHONPATH=src/xxmi_launcher python3 -m unittest discover -s tests -q`
  Expect OK with about 31 skips (Windows-only, plus tests needing packages not installed). Without `PYTHONPATH`, 3 modules fail with `No module named core`.
- CI runs the same command in `.github/workflows/linux-tests.yml` (PRs and main).
- Exact-byte evidence: never edit, re-encode, normalize line endings in, or regenerate anything under
  `development-builds/`, tracked binaries, or `.gitattributes`-protected files
  (e.g. `tools/PreparedLoading/native.patch`). Hashes and MSI/payload bytes are verified exactly.
