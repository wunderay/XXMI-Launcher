from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch


class PlayableRosterTests(unittest.TestCase):
    def setUp(self):
        viewer = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
        scope = patch.object(sys, 'path', [str(viewer), *sys.path])
        scope.start()
        self.addCleanup(scope.stop)

    def test_base_roster_is_distinct_from_costumes(self):
        from playable_roster import BASE_AGENTS
        self.assertEqual(len(set(BASE_AGENTS.values())), 67)
        self.assertEqual(BASE_AGENTS['Aria'], 'AriaIdol')
        self.assertEqual(BASE_AGENTS['Nekomata'], 'Tsubaki')
        self.assertEqual(BASE_AGENTS['Wise'], 'Wise')
        self.assertNotIn('BelleSummer', BASE_AGENTS)

    def test_qualified_geometry_wins_and_unrelated_meshes_are_excluded(self):
        from playable_roster import stock_components
        face = 'SeparateMesh_Avatar_Female_Size01_Tsubaki_Model_maoyou_Face'
        names = [face, 'maoyou_Face', 'maoyou_Body', 'maoyou_Hair_1',
                 'maoyou_Body_LOD2', 'maoyou_Summer_Body', 'maoyou_Hair_003']
        game = SimpleNamespace(objects={'Mesh': {n.casefold(): (n, None) for n in names}})
        self.assertEqual(set(stock_components(game, 'Tsubaki', [])), {face, 'maoyou_Body', 'maoyou_Hair_1'})

    def test_accessory_materials_and_relocated_archive(self):
        from playable_roster import add_playable_sources, stock_material
        materials = {'mat_lucy_hair_t': None, 'mat_clara_map2_t': None}
        with tempfile.TemporaryDirectory() as root:
            game = SimpleNamespace(data=Path(root), objects={'Material': materials, 'Texture2D': {}})
            self.assertEqual(stock_material(game, 'Lucy', 'Hair'), 'mat_lucy_hair_t')
            self.assertEqual(stock_material(game, 'Clara', 'Glass'), 'mat_clara_map2_t')
            materials['mat_lucy_hair'] = None
            self.assertIsNone(stock_material(game, 'Lucy', 'Hair'))
            add_playable_sources(game)
            self.assertFalse(game.objects['Texture2D'])
            block = game.data / 'StreamingAssets' / 'Blocks' / '4249049986.blk'
            block.parent.mkdir(parents=True)
            block.touch()
            add_playable_sources(game)
            self.assertEqual(game.objects['Texture2D']['zhuyuan_body_map1_d'][1], block)

    def test_worn_weapon_meshes_and_detached_watch(self):
        from playable_roster import stock_components
        prefix = 'SeparateMesh_Avatar_Male_Size03_Lycaon_Model_Lycaon_'
        names = [prefix + part for part in ('Body_1', 'Weapon', 'Watch', 'Weapon_LOD1')]
        game = SimpleNamespace(objects={'Mesh': {n.casefold(): (n, None) for n in names}})
        self.assertEqual(set(stock_components(game, 'Lycaon', [names[0], names[2]])), set(names[:2]))

    def test_coverage_distinguishes_lod_untextured_slots_and_variant_only(self):
        from playable_roster import roster_coverage
        model = {'actor': 'Belle', 'complete': True, 'parts': [{'texture': 'x'}, {}],
                 'part_slots': [['Body', 0], ['Face', 0]]}
        library = {'models': {'BelleSummer': model}, 'profiles': {'BelleSummer': {}}, 'game_version': '3.4.0'}
        audit = {'BelleSummer': {'model': 'BelleSummer', 'meshes': [['Belle_LOD3', 'Body', 2, []]]}}
        result = roster_coverage(library, audit)
        self.assertIn('Belle', result['missing_base_models'])
        info = result['models']['BelleSummer']
        self.assertEqual(info['explicit_lod_meshes'], ['Belle_LOD3'])
        self.assertEqual(info['untextured_slots'], [['Face', 0]])
