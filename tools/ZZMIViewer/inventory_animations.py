"""Inventory playable-authored AnimationClips in the selected ZZZ 3.4 installation."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from playable_roster import BASE_AGENTS


LAYERS = {'shipped': 'StreamingAssets', 'patched': 'Persistent'}
ACTORS = {internal.casefold(): external for external, internal in BASE_AGENTS.items()}
# These actor identifiers have corresponding independently named game meshes.
# SeedSr_Body lives under the avatar Seed model's SeparateMesh prefix.
FORMS = {'ariarobot': ('Aria', 'form:robot'), 'ellenoncampus': ('Ellen','variant:oncampus'),
         'seedsr': ('Seed','form:seedsr')}
ROOTS = sorted(ACTORS.keys() | FORMS.keys(), key=len, reverse=True)
AVATAR = re.compile(r'^avatar_(?:female|male)_size\d+_(.+?)_ani_(.+)$', re.I)
PROGRESS = re.compile(r'\[(\d+)/(\d+)\] (Processed|Removed) ([^,\r\n]+\.blk)',re.I)


def classify(name):
    match = AVATAR.match(name or '')
    if not match:
        return None
    identity = match[1].casefold()
    for root in ROOTS:
        if identity != root and not identity.startswith(root + '_'):
            continue
        suffix = identity[len(root):].lstrip('_')
        if root in FORMS:
            key, form = FORMS[root]
            return key, form + ('_' + suffix if suffix else '')
        if not suffix:
            return ACTORS[root], 'base'
        if 'npc' in suffix.split('_'):
            return ACTORS[root], 'npc:' + suffix
        return ACTORS[root], 'variant:' + suffix
    return None, match[1]


def archive_records(path):
    """Stream the reader's indented JSON asset map one object at a time."""
    row = None
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            if line.startswith('    {'):
                row = [line]
            elif row is not None:
                row.append(line)
                if line.startswith('    }'):
                    yield json.loads(''.join(row).strip().rstrip(','))
                    row = None
    if row is not None:
        raise ValueError(f'Incomplete map: {path.name}')


def block_snapshot(folder):
    files=sorted(p for p in folder.rglob('*.blk') if p.is_file())
    if not files:
        raise ValueError(f'No game blocks in {folder}')
    digest=hashlib.sha256()
    newest=0
    for path in files:
        stat=path.stat()
        digest.update(f'{path.relative_to(folder).as_posix()}:{stat.st_size}:{stat.st_mtime_ns}\n'.encode())
        newest=max(newest,stat.st_mtime_ns)
    return files,digest.hexdigest(),newest


def verified_scan(log, folder):
    files,fingerprint,newest=block_snapshot(folder)
    names = Counter(p.name.casefold() for p in files)
    progress, totals, completed, errors = {}, set(), None, []
    with log.open(encoding='utf-8-sig', errors='replace') as stream:
        for line in stream:
            item = PROGRESS.search(line)
            if item:
                index, total = int(item[1]), int(item[2])
                if index in progress:
                    raise ValueError(f'Duplicate block progress at {index}')
                progress[index] = (item[3].casefold(),item[4].casefold())
                totals.add(total)
            found = re.search(r'Finished (?:buidling|building) AssetMap with (\d+) assets',line,re.I)
            if found:
                completed = int(found[1])
            if re.search(r'\[(?:Error|Fatal)\]', line, re.I):
                errors.append(line.strip()[:250])
    if (completed is None or errors or totals != {len(files)} or
            set(progress) != set(range(1,len(files)+1)) or Counter(v[1] for v in progress.values()) != names):
        raise ValueError(f'Unverified archive scan in {log}: {len(progress)}/{len(files)} blocks, {len(errors)} errors')
    if newest>log.stat().st_mtime_ns:
        raise ValueError(f'Game archives changed after the recorded {log.name} scan.')
    return {'scanned_blocks':len(files), 'reader_processed_blocks':sum(v[0]=='processed' for v in progress.values()),
            'indexed_records':completed,'block_snapshot_sha256':fingerprint}


