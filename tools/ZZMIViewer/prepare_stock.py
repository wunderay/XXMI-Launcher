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
from stock_diffuse import diffuse_fallback, texture_reference
from playable_roster import BASE_AGENTS, MATERIAL_ALIASES, add_playable_sources, roster_coverage, stock_components, stock_material
from stock_profiles import commands, initial_variables, mod_draws, profiles, qualified_texture, tables, norm, value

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
    return BASE_AGENTS.get(base,ACTORS.get(norm(base),base)),variant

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

def slot_overrides(entries, slots, root, *, shared_textures=None, dependencies=None, variables=None):
    result={}
    lookup=defaultdict(list)
    for c in slots.values():
        for i,group in enumerate(c.get('texture_hashes',[])):
            for tex in group:
                if len(tex)>=3:lookup[str(tex[2]).lower()].append((c['component_name'],i,tex[0].lower()))
    for path,ini in entries:
        vrs=initial_variables(ini,variables.get(path)) if variables is not None else None
        for k,ls in ini.items():
            h=value(ls,'hash').casefold()
            if not k.startswith('textureoverride'):continue
            if h not in lookup and h not in slots:continue
            if vrs is not None:
                state={'vars':vrs.copy()}
                list(commands(ini,k,state))
            def binding(key):
                return state.get(key,'') if vrs is not None else value(ls,key)
            bindings=[(slot,binding('this')) for slot in lookup.get(h,())]
            if h in slots:
                c=slots[h];first=value(ls,'match_first_index')
                if first.isdecimal() and int(first) in c['object_indexes']:
                    i=c['object_indexes'].index(int(first))
                    for role in ('diffuse','normalmap','lightmap','materialmap'):
                        bindings.append(((c['component_name'],i,role),binding('resource\\zzmi\\'+role)))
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

