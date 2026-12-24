#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (c) 2026 Huawei Device Co., Ltd.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Seal source timestamps and reuse a snapshot at its original logical root.

This tool never rewrites Ninja hashes/deps or pretends missing outputs exist.
Transfer out/ with nanosecond mtimes, symlinks and both Ninja state files intact.
"""
import argparse
import base64
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from functools import partial
from types import SimpleNamespace
import multiprocessing
import threading
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import struct
import sys
import time
import stat as stat_module
import uuid
import zlib

LEGACY_MANIFEST = 'out/incremental_workspace.json'
MANIFEST = LEGACY_MANIFEST
PHYSICAL_ROOT_ENV = 'OHOS_INCREMENTAL_PHYSICAL_ROOT'
VERIFIED_RUN_ENV = 'OHOS_INCREMENTAL_VERIFIED_RUN'
DEPFILE_INPUTS_VERSION = 1
ACTIVE_POLICY = None
ACTIVE_ROOT = None
_TOOL_PROOFS = {}
_TOOL_PROOF_ROOT = None
FINGERPRINT_BATCH_SIZE = 128
DIRECTORY_PARALLEL_MIN = 8192
NINJA_DEPS_INDEX_LIMIT = 32 * 1024 * 1024


def request_build_dir(root, request):
    if ACTIVE_POLICY is not None:
        return root / ACTIVE_POLICY['build_dir']
    return root / 'out' / request.product_name.split('@', 1)[0]


def restore_state_path(root):
    return (root / MANIFEST).with_name('incremental_workspace.restore-state.json')


def activate_product_policy(root, arguments=None):
    global MANIFEST, ACTIVE_POLICY, ACTIVE_ROOT
    try:
        from . import incremental_product_policy as policy
    except ImportError:
        import incremental_product_policy as policy
    if arguments is None:
        inherited = json.loads(os.environ.get(policy.CONTEXT, '{}'))
        name = inherited.get('product')
        if not name:
            raise ValueError('Mapped workspace entry requires a selected enabled product')
        arguments = ['--product-name', name+'@'+inherited['company']]
    data = policy.resolve(root, arguments)
    if not data['enabled']:
        ACTIVE_POLICY = None
        ACTIVE_ROOT = None
        MANIFEST = LEGACY_MANIFEST
        return False
    ACTIVE_POLICY = data
    ACTIVE_ROOT = root
    MANIFEST = str(Path(data['build_dir'])/'incremental_workspace.json')
    os.environ[policy.CONTEXT] = json.dumps(data, separators=(',', ':'))
    os.environ[policy.ENTERED_POLICY] = data['key']
    return True


def read_build_baseline(root):
    destination = root / MANIFEST
    if destination.exists():
        data = json.loads(destination.read_text())
        if data.get('version') != 1:
            raise ValueError('Unsupported manifest version')
        if ACTIVE_POLICY is not None:
            try:
                from .incremental_product_policy import baseline_policy
            except ImportError:
                from incremental_product_policy import baseline_policy
            if (data.get('workspace_policy') != baseline_policy(ACTIVE_POLICY)
                    or data.get('build_dir') != ACTIVE_POLICY['build_dir']):
                phase('ignoring baseline for another product or workspace policy')
                return None
        return data
    # Only enabled, matching products may import an old global v1 baseline.
    # Keep the old file intact for rollback and never inspect it when disabled.
    if ACTIVE_POLICY is not None:
        legacy = root / 'out/incremental_workspace.json'
        if legacy.is_file():
            data = json.loads(legacy.read_text())
            build = root / ACTIVE_POLICY['build_dir']
            args = build / 'args.gn'
            match = re.search(r'^product_name\s*=\s*"([^"\n]+)"', args.read_text(), re.M) if args.is_file() else None
            if (data.get('version') == 1 and data.get('build_dir') == ACTIVE_POLICY['build_dir']
                    and match and match[1] == ACTIVE_POLICY['product']
                    and data.get('graph_identity', {}).get('args') == graph_identity(build).get('args')):
                phase('importing matching legacy baseline for '+ACTIVE_POLICY['product'])
                write_manifest(destination, data)
                return json.loads(destination.read_text())
    return None


def phase(message, started=None):
    if started is not None:
        message += f' elapsed_s={time.perf_counter() - started:.3f}'
    print(f'incremental workspace: {message}', flush=True)


def instance_identity(root):
    stat = root.stat()
    return {'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'device': stat.st_dev, 'inode': stat.st_ino}


def workspace_directory_changed(root, previous):
    """Return True when the baseline belongs to another workspace"""
    if previous.get('canonical_root') != str(root):
        return True
    origin = previous.get('origin_instance') or {}
    stat = root.stat()
    return origin.get('device') != stat.st_dev or origin.get('inode') != stat.st_ino


def graph_identity(build):
    result = {}
    for name in ('build.ninja', 'build.ninja.d', 'toolchain.ninja', '.ninja_deps'):
        path = build / name
        if path.exists():
            stat = path.stat()
            result[name] = [stat.st_size, stat.st_mtime_ns]
    args = (build / 'args.gn').read_text() if (build / 'args.gn').exists() else ''
    args = re.sub(r'^ohos_build_(?:time|datetime)\s*=.*\n?', '', args, flags=re.M)
    result['args'] = hashlib.sha256(args.encode()).hexdigest()
    return result


def write_manifest(path, data):
    if ACTIVE_POLICY is not None and path == ACTIVE_ROOT / MANIFEST:
        try:
            from .incremental_product_policy import baseline_policy
        except ImportError:
            from incremental_product_policy import baseline_policy
        data = dict(data, workspace_policy=baseline_policy(ACTIVE_POLICY))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f'.{os.getpid()}.tmp')
    try:
        temporary.write_text(json.dumps(data, separators=(',', ':')) + '\n')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def build_request(arguments):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--product-name')
    parser.add_argument('--build-target', action='append', default=[])
    parser.add_argument('--build-only-gn', action='store_true')
    parser.add_argument('--build-only-load', action='store_true')
    request, _ = parser.parse_known_args(arguments)
    return request


def legacy_source_root(root, build):
    """Recover a legacy root even if HB has already refreshed ohos_config.json.

    Require the source and binary CMake roots to agree with this imported
    flatbuffers cache. Do not infer a workspace from an arbitrary CMake path.
    """
    candidates = {}
    suffix = os.path.join(os.sep, 'third_party', 'flatbuffers')
    try:
        entries = list(build.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        entries = []
    for directory in entries:
        # pathlib's directory-only glob can stat every entry before checking
        # its name, including unrelated src links into an unavailable CI root.
        if not directory.name.startswith('clang_'):
            continue
        cache = directory / 'third_party/flatbuffers/CMakeCache.txt'
        if not cache.is_file():
            continue
        fields = dict(re.findall(
            r'^(CMAKE_HOME_DIRECTORY|CMAKE_CACHEFILE_DIR):INTERNAL=(.*)$',
            cache.read_text(errors='replace'), re.M))
        source = fields.get('CMAKE_HOME_DIRECTORY', '').rstrip('/')
        binary = fields.get('CMAKE_CACHEFILE_DIR', '').rstrip('/')
        if not source.endswith(suffix):
            continue
        canonical = Path(source[:-len(suffix)])
        expected = canonical / cache.parent.relative_to(root)
        if canonical.is_absolute() and canonical != Path('/') and binary == str(expected):
            candidates[canonical] = str(cache.relative_to(root))
    if len(candidates) == 1:
        canonical = next(iter(candidates))
        return canonical, candidates[canonical]
    config = root / 'out/ohos_config.json'
    if config.is_file():
        stored = json.loads(config.read_text()).get('root_path')
        if isinstance(stored, str) and Path(stored).is_absolute():
            return Path(stored), 'out/ohos_config.json'
    return None, None


def prepare_build(root, arguments):
    destination = root / MANIFEST
    data = read_build_baseline(root)
    request = build_request(arguments)
    if request.product_name:
        build = request_build_dir(root, request)
        canonical, evidence = legacy_source_root(root, build)
        cache_evidence = evidence is not None and evidence.endswith('/CMakeCache.txt')
        mismatch = (data is not None and cache_evidence
                    and canonical != Path(data['canonical_root']))
        legacy = (data is None and canonical is not None and canonical != root
                  and (cache_evidence or (build / 'build.ninja').is_file()))
        if mismatch or legacy:
            if mismatch:
                print(f'incremental workspace: manifest root {data["canonical_root"]} '
                      f'disagrees with CMake root {canonical} from {evidence}', flush=True)
            # A conflicting manifest cannot supply fingerprints for this cache.
            # Recover paths without claiming that unknown input times are safe.
            print(f'incremental workspace: legacy root {canonical} from {evidence}; '
                  'source timestamp fingerprints are unavailable', flush=True)
            data = {'version': 1, 'canonical_root': str(canonical),
                    'build_dir': str(build.relative_to(root)), 'target': 'make_all',
                    'files': {}, 'tools': {}, 'automatic': True, 'unsealed': True}
            args = (build / 'args.gn').read_text() if (build / 'args.gn').is_file() else ''
            for name, field in (('ohos_build_time', 'build_time'),
                                ('ohos_build_datetime', 'build_datetime')):
                match = re.search(rf'^{name}\s*=\s*(.*)$', args, re.M)
                data[field] = match[1].strip('"') if match else ''
            write_manifest(destination, data)
    if data is None:
        return
    if (data.get('automatic') and Path(data['canonical_root']) == root
            and data.get('origin_instance') == instance_identity(root)):
        pending = data.get('pending_retained_inputs', [])
        if pending:
            # A module build cannot acknowledge an unbuilt edit elsewhere.
            # Check just those retained inputs before the next local Ninja run.
            restore(root, dict(data, files={name: data['files'][name] for name in pending}))
        print(f'incremental workspace: in-place build at {root}', flush=True)
        # Use the same product-scoped timestamps as the relocation entry. The
        # guarded shell re-entry below binds these values to its direct HB
        # child, without repeating transferred-input restore on a local build.
        os.environ['OHOS_INCREMENTAL_BUILD_TIME'] = data.get('build_time', '')
        os.environ['OHOS_INCREMENTAL_BUILD_DATETIME'] = data.get('build_datetime', '')
        return
    enter(root, data, ['bash', './build.sh', *arguments])


def only_optional_probe_executed(build):
    log = build / 'build.log'
    if not log.is_file():
        return False
    text = log.read_text(errors='replace')
    if 'Excuting ninja command:' not in text:
        return False
    text = re.sub(r'\x1b\[[0-9;]*m', '', text.rsplit('Excuting ninja command:', 1)[1])
    steps = re.findall(r'^(?:\[[^\]\n]+\]\s*)*\[\d+/\d+\]\s+(.+)$', text, re.M)
    return all(description.startswith('ACTION //build/ohos/images:phone_eng_chipset_image(')
               for description in steps)


def depfile_directories_changed(previous, current):
    if previous.keys() != current.keys():
        return True
    for name, record in current.items():
        old = previous[name]
        if record is old:
            continue
        # Sealing/report files continuously change these directory timestamps.
        # Keep rescanning their actual membership; metadata alone need not
        # rewrite the complete, otherwise unchanged dependency inventory.
        if name not in ('.', 'packages'):
            return True
        if record['children'] != old['children'] or record['depfiles'] != old['depfiles']:
            return True
    return False


def refresh_unchanged_index(root, build, previous, cache):
    """Validate an unchanged complete inventory without reparsing its rules.

    Full stat identities are reusable only on the same filesystem instance.
    New/deleted depfiles, changed subgraphs, missing inputs and changed tools
    fall back to the indexed collector; source-only and legacy mtimes never
    establish an unchanged snapshot by themselves.
    """
    instance = instance_identity(root)
    if (not all(cache.get('instance', {}).get(key) == value for key, value in instance.items())
            or not cache.get('graph') or not cache.get('closure')
            or 'deps_content_sha256' not in cache
            or cache.get('depfile_cache_format') != DEPFILE_CACHE_FORMAT
            or previous.get('depfile_inputs_version') != DEPFILE_INPUTS_VERSION):
        return False
    identity = graph_identity(build)
    if previous.get('graph_identity', {}).get('args') != identity.get('args'):
        return False
    try:
        records = previous['files'].items()
        if previous.get('pending_retained_inputs'):
            pending = set(previous['pending_retained_inputs'])
            # Preserve these old fingerprints until their own targets build.
            records = ((name, record) for name, record in records if name not in pending)
        for name, record in records:
            if file_signature(os.stat(os.path.join(root, name))) != record.get('stat'):
                return False
        for name, record in cache['graph'].items():
            if file_signature(os.stat(os.path.join(build, name))) != record.get('stat'):
                return False
        deps = build / '.ninja_deps'
        deps_signature = ninja_deps_signature(build)
        if (digest(deps) if deps_signature is not None else None) != cache.get('deps_sha256'):
            return False
        check_ninja_deps_snapshot(build, deps_signature, cache.get("deps_sha256"))
        seen, directories, changed_depfiles = set(), {}, {}
        for path in depfile_inventory(build, cache.get('directories'), local=True,
                                      directory_index=directories):
            name = str(path.relative_to(build))
            record = cache['depfiles'].get(name)
            if record is None:
                return False
            signature = file_signature(path.stat())
            if signature != record.get('stat'):
                content, signature = stable_bytes(path)
                if hashlib.sha256(content).hexdigest() != record['sha256']:
                    return False
                changed_depfiles[name] = {**record, 'stat': signature}
            seen.add(name)
        if seen != cache['depfiles'].keys():
            return False
        # Resolve the complete input candidate set as well: a previously absent
        # optional input or a changed symlink must not evade the source check.
        paths = set(cache['ninja_inputs']) | set(cache['ninja_deps'])
        paths.update(cache['closure']['extra_inputs'])
        depfile = build / 'build.ninja.d'
        if depfile.is_file():
            for _, values in depfile_rules(depfile.read_text()):
                paths.update(values)
        files = fingerprint_inputs(root, build, paths, previous['files'], local=True)
        if previous.get('retained_input_count'):
            files = {**previous['files'], **files}
        if files != previous['files'] or tool_identities(root) != previous.get('tools'):
            return False
    except (FileNotFoundError, NotADirectoryError):
        return False
    check_ninja_deps_snapshot(build, deps_signature, cache.get("deps_sha256"))
    original_manifest = previous
    previous = dict(previous)
    directory_changes = depfile_directories_changed(cache.get('directories', {}), directories)
    if changed_depfiles or directory_changes:
        # Publish metadata only after every source, graph, dependency and tool
        # check above succeeds. A crash between these two atomic replacements
        # makes the old manifest reject the new generation and safely recapture.
        cache = dict(cache, generation=uuid.uuid4().hex, directories=directories,
                     depfiles={**cache['depfiles'], **changed_depfiles})
        write_manifest(collection_cache_path(root, build), cache)
        previous['collection_generation'] = cache['generation']
        previous['collection_sha256'] = digest(collection_cache_path(root, build))
        previous['retained_depfiles'] = dict(previous.get('retained_depfiles', {}))
        for name, record in changed_depfiles.items():
            if name in previous['retained_depfiles']:
                previous['retained_depfiles'][name] = [record['stat'][2], record['stat'][3], record['sha256']]
        phase(f'unchanged dependency metadata refreshed depfiles={len(changed_depfiles)}')
    previous['graph_identity'] = identity
    previous['origin_instance'] = instance
    args = (build / 'args.gn').read_text()
    for name, field in (('ohos_build_time', 'build_time'),
                        ('ohos_build_datetime', 'build_datetime')):
        match = re.search(rf'^{name}\s*=\s*(.*)$', args, re.M)
        previous[field] = match[1].strip('"') if match else ''
    # Missing generated outputs can be rebuilt with unchanged source inputs.
    # Preserve their new ceiling for later timestamp restoration after transfer.
    ceiling = previous.get('mtime_ceiling_ns', 0)
    log = build / '.ninja_log'
    if log.is_file():
        for line in log.read_text().splitlines():
            fields = line.split('\t')
            if len(fields) >= 3 and fields[2].isdigit():
                ceiling = max(ceiling, int(fields[2]))
    previous['mtime_ceiling_ns'] = ceiling
    check_ninja_deps_snapshot(build, deps_signature, cache.get("deps_sha256"))
    if previous != original_manifest:
        write_manifest(root / MANIFEST, previous)
    return True


def finish_build(root, arguments):
    try:
        _finish_build(root, arguments)
    finally:
        request = build_request(arguments)
        if request.product_name:
            build = request_build_dir(root, request)
            journal = verified_inputs_path(build)
            if journal is not None:
                try:
                    journal.unlink(missing_ok=True)
                except OSError as error:
                    phase(f'warning: cannot remove entry verification: {error}')


def _finish_build(root, arguments):
    started = time.perf_counter()
    request = build_request(arguments)
    if (not request.product_name or request.build_only_gn or request.build_only_load
            or not request.build_target
            or any(target.startswith('-') for target in request.build_target)):
        return
    build = request_build_dir(root, request)
    if not (build / 'build.ninja').is_file():
        raise RuntimeError('Cannot seal successful build: build.ninja is missing')
    destination = root / MANIFEST
    target = request.build_target[0] if len(request.build_target) == 1 else request.build_target
    previous = read_build_baseline(root)
    if previous is not None and not workspace_directory_changed(root, previous):
        # An incremental build keeps the existing baseline and does not publish
        # the next one. A build without a baseline, or one whose workspace
        # directory changed, publish a new baseline below.
        acknowledge_successful_baseline(root, previous)
        phase('workspace directory unchanged; existing baseline retained', started)
        return
    # Target-specific paths must be refreshed on a goal switch, but graph,
    # depfile and fingerprint caches remain usable after their normal checks.
    same_target = (previous is not None
                   and target_key(previous.get('target')) == target_key(target))
    if previous is not None and not same_target:
        phase(f'baseline target scope changed: {previous.get("target")} -> {target}; checking reusable collection cache')
    cache = load_collection_cache(root, build, previous)
    if cache is not None:
        if (same_target and not cache.get('clone_rebased')
                and refresh_unchanged_index(root, build, previous, cache)):
            acknowledge_successful_baseline(root, previous)
            phase('successful baseline refreshed (unchanged indexed inputs)', started)
            return
        phase('refreshing indexed successful build baseline')
        sealed = capture(root, build, target, True, automatic=bool(previous.get('automatic')),
                         previous=previous, cache=cache)
        acknowledge_successful_baseline(root, sealed)
        phase('successful indexed baseline refreshed', started)
        return
    if same_target and previous.get('collection_generation'):
        phase('full baseline capture reason=collection-cache-missing-or-invalid')
        sealed = capture(root, build, target, True, automatic=bool(previous.get('automatic')), previous=previous)
        acknowledge_successful_baseline(root, sealed)
        return
    identity = graph_identity(build)
    previous_graph = previous.get('graph_identity', {}) if previous else {}
    same_graph = previous_graph == identity
    complete_inputs = previous is not None and previous.get('depfile_inputs_version') == DEPFILE_INPUTS_VERSION
    reason = 'no-baseline' if previous is None else 'graph-or-dependencies-changed'
    # GN rewrites large generated graphs even on a no-op. A successful Ninja
    # invocation with no material work, unchanged arguments/deps and unchanged
    # source stamps can refresh this identity without rediscovering all inputs.
    if (not same_graph and previous_graph.get('args') == identity.get('args')
            and previous_graph.get('.ninja_deps') == identity.get('.ninja_deps')
            and only_optional_probe_executed(build)):
        same_graph = True
    if (same_target and previous.get('canonical_root') == str(root)
            and previous.get('build_dir') == str(build.relative_to(root))
            and same_graph and complete_inputs):
        unchanged = True
        for name, record in previous['files'].items():
            path = root / name
            if (not path.exists() or path.stat().st_mtime_ns != record['mtime_ns']
                    or bool(path.stat().st_mode & 0o111) != record.get('executable', bool(path.stat().st_mode & 0o111))):
                unchanged = False
                reason = f'input-state-changed:{name}'
                break
        retained = previous.get('retained_depfiles', {})
        if unchanged:
            for name, record in retained.items():
                path = build / name
                if Path(name).is_absolute() or '..' in Path(name).parts or not path.is_file():
                    unchanged = False
                else:
                    stat = path.stat()
                    if [stat.st_size, stat.st_mtime_ns] != record[:2]:
                        if digest(path) != record[2]:
                            unchanged = False
                        else:
                            retained[name] = [stat.st_size, stat.st_mtime_ns, record[2]]
                if not unchanged:
                    reason = f'retained-depfile-changed:{name}'
                    break
        if unchanged:
            previous['graph_identity'] = identity
            previous['origin_instance'] = instance_identity(root)
            args = (build / 'args.gn').read_text()
            for name, field in (('ohos_build_time', 'build_time'),
                                ('ohos_build_datetime', 'build_datetime')):
                match = re.search(rf'^{name}\s*=\s*(.*)$', args, re.M)
                previous[field] = match[1].strip('"') if match else ''
            write_manifest(destination, previous)
            acknowledge_successful_baseline(root, previous)
            phase('successful baseline refreshed (unchanged inputs)', started)
            return
    if previous is not None:
        if not complete_inputs:
            reason = 'upgrade-retained-depfile-inputs'
        elif previous.get('canonical_root') != str(root):
            reason = 'baseline-root-changed'
        elif previous.get('build_dir') != str(build.relative_to(root)):
            reason = 'build-directory-changed'
        elif previous_graph.get('args') != identity.get('args'):
            reason = 'gn-arguments-changed'
        elif previous_graph.get('.ninja_deps') != identity.get('.ninja_deps'):
            reason = 'ninja-dependencies-changed'
    phase(f'full baseline capture reason={reason}')
    automatic = bool(previous.get('automatic')) if previous else True
    sealed = capture(root, build, target, True, automatic=automatic, previous=previous)
    acknowledge_successful_baseline(root, sealed)
    phase('successful baseline recorded', started)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def directory_digest(path):
    """Fingerprint membership; file contents remain separate Ninja inputs."""
    entries = []
    with os.scandir(path) as children:
        for child in children:
            if child.is_symlink():
                kind = 'link:' + os.readlink(child.path)
            else:
                kind = 'directory' if child.is_dir(follow_symlinks=False) else 'file'
            entries.append((child.name, kind))
    entries.sort()
    return hashlib.sha256(json.dumps(entries, ensure_ascii=True).encode()).hexdigest()


def tool_fingerprint(path, resolved, before, proof, hashed):
    if (isinstance(proof, dict) and proof.get('stat') == before
            and proof.get('resolved') == str(resolved)
            and isinstance(proof.get('sha256'), str)
            and re.fullmatch('[0-9a-f]{64}', proof['sha256'])):
        return proof['sha256']
    fingerprint = hashed.get((resolved, tuple(before)))
    return digest(path) if fingerprint is None else fingerprint


def tool_identities(root):
    global _TOOL_PROOFS, _TOOL_PROOF_ROOT
    machine = 'aarch64' if os.uname().machine == 'aarch64' else 'x86'
    llvm_machine = 'aarch64' if os.uname().machine == 'aarch64' else 'x86_64'
    candidates = [f'prebuilts/build-tools/linux-{machine}/bin/{name}' for name in ('ninja', 'gn')]
    candidates += [f'prebuilts/clang/ohos/linux-{llvm_machine}/llvm/bin/{name}'
                   for name in ('clang', 'clang++', 'ld.lld')]
    candidates += ['prebuilts/build-tools/common/nodejs/current/bin/node']
    proofs = _TOOL_PROOFS if _TOOL_PROOF_ROOT == str(root) else {}
    identities, hashed, current = {}, {}, {}
    for name in candidates:
        path = root / name
        if path.is_file():
            resolved = path.resolve()
            before = file_signature(path.stat())
            proof = proofs.get(name, {})
            fingerprint = tool_fingerprint(path, resolved, before, proof, hashed)
            if file_signature(path.stat()) != before or path.resolve() != resolved:
                raise RuntimeError(f'Toolchain changed while fingerprinting: {name}')
            hashed[(resolved, tuple(before))] = fingerprint
            identities[name] = fingerprint
            current[name] = {'sha256': fingerprint, 'resolved': str(resolved), 'stat': before}
    _TOOL_PROOF_ROOT, _TOOL_PROOFS = str(root), current
    return identities


def validate_tools(root, data):
    global _TOOL_PROOFS, _TOOL_PROOF_ROOT
    _TOOL_PROOF_ROOT, _TOOL_PROOFS = str(root), {}
    started = time.perf_counter()
    hashes = {}
    phase(f'validating tools entries={len(data.get("tools", {}))}')
    for name, expected in data.get('tools', {}).items():
        if Path(name).is_absolute() or '..' in Path(name).parts:
            raise ValueError(f'Invalid tool path: {name}')
        path = root / name
        if not path.is_file():
            raise RuntimeError(f'Toolchain changed: {name}; create a matching build baseline before reusing this snapshot')
        stat = path.stat()
        key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if key not in hashes:
            phase(f'hashing tool {name} bytes={stat.st_size}')
            hashes[key] = digest(path)
            after = path.stat()
            if key != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise RuntimeError(f'Toolchain changed while validating: {name}')
        if hashes[key] != expected:
            raise RuntimeError(f'Toolchain changed: {name}; create a matching build baseline before reusing this snapshot')
        _TOOL_PROOFS[name] = {'sha256': expected, 'resolved': str(path.resolve()),
                              'stat': file_signature(stat)}
    phase(f'tools validated unique_files={len(hashes)} bytes_hashed={sum(key[2] for key in hashes)}', started)


def ninja_command(root, build, *args):
    machine = 'aarch64' if os.uname().machine == 'aarch64' else 'x86'
    return [str(root / f'prebuilts/build-tools/linux-{machine}/bin/ninja'),
            '-C', str(build), '-w', 'dupbuild=warn', *args]


def baseline_targets(target):
    return [target] if isinstance(target, str) else list(target)


def target_key(target):
    """Compare goal sets without changing the order passed to Ninja."""
    if isinstance(target, str) and target:
        return (target,)
    if isinstance(target, list) and all(isinstance(name, str) and name for name in target):
        return tuple(sorted(set(target)))
    return ()


def audit(root, build, target):
    p = subprocess.run(ninja_command(root, build, '-n', '-d', 'explain', *baseline_targets(target)),
                       text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    steps = re.findall(r'^\[(\d+)/(\d+)\] (\S+)', p.stdout, re.M)
    return p.returncode, len(steps), p.stdout


def depfile_words(text):
    """Decode Make depfile words; quotes are filenames, not shell syntax."""
    if not any(char in text for char in ('\\', '$', '#')):
        return text.split()
    words, word = [], []
    index = 0
    while index < len(text):
        char = text[index]
        if char == '\\' and index + 1 < len(text) and text[index + 1] in ' \t#\\:':
            word.append(text[index + 1])
            index += 2
            continue
        if char == '$' and text[index:index + 2] == '$$':
            word.append('$')
            index += 2
            continue
        if char == '#':
            break
        if char.isspace():
            if word:
                words.append(''.join(word))
                word = []
        else:
            word.append(char)
        index += 1
    if word:
        words.append(''.join(word))
    return words


def depfile_rules(text):
    for line in text.replace('\\\r\n', ' ').replace('\\\n', ' ').splitlines():
        separator = line.find(':')
        drive = (separator > 0 and line[separator - 1].isalpha()
                 and (separator == 1 or line[separator - 2].isspace())
                 and line[separator + 1:separator + 2] in ('/', '\\'))
        if (separator >= 0 and not drive
                and not any(char in line for char in ('\\', '$', '#'))):
            yield line[:separator].split(), line[separator + 1:].split()
            continue
        escaped = False
        for index, char in enumerate(line):
            if escaped:
                escaped = False
                continue
            if char == '\\':
                escaped = True
            elif char == '#':
                break
            elif char == ':':
                # A Windows drive letter is not the rule separator.
                if (index > 0 and line[index - 1].isalpha()
                        and (index == 1 or line[index - 2].isspace())
                        and line[index + 1:index + 2] in ('/', '\\')):
                    continue
                yield depfile_words(line[:index]), depfile_words(line[index + 1:])
                break


# The collection cache is optional acceleration, committed by generation only
# after a successful target build. It never participates in restore.
COLLECTION_VERSION = 2
DEPFILE_CACHE_FORMAT = 1
PARSED_DEPFILE_CACHE_BYTES = 64 * 1024 * 1024


def filesystem_proof(root, build):
    """Describe a supported single-volume workspace without walking its files."""
    try:
        source, output = root.stat(), build.stat()
        if source.st_dev != output.st_dev:
            return None
        resolved = os.path.realpath(root)
        filesystem, longest = None, -1
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            fields = line.split()
            separator = fields.index('-')
            mountpoint = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), fields[4])
            if (resolved == mountpoint or resolved.startswith(f"{mountpoint.rstrip('/')}/")) and len(mountpoint) > longest:
                filesystem, longest = fields[separator + 1], len(mountpoint)
        identifier = os.statvfs(root).f_fsid
        if filesystem != 'ext4' or not identifier:
            return None
        return {'format': 1, 'filesystem': filesystem, 'id': identifier,
                'device': source.st_dev, 'root_inode': source.st_ino,
                'build_inode': output.st_ino}
    except (OSError, ValueError, AttributeError, IndexError):
        return None


def cloned_device(root, build, proof, instance):
    """Allow metadata reuse only across supported, matching volume identities."""
    if not isinstance(proof, dict) or not isinstance(instance, dict):
        return (None, None, None)
    current = instance_identity(root)
    if all(instance.get(key) == value for key, value in current.items()):
        return (None, None, None)
    actual = filesystem_proof(root, build)
    if (actual is None or type(proof.get('format')) is not int or proof.get('format') != 1 or
            any(proof.get(key) != actual[key] for key in
                ('filesystem', 'id', 'root_inode', 'build_inode')) or
            type(proof.get('device')) is not int):
        return (None, None, None)
    # Native ext4 timestamps may use the kernel coarse clock. Recent or
    # future timestamps cannot prove that a same-tick edit did not occur.
    return proof['device'], actual['device'], time.time_ns() - 1_000_000_000


def cloned_signature(before, current, devices):
    if (not isinstance(before, list) or len(before) != len(current) or
            any(type(value) is not int for value in before) or
            not before[4] % 1_000_000_000 or
            before[4] >= devices[2] or
            (before[0], current[0]) != devices[:2] or before[1:] != current[1:]):
        return False
    return True


class ClonedCollectionRecords(dict):
    """Keep a transient volume proof alongside unmodified cached records."""

    def __init__(self, records, devices):
        super().__init__(records)
        self.devices = devices


def matching_collection_signature(before, current, local, devices):
    """Check clone identity at the collector's normal metadata observation."""
    if devices is not None:
        return cloned_signature(before, current, devices)
    return local and before == current


