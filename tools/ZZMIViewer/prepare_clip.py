"""Prepare one local AnimeStudio mesh, matching rig and dense animation clip.

Example (supply reader, runtime, installation, index and output directories):
  --archive 97381107.blk --mesh Avatar_Female_Size03_Trigger_LOD3
  --clip Avatar_Female_Size03_Trigger_Ani_MainCity_Sprint_Loop
  --preview-groups 0 1 2 --follow-path Bip001

The sample omits group 3 because its upper bound is below the character's
lower bound throughout this clip. Omitting --preview-groups keeps every draw.
"""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from clip_preview import ClipPreview
from stock_cache import GameLibrary, records


def archive_digest(path):
    digest = sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def publication_directory(parent):
    # A Windows TemporaryDirectory has a private ACL. The finished bundle
    # must inherit the library folder's access for the desktop and agent.
    stage = parent / ('.clip-build-' + uuid4().hex)
    stage.mkdir()
    try:
        yield stage
    finally:
        shutil.rmtree(stage)


def export_referenced_texture(game, path_id, folder):
    """Resolve a texture whose whole-install index name differs from its block export."""
    alias = game.texture_ids.get(path_id)
    entry = game.objects['Texture2D'].get(alias.casefold()) if alias else None
    if not entry:
        return None
    _, block = entry
    game.run(block, folder, ['--map_op', 'AssetMap', '--map_type', 'JSON', '--map_name', 'textures',
                             '--types', 'Texture2D', '--logger_flags', 'Error'])
    mapped = [row for row in records(folder / 'textures.json')
              if row['Type'] == 'Texture2D' and int(row['PathID']) == path_id]
    if len(mapped) != 1 or not mapped[0]['Name']:
        return None
    name = mapped[0]['Name']
    game.run(block, folder, ['--types', 'Texture2D', '--names', '^' + re.escape(name) + '$',
                             '--export_type', 'Convert', '--logger_flags', 'Error'])
    files = list((folder / 'Texture2D').glob('*.png'))
    if len(files) != 1:
        return None
    return files[0], dict(archive=block.name, path_id=str(path_id), name=name)