def block_ref(source, layer):
    # Source can be an opaque reader identifier rather than a physical path.
    suffix = re.search(r'(?:^|/)' + LAYERS[layer] + r'/Blocks/(.+)$',source.replace('\\','/'),re.I)
    if suffix:
        path=PurePosixPath(suffix[1])
        if not path.is_absolute() and '..' not in path.parts and path.suffix.casefold()=='.blk':
            return path.as_posix()
    if source.casefold().endswith('.blk'):
        raise ValueError(f'Archive map contains a physical block outside its {layer} layer.')
    return None


def verified_block_links(proofs, game):
    links={}
    for layer,sources in proofs.items():
        folder=(game/'ZenlessZoneZero_Data'/LAYERS[layer]/'Blocks').resolve()
        for original,receipt in sources.items():
            block=(folder/receipt['block']).resolve()
            if not block.is_relative_to(folder) or block.suffix.casefold()!='.blk':
                raise ValueError('Unsafe block reference in animation source proof.')
            with block.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=receipt['block_sha256']:
                    raise ValueError(f'Archive changed since animation source verification: {block.name}')
            for name,path_id,container,offset in receipt['verified_records']:
                links[(layer,original,name,str(path_id),str(container),offset)]=block.relative_to(folder).as_posix()
    return links


def inventory(maps, scopes, version, *, source_links=None):
    sources, source_keys, models = [], {}, defaultdict(list)
    unmatched=Counter()
    layers={layer:dict(scope) for layer,scope in scopes.items()}
    ownership = {key: Counter() for key in BASE_AGENTS}
    for layer, asset_map in maps.items():
        counts=Counter()
        physical_sources=set()
        for row in archive_records(asset_map):
            counts['indexed_records']+=1
            if row['Type'] != 'AnimationClip':
                continue
            counts['animation_clip_records']+=1
            block=block_ref(row.get('Source',''),layer)
            if block is None and source_links:
                proof=(layer,row.get('Source',''),row['Name'],str(row['PathID']),str(row.get('Container','')),row.get('Offset',0))
                block=source_links.get(proof)
                if block is not None:counts['clip_records_with_verified_block_override']+=1
            if block is not None:physical_sources.add(block)
            name=row['Name']
            owner=classify(name)
            if not owner:
                counts['other_names']+=1
                continue
            key,scope=owner
            if key is None:
                counts['unknown_actor_records']+=1
                unmatched[scope]+=1
                continue
            source=(layer,block, row['Source'] if block is None and re.fullmatch(r'[\w ()-]{1,120}',row['Source']) else None)
            if source not in source_keys:
                source_keys[source]=len(sources)
                sources.append(source)
            models[key].append([name,source_keys[source],str(row['PathID']),str(row.get('Container','')),row.get('Offset',0),scope])
            ownership[key][scope.split(':',1)[0]]+=1
            counts['roster_records']+=1
            if block is None:
                counts['roster_records_without_block_path']+=1
        if counts['indexed_records']!=scopes[layer]['indexed_records']:
            raise ValueError(f'{layer} index does not match its scan receipt.')
        if counts['indexed_records'] and not counts['animation_clip_records']:
            raise ValueError(f'{layer} map contains no AnimationClip records. Rebuild using AnimationClip:Both.')
        with asset_map.open('rb') as stream:
            map_sha256=hashlib.file_digest(stream,'sha256').hexdigest()
        layers[layer]={**scopes[layer],**counts,'physical_blocks_with_clip_records':len(physical_sources),'asset_map_sha256':map_sha256}
    for clips in models.values():
        clips.sort(key=lambda row:(row[0].casefold(), 0 if sources[row[1]][0]=='patched' else 1,row[2],row[4]))
    profiles={}
    for key,actor in sorted(BASE_AGENTS.items()):
        rows=models.get(key,[])
        base=[r for r in rows if r[5]=='base']
        profiles[key]={'archive_actor':actor,**ownership[key],
                       'distinct_clip_names':len({r[0] for r in rows}),
                       'distinct_base_names':len({r[0] for r in base})}
        anchored=[r for r in base if sources[r[1]][1]]
        if anchored:
            sample=min(anchored,key=lambda r:(not r[0].casefold().endswith('maincity_run_loop'),
                                               not r[0].casefold().endswith('maincity_idle01_loop')))
            layer,block,_=sources[sample[1]]
            profiles[key]['example']={'name':sample[0],'layer':layer,'block':block,'path_id':sample[2]}
    summary={
        'game_version':version,'layers':layers,'roster_models':len(BASE_AGENTS),
        'models_with_base_clips':sum(c['base']>0 for c in ownership.values()),
        'unresolved_base_models':[k for k,c in ownership.items() if not c['base']],
        'models_without_resolved_base_block':[k for k,p in profiles.items() if 'example' not in p],
        'models':profiles,
        'unmatched_avatar_identifiers':dict(unmatched.most_common()),
        'interpretation':'Counts are typed source records, including distinct shipped and patch occurrences. '
                         'Base requires an exact avatar identifier; tagged forms, costumes, and NPC records are separate. '
                         'A named track alone does not establish skeleton compatibility, animation playback, or a rendered pose.',
    }
    entries={'format':1,'game_version':version,'source_columns':['layer','block_relative_to_layer','opaque_source'],
             'sources':sources,'clip_columns':['name','source','path_id','container','offset','scope'],'models':models}
    return summary, entries


