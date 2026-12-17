"""The faster ini validation must give exactly what the previous implementation gave.

The reference functions below are verbatim copies of the code before the fast paths (main at
456e2bd), with the section/option names written out as they were. Every input is checked both
ways: validation results and parsed inis compare equal (including dict and list order), the
same exceptions are raised, and a whole optimizer run leaves byte-identical files behind.
"""
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    import core.config_manager  # noqa: F401  (Windows: real module)
    mod_manager = __import__('core.mod_manager', fromlist=['mod_manager'])
except ImportError:
    # Linux: the config manager needs Windows packages; mod_manager reads only two fields.
    _saved = sys.modules.get('core.config_manager')
    sys.modules['core.config_manager'] = SimpleNamespace(
        Launcher=SimpleNamespace(active_importer='ZZMI'), Active=SimpleNamespace(Importer=None))
    try:
        from core import mod_manager
    finally:
        if _saved is None:
            sys.modules.pop('core.config_manager', None)
        else:
            sys.modules['core.config_manager'] = _saved

import core.event_manager as Events
import core.path_manager as Paths

ValidationResult = mod_manager.ValidationResult
ParsedIni = mod_manager.ParsedIni
Section = mod_manager.Section
Issue = mod_manager.Issue
IssueType = mod_manager.IssueType


# ---- Reference implementation (previous code, unchanged apart from taking `self` explicitly) ----

def reference_read_ini_text(path):
    with open(path, 'rb', buffering=0) as file:
        data = file.read()
    return data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')


def reference_read_first_ini_line(path, chunk_size=16384):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    try:
        partial = b''
        while True:
            chunk = os.read(fd, chunk_size)
            *lines, partial = (partial + chunk).split(b'\n')
            if not chunk:
                lines.append(partial)
            for line in lines:
                for piece in line.split(b'\r'):
                    text = piece.decode('utf-8').lstrip()
                    if text and not text.startswith(';'):
                        return text
            if not chunk:
                return None
    finally:
        os.close(fd)


def reference_validate_ini_text(self, ini_lines):
    result = ValidationResult()
    parsed_ini = ParsedIni(ini_lines=ini_lines)
    current_section = None
    for line_id, raw_line in enumerate(ini_lines):
        line = raw_line.strip()
        if not line or line.startswith(';'):
            continue
        if line.startswith('['):
            line_lower = line.lower()
            for keyword in self.d3dx_ini_keywords:
                if line_lower.startswith(keyword):
                    result.file_issue = Issue(line_id, IssueType.RogueIni, f'unwanted d3dx.ini duplicate - detected by `{keyword}`')
                    return result, None
            if line_lower.endswith(']'):
                section_name = line_lower[1:-1].strip()
            else:
                section_name = line_lower[1:].strip()
            current_section = parsed_ini.sections.setdefault(section_name, Section(section_name))
            continue
        if current_section is None:
            continue
        try:
            option_name, option_value = line.split('=', 1)
        except ValueError:
            continue
        option_name = option_name.strip().lower()
        option_value = option_value.strip().lower()
        section_options = self.d3dx_ini_option_values.get(current_section.name, None)
        if section_options and option_value == section_options.get(option_name, None):
            result.file_issue = Issue(line_id, IssueType.RogueIni, f'unwanted d3dx.ini duplicate - detected by `{option_name}`')
            return result, None
        if option_name == 'checktextureoverride' and option_value:
            current_section.triggered_slots.append((line_id, option_value))
            if option_value in self.unwanted_triggers:
                result.line_issues[line_id] = Issue(line_id, IssueType.UnwantedTrigger, option_value)
            continue
        if option_name == 'run' and option_value:
            current_section.command_lists.append(option_value)
            continue
    return result, parsed_ini


