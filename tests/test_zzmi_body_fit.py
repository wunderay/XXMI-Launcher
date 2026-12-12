from importlib.util import find_spec
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'
PROFILE = r"""
[ResourceHeroPosition]
stride = 40
filename = HeroPosition.buf
[ResourceAFResize7Input]
stride = 40
filename = HeroPosition.buf
[ResourceEVBodyField1]
stride = 16
filename = fit.buf
[CustomShaderAFResize7]
cs = ../CharacterBodySliders/Geometry/SmoothRegionalFit256.hlsl
cs-t52 = ref ResourceEVBodyField1
Dispatch = 1, 1, 1
"""


class BodyFitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, 'path', [str(VIEWER), *sys.path]))
        from stock_profiles import parse_ini
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = [(self.root / 'Hero' / 'variant.ini', parse_ini(PROFILE)[1])]

    def test_selector_covers_single_value_variant_keys(self):
        from stock_profiles import parse_ini
        from switcher import cycle_options
        text = '''
[ResourceYanagiBodyVirtualDiffuse]
[TextureOverrideBody]
hash = 12345678
if $clothes == 1
ib = ResourceBodyIB.1
endif
'''
        for i in (1, 2, 3, 4):
            text += f'[KeyVariant{i}]\ntype = cycle\n$Clothes = {i}\n$recalculate = 1\n'
        control, = cycle_options('hero.ini', parse_ini(text)[1], {'12345678': {}})
        self.assertEqual(control.id, 'hero.ini|$clothes')
        self.assertEqual(control.values, (1, 2, 3, 4))

    def test_slot_maps_and_channels(self):
        import body_fit
        self.assertEqual(len(body_fit.controls(self.profile)), 9)
        entry = body_fit.bindings(self.root, self.profile)['hero/heroposition.buf']
        self.assertEqual(entry.inputs, (('Hero/fit.buf', 16),))
        self.assertEqual(entry.shader, 'CharacterBodySliders/Geometry/SmoothRegionalFit256.hlsl')
        values = list(range(9))
        regional, = body_fit._steps('regional', values)
        self.assertEqual(struct.unpack_from('<9f', regional[0], 16 * 90), tuple(values))
        skeletal, = body_fit._steps('stock_floor', values)
        self.assertEqual(struct.unpack_from('<4f', skeletal[0], 16 * 95), (7, 0, 0, 8))
        shapes = list(body_fit._steps('shapes', [.25, .5, .75]))
        self.assertEqual([step[1][51] for step in shapes], [1, 2, 3])
        self.assertEqual([struct.unpack_from('<f', step[0], 16 * 88)[0] for step in shapes], [.25, .5, .75])

    def test_remielle_hips_remap_is_conditional_and_keeps_legs(self):
        from body_fit import bindings, _steps
        from stock_profiles import parse_ini
        template = """
[ResourceRemielleBodyPosition_PreSkin]
filename = Body.buf
[ResourceRemielleLegsPosition]
filename = Legs.buf
[ResourceMatrices]
filename = Matrices.buf
[ResourceWeights]
filename = Weights.buf
[ResourceReference]
filename = Reference.buf
"""
        for part in ('Body', 'Legs'):
            template += f"""
[CustomShaderResizeSkin_Remielle{part}_Test]
cs = Resize.hlsl
cs-t52 = ref ResourceMatrices
cs-t53 = ref ResourceWeights
cs-t54 = ref ResourceReference
w90 = $Shape_3Visual{{factor}}
x91 = $Shape_4Visual
dispatch = 1, 1, 1
"""
        factor = ' * (0.5 - 0.25 * $Shape_4Visual)'
        for suffix, expected in (('', .75), (factor, .28125), (factor.replace('.25', '.35'), .75)):
            ini = parse_ini(template.format(factor=suffix))[1]
            parts = bindings(self.root, [(self.root / 'Outfit.ini', ini)])
            self.assertEqual(set(parts), {'body.buf', 'legs.buf'})
            for binding in parts.values():
                with self.subTest(shader=binding.shader, suffix=suffix):
                    params, = _steps(binding.kind, [0, .25, 1, .75, .5], remap_hips=binding.remap_hips)
                    self.assertEqual(struct.unpack_from('<5f', params[0], 90 * 16), (0, .25, 1, expected, .5))

    @unittest.skipUnless(find_spec('tkinter') and find_spec('PIL'), 'Optional viewer UI unavailable')
    def test_region_labels_leave_api_keys_and_independent_hips_intact(self):
        from body_fit import CONTROLS
        from browse_models import region_labels
        from switcher import Option
        for family, channels in CONTROLS.items():
            controls = [Option('body', key, 'Body', (), default) for key, default in channels.items()]
            labels = region_labels(controls)
            self.assertEqual([c.id for c in controls], ['body|' + name for name in channels])
            self.assertEqual(len(labels), len(channels))
            display = dict(zip(channels, labels))
            if family == 'skeletal':
                self.assertEqual(display['hips'], 'Hips & Ass')
                self.assertEqual(display['legs'], 'Legs')
            else:
                self.assertEqual(display['bust'], 'Breasts')
                self.assertEqual(display['glutes'], 'Ass')
                if 'hips' in channels:
                    self.assertEqual(display['hips'], 'Hips')

    def test_invalid_inputs_rejected_before_dispatch(self):
        import body_fit
        from fit_d3d11 import identify
        with self.assertRaises(ValueError):
            identify(b'unknown code', 'regional')
        with self.assertRaises(ValueError):
            body_fit._validate('regional', {0: (bytes(32), 16)}, 3)
        with self.assertRaises(ValueError):
            body_fit._local(self.root, self.root / 'Hero', '../../asset.buf')
        for level in (-1, 2, True, float('nan')):
            with self.assertRaises(ValueError):
                body_fit.FitFrame(self.root, self.profile, {'body|waist': level}, {}, None)

    def test_shared_lod_requires_exact_matching_source(self):
        from body_fit import bindings
        from stock_profiles import parse_ini
        ini = parse_ini(PROFILE + '''
[CommandListAFResize7]
cs-u5 = copy ResourceHeroPosition
run = CustomShaderAFResize7
[ResourceAFResize10Input]
stride = 40
filename = lod.buf
''')[1]
        path = self.profile[0][0]
        path.parent.mkdir()
        rest = path.parent / 'HeroPosition.buf'
        lod = path.parent / 'lod.buf'
        rest.write_bytes(bytes(40))
        lod.write_bytes(bytes(40))
        resolved = bindings(self.root, [(path, ini)])
        self.assertEqual(resolved['hero/lod.buf'], resolved['hero/heroposition.buf'])
        lod.write_bytes(bytes(39) + b'\x01')
        self.assertNotIn('hero/lod.buf', bindings(self.root, [(path, ini)]))

    @unittest.skipUnless(find_spec('numpy'), 'Numpy unavailable')
    def test_shared_draws_reuse_fitted_stream_without_mutating_rest_or_stock(self):
        import numpy as np
        import body_fit
        from geometry import Mesh
        from unittest.mock import Mock
        field = struct.pack('<8f', 1, 3, 3, 3, 0, 0, 0, .1) + bytes(27 * 16)
        folder = self.root / 'Hero'
        folder.mkdir()
        (folder / 'fit.buf').write_bytes(field)
        shader = self.root / 'CharacterBodySliders/Geometry/SmoothRegionalFit256.hlsl'
        shader.parent.mkdir(parents=True)
        shader.write_bytes(b'fixture')
        src = np.zeros((3, 10), dtype='f4')
        src[:, 9] = -1
        result = src.copy()
        result[:, 0] = 1
        device = Mock()
        device.run.return_value = result.tobytes()
        mesh = Mesh(src[:, :3], np.array([0, 1, 2]), None, None, normals=src[:, 3:6], tangents=src[:, 6:])
        versions = {}
        frame = body_fit.FitFrame(self.root, self.profile, {'body|waist': .25}, versions, device)
        args = {'position_resource': 'ResourceHeroPosition'}
        first = frame.apply('Hero/variant.ini', args, mesh)
        second = frame.apply('Hero/variant.ini', args, mesh)
        self.assertEqual(device.run.call_count, 1)
        self.assertIs(first.positions, second.positions)
        self.assertIs(frame.apply('@stock/face.fmt', {}, mesh), mesh)
        self.assertEqual(float(first.minimum[0]), 1)
        self.assertEqual(float(mesh.positions[:, 0].max()), 0)
        self.assertEqual(set(versions), {'Hero/fit.buf', 'CharacterBodySliders/Geometry/SmoothRegionalFit256.hlsl'})

    @unittest.skipUnless(find_spec('moderngl') and find_spec('PIL'), 'Optional renderer dependencies unavailable')
    def test_nonzero_alpha_overwrites_at_original_texel_without_stretch(self):
        from PIL import Image
        from contextlib import ExitStack
        from render import Renderer, LayeredDiffuse
        try:
            renderer = Renderer()
        except ValueError as error:
            self.skipTest(str(error))
        base = Image.new('RGBA', (4, 2), (255, 0, 0, 255))
        overlay = Image.new('RGBA', (2, 2), (0, 0, 255, 0))
        overlay.putpixel((1, 0), (0, 255, 0, 3))
        with ExitStack() as resources:
            framebuffer = renderer.context.simple_framebuffer((8, 8))
            resources.callback(framebuffer.release)
            framebuffer.use()
            image = renderer._compose_layers(resources, LayeredDiffuse((base, overlay)))
            result = Image.frombytes('RGBA', image.size, image.read())
            self.assertEqual(result.getpixel((1, 0)), (0, 255, 0, 3))
            for xy in ((0, 0), (3, 0), (1, 1)):
                self.assertEqual(result.getpixel(xy), (255, 0, 0, 255))
            self.assertEqual(renderer.context.viewport, (0, 0, 8, 8))
