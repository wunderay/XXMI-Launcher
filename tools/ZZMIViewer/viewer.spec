from pathlib import Path

from PyInstaller.utils.hooks import collect_all


root = Path(SPECPATH)
data, binaries, hidden = collect_all('glcontext')
data.extend((str(root / filename), '.') for filename in ('character.vert', 'character.frag', 'replay_rdc.py'))
# Local previews may have additional generated tables beside the viewer.
optional_data = ('menu_faces.npz', 'motion_materials.tsv.gz', 'motion_textures.tsv.gz',
                 'outfit_rigs.npz', 'rig_alternates.json', 'rig_index.json', 'rig_variants.json')
data.extend((str(root / name), '.') for name in optional_data if (root / name).is_file())
entries = ('viewer_app', 'server', 'replay_rdc')
analysis = Analysis(
    [str(root / (entry + '.py')) for entry in entries],
    binaries=binaries, datas=data, hiddenimports=[*hidden, 'PIL.DdsImagePlugin'],
)
modules = PYZ(analysis.pure)


def executable(entry, name, console):
    # PyInstaller puts shared runtime hooks before the entry scripts.
    scripts = [row for row in analysis.scripts if row[0] not in entries or row[0] == entry]
    return EXE(modules, scripts, [], exclude_binaries=True, name=name, console=console)


gui = executable('viewer_app', 'ZZZ Viewer', False)
agent = executable('server', 'ZZZ Viewer Agent', True)
replay = executable('replay_rdc', 'ZZZ Frame Replay', True)
bundle = COLLECT(gui, agent, replay, analysis.binaries, analysis.datas, name='ZZZ Viewer')
