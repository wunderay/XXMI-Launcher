# Audit duplicate ZZMI fit passes

Use Python 3.10 or newer from the repository root. No game, GPU, or extra Python packages are needed.

~~~powershell
python tools/perf/optimize_zzmi_fit.py --mods ".\sample\Mods"
python tools/perf/optimize_zzmi_fit.py --mods ".\sample\Mods" --stage ".\fit-review"
python -B tests/test_zzmi_fit_optimizer.py
~~~

Both audit commands print JSON to standard output. The first reads files only. The second writes only changed INIs to a new directory outside the input tree, preserving relative paths. Review the diffs and source hashes before using any proposed change. The tool never installs changes. Run on a stable copy of the Mods folder.

The first pass looks for a single read-only vertex or compute input paired with a separate typed copy from the same 40-byte position file. The writable copy remains separate. The second pass recognizes generated regional fit commands with matching inputs, slider bindings, shader, field, dispatch and output layout. It redirects duplicate detail levels to a shared result and retains the original draw fallback.

Disabled paths are skipped. Active links, overlapping output paths and existing destinations are rejected. Ambiguous inputs, shared namespaces, unknown resource uses and external references can prevent optimization. The report lists source buffer sizes. It does not measure memory savings or game frame times. Test supported outfits and detail levels independently.

## Measure duplicate atlas blocks

Run `python tools/perf/pack_atlas.py PATH.dds` on a legacy single-mip DX10 RGBA8 atlas with straight alpha. The source must be 2,048 pixels wide with a height divisible by 128 and at most 16,384 pixels. The checker packs in memory and compares every block including the neighboring texels used by bilinear filtering. Its JSON report includes the original and packed byte counts. The command leaves the source unchanged. A packed atlas needs a matching reader. Other widths and formats are outside this layout.
