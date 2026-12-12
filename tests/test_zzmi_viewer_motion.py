"""Exercise local animation lookup, sampled tracks and character pose routing without game data."""
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
import gzip
import json
import sys
import tempfile
import unittest

VIEWER = Path(__file__).resolve().parents[1] / 'tools/ZZMIViewer'

@unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Optional model viewer libraries required')
class MotionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys,'path',[str(VIEWER),*sys.path]))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
    def test_animation_search_is_scoped(self):
        from motion_library import MotionLibrary
        f = self.tmp / 'catalog.json.gz'
        catalog = dict(format=1,game_version='3.4.0',
                       clip_columns=['name','source','path_id','container','offset','scope'],
                       sources=[['shipped','147.blk',None]],
                       models={'Yanagi':[['Avatar_Female_Size03_Yanagi_Ani_UI_Detail',0,'15','101',32,'base']],
                               'Evelyn':[['Avatar_Female_Size03_Evelyn_Ani_UI_Detail',0,'2','102',64,'base']]})
        f.write_bytes(gzip.compress(json.dumps(catalog).encode()))
        lib = MotionLibrary(f,self.tmp,self.tmp,self.tmp,None,None)
        rows = lib.search('yanagi','DETAIL ui')
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['model'],'Yanagi')
        self.assertEqual(rows[0]['status'],'archive missing')
        self.assertEqual(len(lib.search(query='UI_Detail')),2)
        with self.assertRaises(ValueError):
            lib.open(rows[0]['id'])
    def test_local_archive_requires_valid_block(self):
        from motion_library import _block
        for layer,name in (('remote','123.blk'),('shipped','../123.blk'),('patched','test.dll')):
            with self.assertRaises(ValueError):
                _block(self.tmp,layer,name)
    def test_optional_rig_index(self):
        from motion_library import MotionLibrary
        archive = self.tmp/'ZenlessZoneZero_Data'/'StreamingAssets'/'Blocks'/'1.blk'
        archive.parent.mkdir(parents=True)
        archive.touch()
        catalog = self.tmp/'catalog.json.gz'
        catalog.write_bytes(gzip.compress(json.dumps(dict(
            format=1,game_version='3.4.0',
            clip_columns=['name','source','path_id','container','offset','scope'],
            sources=[['shipped','1.blk',None]],
            models={'Hero':[['Hero_Ani_Test',0,'1','101',0,'base']]})).encode()))
        with patch('motion_library.HERE',self.tmp):
            lib = MotionLibrary(catalog,self.tmp,self.tmp,self.tmp,None,None)
            row, = lib.search()
            self.assertEqual(row['status'],'rig missing')
            with self.assertRaisesRegex(ValueError,'rig missing'):
                lib.open(row['id'])
            (self.tmp/'rig_index.json').write_text('{"Hero": {"archive": "1.blk"}}')
            lib = MotionLibrary(catalog,self.tmp,self.tmp,self.tmp,None,None)
            self.assertEqual(lib.search()[0]['status'],'available')
    def test_material_table_only_required_for_unnamed_references(self):
        from motion_library import LocalReader
        (self.tmp/'ZenlessZoneZero_Data').mkdir()
        reader = LocalReader(self.tmp,self.tmp,self.tmp/'reader',None,None)
        with patch('motion_library.HERE',self.tmp):
            self.assertEqual(reader.material_sources([dict(Name='Cloth')],None),{})
            with self.assertRaisesRegex(FileNotFoundError,'motion_materials.tsv.gz'):
                reader.material_sources([dict(m_PathID=1)],None)
    def test_sparse_curves_and_loop_sample(self):
        import numpy as np
        from motion_curves import _sample
        keys = b''.join(b'        time: %d\n        value: {x: %d, y: 0, z: 0}\n'
                        b'        inSlope: {x: 0, y: 0, z: 0}\n'
                        b'        outSlope: {x: 0, y: 0, z: 0}\n        weightedMode: 0\n' % (i,2*i)
                        for i in (0,1))
        vals, mode = _sample(keys,3,np.arange(4)/4,4)
        self.assertEqual(mode,'hermite')
        np.testing.assert_allclose(vals[:,0],[0,.3125,1.,1.6875])
        with self.assertRaises(ValueError):
            _sample(keys.replace(b'time: 1',b'time: 0'),3,np.arange(4)/4,4)
    def test_outfit_keys(self):
        from stock_profiles import parse_ini
        from switcher import cycle_options
        text = '''
[CommandListEVLayerUnderbody]
[TextureOverride0Evelyn3333Blend]
[KeyEVOutfitTop]
key = alt 1
run = CommandListEVOutfitTop
[CommandListEVOutfitTop]
$ev_join_hide_top = 1 - $ev_join_hide_top
'''
        controls = list(cycle_options('Evelyn.ini',parse_ini(text)[1],{}))
        self.assertEqual([c.variable for c in controls],['$ev_draw_top'])
        self.assertEqual(controls[0].values,(0.,1.))
        self.assertEqual(controls[0].default,0.)
    def test_no_arbitrary_face_swap(self):
        from menu_faces import apply
        from types import SimpleNamespace
        import numpy as np
        mesh = SimpleNamespace(positions=np.zeros((7,3),dtype='f4'))
        self.assertIs(apply('@stock/meshes/unrelated/mesh.fmt',mesh),mesh)
        self.assertIs(apply('SomeMod/face.ini',mesh),mesh)