def reference_validate_ini(self, ini_lines):
    validation_result, parsed_ini = reference_validate_ini_text(self, ini_lines)
    if validation_result.file_issue:
        return validation_result, None
    for section_name, section in parsed_ini.sections.items():
        if section_name.startswith('shaderregex'):
            pattern = parsed_ini.sections.get(f'{section_name}.pattern', None)
            if pattern:
                continue
            for (line_id, triggered_slot) in section.triggered_slots:
                validation_result.line_issues[line_id] = Issue(line_id, IssueType.GlobalTrigger, f'forbidden global trigger for {triggered_slot} in [{section_name}]')
            for command_list_name in section.command_lists:
                command_list = parsed_ini.sections.get(command_list_name, None)
                if command_list is None:
                    continue
                for (line_id, triggered_slot) in command_list.triggered_slots:
                    validation_result.line_issues[line_id] = Issue(line_id, IssueType.GlobalTrigger, f'forbidden global trigger for {triggered_slot} in [{section_name}]/[{command_list_name}]')
    if not validation_result.line_issues:
        return validation_result, None
    return validation_result, parsed_ini


def reference_validate_folder(self, ini_files=None):
    self.load_cache()
    validation_results = {}
    unwanted_files = self.unwanted_files.get('*', [])
    if ini_files is None:
        ini_files = self.scan_ini_files(self.folder_path, self.exclude_patterns)
    for ini_file in ini_files:
        path = ini_file.path
        if self.is_path_in_cache(path, ini_file):
            continue
        path_name = path.name.lower()
        unwanted_folder_files = self.unwanted_files.get(path.parent.name.lower(), None)
        if path_name in unwanted_files or unwanted_folder_files and path_name in unwanted_folder_files:
            validation_result = ValidationResult()
            validation_result.file_issue = Issue(0, IssueType.UnwantedFile, f'unwanted {path.name}')
            validation_results[path] = (validation_result, None)
            self.add_path_to_cache(path, ini_file)
            continue
        try:
            ini_lines = reference_read_ini_text(path).splitlines()
            validation_result, parsed_ini = self.validate_ini(ini_lines)
            if validation_result.file_issue or validation_result.line_issues:
                validation_results[path] = (validation_result, parsed_ini)
        except Exception:
            mod_manager.log.exception(f'Failed to validate {path}')
        finally:
            self.add_path_to_cache(path, ini_file)
    return validation_results


def reference_index_namespaces(self, folder_path, ini_files=None):
    namespaces = {}
    if ini_files is None:
        ini_files = self.scan_ini_files(folder_path, self.exclude_patterns)
    for ini_file in ini_files:
        path = ini_file.path
        try:
            stripped_line = reference_read_first_ini_line(path)
            if stripped_line and stripped_line.lower().startswith("namespace"):
                parts = stripped_line.split("=", 1)
                if len(parts) == 2:
                    namespace = parts[1].strip()
                    namespaces.setdefault(namespace, []).append(path)
        except Exception:
            pass
    return namespaces


# ---- Inputs ----

# Validator settings as the optimizer sets them, plus unusual ones that must disable the shortcuts
MODS_KEYWORDS = {'[loader', '[system', '[stereo', '[commandlistunbindallrendertargets'}
MODS_OPTIONS = {'include': {'include_recursive': 'mods', 'exclude_recursive': 'disabled*'}}
CONFIGS = {
    'zzmi': dict(d3dx_ini_keywords=MODS_KEYWORDS, d3dx_ini_option_values=MODS_OPTIONS),
    'wwmi': dict(d3dx_ini_keywords=MODS_KEYWORDS, d3dx_ini_option_values=MODS_OPTIONS, unwanted_triggers={'ib', 'vb0'}),
    'efmi': dict(d3dx_ini_keywords=MODS_KEYWORDS, d3dx_ini_option_values=MODS_OPTIONS, unwanted_triggers={'ib'}),
    'shaderfixes': dict(),
    'non_ascii': dict(d3dx_ini_keywords={'[lσader', '[system'}, d3dx_ini_option_values={'incluſe': {'kelvin\u212a': 'x'}},
                      unwanted_triggers={'ı'}),
    'empty_keyword': dict(d3dx_ini_keywords={''}, d3dx_ini_option_values={'': {'': ''}}, unwanted_triggers={''}),
    'empty_options': dict(d3dx_ini_keywords={'[s', '[st'}, d3dx_ini_option_values={'include': {}, 'other': None}),
    'not_strings': dict(d3dx_ini_option_values={'include': {'include_recursive': None}}),
    'options_not_dict': dict(d3dx_ini_keywords={'[loader'}, d3dx_ini_option_values={'include': 5, 'system': ['run']}),
    'keywords_not_str': dict(d3dx_ini_keywords={5}),
    'options_list': dict(d3dx_ini_option_values={'system': ['run']}),
    'odd_triggers': dict(unwanted_triggers={'', 'ps-t0', 'a b', '=x'}),
    'empty_trigger': dict(unwanted_triggers={''}),
    'mixed_triggers': dict(unwanted_triggers={'ib', 5}),
}

