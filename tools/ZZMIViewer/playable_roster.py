"""Base playable model keys and archive actor IDs for ZZZ 3.4."""
import re


# Keys follow the viewer/component catalog. These are the 65 combat-avatar
# entries in the 3.4 avatar table, followed by the two playable protagonists.
BASE_AGENTS = {
    'Anby': 'Anbi', 'Nekomata': 'Tsubaki', 'Nicole': 'Nostradamus',
    'Soldier11': 'Longinus', 'Yidhari': 'Yidhari', 'Corin': 'Corin', 'Caesar': 'Caesar',
    'Billy': 'Billy', 'Miyabi': 'Unagi', 'Koleda': 'OokumaMari', 'Anton': 'Anton',
    'Ben': 'Ben', 'Soukaku': 'Aokaku', 'Lycaon': 'Lycaon', 'Lucy': 'Lucy',
    'Lighter': 'Lighter', 'Burnice': 'Burnice', 'Grace': 'Lisa', 'Ellen': 'Ellen',
    'Harumasa': 'Harumasa', 'Rina': 'Rina', 'Yanagi': 'Yanagi', 'ZhuYuan': 'ZhuYuan',
    'Qingyi': 'QingYi', 'Jane': 'JaneDoe', 'Seth': 'Seth', 'Piper': 'Clara',
    'Hugo': 'HugoVlad', 'Orphie': 'Brujas', 'Astra': 'Astra', 'Evelyn': 'Evelyn',
    'Vivian': 'Vivian', 'Zhao': 'XiaoZhao', 'Pulchra': 'Pulchra', 'Trigger': 'Trigger',
    'Yixuan': 'YiXuan', 'Soldier0': 'SilverAnby', 'JuFufu': 'Jufufu', 'Alice': 'Alice',
    'Yuzuha': 'Yuzuha', 'PanYinhu': 'PanYinhu', 'YeShunguang': 'Zhenzhen', 'Manato': 'Norano',
    'Lucia': 'Lucia', 'Seed': 'Seed', 'Banyue': 'BanYue', 'Dialyn': 'Azural',
    'Sunna': 'Summer', 'Aria': 'AriaIdol', 'NangongYu': 'NangongYu', 'BillyStarlight': 'SPBilly',
    'Cissia': 'Cissia', 'Promeia': 'Promeia', 'Pyrois': 'Pyrois', 'Velina': 'Velina',
    'Norma': 'Norma', 'Remielle': 'Remielle', 'Sigrid': 'Sigrid', 'Sunbringer': 'Sunbringer',
    'Claret': 'Claret', 'Roxy': 'Pryce', 'Severian': 'Severian', 'Phoenix': 'Pheony',
    'Kafka': 'Kafka', 'Robin': 'Robin', 'Belle': 'Belle', 'Wise': 'Wise',
}

# These are base-character meshes whose archive material name differs from the
# mesh name. Each entry resolves to the game's own material and texture maps.
MATERIAL_ALIASES = {
    'Aokaku': {'mask': 'Body_Mask'},
    'Clara': {'body': 'Map1', 'glass': 'Map2_T', 'hair': 'Map2_T'},
    'Claret': {'accessories': 'Part'},
    'HugoVlad': {'hat': 'Body_2'},
    'Pryce': {'lantern_01': 'Body_2'},
    'Pulchra': {'mask': 'Body_2'},
    'Severian': {'hand': 'Body'},
    'Tsubaki': {'weapon': 'Body'},
    'Wise': {'body_1': 'Body_1_UI', 'body_2': 'Body_2_UI', 'hair': 'Body_2_UI'},
}

# The static viewer cannot reconstruct animated screens, expression overlays or
# independently positioned props as part of a neutral bind-pose character.
NON_NEUTRAL = {
    'claret': {'claret_shy'},
    'kafka': {'kafka_ringfx'},
    'lycaon': {'lycaon_watch'},  # held by an animated chain, detached in bind pose
    'sigrid': {'sigrid_body_003'},  # separately localised to the origin; Body_3 is in bind space
    'spbilly': {'spbilly_motuoche'},  # motorcycle
    'summer': {'summer_phone', 'summer_phone_screen', 'summer_body_screen'},
}

ATTACHMENT_NOTES = {
    'AriaIdol': 'Human idol form. The separate combat robot form is outside this stock pose.',
    'Claret': 'The animated shy-expression overlay is omitted.',
    'Kafka': 'The animated ring effect is omitted.',
    'Lycaon': 'The lower-leg weapon mesh is included. The pocket watch is omitted because its animated chain placement is unverified.',
    'Sigrid': 'The separate Body_003 attachment is omitted because its in-game transform is unverified.',
    'SPBilly': 'The motorcycle is a separate prop and is omitted from the standing pose.',
    'Summer': 'The detached phone and its animated screen surfaces are omitted.',
    'Tsubaki': 'The lower-leg weapon mesh uses the body atlas, matching the component texture hash.',
}

