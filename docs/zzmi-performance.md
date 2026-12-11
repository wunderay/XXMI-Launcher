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

The summary uses the game swap chain with the most valid display intervals. It reports median, p95, p99, and the number of intervals over 33.33 ms. `present` measures the game's present cadence, including frames dropped before display. `display` measures valid intervals between frames that reached display. With no valid display intervals the summary can still report present timing. Compare equivalent gameplay scenarios with the same graphics settings and frame cap to assess a change.

The launcher’s **Experimental mod preparation** settings expose adaptive caches when the deployed native package advertises authenticated support. The Windows trace reports frame times. Measuring first-correct-frame switch latency or actual GPU residency requires matching rendered frames or native timing traces as well. See the [prepared-loading qualification guide](../tools/PreparedLoading/qualification/README.md).

## Character-menu GPU memory

Add `--gpu-memory` to a Windows offline viewer route to sample local and nonlocal GPU memory for the viewer process. Each step reports starting, peak and ending bytes, budget and largest gap between samples for each adapter. Use `--fresh` to force the model to render on every selection. Run a second pass with the completed-image cache enabled to measure revisits. Match the viewport, route and reference pixels between builds.

The sampler can also attach to an explicitly selected process during an authorized measurement. From the checkout, the following command writes a new CSV for an existing PID.

```powershell
python tools/ZZMIViewer/gpu_memory.py --pid $targetPid --seconds 60 --output gpu-memory.csv
```

CSV timestamps use the same Windows QPC clock as PresentMon's raw QPCTime. Align them with a recorded selection and the first complete frame. At 60 FPS, one frame lasts 16.67 ms. Record the selection-to-complete-model interval separately from frame cadence. Peaks are the highest sampled usage and can miss changes between reads. Each adapter entry covers physical node zero. The byte counts come from [Windows process video memory queries](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/d3dkmthk/ns-d3dkmthk-_d3dkmt_queryvideomemoryinfo).
