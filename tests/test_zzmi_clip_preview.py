from importlib.util import find_spec
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zlib import crc32


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'


@unittest.skipUnless(find_spec('numpy'), 'Clip sampler requires NumPy.')
class ClipSamplingTests(unittest.TestCase):
    def setUp(self):
        modules = patch.object(sys, 'path', [str(VIEWER), *sys.path])
        modules.start()
        self.addCleanup(modules.stop)
        from clip_preview import ClipPreview
        self.preview = ClipPreview
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root/'manifest.json'
        h = crc32(b'Joint')
        self.manifest.write_text(json.dumps(dict(mesh='mesh.json', rig='rig.json', clip='run.anim',
                                                 materials=[dict(name='Surface', maps={})], follow_path='Joint')))
        rig = []
        for i, name in enumerate(('Rig', 'Joint'), 1):
            rig.append(dict(m_Name=name, m_Components=[dict(m_PathID=i)],
                            m_Transform=dict(m_Father=dict(m_PathID=i-1), m_LocalPosition=dict(X=0,Y=i-1,Z=0),
                                             m_LocalScale=dict(X=1,Y=1,Z=1), m_LocalRotation=dict(X=0,Y=0,Z=0,W=1))))
        rig[0]['m_SkinnedMeshRenderer'] = dict(m_Mesh=dict(Name='Body'), m_Bones=[dict(m_PathID=2)],
                                               m_Materials=[dict(Name='Surface')])
        (self.root/'rig.json').write_text(json.dumps(rig))
        bind = {f'M{c}{r}': int(c == r) for c in range(4) for r in range(4)}
        bind['M31'] = -1
        self.mesh = dict(m_Name='Body', m_BoneNameHashes=[h], m_BindPose=[bind], m_VertexCount=3,
                         m_Vertices=[0,1,0, 1,1,0, 0,2,0], m_Normals=[0,0,1]*3,
                         m_UV0=[0,0,1,0,0,1], m_Tangents=[1,0,0,1]*3, m_Indices=[0,1,2],
                         m_Skin=[dict(weight=[1,0,0,0],boneIndex=[0]*4)]*3,
                         m_SubMeshes=[dict(topology='Triangles', baseVertex=0, indexCount=3)])
        (self.root/'mesh.json').write_text(json.dumps(self.mesh))
        text = 'AnimationClip:\n  m_Name: Test\n  m_SampleRate: 2\n  m_StartTime: 0\n  m_StopTime: 1\n'
        for kind, keys in [('Rotation', [(0,0,0,1), (0,0,1,0)]), ('Position', [(0,1,0), (2,1,0)]),
                           ('Scale', [(1,1,1), (1,1,1)])]:
            text += f'  m_{kind}Curves:\n  - curve:\n'
            for index, values in enumerate(keys):
                data = ', '.join(f'{k}: {v}' for k,v in zip('xyzw', values))
                text += f'        time: {index/2}\n        value: {{{data}}}\n'
            text += f'    path: path_{h}\n'
        (self.root/'run.anim').write_text(text)

    def test_authored_rotation_translation_and_fixed_tracking_camera(self):
        import numpy as np
        clip = self.preview(self.manifest)
        self.assertEqual(clip.report['matched_bones'], 1)
        self.assertEqual(clip.report['rest_matrix_max_error'], 0.)
        np.testing.assert_allclose(clip.skin(0)[0], [[0,1,0],[1,1,0],[0,2,0]])
        np.testing.assert_allclose(clip.skin(1)[0], [[2,1,0],[1,1,0],[2,0,0]])
        np.testing.assert_allclose(clip.camera_offset(1), [2,0,0])
        np.testing.assert_allclose(clip.camera_bounds(), [[-1,0,0],[1,2,0]])
        self.assertRaises(ValueError, clip.skin, 2)
        self.assertRaises(ValueError, clip.skin, -1)

    def test_rejects_bad_bind_or_unmatched_palette(self):
        self.mesh['m_BindPose'][0]['M31'] = 0
        (self.root/'mesh.json').write_text(json.dumps(self.mesh))
        with self.assertRaisesRegex(ValueError, 'inverse bind'):
            self.preview(self.manifest)
        self.mesh['m_BoneNameHashes'] = [123]
        (self.root/'mesh.json').write_text(json.dumps(self.mesh))
        with self.assertRaisesRegex(ValueError, 'palette'):
            self.preview(self.manifest)

    def test_refuses_to_interpolate_missing_frames(self):
        path = self.root/'run.anim'
        path.write_text(path.read_text().replace('time: 0.5', 'time: 0.4'))
        with self.assertRaisesRegex(ValueError, 'sample rate'):
            self.preview(self.manifest)