def write_outputs(output, summary, entries):
    output.mkdir(parents=True,exist_ok=True)
    target=output/'animation-clips.json.gz'
    tmp=target.with_suffix('.tmp')
    with tmp.open('wb') as stream:
        with gzip.GzipFile(filename='',mode='wb',fileobj=stream,mtime=0) as compressed:
            compressed.write(json.dumps(entries,separators=(',',':')).encode())
    tmp.replace(target)
    summary['clip_index']=target.name
    summary['clip_index_sha256']=hashlib.sha256(target.read_bytes()).hexdigest()
    target=output/'animation-roster.json'
    tmp=target.with_suffix('.tmp')
    tmp.write_text(json.dumps(summary,indent=2),encoding='utf-8')
    tmp.replace(target)


def find_clips(index, model, contains='', *, all_scopes=False, limit=12):
    """Locate an authored clip and return its exact archive and object identifiers."""
    key=next((name for name in BASE_AGENTS if name.casefold()==model.casefold()),None)
    if key is None:
        raise ValueError(f'Unknown roster model: {model}')
    if limit<1:
        raise ValueError('The result limit must be positive.')
    with gzip.open(index,'rt',encoding='utf-8') as stream:
        payload=json.load(stream)
    if payload.get('format')!=1:
        raise ValueError('Unsupported animation index format.')
    out=[]
    for name,source,path_id,container,offset,scope in payload['models'].get(key,()):
        if contains.casefold() not in name.casefold() or (scope!='base' and not all_scopes):
            continue
        layer,block,opaque=payload['sources'][source]
        out.append(dict(name=name,scope=scope,layer=layer,block=block,opaque_source=opaque,
                        path_id=path_id,container=container,offset=offset))
        if len(out)==limit:
            break
    return out