def report_graph_changes(previous, current):
    """Describe cache invalidation from already collected hashes, without I/O."""
    if previous is None or current is None:
        phase('Ninja graph comparison unavailable; using complete tool queries')
        return
    added, removed = current.keys() - previous.keys(), previous.keys() - current.keys()
    modified = {name for name in previous.keys() & current.keys()
                if previous[name]['sha256'] != current[name]['sha256']}
    sample = sorted(added | removed | modified)[:8]
    phase(f'Ninja graph changes added={len(added)} removed={len(removed)} '
          f'modified={len(modified)} sample={json.dumps(sample)}')



def rebase_cloned_collection(root, build, cache):
    devices = cloned_device(root, build, cache.get('filesystem_proof'), cache.get('instance'))
    if devices[0] is None:
        return cache
    fields = ('graph', 'directories', 'depfiles')
    if not all(isinstance(cache.get(field), dict) for field in fields):
        return cache
    if any(not isinstance(record, dict) for field in fields for record in cache[field].values()):
        return None
    # Carry only the volume proof. Each collector verifies the full old/new
    # signature when it already observes that path, before reusing any content.
    result = dict(cache, instance=local_collection_identity(root), clone_rebased=True)
    for field in fields:
        result[field] = ClonedCollectionRecords(cache[field], devices)
    phase('matching cloned filesystem: verifying indexed metadata during collection')
    return result


