"""Prepare a relocatable stock draw library from a local game and mod installation."""
import argparse
from collections import defaultdict
from pathlib import Path
import hashlib
import json
import re
from PIL import Image
import numpy as np

from stock_cache import GameLibrary, pack_obj
from stock_profiles import mod_draws, profiles, qualified_texture, tables, norm, value

# Localized character labels in component tables differ from the game's resource IDs.
ACTORS={'soldier0':'SilverAnby','soldier11':'Longinus','grace':'Lisa','nicole':'Nostradamus',
        'miyabi':'Unagi','jane':'JaneDoe','orphie':'Brujas','dialyn':'Azural','yeshunguang':'Zhenzhen',
        'belle':'Belle','sunbringer':'Sunbringer'}
VARIANTS={'BelleBrilliance':('Belle','Stars'),'BelleSunlight':('Belle','Suibianguan'),
          'BelleSummer':('Belle','Swimwear'),'RemielleMoonlight':('Remielle','PasSeul'),
          'YixuanTrailsOfInk':('YiXuan','TrailsOfInk')}
# The combined Nicole LOD contains six material groups. Group 3 is the face.
COMBINED_FACES={'Avatar_Female_Size02_Nostradamus_LOD3':3}

def signature(name):
    s=name.casefold()
    for token in ('eyebrows','eyebrow','brow','eye','face','head','hair','body','upperbody','lowerbody','cape','coat','cloak','arm','leg','torso','weapon','mask','wing','tail','ribbon','earring','hat','bow','tie'):
        if token in s:
            return {'brow':'eyebrow','eyebrows':'eyebrow','head':'face','upperbody':'body','lowerbody':'leg',
                    'torso':'body','cloak':'cape','coat':'cape'}.get(token,token)
    return norm(s)

def actor_for(key):
    base,variant=VARIANTS.get(key,(key,''))
    return ACTORS.get(norm(base),base),variant

def select_meshes(game, actor, variant, overrides):
    config=overrides.get(actor+('/'+variant if variant else ''),{})
    if 'meshes' in config:return config['meshes']
    # Use the fully qualified player model. NPC and effect meshes can have the same short name.
    wanted=config.get('model',actor+('_'+variant if variant else '')).casefold()
    matches=[]
    for key,(name,_) in game.objects['Mesh'].items():
        m=re.match(r'^separatemesh_(.+?)_model_(.+)$',key)
        if not m or not (m[1].endswith('_'+wanted) or m[1]==wanted):continue
        part=m[2]
        if not part.startswith(actor.casefold()+'_'):continue
        if re.search('lod|shadow|weapon|collision|_eff(?:ect)?(?:_|$)|_fx(?:_|$)',part):continue
        matches.append(name)
    if matches and not variant:return sorted(matches)
    # Skins can reuse the base face, eyebrows and hair; some builds store these
    # under a short mesh name instead of the qualified SeparateMesh name.
    stem=actor.casefold()+'_'
    core=r'(?:face|eyes?|eyebrows?|hair|body|legs?|arms?)(?:_?[0-9]+)?'
    for key,(name,_) in game.objects['Mesh'].items():
        if not key.startswith(stem):continue
        part=key[len(stem):]
        if variant and part.startswith(variant.casefold()+'_'):
            part=part[len(variant)+1:]
        elif variant and not re.fullmatch('face|eyes?|eyebrows?|hair(?:_?[12])?',part):
            continue
        if re.fullmatch(core,part) and not re.search(r'(?:face|hair|eyebrow)00[12]$',part):
            matches.append(name)
        elif not variant and actor.casefold()=='remielle' and part.startswith('origin_body_'):
            matches.append(name)
    if not matches:
        matches=[n for n in COMBINED_FACES if n.casefold().endswith('_'+wanted+'_lod3') and n.casefold() in game.objects['Mesh']]
    return sorted(set(matches))

