"""Local AnimeStudio YAML transform reader, bounded cache and fixed-rate evaluation."""
from __future__ import annotations

import json
import mmap
import os
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile
from zlib import crc32

import numpy as np


FIELDS = (('Rotation', 4), ('Position', 3), ('Scale', 3))
KEY = re.compile(rb'        time: (\S+)\r?\n        value: \{([^}]+)\}')
SLOPE = re.compile(rb'        inSlope: \{([^}]+)\}\r?\n        outSlope: \{([^}]+)\}')
AXES = re.compile(rb'[xyzw]: ')
PATH = re.compile(rb'(?m)^    path: *([^\r\n]*)')
MAX_FLOATS = 24_000_000


def _vectors(rows, width):
    # Strip the four known axis labels, with no evaluation of YAML tags.
    data = AXES.sub(b'', b','.join(rows))
    values = np.fromstring(data, sep=',', dtype=np.float64)
    if values.size != len(rows)*width or not np.isfinite(values).all():
        raise ValueError('Invalid or non-finite animation vector.')
    return values.reshape(-1, width)


def _sample(curve, width, times, rate):
    keys = KEY.findall(curve)
    if not keys:
        raise ValueError('Transform curve has no usable keys.')
    at = np.asarray([key[0] for key in keys], dtype=np.float64)
    val = _vectors([key[1] for key in keys], width)
    if not np.isfinite(at).all() or np.any(np.diff(at) <= 0):
        raise ValueError('Transform keys have invalid or duplicate sample times.')
    if len(at) >= len(times) and np.max(np.abs(at[:len(times)] - times))*rate < .001:
        return val[:len(times)], 'dense'
    if len(at) == 1:
        return np.broadcast_to(val, (len(times), width)), 'constant'
    if re.search(rb'weightedMode: (?!0(?:\s|$))', curve):
        raise ValueError('Weighted sparse keys require an unsupported tangent evaluator.')
    slopes = SLOPE.findall(curve)
    if len(slopes) != len(at):
        raise ValueError('Sparse curve lacks paired tangent data.')
    incoming, outgoing = [_vectors([key[i] for key in slopes], width) for i in (0, 1)]
    if width == 4:
        # Align antipodal rotations and both derivatives before Hermite evaluation.
        signs = np.ones((len(at), 1))
        signs[1:,0] = np.cumprod(np.where((val[:-1]*val[1:]).sum(axis=1) < 0, -1., 1.))
        val *= signs
        incoming *= signs
        outgoing *= signs
    left = (np.searchsorted(at, times, side='right') - 1).clip(0, len(at)-2)
    right = left + 1
    dt = (at[right]-at[left])[:,None]
    u = ((times-at[left])[:,None]/dt).clip(0., 1.)
    h = u*u*(3.-2.*u)
    result = (val[left]*(1.-h) + val[right]*h
              + dt*(outgoing[left]*u*(1.-u)**2 - incoming[right]*u*u*(1.-u)))
    return result, 'hermite'


def _parse(raw):
    def scalar(name, default=None):
        found = re.search(rb'(?m)^ +m_' + name + rb': +([^\r\n]+)', raw)
        if found:
            return found[1].decode('utf-8').strip()
        if default is None:
            raise ValueError('Missing animation property ' + name.decode())
        return default

    name, rate = scalar(b'Name'), float(scalar(b'SampleRate'))
    start, stop = float(scalar(b'StartTime')), float(scalar(b'StopTime'))
    if not 0 < rate <= 240 or not 0 <= start <= stop <= 3600:
        raise ValueError('Invalid clip duration or sample rate.')
    n = max(1, int(np.ceil((stop-start)*rate - .001)))
    if n > 36_000:
        raise ValueError('Clip exceeds 36,000 source frames.')
    times = start + np.arange(n)/rate
    detail = dict(dense=0, constant=0, hermite=0, extra_curves=0, start_time=start,
                  stop_time=stop, looping=scalar(b'LoopTime', '0') == '1')
    tracks = {field:{} for field, _ in FIELDS}
    used = 0
    for label in ('CompressedRotation', 'Euler', 'PPtr', 'Float', 'Rotation', 'Position', 'Scale'):
        section = b'\n  m_' + label.encode() + b'Curves:'
        start_at = raw.find(section)
        if start_at < 0:
            continue
        end = raw.find(b'\n  m_', start_at+len(section))
        if end < 0:
            end = len(raw)
        begin = raw.find(b'\n  - curve:', start_at, end)
        if label not in tracks:
            if label in ('Euler','CompressedRotation') and raw[start_at+len(section):end].strip() not in (b'', b'[]'):
                raise ValueError(f'Unsupported {label} transform channel.')
            detail['extra_curves'] += raw[start_at:end].count(b'\n  - ')
            continue
        width = dict(FIELDS)[label]
        while begin >= 0:
            nxt = raw.find(b'\n  - curve:', begin+1, end)
            curve = raw[begin:nxt if nxt>=0 else end]
            begin = nxt
            path = PATH.search(curve)
            if not path:
                raise ValueError('Unidentified transform path.')
            encoded = path[1].strip()
            key = int(encoded[5:]) if re.fullmatch(rb'path_\d+', encoded) else crc32(encoded)
            if not 0 <= key <= 0xffffffff or key in tracks[label]:
                raise ValueError('Ambiguous animation path or hash.')
            used += width*n
            if used > MAX_FLOATS:
                raise ValueError('Too many transform samples for this offline memory budget.')
            values, mode = _sample(curve, width, times, rate)
            detail[mode] += 1
            if width == 4 and np.any(np.linalg.norm(values, axis=1) < 1e-7):
                raise ValueError('Animation contains an empty quaternion.')
            tracks[label][key] = values
    if not used:
        raise ValueError('No skeletal rotation, translation or scale channels in this animation.')
    return name, rate, n, tracks, detail


def decode(path):
    with Path(path).open('rb') as stream:
        if not 1 <= os.fstat(stream.fileno()).st_size <= 1280 << 20:
            raise ValueError('Animation export is empty or exceeds the offline size limit.')
        with mmap.mmap(stream.fileno(), length=0, access=mmap.ACCESS_READ) as mapped:
            return _parse(mapped)


def save(path, clip):
    name, rate, count, tracks, details = clip
    arrays = {'metadata': np.asarray(json.dumps([name,rate,count,details]))}
    for label, width in FIELDS:
        arrays[label+'Keys'] = np.asarray(list(tracks[label]), dtype='u4')
        arrays[label] = np.asarray(list(tracks[label].values()), dtype='f8').reshape(-1,count,width)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_name(uuid4().hex + '.npz')
    try:
        np.savez_compressed(tmp, **arrays)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    with ZipFile(path) as z:
        if len(z.infolist()) != 7 or sum(x.file_size for x in z.infolist()) > MAX_FLOATS*8 + 1_000_000:
            raise ValueError('Invalid animation cache size.')
    with np.load(path, allow_pickle=False) as data:
        name, rate, count, details = json.loads(str(data['metadata']))
        if not 0 < rate <= 240 or type(count) is not int or not 0 < count <= 36000:
            raise ValueError('Invalid animation timing cache.')
        tracks = {}
        for label, width in FIELDS:
            values, keys = data[label], data[label+'Keys']
            if (keys.dtype != np.uint32 or keys.ndim != 1 or len(set(keys)) != len(keys)
                    or values.dtype != np.float64 or values.shape != (len(keys), count, width)
                    or not np.isfinite(values).all()):
                raise ValueError('Invalid animation transform cache.')
            tracks[label] = dict(zip(map(int,keys), values))
    return name, rate, count, tracks, details