def cloned_input_batch(context):
    root_name, items, devices = context
    root = Path(root_name)
    resolutions, result = {}, []
    resolved_root = resolve_cached_string(root, resolutions)
    prefix = resolved_root.rstrip(os.sep) + os.sep
    for name, before in items:
        path = root / name
        if Path(name).is_absolute() or '..' in Path(name).parts:
            raise ValueError(f'Invalid source input: {name}')
        resolved = os.path.join(resolve_cached_string(path.parent, resolutions), path.name)
        if resolved != resolved_root and not resolved.startswith(prefix):
            raise ValueError(f'Invalid source input: {name}')
        signature = None
        try:
            info = path.lstat()
            current = file_signature(info)
            if ((stat_module.S_ISDIR(info.st_mode) or stat_module.S_ISREG(info.st_mode))
                    and cloned_signature(before, current, devices)):
                signature = current
        except (FileNotFoundError, NotADirectoryError):
            pass
        result.append((name, signature))
    return result


def cloned_input_records(root, records, devices):
    names = list(records)
    workers = restore_worker_count()
    if len(names) < RESTORE_PARALLEL_MIN_INPUTS or workers == 1 or not sys.platform.startswith('linux'):
        yield from cloned_input_batch((str(root), [(name, records[name].get('stat'))
                                                  for name in names], devices))
        return
    with ProcessPoolExecutor(max_workers=workers,
                             mp_context=multiprocessing.get_context('spawn')) as pool:
        for offset in range(0, len(names), 2 * workers * RESTORE_BATCH_SIZE):
            batches = ((str(root), [(name, records[name].get('stat'))
                        for name in names[index:index + RESTORE_BATCH_SIZE]], devices)
                       for index in range(offset, min(offset + 2 * workers * RESTORE_BATCH_SIZE,
                                                     len(names)), RESTORE_BATCH_SIZE))
            for rows in pool.map(cloned_input_batch, batches):
                yield from rows


def partition_cloned_inputs(root, data):
    relative = data.get('build_dir')
    if not relative:
        return {}, data['files']
    devices = cloned_device(root, root / relative, data.get('filesystem_proof'), data.get('origin_instance'))
    if devices[0] is None:
        return {}, data['files']
    remaining, verified = dict(data['files']), {}
    for name, signature in cloned_input_records(root, data['files'], devices):
        record = data['files'][name]
        if (signature is not None and record.get('mtime_ns') == signature[3] and
                stat_module.S_ISDIR(signature[5]) == (record.get('kind') == 'directory') and
                bool(signature[5] & 0o111) == record.get('executable', bool(signature[5] & 0o111)) and
                isinstance(record.get('sha256'), str) and
                re.fullmatch('[0-9a-f]{64}', record['sha256'])):
            verified[name] = dict(record, stat=signature)
            remaining.pop(name)
    phase(f'cloned input metadata verified={len(verified)} fallback={len(remaining)}')
    return verified, remaining


def recheck_cloned_inputs(root, data, cloned, verified):
    """A fallback alias can have changed a previously checked inode's time."""
    if not cloned:
        return
    device = root.stat().st_dev
    devices = (device, device, time.time_ns() - 1_000_000_000)
    retry = {name: data['files'][name]
             for name, signature in cloned_input_records(root, cloned, devices)
             if signature is None}
    if not retry:
        return
    for name in retry:
        verified.pop(name, None)
    restore(root, dict(data, files=retry), tools_validated=True, verified=verified)


def local_collection_identity(root):
    return {**instance_identity(root),
            'physical_root': os.environ.get(PHYSICAL_ROOT_ENV, str(root))}


def file_signature(stat):
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
            stat.st_ctime_ns, stat.st_mode]


def stable_bytes(path):
    before = path.stat()
    with path.open('rb') as stream:
        opened = os.fstat(stream.fileno())
        content = stream.read()
        finished = os.fstat(stream.fileno())
    after = path.stat()
    signature = file_signature(before)
    if not signature == file_signature(opened) == file_signature(finished) == file_signature(after):
        raise RuntimeError(f'Input changed while recording baseline: {path}')
    return content, signature


def collection_cache_path(root, build):
    return build / '.incremental/collection.json'


def load_collection_cache(root, build, previous):
    if not previous or not previous.get('collection_generation'):
        return None
    try:
        content, _ = stable_bytes(collection_cache_path(root, build))
        if hashlib.sha256(content).hexdigest() != previous.get('collection_sha256'):
            return None
        data = json.loads(content)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not all(isinstance(data.get(key), kind) for key, kind in (
            ('ninja_inputs', list), ('ninja_deps', list), ('depfiles', dict))):
        return None
    if (data.get('version') != COLLECTION_VERSION
            or data.get('generation') != previous.get('collection_generation')
            or data.get('canonical_root') != str(root)
            or data.get('build_dir') != str(build.relative_to(root))
            or not target_key(previous.get('target'))
            or target_key(data.get('target')) != target_key(previous.get('target'))):
        return None
    if data.get('ninja_sha256') != digest(Path(ninja_command(root, build)[0])):
        return None
    return rebase_cloned_collection(root, build, data)


def resolve_cached_string(path, cache):
    """Resolve each ancestor once, keeping pathlib's handling of real symlinks."""
    value = os.path.abspath(path)
    parent, pending = value, []
    while parent not in cache:
        head, tail = os.path.split(parent)
        if head == parent:
            cache[parent] = os.path.realpath(parent)
            break
        pending.append((parent, tail))
        parent = head
    resolved = cache[parent]
    while pending:
        lexical, name = pending.pop()
        resolved = os.path.join(resolved, name)
        try:
            if stat_module.S_ISLNK(os.lstat(resolved).st_mode):
                resolved = str(Path(resolved).resolve())
        except OSError:
            pass  # realpath(strict=False) also leaves unavailable prefixes unresolved.
        cache[lexical] = resolved
    return cache[value]


def resolve_cached(path, cache):
    return Path(resolve_cached_string(path, cache))


def continued_ninja_line(content, start):
    """Do not interpret a continued command/value as a pool declaration."""
    end = start - 2
    if end >= 0 and content[end] == ord('\r'):
        end -= 1
    cursor = end
    while cursor >= 0 and content[cursor] == ord('$'):
        cursor -= 1
    return (end - cursor) % 2 == 1


def graph_inventory_digest(content):
    """Ignore only literal positive depths in standalone pool declarations."""
    if not (content.startswith(b'pool ') or b'\npool ' in content):
        return None
    pattern = rb'(?m)(^pool [A-Za-z0-9_.:+/-]+\r?\n[ \t]+depth[ \t]*=[ \t]*)[1-9][0-9]*(?=[ \t]*\r?$)'
    normalized = re.sub(pattern, lambda match: match[0] if continued_ninja_line(content, match.start())
                        else match[1] + b'<pool-depth>', content)
    return hashlib.sha256(normalized).hexdigest() if normalized != content else None


