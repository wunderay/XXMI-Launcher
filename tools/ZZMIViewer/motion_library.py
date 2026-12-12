"""Local game archive catalog and on-demand animation playback for the desktop viewer."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import RLock

from stock_cache import GameLibrary
from motion_preview import MotionPreview
from motion_rig import prepare_rig
import motion_curves


HERE = Path(__file__).resolve().parent
LAYERS = {'shipped':'StreamingAssets', 'patched':'Persistent'}
LOCK = RLock()


def _key(*inputs):
    return sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest()[:24]


def _block(data, layer, filename):
    if layer not in LAYERS or not isinstance(filename,str) or not re.fullmatch(r'\d+\.blk',filename):
        raise ValueError('Unsupported archive reference.')
    return data / LAYERS[layer] / 'Blocks' / filename


def _stamp(path):
    s = path.stat()
    return str(path),s.st_mtime_ns,s.st_size


class LocalReader(GameLibrary):
    def __init__(self, game, cache, reader, dotnet, index_dir):
        super().__init__(game, cache, reader, dotnet)
        self.index_dir = index_dir

    def run(self, path, output, options):
        output.mkdir(exist_ok=True,parents=True)
        env = dict(os.environ, DOTNET_CLI_HOME=str(self.work), DOTNET_NOLOGO='1',
                   DOTNET_CLI_TELEMETRY_OPTOUT='1', TMP=str(self.work), TEMP=str(self.work))
        cmd = [*self.command,str(path),str(output),'--game','ZZZ',*options]
        proc = subprocess.run(cmd,cwd=self.work,env=env,stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,encoding='utf-8',errors='replace',
                              timeout=180,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if proc.returncode:
            raise ValueError(f'Local asset reader failed on {path.name}: {proc.stdout[-400:]}')

    def resolve_materials(self, materials):
        # The compact local map only contains texture names, paths and archive IDs.
        # Hold references for this rig, never the complete stock object catalog.
        source = HERE/'motion_textures.tsv.gz'
        if not source.exists():
            if self.index_dir is None:
                raise FileNotFoundError('Missing motion_textures.tsv.gz and no stock index supplied.')
            self.index(self.index_dir)
            return
        ids, names = set(),set()
        for mat in materials.values():
            for env in mat['m_SavedProperties']['m_TexEnvs'].values():
                ref = env.get('m_Texture',{})
                if ref.get('m_PathID'):
                    ids.add(str(ref['m_PathID']))
                    if ref.get('Name'):
                        names.add(ref['Name'].casefold())
        with gzip.open(source,'rt',encoding='utf-8') as stream:
            for line in stream:
                pid,name,layer,filename = line.rstrip('\n').split('\t')
                key = name.casefold()
                if pid in ids or key in names:
                    self.objects['Texture2D'][key] = name,_block(self.data,layer,filename)
                    self.texture_ids[int(pid)] = key

    def material_sources(self, refs, archive):
        unresolved = {str(ref['m_PathID']) for ref in refs if not ref.get('Name')}
        if not unresolved:
            return {}
        source = HERE/'motion_materials.tsv.gz'
        if not source.is_file():
            raise FileNotFoundError('This rig needs motion_materials.tsv.gz to resolve unnamed materials.')
        found = {}
        with gzip.open(source,'rt',encoding='utf-8') as stream:
            for line in stream:
                pid,name,layer,filename = line.rstrip('\n').split('\t')
                if pid in unresolved:
                    found[pid] = name,_block(self.data,layer,filename)
        if unresolved-found.keys():
            raise ValueError('Missing source material IDs: '+', '.join(sorted(unresolved-found.keys())))
        return found


class MotionLibrary:
    """Search is local and read-only. First open extracts only the requested motion and rig."""
    def __init__(self,catalog_path,clips_dir,game_dir,cache_dir,reader,dotnet,index_dir=None):
        self.clips_dir = Path(clips_dir)
        self.game_dir = Path(game_dir)
        self.data = self.game_dir/'ZenlessZoneZero_Data'
        self.cache = Path(cache_dir).resolve()
        self.reader = Path(reader) if reader else None
        self.dotnet = Path(dotnet) if dotnet else None
        self.index = Path(index_dir) if index_dir else None
        # Search and previously prepared clips work without the local rig tables.
        primary = HERE/'rig_index.json'
        self.rigs = json.loads(primary.read_bytes()) if primary.is_file() else {}
        alt = HERE/'rig_alternates.json'
        self.alternates = json.loads(alt.read_bytes()) if alt.is_file() else {}
        variant = HERE/'rig_variants.json'
        self.variants = json.loads(variant.read_bytes()) if variant.is_file() else {}
        with gzip.open(catalog_path,'rt',encoding='utf-8') as handle:
            catalog = json.load(handle)
        if catalog.get('format') != 1 or catalog['clip_columns'] != ['name','source','path_id','container','offset','scope']:
            raise ValueError('Unrecognized offline animation catalog.')
        self.version = catalog['game_version']
        self.models = sorted(catalog['models'],key=str.casefold)
        self._rows = {}
        self._prepared = {}
        self._samples = {}
        self._reader = None
        for manifest in self.clips_dir.glob('*/manifest.json'):
            bundle = json.loads(manifest.read_bytes())
            clip = manifest.parent/bundle.get('clip','')
            if clip.parent != manifest.parent or not clip.is_file():
                continue
            with clip.open('rb') as fp:
                name = re.search(rb'(?m)^  m_Name: ([^\r\n]+)',fp.read(2048))
            if name:
                self._samples[name[1].decode('utf-8')] = manifest,clip
        counts = Counter((name,source) for rows in catalog['models'].values()
                         for name,source,*_ in rows)
        found = {}
        for model in self.models:
            for name,source,pid,container,offset,scope in catalog['models'][model]:
                layer,filename,_ = catalog['sources'][source]
                key = _key(model,name,layer,filename,pid,container,offset)
                if key in self._rows:
                    raise ValueError('Duplicate catalog record.')
                if source not in found:
                    found[source] = _block(self.data,layer,filename).is_file()
                status = 'available'
                if name in self._samples:
                    status = 'prepared'
                    self._prepared[model] = self._samples[name][0]
                elif not found[source]:
                    status = 'archive missing'
                elif model not in self.rigs:
                    status = 'rig missing'
                self._rows[key] = dict(id=key,model=model,name=name,scope=scope,layer=layer,
                                       block=filename,status=status,path_id=pid,
                                       container=container,offset=offset,
                                       needs_container=counts[name,source]>1)

    def search(self,model=None,query=''):
        model = model.casefold() if model else None
        words = query.casefold().split()
        return [row.copy() for row in self._rows.values()
                if (not model or row['model'].casefold() == model)
                and (not words or all(word in (row['model']+' '+row['scope']+' '+row['name']).casefold()
                                      for word in words))]

    def _local(self):
        if self._reader is None:
            if not self.reader or not self.reader.is_file() or (self.dotnet and not self.dotnet.is_file()):
                raise FileNotFoundError('The local AnimeStudio runtime is required for this clip.')
            self._reader = LocalReader(self.game_dir,self.cache,self.reader,self.dotnet,self.index)
        return self._reader

    def _motion(self, row):
        path = _block(self.data,row['layer'],row['block'])
        prepared = self._samples.get(row['name'])
        source = prepared[1] if prepared else path
        out = self.cache/'tracks'/(_key('motion1',row['id'],_stamp(source))+'.npz')
        if out.is_file():
            clip = motion_curves.load(out)
            if clip[0] != row['name']:
                raise ValueError('Cached animation does not match this selection.')
            return clip
        if prepared:
            clip = motion_curves.decode(source)
        else:
            game = self._local()
            with TemporaryDirectory(dir=self.cache) as temp:
                output = Path(temp)
                group = []
                if row['needs_container']:
                    # 9 objects have a duplicate name within their archive. Export
                    # by source CAB and match the bundle's actual preload record.
                    container = str(row['container'])+'.bundle'
                    if not re.fullmatch(r'[0-9a-fA-F]+\.bundle',container):
                        raise ValueError('Unrecognized source container.')
                    game.run(path,output,['--types','AnimationClip:Parse','AssetBundle:Both',
                            '--names','^'+re.escape(container)+'$', '--group_assets','BySource',
                            '--export_type','JSON','--logger_flags','Error'])
                    receipts = list(output.rglob(container+'.json'))
                    if len(receipts) != 1:
                        raise ValueError('Ambiguous source CAB for this animation.')
                    refs = json.loads(receipts[0].read_bytes())['m_PreloadTable']
                    if not any(ref['m_FileID']==0 and ref['Name']==row['name'] and
                               str(ref['m_PathID'])==str(row['path_id']) for ref in refs):
                        raise ValueError('Animation lookup disagrees with source path ID.')
                    target = receipts[0].parent
                    group = ['--group_assets','BySource']
                else:
                    target = output/'AnimationClip'
                game.run(path,output,['--types','AnimationClip:Both',*group,'--names',
                        '^'+re.escape(row['name'])+'$', '--export_type','Convert','--logger_flags','Error'])
                files = list(target.glob('*.anim'))
                if len(files) != 1:
                    raise ValueError(f'Expected one exact clip in {path.name}, found {len(files)}.')
                clip = motion_curves.decode(files[0])
        if clip[0] != row['name']:
            raise ValueError('Exported animation does not match this selection.')
        motion_curves.save(out,clip)
        return clip

    def _rig(self, model, prefix=None):
        # e.g. Remielle_Origin_Default intentionally shares Remielle_Origin's rig.
        # A distinct costume with its own palette should never borrow an unrelated
        # character's materials or hierarchy.
        key = prefix if prefix in self.variants else model
        if key in self._prepared:
            return self._prepared[key]
        candidates = self.variants.get(prefix) or [self.rigs[model], *self.alternates.get(model,[])]
        errors = []
        for candidate in candidates:
            try:
                path = _block(self.data,candidate['layer'],candidate['archive'])
                out = self.cache/'rigs'/_key('rig1',candidate,_stamp(path))
                manifest = out/'manifest.json'
                if not manifest.is_file():
                    prepare_rig(self._local(),path,candidate['mesh'],out,candidate.get('preview_groups'),
                                candidate.get('follow_path'),source_cab=candidate.get('source_cab'),
                                framing_exclude_bones=candidate.get('framing_exclude_bones'))
                self._prepared[key] = manifest
                return manifest
            except (ValueError,OSError,KeyError) as exc:
                errors.append(f"{candidate['archive']} {str(exc)[:140]}")
        raise ValueError('No usable local rig for '+model+'. '+' / '.join(errors[:3]))

    def open(self,id,renderer=None):
        with LOCK:
            row = self._rows[id]
            if row['status'] in ('archive missing','rig missing'):
                raise ValueError(row['status']+' for '+row['name']+' in '+row['block'])
            motion = self._motion(row)
            prefix = row['name'].partition('_Ani_')[0].casefold().removesuffix('_default')
            manifest = self._rig(row['model'],prefix)
            clip = MotionPreview(manifest,motion,renderer)
            clip.report.update(motion_id=id,model=row['model'],scope=row['scope'],layer=row['layer'],
                               block=row['block'],path_id=row['path_id'],version=self.version,
                               exact_rig_name=clip.report['mesh'].casefold()==prefix+'_lod3')
            row['status'] = 'loaded'
            return clip
