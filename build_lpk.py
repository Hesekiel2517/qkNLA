#!/usr/bin/env python3
"""Build the Modo kit package (.lpk) from the repository root.

    python3 build_lpk.py            -> dist/qknla_<version>.lpk

Every .py file is byte-compiled first; the build aborts on a syntax error.
"""
import os
import py_compile
import re
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
KIT = ROOT
SKIP_DIRS = {'.git', '.pytest_cache', '__pycache__', 'tests', 'docs', 'examples', 'dist'}
SKIP_FILES = {'build_lpk.py', '.gitignore'}
KIT_NAME = 'qknla'


def version():
    src = open(os.path.join(KIT, 'qknla', '__init__.py'), encoding='utf-8').read()
    return re.search(r"__version__\s*=\s*'([^']+)'", src).group(1)


def kit_files():
    out = []
    for base, dirs, files in os.walk(KIT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(('.pyc', '.DS_Store')) or f == 'index.xml' or f in SKIP_FILES:
                continue
            full = os.path.join(base, f)
            out.append(os.path.relpath(full, KIT).replace(os.sep, '/'))
    return out


def main():
    ver = version()
    cfg = open(os.path.join(KIT, 'index.cfg'), encoding='utf-8').read()
    if 'version="%s"' % ver not in cfg:
        raise SystemExit('index.cfg version does not match __version__ %s' % ver)

    files = kit_files()
    for rel in files:
        if rel.endswith('.py'):
            py_compile.compile(os.path.join(KIT, rel), doraise=True)

    lines = ['<?xml version="1.0" encoding="utf-8"?>',
             '<package version="1300">',
             '  <kit name="%s" restart="YES">' % KIT_NAME]
    for rel in files:
        lines.append('    <source target="%s/%s">%s</source>' % (KIT_NAME, rel, rel))
    lines += ['  </kit>', '</package>', '']
    manifest = '\n'.join(lines)

    os.makedirs(os.path.join(ROOT, 'dist'), exist_ok=True)
    out = os.path.join(ROOT, 'dist', 'qknla_%s.lpk' % ver.replace('.', '_'))
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('index.xml', manifest)
        for rel in files:
            z.write(os.path.join(KIT, rel), rel)
    print('built %s (%d files)' % (out, len(files) + 1))


if __name__ == '__main__':
    main()
