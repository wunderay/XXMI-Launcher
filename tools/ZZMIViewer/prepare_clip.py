"""Prepare one local AnimeStudio mesh, matching rig and dense animation clip.

Example (supply reader, runtime, installation, index and output directories):
  --archive 97381107.blk --mesh Avatar_Female_Size03_Trigger_LOD3
  --clip Avatar_Female_Size03_Trigger_Ani_MainCity_Sprint_Loop
  --preview-groups 0 1 2 --follow-path Bip001

The sample omits group 3 because its upper bound is below the character's
lower bound throughout this clip. Omitting --preview-groups keeps every draw.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from clip_preview import ClipPreview
from stock_cache import GameLibrary


def prepare(game, archive, mesh, clip, output, groups=None, follow=None):
    """Read only local archive files. Keep duplicate object names separated by CAB."""
    spec = dict(mesh='mesh.json', rig='rig.json', clip='clip.anim', materials=[],
                archive=archive.name, archive_sha256=sha256(archive.read_bytes()).hexdigest())
    if groups is not None:
        spec['preview_groups'] = groups
    if follow:
        spec['follow_path'] = follow
    with TemporaryDirectory(dir=game.work) as temp:
        temp = Path(temp)
        def extract(kind, names, mode='JSON', extra=()):
            folder = temp / kind
            pattern = '^(?:' + '|'.join(re.escape(name) for name in names) + ')$'
            game.run(archive, folder, ['--types', kind + ':Both', *extra,
                                       '--names', pattern, '--export_type', mode, '--logger_flags', 'Error'])
            return folder / kind

        mesh_file, = extract('Mesh', [mesh]).glob('*.json')
        clip_file, = extract('AnimationClip', [clip], 'Convert').glob('*.anim')
        game.run(archive, temp / 'rig', [
            '--types', 'GameObject:Both', 'Transform:Parse', 'SkinnedMeshRenderer:Parse',
            'Mesh:Parse', 'Avatar:Parse', 'Animator:Parse', '--group_assets', 'BySource',
            '--export_type', 'JSON', '--logger_flags', 'Error'])
        matches = []
        for file in (temp / 'rig').rglob('*.json'):
            node = json.loads(file.read_bytes())
            smr = node.get('m_SkinnedMeshRenderer')
            if smr and smr['m_Mesh']['Name'] == mesh:
                matches.append((file.parent, smr))
        if len(matches) != 1:
            raise ValueError('Expected exactly one renderer for the selected mesh in this archive.')
        rig, smr = matches[0]
        spec['source_cab'] = rig.name
        nodes = [json.loads(p.read_bytes()) for p in sorted(rig.glob('*.json'))]
        names = [m['Name'] for m in smr['m_Materials']]
        folder = extract('Material', names)
        materials = {m['m_Name']: m for m in (json.loads(p.read_bytes()) for p in folder.glob('*.json'))}
        bindings = []
        for index, name in enumerate(names):
            if groups is not None and index not in groups:
                bindings.append({})
                continue
            env = materials[name]['m_SavedProperties']['m_TexEnvs']
            paths = {}
            for role, key in [('base_color', '_MainTex'), ('normal_map', '_LightTex'),
                              ('light_map', '_OtherDataTex'), ('material_map', '_OtherDataTex2')]:
                ref = env.get(key, {}).get('m_Texture', {})
                if not ref.get('m_PathID'):
                    continue
                texture = ref.get('Name') or game.texture_ids.get(ref['m_PathID'])
                if not texture:
                    raise ValueError(f'Unresolved texture for {name}, {key}.')
                paths[role] = texture.casefold()
            if 'base_color' not in paths:
                raise ValueError(f'No base color for {name}.')
            bindings.append(paths)
        textures = game.export('Texture2D', {key for maps in bindings for key in maps.values()})
        missing = {key for maps in bindings for key in maps.values()} - textures.keys()
        if missing:
            raise ValueError('Missing exported material textures: ' + ', '.join(sorted(missing)))
        output.mkdir(parents=True, exist_ok=False)
        (output / 'textures').mkdir()
        shutil.copyfile(mesh_file, output / spec['mesh'])
        shutil.copyfile(clip_file, output / spec['clip'])
        (output / spec['rig']).write_text(json.dumps(nodes, separators=(',', ':')), encoding='utf-8')
        for path in textures.values():
            shutil.copyfile(path, output / 'textures' / path.name)
        for name, maps in zip(names, bindings, strict=True):
            spec['materials'].append(dict(name=name, maps={k: 'textures/' + textures[v].name for k,v in maps.items()}))
        manifest = output / 'manifest.json'
        manifest.write_text(json.dumps(spec, indent=2), encoding='utf-8')
        return ClipPreview(manifest).report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for option in ('game-dir', 'reader', 'work-dir', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    for option in ('archive', 'mesh', 'clip'):
        parser.add_argument('--' + option, required=True)
    parser.add_argument('--dotnet', type=Path)
    parser.add_argument('--index-dir', type=Path)
    parser.add_argument('--preview-groups', type=int, nargs='+')
    parser.add_argument('--follow-path')
    args = parser.parse_args()
    library = GameLibrary(args.game_dir, args.work_dir, args.reader, args.dotnet)
    library.index(args.index_dir)
    block = Path(args.archive)
    if not block.is_absolute():
        block = library.data / 'StreamingAssets' / 'Blocks' / block
    print(json.dumps(prepare(library, block, args.mesh, args.clip, args.output,
                             args.preview_groups, args.follow_path), indent=2))