def inventory_graph_record_equal(previous, current):
    if previous['sha256'] == current['sha256']:
        return True
    identity = previous.get('inventory_v1_sha256')
    return (isinstance(identity, str) and re.fullmatch('[0-9a-f]{64}', identity) is not None
            and identity == current.get('inventory_v1_sha256'))


def same_graph_bytes(previous, current):
    return (previous is not None and current is not None and previous.keys() == current.keys()
            and all(previous[name]['sha256'] == record['sha256'] for name, record in current.items()))


def same_graph_inventory(previous, current):
    return (previous is not None and current is not None and previous.keys() == current.keys()
            and all(inventory_graph_record_equal(previous[name], record) for name, record in current.items()))


def graph_content_records(root, build, previous, local):
    """Walk static Ninja include/subninja closure; unsupported syntax disables reuse.

    GN emits literal includes. Arbitrary Ninja variable expansion is deliberately
    not approximated: Ninja itself will rediscover inputs on that fallback path.
    """
    devices = getattr(previous, 'devices', None)
    build_base = os.path.abspath(build)
    records, pending = {}, [os.path.join(build_base, 'build.ninja')]
    resolutions = {}
    resolved_root = resolve_cached_string(root, resolutions)
    root_prefix = resolved_root.rstrip(os.sep) + os.sep
    progress = time.perf_counter() + 2
    old = previous or {}
    include = re.compile(rb'(?m)^(?:include|subninja)[ \t]+([^\r\n]+)')
    while pending:
        path = pending.pop()
        relative = os.path.relpath(path, build_base)
        if relative in records:
            continue
        resolved = resolve_cached_string(path, resolutions)
        if resolved != resolved_root and not resolved.startswith(root_prefix):
            return None
        signature = file_signature(os.stat(path))
        cached = old.get(relative)
        if cached and matching_collection_signature(cached.get('stat'), signature, local, devices):
            record = dict(cached, stat=signature) if devices is not None else cached
        else:
            content, signature = stable_bytes(Path(path))
            children = []
            for match in include.finditer(content):
                value = match[1].decode().strip()
                # Full expansion/continuation belongs to Ninja. Unsupported
                # constructs cause conservative tool queries, never a guessed graph.
                literal_check = re.sub(r'\$([$ :])', '', value)
                if '$' in literal_check or '#' in value:
                    return None
                value = re.sub(r'\$([$ :])', lambda match: match[1], value)
                children.append(value)
            record = {'sha256': hashlib.sha256(content).hexdigest(),
                      'stat': signature, 'includes': children}
            inventory_digest = graph_inventory_digest(content)
            if inventory_digest is not None:
                record['inventory_v1_sha256'] = inventory_digest
                if (cached and cached['sha256'] != record['sha256']
                        and inventory_graph_record_equal(cached, record)):
                    phase(f'Ninja graph scheduling-only change: {relative}; dependency inventory unchanged')
        records[relative] = record
        pending.extend(os.path.abspath(os.path.join(build_base, value)) for value in record['includes'])
        if time.perf_counter() >= progress:
            phase(f'complete Ninja graph progress files={len(records)}')
            progress = time.perf_counter() + 2
    if devices is not None and not same_graph_content(previous, records):
        report_graph_changes(previous, records)
    return records


def same_graph_content(old, new):
    """Compare dependency inventory semantics; pool capacity is scheduling only."""
    return same_graph_inventory(old, new)


def collect_ninja_paths(root, build, tool, target='make_all', *, deps_metadata=None,
                        reachable=None, deps_snapshot=None):
    started = time.perf_counter()
    phase(f'collecting Ninja {tool}')
    if tool == 'deps' and deps_metadata is not None:
        result = collect_ninja_deps_snapshot_outputs(root, build, deps_snapshot, reachable)
        if result[0] is None:
            result = collect_ninja_deps_with_outputs(root, build, reachable=reachable)
        paths, live = result
        deps_metadata['live_outputs'] = live
    else:
        paths = set()
        command = ninja_command(root, build, '-n', '-t', tool,
                                *(['-E', *baseline_targets(target)] if tool == 'inputs' else []))
        with subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            for line in process.stdout:
                if tool != 'deps' or line.startswith('    '):
                    paths.add(line.strip())
            if process.wait():
                raise RuntimeError(f'ninja -t {tool} failed')
    phase(f'Ninja {tool} collected unique_paths={len(paths)}', started)
    return paths


def capture_worker_count():
    available = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    workers = int(os.environ.get('OHOS_INCREMENTAL_JOBS', str(min(8, available))))
    if not 1 <= workers <= 32:
        raise ValueError('OHOS_INCREMENTAL_JOBS must be between 1 and 32')
    return workers


def fingerprint_record(item):
    name, path, cached = item
    try:
        before = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return name, None, False
    if not (stat_module.S_ISREG(before.st_mode) or stat_module.S_ISDIR(before.st_mode)):
        return name, None, False
    signature = file_signature(before)
    if cached and cached.get('stat') == signature:
        return name, cached, True
    is_directory = stat_module.S_ISDIR(before.st_mode)
    fingerprint = directory_digest(path) if is_directory else digest(path)
    if file_signature(path.stat()) != signature:
        raise RuntimeError(f'Input changed while fingerprinting: {name}')
    return name, {'sha256': fingerprint, 'kind': 'directory' if is_directory else 'file',
                  'mtime_ns': before.st_mtime_ns, 'executable': bool(before.st_mode & 0o111),
                  'stat': signature}, False


def normalize_input_paths(context):
    root_base, build_base, values = context
    candidates, resolutions, parents = {}, {}, {}
    prefix = root_base.rstrip(os.sep) + os.sep
    for value in values:
        parent, name = os.path.split(value)
        if name in ('', '.', '..'):
            # These final components change which object is the leaf. Keep
            # full lexical normalization before resolving any symlink parent.
            lexical = os.path.abspath(os.path.join(build_base, value))
            parent, name = os.path.split(lexical)
            resolved_parent = resolve_cached_string(parent, resolutions)
        else:
            resolved_parent = parents.get(parent)
            if resolved_parent is None:
                lexical_parent = os.path.abspath(os.path.join(build_base, parent))
                resolved_parent = resolve_cached_string(lexical_parent, resolutions)
                parents[parent] = resolved_parent
        path = os.path.join(resolved_parent, name)
        try:
            current = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            if not (path == root_base or path.startswith(prefix)):
                continue
            raise
        if stat_module.S_ISLNK(current.st_mode):
            path = str(Path(path).resolve())
            current = None
        if path == root_base:
            relative = '.'
        elif path.startswith(prefix):
            relative = path[len(prefix):]
        else:
            continue
        if relative == 'out' or relative.startswith(f'out{os.sep}'):
            continue
        if current is None:
            try:
                current = os.stat(path)
            except (FileNotFoundError, NotADirectoryError):
                continue
        candidates[relative] = file_signature(current)
    return candidates


def normalized_input_candidates(root, build, paths, workers, local):
    values = sorted(paths)
    root_base, build_base = os.path.abspath(root), os.path.abspath(build)
    context = root_base, build_base, values
    parallel = (local and len(values) >= 4096 and workers > 1 and sys.platform.startswith('linux')
                and threading.active_count() == 1)
    if not parallel:
        return normalize_input_paths(context)
    started = time.perf_counter()
    candidates = {}
    workers = min(workers, 8)
    window = 2 * workers * 4096
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn')) as pool:
        for offset in range(0, len(values), window):
            shards = ((root_base, build_base, values[index:index + 4096])
                      for index in range(offset, min(offset + window, len(values)), 4096))
            for shard in pool.map(normalize_input_paths, shards):
                candidates.update(shard)
    phase(f'input paths normalized workers={workers} paths={len(values)}', started)
    return candidates


def fingerprint_inputs(root, build, paths, previous=None, local=False):
    """Normalize parents once, deduplicate aliases, and hash only changed objects."""
    started = time.perf_counter()
    old = previous or {}
    workers = capture_worker_count()
    candidates = normalized_input_candidates(root, build, paths, workers, local)
    reused = 0
    files = {}

    # Batches bound pending futures and memory; deterministic merge order also
    # keeps aliases from depending on thread completion order.
    items = []
    root_path = Path(os.path.abspath(root))
    for name, signature in sorted(candidates.items()):
        cached = old.get(name)
        if local and cached and cached.get('stat') == signature:
            files[name] = cached
            reused += 1
        else:
            items.append((name, root_path / name, cached if local else None))
    next_progress = time.perf_counter() + 2
    if items:
        for records in fingerprint_batches(items, fingerprint_record, workers):
            for name, record, cached in records:
                if record is not None:
                    files[name] = record
                    reused += cached
            if time.perf_counter() >= next_progress:
                phase(f'input fingerprint progress inputs={len(files)} reused={reused}', started)
                next_progress = time.perf_counter() + 2
    files = dict(sorted(files.items()))
    phase(f'input fingerprints complete inputs={len(files)} reused={reused} requested_workers={workers}', started)
    return files


def fingerprint_batch(record_input, batch):
    return [record_input(item) for item in batch]


def fingerprint_batches(items, record_input, workers):
    """Bound complete shards, using independent interpreters for large captures."""
    process_mode = (len(items) >= 4096 and workers > 1 and sys.platform.startswith('linux')
                    and threading.active_count() == 1 and record_input is fingerprint_record)
    if process_mode:
        workers = min(workers, 8)
        executor = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn'))
    else:
        executor = ThreadPoolExecutor(max_workers=workers)
    phase(f'fingerprint executor={"process" if process_mode else "thread"} '
          f'workers={workers} files_per_shard={FINGERPRINT_BATCH_SIZE}')
    window = 2 * workers * FINGERPRINT_BATCH_SIZE
    with executor as pool:
        for offset in range(0, len(items), window):
            batches = (items[index:index + FINGERPRINT_BATCH_SIZE]
                       for index in range(offset, min(offset + window, len(items)),
                                          FINGERPRINT_BATCH_SIZE))
            yield from pool.map(partial(fingerprint_batch, record_input), batches)


def directory_stat_changes(context):
    """Check complete directory metadata without traversing cached children."""
    build, entries, devices = context
    changed = []
    for name, expected in entries:
        path = build if name == '.' else os.path.join(build, name)
        try:
            current = os.stat(path, follow_symlinks=name == '.')
            signature = file_signature(current) + [current.st_nlink]
            matches = cloned_signature(expected, signature, devices) if devices is not None else signature == expected
            if not matches:
                changed.append(name)
        except OSError:
            # An obsolete cached child may no longer be reachable. Defer its
            # error until traversal, or reject it during the final check.
            changed.append(name)
    return changed


def checked_directory_changes(pool, build, entries, workers, devices=None):
    """Bound queued metadata checks and retain only mismatching names."""
    changed = set()
    window = 2 * workers * 1024
    for offset in range(0, len(entries), window):
        contexts = ((build, entries[index:index + 1024], devices) for index in range(
            offset, min(offset + window, len(entries)), 1024))
        for names in pool.map(directory_stat_changes, contexts):
            changed.update(names)
    return changed


def read_stable_depfile_directory(path, before, signature, excluded, follow_root):
    """Rescan a raced listing, keeping identity and bounded-stability checks."""
    for _ in range(3):
        children, files = [], []
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name in excluded:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    children.append(entry.name)
                elif entry.name.endswith('.d') and entry.is_file():
                    files.append(entry.name)
        after = os.stat(path, follow_symlinks=follow_root)
        current = file_signature(after) + [after.st_nlink]
        if current == signature:
            stable = max(before.st_mtime_ns, before.st_ctime_ns) < time.time_ns() - 2_000_000_000
            return {'stat': signature, 'children': sorted(children), 'depfiles': sorted(files),
                    'timestamp_stable': stable}
        if (not stat_module.S_ISDIR(after.st_mode)
                or (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)):
            raise RuntimeError(f'Output directory changed while collecting depfiles: {path}')
        # Do not reuse any names from the raced listing.
        before, signature = after, current
    raise RuntimeError(f'Output directory changed while collecting depfiles: {path}')


def observe_depfile_directory(build_path, name, cached, local, devices):
    path = build_path if name == '.' else os.path.join(build_path, name)
    before = os.stat(path, follow_symlinks=name == '.')
    if name != '.' and stat_module.S_ISLNK(before.st_mode):
        return None, False
    signature = file_signature(before) + [before.st_nlink]
    if (cached and cached.get('timestamp_stable') and
            matching_collection_signature(cached.get('stat'), signature, local, devices)):
        return (dict(cached, stat=signature) if devices is not None else cached), True
    excluded = {'.cache', 'lsp-portable', '.clangd-lsp-work', '.git', '.incremental'}
    return read_stable_depfile_directory(path, before, signature, excluded, name == '.'), False


