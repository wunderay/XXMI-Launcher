"""Index local ZZZ archives and convert their static draw buffers for the viewer."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import re
import subprocess

import numpy as np

def records(path):
    """AnimeStudio JSON asset maps are large; hold just the current object."""
    current=[]
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            if line.startswith('    {'):
                current=[line]
            elif current:
                current.append(line)
                if line.startswith('    }'):
                    text=''.join(current).strip().rstrip(',')
                    current=[]
                    if '"Type": "AssetBundle"' not in text:
                        yield json.loads(text)

class GameLibrary:
    def __init__(self, game, work, reader, dotnet=None):
        self.game=game.resolve()
        self.data=self.game/'ZenlessZoneZero_Data'
        if not self.data.is_dir():raise ValueError('Select the ZZZ game installation containing ZenlessZoneZero_Data.')
        self.work=work.resolve()
        self.work.mkdir(exist_ok=True,parents=True)
        self.command=([str(dotnet.resolve())] if dotnet else [])+[str(reader.resolve())]
        self.objects=defaultdict(dict)
        self.texture_ids={}
        self.duplicates=defaultdict(list)

    def run(self, path, output, options):
        output.mkdir(exist_ok=True,parents=True)
        proc=subprocess.run([*self.command,str(path),str(output),'--game','ZZZ',*options],cwd=self.work,
                            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding='utf-8',errors='replace')
        if proc.returncode:
            raise ValueError('Asset reader failed for '+path.name+': '+proc.stdout[-600:])

    def index(self, paths=None):
        for layer,area in [('shipped','StreamingAssets'),('patched','Persistent')]:
            source=self.data/area/'Blocks'
            if not source.is_dir():continue
            if paths:
                target=paths/(layer+'.json')
            else:
                fingerprint=hashlib.sha256()
                for f in sorted(source.rglob('*.blk')):
                    st=f.stat()
                    fingerprint.update(f'{f.relative_to(source)}:{st.st_size}:{st.st_mtime_ns};'.encode())
                folder=self.work/'index'/fingerprint.hexdigest()[:18]
                target=folder/(layer+'.json')
                if not target.exists():
                    self.run(source,folder,['--map_op','AssetMap','--map_type','JSON','--map_name',layer,
                                            '--types','Mesh','Texture2D','Material','--logger_flags','Error'])
            for obj in records(target):
                kind=obj['Type']; name=obj['Name']
                if kind not in ('Mesh','Texture2D','Material') or not name:continue
                # Rebase index entries against the selected installation if the game moved.
                match=re.search(r'(?:^|/)(StreamingAssets|Persistent)/Blocks/(.+)$',obj['Source'].replace('\\','/'),re.I)
                if not match:continue
                path=source/match[2]
                if not path.is_relative_to(source) or '..' in Path(match[2]).parts:continue
                key=name.casefold()
                if key in self.objects[kind]:
                    self.duplicates[(kind,key)].append(self.objects[kind][key])
                self.objects[kind][key]=(name,path)
                if kind=='Texture2D':
                    self.texture_ids[obj['PathID']]=key
    def export(self, kind, names):
        grouped=defaultdict(list);found={}
        ext={'Mesh':'.obj','Material':'.json','Texture2D':'.png'}[kind]
        for key in sorted({n.casefold() for n in names}):
            if key not in self.objects[kind]:continue
            name,path=self.objects[kind][key]
            if not re.fullmatch(r'[\w .()-]+',name):continue
            stamp=path.stat()
            relative=path.relative_to(self.game).as_posix()
            stampkey=hashlib.sha256(f'{relative}:{stamp.st_size}:{stamp.st_mtime_ns}'.encode()).hexdigest()[:20]
            where=self.work/'exports'/stampkey
            target=where/kind/(name+ext)
            found[key]=target
            if not target.is_file():grouped[(path,where)].append(name)
        def batch(item):
            (path,where),names=item
            for start in range(0,len(names),40):
                selection='^(?:'+'|'.join(re.escape(n) for n in names[start:start+40])+')$'
                self.run(path,where,['--types',kind,'--names',selection,'--export_type',
                                     'JSON' if kind=='Material' else 'Convert','--logger_flags','Error'])
        with ThreadPoolExecutor(max_workers=3) as pool:
            for _ in pool.map(batch,grouped.items()):pass
        return {k:p for k,p in found.items() if p.is_file()}

FMT='''stride: 32
topology: trianglelist
format: DXGI_FORMAT_R32_UINT
element[0]:
  SemanticName: POSITION
  Format: R32G32B32_FLOAT
  AlignedByteOffset: 0
element[1]:
  SemanticName: NORMAL
  Format: R32G32B32_FLOAT
  AlignedByteOffset: 12
element[2]:
  SemanticName: TEXCOORD
  Format: R32G32_FLOAT
  AlignedByteOffset: 24
'''

def pack_obj(path, out, key, *, submesh=None, y_up=False):
    vertex=[];uv=[];normals=[];faces=[];group_starts=[]
    # The reader emits shared indices for position, normal and UV, and preserves submesh order.
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            if line.startswith('v '):vertex.append([float(v) for v in line.split()[1:4]])
            elif line.startswith('vn '):normals.append([float(v) for v in line.split()[1:4]])
            elif line.startswith('vt '):uv.append([float(v) for v in line.split()[1:3]])
            elif line.startswith('g '):
                if not group_starts or group_starts[-1]!=len(faces):group_starts.append(len(faces))
            elif line.startswith('f '):
                ids=[int(x.split('/',1)[0])-1 for x in line.split()[1:]]
                if len(ids)!=3:raise ValueError('Expected exported triangle list.')
                faces.extend(ids)
    if not faces or len(uv)!=len(vertex):raise ValueError('Empty mesh or missing texture coordinates: '+key)
    vertices=np.array(vertex,dtype='<f4');tex=np.array(uv,dtype='<f4');indices=np.array(faces,dtype='<i4')
    if indices.min()<0 or indices.max()>=len(vertices):raise ValueError('Invalid exported mesh indices.')
    normal=np.array(normals,dtype='<f4') if len(normals)==len(vertex) else np.zeros_like(vertices)
    # Reproduce the original vertex stream. Stock and replacement maps share its UVs.
    vertices[:,0]*=-1;normal[:,0]*=-1
    if y_up:
        for vectors in (vertices,normal):
            vectors[:,[1,2]]=vectors[:,[2,1]]
            vectors[:,1]*=-1
    if submesh is not None:
        stops=group_starts[1:]+[len(indices)]
        indices=indices[group_starts[submesh]:stops[submesh]]
        group_starts=[0]
    indices=indices.reshape(-1,3)[:,::-1].astype('<u4').ravel()
    out.mkdir(parents=True,exist_ok=True)
    target=out/(key+'.fmt')
    target.write_text(FMT,encoding='ascii')
    np.column_stack((vertices,normal,tex)).astype('<f4').tofile(target.with_suffix('.vb'))
    indices.tofile(target.with_suffix('.ib'))
    return [(start,end-start) for start,end in zip(group_starts,group_starts[1:]+[len(indices)]) if end>start]

