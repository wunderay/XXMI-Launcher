"""Regression checks for the offline model browser. No game or GPU required."""
from concurrent.futures import CancelledError
from importlib.util import find_spec
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import hashlib
import json
import struct
import sys
import tempfile
import unittest


VIEWER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer'


class SwitcherTests(unittest.TestCase):
    def test_gpu_memory_peaks_keep_adapters_and_segments_separate(self):
        from gpu_memory import summarize

        samples = [(0, 'a', 100, 900, 60, 800), (1, 'b', 0, 700, 40, 700),
                   (5, 'a', 150, 880, 30, 800), (9, 'a', 125, 890, 45, 800)]
        report = summarize(samples, 1000)
        self.assertEqual(report['a']['local'], dict(start_bytes=100, peak_bytes=150, end_bytes=125,
                                                    rise_bytes=50, min_budget_bytes=880))
        self.assertEqual(report['a']['nonlocal']['rise_bytes'], 0)
        self.assertEqual(report['a']['max_sample_gap_ms'], 5)
        self.assertEqual(report['b']['local']['peak_bytes'], 0)
        self.assertIsNone(report['b']['max_sample_gap_ms'])

    def setUp(self):
        path = patch.object(sys, 'path', [str(VIEWER), *sys.path])
        path.start()
        self.addCleanup(path.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    @unittest.skipUnless(find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
    def test_desktop_image_does_not_alias_png_or_mutable_cached_frames(self):
        from PIL import Image
        from server import MeshViewer
        from switcher import Switcher

        viewer = MeshViewer(self.root, single_render=True)
        viewer.profiles = {'Demo': dict(model='Actor', sources=[], parts=[])}
        viewer.models = {'Actor': dict(complete=True, parts=[{'source': '@stock/body.fmt'}])}
        viewer.renderer = object()
        browser = Switcher(viewer)

        def render(parts, camera, **kwargs):
            image = Image.new('RGB', (700, 700), 'red') if camera.get('as_image') else b'PNG'
            return image, dict(draws=1)

        viewer.render_model = render
        image, info = browser.render('Demo', as_image=True)
        self.assertFalse(info['cache_hit'])
        image.putpixel((0, 0), (0, 0, 0))
        again, info = browser.render('Demo', as_image=True)
        self.assertTrue(info['cache_hit'])
        self.assertEqual(again.getpixel((0, 0)), (255, 0, 0))
        png, info = browser.render('Demo')
        self.assertFalse(info['cache_hit'])
        self.assertEqual(png, b'PNG')
        self.assertEqual(sorted(entry[3] for entry in browser.frames.values()), [3, 700 * 700 * 4])

    def test_latest_selection_wins_even_when_old_render_has_started(self):
        from switcher import LatestPreview

        started, release = Event(), Event()
        rendered = []

        def render(label, *, checkpoint):
            rendered.append(label)
            if label == 'old':
                started.set()
                release.wait(3)
            checkpoint()
            return label

        worker = LatestPreview(SimpleNamespace(render=render))
        self.addCleanup(worker.close)
        old = worker.submit('old')
        self.assertTrue(started.wait(3))
        queued = worker.submit('skipped')
        current = worker.submit('current')
        release.set()
        self.assertEqual(current.result(3), 'current')
        self.assertRaises(CancelledError, old.result)
        self.assertTrue(queued.cancelled())
        self.assertIsNone(worker.take(old))
        self.assertIsNone(worker.take(queued))
        self.assertEqual(worker.take(current), 'current')
        self.assertIsNone(worker.take(current))
        self.assertEqual(rendered, ['old', 'current'])

    def test_stock_does_not_inherit_mod_draws_or_redirects(self):
        from server import MeshViewer
        from switcher import Switcher

        source = self.root / 'demo.ini'
        source.write_text('[Constants]\nglobal $x = 0')
        profile = dict(model='Actor', sources=['demo.ini'], parts=[{'source': 'demo.ini'}],
                       source_hashes={'demo.ini': hashlib.sha256(source.read_bytes()).hexdigest()},
                       stock=[{'source': '@stock/face.fmt', 'texture': 'mod-face.dds'}])
        originals = [{'source': '@stock/body.fmt'}, {'source': '@stock/face.fmt', 'texture': '@stock/face.png'}]
        model = dict(complete=True, parts=originals)
        library = dict(models={'Actor': model}, profiles={'Demo': profile})
        (self.root / 'library.json').write_text(json.dumps(library))
        viewer = MeshViewer(self.root, stock_dir=self.root, single_render=True)
        viewer.renderer = object()
        browser = Switcher(viewer)
        seen = []

        def render(parts, camera, **kwargs):
            self.assertEqual(camera['up_axis'], 'z')
            seen.append(parts)
            return str(parts).encode(), dict(draws=len(parts))

        viewer.render_model = render
        mod, _ = browser.render('Demo')
        stock, info = browser.render('Demo', stock=True)
        self.assertEqual(seen, [profile['parts'] + profile['stock'], originals])
        self.assertNotEqual(stock, mod)
        self.assertEqual(info['stock_draws'], 2)
        viewer.profiles['Stock only'] = dict(model='Actor', sources=[], parts=[], stock=originals)
        self.assertFalse(browser.has_mod('Stock only'))
        actual, info = browser.render('Stock only')
        self.assertEqual(actual, stock)
        self.assertTrue(info['stock'])
        self.assertTrue(browser.render('Demo')[1]['cache_hit'])
        browser.render('Demo', yaw=30)
        self.assertEqual(len(seen), 4)
        source.write_text('[Constants]\nglobal $x = 100')
        with self.assertRaisesRegex(ValueError, 'profile changed'):
            browser.render('Demo')
        self.assertTrue(browser.render('Demo', stock=True)[1]['cache_hit'])
        viewer.models['Actor']['complete'] = False
        with self.assertRaisesRegex(ValueError, 'No complete stock'):
            Switcher(viewer).render('Demo', stock=True)
        viewer.models.clear()
        legacy = Switcher(viewer)
        self.assertFalse(legacy.has_stock('Demo'))
        self.assertRaises(ValueError, legacy.render, 'Demo', stock=True)
        self.assertRaises(ValueError, legacy.render, 'Missing')

    def test_cycle_discovery_excludes_menu_and_multi_variable_presets(self):
        from stock_profiles import parse_ini
        from switcher import cycle_options

        _, ini = parse_ini(r'''
[Constants]
global persist $Hair = 1
[KeyColors]
type = cycle
key = alt 0
$Hair = 0, 1, 2,
[KeyMenu]
type = cycle
$Menu = 0,1
[KeyPreset]
type = cycle
$Top = 0,1
$Bottom = 0,1
[TextureOverrideHair]
hash = 0123ABCD
run = CommandListHair
[CommandListHair]
if $hair == 1 && $top != 2
drawindexed = 3,0,0
endif
run = CommandListHair
''')
        option, = cycle_options('model.ini', ini, {'0123abcd': {}})
        self.assertEqual((option.key, option.variable, option.default), ('alt 0', '$hair', 1))
        self.assertEqual(option.values, (0, 1, 2))

    @unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
    def test_combined_stock_layout_preserves_ranges_and_explicit_materials(self):
        from PIL import Image
        from prepare_stock import compile_library

        root = self.root
        mods, metadata, cache = root/'mods', root/'components', root/'stock'
        mods.mkdir()
        metadata.mkdir()
        (root/'config.ini').write_text('game_version=1')
        obj = root/'Combined.obj'
        obj.write_text('v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 0 1\nvt 1 0\n'
                       'g Body\nf 1 2 3\ng Prop\nf 1 3 2\ng Face\nf 1 2 3\n')
        texture = root/'atlas.png'
        Image.new('RGB', (2, 2), 'green').save(texture)
        material = root/'material.json'
        material.write_text(json.dumps({'m_SavedProperties': {
            'm_TexEnvs': {'_MainTex': {'m_Texture': {'m_PathID': 123}}}}}))
        files = {'Mesh': {'combined': obj}, 'Material': {'mat_shared': material}, 'Texture2D': {'atlas': texture}}
        game = SimpleNamespace(game=root, objects=files, texture_ids={123: 'atlas'},
                               export=lambda kind, names: files[kind])
        config = {'Demo': {'meshes': ['Combined'], 'y_up': True, 'preview_note': 'Stock LOD3',
                           'submeshes': {'Combined': [{'index': 0, 'slot': 'Body', 'material': 'MAT_Shared'},
                                                       {'index': 2, 'slot': 'Face', 'material': 'MAT_Shared'}]}}}
        compile_library(game, mods, metadata, cache, config, stock_models=['Demo'])
        model = json.loads((cache/'library.json').read_bytes())['models']['Demo']
        self.assertTrue(model['complete'])
        self.assertEqual(model['preview_note'], 'Stock LOD3')
        self.assertEqual(model['part_slots'], [['Body', 0], ['Face', 0]])
        self.assertEqual([part['first_index'] for part in model['parts']], [0, 6])
        self.assertEqual(len({part['texture'] for part in model['parts']}), 1)
        config['Demo']['submeshes']['Combined'][1]['index'] = 0
        with self.assertRaisesRegex(ValueError, 'duplicate submesh'):
            compile_library(game, mods, metadata, cache, config, stock_models=['Demo'])

    @unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
    def test_initial_and_reset_material_follow_active_branch(self):
        from server import MeshViewer
        from switcher import Switcher

        root = self.root
        for filename in ['first.dds', 'second.dds']:
            (root/filename).touch()
        (root/'colors.ini').write_text(r'''
[Constants]
global persist $color = 1
[KeyColor]
type = cycle
key = k
$color = 0,1
[TextureOverrideHair]
hash = 11223344
match_first_index = 0
if $color == 0
Resource\ZZMI\Diffuse = ref ResourceFirst
else
Resource\ZZMI\Diffuse = ref ResourceSecond
endif
[ResourceFirst]
filename = first.dds
[ResourceSecond]
filename = second.dds
''')
        original = {'source': '@stock/hair.fmt', 'texture': '@stock/original.dds'}
        profile = dict(model='Demo', sources=['colors.ini'], parts=[], stock=[dict(original, texture='first.dds')])
        model = dict(parts=[original], complete=True, part_slots=[['Hair', 0]],
                     slots={'11223344': dict(component_name='Hair', object_indexes=[0])})
        (root/'library.json').write_text(json.dumps(dict(models={'Demo': model}, profiles={'Demo': profile})))
        viewer = MeshViewer(root, stock_dir=root, single_render=True)
        viewer.renderer = object()
        viewer.render_model = lambda parts, camera, **kwargs: (parts[0]['texture'].encode(), {'draws': len(parts)})
        browser = Switcher(viewer)
        control, = browser.options('Demo')
        self.assertEqual(browser.render('Demo')[0], b'second.dds')
        self.assertEqual(browser.render('Demo', options={control.id: 0})[0], b'first.dds')
        self.assertEqual(browser.render('Demo', options={})[0], b'second.dds')
        self.assertEqual(browser.render('Demo', stock=True)[0], b'@stock/original.dds')

    @unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
    def test_prepared_model_and_cycles_restore_original_geometry(self):
        from prepare_stock import compile_library
        from server import MeshViewer
        from switcher import Switcher

        root = self.root
        mods, cache, metadata = root/'Mods', root/'cache', root/'metadata'
        folder = mods/'Demo'
        folder.mkdir(parents=True)
        metadata.mkdir()
        (root/'config.ini').write_text('game_version=1')
        (metadata/'Demo.json').write_text(json.dumps([
            dict(ib='12345678', component_name='Body', object_indexes=[0])]))
        (folder/'BodyPosition.buf').write_bytes(bytes(120))
        (folder/'BodyA.ib').write_bytes(struct.pack('<III', 0, 1, 2))
        (folder/'model.ini').write_text('''
[Constants]
global persist $swap = 0
[KeyBody]
type = cycle
key = k
$swap = 0,1
[ResourceBodyPosition]
stride = 40
filename = BodyPosition.buf
[ResourceBodyAIB]
format = DXGI_FORMAT_R32_UINT
filename = BodyA.ib
[TextureOverrideBody]
hash = 12345678
match_first_index = 0
if $swap == 0
ib = ResourceBodyAIB
drawindexed = 3,0,0
endif
''')
        obj = root/'Demo_Body.obj'
        obj.write_text('v 0 0 0\nv 1 0 0\nv 0 0 1\nvt 0 0\nvt 0 1\nvt 1 0\ng Body\nf 1 2 3\n')
        game = SimpleNamespace(game=root, objects={'Mesh': {}, 'Texture2D': {}, 'Material': {}},
                               export=lambda kind, names: {'demo_body': obj} if kind == 'Mesh' else {})
        compile_library(game, mods, metadata, cache, {'Demo': {'meshes': ['Demo_Body']}})
        viewer = MeshViewer(mods, stock_dir=cache, single_render=True)
        viewer.renderer = object()
        viewer.render_model = lambda parts, camera, **kwargs: (str(parts).encode(), {'draws': len(parts)})
        switcher = Switcher(viewer)
        self.assertTrue(switcher.has_stock('Demo'))
        self.assertEqual(viewer.profiles['Demo']['stock'], [])
        option, = switcher.options('Demo')
        base, _ = switcher.render('Demo')
        switched, info = switcher.render('Demo', options={option.id: 1})
        stock, _ = switcher.render('Demo', stock=True)
        self.assertEqual(switched, stock)
        self.assertNotEqual(base, stock)
        self.assertEqual(info['stock_draws'], 1)
        self.assertRaises(ValueError, switcher.render, 'Demo', options={option.id: 99})
        self.assertRaises(ValueError, switcher.render, 'Demo', stock=True, options={option.id: 1})
