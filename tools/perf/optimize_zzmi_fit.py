"""Read-only audit and optional separate staging for ZZMI fit buffers and LODs."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import sys


HEADER = re.compile(rb"\[([^\]]+)\]")
NAME = re.compile(rb"resource[\w.-]+", re.I)
TOKEN = re.compile(rb"(?<![\w.-])resource[\w.-]+", re.I)
SHAPE = re.compile(rb"resource(?:afresize\d+input|mfneutral[\w.-]+|bsneutral[\w.-]+)", re.I)
VB = re.compile(rb"vb0\s*=\s*(?:ref\s+)?(resource[\w.-]+)", re.I)
CS = re.compile(rb"cs-u5\s*=\s*copy\s+(resource[\w.-]+)", re.I)
SRV = re.compile(rb"cs-t1\s*=\s*ref\s+(resource[\w.-]+)", re.I)
SECTION = re.compile(r"\[([^\]]+)\]")
TAG = re.compile(r"\$(?:afr_used|afr_done)(\d+)\b|(?:resource|commandlist|customshader)afresize(\d+)(?:output)?\b")
CALL = re.compile(r"cs-u5 = copy (resource[\w.-]+)")


def code(raw: bytes):
    return raw.removeprefix(b"\xef\xbb\xbf").partition(b";")[0].strip()


def linked(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def configs(root):
    """Do not traverse disabled trees or silently ignore unreadable namespaces."""
    for child in sorted(root.iterdir()):
        if child.name.lower().startswith("disabled"):
            continue
        if linked(child):
            raise ValueError(f"Linked path in active tree: {child}")
        if child.is_dir():
            yield from configs(child)
        elif child.suffix.lower() == ".ini" and child.is_file():
            yield child


def buffer_path(root, ini, source):
    # Treat both slash styles identically, and keep inputs inside one mod.
    clean = source.replace("\\", "/")
    if clean.startswith("/") or ":" in clean or "\0" in clean or not clean.lower().endswith(".buf"):
        return None
    folder = root / ini.relative_to(root).parts[0]
    path = (ini.parent / clean).resolve()
    return path if path.is_relative_to(folder) and path.is_file() else None


@dataclass
class Index:
    root: Path
    namespaces: Counter
    external: set
    external_lods: bool = False

    @classmethod
    def scan(cls, root, files):
        index = cls(root, Counter(), set())
        pattern = re.compile(rb"\\(?:afr_used|afr_done|afresize)\d+(?:output)?\b", re.I)
        for path in files:
            raw = path.read_bytes()
            body = b"\n".join(code(line).lower() for line in raw.splitlines())
            for ns in re.findall(rb"(?m)^namespace\s*=\s*([^\n]+)", body):
                index.namespaces[ns.strip()] += 1
            for leaf in re.findall(rb"\bresource\\[^=;\r\n]+\\([\w.-]+)(?![\w.-])", body):
                index.external.add(b"resource" + leaf)
            if pattern.search(raw):
                index.external_lods = True
        return index


def share_inputs(index: Index, path: Path, data: bytes) -> tuple[bytes, list[dict]]:
    """Reuse an existing read-only position resource as the source of a separate copy."""
    if not re.search(rb"cs-u5\s*=\s*copy\s+resource", data, re.I):
        return data, []
    ns_counts, blocked = index.namespaces, index.external
    lines = data.splitlines(keepends=True)
    sections = defaultdict(list)
    uses = defaultdict(list)
    fields = defaultdict(dict)
    invalid = set(blocked)
    names = {}
    section = None
    for idx, raw in enumerate(lines):
        body = code(raw)
        if not body:
            continue
        if match := HEADER.fullmatch(body):
            section = match[1].lower()
            sections[section].append(idx)
            names[section] = match[1]
            continue
        if not section:
            if match := re.fullmatch(rb"namespace\s*=\s*(.+)", body, re.I):
                if ns_counts[match[1].lower().strip()] > 1:
                    return data, []
        if section and NAME.fullmatch(section):
            k, sep, val = body.partition(b"=")
            k = k.strip().lower()
            if not sep or k in fields[section]:
                invalid.add(section)
            fields[section][k] = val.strip()
        for token in TOKEN.findall(body):
            uses[token.lower()].append((idx, body))

    by_asset = defaultdict(dict)
    for name, spec in fields.items():
        if (name in invalid or len(sections[name]) != 1 or not uses[name] or
                set(spec) - {b"type", b"stride", b"format", b"filename"} or
                spec.get(b"type", b"").lower() != b"buffer" or spec.get(b"stride") != b"40" or
                spec.get(b"format", b"r32_float").lower() != b"r32_float"):
            continue
        source = spec.get(b"filename", b"")
        if not source.isascii() or not source.lower().endswith(b".buf"):
            continue
        asset = buffer_path(index.root, path, source.decode('ascii'))
        if asset is None:
            continue
        def only(pattern):
            return all((m := pattern.fullmatch(expr)) and m[1].lower() == name for _, expr in uses[name])
        if only(VB):
            by_asset[asset][name] = "vb0"
        elif b"format" in spec and only(SRV):
            by_asset[asset][name] = "cs-t1"
        elif b"format" in spec and SHAPE.fullmatch(name) and only(CS):
            by_asset[asset][name] = "copy"

    rows = []
    for asset, candidates in by_asset.items():
        original = [k for k, v in candidates.items() if v != "copy"]
        neutral = [k for k, v in candidates.items() if v == "copy"]
        if len(original) != 1 or len(neutral) != 1:
            continue
        base, extra = original[0], neutral[0]
        size = asset.stat().st_size
        if not size or size % 40:
            continue
        if b"format" not in fields[base]:
            header = sections[base][0]
            end = b"\r\n" if lines[header].endswith(b"\r\n") else b"\n"
            lines[header] += b"format = R32_FLOAT" + end
        for idx, body in uses[extra]:
            raw = lines[idx]
            start = raw.index(body) + CS.fullmatch(body).start(1)
            assert raw[start:start+len(extra)].lower() == extra
            lines[idx] = raw[:start] + names[base] + raw[start+len(extra):]
            assert CS.fullmatch(code(lines[idx]))[1] == names[base]
        rows.append(dict(asset=asset.relative_to(index.root).as_posix(), bytes=size,
                         source=names[base].decode('ascii'), previous=names[extra].decode('ascii'),
                         uses=len(uses[extra]), slot=candidates[base],
                         sha256=sha256(asset.read_bytes()).hexdigest()))
    return b"".join(lines), rows


def share_lods(index: Index, ini: Path, data: bytes) -> tuple[bytes, list[dict]]:
    """Consolidate only matching generated fit chains, preserving draws and fallbacks."""
    if b"$afr_done" not in data.lower() or index.external_lods:
        return data, []
    lines = data.splitlines(keepends=True)
    text = [code(row).decode('latin1').lower() for row in lines]
    sections = defaultdict(list)
    headers = defaultdict(list)
    refs = defaultdict(set)
    title = ''
    for i, line in enumerate(text):
        if not line:
            continue
        for m in TAG.finditer(line):
            refs[m[1] or m[2]].add(i)
        m = SECTION.fullmatch(line)
        if m:
            title = m[1]
            headers[title].append(i)
        else:
            sections[title].append(i)
        if line.startswith('namespace') and index.namespaces[line.partition('=')[2].strip().encode('latin1')] > 1:
            return data, []

    def body(title):
        return tuple(text[j] for j in sections[title]) if len(headers[title]) == 1 else ()

    def qualify(n):
        prefix = 'afresize'+n
        command = 'commandlist'+prefix
        shader = 'customshader'+prefix
        result = 'resource'+prefix+'output'
        commands = body(command)
        sh = body(shader)
        if len(commands)!=7 or len(sh)!=13:
            return
        m = CALL.fullmatch(commands[0])
        if not m or commands[1:] != ('run = '+shader, result+' = copy cs-u5', 'cs-u5 = null',
                                     'cs-t52 = null','cs-t53 = null','cs-t54 = null'):
            return
        src = m[1]
        source = body(src)
        if (len(source)!=4 or not {'type = buffer','stride = 40','format = r32_float'} <= set(source)
                or body(result)!=('type = buffer','stride = 40','format = r32_float')):
            return
        filename = next((code(lines[j])[11:] for j in sections[src]
                         if text[j].startswith("filename = ")), None)
        if not filename or not filename.isascii() or not src.isascii() or src.encode() in index.external:
            return
        asset = buffer_path(index.root, ini, filename.decode("ascii"))
        if asset is None or not asset.stat().st_size or asset.stat().st_size % 40:
            return
        # Any mutation or unknown use of this source excludes the entire chain.
        src_token = re.compile(r"(?<![\w.-])"+re.escape(src)+r"(?![\w.-])")
        if any(src_token.search(row) and row not in
               ('['+src+']','vb0 = '+src,'cs-u5 = copy '+src) for row in text):
            return
        match = re.fullmatch(r'x90 = \$\\characterbodysliders\\f(\d+)_0',sh[0])
        if not match:
            return
        bank = match[1]
        ns = '$\\characterbodysliders\\'
        slots = 'x90 y90 z90 w90 x91 y91 z91 w91 x92'.split()
        if sh[:9] != tuple(k+' = '+ns+'f'+bank+'_'+str(i) for i,k in enumerate(slots)):
            return
        if not re.fullmatch(r'cs = (?:\.\./)+characterbodysliders/geometry/smoothregionalfit(?:1024|256)\.hlsl',sh[9]):
            return
        if (not re.fullmatch('cs-t52 = ref resourceevbodyfield[0-9]+',sh[10]) or
                not re.fullmatch(r'dispatch = \d+, 1, 1',sh[11]) or sh[12] != 'post cs-t52 = null'):
            return
        used, done = '$afr_used'+n, '$afr_done'+n
        rev = ns+'rev'+bank
        generated = set(headers[command]+headers[shader]+headers[result]+sections[command]+sections[shader])
        erase = set(headers[command]+headers[shader]+sections[command]+sections[shader])
        def unique(indices, pattern):
            candidates = [j for j in indices if text[j] == pattern]
            if len(candidates)!=1:
                raise ValueError(pattern)
            return candidates[0]
        try:
            erase.update([unique(sections['constants'],'global '+used+' = 0'),
                          unique(sections['constants'],'global '+done+' = -1'),
                          unique(sections['present'],'post '+used+' = 0')])
            start = unique(sections['present'],'if '+used+' && '+done+' != '+rev)
            draw = unique(refs[n],used+' = 1')
            read = unique(refs[n],'vb0 = '+result)
        except ValueError:
            return
        if text[start+1:start+4]!=['run = '+command,done+' = '+rev,'endif']:
            return
        erase.update(range(start,start+4))
        if (read <= draw or read > draw+6 or
                text[read-1] != 'if '+ns+'changed'+bank+' && '+done+' >= 0' or
                text[read+1:read+4]!=['else','vb0 = '+src,'endif']):
            return
        rewrite = {read-1,read,draw}
        if refs[n] - (generated|erase|rewrite):
            return
        return (commands[0],sh,body(result)), erase, rewrite, asset

    choices = defaultdict(list)
    for n in sorted(refs,key=int):
        fit = qualify(n)
        if fit:
            signature,erase,rewrite,asset = fit
            choices[signature].append((n,erase,rewrite,asset))
    report=[]
    for signature,group in choices.items():
        if len(group)<2:
            continue
        canonical = group[0][0]
        for n,erase,rewrite,asset in group[1:]:
            for idx in erase:
                if b';' in lines[idx]:
                    lines[idx]=b';'+lines[idx].partition(b';')[2]
                else:
                    lines[idx]=b''
            for idx in rewrite:
                before = lines[idx]
                token = rb'(\$afr_(?:used|done)|resourceafresize)'+n.encode()+rb'(?=(?:output)?\b)'
                lines[idx],count = re.subn(token,lambda m:m[1]+canonical.encode(),before,count=1,flags=re.I)
                assert count==1
            report.append(dict(previous=int(n),shared=int(canonical),bytes=asset.stat().st_size,
                               asset=asset.relative_to(index.root).as_posix(),
                               signature=[signature[0],*signature[1]]))
    return b''.join(lines), report


def optimize(index, ini, data):
    shared, inputs = share_inputs(index, ini, data)
    result, lods = share_lods(index, ini, shared)
    return result, inputs, lods


def audit(mods: Path, stage: Path | None = None):
    root = mods.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected a Mods directory")
    if stage is not None:
        dest = stage.resolve()
        if dest.is_relative_to(root) or root.is_relative_to(dest):
            raise ValueError("Staging directory must be separate from Mods")
        if dest.exists() or stage.is_symlink():
            raise ValueError("Staging directory must be new")
    files = list(configs(root))
    index = Index.scan(root, files)
    changes = {}
    staged = {}
    for ini in files:
        data = ini.read_bytes()
        result, inputs, lods = optimize(index, ini, data)
        if result == data:
            continue
        if optimize(index, ini, result) != (result, [], []):
            raise ValueError(f"Unstable transformation: {ini}")
        key = ini.relative_to(root).as_posix()
        changes[key] = dict(before=sha256(data).hexdigest(), after=sha256(result).hexdigest(),
                            inputs=inputs, lods=lods)
        if stage is not None:
            staged[key] = result
    if stage is not None:
        dest.mkdir(parents=True, exist_ok=False)
        for key, result in staged.items():
            target = dest / key
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(result)
    return dict(dry_run=stage is None, scanned=len(files), changed=len(changes),
                shared_inputs=sum(len(row["inputs"]) for row in changes.values()),
                shared_lods=sum(len(row["lods"]) for row in changes.values()), files=changes)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mods", type=Path, required=True, help="Existing Mods directory to inspect")
    parser.add_argument("--stage", type=Path, help="New directory outside Mods for changed INIs only")
    args = parser.parse_args(argv)
    try:
        report = audit(args.mods, args.stage)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    json.dump(report, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
