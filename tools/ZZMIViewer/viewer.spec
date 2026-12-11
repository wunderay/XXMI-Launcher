from pathlib import Path

from PyInstaller.utils.hooks import collect_all


root = Path(SPECPATH)
data, binaries, hidden = collect_all('glcontext')
data.extend((str(root / filename), '.') for filename in ('character.vert', 'character.frag'))
analysis = Analysis(
    [str(root / 'viewer_app.py'), str(root / 'server.py')],
    binaries=binaries, datas=data, hiddenimports=[*hidden, 'PIL.DdsImagePlugin'],
)
modules = PYZ(analysis.pure)


def executable(entry, name, console):
    # PyInstaller puts shared runtime hooks before the two entry scripts.
    scripts = [row for row in analysis.scripts if row[0] not in ('viewer_app', 'server') or row[0] == entry]
    return EXE(modules, scripts, [], exclude_binaries=True, name=name, console=console)


gui = executable('viewer_app', 'ZZZ Viewer', False)
agent = executable('server', 'ZZZ Viewer Agent', True)
bundle = COLLECT(gui, agent, analysis.binaries, analysis.datas, name='ZZZ Viewer')
