"""Archive-backed fallback materials for neutral stock draws without diffuse maps."""
import re


HAIR_MESHES = {
    'astra': {'hair'}, 'cissia': {'hair'}, 'lucia': {'hair'}, 'unagi': {'hair'},
    'seed': {'hair'}, 'yixuan': {'hair_1'}, 'yidhari': {'hair'}, 'yuzuha': {'hair_01'},
}


def diffuse_fallback(actor, variant, mesh, counts):
    """Return a material name and the evidence for applying it to this mesh."""
    part = mesh.casefold().split('_model_')[-1].removeprefix(actor.casefold() + '_')
    key = actor.casefold()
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
