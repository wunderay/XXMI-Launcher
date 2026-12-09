"""Opt-in MCP server for offline previews of user-supplied ZZMI meshes."""

import argparse
import base64
import json
from pathlib import Path
import stat
import sys
from time import perf_counter_ns

from geometry import assets_current, inspect_geometry, load_mesh
from render import Renderer
from texture import load_texture


PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
ENABLE_FILE = '.zzmi-viewer-enabled'
MESH_FIELDS = {
    'source': {'type': 'string', 'description': 'Root-relative FMT or ZZMI INI path.'},
    'position_resource': {'type': 'string', 'description': 'Explicit INI position resource section.'},
    'index_resource': {'type': 'string', 'description': 'Explicit INI index resource section.'},
    'uv_resource': {'type': 'string', 'description': 'Explicit INI TEXCOORD0 buffer resource.'},
    'uv_format': {'type': 'string', 'enum': ['R32G32_FLOAT', 'R16G16_FLOAT']},
    'uv_offset': {'type': 'integer', 'minimum': 0, 'description': 'Byte offset of TEXCOORD0 in the INI UV stream.'},
}
CAMERA_FIELDS = {
    'size': {'type': 'integer', 'minimum': 128, 'maximum': 1024, 'default': 512},
    'yaw': {'type': 'number', 'minimum': -360, 'maximum': 360, 'default': 20},
    'pitch': {'type': 'number', 'minimum': -89, 'maximum': 89, 'default': 12},
    'texture': {'type': 'string', 'description': 'Optional root-relative base-color DDS or PNG path.'},
}
TOOLS = [
    {
        'name': 'inspect_mesh',
        'description': 'Discover local INI resources or validate mesh buffers and report counts and indexed bounds.',
        'inputSchema': {'type': 'object', 'properties': MESH_FIELDS, 'required': ['source'],
                        'additionalProperties': False},
    },
    {
        'name': 'render_mesh',
        'description': 'Return a PNG of an offline ZZMI mesh with neutral lighting, without running the game.',
        'inputSchema': {'type': 'object', 'properties': {**MESH_FIELDS, **CAMERA_FIELDS}, 'required': ['source'],
                        'additionalProperties': False},
    },
]


def message(text):
    return {'type': 'text', 'text': text}


class MeshViewer:
    def __init__(self, directory):
        self.directory = directory
        self.renderer = None
        self.asset = None

    def enabled(self):
        try:
            info = (self.directory / ENABLE_FILE).lstat()
        except OSError:
            return False
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    def require_enabled(self):
        if not self.enabled():
            self.asset = None
            if self.renderer is not None:
                self.renderer.release_assets()
            raise ValueError('The ZZMI mesh viewer is disabled.')

    def mesh_and_texture(self, source, resources, texture_path):
        selection = source, resources, texture_path
        if self.asset is not None:
            previous, mesh, texture, versions = self.asset
            if selection == previous and assets_current(self.directory, versions):
                return mesh, texture
            self.asset = None
            if self.renderer is not None:
                self.renderer.release_assets()
        versions = {}
        mesh = load_mesh(self.directory, source, versions=versions, **resources)
        texture = load_texture(self.directory, texture_path, versions=versions) if texture_path is not None else None
        self.asset = selection, mesh, texture, versions
        return mesh, texture

    def call(self, params):
        try:
            self.require_enabled()
            name, args = params.get('name'), params.get('arguments', {})
            if not isinstance(args, dict) or not isinstance(args.get('source'), str):
                raise ValueError('Provide a root-relative mesh source.')
            source = args['source']
            resources = {key: args[key] for key in MESH_FIELDS if key in args and key != 'source'}
            if name == 'inspect_mesh' and args.keys() <= MESH_FIELDS.keys():
                information = inspect_geometry(self.directory, source, **resources)
                content = [message(json.dumps(information))]
            elif name == 'render_mesh' and args.keys() <= (MESH_FIELDS.keys() | CAMERA_FIELDS.keys()):
                camera = {key: args[key] for key in CAMERA_FIELDS if key in args and key != 'texture'}
                if 'texture' in args and not isinstance(args['texture'], str):
                    raise ValueError('Select a local DDS or PNG base-color texture.')
                started = perf_counter_ns()
                previous = self.asset
                mesh, texture = self.mesh_and_texture(source, resources, args.get('texture'))
                if self.renderer is None:
                    self.renderer = Renderer()
                pixels = self.renderer.render(mesh, texture=texture, **camera)
                information = {
                    **mesh.describe(), 'renderer': self.renderer.device,
                    'material': 'lit base color' if texture is not None else 'solid geometry preview',
                    'cache_hit': self.asset is previous, 'render_ms': round((perf_counter_ns() - started) / 1e6, 2),
                }
                content = [
                    message(json.dumps(information)),
                    {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(pixels).decode('ascii')},
                ]
            else:
                raise ValueError('Unknown tool or invalid arguments.')
            self.require_enabled()
            return {'content': content}
        except OSError:
            return {'content': [message('A required local mesh file is unavailable.')], 'isError': True}
        except ValueError as error:
            return {'content': [message(str(error))], 'isError': True}


def dispatch(viewer, request):
    if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
        return {'error': {'code': -32600, 'message': 'Invalid Request'}}
    if 'id' not in request:
        return None
    method = request['method']
    params = request.get('params', {})
    if not isinstance(params, dict):
        return {'error': {'code': -32602, 'message': 'Invalid params'}}
    if method == 'initialize':
        version = params.get('protocolVersion')
        return {'result': {
            'protocolVersion': version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'zzmi-mesh-viewer', 'version': '2.0.0'},
        }}
    if method == 'ping':
        return {'result': {}}
    if method == 'tools/list':
        return {'result': {'tools': TOOLS}}
    if method == 'tools/call':
        return {'result': viewer.call(params)}
    return {'error': {'code': -32601, 'message': 'Method not found'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-dir', type=Path, required=True, help='Dedicated directory of local mesh assets')
    directory = parser.parse_args().assets_dir.resolve()
    if not directory.is_dir():
        parser.error('--assets-dir must be an existing directory')
    viewer = MeshViewer(directory)
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode('utf-8'))
        except (UnicodeError, ValueError):
            request_id = None
            response = {'error': {'code': -32700, 'message': 'Parse error'}}
        else:
            request_id = request.get('id') if isinstance(request, dict) else None
            response = dispatch(viewer, request)
        if response is not None:
            print(json.dumps({'jsonrpc': '2.0', 'id': request_id, **response}), flush=True)


if __name__ == '__main__':
    main()