def depfile_inventory(build, previous=None, local=False, directory_index=None):
    """Rescan changed directories; stat checks preserve discovery of added files."""
    devices = getattr(previous, 'devices', None)
    old = previous or {}
    # Keep cached directory names as strings; only emitted depfiles need Paths.
    # Every reachable directory still gets the same complete stat check.
    build_path = os.fspath(build)
    workers = min(8, capture_worker_count())
    parallel = local and len(old) >= DIRECTORY_PARALLEL_MIN and workers > 1 and sys.platform.startswith('linux')
    pool = None
    checked = None
    observed = []
    pending, scanned, reused = ['.'], 0, 0
    next_progress = time.perf_counter() + 2
    try:
        if parallel:
            pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn'))
            entries = [(name, record['stat']) for name, record in old.items()
                       if record.get('timestamp_stable')]
            changed = checked_directory_changes(pool, build_path, entries, workers, devices)
            checked = {name for name, _ in entries} - changed
            phase(f'depfile directory checks workers={workers} cached={len(entries)} changed={len(changed)}')
        while pending:
            name = pending.pop()
            path = build_path if name == '.' else os.path.join(build_path, name)
            cached = old.get(name)
            if checked is not None and name in checked:
                record = (dict(cached, stat=[devices[1], *cached['stat'][1:]])
                          if devices is not None else cached)
                reused += 1
            else:
                record, was_reused = observe_depfile_directory(build_path, name, cached, local, devices)
                if record is None:
                    continue
                reused += was_reused
            scanned += 1
            if pool is not None:
                observed.append((name, record['stat']))
            if directory_index is not None:
                directory_index[name] = record
            for filename in record['depfiles']:
                yield Path(os.path.join(path, filename))
            pending.extend(child if name == '.' else os.path.join(name, child)
                           for child in record['children'])
            if time.perf_counter() >= next_progress:
                phase(f'depfile directory progress checked={scanned} reused={reused}')
                next_progress = time.perf_counter() + 2
        if pool is not None:
            # Prefetched metadata predates traversal. Recheck every visited
            # directory so concurrent additions cannot seal an incomplete set.
            changed = checked_directory_changes(pool, build_path, observed, workers)
            if changed:
                name = min(changed)
                raise RuntimeError(f'Output directory changed while collecting depfiles: {os.path.join(build_path, name)}')
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
    phase(f'depfile directories checked={scanned} reused={reused}')


def collect_retained_depfiles(build, paths, target, *, previous=None, local=False, index=None,
                              directories=None, directory_index=None, closure=None, closure_result=None,
                              inventory=None):
    """Discover changed inventories and reuse a bounded set of parsed rules."""
    started = time.perf_counter()
    phase('collecting retained action depfiles')
    build_base = os.path.abspath(build)
    absolute_paths = {}

    def absolute(value):
        if value not in absolute_paths:
            absolute_paths[value] = os.path.normpath(os.path.join(build_base, value))
        return absolute_paths[value]
    initial_paths = paths.copy()
    base_digest = hashlib.sha256('\0'.join(sorted(paths | set(baseline_targets(target)))).encode()).hexdigest()
    # A fully reused closure needs no absolute-path discovery set.
    known = None
    records = {}
    old = previous or {}
    deferred = 0
    if inventory is None:
        inventory = scan_retained_depfiles(build, previous, local, directories, directory_index)
    parsed, producers = inventory
    packed_bytes = sum(sys.getsizeof(record['packed_inputs']) for record in parsed.values()
                       if record.get('packed_inputs') is not None)
    same_inventory = (closure is not None and closure.get('base') == base_digest
                      and parsed.keys() == old.keys()
                      and all(old[name]['sha256'] == record['sha256'] for name, record in parsed.items()))
    if not same_inventory and closure is not None and closure.get('base') == base_digest:
        # Changes outside the old reachable closure cannot affect it unless a
        # new/changed producer now supplies a path in that closure.
        retained_names = set(closure['retained'])
        known = {absolute(path) for path in paths | set(baseline_targets(target))}
        known_closure = known | {absolute(value) for value in closure['extra_inputs']}
        same_inventory = (
            retained_names.issubset(parsed)
            and all(name in old and old[name]['sha256'] == parsed[name]['sha256']
                    for name in retained_names)
            and not any(absolute(output) in known_closure
                        for name, record in parsed.items()
                        if name not in old or old[name]['sha256'] != record['sha256']
                        for output in record['outputs']))
    if same_inventory:
        paths.update(closure['extra_inputs'])
        for name in closure['retained']:
            record = parsed[name]
            signature = record['stat']
            records[name] = [signature[2], signature[3], record['sha256']]
        phase(f'retained closure reused files={len(records)}')
    else:
        if known is None:
            known = {absolute(path) for path in paths | set(baseline_targets(target))}
        pending, loaded = deque(known), set()
        while pending:
            for relative in producers.get(pending.popleft(), ()):
                if relative in loaded:
                    continue
                loaded.add(relative)
                record = parsed[relative]
                rules = record['rules']
                packed = record.get('packed_inputs')
                if rules is None and packed is not None:
                    inputs = zlib.decompress(base64.b64decode(packed)).decode('utf-8').split('\0') if packed else []
                elif rules is None:
                    content, signature = stable_bytes(build / relative)
                    if signature != record['stat'] or hashlib.sha256(content).hexdigest() != record['sha256']:
                        raise RuntimeError(f'Depfile changed while collecting baseline: {relative}')
                    rules = list(depfile_rules(content.decode('utf-8', errors='replace')))
                    deferred += 1
                    inputs = {value for _, values in rules for value in values}
                    packed = pack_depfile_inputs(rules)
                    size = sys.getsizeof(packed)
                    if packed_bytes + size <= PARSED_DEPFILE_CACHE_BYTES:
                        record['packed_inputs'] = packed
                        packed_bytes += size
                else:
                    inputs = {value for _, values in rules for value in values}
                new_inputs = set(inputs).difference(paths)
                paths.update(inputs)
                for value in new_inputs:
                    resolved = absolute(value)
                    if resolved not in known:
                        known.add(resolved)
                        pending.append(resolved)
                signature = record['stat']
                records[relative] = [signature[2], signature[3], record['sha256']]
    for name, record in parsed.items():
        if file_signature((build / name).stat()) != record['stat']:
            raise RuntimeError(f'Depfile changed while collecting baseline: {name}')
    if closure_result is not None:
        closure_result.update({'base': base_digest, 'extra_inputs': sorted(paths - initial_paths),
                               'retained': sorted(records)})
    if index is not None:
        index.update(parsed)
    phase(f'retained depfiles collected files={len(records)} deferred_parses={deferred}', started)
    return records


def retained_depfile_record(path, cached, local, devices=None):
    info = path.lstat() if devices is not None else path.stat()
    signature = file_signature(info)
    if (cached and not stat_module.S_ISLNK(info.st_mode) and
            matching_collection_signature(cached.get('stat'), signature, local, devices)):
        return dict(cached, stat=signature), True
    content, signature = stable_bytes(path)
    fingerprint = hashlib.sha256(content).hexdigest()
    if cached and cached.get('sha256') == fingerprint:
        return {**cached, 'stat': signature}, False
    rules = list(depfile_rules(content.decode('utf-8', errors='replace')))
    outputs = [output for rule_outputs, inputs in rules if inputs for output in rule_outputs]
    return {'stat': signature, 'sha256': fingerprint, 'rules': rules, 'outputs': outputs}, False


def parsed_rule_bytes(rules):
    return (sys.getsizeof(rules) + sum(sys.getsizeof(rule) +
            sum(sys.getsizeof(words) + sum(sys.getsizeof(word) for word in words)
                for words in rule) for rule in rules))


def pack_depfile_inputs(rules):
    """Keep dependency words compact without changing Make escaping semantics."""
    inputs = sorted({value for _, values in rules for value in values})
    if not inputs:
        return ''
    return base64.b64encode(zlib.compress('\0'.join(inputs).encode('utf-8'), 1)).decode('ascii')


def scan_retained_depfiles(build, previous=None, local=False, directories=None, directory_index=None):
    """Read the complete depfile inventory independently of the Ninja input set."""
    started = time.perf_counter()
    devices = getattr(previous, 'devices', None)
    old, parsed, producers = previous or {}, {}, {}
    build_base = os.path.abspath(build)
    reused, retained_bytes = 0, 0
    for path in depfile_inventory(build, directories, local, directory_index):
        relative = str(path.relative_to(build))
        record, cached = retained_depfile_record(path, old.get(relative), local, devices)
        reused += cached
        if record['rules'] is not None:
            record['packed_inputs'] = pack_depfile_inputs(record['rules'])
            record['rules'] = None
        packed = record.get('packed_inputs')
        if packed is not None:
            size = sys.getsizeof(packed)
            if retained_bytes + size <= PARSED_DEPFILE_CACHE_BYTES:
                retained_bytes += size
            else:
                record.pop('packed_inputs', None)
        parsed[relative] = record
        for output in record['outputs']:
            absolute = os.path.normpath(os.path.join(build_base, output))
            producers.setdefault(absolute, set()).add(relative)
    phase(f'retained depfile inventory files={len(parsed)} reused={reused} '
          f'parsed_cache_bytes={retained_bytes}', started)
    return parsed, producers


def ninja_deps_signature(build):
    try:
        return file_signature((build / '.ninja_deps').stat())
    except FileNotFoundError:
        return None


def check_ninja_deps_snapshot(build, expected, expected_digest=None):
    if ninja_deps_signature(build) != expected:
        raise RuntimeError('Ninja dependency log changed while collecting baseline')
    # A same-size rewrite with restored mtime can share the filesystem's ctime
    # tick. Recheck content at publication, not only the cached stat signature.
    if expected is not None and expected_digest is not None:
        if digest(build / '.ninja_deps') != expected_digest:
            raise RuntimeError('Ninja dependency log changed while collecting baseline')
        if ninja_deps_signature(build) != expected:
            raise RuntimeError('Ninja dependency log changed while collecting baseline')


def read_ninja_deps_snapshot(path, expected_digest):
    try:
        content, signature = stable_bytes(path)
    except (OSError, RuntimeError) as error:
        raise RuntimeError('Ninja dependency log changed while collecting baseline') from error
    if hashlib.sha256(content).hexdigest() != expected_digest:
        raise RuntimeError('Ninja dependency log changed while collecting baseline')
    if sys.byteorder != 'little' or content[:16] != b'# ninjadeps\n\x04\0\0\0':
        return None
    view = memoryview(content)
    names, seen, records, hashes = [], set(), {}, {}
    paths = hashlib.sha256()
    offset = 16
    while offset < len(content):
        if offset + 4 > len(content):
            return None
        field = struct.unpack_from('<I', content, offset)[0]
        size, dependency = field & 0x7fffffff, bool(field & 0x80000000)
        start, end = offset + 4, offset + 4 + size
        if size % 4 or size > (1 << 19) - 1 or end > len(content):
            return None
        if dependency:
            if size < 12:
                return None
            output = struct.unpack_from('<I', content, start)[0]
            inputs = view[start + 12:end]
            if output >= len(names) or (inputs and max(inputs.cast('I')) >= len(names)):
                return None
            record = hashlib.sha256(view[start:start + 4])
            record.update(inputs)
            hashes[output] = record.digest()
            records[output] = (start + 12, end)
        else:
            if size < 8:
                return None
            raw = content[start:end - 4]
            name = raw.rstrip(b'\0')
            checksum = struct.unpack_from('<I', content, end - 4)[0]
            if (not name or b'\0' in name or len(raw) - len(name) > 3
                    or name in seen or (~checksum & 0xffffffff) != len(names)):
                return None
            names.append(name)
            seen.add(name)
            paths.update(view[offset:end])
        offset = end
    identity = hashlib.sha256(b'ohos-ninja-deps-v4-content-1\0' + paths.digest())
    for output, value in sorted(hashes.items()):
        identity.update(struct.pack('<I', output))
        identity.update(value)
    return {'content': content, 'names': names, 'records': records,
            'identity': identity.hexdigest(), 'signature': signature}


def collect_ninja_deps_with_outputs(root, build, *, reachable=None):
    """Obtain liveness from Ninja, validating the complete output block stream."""
    header = re.compile(r'(.+): #deps ([0-9]+), deps mtime -?[0-9]+ \((?:STALE|VALID)\)')
    paths, live, remaining, valid = set(), {}, 0, True
    selected, seen = reachable is None, set()
    command = ninja_command(root, build, '-n', '-t', 'deps')
    with subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        for line in process.stdout:
            if selected and line.startswith('    '):
                paths.add(line.strip())
            if not valid:
                continue
            if remaining:
                if not line.startswith('    '):
                    valid = False
                else:
                    remaining -= 1
                continue
            value = line[:-1] if line.endswith('\n') else line
            if not value:
                continue
            match = header.fullmatch(value)
            if match and not line.startswith('    ') and match[1] not in seen:
                seen.add(match[1])
                if callable(reachable):
                    reachable = reachable()
                selected = reachable is None or match[1] in reachable
                if selected:
                    live[match[1]] = int(match[2])
                remaining = int(match[2])
            elif (value.endswith(': deps not found') and not line.startswith('    ')):
                continue
            else:
                valid = False
        if process.wait():
            raise RuntimeError('Ninja deps query failed')
    if reachable is not None and (not valid or remaining):
        raise RuntimeError('Cannot safely scope Ninja dependencies to the completed targets')
    return paths, live if valid and remaining == 0 else None


