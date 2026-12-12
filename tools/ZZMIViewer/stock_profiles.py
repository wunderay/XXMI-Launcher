"""Discover installed character overrides using the original draw hashes."""
from pathlib import Path
from collections import defaultdict
import ast
import json
import re

def _parse_ini(path):
    return parse_ini(path.read_text(encoding='utf-8-sig', errors='replace'))

def parse_ini(text):
    result = {}
    key = None
    namespace = ''
    for raw in text.splitlines():
        line = raw.split(';', 1)[0].strip()
        if line.startswith('[') and line.endswith(']'):
            key = line[1:-1].casefold()
            result[key] = []
        elif line and key:
            result[key].append(line)
        elif line:
            setting, eq, text = line.partition('=')
            if eq and setting.strip().casefold() == 'namespace':
                namespace = text.strip().casefold()
    return namespace, result

def sections(path):
    return _parse_ini(path)[1]

def value(lines, key, default=''):
    prefix = key.casefold()
    for line in lines:
        k, eq, v = line.partition('=')
        if eq and k.strip().casefold() == prefix:
            return v.strip()
    return default

def tables(path):
    result = {}
    for p in sorted([*path.glob('*.json'), *path.glob('*/hash.json')]):
        group = json.loads(p.read_text(encoding='utf-8-sig'))
        name=p.parent.name if p.name=='hash.json' else p.stem
        result[name] = {str(v['ib']).lower(): v for v in group if v.get('ib')}
    return result

def norm(s):
    return re.sub('[^a-z0-9]', '', s.casefold())

def profiles(root, hashes, shared_textures=None):
    out = {}
    root = root.resolve()
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.lower().startswith('disabled'):
            continue
        groups = defaultdict(list)
        for p in sorted(folder.rglob('*.ini')):
            if any(x.lower().startswith('disabled') for x in p.relative_to(folder).parts):
                continue
            if not p.resolve().is_relative_to(root):
                continue
            namespace, ini = _parse_ini(p)
            if shared_textures is not None and namespace:
                for name, lines in ini.items():
                    if not name.startswith('resource') or len(lines) != 1:
                        continue
                    filename = value(lines, 'filename').strip('"').replace('\\', '/')
                    if Path(filename).suffix.lower() not in ('.png', '.dds', '.jpg', '.jpeg'):
                        continue
                    key = 'resource\\' + namespace + '\\' + name[len('resource'):]
                    asset = (p.parent / filename).resolve()
                    # Ambiguous names and out-of-root files cannot identify a static material.
                    if key in shared_textures or not asset.is_relative_to(root) or not asset.is_file():
                        shared_textures[key] = None
                    else:
                        shared_textures[key] = (asset, p)
            ibs = {value(ls, 'hash').lower() for k,ls in ini.items() if k.startswith('textureoverride') and
                   not any(v in k for v in ('afuniversal','afcomplex','lodcompat'))}
            scores = [(len(ibs & h.keys()), name) for name,h in hashes.items()]
            best = max((n for n,_ in scores), default=0)
            if best:
                options = [name for n,name in scores if n==best]
                key = min(options, key=lambda n:(not norm(folder.name).startswith(norm(n)),len(n),n))
                groups[key].append((p,ini))
            elif any(value(ls,'filename').lower().endswith('position.buf') for ls in ini.values()) and 'eldreda' in norm(folder.name):
                groups['Sunbringer'].append((p,ini))
        groups = {k:v for k,v in groups.items() if any(
            value(ls,'filename').lower().endswith(('.ib','.buf')) for _,ini in v for ls in ini.values())}
        for name, entries in groups.items():
            label = folder.name if len(groups)==1 else folder.name+' / '+name
            out[label] = (name,entries)
    return out