def choose_slot(label, spans, slots):
    starts=[s for s,_ in spans]
    choices=list(slots.values())
    exact=[s for s in choices if s.get('object_index_counts')==[c for _,c in spans]]
    if len(exact)==1:return exact[0]['component_name']
    same=[s for s in choices if s['object_indexes']==starts]
    if len(same)==1 and len(starts)>1:return same[0]['component_name']
    suffix=norm(label)
    def grade(slot):
        token=norm(slot['component_name'])
        return (3 if token==suffix else 2 if token and (suffix.endswith(token) or suffix.startswith(token)) else
                1 if signature(token)==signature(suffix) else 0, int(slot in same),len(token))
    if not choices:return label
    best=max(choices,key=grade)
    if (best.get('object_index_counts') and re.fullmatch(r'body_?\d+',label,re.I)
            and norm(best['component_name'])=='body' and norm(label) not in ('body1','body01')
            and best.get('object_index_counts')!=[c for _,c in spans]):
        return label
    return best['component_name'] if grade(best)[0] else label

def choose_texture(actor,variant,label,role,game):
    token=label.casefold()
    key=signature(token)
    names=[token]
    if key in ('face','eye','eyebrow'):names+=['face']
    if key in ('cape','leg','arm','coat','torso','wing','tail'):names+=['body']
    if key=='hair':names+=['hair']
    root=actor.casefold()
    prefixes=([root+'_'+variant.casefold()] if variant else [])+[root]
    for prefix in prefixes:
        for n in dict.fromkeys(names):
            for end in [role,'map1_'+role,'map_'+role,'1_'+role]:
                k=prefix+'_'+n+'_'+end
                if k in game.objects['Texture2D']:return k
    return None

def material_for(actor,variant,label,game):
    prefixes=[actor+'_'+variant,actor] if variant else [actor]
    role=signature(label)
    labels=[label,label.rstrip('0123456789_')]
    if role in ('face','eye','eyebrow'):labels+=['Eyebrows' if role=='eyebrow' else role,'Face']
    elif role in ('hair','body'):labels+=[role]
    for prefix in prefixes:
        for suffix in dict.fromkeys(labels):
            for end in ('','_1','_01'):
                key=('mat_'+prefix+'_'+suffix+end).casefold()
                if key in game.objects['Material']:return key
    return None

def slot_overrides(entries, slots, root, *, shared_textures=None, dependencies=None):
    result={}
    lookup=defaultdict(list)
    for c in slots.values():
        for i,group in enumerate(c.get('texture_hashes',[])):
            for tex in group:
                if len(tex)>=3:lookup[str(tex[2]).lower()].append((c['component_name'],i,tex[0].lower()))
    for path,ini in entries:
        for k,ls in ini.items():
            h=value(ls,'hash').casefold()
            if not k.startswith('textureoverride'):continue
            bindings=[(slot,value(ls,'this')) for slot in lookup.get(h,())]
            if h in slots:
                c=slots[h];first=value(ls,'match_first_index')
                if first.isdecimal() and int(first) in c['object_indexes']:
                    i=c['object_indexes'].index(int(first))
                    for role in ('diffuse','normalmap','lightmap','materialmap'):
                        bindings.append(((c['component_name'],i,role),value(ls,'resource\\zzmi\\'+role)))
            for slot,binding in bindings:
                res=binding.casefold().removeprefix('ref ').strip()
                filename=value(ini.get(res,[]),'filename').strip('"')
                f = ((path.parent/filename.replace('\\','/')).resolve() if filename else
                     qualified_texture(res, shared_textures, dependencies))
                if f and f.is_relative_to(root) and f.is_file() and f.suffix.lower() in ('.png','.dds','.jpg','.jpeg'):
                    result[slot]=f.relative_to(root).as_posix()
    return result

