#!/usr/bin/env python3
"""Static RISC-V labwc import check. Never executes the candidate or loads a DSO."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


def elf(path, option):
    return subprocess.check_output(
        ['readelf', '--wide', option, str(path.resolve(strict=True))],
        env={**os.environ, 'LC_ALL': 'C'}, text=True, timeout=15,
    )


def check_arch(path):
    header = elf(path, '--file-header')
    if not all(tag in header for tag in ('ELF64', 'RISC-V', 'little endian', 'double-float ABI')):
        raise ValueError(f'unexpected architecture or ABI: {path.name}')


def symbol_rows(path):
    for line in elf(path, '--dyn-syms').splitlines():
        row = line.split()
        if len(row) < 8 or not row[0].endswith(':') or row[5] not in ('DEFAULT', 'PROTECTED'):
            continue
        yield row


def symbols(path):
    entries = {row[7] for row in symbol_rows(path)
               if row[6] != 'UND' and row[4] in ('GLOBAL', 'WEAK', 'UNIQUE')}
    if not entries:
        raise ValueError(f'empty dynamic symbol set: {path.name}')
    return entries


def requirements(path):
    # Multiple providers can use the same version name. The numeric index in
    # .gnu.version_r, not the name alone, identifies the required library.
    providers = {}
    owner = None
    remaining = 0
    for line in elf(path, '--version-info').splitlines():
        header = re.search(r'\bFile:\s+(\S+)\s+Cnt:\s+(\d+)', line)
        if header:
            if remaining:
                raise ValueError('incomplete ELF provider record')
            owner, count = header.groups()
            remaining = int(count)
            continue
        entry = re.search(r'\bName:\s+(\S+)\s+Flags:.*?\bVersion:\s+(\d+)', line)
        if entry:
            version, raw_index = entry.groups()
            index = int(raw_index)
            if not owner or remaining <= 0 or index < 2 or index in providers:
                raise ValueError('ambiguous ELF version requirement')
            providers[index] = (owner, version)
            remaining -= 1
    if remaining:
        raise ValueError('incomplete ELF version requirements')
    required = set()
    for row in symbol_rows(path):
        if row[6] != 'UND' or row[4] != 'GLOBAL':
            continue
        name = row[7]
        owner = None
        if '@' in name:
            index = re.fullmatch(r'\((\d+)\)', row[8]) if len(row) == 9 else None
            if not index or int(index[1]) not in providers:
                raise ValueError('unresolved ELF version index')
            owner, version = providers[int(index[1])]
            if name.split('@', 1)[1] != version:
                raise ValueError('inconsistent ELF version name')
        elif len(row) != 8:
            raise ValueError('unexpected unversioned import fields')
        required.add((name, owner))
    if not required:
        raise ValueError('no required dynamic imports')
    return required


def fingerprint(names):
    raw = ('\n'.join(sorted(names)) + '\n').encode()
    return len(names), hashlib.sha256(raw).hexdigest()


def provided(names):
    # A default export foo@@VERSION provides both foo and foo@VERSION.
    result = set()
    for name in names:
        if '@@' in name:
            plain, version = name.split('@@', 1)
            result.update((plain, f'{plain}@{version}'))
        else:
            result.add(name)
    return result


def read_inventory(lines):
    result = {}
    for line in lines:
        name, count, digest = line.split()
        if name in result or int(count) <= 0 or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('invalid or duplicate export fingerprint')
        result[name] = int(count), digest
    return result


def inspect(program, libdir):
    check_arch(program)
    dynamic = elf(program, '--dynamic')
    if '(RPATH)' in dynamic or '(RUNPATH)' in dynamic:
        raise ValueError('unexpected search path in candidate')
    names = re.findall(r'\(NEEDED\)\s+Shared library: \[([^]]+)\]', dynamic)
    if not names or len(names) != dynamic.count('(NEEDED)'):
        raise ValueError('could not parse direct dependencies')
    exports = {}
    for name in sorted(names):
        if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._+-]*', name) or name in exports:
            raise ValueError('invalid or duplicate library name')
        library = (libdir / name).resolve(strict=True)
        if library.parent != libdir.resolve(strict=True):
            raise ValueError(f'library outside target directory: {name}')
        check_arch(library)
        exports[name] = symbols(library)
    return exports


def compare(required, exports, reference):
    if set(reference) != set(exports):
        raise ValueError('candidate and reference library sets differ')
    differences = sorted(k for k, names in exports.items() if fingerprint(names) != reference[k])
    available = {name: provided(entries) for name, entries in exports.items()}
    missing = []
    unconfirmed = []
    provider_counts = {}
    for symbol, owner in required:
        if owner is not None:
            provider_counts[owner] = provider_counts.get(owner, 0) + 1
        sources = (owner,) if owner is not None else available.keys()
        matches = [lib for lib in sources if lib in available and symbol in available[lib]]
        label = f'{owner}:{symbol}' if owner is not None else symbol
        if not matches:
            missing.append(label)
        if not any(lib not in differences for lib in matches):
            unconfirmed.append(label)
    return {
        'direct_libraries': len(exports), 'changed_export_sets': differences,
        'required_globals': len(required), 'versioned_globals': sum(provider_counts.values()),
        'versioned_by_provider': dict(sorted(provider_counts.items())),
        'missing_from_local_libraries': sorted(missing),
        'not_confirmed_by_matching_sets': sorted(unconfirmed),
    }


def verify_program(path, expected):
    if not expected or not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('expected a lowercase SHA-256 from the trusted build record')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as binary:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('candidate is not a regular file')
        if hashlib.file_digest(binary, 'sha256').hexdigest() != expected:
            raise ValueError('candidate SHA-256 mismatch')
        return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns


def preflight(program, libdir, reference, expected):
    identity = verify_program(program, expected)
    exports = inspect(program, libdir)
    report = compare(requirements(program), exports, reference)
    if verify_program(program, expected) != identity:
        raise ValueError('candidate changed during inspection')
    report['program_sha256'] = expected
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--program', required=True, type=Path)
    parser.add_argument('--libdir', required=True, type=Path)
    parser.add_argument('--reference', type=Path, help='compare to a trusted board inventory rather than print one')
    parser.add_argument('--program-sha256', help='required with --reference; use the independent build record')
    args = parser.parse_args()
    if (args.reference is None) != (args.program_sha256 is None):
        parser.error('--reference and --program-sha256 must be provided together')
    try:
        if args.reference is None:
            for name, entries in inspect(args.program, args.libdir).items():
                print(name, *fingerprint(entries))
            return 0
        with args.reference.open(encoding='ascii') as source:
            reference = read_inventory(source)
        report = preflight(args.program, args.libdir, reference, args.program_sha256)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return int(bool(report['changed_export_sets'] or report['not_confirmed_by_matching_sets']))


if __name__ == '__main__':
    raise SystemExit(main())
