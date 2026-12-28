# Record ZZMI frame times automatically

The launcher can record Zenless Zone Zero frame timing through Windows Event Tracing. Once set up, recording starts with the game launch and stops when the game exits or after two hours. It continues if the launcher closes after starting the game. There is no overlay, hotkey, or input capture.

1. Download `PresentMon-2.6.1-x64.exe` from the official PresentMon release. [PresentMon 2.6.1](https://github.com/GameTechDev/PresentMon/releases/tag/v2.6.1)
2. Create `XXMI Tools` in Windows' Program Files directory and copy the executable into it. This uses the administrator-protected Program Files location. The launcher checks the exact SHA‑256 published for this release before starting it.
3. In **Settings → ZZMI → Performance recording**, leave **Record game frame times** enabled. Clear the checkbox to disable recording for future launches.

The launcher's `Performance/ZZMI` directory gets one timestamped folder per recording. `frames.csv` holds the timings, `presentmon.log` holds diagnostics, and `launcher.json` records the detected versions and requested cache settings. Requested settings do not establish that the renderer enabled a capability. The launcher can start the game even if PresentMon is missing or cannot start. Captures are stored locally.

To summarize a completed capture from a source checkout in PowerShell, set the capture path to the actual file.

```powershell
$env:PYTHONPATH = 'src\xxmi_launcher'
python -m core.zzmi_frame_capture 'C:\XXMI Launcher\Performance\ZZMI\<session>\frames.csv'
```

The summary uses the game swap chain with the most valid display intervals. It reports median, p95, p99 and the number of intervals over 33.33 ms by default. Append `--threshold-ms 16.67` to count intervals over one 60 Hz frame instead. `present` measures the game's present cadence, including frames dropped before display. `display` measures valid intervals between frames that reached display. With no valid display intervals the summary can still report present timing. Compare equivalent gameplay scenarios with the same graphics settings and frame cap to assess a change.

Recording, file prefetch and native preparation are separate. Mod file prefetch (`prefetch_mod_files`) defaults to off. The launcher’s **Experimental mod preparation** controls depend on the capabilities of the selected library. See [library selection and rollback](../tools/PreparedLoading/NORMAL-INSTALLATION.md). The Windows trace reports frame times. Measuring first-correct-frame switch latency or actual GPU residency requires matching rendered frames or native timing traces as well. See the [prepared-loading qualification guide](../tools/PreparedLoading/qualification/README.md).

## Character-menu GPU memory

Add `--gpu-memory` to a Windows offline viewer route to sample local and nonlocal GPU memory for the viewer process. Each step reports starting, peak and ending bytes, budget and largest gap between samples for each adapter. Use `--fresh` to force the model to render on every selection. Run a second pass with the completed-image cache enabled to measure revisits. Match the viewport, route and reference pixels between builds.

The sampler can also attach to an explicitly selected process during an authorized measurement. From the checkout, the following command writes a new CSV for an existing PID.

```powershell
python tools/ZZMIViewer/gpu_memory.py --pid $targetPid --seconds 60 --output gpu-memory.csv
```

CSV timestamps use the same Windows QPC clock as PresentMon's raw QPCTime. Align them with a recorded selection and the first complete frame. At 60 FPS, one frame lasts 16.67 ms. Record the selection-to-complete-model interval separately from frame cadence. Peaks are the highest sampled usage and can miss changes between reads. Each adapter entry covers physical node zero. The byte counts come from [Windows process video memory queries](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/d3dkmthk/ns-d3dkmthk-_d3dkmt_queryvideomemoryinfo).

## Measure repeated texture tiles on D3D11

The offline benchmark accepts single-mip BC7 DDS inputs with dimensions divisible by 256 on supported Windows hardware. It packs byte-identical 256 × 256 tiles once per texture, maps them back to every original position, and verifies all compressed blocks by reading them back from the GPU. The report separates preparation, upload to a GPU completion fence, and a compute pass sampling already-loaded textures.

Set `$files` to an array of the original DDS paths in the desired order. Use a new filename for each report and pack. Run the two measurements in fresh processes with the same ordered inputs.

```powershell
python tools/perf/bench_bc7_tiles.py --mode dense --report dense.json @files
python tools/perf/bench_bc7_tiles.py --mode prepare --pack pages.zip --report preparation.json @files
python tools/perf/bench_bc7_tiles.py --mode packed --pack pages.zip --report packed.json @files
```

The packed measurement reads the tile payload and its verified mapping during the timed preload. It checks the original DDS hashes and full GPU readback afterward. This experiment operates on a separate D3D11 device. Timing a whole model switch also requires its geometry, material setup, draw and first complete frame.

To measure the cost of doing the GPU work over several menu frames, use the same prepared pack and original files with the paced uploader.

```powershell
python tools/perf/bench_bc7_ticks.py --pack pages.zip --budget-mib 4 --map-pages 128 --hz 60 --report paced.json @files
```

The upload limit controls the number of physical texture bytes added in an update. The separate mapping limit controls how many virtual tiles can be assigned to their final positions in that update. The report includes the longest update through GPU completion, total lead time until every texture can be used, and sampled process GPU memory. The initial pack read occurs before the first update and has its own timing.