UNRESOLVED_DIFFUSE = {
    'BelleSummer': 'The prepared hair geometry has the base index count. The swimsuit hair component specifies a different count and diffuse hash.',
    'Cissia': 'The accessory, line and tongue meshes have no verified diffuse bindings in the available component records.',
    'Grace': 'The Parts mesh has no identified material or component-table diffuse binding.',
    'JuFufu': 'Hair and tail share a component texture hash, but its archive atlas has not been established.',
    'Rina': 'The dolls have high/low geometry and multiple weapon atlases. Their submesh-to-atlas assignments are unverified.',
    'Trigger': 'The three bullet meshes have no identified per-mesh diffuse binding.',
    'Yixuan': 'Hair_2 has 3,192 indices. The verified Hair_1 component and atlas do not identify Hair_2.',
    'YixuanTrailsOfInk': 'Hair_2 has 3,192 indices. The verified Hair_1 component and atlas do not identify Hair_2.',
}


def roster_coverage(library, inventory):
    """State what the static preview actually contains for each prepared model."""
    models = {}
    rows_by_model = {row['model']: row for row in inventory.values()}
    for key, model in library['models'].items():
        row = rows_by_model.get(key, {})
        parts = model['parts']
        actor = model['actor']
        meshes = {mesh[0] for mesh in row.get('meshes', ())}
        draw_meshes = [name for name, _, spans, _ in row.get('meshes', ()) for _ in range(spans)]
        notes = [item for item in (model.get('preview_note'), ATTACHMENT_NOTES.get(actor)) if item]
        if key in UNRESOLVED_DIFFUSE and any('texture' not in part for part in parts):
            notes.append(UNRESOLVED_DIFFUSE[key])
        models[key] = {
            'archive_actor': actor, 'geometry_available': model['complete'],
            'stock_draws': len(parts), 'draws_with_diffuse': sum('texture' in part for part in parts),
            'stock_meshes': len(meshes), 'explicit_lod_meshes': sorted(n for n in meshes if 'lod' in n.casefold()),
            'untextured_slots': [slot for slot, part in zip(model['part_slots'], parts) if 'texture' not in part],
            'untextured_meshes': sorted({name for name,part in zip(draw_meshes,parts) if 'texture' not in part}),
            'notes': notes,
        }
        if row.get('stock_diffuse_repairs'):
            models[key]['verified_diffuse_bindings'] = row['stock_diffuse_repairs']
    missing = [key for key in BASE_AGENTS if not library['models'].get(key, {}).get('complete')]
    return {
        'game_version': library['game_version'], 'prepared_profiles': len(library['profiles']),
        'base_models_in_version_table': len(BASE_AGENTS), 'missing_base_models': missing,
        'scope': 'Static archive geometry and texture bindings in bind pose. Geometry availability does not certify exact game appearance. '
                 'Animations, light and shader effects, posed weapons and attachments are outside this check. '
                 'Named atlas assignments may be inferred. Untextured slots list the affected component and submesh.',
        'models': models,
    }


def add_playable_sources(game):
    # The 3.4 archive map represents this block as the opaque ID
    # 9e5eadf268d06db. Use its verified container name under the selected game.
    block = game.data / 'StreamingAssets' / 'Blocks' / '4249049986.blk'
    if block.is_file():
        for suffix in ('D', 'M', 'A'):
            name = 'ZhuYuan_Body_Map1_' + suffix
            game.objects['Texture2D'].setdefault(name.casefold(), (name, block))


def stock_material(game, actor, label):
    suffix = MATERIAL_ALIASES.get(actor, {}).get(label.casefold())
    if not suffix and label.casefold() == 'hair':
        suffix = 'Hair_T'
        if ('mat_' + actor + '_Hair').casefold() in game.objects['Material']:
            return None
    name = ('mat_' + actor + '_' + suffix).casefold() if suffix else None
    return name if name in game.objects['Material'] else None


def stock_components(game, actor, selected):
    """Complete short-form base meshes without mixing costumes, NPCs or effects."""
    actor = actor.casefold()
    part_prefix = 'maoyou' if actor == 'tsubaki' else actor
    # Qualified resources disambiguate identically named cinematic meshes.
    qualified = re.compile(r'separatemesh_avatar_(?:male|female)_size\d+_' +
                           re.escape(actor) + '_model_' + re.escape(part_prefix) + '_(.+)')
    parts = {name.casefold().split('_model_')[-1]: name for name in selected}
    for key, (name, _) in game.objects['Mesh'].items():
        match = qualified.fullmatch(key)
        if match:
            suffix = match[1]
            # Both characters' mechanical lower legs are the neutral weapon
            # mesh. Detached weapons for other actors remain outside the model.
            worn_legs = actor in ('tsubaki', 'lycaon') and suffix == 'weapon'
            if worn_legs or not re.search(r'lod|shadow|weapon|collision|_eff(?:ect)?(?:_|$)|_fx(?:_|$)', suffix):
                parts[part_prefix + '_' + suffix] = name
    short_prefix = part_prefix + '_'
    allowed = re.compile(r'(?:body|hair|face|eye(?:brows?)?|arms?|legs?|coat|tail|wing|halo|hand)(?:_[1-9]\d*)?')
    for key, (name, _) in game.objects['Mesh'].items():
        if key.startswith(short_prefix) and allowed.fullmatch(key[len(short_prefix):]):
            parts.setdefault(key, name)
    for name in NON_NEUTRAL.get(actor, ()):
        parts.pop(name, None)
    return sorted(parts.values())