def safe_scalar(expr, variables):
    """Evaluate the scalar comparisons used by static outfit selectors."""
    expr = expr.casefold()
    expr = re.sub(r'\$[\w\\]+',lambda m:str(variables.get(m[0],0)),expr)
    expr = expr.replace('&&',' and ').replace('||',' or ')
    expr = re.sub('!(?!=)',' not ',expr).strip()
    try:
        node = ast.parse(expr, mode='eval').body
        return scalar_node(node)
    except (ValueError, SyntaxError, TypeError, ZeroDivisionError, RecursionError):
        return 0

def scalar_node(n):
    if isinstance(n, ast.Constant) and type(n.value) in (int,float,bool):
        return n.value
    if isinstance(n, ast.Name):
        return {'draw_type':1,'true':1,'false':0}.get(n.id,0)
    if isinstance(n,ast.UnaryOp):
        v=scalar_node(n.operand)
        if isinstance(n.op,ast.Not):return not v
        if isinstance(n.op,ast.USub):return -v
    if isinstance(n,ast.BoolOp):
        vals=(bool(scalar_node(v)) for v in n.values)
        return all(vals) if isinstance(n.op,ast.And) else any(vals)
    if isinstance(n,ast.Compare) and len(n.ops)==1:
        a,b=scalar_node(n.left),scalar_node(n.comparators[0])
        return {ast.Eq:a==b,ast.NotEq:a!=b,ast.Lt:a<b,ast.LtE:a<=b,ast.Gt:a>b,ast.GtE:a>=b}.get(type(n.ops[0]),False)
    if isinstance(n,ast.BinOp):
        a,b=scalar_node(n.left),scalar_node(n.right)
        if isinstance(n.op,ast.Add):return a+b
        if isinstance(n.op,ast.Sub):return a-b
        if isinstance(n.op,ast.Mult):return a*b
    raise ValueError('Unsupported dynamic expression')

def commands(ini, name, state, stack=()):
    if name in stack or len(stack)>18:
        return
    live = True
    conditions = []
    for raw in ini.get(name, []):
        line = re.sub(r'^else\s+if\s+', 'elif ', raw.casefold())
        if line.startswith('if '):
            test = live and bool(safe_scalar(line[3:],state['vars']))
            conditions.append((live,test)); live=test
        elif line.startswith('elif ') and conditions:
            parent,taken=conditions[-1]
            live=parent and not taken and bool(safe_scalar(line[5:],state['vars']))
            conditions[-1]=(parent,taken or live)
        elif line=='else' and conditions:
            parent,taken=conditions[-1]; live=parent and not taken
        elif line=='endif' and conditions:
            live=conditions.pop()[0]
        elif live and '=' in line:
            k,v=(s.strip() for s in line.split('=',1))
            if k=='run' and v in ini and v.startswith('commandlist'):
                yield from commands(ini,v,state,stack+(name,))
            elif k=='drawindexed':
                yield v,state.copy()
            elif k.startswith('$') and '\\' not in k:
                state['vars'][k]=safe_scalar(v,state['vars'])
            elif (k in ('ib','vb0','vb1','handling','this','ps-t3','ps-t4','ps-t5','ps-t6','x89')
                  or k.startswith('resource\\zzmi\\') or re.fullmatch('cs-t4[0-7]', k)):
                state[k]=v.removeprefix('ref ').strip()

def qualified_texture(name, shared_textures, dependencies):
    binding = shared_textures.get(name) if shared_textures else None
    if binding:
        asset, source = binding
        if dependencies is not None:
            dependencies.add(source)
        return asset

def initial_variables(ini, overrides=None):
    vrs={}
    for line in ini.get('constants',[]):
        m=re.match(r'global\s+(?:persist\s+)?(\$[\w]+)\s*=\s*(-?[\d.]+)',line,re.I)
        if m:vrs[m[1].casefold()]=float(m[2])
    vrs.update({'$active':1,'$mod_enabled':1,'$modenabled':1,'$object_detected':1})
    if overrides:
        vrs.update(overrides)
    return vrs

