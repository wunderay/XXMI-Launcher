"""Prepare reusable local rigs. Derived from the viewer prepare_clip helper."""
from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4


from stock_cache import records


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


def prepare_rig(game, archive, mesh, output, groups=None, follow=None, *,
            source_cab=None, framing_exclude_bones=None):
    """Read only local archive files. Keep duplicate object names separated by CAB."""
    if output.exists():
        prior = output/'manifest.json'
        if prior.is_file() and json.loads(prior.read_bytes()).get('archive_sha256')==archive_digest(archive):
            return prior
        raise FileExistsError(f'Choose a new output directory: {output}')
    spec = dict(mesh='mesh.json', rig='rig.json', materials=[],
                archive=archive.name, archive_sha256=archive_digest(archive))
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
                     and smr['m_Materials']]
            if len(local) == 1:
                matches = local
        if len(matches) != 1:
            raise ValueError('Expected one renderer for the mesh. Use --source-cab to select its exported CAB.')
        rig, smr = matches[0]
        spec['source_cab'] = rig.name
        nodes = [json.loads(p.read_bytes()) for p in sorted(rig.glob('*.json'))]
        # A mesh and all of its materials can come from different archives.
        # Resolve unnamed references by path ID from this installation's index.
        references = game.material_sources(smr['m_Materials'], archive)
        sourced = defaultdict(set)
        for ref in smr['m_Materials']:
            name,block = references.get(str(ref['m_PathID']),(ref['Name'],archive))
            ref['Name'] = name
            sourced[block].add(name)
        names = [ref['Name'] for ref in smr['m_Materials']]
        if references:
            for node in nodes:
                local = node.get('m_SkinnedMeshRenderer')
                if local and local['m_Mesh']['Name'] == mesh:
                    local['m_Materials'] = smr['m_Materials']
            spec['material_archives'] = {key:val[1].name for key,val in references.items()}
        for block,requested in sourced.items():
            folder = extract('Material', sorted(requested), source=block)
        materials = {m['m_Name']: m for m in (json.loads(p.read_bytes()) for p in folder.glob('*.json'))}
        game.resolve_materials(materials)
        bindings = []
        texture_refs = defaultdict(set)
        for index, name in enumerate(names):
            if groups is not None and index not in groups:
                bindings.append({})
                continue
            env = materials[name]['m_SavedProperties']['m_TexEnvs']
            paths = {}
            if (name.casefold().startswith(('eff_','fx_')) and
                not env.get('_MainTex',{}).get('m_Texture',{}).get('m_PathID')):
                # The stock renderer has no effect graph. Leave these untextured
                # effect draws out of the preview and report each skipped name.
                spec.setdefault('missing_materials',[]).append(name)
                bindings.append({})
                continue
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
        if spec.get('missing_materials'):
            spec['preview_groups'] = [i for i,binding in enumerate(bindings) if binding]
            if not spec['preview_groups']:
                raise ValueError('Only effect draws were found for this rig.')
        textures = {}
        by_block = defaultdict(set)
        for key in texture_refs:
            if key in game.objects['Texture2D']:
                by_block[game.objects['Texture2D'][key][1]].add(key)
        for requested in by_block.values():
            textures.update(game.export('Texture2D', requested))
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
            (bundle / spec['rig']).write_text(json.dumps(nodes, separators=(',', ':')), encoding='utf-8')
            for path in textures.values():
                shutil.copyfile(path, bundle / 'textures' / path.name)
            for name, maps in zip(names, bindings, strict=True):
                spec['materials'].append(dict(name=name, maps={k: 'textures/' + textures[v].name for k,v in maps.items()}))
            manifest = bundle / 'manifest.json'
            manifest.write_text(json.dumps(spec, indent=2), encoding='utf-8')
            try:
                bundle.rename(output)
            except FileExistsError:
                # A second viewer may have finished the same content-keyed rig
                # while this process was exporting. Accept only an identical
                # completed publication. A later read checks every asset again.
                prior = output/'manifest.json'
                if not prior.is_file() or json.loads(prior.read_bytes()) != spec:
                    raise
            return output / 'manifest.json'