def prepare(game, archive, mesh, clip, output, groups=None, follow=None, *, clip_archive=None,
            source_cab=None, framing_exclude_bones=None):
    """Read only local archive files. Keep duplicate object names separated by CAB."""
    if output.exists():
        raise FileExistsError(f'Choose a new output directory: {output}')
    clip_archive = clip_archive or archive
    spec = dict(mesh='mesh.json', rig='rig.json', clip='clip.anim', materials=[],
                archive=archive.name, archive_sha256=archive_digest(archive))
    if clip_archive != archive:
        spec.update(clip_archive=clip_archive.name, clip_archive_sha256=archive_digest(clip_archive))
    if groups is not None:
        spec['preview_groups'] = groups
    if follow:
        spec['follow_path'] = follow
    if framing_exclude_bones is not None:
        spec['framing_exclude_bones'] = framing_exclude_bones
    with TemporaryDirectory(dir=game.work) as temp:
        temp = Path(temp)
        def extract(kind, names, mode='JSON', source=archive):
            folder = temp / kind
            pattern = '^(?:' + '|'.join(re.escape(name) for name in names) + ')$'
            game.run(source, folder, ['--types', kind + ':Both',
                                       '--names', pattern, '--export_type', mode, '--logger_flags', 'Error'])
            return folder / kind

        def one_export(folder, pattern, name, source):
            files = list(folder.glob(pattern))
            if len(files) != 1:
                raise ValueError(f'Expected one export of {name} in {source.name}, found {len(files)}.')
            return files[0]

        mesh_file = one_export(extract('Mesh', [mesh]), '*.json', mesh, archive)
        clip_file = one_export(extract('AnimationClip', [clip], 'Convert', clip_archive),
                               '*.anim', clip, clip_archive)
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
        if source_cab:
            matches = [(folder, smr) for folder, smr in matches if folder.name.casefold() == source_cab.casefold()]
        elif len(matches) > 1:
            local = [(folder, smr) for folder, smr in matches if smr['m_Mesh'].get('m_FileID') == 0
                     and smr['m_Materials'] and all(mat.get('Name') for mat in smr['m_Materials'])]
            if len(local) == 1:
                matches = local
        if len(matches) != 1:
            raise ValueError('Expected one renderer for the mesh. Use --source-cab to select its exported CAB.')
        rig, smr = matches[0]
        spec['source_cab'] = rig.name
        nodes = [json.loads(p.read_bytes()) for p in sorted(rig.glob('*.json'))]
        names = [m['Name'] for m in smr['m_Materials']]
        folder = extract('Material', names)
        materials = {m['m_Name']: m for m in (json.loads(p.read_bytes()) for p in folder.glob('*.json'))}
        bindings = []
        texture_refs = defaultdict(set)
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
                texture_refs[paths[role]].add(int(ref['m_PathID']))
            if 'base_color' not in paths:
                raise ValueError(f'No base color for {name}.')
            bindings.append(paths)
        textures = game.export('Texture2D', set(texture_refs))
        for key in sorted(texture_refs.keys() - textures.keys()):
            if len(texture_refs[key]) == 1:
                path_id, = texture_refs[key]
                result = export_referenced_texture(game, path_id, temp / f'texture-{path_id}')
                if result:
                    textures[key], receipt = result
                    spec.setdefault('resolved_textures', {})[key] = receipt
        missing = texture_refs.keys() - textures.keys()
        if missing:
            raise ValueError('Missing exported material textures: ' + ', '.join(sorted(missing)))
        if len({p.name.casefold() for p in set(textures.values())}) != len(set(textures.values())):
            raise ValueError('Distinct material textures exported with the same filename.')
        output.parent.mkdir(parents=True, exist_ok=True)
        with publication_directory(output.parent) as staging:
            bundle = staging / 'prepared'
            (bundle / 'textures').mkdir(parents=True)
            shutil.copyfile(mesh_file, bundle / spec['mesh'])
            shutil.copyfile(clip_file, bundle / spec['clip'])
            (bundle / spec['rig']).write_text(json.dumps(nodes, separators=(',', ':')), encoding='utf-8')
            for path in textures.values():
                shutil.copyfile(path, bundle / 'textures' / path.name)
            for name, maps in zip(names, bindings, strict=True):
                spec['materials'].append(dict(name=name, maps={k: 'textures/' + textures[v].name for k,v in maps.items()}))
            manifest = bundle / 'manifest.json'
            manifest.write_text(json.dumps(spec, indent=2), encoding='utf-8')
            report = ClipPreview(manifest).report
            bundle.rename(output)
            return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for option in ('game-dir', 'reader', 'work-dir', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    for option in ('archive', 'mesh', 'clip'):
        parser.add_argument('--' + option, required=True)
    parser.add_argument('--dotnet', type=Path)
    parser.add_argument('--index-dir', type=Path)
    parser.add_argument('--clip-archive', type=Path, help='Block containing the animation when it is stored separately from the mesh and rig.')
    parser.add_argument('--source-cab', help='Exported CAB name containing the intended renderer if the mesh has several.')
    parser.add_argument('--preview-groups', type=int, nargs='+')
    parser.add_argument('--follow-path')
    parser.add_argument('--framing-exclude-bones', nargs='+', metavar='BONE',
                        help='Exclude vertices weighted only to these exact, unique palette names from '
                             'camera bounds. All selected triangles are still drawn.')
    args = parser.parse_args()
    library = GameLibrary(args.game_dir, args.work_dir, args.reader, args.dotnet)
    library.index(args.index_dir)
    def resolve_block(path):
        return library.data / 'StreamingAssets' / 'Blocks' / path
    print(json.dumps(prepare(library, resolve_block(args.archive), args.mesh, args.clip, args.output,
                             args.preview_groups, args.follow_path,
                             clip_archive=resolve_block(args.clip_archive) if args.clip_archive else None,
                             source_cab=args.source_cab, framing_exclude_bones=args.framing_exclude_bones), indent=2))
