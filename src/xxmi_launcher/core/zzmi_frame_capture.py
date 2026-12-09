"""Record ZZMI frame timing through PresentMon's Windows ETW session."""

from array import array
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import io
import math
import os
from pathlib import Path, PureWindowsPath
import statistics
import subprocess
import sys
import tempfile

from core.mod_state_snapshot import SnapshotError, checked_path


PRESENTMON_EXE = 'PresentMon-2.6.1-x64.exe'
PRESENTMON_SIZE = 980320
PRESENTMON_SHA256 = '809c339627136cb618b1c702a330045614d90bed42a9a4c74f0d817d8142845a'
MAX_CAPTURE_SECONDS = 7200
PROCESS_NAMES = {name.lower(): name for name in ('ZenlessZoneZero.exe', 'ZenlessZoneZeroBeta.exe')}
SHGFP_TYPE_DEFAULT = 1
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_captures = {}


def _windows_locations() -> tuple[Path, Path, Path]:
    if sys.platform != 'win32':
        raise OSError('ZZMI frame recording requires Windows.')
    import pywintypes
    import win32api
    from win32com.shell import shell, shellcon

    try:
        programs = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, 0, SHGFP_TYPE_DEFAULT))
        return (programs / 'XXMI Tools' / PRESENTMON_EXE,
                Path(win32api.GetSystemDirectory()), Path(win32api.GetWindowsDirectory()))
    except pywintypes.error as error:
        raise OSError(f'Could not locate the Windows program directories: {error}') from error


@contextmanager
def _locked_executable(path: Path):
    import pywintypes
    import win32con
    import win32file

    try:
        # Keep this handle across CreateProcess so the checked EXE cannot be
        # overwritten or replaced between hashing and the elevated launch.
        handle = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ, None,
                                      win32con.OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None)
        try:
            attributes = win32file.GetFileInformationByHandle(handle)[0]
            if attributes & (win32con.FILE_ATTRIBUTE_REPARSE_POINT | win32con.FILE_ATTRIBUTE_DIRECTORY):
                raise ValueError('PresentMon must be a regular executable in Program Files\\XXMI Tools.')
            _, contents = win32file.ReadFile(handle, PRESENTMON_SIZE + 1)
            yield contents
        finally:
            handle.Close()
    except pywintypes.error as error:
        raise OSError(f'Could not open the approved PresentMon executable: {error}') from error


def start_zzmi_capture(output_dir: Path, *, process_name: str = 'ZenlessZoneZero.exe') -> Path:
    """Start a detached capture and return its CSV path, or raise OSError/ValueError."""
    target = PROCESS_NAMES.get(process_name.lower())
    if target is None:
        raise ValueError('Frame recording only supports the Zenless Zone Zero retail and beta executables.')
    current = _captures.get(target)
    if current is not None and current[0].poll() is None:
        return current[1]

    executable, system, windows = _windows_locations()
    try:
        executable = checked_path(executable)
        output_dir = checked_path(output_dir)
    except SnapshotError as error:
        raise ValueError(str(error)) from error
    if not executable.is_file():
        raise FileNotFoundError(f'Install the official {PRESENTMON_EXE} in {executable.parent}.')

    with _locked_executable(executable) as contents:
        if len(contents) != PRESENTMON_SIZE or hashlib.sha256(contents).hexdigest() != PRESENTMON_SHA256:
            raise ValueError(f'{executable.name} does not match the approved PresentMon release.')

        output_dir.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-')
        run_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=output_dir))
        csv_path = run_dir / 'frames.csv'
        command = [
            str(executable), '--process_name', target, '--session_name', f'XXMI-{target}',
            '--output_stdout', '--v1_metrics', '--no_track_input', '--no_track_gpu',
            '--terminate_on_proc_exit', '--timed', str(MAX_CAPTURE_SECONDS), '--terminate_after_timed',
        ]
        environment = {
            'SystemRoot': str(windows), 'WINDIR': str(windows), 'PATH': os.pathsep.join((str(system), str(windows))),
        }
        with csv_path.open('xb') as csv_file, (run_dir / 'presentmon.log').open('xb') as log_file:
            process = subprocess.Popen(command, cwd=system, env=environment, stdin=subprocess.DEVNULL,
                                       stdout=csv_file, stderr=log_file, close_fds=True,
                                       creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    _captures[target] = process, csv_path
    return csv_path


def _frame_time(value: str | None) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _distribution(samples: array, threshold_ms: float) -> dict | None:
    if not samples:
        return None
    durations = sorted(samples)
    count = len(durations)
    return {
        'count': count,
        'median_ms': statistics.median(durations),
        'p95_ms': durations[math.ceil(count * 0.95) - 1],
        'p99_ms': durations[math.ceil(count * 0.99) - 1],
        'over_threshold': sum(duration > threshold_ms for duration in durations),
    }


def summarize_capture(csv_path: Path, *, threshold_ms: float = 1000 / 30) -> dict:
    """Summarize the game swap chain with the most valid display intervals."""
    if not math.isfinite(threshold_ms) or threshold_ms <= 0:
        raise ValueError('The frame-time threshold must be positive and finite.')
    required = {'Application', 'ProcessID', 'SwapChainAddress', 'Dropped', 'msBetweenPresents', 'msBetweenDisplayChange'}
    chains = {}
    with csv_path.open('rb') as contents:
        bom = contents.read(2)
        contents.seek(0)
        encoding = 'utf-16' if bom in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
        with io.TextIOWrapper(contents, encoding=encoding, newline='') as text:
            rows = csv.DictReader(text)
            if not required.issubset(rows.fieldnames or ()):
                raise ValueError('Expected a completed PresentMon v1 frame capture with display metrics.')
            for row in rows:
                if (None in row or None in row.values() or
                        PureWindowsPath(row['Application']).name.lower() not in PROCESS_NAMES or
                        not row['ProcessID'] or not row['SwapChainAddress'] or row['Dropped'] not in ('0', '1')):
                    continue
                present = _frame_time(row['msBetweenPresents'])
                display = _frame_time(row['msBetweenDisplayChange']) if row['Dropped'] == '0' else None
                if present is None and display is None:
                    continue
                key = (row['ProcessID'], row['SwapChainAddress'])
                if key not in chains:
                    chains[key] = (array('d'), array('d'))
                presents, displays = chains[key]
                if present is not None:
                    presents.append(present)
                if display is not None:
                    displays.append(display)
    if not chains:
        raise ValueError('No valid Zenless Zone Zero frame intervals in this capture.')

    key, (presents, displays) = max(chains.items(), key=lambda item: (len(item[1][1]), len(item[1][0])))
    return {
        'process_id': key[0], 'swap_chain': key[1], 'threshold_ms': threshold_ms,
        'present': _distribution(presents, threshold_ms), 'display': _distribution(displays, threshold_ms),
    }


if __name__ == '__main__':
    import argparse
    import json

    parser = argparse.ArgumentParser(description='Summarize a ZZMI PresentMon frame capture.')
    parser.add_argument('capture', type=Path)
    parser.add_argument('--threshold-ms', type=float, default=1000 / 30)
    args = parser.parse_args()
    try:
        summary = summarize_capture(args.capture, threshold_ms=args.threshold_ms)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(summary, indent=2))
