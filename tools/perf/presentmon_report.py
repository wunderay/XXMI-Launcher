"""Read an archived PresentMon CSV and measure the recorded game's present intervals."""
import argparse
from collections import defaultdict
import csv
from datetime import datetime, timezone
import io
import json
from math import ceil, isfinite
from pathlib import Path, PureWindowsPath
from statistics import median


def number(value):
    try:
        parsed = float(value)
        return parsed if isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


def distribution(values, budgets):
    values = sorted(values)
    count = len(values)
    return {
        'samples': count,
        'median_ms': median(values) if count else None,
        'p95_ms': values[ceil(.95 * count) - 1] if count else None,
        'p99_ms': values[ceil(.99 * count) - 1] if count else None,
        'worst_ms': values[-1] if count else None,
        'over_budget': [{'budget_ms': limit, 'count': sum(ms > limit for ms in values)}
                        for limit in budgets],
    }


def game_chains(path, applications, pid):
    chains = defaultdict(list)
    with path.open('rb') as raw:
        encoding = 'utf-16' if raw.read(2) in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
        raw.seek(0)
        with io.TextIOWrapper(raw, encoding=encoding, newline='') as text:
            rows = csv.DictReader(text)
            names = {name.casefold(): name for name in rows.fieldnames or ()}
            required = ('application', 'processid', 'swapchainaddress', 'msbetweenpresents')
            if not all(name in names for name in required):
                raise ValueError('Expected PresentMon Application, ProcessID, SwapChainAddress and MsBetweenPresents.')
            app_key, pid_key, chain_key, ms_key = (names[name] for name in required)
            seconds_key = names.get('timeinseconds')
            millis_key = names.get('timeinms')
            qpc_key = names.get('qpctime')
            for row in rows:
                if None in row or None in row.values():
                    continue
                app = PureWindowsPath(row[app_key]).name.casefold()
                proc = row[pid_key].strip()
                chain = row[chain_key].strip().lower()
                if app not in applications or not proc.isdecimal() or not chain or (pid is not None and int(proc) != pid):
                    continue
                elapsed = number(row[ms_key])
                if elapsed is None or elapsed <= 0:
                    continue
                seconds = number(row.get(seconds_key))
                if seconds is None:
                    millis = number(row.get(millis_key))
                    seconds = millis / 1000 if millis is not None else None
                tick = row.get(qpc_key, '').strip()
                chains[(app, int(proc), chain)].append((elapsed, seconds, int(tick) if tick.isdecimal() else None))
    return chains


def cue_windows(path):
    events = []
    active = {}
    windows = []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for n, row in enumerate(csv.reader(stream, delimiter='\t'), 1):
            if not row:
                continue
            if len(row) != 2 or not row[0].strip() or not row[1].strip().isdecimal():
                raise ValueError(f'Invalid cue line {n}. Expected a label and integer QPC tick.')
            label, tick = row[0].strip(), int(row[1])
            if events and tick < events[-1]['qpc_tick']:
                raise ValueError(f'Cue ticks are out of order at line {n}.')
            events.append({'label': label, 'qpc_tick': tick})
            if label.endswith('_cue'):
                name = label[:-4]
                if name in active:
                    raise ValueError(f'Overlapping start cues for {name}.')
                active[name] = tick
            elif label.endswith('_done') and label[:-5] in active:
                name = label[:-5]
                start = active.pop(name)
                if tick <= start:
                    raise ValueError(f'Empty cue interval for {name}.')
                windows.append((name, start, tick))
    return events, windows


def phase(label, start, end, samples, clock_index, budgets):
    timed = [(row[clock_index], row[0]) for row in samples if row[clock_index] is not None]
    if not timed:
        clock = 'QPCTime' if clock_index == 2 else 'TimeInSeconds or TimeInMs'
        raise ValueError(f'Phase {label!r} requires recorded {clock} values.')
    low = min(t for t, _ in timed)
    high = max(t for t, _ in timed)
    return {'label': label, 'clock': 'QPC ticks' if clock_index == 2 else 'PresentMon CSV seconds',
            'start': start, 'end': end, 'bounds_within_recording': low <= start < end <= high,
            'timestamps_missing': len(samples) - len(timed),
            'present_intervals': distribution((ms for t, ms in timed if start <= t < end), budgets)}