EDGE_CASES = [
    b'',
    b'\n\n\n',
    b'\xef\xbb\xbf[TextureOverrideA]\nhash = 12345678\n',
    b'\xef\xbb\xbf[Loader]\ntarget = x.exe\n',
    b'[Loader]\ntarget = x.exe',
    b'  [LOADER] \r\n',
    b'[ loader]\nfoo = 1\n',
    b'[System]\r\n',
    b'[System]\nhash = 1\n',
    b'[CommandListUnbindAllRenderTargets]\r',
    b'; [Loader]\n[TextureOverrideA]\n',
    b'[Include]\ninclude_recursive = Mods\nexclude_recursive = DISABLED*\n',
    b'[ Include ]\r\nExclude_Recursive=disabled*\r\n',
    b'[Include]\ninclude_recursive = Other\n',
    b'include_recursive = mods\n[Include]\n',
    b'[TextureOverrideA]\ncheckTextureOverride = IB\ncheckTextureOverride = vb0\n checktextureoverride = vb1 \n',
    b'[TextureOverrideA]\n;checktextureoverride = ib\ncheckTextureOverride =\nrun =\n',
    b'checktextureoverride = ib\n[TextureOverrideA]\n',
    b'[ShaderRegexGlow]\ncheckTextureOverride = ps-t0\nrun = CommandListGlow\n[CommandListGlow]\ncheckTextureOverride = ps-t1\nrun = CommandListMissing\n',
    b'[ShaderRegexGlow]\ncheckTextureOverride = ps-t0\n[ShaderRegexGlow.Pattern]\nfoo\n',
    b'[ShaderRegexA]\nrun = CommandListB\n[CommandListB]\ncheckTextureOverride = ib\n[ShaderRegexA]\ncheckTextureOverride = vb0\n',
    b'[ShaderRegexUnclosed\r\ncheckTextureOverride=ps-t0\r\n[]\r\ncheckTextureOverride=ib\r',
    b'[TextureOverrideA]\ncheckTextureOverride = ib\x0ccheckTextureOverride = vb0\x1c[Loader]\n',
    '[TextureOverrideA]\ncheckTextureOverride = ib\u2028[Loader]\u2029x\x85y\n'.encode(),
    '[TextureOverrideΣ]\ncheckTextureOverride = ιβ\n[LΣader]\n[\u212aey]\n[İnclude]\n'.encode(),
    '[TextureOverrideA]\n\u3000checktextureoverride\u3000=\u3000ib\u3000\n\u00a0[Loader]\n'.encode(),
    b'[TextureOverrideA]\nhash = \xff\xfe\n',
    b'\xff[Loader]\n',
    b'[TextureOverrideA]\n' + b'x' * 300_000 + b'\ncheckTextureOverride = ib\n',
    b';' + b'c' * 100_000 + b'\r\n[Loader]\r\n',
    b'[TextureOverrideA]\nrun = CommandListX\nhash = 1 = 2 = 3\nno equals here\n[CommandListX]\n',
    b'[TextureOverrideA]\r\n\r\n\r\n   \t \r\nrun = a\r\n',
    # Lines that look like (or hide) an unwanted trigger
    b'[A]\n\x1fcheckTextureOverride = ib\n',
    b'[A]\ncheckTextureOverride = ib\x0c',
    b'[A]\rcheckTextureOverride=vb0\x1e[B]',
    b'[A]\nxchecktextureoverride = ib\nchecktextureoverride = ibx\nchecktextureoverride ib = 1\n',
    b'[A]\nchecktextureoverride == ib\nchecktextureoverride = = ib\nchecktextureoverride = vb0 ;c\n',
    b'\xef\xbb\xbfcheckTextureOverride = ib\n[A]\n',
    b'[A]\n\xef\xbb\xbfcheckTextureOverride = ib\n',
    '[A]\n\u2028checkTextureOverride\u00a0=\u2003IB\u2029\n'.encode(),
    '[A]\n;checktextureoverride = ib\nchecktextureoverride = \u0131b\nchecktextureoverride = \u0130b\n'.encode(),
    b'[A]\n;checktextureoverride = ib\n  ;  checktextureoverride = vb0\n',
]