def extra_slots(name,entries):
    slots={}
    for path,ini in entries:
        for key,ls in ini.items():
            h=value(ls,'hash')
            if not key.startswith('textureoverride') or not value(ls,'match_first_index') or not value(ls,'ib'):continue
            part=value(ls,'ib').lower().removeprefix('resource').removesuffix('ib')
            label=re.sub(r'[a-d]$','',part).replace('eldreda','')
            if label:
                slots[h]={'component_name':label.title(),'object_indexes':[0]}
                count=value(ls,'match_index_count')
                if count.isdecimal():slots[h]['object_index_counts']=[int(count)]
    return slots

def compile_library(game, mods, component_dir, out, overrides):
    shared_textures = {}
    hs=tables(component_dir);groups=profiles(mods,hs,shared_textures)
    plans={}; mesh_names=set()
    for name,(key,entries) in groups.items():
        if key not in plans:
            actor,variant=actor_for(key)
            picked=select_meshes(game,actor,variant,overrides)
            plans[key]=(actor,variant,picked)
            mesh_names.update(picked)
    missing=[k for k,(_,_,names) in plans.items() if not names]
    if missing:print('No matching archive model:',', '.join(missing),flush=True)
    print('Exporting',len(mesh_names),'archive meshes for',len(groups),'profiles',flush=True)
    exported=game.export('Mesh',mesh_names)
    assets={};textures=set();out.mkdir(exist_ok=True,parents=True)
    material_names=set()
    for key,(actor,variant,mesh_names) in plans.items():
        parts=[]
        slots=hs.get(key) or next((extra_slots(key,e) for model,e in groups.values() if model==key),{})
        for name in mesh_names:
            obj=exported.get(name.casefold())
            if obj is None:continue
            stem=name.split('_Model_')[-1]
            label=re.sub('^'+re.escape(actor)+r'(?:_'+re.escape(variant)+r')?_', '',stem,flags=re.I) if variant else re.sub('^'+re.escape(actor)+'_', '',stem,flags=re.I)
            if label==stem and '_' in stem: label=stem.split('_',1)[1]
            if name in COMBINED_FACES:label='Face'
            fingerprint=hashlib.sha256(obj.read_bytes()).hexdigest()[:16]
            dest=out/'meshes'/fingerprint
            try:spans=pack_obj(obj,dest,'mesh',submesh=COMBINED_FACES.get(name),y_up=name in COMBINED_FACES)
            except ValueError as e:print(name,e,flush=True);continue
            # Some short scene mesh names refer to translated cinematic duplicates.
            # A playable character's bind-pose vertices share a local origin.
            vertices=np.memmap(dest/'mesh.vb',mode='r',dtype='<f4').reshape(-1,8)[:,:3]
            if np.any(np.min(vertices,axis=0)>4) or np.any(np.max(vertices,axis=0)<-4):continue
            slot=choose_slot(label,spans,slots)
            tex={}
            for field,role in [('texture','d'),('normal_map','n'),('light_map','m'),('material_map','a')]:
                hit=choose_texture(actor,variant,label,role,game)
                if hit:tex[field]=hit
            material=material_for(actor,variant,label,game)
            if material:material_names.add(material)
            parts.append((slot,label,name,spans,'@stock/meshes/'+fingerprint+'/mesh.fmt',tex,material))
        assets[key]=parts
    materials=game.export('Material',material_names)
    for parts in assets.values():
        for _,_,_,_,_,tex,material in parts:
            if material in materials:
                env=json.loads(materials[material].read_text(encoding='utf-8-sig'))['m_SavedProperties']['m_TexEnvs']
                for field,prop in [('texture','_MainTex'),('normal_map','_LightTex'),('light_map','_OtherDataTex'),('material_map','_OtherDataTex2')]:
                    ptr=env.get(prop,{}).get('m_Texture',{})
                    candidate=(ptr.get('Name') or game.texture_ids.get(ptr.get('m_PathID'),'')).casefold()
                    if candidate in game.objects['Texture2D']:tex[field]=candidate
            textures.update(tex.values())
    print('Exporting',len(textures),'stock texture maps',flush=True)
    imgs=game.export('Texture2D',textures)
    paths={}
    for key,p in imgs.items():
        digest=hashlib.sha256(b'game-uv-v1'+p.read_bytes()).hexdigest()[:20]+'.png'; dest=out/'textures'/digest
        dest.parent.mkdir(exist_ok=True)
        if not dest.exists():
            with Image.open(p) as image:
                image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(dest,compress_level=2)
        paths[key]='@stock/textures/'+digest
    catalog={};audit={}
    for name,(key,entries) in groups.items():
        slots=hs.get(key) or extra_slots(key,entries)
        covered=set();draws=[];issues=[]
        dependencies = set()
        for p,ini in entries:
            d,c=mod_draws(mods,p,ini,slots,issues,shared_textures=shared_textures,dependencies=dependencies)
            draws.extend(d);covered.update(c)
        redirects=slot_overrides(entries,slots,mods,shared_textures=shared_textures,dependencies=dependencies)
        stock=[];materials={};retained=[];mesh_list=[]
        for slot,label,mesh,spans,source,tex,material in assets[key]:
            maps={k:paths[v] for k,v in tex.items() if v in paths}
            for i,(start,count) in enumerate(spans):
                mat=dict(maps)
                for field,role in [('texture','diffuse'),('normal_map','normalmap'),('light_map','lightmap'),('material_map','materialmap')]:
                    redirected=redirects.get((slot,i,role))
                    if redirected:mat[field]=redirected
                materials[(slot,i)]=mat
                if (slot,i) in covered:continue
                stock.append(dict(source=source,first_index=start,index_count=count,auto_maps=False,**mat))
                retained.append([slot,i,mesh])
            mesh_list.append([mesh,slot,len(spans),list(maps)])
        for slot,part in draws:
            if 'uv_resource' in part:
                for field,role in [('texture','diffuse'),('normal_map','normalmap'),('light_map','lightmap'),('material_map','materialmap')]:
                    if field not in part and (*slot,role) in redirects:part[field]=redirects[(*slot,role)]
            if 'uv_resource' in part and 'texture' not in part:
                stockmaps=materials.get(slot) or materials.get((slot[0],0),{})
                if 'texture' in stockmaps:part.update({k:v for k,v in stockmaps.items() if k not in part})
        sources = [p for p,_ in entries]
        sources.extend(sorted(dependencies.difference(sources)))
        catalog[name]=dict(sources=[p.relative_to(mods).as_posix() for p in sources],parts=[p for _,p in draws],
                           stock=stock,stock_model_found=bool(mesh_list),import_findings=issues,
                           source_hashes={p.relative_to(mods).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sources})
        audit[name]=dict(actor=plans[key][0],model=key,meshes=mesh_list,retained=retained,
                         replaced=sorted(covered),mod_draws=len(draws))
    config=(game.game/'config.ini').read_text(errors='replace')
    version=re.search(r'(?m)^game_version=(.+)',config)
    payload={'format':1,'game_version':version[1].strip() if version else 'unknown','profiles':catalog}
    for fn,v in [('library.json',payload),('inventory.json',audit)]:
        tmp=out/(fn+'.tmp');tmp.write_text(json.dumps(v,indent=2),encoding='utf-8');tmp.replace(out/fn)
    return catalog

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('game-dir','mods-dir','component-dir','cache-dir','work-dir','reader'):
        p.add_argument('--'+arg,required=True,type=Path)
    p.add_argument('--dotnet',type=Path)
    p.add_argument('--index-dir',type=Path,help='Reuse shipped.json and patched.json from the same installed build')
    p.add_argument('--model-map',type=Path,help='Optional game model/skin identifier overrides')
    a=p.parse_args()
    game=GameLibrary(a.game_dir,a.work_dir,a.reader,a.dotnet);game.index(a.index_dir)
    config=json.loads(a.model_map.read_text(encoding='utf8')) if a.model_map else {}
    compile_library(game,a.mods_dir.resolve(),a.component_dir,a.cache_dir,config)

if __name__=='__main__':main()