def mod_draws(root, path, ini, slots, diagnostics=None, *, shared_textures=None, dependencies=None, variables=None):
    import numpy as np
    src=path.relative_to(root).as_posix()
    files={}
    for k,ls in ini.items():
        if k.startswith('resource'):
            fn=value(ls,'filename').strip('"').replace('\\','/')
            if fn:
                candidate=(path.parent/fn).resolve()
                if candidate.is_relative_to(root) and candidate.is_file():
                    files[k]=candidate
    vrs=initial_variables(ini,variables)
    # Evelyn swaps the entire pre-skin vertex stream in her blend override.
    # Resolve the same branch as the runtime before resolving individual draws.
    joined = 'commandlistevlayerunderbody' in ini and 'textureoverride0evelyn3333blend' in ini
    active_position = None
    if joined and any(vrs.get('$ev_draw_' + key) for key in ('top','boots','waist','stocking','gloves')):
        vrs['$ev_fit_layout'] = (int(bool(vrs.get('$ev_draw_top'))) + 2*int(bool(vrs.get('$ev_draw_boots')))
                                 + 4*int(bool(vrs.get('$ev_draw_stocking') and vrs.get('$ev_draw_waist'))))
        choice = {'vars':vrs.copy()}
        list(commands(ini, 'textureoverride0evelyn3333blend', choice))
        active_position = choice.get('vb0')
        if active_position not in files:
            raise ValueError('The selected fitted outfit has no source vertex stream.')
    positions=[k for k,p in files.items() if value(ini[k],'stride')=='40' and 'position' in p.stem.casefold()
               and not k.startswith('resourceafresize')]
    texcoords=[k for k,p in files.items() if 'texcoord' in p.stem.casefold()]
    def stem(s):
        s=re.sub(r'(?:position|texcoord|component\d+|[abcde]?ib)(?=\.|\d*$)','',s)
        return s.removeprefix('resource').strip('_-.')
    def resolve(k,ib,keys,slot_field):
        suffix=ib.rsplit('.',1)[1] if '.' in ib else ''
        same=[key for key in keys if not suffix or key.endswith('.'+suffix)]
        candidates=same or keys
        if not candidates:return None
        matching=[x for x in candidates if stem(x) and stem(x)==stem(ib)]
        if matching:return matching[0]
        # Hash-linked position and UV overrides disambiguate numbered exporter names.
        for sec,ls in ini.items():
            if value(ls,'hash').casefold()==k.get(slot_field,'').casefold() and k.get(slot_field):
                for line in ls:
                    dest,_,rhs=line.partition('=')
                    rhs=rhs.strip().casefold()
                    if dest.strip().casefold() in ('vb0','vb1','cs-t1') and rhs in candidates:
                        return rhs
        def score(x):
            a=stem(x); b=ib.removeprefix('resource')
            length=0
            for u,w in zip(a,b):
                if u!=w:break
                length+=1
            return length
        best=max(candidates,key=score)
        return best if score(best)>1 or len(candidates)==1 else None
    replaced=set();draws=[];seen=set()
    def issue(level, code, section, detail, **context):
        if diagnostics is not None:
            diagnostics.append(dict(severity=level,code=code,source=src,section=section,detail=detail,**context))
    for name,lines in ini.items():
        h=value(lines,'hash').casefold()
        if not name.startswith('textureoverride') or h not in slots:continue
        slot=slots[h]
        starts=slot['object_indexes']
        first=value(lines,'match_first_index')
        if not first and value(lines,'handling').casefold()=='skip' and not any('drawindexed' in x.casefold() for x in lines):
            state = {'vars': vrs.copy()}
            list(commands(ini, name, state))
            if state.get('handling') == 'skip':
                replaced.update((slot['component_name'],i) for i in range(len(starts)))
        if not first and any(x.lower().startswith('ib =') for x in lines):
            first='0'
        if not first or not first.isdecimal() or int(first) not in starts:continue
        si=starts.index(int(first))
        slot_key=(slot['component_name'],si)
        state={'vars':vrs.copy()}
        calls=list(commands(ini,name,state))
        if not state.get('ib') and not calls and 'handling' not in state:continue
        if state.get('ib') in ('null','0') or state.get('handling')=='skip' or state.get('ib') in files or calls:
            replaced.add(slot_key)
        if not calls and state.get('ib') in files:
            calls=[('auto',state)]
        for cmd,st in calls:
            ib=st.get('ib',state.get('ib',''))
            if ib not in files:
                issue('review','unresolved_index_binding',name,'The static importer could not resolve the index binding for '+cmd+'.')
                continue
            pos=resolve(slot,ib,positions,'position_vb')
            uv=resolve(slot,ib,texcoords,'texcoord_vb')
            if active_position and name in ('textureoverride0evelyn3333a','textureoverride0evelyn3333b'):
                pos = active_position
                uv = st.get('vb1', 'resource0evelyn3333texcoord')
            if active_position and name == 'textureoverride0evelyn4444a':
                pos = 'resource0evelyn4444position'
                uv = st.get('vb1', 'resource0evelyn4444texcoord')
            if not pos:
                issue('review','unresolved_position_binding',name,'No matching position buffer for '+ib+'.')
                continue
            part=dict(source=src,position_resource=pos,index_resource=ib)
            if cmd!='auto':
                try:
                    count,start,base=map(int,map(str.strip,cmd.split(',')))
                except ValueError:
                    issue('review','dynamic_draw',name,'Could not evaluate drawindexed = '+cmd+'.')
                    continue
                if count==0:continue
                if count<0 or start<0 or start+count>files[ib].stat().st_size//(2 if '16' in value(ini[ib],'format') else 4):
                    issue('error','invalid_index_range',name,'DrawIndexed range '+cmd+' exceeds '+ib+'.',
                          index_file=files[ib].relative_to(root).as_posix(),index_width=2 if '16' in value(ini[ib],'format') else 4,
                          first_index=start,index_count=count)
                    continue
                part.update(index_count=count,first_index=start,base_vertex=base)
            if uv:
                stride=int(value(ini[uv],'stride','0'))
                if stride>=8 and files[uv].stat().st_size//stride==files[pos].stat().st_size//40:
                    fmt='R32G32_FLOAT' if stride in (24,28,32,36,48,52) else 'R16G16_FLOAT'
                    # 24-byte layouts exist with both encodings; choose by bounded finite UVs.
                    a=np.memmap(files[uv],mode='r',dtype='u1').reshape(-1,stride)[::max(1,files[uv].stat().st_size//stride//800),4:]
                    if stride==24:
                        x=a[:,:8].copy().view('<f4')
                        half=a[:,:4].copy().view('<f2').astype('f4')
                        if (not np.isfinite(x).all() or np.quantile(abs(x),.95)>5 or np.quantile(abs(x),.9)<.035
                                or (np.isfinite(half).all() and np.quantile(abs(half),.98)<=2
                                    and np.quantile(abs(x[:,0]),.95)<.035)):
                            fmt='R16G16_FLOAT'
                    part.update(uv_resource=uv,uv_format=fmt,uv_offset=4)
                    for field,role,reg in [('texture','diffuse','ps-t3'),('normal_map','normalmap','ps-t4'),('light_map','lightmap','ps-t5'),('material_map','materialmap','ps-t6')]:
                        res=st.get('resource\\zzmi\\'+role,st.get(reg,''))
                        texture = files.get(res) or qualified_texture(res, shared_textures, dependencies)
                        if texture is None:
                            texture = files.get(re.sub('ib(?=\\.|$)',role,ib))
                        if texture and texture.suffix.lower() in ('.dds','.png','.jpg','.jpeg'):
                            part[field]=texture.relative_to(root).as_posix()
            identity=tuple(part.items())
            if identity not in seen:
                seen.add(identity);draws.append((slot_key,part))
    return draws,replaced
