"""MCP viewer for the active Zenless Zone Zero window and saved captures."""

import argparse
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import sys


PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
ENABLE_FILE = '.zzmi-viewer-enabled'
MAX_IMAGE_BYTES = 12 * 1024 * 1024
FORMATS = {
    '.png': ('image/png', b'\x89PNG\r\n\x1a\n'),
    '.jpg': ('image/jpeg', b'\xff\xd8\xff'),
    '.jpeg': ('image/jpeg', b'\xff\xd8\xff'),
}
TOOLS = [
    {
        'name': 'capture_game',
        'description': 'Read the current frame of a foreground Zenless Zone Zero window on Windows.',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'list_captures',
        'description': 'List PNG and JPEG screenshots supplied for Zenless Zone Zero skin evaluation.',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'view_captures',
        'description': 'View one or two game screenshots in order, for example to compare camera distances.',
        'inputSchema': {
            'type': 'object',
            'properties': {'names': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 2}},
            'required': ['names'],
            'additionalProperties': False,
        },
    },
]


def is_regular(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def valid_capture_name(name):
    return (isinstance(name, str) and bool(name) and not any(char in name for char in '/\\:\0')
            and Path(name).suffix.lower() in FORMATS)


def message(text):
    return {'type': 'text', 'text': text}


def capture_game_frame():
    if sys.platform != 'win32':
        raise ValueError('Live window capture requires Windows.')
    try:
        import psutil
        import pywintypes
        import win32gui
        import win32process
        from PIL import ImageGrab
    except ImportError as error:
        raise ValueError('Use the launcher’s Windows Python dependencies for live window capture.') from error

    def foreground_game():
        window = win32gui.GetForegroundWindow()
        if not window:
            return None
        try:
            _, pid = win32process.GetWindowThreadProcessId(window)
            executable = Path(psutil.Process(pid).exe()).name.casefold()
        except (OSError, psutil.Error, pywintypes.error):
            return None
        if executable in {'zenlesszonezero.exe', 'zenlesszonezerobeta.exe'}:
            return window, pid
        return None

    target = foreground_game()
    if target is None:
        raise ValueError('Zenless Zone Zero must be the foreground window.')
    buffer = BytesIO()
    try:
        with ImageGrab.grab(window=target[0]) as frame:
            if frame.getbbox() is None:
                raise ValueError('Capture was blank. Try running the game in borderless window mode.')
            frame.thumbnail((2560, 1440))
            frame.save(buffer, format='PNG')
    except OSError as error:
        raise ValueError('Windows could not capture the game window.') from error
    if foreground_game() != target:
        raise ValueError('The foreground game window changed during capture.')
    if buffer.tell() > MAX_IMAGE_BYTES:
        raise ValueError('Captured frame exceeds the image size limit.')
    return {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(buffer.getvalue()).decode('ascii')}


class CaptureViewer:
    def __init__(self, directory):
        self.directory = directory

    def enabled(self):
        try:
            return is_regular((self.directory / ENABLE_FILE).lstat())
        except OSError:
            return False

    def list_captures(self):
        names = []
        for path in self.directory.iterdir():
            if not valid_capture_name(path.name):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if is_regular(info) and 0 < info.st_size <= MAX_IMAGE_BYTES:
                names.append(path.name)
        return [message(json.dumps(sorted(names), ensure_ascii=True))]

    def view_capture(self, name):
        path = self.directory / name
        try:
            info = path.lstat()
            if not is_regular(info) or not 0 < info.st_size <= MAX_IMAGE_BYTES:
                raise ValueError('Each capture must be a regular PNG or JPEG file up to 12 MiB.')
            flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            with open(path, 'rb', opener=lambda file, mode: os.open(file, mode | flags)) as capture:
                opened_info = os.fstat(capture.fileno())
                if not is_regular(opened_info) or not os.path.samestat(opened_info, info):
                    raise ValueError('The capture changed. Try again after saving it.')
                contents = capture.read(MAX_IMAGE_BYTES + 1)
                if capture.tell() != info.st_size or os.fstat(capture.fileno()).st_mtime_ns != info.st_mtime_ns:
                    raise ValueError('The capture changed. Try again after saving it.')
        except OSError:
            raise ValueError('The requested capture is unavailable.') from None
        mime_type, signature = FORMATS[path.suffix.lower()]
        if not contents.startswith(signature):
            raise ValueError('The capture does not match its PNG or JPEG extension.')
        return [message(name), {
            'type': 'image', 'mimeType': mime_type, 'data': base64.b64encode(contents).decode('ascii'),
        }]

    def call(self, params):
        try:
            if not self.enabled():
                raise ValueError('The ZZMI capture viewer is disabled.')
            name = params.get('name')
            args = params.get('arguments', {})
            if name == 'capture_game' and args == {}:
                content = [capture_game_frame()]
            elif name == 'list_captures' and args == {}:
                content = self.list_captures()
            elif name == 'view_captures' and isinstance(args, dict) and args.keys() == {'names'}:
                names = args['names']
                if not isinstance(names, list) or not 1 <= len(names) <= 2 or not all(map(valid_capture_name, names)):
                    raise ValueError('Supply one or two PNG or JPEG filenames from list_captures.')
                content = [item for capture in names for item in self.view_capture(capture)]
            else:
                raise ValueError('Unknown tool or invalid arguments.')
            if not self.enabled():
                raise ValueError('The ZZMI capture viewer is disabled.')
            return {'content': content}
        except OSError:
            return {'content': [message('The capture directory is unavailable.')], 'isError': True}
        except ValueError as exc:
            return {'content': [message(str(exc))], 'isError': True}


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
            'serverInfo': {'name': 'zzmi-capture-viewer', 'version': '1.0.0'},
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
    parser.add_argument('--captures-dir', type=Path, required=True, help='Dedicated directory of game captures')
    directory = parser.parse_args().captures_dir.resolve()
    if not directory.is_dir():
        parser.error('--captures-dir must be an existing directory')
    viewer = CaptureViewer(directory)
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
