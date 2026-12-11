"""Sample process-local WDDM memory usage with the Windows performance-counter clock."""
import argparse
import csv
import ctypes as ct
from contextlib import ExitStack
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep


class Adapter(ct.Structure):
    _fields_ = [('handle', ct.c_uint32), ('luid_low', ct.c_uint32), ('luid_high', ct.c_int32),
                ('sources', ct.c_uint32), ('precise_regions', ct.c_int32)]


class AdapterList(ct.Structure):
    _fields_ = [('count', ct.c_uint32), ('items', ct.POINTER(Adapter))]


class MemoryInfo(ct.Structure):
    _fields_ = [('process', ct.c_void_p), ('adapter', ct.c_uint32), ('segment', ct.c_uint32),
                ('budget', ct.c_uint64), ('usage', ct.c_uint64), ('reservation', ct.c_uint64),
                ('available', ct.c_uint64), ('node', ct.c_uint32)]


def checked(status, operation):
    if status < 0:
        raise OSError(f'{operation} returned NTSTATUS 0x{status & 0xffffffff:08x}')


def bind(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = arguments
    return fn


class ProcessMemory(ExitStack):
    """Read each enumerated logical adapter separately, physical node zero."""
    def __init__(self, pid):
        super().__init__()
        if os.name != 'nt':
            raise OSError('Process GPU memory measurements require Windows.')
        self.pid = pid
        kernel = ct.WinDLL('kernel32', use_last_error=True)
        gdi = ct.WinDLL('gdi32')
        open_process = bind(kernel, 'OpenProcess', ct.c_void_p, ct.c_uint32, ct.c_int, ct.c_uint32)
        close_process = bind(kernel, 'CloseHandle', ct.c_int, ct.c_void_p)
        self.wait = bind(kernel, 'WaitForSingleObject', ct.c_uint32, ct.c_void_p, ct.c_uint32)
        self.counter = bind(kernel, 'QueryPerformanceCounter', ct.c_int, ct.POINTER(ct.c_int64))
        frequency = ct.c_int64()
        kernel.QueryPerformanceFrequency(ct.byref(frequency))
        self.frequency = frequency.value
        enumerate_adapters = bind(gdi, 'D3DKMTEnumAdapters2', ct.c_int32, ct.POINTER(AdapterList))
        close_adapter = bind(gdi, 'D3DKMTCloseAdapter', ct.c_int32, ct.POINTER(ct.c_uint32))
        self.query = bind(gdi, 'D3DKMTQueryVideoMemoryInfo', ct.c_int32, ct.POINTER(MemoryInfo))
        # Query and synchronize access only. Holding this handle prevents PID reuse.
        self.process = open_process(0x0400 | 0x100000, False, pid)
        if not self.process:
            raise ct.WinError(ct.get_last_error())
        self.callback(close_process, self.process)
        try:
            listing = AdapterList()
            checked(enumerate_adapters(ct.byref(listing)), 'enumerate adapter count')
            array = (Adapter * listing.count)()
            listing.items = array
            checked(enumerate_adapters(ct.byref(listing)), 'enumerate adapters')
            self.adapters = []
            self.unavailable = {}
            for adapter in array[:listing.count]:
                self.callback(close_adapter, ct.pointer(ct.c_uint32(adapter.handle)))
                luid = f'{adapter.luid_high & 0xffffffff:08x}:{adapter.luid_low:08x}'
                try:
                    self.read(adapter.handle)
                except OSError as error:
                    self.unavailable[luid] = str(error)
                else:
                    self.adapters.append((luid, adapter.handle))
            if not self.adapters:
                raise OSError(f'No adapter reported local and nonlocal memory for PID {pid}: {self.unavailable}')
        except BaseException:
            self.close()
            raise

    def tick(self):
        value = ct.c_int64()
        self.counter(ct.byref(value))
        return value.value

    def read(self, handle):
        values = []
        for segment in (0, 1):
            info = MemoryInfo(self.process, handle, segment)
            checked(self.query(ct.byref(info)), 'query process video memory')
            values.extend((info.usage, info.budget))
        return tuple(values)

    def sample(self):
        return [(self.tick(), luid, *self.read(handle)) for luid, handle in self.adapters]


def summarize(samples, frequency):
    result = {}
    for luid in sorted({row[1] for row in samples}):
        rows = [row for row in samples if row[1] == luid]
        result[luid] = {
            'samples': len(rows),
            'first_qpc': rows[0][0], 'last_qpc': rows[-1][0],
            'max_sample_gap_ms': max(((b[0]-a[0])*1000/frequency for a,b in zip(rows, rows[1:])), default=None),
        }
        for i, segment in ((2, 'local'), (4, 'nonlocal')):
            values = [row[i] for row in rows]
            result[luid][segment] = dict(start_bytes=values[0], peak_bytes=max(values),
                                         end_bytes=values[-1], rise_bytes=max(values)-values[0],
                                         min_budget_bytes=min(row[i+1] for row in rows))
    return result


class SelectionSamples:
    """Include both selection boundaries and expose scheduling gaps in the report."""
    def __init__(self, source, interval_ms=4):
        self.source = source
        self.interval = interval_ms / 1000
        self.stop = Event()
        self.rows = []
        self.failure = None

    def __enter__(self):
        self.rows.extend(self.source.sample())
        def collect():
            try:
                while not self.stop.wait(self.interval):
                    self.rows.extend(self.source.sample())
            except Exception as error:
                self.failure = error
        self.worker = Thread(target=collect, daemon=True)
        self.worker.start()
        return self

    def __exit__(self, exc, value, traceback):
        self.stop.set()
        self.worker.join()
        if exc is None:
            if self.failure is not None:
                raise self.failure
            self.rows.extend(self.source.sample())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--seconds', type=float, default=60)
    parser.add_argument('--interval-ms', type=float, default=4)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not (0 < args.pid <= 0xffffffff and 0 < args.seconds <= 3600 and 1 <= args.interval_ms <= 1000):
        parser.error('Supply a valid PID, up to 3600 seconds and a sampling interval from 1 to 1000 ms.')
    with ProcessMemory(args.pid) as source, args.output.open('x', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(('pid', 'qpc_frequency', 'qpc', 'adapter_luid', 'local_bytes', 'local_budget_bytes',
                         'nonlocal_bytes', 'nonlocal_budget_bytes'))
        deadline = monotonic() + args.seconds
        while monotonic() < deadline and source.wait(source.process, 0) == 258:
            writer.writerows((args.pid, source.frequency, *row) for row in source.sample())
            sleep(args.interval_ms / 1000)


if __name__ == '__main__':
    main()
