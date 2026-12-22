"""Install and roll back the fork's own DLL by clicking through the real launcher window.

XXMI_GUI_PICTURES=<folder> also saves a picture of every step and an animation of all of them.
Without Windows it runs under Xvfb with the start-up benchmark's stubs when XXMI_GUI_PICTURES is set.
Replaced: the system's file chooser, the update check and network, and the publisher's signature
on the installed libraries, where an earlier build of this fork stands in for the original DLL and
the two companions are inert. The game launch stops after the library step; no game is started.
The fork DLL being installed and its pinned hashes are the real ones.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]

DRIVER = r'''
import hashlib, traceback, types
from tkinter import TclError
from PIL import ImageGrab
import core.application as A
import core.config_manager as Config
import core.event_manager as Events
from core.game_launcher import Launcher
import gui.windows.main.main_window as MW

if not WINDOWS:   # the user's own Windows key seals the rollback records
    import win32crypt
    win32crypt.CryptProtectData = lambda data, *a: b'sealed' + data
    win32crypt.CryptUnprotectData = lambda data, *a: ('', data.removeprefix(b'sealed'))
    import core.packages.migoto_package as migoto_package   # needs the Windows process list
    migoto_package.assert_process_idle = lambda names: None
A.Application.auto_update = lambda self, *a, **k: None   # network, excluded
job = json.loads(os.environ['XXMI_FORK_FLOW'])
pictures = Path(job['pictures']) if job['pictures'] else None
importer = Path(job['importer'])
frames, seen, texts = [], [], []


def descend(widget):
    yield widget
    for child in widget.winfo_children():
        yield from descend(child)


def text_of(widget):
    try:
        return str(widget.cget('text'))
    except (AttributeError, ValueError, TclError):
        return ''


def drive(window):
    """Yields until the window reaches the next state; the caller resumes it from Tk's loop."""
    def shoot(name=None):
        window.update_idletasks()
        if pictures is None:
            return
        x, y = window.winfo_rootx(), window.winfo_rooty()
        picture = ImageGrab.grab((x, y, x + window.winfo_width(), y + window.winfo_height()))
        frames.append(picture)
        if name:
            picture.save(pictures / f'{name}.png', optimize=True)

    def find(kind, text):
        for widget in descend(window):
            if type(widget).__name__ == kind and text_of(widget) == text and widget.winfo_ismapped():
                return widget

    def wait(kind, text):
        while (widget := find(kind, text)) is None:
            yield
        for _ in range(6):   # let the window finish drawing
            yield
        return widget

    def message(title, text, name=None):
        def shown():
            frame = window.message_frame
            heading = frame and getattr(frame, 'message_title', None)
            return heading and ' '.join(window.launcher_frame.canvas.itemcget(heading._text_id, 'text').split())
        while shown() != title:
            assert shown() in (None, title), shown()
            yield
        for _ in range(6):
            yield
        seen.append(title)
        assert text in texts[-1], texts[-1]
        if name:
            shoot(name)

    def answer(confirm):
        frame = window.message_frame
        button = frame.confirm_button if confirm else frame.cancel_button
        button.hovered = True
        window.after(1, lambda: button._handle_button_release(None))
        while window.message_frame is frame:
            yield

    window.attributes('-topmost', True)
    Events.Fire(Events.Application.OpenSettings(tab_name='IMPORTER_TAB'))
    yield from wait('OptionWidgetValueButton', 'Status and rollback')
    target = scroll = find('OptionWidgetValueButton', 'Status and rollback')
    while not hasattr(scroll, '_parent_canvas'):
        scroll = scroll.master
    canvas = scroll._parent_canvas
    window.update_idletasks()
    offset = target.winfo_rooty() - scroll.winfo_rooty()
    canvas.yview_moveto(max(0, offset - canvas.winfo_height() // 2) / max(1, scroll.winfo_height()))
    for _ in range(6):
        yield
    shoot('1-settings')
    original = (importer / 'd3d11.dll').read_bytes()

    install = yield from wait('OptionWidgetValueButton', 'Install from ZIP...')
    import gui.windows.settings.frames.importer_settings_frame as settings
    settings.filedialog.askopenfilename = lambda **options: job['altered']
    window.after(1, install.invoke)
    yield from message('XXMI libraries operation refused', 'not a fork build known', '2-altered-dll-refused')
    assert not Launcher.xxmi_injector.development_release.selected
    yield from answer(True)

    settings.filedialog.askopenfilename = lambda **options: job['archive']
    install = yield from wait('OptionWidgetValueButton', 'Install from ZIP...')
    window.after(1, install.invoke)
    yield from message('Fork XXMI DLL selected', 'next game launch', '3-installed')
    release = Launcher.xxmi_injector.development_release
    assert release.selected and (importer / 'd3d11.dll').read_bytes() == original
    yield from answer(True)

    # Cancelled before any launch: edits made since stay
    (importer / 'd3dx.ini').write_bytes(b'[Loader]\n; edited after selection\n')
    status = yield from wait('OptionWidgetValueButton', 'Status and rollback')
    window.after(1, status.invoke)
    yield from message('Development package pin', 'has not been deployed yet')
    yield from answer(True)
    yield from message('Development package rolled back', 'No game files were changed', '4-cancelled')
    assert not release.selected and b'edited' in (importer / 'd3dx.ini').read_bytes()
    yield from answer(True)
    install = yield from wait('OptionWidgetValueButton', 'Install from ZIP...')
    window.after(1, install.invoke)
    yield from message('Fork XXMI DLL selected', 'next game launch')
    yield from answer(True)

    # The launcher's own library step of the next game launch
    Launcher.xxmi_injector.run_pre_launch(types.SimpleNamespace(process_name='XXMI fixture game.exe'))
    deployed = hashlib.sha256((importer / 'd3d11.dll').read_bytes()).hexdigest()
    assert deployed == job['dll_sha256'], deployed

    status = yield from wait('OptionWidgetValueButton', 'Status and rollback')
    shoot()
    window.after(1, status.invoke)
    yield from message('Development package pin', 'later edits to that file are lost', '5-status')
    yield from answer(True)
    yield from message('Development package rolled back', 'restored and verified', '6-rolled-back')
    assert not release.selected and (importer / 'd3d11.dll').read_bytes() == original
    yield from answer(True)
    yield from wait('OptionWidgetValueButton', 'Install from ZIP...')
    shoot()


def driven_open(self, *a, **k):
    security = Launcher.xxmi_injector.security
    security.publisher.verify = lambda signature, data: signature == 'fixture ' + hashlib.sha256(data).hexdigest()
    steps = drive(self)
    deadline = time.monotonic() + 60

    def finish(error=None):
        if pictures is not None and len(frames) > 1:
            small = [f.convert('RGB').resize((f.width * 3 // 4, f.height * 3 // 4)) for f in frames]
            small[0].save(pictures / 'flow.gif', save_all=True, append_images=small[1:], duration=2500, loop=0, optimize=True)
        print('FLOW ' + json.dumps(dict(error=error, seen=seen)), flush=True)
        os._exit(1 if error else 0)

    def advance():
        # Scheduled first, so the steps continue inside a dialog's own event loop
        self.after(100, advance)
        if time.monotonic() > deadline:
            if pictures is not None:
                x, y = self.winfo_rootx(), self.winfo_rooty()
                ImageGrab.grab((x, y, x + self.winfo_width(), y + self.winfo_height())).save(pictures / 'stuck.png')
            finish('Stuck; visible: ' + repr([(type(w).__name__, text_of(w)) for w in descend(self)
                                               if text_of(w) and w.winfo_ismapped()]))
        try:
            next(steps)
        except StopIteration:
            finish()
        except Exception:
            finish(traceback.format_exc())
    self.report_callback_exception = lambda *e: finish(''.join(traceback.format_exception(*e)))
    self.after(500, advance)
    self.mainloop()


def fatal(title=None, message=None, **options):   # app.py's own box for a failed start
    print('FLOW ' + json.dumps(dict(error=f'{title}: {message}', seen=seen)), flush=True)
    os._exit(1)


import tkinter.messagebox
tkinter.messagebox.showerror = fatal
show_messagebox = MW.MainWindow.show_messagebox


def recorded_messagebox(self, event=None, **options):
    texts.append(str(event.message))
    return show_messagebox(self, event, **options)


MW.MainWindow.show_messagebox = recorded_messagebox
MW.MainWindow.open = driven_open
sys.argv = [os.path.join(app_dir, 'app.py')]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


@unittest.skipUnless(sys.platform == 'win32' or os.environ.get('XXMI_GUI_PICTURES'), 'Real launcher GUI requires Windows')
class ForkBuildFlowTests(unittest.TestCase):
    def test_refuse_install_and_roll_back_in_the_real_window(self):
        import hashlib
        import zipfile
        sys.path.insert(0, str(REPOSITORY / 'tools/perf'))
        self.addCleanup(sys.path.remove, str(REPOSITORY / 'tools/perf'))
        from bench_gui_startup import CHILD
        from core.fork_builds import FORK_BUILDS
        # The benchmark's child up to its measurements: platform stubs and the launcher's own setup order
        setup, marker, _ = CHILD.partition('# --- Image work counters')
        self.assertTrue(marker)

        pictures = os.environ.get('XXMI_GUI_PICTURES')
        if pictures:
            Path(pictures).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='xxmi-fork-flow-', ignore_cleanup_errors=True) as work:
            root = Path(work).resolve()
            shutil.copytree(REPOSITORY / 'src/xxmi_launcher', root / 'src/xxmi_launcher',
                            ignore=shutil.ignore_patterns('__pycache__'))
            for folder in ('Locale', 'Themes'):
                shutil.copytree(REPOSITORY / folder, root / folder)

            def sign(data):
                return 'fixture ' + hashlib.sha256(data).hexdigest()
            package = root / 'Resources/Packages/XXMI'
            importer = root / 'GIMI'
            package.mkdir(parents=True)
            importer.mkdir()
            signatures = {}
            older = REPOSITORY / 'development-builds/prepared-loading/4599c694c23c/XXMI-Prepared-Loading-development-win-x64.zip'
            with zipfile.ZipFile(older) as before:   # the launcher reads this DLL's version resource at start
                original = before.read('d3d11.dll')
            for name in ('d3d11.dll', 'd3dcompiler_47.dll', '3dmloader.dll'):
                data = original if name == 'd3d11.dll' else b'inert ' + name.encode()
                (package / name).write_bytes(data)
                signatures[name] = sign(data)
            (package / 'Manifest.json').write_text(json.dumps(dict(version='1.4.6', signatures=signatures)))
            for name in ('d3d11.dll', 'd3dcompiler_47.dll'):
                shutil.copyfile(package / name, importer / name)
            (importer / 'd3dx.ini').write_text('[Loader]\n')
            (root / 'XXMI Launcher Config.json').write_text(json.dumps(dict(
                Launcher=dict(active_importer='GIMI', enabled_importers=['GIMI'], auto_update=False),
                Importers=dict(GIMI=dict(Importer=dict(importer_folder=str(importer)))))))

            build = FORK_BUILDS[-1]
            archive, = (REPOSITORY / 'development-builds/prepared-loading' / build.dll_sha256[:12]).glob('*.zip')
            altered = root / 'altered.zip'
            with zipfile.ZipFile(archive) as real, zipfile.ZipFile(altered, 'w') as changed:
                changed.writestr('d3d11.dll', real.read('d3d11.dll')[:-1] + b'!')
                changed.writestr('PreparationCapabilities.json', real.read('PreparationCapabilities.json'))
            job = dict(pictures=pictures and str(Path(pictures).resolve()), importer=str(importer), archive=str(archive),
                       altered=str(altered), dll_sha256=build.dll_sha256)
            child = root / 'flow.py'
            child.write_text(setup + DRIVER, encoding='utf-8')
            result = subprocess.run(
                [sys.executable, str(child), str(root / 'src/xxmi_launcher')], capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=100,
                env={**os.environ, 'PYTHONPATH': '', 'PYTHONIOENCODING': 'utf-8', 'XXMI_FORK_FLOW': json.dumps(job),
                     'HTTPS_PROXY': 'http://127.0.0.1:9', 'HTTP_PROXY': 'http://127.0.0.1:9'})
            line = next((l for l in result.stdout.splitlines() if l.startswith('FLOW ')), None)
            self.assertIsNotNone(line, result.stdout[-2000:] + result.stderr[-4000:])
            flow = json.loads(line[5:])
            self.assertIsNone(flow['error'], flow['error'])
            self.assertEqual(flow['seen'], [
                'XXMI libraries operation refused', 'Fork XXMI DLL selected',
                'Development package pin', 'Development package rolled back', 'Fork XXMI DLL selected',
                'Development package pin', 'Development package rolled back'])


if __name__ == '__main__':
    unittest.main()
