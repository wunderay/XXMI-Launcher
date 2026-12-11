import base64
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


SERVER = Path(__file__).resolve().parents[1] / 'tools' / 'ZZMIViewer' / 'server.py'
FMT = """stride: 20
topology: trianglelist
format: DXGI_FORMAT_R16_UINT
element[0]:
  SemanticName: TEXCOORD
  Format: DXGI_FORMAT_R16G16_FLOAT
  AlignedByteOffset: 4
element[1]:
  SemanticName: POSITION
  Format: DXGI_FORMAT_R32G32B32_FLOAT
  AlignedByteOffset: 8
"""
INI = """[ResourceBodyPosition]
type = Buffer
stride = 12
filename = Meshes\\BodyPosition.buf
[ResourceBodyIndex]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = Meshes\\BodyIndex.buf
[ResourceBodyUV]
type = Buffer
stride = 8
filename = Meshes\\BodyTexcoord.buf
"""
POSITIONS = [(-1, -1, 0), (1, -1, 0), (0, 1, 0), (500, 500, 500)]
UV = [(0, 1), (1, 1), (0.5, 0), (0, 0)]


@unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
class SharedTextureProfileTests(unittest.TestCase):
    def test_hair_variants_and_section_boundaries(self):
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            from diagnostics import conditional_findings
            from stock_profiles import commands

            lines = ['if $hair == 1', 'ps-t3 = ResourceGray', 'else if $hair == 0',
                     'ps-t3 = ResourceRed', 'endif', 'drawindexed = 3, 0, 0']
            self.assertEqual(list(conditional_findings('[Hair]\n'+'\n'.join(lines), 'hair.ini')), [])
            for color, texture in [(0, 'resourcered'), (1, 'resourcegray')]:
                draws = list(commands({'hair':lines}, 'hair', {'vars':{'$hair':color}}))
                self.assertEqual(draws[0][1]['ps-t3'], texture)
            lines[2] = 'if $hair == 0'
            findings = list(conditional_findings('[Hair]\n'+'\n'.join(lines)+'\n[Other]', 'hair.ini'))
            self.assertEqual([f[1] for f in findings], ['unclosed_if'])

    def test_whole_mesh_skip_follows_outfit_selection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            from stock_profiles import mod_draws

            root = Path(temp)
            slots = {'12345678': {'component_name': 'Cape', 'object_indexes': [0, 18]}}
            for stock, expected in [(0, {('Cape', 0), ('Cape', 1)}), (1, set())]:
                ini = {
                    'constants': [f'global persist $stock = {stock}'],
                    'textureoverridecape': ['hash = 12345678', 'if !$stock', 'handling = skip', 'endif'],
                }
                draws, covered = mod_draws(root, root / 'cape.ini', ini, slots)
                self.assertEqual(draws, [])
                self.assertEqual(covered, expected)

    def test_shared_materials_and_companion_receipts(self):
        import hashlib
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as temp, patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            from prepare_stock import compile_library, slot_overrides
            from stock_profiles import profiles

            install = Path(temp).resolve()
            root = install / 'Mods'
            folder = root / 'Demo'
            folder.mkdir(parents=True)
            (folder / 'BodyPosition.buf').write_bytes(bytes(120))
            (folder / 'BodyTexcoord.buf').write_bytes(bytes(60))
            (folder / 'BodyA.ib').write_bytes(struct.pack('<III', 0, 1, 2))
            (folder / 'body.dds').touch()
            (install / 'outside.dds').touch()
            (install / 'config.ini').write_text('game_version=1\n')
            provider = folder / 'maps.ini'
            provider.write_text('namespace=Demo\\Maps\n[ResourceColor]\nfilename=body.dds\n'
                                '[ResourceOutside]\nfilename=../../outside.dds\n'
                                '[ResourceConflict]\nfilename=body.dds\n')
            (folder / 'extra.ini').write_text('namespace=Demo\\Maps\n[ResourceConflict]\nfilename=body.dds\n')
            (folder / 'DISABLEDmaps.ini').write_text('namespace=Demo\\Maps\n[ResourceColor]\nfilename=body.dds\n')
            (folder / 'model.ini').write_text(
                '[ResourceBodyPosition]\nstride=40\nfilename=BodyPosition.buf\n'
                '[ResourceBodyTexcoord]\nstride=20\nfilename=BodyTexcoord.buf\n'
                '[ResourceBodyAIB]\nformat=DXGI_FORMAT_R32_UINT\nfilename=BodyA.ib\n'
                '[TextureOverrideBody]\nhash=12345678\nmatch_first_index=0\nib=ResourceBodyAIB\n'
                'Resource\\ZZMI\\Diffuse = ref Resource\\DEMO\\Maps\\COLOR\n'
                'Resource\\ZZMI\\LightMap = ref Resource\\Demo\\Maps\\Outside\n'
                'Resource\\ZZMI\\NormalMap = ref Resource\\Demo\\Maps\\Conflict\ndrawindexed=3,0,0\n')
            component_dir = install / 'components'
            component_dir.mkdir()
            slot = dict(ib='12345678', component_name='Body', object_indexes=[0])
            (component_dir / 'Demo.json').write_text(json.dumps([slot]))
            slots = {slot['ib']: slot}
            shared = {}
            _, entries = profiles(root, {'Demo': slots}, shared)['Demo']
            used = set()
            self.assertEqual(slot_overrides(entries, slots, root, shared_textures=shared, dependencies=used),
                             {('Body', 0, 'diffuse'): 'Demo/body.dds'})
            self.assertEqual(used, {provider})
            game = SimpleNamespace(game=install, objects={'Mesh': {}}, export=lambda kind, names: {})
            result = compile_library(game, root, component_dir, install / 'out', {})['Demo']
            part, = result['parts']
            self.assertEqual(part['texture'], 'Demo/body.dds')
            self.assertNotIn('normal_map', part)
            self.assertNotIn('light_map', part)
            self.assertEqual(result['sources'], ['Demo/model.ini', 'Demo/maps.ini'])
            for name in result['sources']:
                self.assertEqual(result['source_hashes'][name], hashlib.sha256((root / name).read_bytes()).hexdigest())


class ZZMIViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.marker = self.directory / '.zzmi-viewer-enabled'
        (self.directory / 'Mesh.fmt').write_text(FMT)
        (self.directory / 'Mesh.vb').write_bytes(b''.join(
            struct.pack('<I2e3f', 0, *uv, *position) for position, uv in zip(POSITIONS, UV)))
        (self.directory / 'Mesh.ib').write_bytes(struct.pack('<3H', 0, 1, 2))
        (self.directory / 'mod.ini').write_text(INI)
        meshes = self.directory / 'Meshes'
        meshes.mkdir()
        (meshes / 'BodyPosition.buf').write_bytes(b''.join(struct.pack('<3f', *point) for point in POSITIONS))
        (meshes / 'BodyIndex.buf').write_bytes(struct.pack('<3I', 0, 1, 2))
        (meshes / 'BodyTexcoord.buf').write_bytes(b''.join(struct.pack('<2f', *uv) for uv in UV))
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            self.server = runpy.run_path(str(SERVER))
        self.viewer = self.server['MeshViewer'](self.directory)

    def ask(self, name, **args):
        return self.viewer.call({'name': name, 'arguments': args})

    @unittest.skipUnless(find_spec('PIL'), 'Optional viewer dependencies are unavailable.')
    def test_texture_residency_reuses_exact_images_and_rechecks_versions(self):
        from PIL import Image

        self.marker.touch()
        for file, color in [('a.png', 'red'), ('b.png', 'green'), ('c.png', 'blue')]:
            Image.new('RGBA', (4, 4), color).save(self.directory / file)
        viewer = self.viewer
        viewer.decoded_maps.limit = 2 * 4 * 4 * 4
        maps = dict(base_color='a.png', normal_map='b.png', light_map='a.png')
        first, versions = viewer.load_material(maps, False)
        self.assertIs(first['base_color'], first['light_map'])
        self.assertEqual(set(versions), {'a.png', 'b.png'})
        self.assertEqual(viewer.decoded_maps.bytes, 128)
        second, _ = viewer.load_material(dict(normal_map='a.png'), False)
        self.assertIs(second['normal_map'], first['base_color'])
        viewer.load_material(dict(base_color='c.png'), False)
        self.assertEqual([key[1] for key in viewer.decoded_maps.entries], ['a.png', 'c.png'])
        Image.new('RGBA', (5, 4), 'blue').save(self.directory / 'a.png')
        refreshed, _ = viewer.load_material(dict(base_color='a.png'), False)
        self.assertEqual(refreshed['base_color'].getpixel((0, 0)), (0, 0, 255, 255))
        self.assertEqual(viewer.decoded_maps.bytes, 80)
        self.assertFalse(viewer.current(versions))
        self.marker.unlink()
        with self.assertRaisesRegex(ValueError, 'disabled'):
            viewer.require_enabled()
        self.assertFalse(viewer.decoded_maps.entries)
        self.assertEqual(viewer.decoded_maps.bytes, 0)

    def test_native_texture_residency_charges_entire_payload_and_rejects_oversize(self):
        cache = self.server['TextureResidency'](200)
        texture = self.server['BPTCTexture']((4, 4), 98, bytes(164), ((4, 4, 148, 16),))
        cache.put('a', texture, None)
        cache.put('b', texture, None)
        self.assertEqual(cache.bytes, 164)
        self.assertEqual(list(cache.entries), ['b'])
        cache.put('large', self.server['BPTCTexture']((8, 8), 98, bytes(212), ()), None)
        self.assertEqual(list(cache.entries), ['b'])
        self.assertEqual(cache.bytes, 164)

    def test_stdio_negotiates_tools_and_dynamic_enable(self):
        self.assertTrue(self.ask('inspect_mesh', source='mod.ini')['isError'])
        self.marker.touch()
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list'},
            {'id': 3, 'method': 'tools/call', 'params': {
                'name': 'inspect_mesh', 'arguments': {'source': 'mod.ini'},
            }},
        ]
        process = subprocess.run(
            [sys.executable, str(SERVER), '--assets-dir', str(self.directory)],
            input=''.join(json.dumps({'jsonrpc': '2.0', **request}) + '\n' for request in requests),
            capture_output=True, text=True, timeout=10, check=True,
        )
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([response['id'] for response in responses], [1, 2, 3])
        self.assertEqual(responses[0]['result']['protocolVersion'], '2025-06-18')
        self.assertEqual({tool['name'] for tool in responses[1]['result']['tools']},
                         {'inspect_mesh', 'render_mesh', 'render_model', 'diagnose_mods', 'list_profiles',
                          'render_selection', 'list_clips', 'inspect_clip', 'render_clip_frame'})
        self.assertEqual(json.loads(responses[2]['result']['content'][0]['text'])['index_candidates'], ['ResourceBodyIndex'])
        self.marker.unlink()
        self.assertTrue(self.ask('inspect_mesh', source='mod.ini')['isError'])

    def test_clip_scope_and_revocation_during_render(self):
        self.assertTrue(self.ask('inspect_clip')['isError'])
        self.marker.touch()
        self.assertTrue(self.ask('inspect_clip')['isError'])
        manifest = self.directory / 'chosen.json'
        manifest.touch()
        self.viewer = self.server['MeshViewer'](self.directory, clip_manifest=manifest)
        clip = Mock(frame_count=3, report={'frame_count': 3, 'name': 'Preview'})
        module = Mock()
        module.ClipPreview.return_value = clip
        with patch.dict(sys.modules, {'clip_preview': module}):
            info = self.ask('inspect_clip')
            self.assertEqual(json.loads(info['content'][0]['text']), clip.report)
            self.assertTrue(self.ask('inspect_clip', manifest='../other.json')['isError'])
            self.assertTrue(self.ask('render_clip_frame', frame=1, manifest='../other.json')['isError'])
            for frame in (-1, 3, 1.5, True):
                self.assertTrue(self.ask('render_clip_frame', frame=frame)['isError'])
            clip.render.return_value = b'pixels', {'frame': 2}
            result = self.ask('render_clip_frame', frame=2, size=128)
            self.assertEqual(base64.b64decode(result['content'][1]['data']), b'pixels')
            self.assertIs(self.viewer.renderer, clip.renderer)
            def revoke(**kwargs):
                self.marker.unlink()
                return b'private', {}
            clip.render.side_effect = revoke
            result = self.ask('render_clip_frame', frame=0)
            self.assertTrue(result['isError'])
            self.assertEqual([c['type'] for c in result['content']], ['text'])
            self.assertIsNone(self.viewer.clip.preview)
            clip.close.assert_called_once()
            self.marker.touch()
            self.assertFalse(self.ask('inspect_clip').get('isError'))
            self.assertEqual(module.ClipPreview.call_count, 2)

    def test_named_clip_catalog_scope_and_switching(self):
        home = self.directory / 'prepared'
        library = home / 'library'
        library.mkdir(parents=True)
        (library / 'library.json').write_text('{"profiles": {}}')
        for directory in ('clip-sample', 'clips/walk', 'clips/idle-2', 'clips/agent walk.v2'):
            folder = home / directory
            folder.mkdir(parents=True)
            (folder / 'manifest.json').write_text('{}')
        (home / 'clips/empty').mkdir()
        self.viewer = self.server['MeshViewer'](self.directory, stock_dir=library)
        self.assertTrue(self.ask('list_clips')['isError'])
        self.marker.touch()
        listing = json.loads(self.ask('list_clips')['content'][0]['text'])
        self.assertEqual(listing, {'clips': ['@default', 'agent walk.v2', 'idle-2', 'walk'], 'default': '@default'})
        self.assertTrue(self.ask('list_clips', path='elsewhere')['isError'])
        for key in ('../walk', '..', 'C:/other', 'empty', 'dir/nested', None, 1):
            with self.subTest(key=key):
                self.assertTrue(self.ask('inspect_clip', clip=key)['isError'])
        def sample(path, renderer=None):
            id_ = path.parent.name
            clip = Mock(frame_count=2, report={'name': id_}, renderer=renderer)
            clip.render.return_value = id_.encode(), {'frame': 1}
            return clip
        module = Mock()
        module.ClipPreview.side_effect = sample
        with patch.dict(sys.modules, {'clip_preview': module}):
            self.assertEqual(json.loads(self.ask('inspect_clip', clip='idle-2')['content'][0]['text'])['name'], 'idle-2')
            idle = self.viewer.clip.preview
            response = self.ask('render_clip_frame', clip='walk', frame=1)
            self.assertEqual(base64.b64decode(response['content'][1]['data']), b'walk')
            idle.close.assert_called_once()
            self.assertEqual(json.loads(self.ask('inspect_clip')['content'][0]['text'])['name'], 'clip-sample')
            sample_clip = self.viewer.clip.preview
            self.marker.unlink()
            self.assertTrue(self.ask('list_clips')['isError'])
            sample_clip.close.assert_called_once()
        override = self.directory / 'custom.json'
        override.write_text('{}')
        catalog = self.server['ClipCatalog'](library, override)
        self.assertEqual(catalog.manifest('@default'), override)
        self.assertEqual(catalog.manifest('walk'), home / 'clips/walk/manifest.json')
        self.assertEqual(self.server['ClipCatalog'](None, override).entries(), {'@default': override})

    def test_named_clips_skip_linked_directories_and_manifests(self):
        import os
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as elsewhere:
            target = Path(elsewhere)
            (target / 'manifest.json').write_text('{}')
            catalog = self.server['ClipCatalog'](self.directory / 'library', None)
            folder = self.directory / 'clips'
            folder.mkdir()
            linked_file = folder / 'linked-file'
            linked_file.mkdir()
            os.link(target / 'manifest.json', linked_file / 'manifest.json')
            self.assertEqual(catalog.entries(), {})
            try:
                (folder / 'linked-dir').symlink_to(target, target_is_directory=True)
            except (NotImplementedError, OSError):
                return
            self.assertEqual(catalog.entries(), {})
            with self.assertRaises(ValueError):
                catalog.manifest('linked-dir')

    def test_prepared_clip_and_mesh_share_stdio_renderer(self):
        manifest = SERVER.parents[2] / '!BUILD/ZZZ Viewer/clip-sample/manifest.json'
        if not manifest.is_file() or not all(find_spec(p) for p in ('numpy', 'moderngl', 'glcontext', 'PIL')):
            self.skipTest('Requires the optional prepared clip and offscreen viewer dependencies.')
        self.marker.touch()
        calls = [('inspect_clip', {}), ('render_mesh', {'source': 'Mesh.fmt', 'size': 128}),
                 ('render_clip_frame', {'frame': 0, 'size': 128}), ('render_clip_frame', {'frame': 18, 'size': 128}),
                 ('render_mesh', {'source': 'Mesh.fmt', 'size': 128}), ('render_clip_frame', {'frame': 0, 'size': 128})]
        lines = [json.dumps({'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
                             'params': {'name': tool, 'arguments': args}}) for i, (tool, args) in enumerate(calls)]
        process = subprocess.run([sys.executable, str(SERVER), '--assets-dir', str(self.directory),
                                  '--clip-manifest', str(manifest)], text=True, capture_output=True,
                                 input='\n'.join(lines) + '\n', timeout=60, check=True)
        results = [json.loads(line)['result'] for line in process.stdout.splitlines()]
        self.assertEqual(len(results), len(calls))
        for result in results:
            if result.get('isError') and 'Could not start the standalone OpenGL' in result['content'][0]['text']:
                self.skipTest('Offscreen context unavailable')
            self.assertFalse(result.get('isError'), result['content'][0])
        self.assertGreater(json.loads(results[0]['content'][0]['text'])['frame_count'], 18)
        images = [result['content'][1]['data'] for result in results[1:]]
        self.assertEqual(images[0], images[3])
        self.assertEqual(images[1], images[4])
        self.assertNotEqual(images[1], images[2])

    def test_rejects_external_paths_and_linked_assets(self):
        self.marker.touch()
        for name in ('../mod.ini', '..\\mod.ini', str(self.directory / 'mod.ini'), 'C:mod.ini'):
            with self.subTest(name=name):
                self.assertTrue(self.ask('inspect_mesh', source=name)['isError'])
        try:
            (self.directory / 'link.ini').symlink_to(self.directory / 'mod.ini')
        except (NotImplementedError, OSError):
            return
        self.assertTrue(self.ask('inspect_mesh', source='link.ini')['isError'])

    def test_agent_profile_selection_and_cache_revocation(self):
        self.viewer.profiles = {'stand-in': {'model': 'actor', 'sources': [], 'parts': []}}
        self.viewer.models = {'actor': {'complete': True, 'parts': [{'source': '@stock/face.fmt'}]}}
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            self.assertTrue(self.ask('list_profiles')['isError'])
            self.marker.touch()
            listing = self.ask('list_profiles', profile='stand-in')
            self.assertEqual(json.loads(listing['content'][0]['text'])['profiles'], [
                {'profile': 'stand-in', 'model': 'actor', 'stock': True, 'mod': False, 'controls': []}])
            for args in ({'profile': 'other'}, {'profile': 'stand-in', 'view': 'mod'},
                         {'profile': 'stand-in', 'view': 'stock', 'yaw': float('nan')},
                         {'profile': 'stand-in', 'view': 'stock', 'size': True},
                         {'profile': 'stand-in', 'view': 'stock', 'options': {'hair': []}}):
                self.assertTrue(self.ask('render_selection', **args)['isError'])
            self.viewer.switcher.frames['stale'] = b'previous frame'
            self.marker.unlink()
            self.assertTrue(self.ask('list_profiles')['isError'])
            self.assertFalse(self.viewer.switcher.frames)

    def test_stock_scene_moves_with_selected_folders(self):
        import shutil
        self.marker.touch()
        cache = self.directory / 'prepared'
        cache.mkdir()
        for ext in ('fmt', 'ib', 'vb'):
            shutil.copyfile(self.directory / ('Mesh.' + ext), cache / ('face.' + ext))
        lib = {'profiles': {'example': {'sources': ['Mesh.fmt'], 'parts': [{'source': 'Mesh.fmt'}],
                                        'stock': [{'source': '@stock/face.fmt'}]}}}
        (cache / 'library.json').write_text(json.dumps(lib))
        moved = self.directory / 'moved-library'
        cache.rename(moved)
        viewer = self.server['MeshViewer'](self.directory, stock_dir=moved)
        parts, count = viewer.complete_model({'parts': [{'source': 'Mesh.fmt'}]})
        self.assertEqual(count, 1)
        self.assertEqual(viewer.asset_location(parts[-1]['source']), (moved, 'face.fmt'))
        self.assertEqual(viewer.complete_model({'mod': 'example', 'include_stock': False}),
                         ([{'source': 'Mesh.fmt'}], 0))
        if find_spec('numpy'):
            mesh, _ = viewer.mesh_and_texture('@stock/face.fmt', {}, {})
            self.assertEqual(len(mesh.indices), 3)
            self.assertIs(mesh, viewer.mesh_and_texture('@stock/face.fmt', {}, {})[0])
        with self.assertRaisesRegex(ValueError, 'Unknown mod'):
            viewer.complete_model({'mod': '../unknown'})

    @unittest.skipUnless(find_spec('numpy'), 'NumPy is required for geometry diagnostics.')
    def test_diagnostics_report_broken_draw_and_continue(self):
        self.marker.touch()
        self.viewer.profiles = {
            'clean': {'sources': ['mod.ini'], 'parts': [{'source': 'Mesh.fmt'}], 'stock': []},
            'broken': {'sources': ['mod.ini'], 'parts': [{'source': 'Mesh.fmt', 'index_count': 12}], 'stock': []}}
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            response = self.ask('diagnose_mods')
            report = json.loads(response['content'][0]['text'])
            self.assertEqual(report['status_counts'], {'error': 1, 'passed': 1})
            self.assertEqual(report['profiles']['broken']['findings'][0]['code'], 'invalid_draw')
            (self.directory / 'Mesh.ib').write_bytes(struct.pack('<3H', 0, 0, 0))
            report = json.loads(self.ask('diagnose_mods', mod='clean')['content'][0]['text'])
            self.assertEqual(report['profiles']['clean']['findings'][0]['code'], 'collapsed_draw')

    @unittest.skipUnless(find_spec('numpy'), 'NumPy is required for geometry diagnostics.')
    def test_diagnostics_locate_damaged_headers_and_optional_files(self):
        self.marker.touch()
        with (self.directory / 'mod.ini').open('a') as output:
            output.write('ResourceMissingBracket]\n[ResourceOptional]\nfilename = glow.dds\n')
        self.viewer.profiles = {'outfit': {'sources': ['mod.ini'], 'parts': [{'source': 'Mesh.fmt'}], 'stock': []}}
        with patch.object(sys, 'path', [str(SERVER.parent), *sys.path]):
            result = json.loads(self.ask('diagnose_mods')['content'][0]['text'])['profiles']['outfit']
        self.assertEqual({f['code']: f['severity'] for f in result['findings']},
                         {'malformed_section': 'error', 'missing_declared_file': 'review'})

    @unittest.skipUnless(find_spec('numpy'), 'Optional NumPy viewer dependency is unavailable.')
    def test_loads_fmt_and_ini_geometry_uv_and_indexed_bounds(self):
        self.marker.touch()
        for source, resources in (
            ('Mesh.fmt', {}),
            ('mod.ini', dict(position_resource='ResourceBodyPosition', index_resource='ResourceBodyIndex',
                             uv_resource='ResourceBodyUV', uv_format='R32G32_FLOAT', uv_offset=0)),
        ):
            with self.subTest(source=source):
                result = self.ask('inspect_mesh', source=source, **resources)
                self.assertFalse(result.get('isError', False), result)
                geometry = json.loads(result['content'][0]['text'])
                self.assertEqual(geometry, {'vertices': 4, 'triangles': 1, 'has_texcoord0': True,
                                            'bounds': [[-1, -1, 0], [1, 1, 0]]})

    @unittest.skipUnless(find_spec('numpy'), 'Optional NumPy viewer dependency is unavailable.')
    def test_rejects_out_of_range_index(self):
        self.marker.touch()
        (self.directory / 'Mesh.ib').write_bytes(struct.pack('<3H', 0, 1, 4))
        result = self.ask('inspect_mesh', source='Mesh.fmt')
        self.assertTrue(result['isError'])
        self.assertIn('outside the vertex buffer', result['content'][0]['text'])

    @unittest.skipUnless(find_spec('numpy'), 'Optional NumPy viewer dependency is unavailable.')
    def test_drawindexed_subset_and_signed_base_vertex(self):
        self.marker.touch()
        (self.directory / 'Mesh.ib').write_bytes(struct.pack('<6H', 0, 1, 2, 1, 2, 3))
        args = dict(source='Mesh.fmt', first_index=3, index_count=3, base_vertex=-1)
        result = self.ask('inspect_mesh', **args)
        self.assertFalse(result.get('isError'), result)
        self.assertEqual(json.loads(result['content'][0]['text'])['bounds'][1], [1, 1, 0])
        for changes in [dict(base_vertex=-2), dict(index_count=6), dict(first_index=-1)]:
            self.assertTrue(self.ask('inspect_mesh', **(args | changes))['isError'])

    @unittest.skipUnless(all(find_spec(name) for name in ('numpy', 'moderngl', 'glcontext', 'PIL')),
                         'Optional offscreen viewer dependencies are unavailable.')
    def test_materials_cutouts_and_model_depth(self):
        from PIL import Image

        self.marker.touch()
        def paint(name, rgba):
            Image.new('RGBA', (4, 4), rgba).save(self.directory / name)
        paint('FrontDiffuse.png', (128, 128, 128, 0))
        paint('Rear.png', (0, 245, 12, 255))
        # Move the front triangle toward the Y-up camera, keeping the UVs.
        (self.directory / 'Front.fmt').write_text(FMT)
        (self.directory / 'Front.ib').write_bytes((self.directory / 'Mesh.ib').read_bytes())
        (self.directory / 'Front.vb').write_bytes(b''.join(
            struct.pack('<I2e3f', 0, *uv, x, y, z + .2) for (x, y, z), uv in zip(POSITIONS, UV)))
        front = dict(source='Front.fmt', texture='FrontDiffuse.png')
        rear = dict(source='Mesh.fmt', texture='Rear.png')
        camera = dict(size=128, yaw=0, pitch=0, light_yaw=0, light_pitch=0)
        def pixel(name, **args):
            result = self.ask(name, **args, **camera)
            if result.get('isError') and 'Could not start the standalone OpenGL' in result['content'][0]['text']:
                self.skipTest('Offscreen context unavailable')
            self.assertFalse(result.get('isError'), result)
            with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as im:
                return im.getpixel((64, 64)), json.loads(result['content'][0]['text'])
        for order in ([front, rear], [rear, front]):
            center, _ = pixel('render_model', parts=order)
            self.assertLessEqual(max(abs(x - 128) for x in center), 2)
        cutout, _ = pixel('render_model', parts=[dict(front, alpha_cutoff=.5), rear])
        self.assertGreater(cutout[1], 235)
        projection = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, .3, 0, 0, 0, 1]
        for reversed_depth in (False, True):
            result = self.ask('render_model', parts=[front, rear], object_to_clip=projection, reverse_z=reversed_depth,
                              width=256, height=128, **camera)
            self.assertFalse(result.get('isError'), result)
            with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as im:
                self.assertEqual(im.size, (256, 128))
                self.assertEqual(im.getpixel((128, 64))[1] > 235, not reversed_depth)
        original, meta = pixel('render_mesh', **front)
        self.assertEqual(meta['maps'], ['base_color'])
        paint('FrontNormalMap.png', (255, 128, 0, 255))
        bumped, meta = pixel('render_mesh', **front)
        self.assertIn('normal_map', meta['maps'])
        self.assertFalse(meta['cache_hit'])
        self.assertLess(bumped[1], original[1] - 8)
        plain, _ = pixel('render_mesh', **front, auto_maps=False)
        self.assertEqual(plain, original)

    @unittest.skipUnless(all(find_spec(name) for name in ('numpy', 'moderngl', 'glcontext', 'PIL')),
                         'Optional offscreen viewer dependencies are unavailable.')
    def test_offscreen_renderer_uses_supplied_base_color_dds(self):
        from PIL import Image

        self.marker.touch()
        Image.new('RGB', (4, 4), (255, 12, 12)).save(self.directory / 'albedo.dds')
        for texture in ({}, {'texture': 'albedo.dds'}):
            result = self.ask('render_mesh', source='Mesh.fmt', size=128, yaw=0, pitch=0, **texture)
            if result.get('isError') and 'Could not start the standalone OpenGL' in result['content'][0]['text']:
                self.skipTest('An offscreen OpenGL 3.3 device is unavailable.')
            self.assertFalse(result.get('isError', False), result)
            self.assertEqual(result['content'][1]['mimeType'], 'image/png')
            with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as image:
                self.assertEqual(image.size, (128, 128))
                red, _, blue = image.getpixel((64, 64))
                if texture:
                    self.assertGreater(red, blue * 5)
                else:
                    self.assertGreater(blue, red)
                metadata = json.loads(result['content'][0]['text'])
                self.assertEqual(metadata['material'], 'lit base color' if texture else 'solid geometry preview')

        previous = self.viewer.renderer.vao
        self.assertFalse(self.ask('render_mesh', source='Mesh.fmt', texture='albedo.dds', yaw=30).get('isError', False))
        self.assertIs(self.viewer.renderer.vao, previous)
        updated = self.directory / 'new.dds'
        Image.new('RGB', (4, 4), (12, 255, 12)).save(updated)
        updated.replace(self.directory / 'albedo.dds')
        result = self.ask('render_mesh', source='Mesh.fmt', texture='albedo.dds', size=128, yaw=0, pitch=0)
        self.assertFalse(result.get('isError', False), result)
        self.assertIsNot(self.viewer.renderer.vao, previous)
        with Image.open(BytesIO(base64.b64decode(result['content'][1]['data']))) as image:
            red, green, _ = image.getpixel((64, 64))
            self.assertGreater(green, red * 5)
        self.marker.unlink()
        self.assertTrue(self.ask('render_mesh', source='Mesh.fmt')['isError'])
        self.assertIsNone(self.viewer.renderer.vao)
