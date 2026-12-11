from importlib.util import find_spec
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec('numpy'), 'Clip sampler requires NumPy.')
class ClipFramingTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        viewer = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
        with patch.object(sys, 'path', [str(viewer), *sys.path]):
            from clip_preview import framing_vertices
        self.select = framing_vertices
        self.used = np.array([0, 1, 2, 3])
        self.indices = np.array([[0, 1], [1, 0], [1, 2], [2, 0]])
        self.weights = np.array([[1., 0.], [.99, .01], [.3, .7], [1., 0.]])
        self.names = ['Body', 'Prop', 'Tip']

    def frame(self, exclude):
        return self.select(self.used, self.indices, self.weights, self.names, exclude)

    def test_exclusive_weights_only_preserve_draw_indices_and_mixed_vertices(self):
        self.assertEqual(self.frame(['Prop', 'Tip']).tolist(), [0, 1])
        self.assertEqual(self.frame(['Tip']).tolist(), [0, 1, 2])
        self.assertEqual(self.frame([]).tolist(), [0, 1, 2, 3])
        self.assertEqual(self.used.tolist(), [0, 1, 2, 3])

    def test_reject_unknown_ambiguous_or_unusable_exclusions(self):
        for bad in ('Prop', [None], [''], ['Missing'], ['Prop', 'Prop'], self.names):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.frame(bad)
        self.names[2] = 'Prop'
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            self.frame(['Prop'])
