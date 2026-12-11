"""Check the renderer's active outfit draws and the resources declared by their INIs."""
from collections import Counter
import hashlib
import re
from pathlib import Path, PurePosixPath
from posixpath import normpath

import numpy as np

from geometry import MAX_TEXT_BYTES, asset_path, load_mesh, read_asset
from texture import load_texture


def triangle_findings(mesh):
    """Measure indexed triangles only. Report suspect spikes separately from invalid geometry."""
    triangles = mesh.indices.reshape(-1, 3)
    extent = float(np.linalg.norm(mesh.maximum.astype(float) - mesh.minimum))
    flat = 0
    lengths = []
    for start in range(0, len(triangles), 32768):
        a, b, c = mesh.positions[triangles[start:start + 32768]].astype('f8').transpose(1, 0, 2)
        ab, ac = b - a, c - a
        area = np.linalg.norm(np.cross(ab, ac), axis=1)
        flat += int(np.count_nonzero(area <= max(extent ** 2 * 1e-13, 1e-30)))
        lengths.append(np.maximum.reduce([np.linalg.norm(edge, axis=1) for edge in (ab, ac, c-b)]))
    if flat == len(triangles):
        yield 'error', 'collapsed_draw', 'Every indexed triangle has zero or negligible area.'
        return
    lengths = np.concatenate(lengths)
    typical = float(np.median(lengths[lengths > 0]))
    spikes = int(np.count_nonzero(lengths > max(typical * 30, extent * .55)))
    if 0 < spikes <= max(8, len(triangles) * .015):
        yield 'review', 'long_triangles', f'{spikes} triangles span over half the draw and exceed 30 times its median edge length.'


def ini_resources(directory, source):
    try:
        text = read_asset(directory, source, {'.ini'}, MAX_TEXT_BYTES).decode('utf-8-sig', errors='replace')
    except (ValueError, OSError) as exc:
        yield 'error', 'unreadable_ini', source, str(exc) if isinstance(exc, ValueError) else 'INI unavailable.'
        return
    yield from conditional_findings(text, source)
    section = ''
    for number, line in enumerate(text.splitlines(), 1):
        line = line.partition(';')[0].strip()
        if line.startswith('[') and line.endswith(']'):
            section = line[1:-1]
            continue
        if re.fullmatch(r'Resource[\w.\\-]+\]', line, re.I) or (line.startswith('[') and not line.endswith(']')):
            yield 'error', 'malformed_section', source, f'Line {number} has an incomplete section header ({line}).'
            section = ''
            continue
        key, sep, target = line.partition('=')
        if not section.casefold().startswith('resource') or key.strip().casefold() != 'filename' or not sep:
            continue
        target = target.strip().strip('"').replace(chr(92), '/')
        relative = normpath(str(PurePosixPath(source).parent / target))
        try:
            if not asset_path(directory, relative).is_file():
                raise FileNotFoundError
        except FileNotFoundError:
            yield 'review', 'missing_declared_file', source, f'[{section}] declares an unavailable file ({target}).'
        except (OSError, ValueError):
            yield 'review', 'unavailable_resource', source, f'[{section}] cannot be read under the selected asset root.'


def conditional_findings(text, source):
    """Match control flow within each command section, including pre/post commands."""
    section = ''
    stack = []
    for number, raw in enumerate([*text.splitlines(), '[end of file]'], 1):
        line = raw.partition(';')[0].strip()
        if line.startswith('[') and line.endswith(']'):
            for start, _ in stack:
                yield 'error', 'unclosed_if', source, f'[{section}] has an if at line {start} with no matching endif.'
            section = line[1:-1]
            stack.clear()
            continue
        words = line.casefold().split()
        if words[:1] in (['pre'], ['post']):
            words = words[1:]
        if not words:
            continue
        key = 'elif' if words[:2] == ['else', 'if'] else words[0]
        if key == 'if':
            stack.append((number, False))
        elif key in ('else', 'elif', 'endif'):
            if not stack:
                yield 'error', 'unexpected_conditional', source, f'[{section}] has {key} at line {number} without an open if.'
            elif key == 'endif':
                stack.pop()
            elif stack[-1][1]:
                yield 'error', 'unexpected_conditional', source, f'[{section}] has {key} after else at line {number}.'
            elif key == 'else':
                stack[-1] = (stack[-1][0], True)