def ninja_deps_live_blocks(root, build):
    """Ask Ninja for live outputs without retaining its expanded header stream."""
    header = re.compile(r'(.+): #deps ([0-9]+), deps mtime -?[0-9]+ \((?:STALE|VALID)\)')
    live, remaining, valid = {}, 0, True
    command = ninja_command(root, build, '-n', '-t', 'deps')
    with subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        for line in process.stdout:
            if not valid:
                continue
            if remaining:
                valid = line.startswith('    ')
                remaining -= 1
                continue
            value = line.rstrip('\n')
            if not value or (not line.startswith('    ') and value.endswith(': deps not found')):
                continue
            match = header.fullmatch(value)
            if match is None or line.startswith('    ') or match[1] in live:
                valid = False
                continue
            remaining = int(match[2])
            live[match[1]] = remaining
        if process.wait():
            raise RuntimeError('Ninja deps query failed')
    return live if valid and remaining == 0 else None


def collect_ninja_deps_snapshot_outputs(root, build, data, reachable):
    """Overlap Ninja's liveness query with target discovery; verify binary counts."""
    if not data:
        return (None, None)
    live = ninja_deps_live_blocks(root, build)
    if live is None:
        return (None, None)
    try:
        names = [name.decode('utf-8') for name in data['names']]
    except UnicodeError:
        return (None, None)
    if any(any(char in name for char in '\r\n\0') for name in names):
        return (None, None)
    records = {names[output]: bounds for output, bounds in data['records'].items()}
    if any(name not in records or (records[name][1] - records[name][0]) // 4 != count
           for name, count in live.items()):
        return (None, None)
    selected = reachable() if callable(reachable) else reachable
    scoped = {name: count for name, count in live.items() if selected is None or name in selected}
    view, ids = memoryview(data['content']), set()
    for name in scoped:
        start, end = records[name]
        ids.update(view[start:end].cast('I'))
    return {names[index].strip() for index in ids}, scoped


def decode_ninja_deps_outputs(value, context):
    if not isinstance(value, str) or len(value) > NINJA_DEPS_INDEX_LIMIT * 2:
        return None
    try:
        compressed = base64.b64decode(value, validate=True)
        stream = zlib.decompressobj()
        data = stream.decompress(compressed, NINJA_DEPS_INDEX_LIMIT + 1)
        if len(data) > NINJA_DEPS_INDEX_LIMIT or not stream.eof or stream.unused_data:
            return None
        decoded = json.loads(data)
        if (type(decoded.get('version')) is not int or decoded.get('version') != 1
                or decoded.get('context') != context):
            return None
        rows = decoded['outputs']
        if not isinstance(rows, list):
            return None
        result = {}
        for row in rows:
            if (not isinstance(row, list) or len(row) != 2
                    or not isinstance(row[0], str) or not row[0]
                    or not isinstance(row[1], bool) or row[0] in result
                    or any(c in row[0] for c in '\r\n\0')):
                return None
            result[row[0]] = row[1]
        return result
    except (ValueError, TypeError, KeyError, AttributeError, zlib.error):
        return None


def indexed_ninja_deps_paths(data, value, context, *, local=True):
    if data is None or context is None or not local:
        return None
    known = decode_ninja_deps_outputs(value, context)
    if known is None:
        return None
    names, view, ids = data['names'], memoryview(data['content']), set()
    try:
        for output, (start, end) in data['records'].items():
            name = names[output].decode('utf-8')
            if any(c in name for c in '\r\n\0') or name not in known:
                return None
            if known[name]:
                ids.update(view[start:end].cast('I'))
        result = set()
        for index in ids:
            name = names[index].decode('utf-8')
            if any(c in name for c in '\r\n\0'):
                return None
            result.add(name.strip())  # Match the existing text collector exactly.
        return result
    except UnicodeError:
        return None


