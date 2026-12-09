"""Choose a ZZMI outfit hotkey by checking the installed INI bindings."""

import re
import stat


MODIFIERS = frozenset({'ctrl', 'alt', 'shift'})
_LEFT_HAND_KEYS = frozenset('12345QWERTASDFGZXCVB')
DEFAULT_KEYS = tuple(f'no_ctrl alt no_shift {key}' for key in 'XVCBGTREWQFDSA')
_BINDABLE = re.compile(r'(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))\Z')
_SIDED = {f'{side}{name}': name for name in MODIFIERS for side in ('l', 'r', 'left_', 'right_')}


def _base_key(value):
    key = value.upper().removeprefix('VK_')
    if key.startswith('0X'):
        try:
            code = int(key, 16)
        except ValueError:
            return None
        if 0x70 <= code <= 0x7b:
            key = f'F{code - 0x6f}'
        elif 0x30 <= code <= 0x39 or 0x41 <= code <= 0x5a:
            key = chr(code)
    return key if _BINDABLE.fullmatch(key) else None


def _chords(value):
    keys, required, forbidden = set(), set(), set()
    for token in value.lower().replace('+', ' ').split():
        token = token.removeprefix('vk_')
        if token == 'no_modifiers':
            forbidden.update(MODIFIERS)
        elif token in MODIFIERS:
            required.add(token)
        elif token in _SIDED:
            required.add(_SIDED[token])
        elif token.removeprefix('no_') in MODIFIERS and token.startswith('no_'):
            forbidden.add(token[3:])
        elif key := _base_key(token):
            keys.add(key)
        # Unknown buttons cannot prove that a known base key is safe.
    return {(key, frozenset(required), frozenset(forbidden)) for key in keys}


def _chord(value):
    return next(iter(_chords(value)))


def _conflicts(left, right):
    return (left[0] == right[0] and not left[1] & right[2] and not right[1] & left[2])


def _ini_bindings(path):
    section = ''
    with path.open('rb') as stream:
        signature = stream.read(2)
    encoding = 'utf-16' if signature in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    with path.open(encoding=encoding, errors='replace') as stream:
        for line in stream:
            line = line.strip().casefold()
            if line.startswith('['):
                section = line[1:].partition(']')[0]
                continue
            field, separator, value = line.partition('=')
            if not separator or line.startswith((';', '#')):
                continue
            field = field.strip()
            if ((section.startswith('key') and field in ('key', 'back')) or section == 'hunting'):
                for alternative in value.split(';', 1)[0].split(','):
                    yield from _chords(alternative)


def _regular_path(path):
    info = path.lstat()
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400)


def scan_hotkeys(mods_root, *, exclude=()):
    """Include disabled outfits and the importer's stock INIs in the key inventory."""
    root = mods_root.resolve(strict=True)
    excluded = {path.resolve() for path in exclude}
    roots = [root]
    direct = []
    if root.name.casefold() == 'mods':
        roots.extend(folder for name in ('Core', 'ShaderFixes')
                     if (folder := root.parent / name).is_dir() and _regular_path(folder))
        direct.extend(path for path in root.parent.iterdir() if path.suffix.casefold() == '.ini')
    bindings = set()

    def inspect(path):
        if _regular_path(path) and path.resolve() not in excluded and path.is_file():
            bindings.update(_ini_bindings(path))

    for path in direct:
        inspect(path)
    for folder in roots:
        for parent, directories, files in folder.walk():
            directories[:] = [name for name in directories if _regular_path(parent / name)]
            for name in files:
                if name.lower().endswith('.ini'):
                    inspect(parent / name)
    return bindings


def select_hotkey(mods_root, preferred=None, used=(), *, bindings=None):
    """Return a full 3DMigoto chord that does not overlap the scanned binds."""
    occupied = set(scan_hotkeys(mods_root) if bindings is None else bindings)
    for value in used:
        occupied.update(_chords(value))
    if preferred is not None:
        if not isinstance(preferred, str):
            raise ValueError('Hotkeys can use at most two keys: one modifier and one letter, digit, or function key.')
        tokens = preferred.lower().replace('+', ' ').split()
        key = _base_key(tokens[-1]) if tokens else None
        if len(tokens) > 2:
            raise ValueError('Hotkeys can use at most two keys: one modifier and one base key.')
        if key is None or key in {'F4', 'F10', 'F12'} or not set(tokens[:-1]) <= MODIFIERS:
            raise ValueError('Use a letter, digit, or unreserved function key with at most one of Ctrl, Alt, or Shift.')
        if len(tokens) == 2 and key not in _LEFT_HAND_KEYS:
            raise ValueError('Use a single key, or combine a left-side letter or number with one modifier for a one-handed hotkey.')
        # Emit exact variants so extra modifiers cannot trigger another outfit.
        modifiers = (name if name in tokens[:-1] else f'no_{name}' for name in ('ctrl', 'alt', 'shift'))
        base = f'VK_{key}' if key.startswith('F') and len(key) > 1 else key
        candidate = f'no_modifiers {base}' if len(tokens) == 1 else ' '.join((*modifiers, base))
        if any(_conflicts(_chord(candidate), existing) for existing in occupied):
            raise ValueError(f'Hotkey conflicts with an existing binding: {candidate}')
        return candidate
    for candidate in DEFAULT_KEYS:
        if not any(_conflicts(_chord(candidate), existing) for existing in occupied):
            return candidate
    raise ValueError('All default outfit hotkeys conflict. Specify an unused chord.')
