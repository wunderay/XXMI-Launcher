"""Archive-backed fallback materials for neutral stock draws without diffuse maps."""
import re
from hashlib import sha256
from pathlib import Path


HAIR_MESHES = {
    'astra': {'hair'}, 'cissia': {'hair'}, 'lucia': {'hair'}, 'unagi': {'hair'},
    'seed': {'hair'}, 'yixuan': {'hair_1'}, 'yidhari': {'hair'}, 'yuzuha': {'hair_01'},
}


def restore_prepared_hair(viewer):
    """Recover missing bindings in the 3.4 cache without rewriting library.json."""
    from geometry import MAX_BUFFER_BYTES, read_asset
    if viewer.game_version != '3.4.0':
        return {}
    notes = {}

    def find(model, slot, count):
        entry = viewer.models.get(model, {})
        return next((part for pair, part in zip(entry.get('part_slots', ()), entry.get('parts', ()))
                     if pair == [slot, 0] and part.get('index_count') == count), None)

    def bind(model, hair, donor, note):
        if donor and donor.get('texture', '').startswith('@stock/'):
            hair['texture'] = donor['texture']
            notes[model] = note
            for profile in viewer.profiles.values():
                if profile.get('model') == model:
                    for part in profile.get('stock', ()):
                        if part.get('source') == hair.get('source'):
                            part.setdefault('texture', hair['texture'])

    hair = find('BelleSummer', 'Hair', 13377)
    if hair and 'texture' not in hair and hair.get('source', '').startswith('@stock/'):
        # The swimsuit's actual hair differs. Only use Belle's base material
        # for a verified, byte-identical copy of the base vertex and index data.
        base = Path(hair['source'].removeprefix('@stock/'))
        hashes = {'.vb': '3c5751d45a4e5ea3ff693c25d4ec36c2f128fded89ae5307261479aeaecc6cb5',
                  '.ib': 'fc01a2775a12d17ad925f118d3e3d549dc09ba65438954bbe4189a185915a70a'}
        try:
            if all(sha256(read_asset(viewer.stock_dir, base.with_suffix(ext).as_posix(), {ext},
                                     MAX_BUFFER_BYTES)).hexdigest() == digest for ext, digest in hashes.items()):
                bind('BelleSummer', hair, find('Belle', 'Hair', 13377),
                     'The prepared mesh matches base Belle hair byte for byte and uses its atlas.')
        except (OSError, ValueError):
            pass
    hair = find('JuFufu', 'Hair', 27555)
    if hair and 'texture' not in hair:
        slots = viewer.models['JuFufu'].get('slots', {})
        a, b = (slots.get(k, {}).get('texture_hashes') for k in ('a4fd9113', 'f8ab3141'))
        if a and a == b:
            bind('JuFufu', hair, find('JuFufu', 'Body', 3822),
                 'Hair and tail have matching component hashes. UV inspection supports the second body atlas.')
    return notes


def diffuse_fallback(actor, variant, mesh, counts):
    """Return a material name and the evidence for applying it to this mesh."""
    part = mesh.casefold().split('_model_')[-1].removeprefix(actor.casefold() + '_')
    key = actor.casefold()
    if key == 'jufufu' and part == 'hair' and not variant and counts == [27555]:
        return 'mat_jufufu_body_2', 'Hair and tail share atlas db3bdffa. UV inspection matches Body Map2.'
    if part in HAIR_MESHES.get(key, ()):
        # Trails of Ink reuses the very same 21,816/4,476-index hair mesh and
        # both component-table diffuse hashes as base Yi Xuan.
        if variant and not (key == 'yixuan' and variant.casefold() == 'trailsofink'
                            and counts == [21816, 4476]):
            return None
        return f'mat_{key}_hair_t', 'Named archive hair material and its _MainTex reference'
    if key == 'astra' and part == 'face' and not variant:
        return 'mat_astra_face', 'Face, eye and UI face materials reference identical texture PathIDs'
    if key == 'lucia' and not variant and (part, counts) in [('hat', [5832]), ('hat_part_1', [1620])]:
        return 'mat_lucia_hair_t', 'Exact cape component index count and shared hair diffuse hash 5b0b47c9'
    if key == 'belle' and part in ('hair', 'hairclip', 'parthair') and variant.casefold() in ('', 'stars', 'suibianguan'):
        if counts == ([180] if part == 'hairclip' else [13377]):
            return 'mat_belle_body_2_ui', 'Exact base hair/hairpin index count and shared leg diffuse hash 1ce58567'
    if key == 'remielle' and not variant:
        match = re.fullmatch(r'origin_body_([12])_lod0*(?:1|2|3)', part)
        if match:
            return f'mat_remielle_origin_body_{match[1]}', 'Same named Origin body and LOD atlas'
    return None


def texture_reference(game, pointer):
    """Readers sometimes expose a friendly name that only resolves by PathID."""
    objects = game.objects['Texture2D']
    name = pointer.get('Name') or ''
    if name.casefold() in objects:
        return name.casefold()
    indexed = game.texture_ids.get(pointer.get('m_PathID'))
    if indexed and indexed in objects:
        # Indexing an archive with unresolved external references sometimes
        # emits a hex ID, but opening its block exports the actual friendly name.
        if name and re.fullmatch(r'[\da-f]{12,16}', indexed) and re.fullmatch(r'[\w .()-]+', name):
            objects[name.casefold()] = (name, objects[indexed][1])
            return name.casefold()
        return indexed
    return None