def make_ninja_deps_outputs(data, live, expected_paths, context):
    if data is None or context is None or live is None:
        return None
    try:
        names = [name.decode('utf-8') for name in data['names']]
    except UnicodeError:
        return None
    if any(any(c in name for c in '\r\n\0') for name in names):
        return None
    counts = {names[output]: (end - start) // 4
              for output, (start, end) in data['records'].items()}
    if any(name not in counts or count != counts[name] for name, count in live.items()):
        return None
    rows = [[name, name in live] for name in sorted(counts)]
    encoded = json.dumps({'version': 1, 'context': context, 'outputs': rows},
                         ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(encoded) > NINJA_DEPS_INDEX_LIMIT:
        return None
    value = base64.b64encode(zlib.compress(encoded, 1)).decode('ascii')
    return value if indexed_ninja_deps_paths(data, value, context) == expected_paths else None


def ninja_deps_content_identity(path, expected_digest, *, snapshot_result=None):
    """Validate v4 content, optionally retaining a short-lived parsed snapshot."""
    started = time.perf_counter()
    result = read_ninja_deps_snapshot(path, expected_digest)
    if result is None:
        return None
    if snapshot_result is not None:
        snapshot_result.update(result)
    phase(f'Ninja deps content checked bytes={len(result["content"])} '
          f'outputs={len(result["records"])}', started)
    return result['identity']


def ninja_deps_index_context(root, build, graph):
    if graph is None:
        return None
    content = {name: record.get('inventory_v1_sha256', record['sha256'])
               for name, record in graph.items()}
    return {'root': str(root), 'build_dir': str(build.relative_to(root)),
            'graph': hashlib.sha256(json.dumps(content, sort_keys=True,
                                               separators=(',', ':')).encode()).hexdigest(),
            'ninja': digest(Path(ninja_command(root, build)[0])),
            'instance': instance_identity(root)}


def capture_deps_state(build, target, cache):
    state = SimpleNamespace(path=build / '.ninja_deps', signature=ninja_deps_signature(build))
    state.same_scope = bool(cache and target_key(cache.get('target')) == target_key(target))
    state.digest = digest(state.path) if state.signature is not None else None
    check_ninja_deps_snapshot(build, state.signature)
    state.same_deps = bool(cache and cache.get('deps_sha256') == state.digest)
    state.previous_content = cache.get('deps_content_sha256') if cache else None
    state.valid_content = (isinstance(state.previous_content, str) and
                           re.fullmatch('[0-9a-f]{64}', state.previous_content))
    state.previous_index = cache.get('deps_outputs_index') if state.same_scope else None
    return state


def capture_deps_index(root, build, graph, snapshot, metadata, paths):
    if not snapshot or metadata.get('live_outputs') is None:
        return None
    context = ninja_deps_index_context(root, build, graph)
    return make_ninja_deps_outputs(snapshot, metadata['live_outputs'], paths, context)


def capture_target_selector(scope_task, target):
    if scope_task is None:
        return None

    def select():
        return scope_task.result() | set(baseline_targets(target))

    return select


def collect_capture_inventory(root, build, target, cache, local, deps_metadata=None):
    """Collect paths using a graph-bound output index when its membership is known."""
    state = capture_deps_state(build, target, cache)
    directories, snapshot_state, query_metadata = {}, {}, {}
    outputs_index, indexed_candidate, used_index = None, None, False
    graph_started = time.perf_counter()
    scope_task = None

    def scoped_inputs():
        if state.same_scope and same_graph_content(cache.get('graph'), graph_task.result()):
            return set(cache['ninja_inputs'])
        return collect_ninja_paths(root, build, 'inputs', target)

    def query_deps():
        # Ninja's deps log is global. Scope it to this target's reachable outputs
        # without rerunning the inputs query when the graph content is unchanged.
        reachable = capture_target_selector(scope_task, target)
        snapshot = identity_task.result() if identity_task else None
        return collect_ninja_paths(root, build, 'deps', target,
                                   deps_metadata=query_metadata, reachable=reachable,
                                   deps_snapshot=snapshot_state if snapshot is not None else None)

    with ThreadPoolExecutor(max_workers=3) as pool:
        graph_task = pool.submit(graph_content_records, root, build,
                                 cache.get('graph') if cache else None, local)
        scope_task = pool.submit(scoped_inputs) if target != 'make_all' else None
        inventory_task = pool.submit(scan_retained_depfiles, build,
                                     cache.get('depfiles') if cache else None, local,
                                     cache.get('directories') if cache else None, directories)
        identity_task = (pool.submit(ninja_deps_content_identity, state.path, state.digest,
                                     snapshot_result=snapshot_state)
                         if state.digest is not None and (not state.same_deps or not state.valid_content) else None)
        deps_task = (None if state.same_scope and (state.same_deps or (local and state.valid_content))
                     else pool.submit(query_deps))
        content_identity = (identity_task.result() if identity_task else
                            state.previous_content if state.digest is not None and state.same_deps else None)
        if (not state.same_deps and local and content_identity != state.previous_content
                and state.previous_index is not None and snapshot_state):
            context = ninja_deps_index_context(root, build, cache.get('graph'))
            indexed_candidate = indexed_ninja_deps_paths(snapshot_state, state.previous_index, context)
        if (not state.same_deps and deps_task is None and indexed_candidate is None
                and content_identity != state.previous_content):
            deps_task = pool.submit(query_deps)
        graph = graph_task.result()
        same_graph = bool(cache and same_graph_content(cache.get('graph'), graph))
        phase(f'complete Ninja graph checked files={len(graph or {})} same_content={same_graph}', graph_started)
        if (state.same_scope and not state.same_deps and local and same_graph and state.valid_content
                and content_identity is not None and content_identity == state.previous_content):
            state.same_deps = True
            phase('Ninja deps content unchanged; reusing dependency paths')
        inputs_task = (pool.submit(collect_ninja_paths, root, build, 'inputs', target)
                       if not (state.same_scope and same_graph) and scope_task is None else None)
        if state.same_scope and same_graph and state.same_deps:
            deps = set(cache['ninja_deps'])
            outputs_index = state.previous_index if local else None
        elif same_graph and indexed_candidate is not None:
            deps = indexed_candidate
            outputs_index, used_index = state.previous_index, True
            phase(f'Ninja deps paths rebuilt from active-output index paths={len(deps)}')
        else:
            # A graph-only change also needs a snapshot to bind the new index.
            # Parse it while the mandatory full Ninja query is still running.
            if identity_task is None and state.digest is not None:
                identity_task = pool.submit(ninja_deps_content_identity, state.path, state.digest,
                                             snapshot_result=snapshot_state)
            deps_task = deps_task or pool.submit(query_deps)
            deps = deps_task.result()
            if identity_task is not None:
                content_identity = identity_task.result()
            outputs_index = capture_deps_index(root, build, graph, snapshot_state, query_metadata, deps)
        inputs = (set(cache['ninja_inputs']) if state.same_scope and same_graph else
                  scope_task.result() if scope_task is not None else inputs_task.result())
        inventory = inventory_task.result()
        # Do not retain the large binary log through input fingerprinting.
        snapshot_state.clear()
        query_metadata.clear()
    check_ninja_deps_snapshot(build, state.signature)
    phase(f'Ninja inventory reused inputs={state.same_scope and same_graph} '
          f'deps={state.same_scope and same_graph and state.same_deps} indexed={used_index}')
    if deps_metadata is not None:
        deps_metadata.update(content_identity=content_identity, log_signature=state.signature,
                             outputs_index=outputs_index, used_outputs_index=used_index)
    return graph, state.digest, same_graph, state.same_deps, inputs, deps, inventory, directories


def capture(root, build, target, allow_dirty, manifest=None, automatic=False, *, previous=None, cache=None):
    started = time.perf_counter()
    print('incremental workspace: recording successful build baseline', flush=True)
    instance = instance_identity(root)
    # Renaming the same root does not invalidate inode/stat identities. A real
    # copy, host change or independent checkout still has a different identity.
    local = bool(cache and all(cache.get('instance', {}).get(key) == value
                               for key, value in instance.items()))
    same_scope = bool(cache and target_key(cache.get('target')) == target_key(target))
    if cache and allow_dirty:
        count = previous.get('baseline_planned') if same_scope and previous else None
        diagnostic = ('previous diagnostic count retained' if same_scope
                      else 'diagnostic count unavailable after target change')
        phase(f'Ninja audit skipped: successful {target}; {diagnostic}')
    else:
        phase('auditing Ninja baseline')
        audit_started = time.perf_counter()
        code, count, output = audit(root, build, target)
        phase(f'Ninja audit complete planned={count}', audit_started)
        if code or (count and not allow_dirty):
            raise RuntimeError(f'Cannot seal a clean baseline: exit={code}, planned={count}.\n' + output[-4000:])
    deps_metadata = {}
    graph, deps_digest, same_graph, same_deps, inputs, deps, inventory, directory_index = \
        collect_capture_inventory(root, build, target, cache, local, deps_metadata)
    paths = inputs | deps
    depfile = build / 'build.ninja.d'
    if depfile.exists():
        for _, values in depfile_rules(depfile.read_text()):
            paths.update(values)
    dep_index, closure_index = {}, {}
    retained = collect_retained_depfiles(build, paths, target,
                                        previous=cache.get('depfiles') if cache else None,
                                        local=local, index=dep_index,
                                        directories=cache.get('directories') if cache else None,
                                        directory_index=directory_index,
                                        closure=cache.get('closure') if cache else None,
                                        closure_result=closure_index, inventory=inventory)
    fingerprints = previous.get('files', {}) if previous else {}
    verified = load_verified_inputs(root, build)
    if verified:
        # These records were hashed by this build's relocation entry, on this
        # physical instance. Every candidate still checks its current full stat.
        fingerprints = {**fingerprints, **verified} if local else verified
        phase(f'reusing entry-verified fingerprints candidates={len(verified)}')
    files = fingerprint_inputs(root, build, paths, fingerprints, local or bool(verified))
    retained_sources = {name: record for name, record in (previous or {}).get('files', {}).items()
                        if name not in files and (root / name).exists()}
    retained_inputs = len(retained_sources)
    pending_retained = [name for name, record in retained_sources.items()
                        if file_signature((root / name).stat()) != record.get('stat')]
    files = {**retained_sources, **files}
    if previous and files == previous.get('files'):
        phase('successful baseline refreshed (unchanged inputs)')
    args = (build / 'args.gn').read_text() if (build / 'args.gn').exists() else ''

    def value(name):
        match = re.search(rf'^{name}\s*=\s*(.*)$', args, re.M)
        return match[1].strip('"') if match else ''
    ceiling = 0
    log = build / '.ninja_log'
    if log.exists():
        with log.open() as stream:
            for line in stream:
                fields = line.split('\t')
                if len(fields) >= 3 and fields[2].isdigit():
                    ceiling = max(ceiling, int(fields[2]))
    tool_started = time.perf_counter()
    phase('fingerprinting baseline tools')
    tools = tool_identities(root)
    phase('baseline tools fingerprinted', tool_started)
    data = {'version': 1, 'canonical_root': str(root), 'build_dir': str(build.relative_to(root)),
            'target': target, 'baseline_planned': count, 'files': files, 'mtime_ceiling_ns': ceiling,
            'retained_input_count': retained_inputs,
            'pending_retained_inputs': pending_retained,
            'tools': tools,
            'build_time': value('ohos_build_time'), 'build_datetime': value('ohos_build_datetime'),
            'automatic': automatic, 'origin_instance': instance_identity(root),
            'filesystem_proof': filesystem_proof(root, build),
            'graph_identity': graph_identity(build),
            'depfile_inputs_version': DEPFILE_INPUTS_VERSION, 'retained_depfiles': retained}
    generation = uuid.uuid4().hex
    collection = {'version': COLLECTION_VERSION, 'generation': generation,
                  'depfile_cache_format': DEPFILE_CACHE_FORMAT,
                  'canonical_root': str(root), 'build_dir': str(build.relative_to(root)),
                  'target': target, 'instance': local_collection_identity(root), 'graph': graph,
                  'filesystem_proof': filesystem_proof(root, build),
                  'ninja_sha256': digest(Path(ninja_command(root, build)[0])),
                  'deps_sha256': deps_digest, 'deps_content_sha256': deps_metadata['content_identity'],
                  'ninja_inputs': sorted(inputs),
                  'ninja_deps': sorted(deps), 'depfiles': dep_index,
                  'directories': directory_index, 'closure': closure_index}
    if deps_metadata.get('outputs_index') is not None:
        collection['deps_outputs_index'] = deps_metadata['outputs_index']
    cache_started = time.perf_counter()
    unchanged_index = (local and not cache.get('clone_rebased') and same_graph and same_deps
                       and same_graph_bytes(cache.get('graph'), graph)
                       and same_scope
                       and 'deps_content_sha256' in cache
                       and cache.get('deps_sha256') == deps_digest
                       and cache.get('deps_content_sha256') == deps_metadata['content_identity']
                       and cache.get('deps_outputs_index') == deps_metadata.get('outputs_index')
                       and cache.get('depfile_cache_format') == DEPFILE_CACHE_FORMAT
                       and cache.get('directories', {}).keys() == directory_index.keys()
                       and all(not entry.get('timestamp_stable')
                               or cache['directories'][name].get('timestamp_stable')
                               for name, entry in directory_index.items())
                       and cache.get('closure') == closure_index
                       and cache['depfiles'].keys() == dep_index.keys()
                       and all(cache['depfiles'][name]['sha256'] == entry['sha256']
                               for name, entry in dep_index.items()))
    check_ninja_deps_snapshot(build, deps_metadata['log_signature'], deps_digest)
    if unchanged_index:
        generation = cache['generation']
        phase('collection index reused (unchanged dependency content)')
    else:
        write_manifest(collection_cache_path(root, build), collection)
    data['collection_generation'] = generation
    data['collection_sha256'] = (previous['collection_sha256'] if unchanged_index
                                 else digest(collection_cache_path(root, build)))
    data['baseline_planned_reused'] = bool(same_scope and allow_dirty)
    phase('collection index ready', cache_started)
    destination = root / (manifest or MANIFEST)
    save_started = time.perf_counter()
    phase('writing baseline manifest')
    check_ninja_deps_snapshot(build, deps_metadata['log_signature'], deps_digest)
    write_manifest(destination, data)
    phase('baseline manifest written', save_started)
    print(json.dumps({'manifest': str(destination), 'source_inputs': len(files), 'baseline_planned': count}))
    phase('baseline capture complete', started)
    return data


_RESTORE_RESOLUTIONS = None
RESTORE_BATCH_SIZE = 256
RESTORE_PARALLEL_MIN_INPUTS = 4096


def restore_worker_count():
    available = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    limits = []
    try:
        memberships = Path('/proc/self/cgroup').read_text().splitlines()
    except OSError:
        memberships = []
    for line in memberships:
        _, controllers, relative = line.split(':', 2)
        bases = ([Path('/sys/fs/cgroup')] if not controllers else
                 [Path('/sys/fs/cgroup/cpu'), Path('/sys/fs/cgroup/cpu,cpuacct')]
                 if 'cpu' in controllers.split(',') else [])
        for base in bases:
            current = base / relative.lstrip('/')
            if not current.is_dir():
                current = base
            while current.is_relative_to(base):
                try:
                    if not controllers:
                        quota, period = (current / 'cpu.max').read_text().split()
                    else:
                        quota = (current / 'cpu.cfs_quota_us').read_text().strip()
                        period = (current / 'cpu.cfs_period_us').read_text().strip()
                    if quota != 'max' and int(quota) > 0 and int(period) > 0:
                        limits.append(max(1, int(quota) // int(period)))
                except (OSError, ValueError):
                    pass
                if current == base:
                    break
                current = current.parent
    requested = int(os.environ.get('OHOS_INCREMENTAL_RESTORE_JOBS', '8'))
    if not 1 <= requested <= 32:
        raise ValueError('OHOS_INCREMENTAL_RESTORE_JOBS must be between 1 and 32')
    return min(requested, available, *limits) if limits else min(requested, available)


def restore_read_batch(root_name, names):
    global _RESTORE_RESOLUTIONS
    if _RESTORE_RESOLUTIONS is None:
        _RESTORE_RESOLUTIONS = {}
    cache = _RESTORE_RESOLUTIONS
    root = Path(root_name)
    resolved_root = resolve_cached_string(root, cache)
    prefix = resolved_root.rstrip(os.sep) + os.sep
    results = []
    for name in names:
        path = root / name
        if Path(name).is_absolute() or '..' in Path(name).parts:
            raise ValueError(f'Invalid source input: {name}')
        resolved = os.path.join(resolve_cached_string(path.parent, cache), path.name)
        if resolved != resolved_root and not resolved.startswith(prefix):
            raise ValueError(f'Invalid source input: {name}')
        try:
            before = path.lstat()
        except FileNotFoundError:
            results.append((name, None, None, None))
            continue
        if stat_module.S_ISLNK(before.st_mode):
            raise ValueError(f'Invalid source input: {name}')
        directory = stat_module.S_ISDIR(before.st_mode)
        fingerprint = directory_digest(path) if directory else digest(path)
        after = path.stat()
        if file_signature(before) != file_signature(after):
            raise RuntimeError(f'Input changed while restoring: {name}; retry the build')
        results.append((name, directory, fingerprint, file_signature(after)))
    return results


def restore_parallel(root, data, workers, verified, started):
    counts = {'restored': 0, 'changed': 0, 'missing': 0}
    names = iter(data['files'])
    processed = 0
    next_report = started + 2
    phase(f'input restore executor=process workers={workers} files_per_shard={RESTORE_BATCH_SIZE}')

    def next_batch():
        batch = []
        for _ in range(RESTORE_BATCH_SIZE):
            name = next(names, None)
            if name is None:
                break
            batch.append(name)
        return batch
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn')) as pool:
        pending = set()
        for _ in range(2 * workers):
            batch = next_batch()
            if batch:
                pending.add(pool.submit(restore_read_batch, str(root), batch))
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                results = future.result()
                batch = next_batch()
                if batch:
                    pending.add(pool.submit(restore_read_batch, str(root), batch))
                for name, directory, fingerprint, signature in results:
                    path = root / name
                    if signature is None:
                        counts['missing'] += 1
                        processed += 1
                        continue
                    # A previous alias may have updated this inode's mtime.
                    # Revalidate instead of applying a stale worker result.
                    current = path.lstat()
                    if file_signature(current) != signature:
                        _, directory, fingerprint, signature = restore_read_batch(str(root), [name])[0]
                        if signature is None:
                            counts['missing'] += 1
                            processed += 1
                            continue
                        current = path.stat()
                    record = data['files'][name]
                    executable = bool(signature[5] & 0o111)
                    if (directory != (record.get('kind') == 'directory')
                            or fingerprint != record['sha256']
                            or executable != record.get('executable', executable)):
                        if data.get('mtime_ceiling_ns', 0) >= time.time_ns():
                            raise RuntimeError('Snapshot outputs are newer than the host clock; synchronize clocks before restoring changed inputs')
                        os.utime(path, None, follow_symlinks=False)
                        counts['changed'] += 1
                        current = path.stat()
                    elif signature[3] != record['mtime_ns']:
                        os.utime(path, ns=(path.stat().st_atime_ns, record['mtime_ns']), follow_symlinks=False)
                        counts['restored'] += 1
                        current = path.stat()
                    if verified is not None and [current.st_dev, current.st_ino, current.st_size, current.st_mode] == [signature[i] for i in (0, 1, 2, 5)]:
                        verified[name] = {'sha256': fingerprint, 'kind': 'directory' if directory else 'file',
                                          'mtime_ns': current.st_mtime_ns, 'executable': bool(current.st_mode & 0o111),
                                          'stat': file_signature(current)}
                    processed += 1
                if time.perf_counter() >= next_report:
                    phase(f'input restore progress={processed}/{len(data["files"])}', started)
                    next_report = time.perf_counter() + 2
    print(json.dumps(counts))
    phase(f'input restore complete inputs={len(data["files"])}', started)


def restore(root, data, *, tools_validated=False, verified=None):
    canonical = Path(data['canonical_root']) if 'canonical_root' in data else root
    if root != canonical:
        enter(root, data, ['python3', 'build/scripts/incremental_workspace.py',
                           '--root', str(canonical), 'restore'])
    if not tools_validated:
        validate_tools(root, data)
    started = time.perf_counter()
    total = len(data['files'])
    phase(f'restoring transferred inputs total={total}')
    workers = restore_worker_count()
    if total >= RESTORE_PARALLEL_MIN_INPUTS and workers > 1 and sys.platform.startswith('linux'):
        restore_parallel(root, data, workers, verified, started)
        return
    next_report = started + 2
    counts = {'restored': 0, 'changed': 0, 'missing': 0}
    resolutions = {}
    resolved_root = resolve_cached_string(root, resolutions)
    root_prefix = resolved_root.rstrip(os.sep) + os.sep
    for processed, (name, record) in enumerate(data['files'].items(), 1):
        path = root / name
        # Reject traversal even for manifests provided with external snapshots.
        if Path(name).is_absolute() or '..' in Path(name).parts or path.is_symlink():
            raise ValueError(f'Invalid source input: {name}')
        resolved = os.path.join(resolve_cached_string(path.parent, resolutions), path.name)
        if resolved != resolved_root and not resolved.startswith(root_prefix):
            raise ValueError(f'Invalid source input: {name}')
        is_directory = record.get('kind') == 'directory'
        if not path.exists():
            counts['missing'] += 1
        else:
            before = path.stat()
            actual_directory = stat_module.S_ISDIR(before.st_mode)
            fingerprint = directory_digest(path) if actual_directory else digest(path)
            after_hash = path.stat()
            stable = file_signature(before) == file_signature(after_hash)
            executable = bool(after_hash.st_mode & 0o111)
            if (actual_directory != is_directory or fingerprint != record['sha256']
                    or executable != record.get('executable', executable)):
                if data.get('mtime_ceiling_ns', 0) >= time.time_ns():
                    raise RuntimeError('Snapshot outputs are newer than the host clock; synchronize clocks before restoring changed inputs')
                counts['changed'] += 1
                # A changed file with an old preserved mtime still must rebuild.
                os.utime(path, None)
            elif after_hash.st_mtime_ns != record['mtime_ns']:
                os.utime(path, ns=(after_hash.st_atime_ns, record['mtime_ns']))
                counts['restored'] += 1
            current = path.stat()
            if verified is not None and stable and (before.st_dev, before.st_ino, before.st_size, before.st_mode) == (
                    current.st_dev, current.st_ino, current.st_size, current.st_mode):
                verified[name] = {'sha256': fingerprint, 'kind': 'directory' if actual_directory else 'file',
                                  'mtime_ns': current.st_mtime_ns, 'executable': bool(current.st_mode & 0o111),
                                  'stat': file_signature(current)}
        now = time.perf_counter()
        if now >= next_report:
            phase(f'input restore progress={processed}/{total}', started)
            next_report = now + 2
    print(json.dumps(counts))
    phase(f'input restore complete inputs={total}', started)


def restore_identity(root):
    return {'manifest_sha256': digest(root / MANIFEST), **instance_identity(root),
            'physical_root': os.environ.get(PHYSICAL_ROOT_ENV, str(root))}


def verified_inputs_path(build):
    token = os.environ.get(VERIFIED_RUN_ENV, '')
    if not re.fullmatch('[0-9a-f]{32}', token):
        return None
    return build / '.incremental' / ('verified-inputs.' + token + '.state')


def load_verified_inputs(root, build):
    global _TOOL_PROOFS, _TOOL_PROOF_ROOT
    path = verified_inputs_path(build)
    if path is None:
        return None
    try:
        expected, separator, content = path.read_bytes().partition(b'\n')
        if not separator or hashlib.sha256(content).hexdigest().encode() != expected:
            return None
        data = json.loads(content)
        if (isinstance(data, dict) and data.get('version') == 1 and data.get('identity') == restore_identity(root)
                and data.get('run') == os.environ[VERIFIED_RUN_ENV]
                and isinstance(data.get('files'), dict)):
            if isinstance(data.get('tools'), dict):
                _TOOL_PROOF_ROOT, _TOOL_PROOFS = str(root), data['tools']
            return data['files']
    except (OSError, ValueError):
        pass
    return None


def acknowledge_successful_baseline(root, data=None):
    # Successful finish must publish both files before the build can return.
    # Other restore-cache writes remain best effort, with a conservative recheck.
    identity = restore_identity(root)
    if data and data.get('pending_retained_inputs'):
        identity['pending_retained_inputs'] = True
    destination = restore_state_path(root)
    try:
        if json.loads(destination.read_text()) == identity:
            return
    except (OSError, ValueError):
        pass
    write_manifest(destination, identity)


def write_restore_state(root, identity):
    try:
        write_manifest(restore_state_path(root), identity)
    except OSError as error:
        # The manifest remains valid. A stale/missing cache causes a conservative
        # recheck next time; it must not turn a successful product into failure.
        phase(f'warning: cannot save input restore state; next entry will recheck: {error}')


def restore_transferred_snapshot(root, data, *, tools_validated=False):
    """Restore once per baseline and physical path, preserving later edits."""
    started = time.perf_counter()
    identity = restore_identity(root)
    state = restore_state_path(root)
    try:
        previous = json.loads(state.read_text())
    except (FileNotFoundError, ValueError):
        previous = None
    if previous != identity:
        reason = 'state-missing-or-invalid' if previous is None else 'baseline-or-instance-changed'
        phase(f'input restore required reason={reason}')
        build_relative = data.get('build_dir')
        journal = verified_inputs_path(root / build_relative) if build_relative else None
        verified = {} if journal is not None else None
        if verified is None:
            restore(root, data, tools_validated=tools_validated)
        else:
            cloned, remaining = partition_cloned_inputs(root, data)
            verified.update(cloned)
            restore(root, dict(data, files=remaining), tools_validated=tools_validated, verified=verified)
            if remaining:
                recheck_cloned_inputs(root, data, cloned, verified)
            started_write = time.perf_counter()
            temporary = journal.with_name(journal.name + f'.{os.getpid()}.tmp')
            try:
                journal.parent.mkdir(parents=True, exist_ok=True)
                content = json.dumps({'version': 1, 'run': os.environ[VERIFIED_RUN_ENV],
                                      'identity': identity, 'files': verified,
                                      'tools': _TOOL_PROOFS if _TOOL_PROOF_ROOT == str(root) else {}},
                                     separators=(',', ':')).encode()
                temporary.write_bytes(hashlib.sha256(content).hexdigest().encode() + b'\n' + content)
                os.replace(temporary, journal)
                phase(f'entry verification saved inputs={len(verified)}', started_write)
            except OSError as error:
                phase(f'warning: cannot save entry verification; finish will hash normally: {error}')
            finally:
                temporary.unlink(missing_ok=True)
        write_restore_state(root, identity)
    else:
        phase('input restore skipped reason=baseline-and-instance-match', started)


def private_mountpoint(canonical):
    replace_symlink = False
    try:
        replace_symlink = canonical.is_symlink()
        # A symlink will be replaced privately; its target is irrelevant and
        # may refer to a previous job on an unavailable filesystem.
        exists = not replace_symlink and canonical.is_dir()
    except PermissionError:
        exists = False
    if exists and not replace_symlink:
        # The bind below shadows this directory only inside bubblewrap's
        # private mount namespace. A retained preheat workspace may be nonempty;
        # neither it nor another consumer's namespace is modified by this bind.
        return []
    # Present a missing CI path only inside this namespace. Rebind existing
    # siblings to preserve HOME/tools, without creating host mount directories.
    ancestor = canonical.parent
    while True:
        try:
            if ancestor.exists():
                break
        except PermissionError:
            pass
        ancestor = ancestor.parent
    args = ['--tmpfs', str(ancestor)]
    try:
        children = sorted(ancestor.iterdir())
    except PermissionError:
        # A CI root under /root is commonly inaccessible on a developer host.
        # Its private namespace replacement needs no inaccessible siblings.
        children = []
    for child in children:
        if replace_symlink and child == canonical:
            # Replace a stale job alias with a directory only in this private
            # parent. Keep the host link and its previous-job target untouched.
            continue
        if child.is_symlink():
            args += ['--symlink', os.readlink(child), str(child)]
        elif child.is_file() and child.stat().st_size <= 16 * 1024 * 1024 and os.access(child, os.W_OK):
            # npm and other tools atomically replace HOME configuration files;
            # a file bind mount would make that fail with EBUSY. Private copies
            # retain original permissions and support normal rename semantics.
            fd = os.open(child, os.O_RDONLY)
            os.set_inheritable(fd, True)
            args += ['--perms', format(child.stat().st_mode & 0o777, '04o'),
                     '--file', str(fd), str(child)]
        else:
            args += ['--bind', str(child), str(child)]
    return [*args, '--dir', str(canonical)]


def ensure_bwrap():
    if shutil.which('bwrap'):
        return
    root_command = 'apt update && apt install -y bubblewrap'
    manual_command = 'sudo apt update && sudo apt install -y bubblewrap'
    retry_message = 'After installation, rerun the original build command.'
    if os.geteuid() != 0:
        raise RuntimeError('Cross-path reuse requires bubblewrap (bwrap), which is not installed. '
                           'The current user is not root, so automatic installation is unavailable.\n'
                           f'Run: {manual_command}\n{retry_message}')
    print('incremental workspace: bwrap is missing; installing bubblewrap as root: '
          'apt update && apt install -y bubblewrap', flush=True)
    try:
        subprocess.run(['apt', 'update'], check=True)
        subprocess.run(['apt', 'install', '-y', 'bubblewrap'], check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f'Automatic bubblewrap installation failed: {error}.\n'
                           f'Run as root: {root_command}\n{retry_message}') from error
    if not shutil.which('bwrap'):
        raise RuntimeError('The installation command completed, but bwrap is still unavailable. '
                           f'Check PATH or run as root: {root_command}\n{retry_message}')


def enter(root, data, command):
    canonical = Path(data['canonical_root'])
    if not canonical.is_absolute() or canonical == Path('/'):
        raise ValueError('canonical_root must be an absolute workspace directory')
    env = os.environ.copy()
    env['OHOS_INCREMENTAL_ENTERED'] = str(canonical)
    env['OHOS_INCREMENTAL_ENTERED_PID'] = str(os.getpid())
    env['OHOS_INCREMENTAL_BUILD_TIME'] = data.get('build_time', '')
    env['OHOS_INCREMENTAL_BUILD_DATETIME'] = data.get('build_datetime', '')
    # HB rotates ccache.log before building. Distinct physical checkouts must
    # not rotate each other's log when they share HOME and the CI logical root.
    # Preserve the physical identity across the child entered at canonical.
    if not env.get('CCACHE_LOG_SUFFIX'):
        stat = root.stat()
        identity = f'{root}:{stat.st_dev}:{stat.st_ino}'
        env['CCACHE_LOG_SUFFIX'] = 'incremental-' + hashlib.sha256(identity.encode()).hexdigest()[:16]
    if root == canonical:
        phase('mapped workspace ready')
        validate_tools(root, data)
        restore_transferred_snapshot(root, data, tools_validated=True)
        os.chdir(root)
        os.execvpe(command[0], command, env)
    ensure_bwrap()
    env[PHYSICAL_ROOT_ENV] = str(root)
    started = time.perf_counter()
    print(f'incremental workspace: mapping {root} to {canonical}', flush=True)
    mountpoint_args = private_mountpoint(canonical)
    phase('private mountpoint prepared', started)
    # Validate tools inside the mapped root: absolute CI symlinks can be
    # intentionally unresolved in the physical checkout before this bind.
    checked_command = ['python3', 'build/scripts/incremental_workspace.py',
                       '--root', str(canonical), 'enter', '--', *command]
    args = ['bwrap', '--die-with-parent', '--bind', '/', '/', *mountpoint_args, '--proc', '/proc',
            '--dev-bind', '/dev', '/dev', '--bind', str(root), str(canonical),
            '--chdir', str(canonical), '--', *checked_command]
    os.execvpe(args[0], args, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest='mode', required=True)
    for mode in ('capture', 'audit'):
        p = sub.add_parser(mode)
        p.add_argument('--build-dir', default='out/wukong100')
        p.add_argument('--target', default='make_all')
        if mode == 'capture':
            p.add_argument('--allow-dirty', action='store_true')
            p.add_argument('--manifest', type=Path, help='optional manifest destination; default opts in this workspace')
    sub.add_parser('restore')
    for mode in ('prepare', 'finish'):
        p = sub.add_parser(mode)
        p.add_argument('arguments', nargs=argparse.REMAINDER)
    p = sub.add_parser('enter')
    p.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = args.root.absolute()
    if args.mode in ('capture', 'audit'):
        build = root / args.build_dir
        if args.mode == 'capture':
            capture(root, build, args.target, args.allow_dirty, args.manifest)
        else:
            code, count, output = audit(root, build, args.target)
            print(output, end='')
            print(f'planned_steps={count}', file=sys.stderr)
            return code
    elif args.mode in ('prepare', 'finish'):
        arguments = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
        enabled = activate_product_policy(root, arguments)
        if not enabled:
            if args.mode == 'prepare':
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith('OHOS_INCREMENTAL_')}
                os.chdir(root)
                os.execvpe('bash', ['bash', './build.sh', *arguments], env)
            return 0
        if args.mode == 'prepare':
            os.environ[VERIFIED_RUN_ENV] = uuid.uuid4().hex
            request = build_request(arguments)
            if request.product_name:
                cache = request_build_dir(root, request) / '.incremental'
                for journal in cache.glob('verified-inputs.*.state'):
                    try:
                        journal.unlink(missing_ok=True)
                    except OSError as error:
                        phase(f'warning: cannot remove previous entry verification: {error}')
            prepare_build(root, arguments)
            # No mapping was necessary. Re-enter the original shell once with
            # a guard; do not return to a second copy of the build pipeline.
            env = os.environ.copy()
            env['OHOS_INCREMENTAL_ENTERED'] = str(root)
            env['OHOS_INCREMENTAL_ENTERED_PID'] = str(os.getpid())
            os.chdir(root)
            os.execvpe('bash', ['bash', './build.sh', *arguments], env)
        else:
            finish_build(root, arguments)
    else:
        if args.mode == 'enter' and os.environ.get('OHOS_INCREMENTAL_PRODUCT_POLICY'):
            if not activate_product_policy(root):
                raise ValueError('Mapped workspace product feature is disabled')
        data = json.loads((root / MANIFEST).read_text())
        if data.get('version') != 1:
            raise ValueError('Unsupported manifest version')
        if args.mode == 'restore':
            restore(root, data)
        else:
            command = args.command
            if command[:1] == ['--']:
                command = command[1:]
            if not command:
                raise ValueError('enter requires a command after --')
            enter(root, data, command)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(f'incremental workspace: {error}', file=sys.stderr)
        sys.exit(1)
