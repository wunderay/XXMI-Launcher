from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch


class StockDiffuseTests(unittest.TestCase):
    def setUp(self):
        folder = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
        scope = patch.object(sys, 'path', [str(folder), *sys.path])
        scope.start()
        self.addCleanup(scope.stop)

    def test_indexed_hex_name_can_be_exported_using_native_material_name(self):
        from stock_diffuse import texture_reference
        archive = Path('block.blk')
        hashed = '7edb0913fa3f4782'
        lookup = {hashed: (hashed, archive)}
        game = SimpleNamespace(objects={'Texture2D': lookup}, texture_ids={19: hashed})
        self.assertEqual(texture_reference(game, {'m_PathID': 19, 'Name': 'Astra_Face_Map_D'}), 'astra_face_map_d')
        self.assertEqual(lookup['astra_face_map_d'], ('Astra_Face_Map_D', archive))
        self.assertEqual(texture_reference(game, {'m_PathID': 19, 'Name': '../outside'}), hashed)
        self.assertIsNone(texture_reference(game, {'m_PathID': 20, 'Name': 'Missing'}))

    def test_exact_shared_component_and_costume_guards(self):
        from stock_diffuse import diffuse_fallback
        self.assertEqual(diffuse_fallback('Lucia', '', 'Lucia_Hat', [5832])[0], 'mat_lucia_hair_t')
        self.assertIsNone(diffuse_fallback('Lucia', '', 'Lucia_Hat', [5829]))
        self.assertEqual(diffuse_fallback('Belle', 'Stars', 'Belle_Hair', [13377])[0], 'mat_belle_body_2_ui')
        self.assertIsNone(diffuse_fallback('Belle', 'Swimwear', 'Belle_Hair', [13377]))
        self.assertIsNone(diffuse_fallback('YiXuan', '', 'YiXuan_Hair_2', [3192]))
        self.assertEqual(diffuse_fallback('Remielle', '', 'Remielle_Origin_Body_2_LOD1', [30942])[0],
                         'mat_remielle_origin_body_2')