def random_ini(rng: random.Random) -> bytes:
    pieces = []
    for _ in range(rng.randint(0, 60)):
        kind = rng.random()
        name = rng.choice(['TextureOverrideHair', 'ShaderRegexGlow', 'ShaderRegexGlow.Pattern', 'CommandListSkin',
                           'CommandListGlow', 'Include', 'Loader', 'System', 'Constants', 'ResourceA', 'Key'])
        if kind < 0.2:
            pieces.append(rng.choice(['', ' ', '\t']) + '[' + rng.choice([name, name.upper(), ' ' + name]) +
                          rng.choice([']', '', ' ]']))
        elif kind < 0.45:
            option = rng.choice(['checktextureoverride', 'CheckTextureOverride', 'run', 'hash', 'include_recursive',
                                 'exclude_recursive', 'filename', 'Run'])
            value = rng.choice(['ib', 'IB', 'vb0', 'vb1', 'ps-t0', 'CommandListSkin', 'commandlistglow', 'mods',
                                'disabled*', '', f'{rng.getrandbits(32):08x}'])
            pieces.append(rng.choice(['', '  ', ';']) + option + rng.choice(['=', ' = ', ' =']) + value)
        elif kind < 0.55:
            pieces.append(rng.choice(['; comment', '', '   ', 'if $x == 1', 'endif', 'namespace = a\\b']))
        else:
            pieces.append(f'hash = {rng.getrandbits(32):08x}')
    newline = rng.choice(['\n', '\r\n', '\r'])
    data = newline.join(pieces).encode()
    if rng.random() < 0.1:
        data = b'\xef\xbb\xbf' + data
    if rng.random() < 0.05:
        data += b'\x80'
    return data


def all_inputs():
    rng = random.Random(20261217)
    return EDGE_CASES + [random_ini(rng) for _ in range(150)]


def make_validator(config):
    validator = mod_manager.IniValidator(folder_path=Path('.'))
    for key, value in CONFIGS[config].items():
        setattr(validator, key, value)
    return validator


def outcome(function, *args):
    """Return value, or the exception type and message: both must match."""
    try:
        return 'ok', function(*args)
    except Exception as e:
        return 'raised', type(e), str(e)


def ordered(value):
    """Validation output with dict order made visible (equality alone ignores it)."""
    if isinstance(value, tuple):
        return tuple(ordered(item) for item in value)
    if isinstance(value, ValidationResult):
        return value, list(value.line_issues.items())
    if isinstance(value, ParsedIni):
        return value, list(value.sections.items())
    return value