def compile_library(game, mods, component_dir, out, overrides, *, stock_models=()):
    shared_textures = {}
    hs=tables(component_dir);groups=profiles(mods,hs,shared_textures)
    stock_models=tuple(stock_models)
    if 'ZhuYuan' in stock_models:
        add_playable_sources(game)
    for stock_model in stock_models:
        if not any(key == stock_model for key, _ in groups.values()):
            if stock_model in groups:
                raise ValueError(f'Stock model name conflicts with an outfit: {stock_model}')
            groups[stock_model] = (stock_model, [])
    plans={}; mesh_names=set()
    standalone={key for key,entries in groups.values() if not entries}
    for name,(key,entries) in groups.items():
        if key not in plans:
            actor,variant=actor_for(key)
            picked=select_meshes(game,actor,variant,overrides)
            if not entries and not variant and 'meshes' not in overrides.get(actor,{}):
                picked=stock_components(game,actor,picked)
            plans[key]=(actor,variant,picked)
            mesh_names.update(picked)
    missing=[k for k,(_,_,names) in plans.items() if not names]
    if missing:print('No matching archive model:',', '.join(missing),flush=True)
    print('Exporting',len(mesh_names),'archive meshes for',len(groups),'profiles',flush=True)
    exported=game.export('Mesh',mesh_names)
    assets={};textures=set();out.mkdir(exist_ok=True,parents=True)
    material_names=set(); required_materials=set(); configs={}; fallbacks={}
    for key,(actor,variant,mesh_names) in plans.items():
        parts=[]
        config=configs[key]=overrides.get(actor+('/'+variant if variant else ''),{})
        slots=hs.get(key) or next((extra_slots(key,e) for model,e in groups.values() if model==key),{})
        for name in mesh_names:
            obj=exported.get(name.casefold())
            if obj is None:continue
            stem=name.split('_Model_')[-1]
            label=re.sub('^'+re.escape(actor)+r'(?:_'+re.escape(variant)+r')?_', '',stem,flags=re.I) if variant else re.sub('^'+re.escape(actor)+'_', '',stem,flags=re.I)
            if label==stem and '_' in stem: label=stem.split('_',1)[1]
            if name in COMBINED_FACES:label='Face'
            groups_for_mesh=config.get('submeshes',{}).get(name)
            combined=groups_for_mesh is not None
            y_up=config.get('y_up',name in COMBINED_FACES)
            # Full, reoriented buffers must not collide with an old face-only export.
            salt=(b'combined-y-up:' if y_up else b'combined-z-up:') if combined else b''
            fingerprint=hashlib.sha256(salt+obj.read_bytes()).hexdigest()[:16]
            dest=out/'meshes'/fingerprint
            try:spans=pack_obj(obj,dest,'mesh',submesh=None if combined else COMBINED_FACES.get(name),y_up=y_up)
            except ValueError as e:print(name,e,flush=True);continue
            # Some short scene mesh names refer to translated cinematic duplicates.
            # A playable character's bind-pose vertices share a local origin.
            vertices=np.memmap(dest/'mesh.vb',mode='r',dtype='<f4').reshape(-1,8)[:,:3]
            if np.any(np.min(vertices,axis=0)>4) or np.any(np.max(vertices,axis=0)<-4):continue
            source='@stock/meshes/'+fingerprint+'/mesh.fmt'
            if combined:
                used=set()
                for group in groups_for_mesh:
                    index=group['index']
                    if type(index) is not int or not 0<=index<len(spans) or index in used:
                        raise ValueError(f'Invalid or duplicate submesh {index} for {name}.')
                    used.add(index)
                    material=group['material'].casefold()
                    material_names.add(material);required_materials.add(material)
                    slot=group['slot']
                    parts.append((slot,name,[spans[index]],source,{},material,group.get('slot_index',0)))
                continue
            slot=choose_slot(label,spans,slots)
            fallback=diffuse_fallback(actor,variant,name,[count for _,count in spans])
            if fallback:
                fallbacks[(key,name)]=fallback
                material_names.add(fallback[0])
            if actor in ('Tsubaki','Lycaon') and label.casefold()=='weapon' and not variant:
                slot='Legs'
            tex={}
            material=config.get('materials',{}).get(name)
            if material:
                material=material.casefold()
                required_materials.add(material)
            else:
                for field,role in [('texture','d'),('normal_map','n'),('light_map','m'),('material_map','a')]:
                    hit=choose_texture(actor,variant,label,role,game)
                    if hit:tex[field]=hit
                material=material_for(actor,variant,label,game)
                if key in standalone and not variant:
                    material=stock_material(game,actor,label) or material
                    numbered=re.fullmatch(r'Body_(\d+)',label,re.I)
                    if numbered:
                        for field,role in [('texture','d'),('normal_map','n'),('light_map','m'),('material_map','a')]:
                            archive_key=f'{actor}_Body_Map{numbered[1]}_{role}'.casefold()
                            if archive_key in game.objects['Texture2D']:
                                tex[field]=archive_key
            if material:material_names.add(material)
            if actor=='Tsubaki' and label.casefold()=='hair' and not variant and len(spans)==2:
                # The second hair submesh has the same diffuse/normal/light
                # hashes as the body in the playable component table.
                parts.append((slot,name,spans[:1],source,tex,material,0))
                parts.append((slot,name,spans[1:],source,{},'mat_tsubaki_body',1))
                material_names.add('mat_tsubaki_body')
            else:
                parts.append((slot,name,spans,source,tex,material,0))
        assets[key]=parts
    materials=game.export('Material',material_names)
    verified_diffuse={}
    for key,parts in assets.items():
        for _,mesh,_,_,tex,material,_ in parts:
            if material in materials:
                env=json.loads(materials[material].read_text(encoding='utf-8-sig'))['m_SavedProperties']['m_TexEnvs']
                for field,prop in [('texture','_MainTex'),('normal_map','_LightTex'),('light_map','_OtherDataTex'),('material_map','_OtherDataTex2')]:
                    ptr=env.get(prop,{}).get('m_Texture',{})
                    candidate=texture_reference(game,ptr)
                    if candidate:tex[field]=candidate
            fallback=fallbacks.get((key,mesh))
            if fallback and fallback[0] in materials:
                env=json.loads(materials[fallback[0]].read_bytes())['m_SavedProperties']['m_TexEnvs']
                candidate=texture_reference(game,env.get('_MainTex',{}).get('m_Texture',{}))
                if candidate and tex.setdefault('texture',candidate)==candidate:
                    verified_diffuse[(key,mesh)]=(fallback[0],fallback[1],candidate)
            if material in required_materials and 'texture' not in tex:
                raise ValueError(f'Cannot resolve the requested stock material {material}.')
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
    catalog={};audit={};models={}
    for name,(key,entries) in groups.items():
        slots=hs.get(key) or extra_slots(key,entries)
        covered=set();draws=[];issues=[]
        dependencies = set()
        for p,ini in entries:
            d,c=mod_draws(mods,p,ini,slots,issues,shared_textures=shared_textures,dependencies=dependencies)
            draws.extend(d);covered.update(c)
        redirects=slot_overrides(entries,slots,mods,shared_textures=shared_textures,dependencies=dependencies)
        stock=[];materials={};retained=[];mesh_list=[]; archive_bindings=[]
        originals=[];part_slots=[]
        for slot,mesh,spans,source,tex,material,slot_index in assets[key]:
            maps={k:paths[v] for k,v in tex.items() if v in paths}
            if material in required_materials and maps.keys()!=tex.keys():
                raise ValueError(f'Missing exported texture for {material}.')
            for i,(start,count) in enumerate(spans,slot_index):
                # Keep vanilla materials BEFORE redirects, including replaced submeshes.
                originals.append(dict(source=source,first_index=start,index_count=count,auto_maps=False,**maps))
                proof=verified_diffuse.get((key,mesh))
                if proof and 'texture' in maps:
                    archive_bindings.append(dict(index=len(originals)-1,mesh=mesh,material=proof[0],
                                                 diffuse=proof[2],texture=maps['texture'],evidence=proof[1]))
                part_slots.append([slot,i])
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
        # A library built solely to fill a mod's missing face isn't a stock outfit.
        complete = ({item[0] for item in mesh_list} == set(plans[key][2]) and
                    any(signature(slot) in ('body','torso','leg') for slot,_ in part_slots))
        models[key]=dict(actor=plans[key][0],parts=originals,part_slots=part_slots,slots=slots,complete=complete)
        if configs[key].get('preview_note'):
            models[key]['preview_note']=configs[key]['preview_note']
        elif key in standalone and plans[key][0] in MATERIAL_ALIASES:
            models[key]['preview_note']='Stock archive materials; accessory atlas assignments are inferred.'
        catalog[name]=dict(model=key,sources=[p.relative_to(mods).as_posix() for p in sources],parts=[p for _,p in draws],
                           stock=stock,stock_model_found=bool(mesh_list),import_findings=issues,
                           source_hashes={p.relative_to(mods).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sources})
        audit[name]=dict(actor=plans[key][0],model=key,meshes=mesh_list,retained=retained,
                         replaced=sorted(covered),mod_draws=len(draws))
        if archive_bindings:
            audit[name]['stock_diffuse_repairs']=archive_bindings
    config=(game.game/'config.ini').read_text(errors='replace')
    version=re.search(r'(?m)^game_version=(.+)',config)
    payload={'format':1,'game_version':version[1].strip() if version else 'unknown','profiles':catalog,'models':models}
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
    p.add_argument('--stock-model',action='append',default=[],help='Include an agent without an installed mod; repeat for multiple agents')
    p.add_argument('--playable-roster',action='store_true',help='Include base agents and protagonists from the 3.4 playable roster')
    a=p.parse_args()
    game=GameLibrary(a.game_dir,a.work_dir,a.reader,a.dotnet);game.index(a.index_dir)
    model_map = a.model_map
    version_text = (a.game_dir / 'config.ini').read_text(errors='replace')
    known_roster = re.search(r'(?m)^game_version=3\.4\.\d+\s*$', version_text)
    if model_map is None and known_roster:
        model_map = Path(__file__).with_name('stock-map-3.4.json')
    config=json.loads(model_map.read_text(encoding='utf-8-sig')) if model_map else {}
    if a.playable_roster and not known_roster:
        p.error('--playable-roster requires a 3.4 game installation; use --stock-model for other builds.')
    stock_models = [*a.stock_model, *(BASE_AGENTS if a.playable_roster else ())]
    compile_library(game,a.mods_dir.resolve(),a.component_dir,a.cache_dir,config,stock_models=stock_models)
    if a.playable_roster:
        library=json.loads((a.cache_dir/'library.json').read_bytes())
        inventory=json.loads((a.cache_dir/'inventory.json').read_bytes())
        write_coverage(a.cache_dir,library,inventory)


def write_coverage(root, library, inventory):
    target=root/'stock-coverage.json'
    tmp=target.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(roster_coverage(library,inventory),indent=2),encoding='utf-8')
    tmp.replace(target)

if __name__=='__main__':main()

