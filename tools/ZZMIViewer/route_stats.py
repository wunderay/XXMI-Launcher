"""Timing statistics for offline selection-to-complete-image measurements."""
from math import ceil, isfinite
from statistics import median


def summarize_route(records, budget_ms):
    """Group elapsed milliseconds by observed completed-image cache status.

    p95 uses nearest rank. A cache miss can still reuse geometry, textures, or
    filesystem pages. Missing cache status is reported as unknown.
    """
    if type(budget_ms) not in (int, float) or not isfinite(budget_ms) or budget_ms <= 0:
        raise ValueError('budget_ms must be finite and positive.')

    groups = {'all': [], 'frame_cache_hits': [], 'frame_cache_misses': [], 'frame_cache_unknown': []}
    for index, record in enumerate(records, 1):
        elapsed = record.get('complete_image_ms')
        if type(elapsed) not in (int, float) or not isfinite(elapsed) or elapsed < 0:
            raise ValueError(f'Step {index} needs a finite, nonnegative complete_image_ms.')
        hit = record.get('cache_hit')
        if hit is None:
            group = 'frame_cache_unknown'
        elif type(hit) is bool:
            group = 'frame_cache_hits' if hit else 'frame_cache_misses'
        else:
            raise ValueError(f'Step {index} cache_hit must be true, false, or null.')
        groups['all'].append(elapsed)
        groups[group].append(elapsed)

    summary = {'budget_ms': budget_ms}
    for group, elapsed in groups.items():
        elapsed.sort()
        count = len(elapsed)
        summary[group] = {
            'samples': count,
            'median_ms': median(elapsed) if count else None,
            'p95_ms': elapsed[ceil(.95 * count) - 1] if count else None,
            'worst_ms': elapsed[-1] if count else None,
            'over_budget': sum(value > budget_ms for value in elapsed),
        }
    return summary
