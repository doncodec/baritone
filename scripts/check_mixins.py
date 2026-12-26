#!/usr/bin/env python3
"""Checks every mixin hook against the real Minecraft classes, without launching the game."""
import glob, os, re, subprocess, zipfile

MIXINS = 'src/launch/java/baritone/launch/mixins'
INJECTORS = r'@(Inject|Redirect|ModifyArgs?|ModifyVariable|ModifyConstant|WrapOperation|WrapWithCondition)\s*\('


def find_jar():
    version = re.search(r'minecraft_version=(\S+)', open('gradle.properties').read()).group(1)
    jars = []
    for root in ('.', os.path.expanduser('~/.gradle')):
        for path in glob.glob(root + '/**/*.jar', recursive=True):
            if version not in path:
                continue
            try:
                names = set(zipfile.ZipFile(path).namelist())
            except Exception:
                continue
            if {'net/minecraft/client/Minecraft.class', 'net/minecraft/world/entity/Entity.class'} <= names:
                jars.append(path)
    if not jars:
        raise SystemExit('CHECK FAILED: no Minecraft jar found')
    return max(jars, key=os.path.getsize)


def strip_comments(src):
    return re.sub(r'("(?:\\.|[^"\\\n])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or ' ', src, flags=re.S)


def balanced(src, start):
    depth, i, quoted = 1, start, False
    while depth:
        c = src[i]
        if c == '"' and src[i - 1] != '\\':
            quoted = not quoted
        elif not quoted:
            depth += {'(': 1, ')': -1}.get(c, 0)
        i += 1
    return src[start:i - 1], i


def resolve(name, imports):
    head, *rest = name.split('.')
    return '$'.join([imports.get(head, head)] + rest)


cache = {}


def load(jar, cls):
    """Returns {(member name, descriptor): [references inside it]} or None."""
    if cls not in cache:
        out = subprocess.run(['javap', '-p', '-c', '-s', '-cp', jar, cls], capture_output=True, text=True)
        if out.returncode:
            cache[cls] = None
            return None
        members, decl, cur = {}, None, None
        for line in out.stdout.splitlines():
            if re.match(r'^  \S.*;$', line):
                decl, cur = line.strip(), None
            elif line.strip().startswith('descriptor:') and decl:
                if decl == 'static {};':
                    name = '<clinit>'
                elif '(' in decl:
                    name = decl.split('(')[0].split()[-1]
                    if name.replace('$', '.') == cls.replace('$', '.') or name.split('<')[0] == cls:
                        name = '<init>'
                else:
                    name = decl.rstrip(';').split()[-1]
                cur = members.setdefault((name, line.split('descriptor:')[1].strip()), [])
                decl = None
            elif cur is not None:
                m = re.search(r'// (?:Method|InterfaceMethod|Field) (.+)$', line)
                if m:
                    ref = m.group(1).replace('"', '')
                    owner, _, rest = ref.rpartition('.') if '.' in ref.split(':')[0] else ('', '', ref)
                    name, _, desc = rest.partition(':')
                    cur.append((owner or cls.replace('.', '/'), name, desc))
        cache[cls] = members
    return cache[cls]


PRIMITIVES = dict(zip('BCDFIJSZV', 'byte char double float int long short boolean void'.split()))


def types_of(desc):
    """'(ILa/b/C$D;)V' -> ['int', 'D', 'void']"""
    out = []
    for arrays, name, prim in re.findall(r'(\[*)(?:L([^;]+);|([BCDFIJSZV]))', desc):
        out.append((PRIMITIVES[prim] if prim else re.split(r'[/$]', name)[-1]) + '[]' * len(arrays))
    return out


def simple(type_name):
    while '<' in type_name:
        type_name = re.sub(r'<[^<>]*>', '', type_name)
    return type_name.strip().split('.')[-1]


def params_of(text):
    while '<' in text:
        text = re.sub(r'<[^<>]*>', '', text)
    text = re.sub(r'@[\w.]+(\([^)]*\))?', '', text)
    return [simple(p.split()[-2]) for p in text.split(',') if len(p.split()) > 1]


def same(java, real):
    return len(java) == len(real) and all(j == r or re.fullmatch(r'[A-Z]', j) for j, r in zip(java, real))


def parse_target(t):
    m = re.match(r'^L([^;]+);\.?(.*)$', t)
    if m:
        owner, rest = m.groups()
    elif '.' in t:
        owner, rest = t.split('.', 1)
    else:
        return None
    if '(' in rest:
        i = rest.index('(')
        return owner, rest[:i], rest[i:]
    if ':' in rest:
        return (owner,) + tuple(rest.split(':', 1))
    return (owner, rest, None) if rest else None


def main():
    jar = find_jar()
    print('Using', jar)
    problems, checked = [], 0
    for path in sorted(glob.glob(MIXINS + '/*.java')):
        file = os.path.basename(path)[:-5]
        src = strip_comments(open(path).read())
        imports = {n.split('.')[-1]: n for n in re.findall(r'^import ([\w.]+);', src, re.M)}
        head = re.search(r'@Mixin\s*\(([^)]*)\)', src)
        if not head:
            continue
        literal = re.search(r'"([^"]+)"', head.group(1))
        cls = literal.group(1) if literal else resolve(re.search(r'([\w.]+)\.class', head.group(1)).group(1), imports)
        members = load(jar, cls)
        if members is None:
            problems.append(f'{file}: CLASS MISSING {cls}')
            continue
        names = {n for n, _ in members}

        def similar(name):
            key = re.sub(r'^(handle|update|get|is|set)', '', name)[:6].lower()
            return sorted(f'{n}{d}' for n, d in members if key in n.lower())[:15]

        for m in re.finditer(r'@Shadow\b|@(Accessor|Invoker)\b(?:\s*\(\s*"(\w+)"\s*\))?', src):
            rest = re.sub(r'^(\s*@[\w.]+(\([^)]*\))?)*', '', src[m.end():])
            decl = re.split(r'[;{=]', rest, maxsplit=1)[0]
            method = '(' in decl
            name = re.findall(r'[\w$]+', decl.split('(')[0])[-1]
            if m.group(1):
                name = m.group(2) or re.sub(r'^(invoke|call|get|set|is)', '', name)
                name = name[0].lower() + name[1:]
            checked += 1
            descs = [d for n, d in members if n == name]
            if not descs:
                problems.append(f'{file}: SHADOW MISSING {cls}.{name}{"()" if method else ""} similar={similar(name)}')
                continue
            if m.group(1) == 'Accessor':
                continue
            flat = decl
            while '<' in flat:
                flat = re.sub(r'<[^<>]*>', '', flat)
            tokens = flat.split('(')[0].split()
            declared = simple(tokens[-2]) if len(tokens) > 1 else ''
            if method:
                args = params_of(rest[rest.index('(') + 1:balanced(rest, rest.index('(') + 1)[1] - 1])
                ok = any(same(args + [declared], types_of(d)) for d in descs)
            else:
                ok = any('(' not in d and same([declared], types_of(d)) for d in descs)
            if not ok:
                problems.append(f'{file}: SHADOW TYPE WRONG {cls}.{name} real={descs}')

        groups = {}
        for m in re.finditer(INJECTORS, src):
            body, end = balanced(src, m.end())
            trailer = re.match(r'(\s*@[\w.]+(\([^)]*\))?)*', src[end:]).group(0)
            before = src[max(0, m.start() - 120):m.start()].split('}')[-1]
            group = re.search(r'@Group\s*\(\s*name\s*=\s*"(\w+)"', trailer + before)
            selector = re.search(r'method\s*=\s*(\{[^}]*\}|"[^"]*")', body)
            if not selector:
                continue
            found, errors = False, []
            for sel in re.findall(r'"([^"]*)"', selector.group(1)):
                name, _, desc = sel.partition('(')
                hits = [(k, v) for k, v in members.items() if k[0] == name and (not desc or k[1] == '(' + desc)]
                if not hits:
                    errors.append(f'{file}: METHOD MISSING {cls}.{sel} similar={similar(name)}')
                    continue
                refs = [r for _, v in hits for r in v]
                if m.group(1) == 'Inject' and 'locals' not in body:
                    after = src[end + len(trailer):]
                    head_end = after.index('(') + 1
                    params = params_of(balanced(after, head_end)[0])
                    at = next((i for i, p in enumerate(params) if p.startswith('CallbackInfo')), None)
                    if at is not None:
                        real = [types_of(k[1]) for k, _ in hits]
                        returns = params[at] == 'CallbackInfoReturnable'
                        if not any((at == 0 or same(params[:at], r[:-1])) and returns == (r[-1] != 'void') for r in real):
                            errors.append(f'{file}: HANDLER SIGNATURE WRONG for {sel}: ours={params} real={[k[1] for k, _ in hits]}')
                            continue
                targets = [p for p in (parse_target(t) for t in re.findall(r'target\s*=\s*"([^"]*)"', body)) if p]
                missing = [t for t in targets if not any(
                    r[0] == t[0] and r[1] == t[1] and (t[2] is None or r[2] == t[2]) for r in refs)]
                if missing:
                    seen = sorted({f'{o.split("/")[-1]}.{n}:{d}' for o, n, d in refs})
                    errors.append(f'{file}: CALL MISSING in {sel}: {missing}\n    calls there now: {seen[:90]}')
                else:
                    found = True
            checked += 1
            if group:
                state = groups.setdefault(group.group(1), [False, []])
                state[0] |= found
                state[1] += errors
            elif 'require = 0' not in body:
                problems += errors
        for found, errors in groups.values():
            if not found:
                problems += errors

    print(f'Checked {checked} hooks, {len(problems)} problems')
    for p in problems:
        print('PROBLEM', p)


if __name__ == '__main__':
    main()
