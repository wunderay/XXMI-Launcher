from pathlib import Path
import sys
import unittest
from unittest.mock import patch


class RouteStatsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        viewer = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
        with patch.object(sys, 'path', [str(viewer), *sys.path]):
            from route_stats import summarize_route
        cls.summarize = staticmethod(summarize_route)

    def test_elapsed_percentiles_and_cache_observations(self):
        steps = [
            {'cache_hit': n % 2 == 0, 'complete_image_ms': n, 'render_ms': 999}
            for n in reversed(range(1, 21))
        ]
        result = self.summarize(steps, budget_ms=15)
        self.assertEqual(result['all'], {'samples': 20, 'median_ms': 10.5, 'p95_ms': 19,
                                         'worst_ms': 20, 'over_budget': 5})
        self.assertEqual(result['frame_cache_hits']['median_ms'], 11)
        self.assertEqual(result['frame_cache_hits']['over_budget'], 3)
        self.assertEqual(result['frame_cache_misses']['median_ms'], 10)
        self.assertEqual(result['frame_cache_misses']['over_budget'], 2)
        self.assertEqual(result['frame_cache_unknown']['samples'], 0)

    def test_unknown_is_not_inferred_from_repeat_or_uploads(self):
        result = self.summarize([{'complete_image_ms': 0, 'matches_previous_visit': True,
                                  'gpu_uploads': {'mesh': 0}}], budget_ms=20)
        self.assertEqual(result['frame_cache_unknown'], result['all'])
        self.assertIsNone(result['frame_cache_misses']['median_ms'])
        self.assertIsNone(result['frame_cache_hits']['p95_ms'])
        self.assertEqual(result['all']['worst_ms'], 0)
        self.assertEqual(self.summarize([], budget_ms=20)['all']['samples'], 0)

    def test_invalid_measurements_and_budgets(self):
        for budget in (0, -1, True, float('inf'), float('nan')):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                self.summarize([], budget_ms=budget)
        for elapsed in (None, -1, True, '1', float('inf'), float('nan')):
            with self.subTest(elapsed=elapsed), self.assertRaises(ValueError):
                self.summarize([{'complete_image_ms': elapsed}], budget_ms=100)
        with self.assertRaises(ValueError):
            self.summarize([{'complete_image_ms': 1, 'cache_hit': 'false'}], budget_ms=100)


if __name__ == '__main__':
    unittest.main()