def main():
    if sys.argv[1:2]==['lookup']:
        parser=argparse.ArgumentParser(prog='inventory_animations.py lookup',description=find_clips.__doc__)
        parser.add_argument('index',type=Path,help='Path to animation-clips.json.gz')
        parser.add_argument('model',help='Prepared roster model name')
        parser.add_argument('contains',nargs='?',default='',help='Case-insensitive clip-name fragment')
        parser.add_argument('--all-scopes',action='store_true',help='Include costumes, alternate forms and NPC tracks')
        parser.add_argument('--limit',type=int,default=12)
        args=parser.parse_args(sys.argv[2:])
        try:
            rows=find_clips(args.index,args.model,args.contains,all_scopes=args.all_scopes,limit=args.limit)
        except ValueError as error:
            parser.error(str(error))
        print(json.dumps(rows,indent=2))
        return
    parser=argparse.ArgumentParser(description=__doc__,epilog='Search a completed index with: '
                                   'inventory_animations.py lookup animation-clips.json.gz Trigger MainCity_Run_Loop')
    for name in ('game-dir','work-dir','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--reader',type=Path,help='AnimeStudio CLI executable or DLL')
    parser.add_argument('--dotnet',type=Path,help='dotnet executable for a CLI DLL')
    parser.add_argument('--reuse-maps',action='store_true',help='Use asset maps and complete scan logs from the selected work directory')
    parser.add_argument('--source-proofs',type=Path,help='Optional independently indexed records for opaque source labels')
    args=parser.parse_args()
    game=args.game_dir.resolve()
    version=re.search(r'(?m)^game_version=(\S+)',(game/'config.ini').read_text(errors='replace'))
    if not version or not re.fullmatch(r'3\.4\.\d+',version[1]):
        parser.error('This roster map requires a 3.4 game installation.')
    if not args.reuse_maps and not args.reader:
        parser.error('Provide --reader or --reuse-maps.')
    work=args.work_dir.resolve()
    work.mkdir(parents=True,exist_ok=True)
    scopes,maps={},{}
    for layer,area in LAYERS.items():
        folder=game/'ZenlessZoneZero_Data'/area/'Blocks'
        if layer=='patched' and not any(folder.rglob('*.blk')):
            scopes[layer]={'scanned_blocks':0,'reader_processed_blocks':0,'indexed_records':0,'animation_clip_records':0}
            continue
        log=work/(layer+'.log')
        asset_map=work/(layer+'.json')
        layer_receipt=work/(layer+'-snapshot.json')
        if not args.reuse_maps:
            _,previous,_=block_snapshot(folder)
            command=([str(args.dotnet.resolve())] if args.dotnet else [])+[str(args.reader.resolve())]
            with TemporaryDirectory(dir=work) as temp:
                stage=Path(temp)
                with (stage/log.name).open('w',encoding='utf-8') as stream:
                    subprocess.run([*command,str(folder),str(stage),'--game','ZZZ','--types','AnimationClip:Both',
                                    '--map_op','AssetMap','--map_type','JSON','--map_name',layer,
                                    '--logger_flags','Info','Error'],cwd=stage,stdout=stream,stderr=subprocess.STDOUT,check=True)
                scopes[layer]=verified_scan(stage/log.name,folder)
                if previous!=scopes[layer]['block_snapshot_sha256']:
                    raise ValueError(f'The {layer} blocks changed while the reader was running.')
                (stage/asset_map.name).replace(asset_map)
                (stage/log.name).replace(log)
        else:
            scopes[layer]=verified_scan(log,folder)
            if layer_receipt.exists():
                previous=json.loads(layer_receipt.read_bytes())['block_snapshot_sha256']
                if previous!=scopes[layer]['block_snapshot_sha256']:
                    raise ValueError(f'The {layer} blocks changed. Rebuild the animation maps.')
        layer_receipt.write_text(json.dumps(scopes[layer],indent=2),encoding='utf-8')
        maps[layer]=asset_map
    links=verified_block_links(json.loads(args.source_proofs.read_bytes()),game) if args.source_proofs else {}
    summary,entries=inventory(maps,scopes,version[1],source_links=links)
    write_outputs(args.output,summary,entries)
    print(json.dumps({key:summary[key] for key in ('layers','models_with_base_clips','unresolved_base_models')}))


if __name__=='__main__':
    main()