def read_capture(path, *, budgets=(1000 / 60, 1000 / 30, 50, 100), pid=None,
                 applications=('ZenlessZoneZero.exe', 'ZenlessZoneZeroBeta.exe'),
                 cues=None, phases=(), metadata=None):
    """Summarize the busiest matching process/swap chain without joining unrelated streams.

    A phase contains samples whose present-event timestamp is in [start, end).
    Raw cues share QPC ticks with QPCTime. CPUStartQPCTimeInMs is a different event.
    """
    path = Path(path)
    if path.is_dir():
        candidates = [p for p in (path/'frames.csv', path/'frame-times.csv') if p.is_file()]
        if len(candidates) != 1:
            raise ValueError('Supply one PresentMon CSV, or a directory containing one frames.csv or frame-times.csv.')
        path = candidates[0]
    budgets = tuple(budgets)
    if not budgets or any(type(b) not in (int, float) or number(b) is None or b <= 0 for b in budgets):
        raise ValueError('Supply positive finite budgets in milliseconds.')
    standard = path.name.lower() in ('frames.csv', 'frame-times.csv')
    if metadata is None and standard:
        metadata = next((p for name in ('run.json', 'session.json', 'launcher.json', 'summary.json')
                         if (p := path.with_name(name)).is_file()), None)
    meta = json.loads(Path(metadata).read_text(encoding='utf-8-sig')) if metadata else {}
    if not isinstance(meta, dict):
        raise ValueError('Recording metadata must be a JSON object.')
    recorded_pid = next((meta[k] for k in ('gamePid','pid','processId','process_id') if meta.get(k) is not None), None)
    if recorded_pid is not None:
        recorded_pid = int(recorded_pid)
        if pid is not None and pid != recorded_pid:
            raise ValueError('Requested PID conflicts with recording metadata.')
        pid = recorded_pid
    allowed = {PureWindowsPath(a).name.casefold() for a in applications}
    chains = game_chains(path, allowed, pid)
    if not chains:
        raise ValueError('No positive finite present intervals for the requested game and process.')
    selected = max(sorted(chains), key=lambda key: len(chains[key]))
    samples = chains[selected]
    stamp = meta.get('utc') or meta.get('startedUtc')
    if not stamp and number(meta.get('started_unix_s')) is not None:
        stamp = datetime.fromtimestamp(float(meta['started_unix_s']), timezone.utc).isoformat()
    result = {
        'metric': 'milliseconds between game application presents (MsBetweenPresents)',
        'capture': str(path), 'recorded_start_utc': stamp,
        'metadata_source': str(metadata) if metadata else None,
        'file_modified_utc': datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
        'application': selected[0], 'pid': selected[1], 'swap_chain': selected[2],
        'matching_chains': [{'application': k[0], 'pid': k[1], 'swap_chain': k[2], 'samples': len(v)}
                            for k, v in sorted(chains.items())],
        'recorded_context': {k: meta[k] for k in ('scenario','notes','version','user_confirmed_route','observations')
                             if meta.get(k)},
        'overall': distribution((r[0] for r in samples), budgets), 'events': [], 'phases': [],
    }
    if cues is None and standard and path.with_name('cues.tsv').is_file():
        cues = path.with_name('cues.tsv')
    if cues:
        result['events'], windows = cue_windows(Path(cues))
        origin = meta.get('qpc', meta.get('startQpc'))
        frequency = meta.get('frequency')
        has_origin = type(origin) is int and type(frequency) is int and frequency > 0
        if has_origin:
            for event in result['events']:
                event['seconds_from_run_start'] = (event['qpc_tick'] - origin) / frequency
        for name, start, end in windows:
            window = phase(name, start, end, samples, 2, budgets)
            if has_origin:
                window['start_s_from_run_start'] = (start - origin) / frequency
                window['end_s_from_run_start'] = (end - origin) / frequency
            result['phases'].append(window)
    for name, first, last in phases:
        start, end = number(first), number(last)
        if not name.strip() or start is None or end is None or not 0 <= start < end:
            raise ValueError('A phase needs a label and finite times with 0 <= start < end.')
        result['phases'].append(phase(name, start, end, samples, 1, budgets))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path, help='PresentMon CSV or recording directory.')
    parser.add_argument('--budget-ms', type=float, action='append', help='Repeatable strict over-budget threshold.')
    parser.add_argument('--pid', type=int)
    parser.add_argument('--application', action='append', help='Exact executable basename; defaults to ZZZ.')
    parser.add_argument('--metadata', type=Path, help='Optional capture metadata JSON.')
    parser.add_argument('--cues', type=Path, help='Tab-separated label and QPC tick, e.g. trigger_cue / trigger_done.')
    parser.add_argument('--phase', nargs=3, action='append', metavar=('LABEL','START_S','END_S'),
                        help='Explicit half-open interval using the PresentMon CSV time column in seconds.')
    args = parser.parse_args()
    options = {'pid': args.pid, 'metadata': args.metadata, 'cues': args.cues, 'phases': args.phase or ()}
    if args.application:
        options['applications'] = args.application
    if args.budget_ms:
        options['budgets'] = args.budget_ms
    try:
        print(json.dumps(read_capture(args.capture, **options), indent=2, allow_nan=False))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