def diagnose(viewer, names, geometry_fields):
    reports = {}
    textures = {}
    declarations = {}
    for name in names:
        viewer.require_enabled()
        profile = viewer.profiles[name]
        findings = []
        for original in profile.get('import_findings', []):
            finding = dict(original)
            if finding['code'] == 'invalid_index_range' and 'index_file' in finding:
                try:
                    available = asset_path(viewer.directory, finding['index_file']).stat().st_size // finding['index_width']
                    end = finding['first_index'] + finding['index_count']
                    if 0 <= finding['first_index'] and 0 < finding['index_count'] and end <= available:
                        finding.update(severity='review', code='stale_profile', detail='The excluded range now fits. Rebuild to include this draw.')
                    else:
                        finding['detail'] += f' The buffer contains {available} indices.'
                except (ValueError, OSError):
                    finding['detail'] = 'The index buffer for this excluded draw is unavailable.'
            findings.append(finding)
        def record(level, code, source, detail, **fields):
            findings.append(dict(severity=level, code=code, source=source, detail=detail, **fields))
        for source in profile['sources']:
            digest = profile.get('source_hashes', {}).get(source)
            if digest:
                try:
                    content = read_asset(viewer.directory, source, {'.ini'}, MAX_TEXT_BYTES)
                    if hashlib.sha256(content).hexdigest() != digest:
                        record('review', 'stale_profile', source, 'The INI changed after this profile was built. Rebuild the stock library to check its new draw bindings.')
                except (ValueError, OSError):
                    pass
            if source not in declarations:
                declarations[source] = list(ini_resources(viewer.directory, source))
            for issue in declarations[source]:
                record(*issue)
        if not profile.get('stock_model_found', True):
            record('review', 'stock_model_unresolved', '', 'No stock mesh matched this character in the selected game build.')
        if not profile['parts']:
            record('review', 'no_mod_draws', '', 'The profile has no decoded mod geometry. Check whether it is a texture-only mod.')
        parts, stock = viewer.complete_model({'mod': name})
        bounds = []
        if not parts or len(parts) > 256:
            record('error', 'draw_count', '', f'The renderer cannot draw a model with {len(parts)} draws.')
        for i, part in enumerate(parts):
            viewer.require_enabled()
            source = part['source']
            root, local = viewer.asset_location(source)
            resources = {k: part[k] for k in geometry_fields if k != 'source' and k in part}
            where = dict(draw=i, index_resource=resources.get('index_resource'), first_index=part.get('first_index', 0))
            try:
                mesh = load_mesh(root, local, **resources)
                bounds.append((i, source, mesh.minimum.astype(float), mesh.maximum.astype(float)))
                for severity, code, detail in triangle_findings(mesh):
                    record(severity, code, source, detail, **where)
            except (OSError, ValueError) as exc:
                record('error', 'invalid_draw', source, str(exc) if isinstance(exc, ValueError) else 'A required geometry file is unavailable.', **where)
            for field in ('texture', 'normal_map', 'light_map', 'material_map'):
                path = part.get(field)
                if path is None:
                    continue
                if path not in textures:
                    try:
                        load_texture(*viewer.asset_location(path)).close()
                        textures[path] = None
                    except (ValueError, OSError) as exc:
                        textures[path] = str(exc) if isinstance(exc, ValueError) else 'Texture file unavailable.'
                if textures[path]:
                    record('error', 'invalid_texture', path, textures[path], role=field, **where)
        mod_bounds = [(low, high) for i, _, low, high in bounds if i < len(profile['parts'])]
        if mod_bounds:
            reference_low = np.min([b[0] for b in mod_bounds], axis=0)
            reference_high = np.max([b[1] for b in mod_bounds], axis=0)
            scale = np.linalg.norm(reference_high - reference_low)
            for i, source, low, high in bounds:
                gap = np.maximum(0, np.maximum(low-reference_high, reference_low-high))
                if i >= len(profile['parts']) and scale > 0 and np.linalg.norm(gap) > scale:
                    record('review', 'detached_stock_draw', source,
                           'Stock geometry is more than one mod bounding-box diagonal away from the outfit.',draw=i)
        counts = Counter(f['severity'] for f in findings)
        reports[name] = dict(status='error' if counts['error'] else 'review' if counts['review'] else 'passed',
                             draws=len(parts), stock_draws=stock, findings=findings)
    viewer.require_enabled()
    return {'profiles_checked': len(reports), 'status_counts': dict(Counter(r['status'] for r in reports.values())),
            'profiles': reports}