class ValidationEquivalenceTests(unittest.TestCase):
    def test_validate_file_text_matches_previous_validation(self):
        for config in CONFIGS:
            validator = make_validator(config)
            for index, data in enumerate(all_inputs()):
                with self.subTest(config=config, input=index):
                    def previous():
                        lines = data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n').splitlines()
                        return reference_validate_ini(validator, lines)

                    def current():
                        return validator.validate_file_text(data.decode('utf-8'))
                    self.assertEqual(ordered(outcome(current)), ordered(outcome(previous)))

    def test_validate_ini_and_first_pass_match_previous_code_on_any_lines(self):
        for config in CONFIGS:
            validator = make_validator(config)
            for index, data in enumerate(all_inputs()):
                try:
                    text = data.decode('utf-8')
                except UnicodeDecodeError:
                    continue
                universal = text.replace('\r\n', '\n').replace('\r', '\n')
                # Lines as validate_folder makes them, plus lines that still hold their newline
                for lines in (universal.splitlines(), universal.splitlines(keepends=True), text.split('\n')):
                    with self.subTest(config=config, input=index):
                        self.assertEqual(ordered(outcome(validator.validate_ini, list(lines))),
                                         ordered(outcome(reference_validate_ini, validator, list(lines))))
                        self.assertEqual(ordered(outcome(validator.validate_ini_text, list(lines))),
                                         ordered(outcome(reference_validate_ini_text, validator, list(lines))))

    def test_settings_changed_after_first_use_are_followed(self):
        validator = make_validator('zzmi')
        text = '[TextureOverrideA]\ncheckTextureOverride = ib\n'
        self.assertEqual(validator.validate_file_text(text), (ValidationResult(), None))
        validator.unwanted_triggers = {'ib'}
        validator.d3dx_ini_keywords = {'[texture'}
        self.assertEqual(validator.validate_file_text(text),
                         reference_validate_ini(validator, text.splitlines()))
        validator.d3dx_ini_keywords = set()
        self.assertEqual(ordered(validator.validate_file_text(text)),
                         ordered(reference_validate_ini(validator, text.splitlines())))

    def test_readers_match_previous_readers(self):
        with tempfile.TemporaryDirectory() as temp:
            for index, data in enumerate(all_inputs() + [b'\n' * 40000 + b'namespace = deep\n',
                                                         b'\r' * 20000 + b'\xff\n', 'é'.encode() * 9000]):
                path = Path(temp) / f'{index}.ini'
                path.write_bytes(data)
                with self.subTest(input=index):
                    self.assertEqual(outcome(mod_manager.read_ini_text, path),
                                     outcome(reference_read_ini_text, path))
                    # Tiny chunks split lines and UTF-8 sequences; on long inputs both readers would crawl
                    for chunk_size in (1, 2, 3, 7, 16384) if len(data) < 4096 else (4093, 16384):
                        self.assertEqual(outcome(mod_manager.read_first_ini_line, path, chunk_size),
                                         outcome(reference_read_first_ini_line, path, chunk_size))
                        self.assertEqual(outcome(mod_manager.read_first_ini_line, str(path), chunk_size),
                                         outcome(reference_read_first_ini_line, path, chunk_size))


# File times set in both trees (before the first launch, and for files changed before the second)
FIXED_NS = (1_700_000_000_000_000_000, 1_800_000_000_000_000_000)
FIXED_TIMES = {ns / 1e9 for ns in FIXED_NS}


class OptimizerRunEquivalenceTests(unittest.TestCase):
    """A whole optimizer run (writes enabled) leaves the same files and returns the same counts."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        if os.name != 'nt':
            # Overwriting files goes through a Windows-only read-only attribute check
            patcher = mock.patch.object(Paths, 'is_read_only', lambda path: False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build_tree(self, root: Path):
        rng = random.Random(77)
        files = {'Mods/standalone.ini': EDGE_CASES[14], 'Mods/Rogue/d3dx.ini': EDGE_CASES[3],
                 'Mods/Rogue2/sub/mod.ini': EDGE_CASES[10], 'Mods/Glow/mod.ini': EDGE_CASES[17],
                 'Mods/Glow/Parts/vscheck.ini': EDGE_CASES[14], 'Mods/Broken/mod.ini': EDGE_CASES[26],
                 'Mods/Lib/ORFix.ini': b'; lib\r\nnamespace = global\\ORFix\r\n[CommandListX]\r\n',
                 'Mods/DISABLED Old/mod.ini': EDGE_CASES[14], 'Mods/Long/mod.ini': EDGE_CASES[27],
                 'Core/ZZMI/Libraries/ORFix/ORFix.ini': b'namespace = global\\ORFix\n'}
        for index in range(40):
            files[f'Mods/Mod{index:02d}/mod.ini'] = random_ini(rng)
            files[f'Mods/Mod{index:02d}/Parts/part.ini'] = random_ini(rng)
        for relative, data in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            # Same times in both trees, so the optimizer caches compare equal
            os.utime(path, ns=(FIXED_NS[0], FIXED_NS[0]))

    def run_optimizer(self, root: Path, importer: str, reference: bool):
        config = SimpleNamespace(Launcher=SimpleNamespace(active_importer=importer),
                                 Active=SimpleNamespace(Importer=SimpleNamespace(importer_path=root)))

        def answer(event, **kwargs):
            # Disable everything offered (checkbox lists get every box ticked)
            options = getattr(event, 'checkbox_options', None)
            return (True, [True] * len(options)) if options else True

        logged = []
        patches = [mock.patch.object(mod_manager, 'Config', config), mock.patch.object(Events, 'Call', answer),
                   mock.patch.object(mod_manager.log, 'exception',
                                     lambda message, *a, **k: logged.append(message.replace(str(root), '<root>')))]
        if reference:
            patches += [mock.patch.object(mod_manager.IniValidator, 'validate_folder', reference_validate_folder),
                        mock.patch.object(mod_manager.IniValidator, 'validate_ini', reference_validate_ini),
                        mock.patch.object(mod_manager.IniValidator, 'index_namespaces', reference_index_namespaces)]
        for patcher in patches:
            patcher.start()
        try:
            result = outcome(mod_manager.ModManager().optimize_mods_folder, root / 'Mods', root / 'cache.json',
                             False, True, False, ['DISABLED*'])
            return result, logged
        finally:
            for patcher in reversed(patches):
                patcher.stop()

    @staticmethod
    def snapshot(root: Path):
        result = {}
        for path in sorted(root.rglob('*')):
            if path.is_file():
                data = path.read_bytes()
                if path.name == 'cache.json':
                    # Paths relative to the tree; a file the run wrote is cached with the time of the write
                    cache = {}
                    for key, mtime in json.loads(data).items():
                        cached = Path(key)
                        if mtime not in FIXED_TIMES:
                            mtime = 'current' if cached.exists() and cached.stat().st_mtime == mtime else 'written'
                        cache[cached.relative_to(root.resolve()).as_posix()] = mtime
                    data = cache
                result[path.relative_to(root).as_posix()] = data
        return result

    def test_optimizer_runs_leave_identical_files(self):
        for importer in ('WWMI', 'EFMI', 'ZZMI'):
            with self.subTest(importer=importer):
                previous, current = self.base / importer / 'previous', self.base / importer / 'current'
                for root in (previous, current):
                    self.build_tree(root)
                for run in range(2):
                    expected = self.run_optimizer(previous, importer, reference=True)
                    got = self.run_optimizer(current, importer, reference=False)
                    self.assertEqual(got, expected, run)
                    self.assertEqual(self.snapshot(current), self.snapshot(previous), run)
                    # Change some files between launches: only those are validated again
                    for root in (previous, current):
                        for path in sorted((root / 'Mods').rglob('part.ini'))[:5]:
                            path.write_bytes(path.read_bytes() + b'\n[ShaderRegexNew]\ncheckTextureOverride = ib\n')
                            os.utime(path, ns=(FIXED_NS[1], FIXED_NS[1]))
                shutil.rmtree(self.base / importer)


if __name__ == '__main__':
    unittest.main()
