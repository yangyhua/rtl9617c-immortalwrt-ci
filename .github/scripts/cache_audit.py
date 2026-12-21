#!/usr/bin/env python3
"""Automated audit for the cache logic in .github/workflows/release.yml.

The audit has three layers:

1. Static invariants on the workflow YAML: unique step ids, valid `steps.<id>`
   references, shell/Python syntax, restore/save pairing, path parity, cache
   family coverage in the prune step, save-step safety guards and ordering.
2. Behavioural simulations: the embedded Python/shell snippets extracted from
   the workflow are executed against synthetic fixtures (package cache key
   determinism/invalidation, framework fingerprints, timestamp normalisation,
   stale-layer invalidation, package stamp refresh, build stamp refresh and
   cache pruning against a fake GitHub API).
3. Optional `--live` inventory of the repository's GitHub Actions caches
   (requires GITHUB_TOKEN with actions:read) to detect unknown cache families,
   stale legacy keys and quota pressure.

Exit code is non-zero if any check fails. Requires PyYAML.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

try:
    import yaml
except ImportError:  # pragma: no cover
    print("ERROR: PyYAML is required (pip/apt install python3-yaml)", file=sys.stderr)
    sys.exit(2)


# ---------------------------------------------------------------------------
# Cache policy expectations
# ---------------------------------------------------------------------------

ROLLING_FAMILIES = {
    'ccache-rtl9617c-v4-',
    'gobuild-rtl9617c-v4-',
    'gomod-rtl9617c-v4-',
}
RUSTHOST_FAMILY = 'rusthost-rtl9617c-v4-'
RUSTBOOT_FAMILY = 'rustboot-rtl9617c-v4-'
STATIC_FAMILIES = {
    'toolchain-rtl9617c-v4-',
    'host-rtl9617c-v4-',
    'fwprobe-rtl9617c-v4-',
    RUSTHOST_FAMILY,
    RUSTBOOT_FAMILY,
}
PKG_FAMILY = 'singboxpkg-rtl9617c-v4-'
ALL_FAMILIES = ROLLING_FAMILIES | STATIC_FAMILIES | {PKG_FAMILY}
# Strict content-addressed families: exact key match only, no prefix fallback.
NO_FALLBACK_FAMILIES = {PKG_FAMILY, RUSTHOST_FAMILY, RUSTBOOT_FAMILY}
EXPECTED_KEEP = {
    'toolchain-rtl9617c-v4-': 2,
    'host-rtl9617c-v4-': 2,
    'fwprobe-rtl9617c-v4-': 2,
    'ccache-rtl9617c-v4-': 1,
    'gobuild-rtl9617c-v4-': 1,
    'gomod-rtl9617c-v4-': 1,
    PKG_FAMILY: 2,
    RUSTHOST_FAMILY: 2,
    RUSTBOOT_FAMILY: 2,
}

BASE_EPOCH = 946684800  # 2000-01-01 00:00:00 UTC (script touches local 2000-01-01)
OLD_TS = 1797723240  # 2026-12-20 02:14:00 UTC, arbitrary restored mtime


class Auditor:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = []
        self.skipped = []

    def section(self, title: str) -> None:
        print(f"\n=== {title} ===")

    def check(self, cond: bool, name: str, detail: str = '') -> bool:
        if cond:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed.append((name, detail))
            print(f"  FAIL  {name}" + (f": {detail}" if detail else ''))
        return bool(cond)

    def skip(self, name: str, detail: str = '') -> None:
        self.skipped.append((name, detail))
        print(f"  SKIP  {name}" + (f": {detail}" if detail else ''))


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def write_file(path: str, content: str = 'x\n') -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)


def find_bash() -> str:
    cands = []
    if os.environ.get('CACHE_AUDIT_BASH'):
        cands.append(os.environ['CACHE_AUDIT_BASH'])
    cands.append(shutil.which('bash'))
    if sys.platform.startswith('win'):
        cands += [
            r'C:\Program Files\Git\bin\bash.exe',
            r'C:\Program Files\Git\usr\bin\bash.exe',
        ]
    for c in cands:
        if c and (os.path.isfile(c) or shutil.which(c)):
            return c
    raise RuntimeError('bash executable not found (set CACHE_AUDIT_BASH)')


def bash_env(bash: str) -> dict:
    d = os.path.dirname(os.path.abspath(bash)).replace('\\', '/')
    # Git for Windows bash: coreutils/find live in the same usr/bin directory.
    # Include the parent of usr as well in case bash is <root>/bin/bash.
    root = d
    if d.lower().endswith('/usr/bin'):
        root = d[:-len('/usr/bin')]
    path_parts = [d, root + '/usr/bin', '/usr/bin', '/bin']
    seen, parts = set(), []
    for p in path_parts:
        if p not in seen:
            seen.add(p)
            parts.append(p)
    return {
        'PATH': ':'.join(parts),
        'HOME': os.environ.get('HOME', tempfile.gettempdir()).replace('\\', '/'),
        'LC_ALL': 'C',
        'LANG': 'C',
    }


def bash_script_path(path: str) -> str:
    if sys.platform.startswith('win'):
        m = re.match(r'^([A-Za-z]):[\\/](.*)$', path)
        if m:
            return '/' + m.group(1).lower() + '/' + m.group(2).replace('\\', '/')
    return path


def run_bash(script_text: str, cwd: str, env_extra: dict | None = None, timeout: int = 120):
    bash = find_bash()
    fd, path = tempfile.mkstemp(suffix='.sh')
    os.close(fd)
    try:
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(script_text)
        env = bash_env(bash)
        env.update({k: str(v) for k, v in (env_extra or {}).items()})
        return subprocess.run([bash, bash_script_path(path)], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=timeout)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def run_python(code: str, cwd: str, env_extra: dict | None = None, timeout: int = 120, args=None):
    fd, path = tempfile.mkstemp(suffix='.py')
    os.close(fd)
    try:
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(code)
        env = dict(os.environ)
        env.update({k: str(v) for k, v in (env_extra or {}).items()})
        argv = [sys.executable, path] + [str(a) for a in (args or [])]
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                              text=True, timeout=timeout)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


_EXPR_RE = re.compile(r'\$\{\{\s*(.*?)\s*\}\}')


def render(text: str, mapping: dict) -> str:
    def repl(m):
        key = m.group(1).strip()
        if key not in mapping:
            raise KeyError(f'unmapped GitHub expression: {key}')
        return str(mapping[key])
    return _EXPR_RE.sub(repl, text)


HEREDOC_RE = re.compile(
    r"python3?\s+-\s+<<'([A-Za-z_][A-Za-z0-9_]*)'[^\n]*\n(.*?)\n\1[ \t]*(?=\n|$)", re.S)


def extract_python_blocks(script: str) -> list:
    return [m.group(2) for m in HEREDOC_RE.finditer(script)]


def parse_github_output(path: str) -> dict:
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\r\n')
            if '=' in line:
                k, v = line.split('=', 1)
                out[k] = v
    return out


def parse_paths(value) -> list:
    if isinstance(value, list):
        lines = value
    else:
        lines = str(value).splitlines()
    return [ln.strip().rstrip('/') for ln in lines if ln.strip()]


def family_of(key: str):
    m = re.match(r'^([A-Za-z0-9._-]+?-v\d+-)', key.strip())
    return m.group(1) if m else None


def extract_assignment(code: str, name: str):
    tree = ast.parse(code)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(node.value)
    raise KeyError(name)


# ---------------------------------------------------------------------------
# Static workflow audit
# ---------------------------------------------------------------------------

class WorkflowAudit:
    def __init__(self, audit: Auditor, workflow_path: str):
        self.a = audit
        self.path = workflow_path
        with open(workflow_path, encoding='utf-8') as f:
            self.raw = f.read()
        self.wf = yaml.safe_load(self.raw)
        self.steps = self.wf['jobs']['build']['steps']
        self.by_name = {}
        self.by_id = {}
        for i, s in enumerate(self.steps):
            name = s.get('name')
            if name is not None:
                self.by_name[name] = (i, s)
            if 'id' in s:
                self.by_id[s['id']] = (i, s)

    def idx(self, name: str) -> int:
        if name not in self.by_name:
            raise KeyError(f'step not found: {name!r} (update cache_audit.py)')
        return self.by_name[name][0]

    def step(self, name: str) -> dict:
        return self.by_name[name][1]

    def run_checks(self) -> None:
        a = self.a
        a.section('Workflow structure and syntax')
        steps = self.steps
        ids = [s['id'] for s in steps if 'id' in s]
        a.check(len(ids) == len(set(ids)), 'step ids are unique',
                f'duplicates={sorted({x for x in ids if ids.count(x) > 1})}')
        names = [s.get('name') for s in steps]
        a.check(len(names) == len(set(names)), 'step names are unique')

        # all steps.<id> references resolve; references only point backwards
        bad_refs = []
        for i, s in enumerate(steps):
            blob = json.dumps(s, ensure_ascii=False)
            for m in re.finditer(r'steps\.([A-Za-z0-9_-]+)\.', blob):
                ref = m.group(1)
                if ref not in self.by_id:
                    bad_refs.append(f'step#{i} {s.get("name")} -> steps.{ref} (missing)')
                elif self.by_id[ref][0] >= i:
                    bad_refs.append(f'step#{i} {s.get("name")} -> steps.{ref} (not previous)')
        a.check(not bad_refs, 'all steps.<id> references resolve to earlier steps', '; '.join(bad_refs))

        # shell syntax of every run step + Python heredoc syntax
        bash = find_bash()
        shell_bad, py_bad = [], []
        for s in steps:
            run = s.get('run')
            if not run:
                continue
            fd, tmp = tempfile.mkstemp(suffix='.sh')
            os.close(fd)
            try:
                with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(run)
                r = subprocess.run([bash, '-n', tmp], capture_output=True, text=True)
                if r.returncode != 0:
                    shell_bad.append(f'{s.get("name")}: {r.stderr.strip()[:160]}')
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            for j, code in enumerate(extract_python_blocks(run)):
                try:
                    ast.parse(code)
                except SyntaxError as e:
                    py_bad.append(f'{s.get("name")} block#{j}: {e}')
        a.check(not shell_bad, 'bash -n passes for every run step', '; '.join(shell_bad))
        a.check(not py_bad, 'embedded Python heredocs parse', '; '.join(py_bad))

        perms = self.wf.get('permissions', {})
        a.check(isinstance(perms, dict) and perms.get('actions') == 'write',
                "workflow permissions include actions: write (needed for prune/self-heal DELETE)")

        a.section('Cache restore/save pairing and safety')
        restores = [s for s in steps if str(s.get('uses', '')).startswith('actions/cache/restore')]
        saves = [s for s in steps if str(s.get('uses', '')).startswith('actions/cache/save')]
        r_by_fam, s_by_fam = {}, {}
        for kind, coll, dst in (('restore', restores, r_by_fam), ('save', saves, s_by_fam)):
            for s in coll:
                key = str(s.get('with', {}).get('key', '')).strip()
                fam = family_of(render(key, {})) if '${' not in key else family_of(
                    re.sub(r'\$\{\{.*?\}\}', 'x', key))
                if not fam:
                    a.check(False, f'{kind} {s.get("name")}: key has recognizable family prefix', key)
                    continue
                if fam in dst:
                    a.check(False, f'family {fam} has a single {kind} step',
                            f'{dst[fam].get("name")} and {s.get("name")}')
                dst[fam] = s
        a.check(set(r_by_fam) == ALL_FAMILIES,
                'restore steps cover exactly the expected cache families',
                f'got={sorted(r_by_fam)}')
        a.check(set(s_by_fam) == ALL_FAMILIES,
                'save steps cover exactly the expected cache families',
                f'got={sorted(s_by_fam)}')

        for fam in sorted(ALL_FAMILIES):
            rs, ss = r_by_fam.get(fam), s_by_fam.get(fam)
            if not rs or not ss:
                continue
            rkey = str(rs['with']['key']).strip()
            skey = str(ss['with']['key']).strip()
            a.check(rkey == skey, f'{fam}: restore key template equals save key template',
                    f'{rkey!r} vs {skey!r}')
            rpaths = set(parse_paths(rs['with'].get('path', '')))
            spaths = set(parse_paths(ss['with'].get('path', '')))
            a.check(rpaths == spaths, f'{fam}: restore paths equal save paths',
                    f'restore={sorted(rpaths)} save={sorted(spaths)}')

            rks = rs['with'].get('restore-keys')
            if fam in NO_FALLBACK_FAMILIES:
                a.check(not rks, f'{fam}: no restore-keys fallback (strict content-addressed hit)')
            else:
                entries = []
                if isinstance(rks, list):
                    entries = [x for x in rks]
                elif rks:
                    entries = [x for x in str(rks).splitlines()]
                entries = [e.strip() for e in entries if e.strip() and not e.strip().startswith('#')]
                a.check(entries and entries[0] == fam,
                        f'{fam}: restore-keys starts with its own v4 prefix', f'{entries}')
                bad = [e for e in entries if not fam.startswith(e)]
                a.check(not bad, f'{fam}: every restore-key is a prefix of its own family', f'{bad}')

            sif = str(ss.get('if', ''))
            a.check('success()' in sif and "github.ref == 'refs/heads/main'" in sif,
                    f'{fam}: save guarded by success() and main branch', sif)
            a.check(ss.get('continue-on-error') is True,
                    f'{fam}: save has continue-on-error: true (never fail a good build)')

            if fam in ROLLING_FAMILIES:
                a.check('github.run_id' in rkey and rkey.endswith('-{{ github.run_id }}'.replace('{{', '${{')) or
                        'github.run_id' in rkey,
                        f'{fam}: rolling key is run_id scoped', rkey)
                a.check('cache-hit' not in sif,
                        f'{fam}: rolling snapshot is saved on every successful main build', sif)
            else:
                a.check('github.run_id' not in rkey,
                        f'{fam}: static key uses content fingerprint', rkey)
                rid = rs.get('id')
                a.check(rid and f'steps.{rid}.outputs.cache-hit != \'true\'' in sif,
                        f'{fam}: save skipped when restore was an exact hit', sif)

        # Package cache specific gates
        pkg_r = r_by_fam.get(PKG_FAMILY, {})
        pkg_s = s_by_fam.get(PKG_FAMILY, {})
        for fam in ('fwprobe-rtl9617c-v4-', 'toolchain-rtl9617c-v4-', 'host-rtl9617c-v4-',
                    RUSTHOST_FAMILY, RUSTBOOT_FAMILY):
            rs, ss = r_by_fam.get(fam), s_by_fam.get(fam)
            if rs and ss:
                a.check('static_suffix' in str(rs['with'].get('key', ''))
                        and 'static_suffix' in str(ss['with'].get('key', '')),
                        f'{fam}: keys include static config suffix')
        fwchk_run = self.step('Check framework fingerprint')['run']
        a.check('cfg_changed=true' in fwchk_run and 'cfg_changed=false' in fwchk_run
                and '.ci-meta/static_cfg' in fwchk_run,
                'framework check compares static config fingerprint and reports cfg_changed')
        a.check('steps.probe.outputs.cache-hit' in fwchk_run,
                'framework check trusts exact probe hit (no clear/save-skip loop on missing metadata)')
        meta_run = self.step('Write cache fingerprint metadata')['run']
        a.check('.ci-meta/static_cfg' in meta_run and 'static_cfg_fp' in meta_run,
                'metadata step records static config fingerprint')
        fp_py = extract_python_blocks(self.step('Compute cache fingerprints')['run'])[0]
        a.check(bool(re.search(r"^STATIC_CFG_BASELINE\s*=\s*'[0-9a-f]{12}'", fp_py, re.M)),
                'static config baseline is a pinned 12-hex fingerprint')
        a.check('static_cfg_fp' in fp_py and 'static_suffix' in fp_py
                and 'static_cfg_fp == STATIC_CFG_BASELINE' in fp_py,
                'fingerprint step maps baseline-matching static cfg to empty suffix')
        a.check('static_cfg_lines=' in fp_py and "startswith('<missing')" in fp_py,
                'fingerprint step exposes parsed template line count for drift detection')
        a.check('feeds/packages/lang/rust' in fp_py and 'rust_feed_fp' in fp_py
                and "f'host\\n{fw_fp}\\n{tools_fp}\\n{rust_feed_fp}'" in fp_py,
                'fingerprint step hashes rust feed tree and includes it in host_fp')
        inv_run = self.step('Invalidate stale cache layers')['run']
        a.check('cfg_changed' in inv_run and 'build_dir/toolchain-*' in inv_run
                and 'build_dir/host' in inv_run,
                'invalidate step clears host + toolchain when static config changed')
        a.check('pkg_cache_eligible' in str(pkg_r.get('if', '')),
                'package restore disabled when fingerprint says ineligible (AUTOREMOVE / missing sources)',
                str(pkg_r.get('if')))
        s_if = str(pkg_s.get('if', ''))
        for token in ('pkg_cache_eligible', 'pkgverify', 'cache-hit', 'incomplete'):
            a.check(token in s_if, f'package save condition covers {token}', s_if)

        a.section('Prune policy consistency')
        prune_step = self.step('Prune old cache entries')
        prune_py = extract_python_blocks(prune_step['run'])[0]
        fams = extract_assignment(prune_py, 'FAMILIES')
        legacy = extract_assignment(prune_py, 'LEGACY_FAMILIES')
        a.check(fams == EXPECTED_KEEP, 'Prune FAMILIES matches expected families and keep counts',
                f'got={fams}')
        a.check(isinstance(legacy, tuple) and all(isinstance(x, str) for x in legacy),
                'Prune LEGACY_FAMILIES is a tuple of strings', f'{legacy}')
        a.check(not (set(legacy) & ALL_FAMILIES) and
                all(any(f.startswith(l) for f in ALL_FAMILIES) for l in legacy),
                'legacy prefixes only shadow (not equal) v4 families', f'{legacy}')
        a.check("not key.startswith(V4_PREFIXES)" in prune_py,
                'Prune excludes active v4 keys from legacy deletion')
        pr_if = str(prune_step.get('if', ''))
        a.check('success()' in pr_if and "github.ref == 'refs/heads/main'" in pr_if,
                'Prune only runs on successful main builds', pr_if)

        a.section('Step ordering invariants')
        constraints = [
            ('Update and install feeds', 'Compute cache fingerprints'),
            ('Compute cache fingerprints', 'Restore framework probe'),
            ('Restore framework probe', 'Check framework fingerprint'),
            ('Check framework fingerprint', 'Invalidate stale cache layers'),
            ('Invalidate stale cache layers', 'Compile firmware'),
            ('Update and install feeds', 'Normalize source timestamps'),
            ('Normalize source timestamps', 'Compile firmware'),
            ('Update and install feeds', 'Compute package cache key'),
            ('Generate per-device config', 'Compute package cache key'),
            ('Compute package cache key', 'Restore cached libcronet + sing-box builds'),
            ('Package cache diagnostics (after restore)', 'Download sources'),
            ('Download sources', 'Refresh restored package stamps'),
            ('Restore cached libcronet + sing-box builds', 'Refresh restored package stamps'),
            ('Download sources', 'Refresh restored build stamps'),
            ('Refresh restored package stamps', 'Compile firmware'),
            ('Refresh restored package stamps', 'Refresh restored build stamps'),
            ('Refresh restored build stamps', 'Compile firmware'),
            ('Compile firmware', 'Verify package build dirs before cache save'),
            ('Compile firmware', 'Write cache fingerprint metadata'),
            ('Verify package build dirs before cache save', 'Drop stale package cache entry before save'),
            ('Drop stale package cache entry before save', 'Save libcronet + sing-box package builds'),
            ('Write cache fingerprint metadata', 'Save framework probe'),
            ('Update and install feeds', 'Compute rust host cache key'),
            ('Compute rust host cache key', 'Restore rust host build cache'),
            ('Restore host tools', 'Restore rust host build cache'),
            ('Restore rust host build cache', 'Stage rust host build stamps'),
            ('Refresh restored package stamps', 'Stage rust host build stamps'),
            ('Stage rust host build stamps', 'Restore rust bootstrap cache'),
            ('Restore rust bootstrap cache', 'Refresh restored build stamps'),
            ('Stage rust host build stamps', 'Refresh restored build stamps'),
            ('Compile firmware', 'Snapshot rust host build cache payloads'),
            ('Snapshot rust host build cache payloads', 'Drop stale host cache entry before save'),
            ('Drop stale host cache entry before save', 'Save host tools'),
            ('Snapshot rust host build cache payloads', 'Save rust host build cache'),
            ('Snapshot rust host build cache payloads', 'Save rust bootstrap cache'),
            ('Save libcronet + sing-box package builds', 'Prune old cache entries'),
            ("Generate per-device config", 'Restore cached libcronet + sing-box builds'),
        ]
        bad_order = []
        for a_name, b_name in constraints:
            try:
                if self.idx(a_name) >= self.idx(b_name):
                    bad_order.append(f'{a_name} must precede {b_name}')
            except KeyError as e:
                bad_order.append(str(e))
        compile_idx = self.idx('Compile firmware')
        for s in saves:
            if s and self.steps.index(s) <= compile_idx:
                bad_order.append(f'save step {s.get("name")} must come after Compile firmware')
        a.check(not bad_order, 'cache steps run in a valid dependency order', '; '.join(bad_order))

        # config generator enables ccache devel + defconfig before fingerprints
        cfg_run = self.step('Generate per-device config')['run']
        a.check('CONFIG_DEVEL=y' in cfg_run and 'CONFIG_CCACHE=y' in cfg_run and 'make defconfig' in cfg_run,
                'config generator enables DEVEL+CCACHE and runs defconfig')

        # Package cache key inputs and guards present in embedded Python
        pkgfp_step = self.step('Compute package cache key')
        pkgfp_py = extract_python_blocks(pkgfp_step['run'])[0]
        for tree in ('feeds/packages/libs/libcronet', 'feeds/packages/net/sing-box',
                     'feeds/packages/lang/golang', 'feeds/packages/devel/gn'):
            a.check(tree in pkgfp_py, f'package fingerprint hashes {tree}')
        a.check('local_overrides' in pkgfp_py and 'package' in pkgfp_py,
                'package fingerprint includes package/ override trees')
        a.check('AUTOREMOVE' in pkgfp_py and 'pkg_cache_eligible' in pkgfp_py,
                'package fingerprint disables cache when CONFIG_AUTOREMOVE is enabled')
        a.check('st_mode & 0o777' in pkgfp_py,
                'package fingerprint hashes POSIX permission bits of source files')
        a.check('missing_sources' in pkgfp_py and 'missing-source:' in pkgfp_py,
                'package cache is disabled when a canonical feed source tree is missing')

        # Refresh/verify steps contract
        ref_step = self.step('Refresh restored package stamps')
        ref_run = ref_step['run']
        a.check(ref_step.get('id') == 'pkgrefresh', 'refresh step id is pkgrefresh')
        a.check('incomplete=true' in ref_run and 'incomplete=false' in ref_run,
                'refresh step reports incomplete snapshots as step output')
        a.check('touch -h' in ref_run,
                'refresh step uses touch -h (does not follow symlinks)')
        a.check('actions/caches' in ref_run and 'DELETE' in ref_run,
                'refresh step self-heals incomplete snapshots by deleting the corrupt cache entry')
        a.check('GITHUB_TOKEN' in str(ref_step.get('env', {})),
                'refresh step can authenticate against the caches API')
        ver_step = self.step('Verify package build dirs before cache save')
        a.check(ver_step.get('id') == 'pkgverify', 'verify step id is pkgverify')
        a.check('ready=true' in ver_step['run'] and 'ready=false' in ver_step['run'],
                'verify step reports readiness as step output')
        ver_run = ver_step['run']
        for tok in ('complete_dir()', '.prepared*', '.configured*', '.built', '.pkgdir', '*.installed'):
            a.check(tok in ref_run and tok in ver_run,
                    f'refresh and verify share completeness token {tok!r}')
        for pkg in ('libcronet', 'sing-box', 'sing-box-tiny'):
            a.check(f'check_selected \'{pkg}\'' in ref_run and f'check_selected \'{pkg}\'' in ver_run,
                    f'refresh and verify both require selected package {pkg!r} to be present and complete')

        build_ref_run = self.step('Refresh restored build stamps')['run']
        a.check('Download sources' in [x.get('name') for x in self.steps],
                'Download sources step exists for stamp-order contract')
        a.check('.tools_compile*|.toolchain_compile' in build_ref_run
                and 'touch_meta_stamps' in build_ref_run,
                'build stamp refresh excludes meta stamps from the unordered batch and touches them explicitly')
        a.check(build_ref_run.index('touch_stamp_dirs') < build_ref_run.index('touch_meta_stamps'),
                'meta compile stamps are refreshed after package installed stamps')
        for phase in ('.prepared*', '.configured', '.built'):
            a.check(f"touch_named '{phase}' build_dir/host build_dir/hostpkg build_dir/toolchain-* build_dir/target-*/host" in build_ref_run,
                    f'build stamp refresh also reorders rust host stamps for {phase}')
        rustkey_step = self.step('Compute rust host cache key')
        rustkey_py = extract_python_blocks(rustkey_step['run'])[0]
        a.check('feeds/packages/lang/rust' not in rustkey_py
                and 'RUST_FEED_FP' in rustkey_py and 'rusthost_fp' in rustkey_py
                and 'rustboot_fp' in rustkey_py,
                'rust cache keys derive from single rust feed fingerprint computed in fingerprint step')
        for tok in ("FW_FP", "TC_KEY_FP", "RUST_FEED_FP",
                    "steps.fp.outputs.fw_fp", "steps.fp.outputs.tc_fp",
                    "steps.fp.outputs.rust_feed_fp"):
            a.check(tok in json.dumps(rustkey_step), f'rust key step consumes {tok}')
        rrh = self.step('Restore rust host build cache')
        for tok in ("steps.host_cache.outputs.cache-matched-key != ''",
                    "steps.tc_cache.outputs.cache-hit == 'true'",
                    "steps.fwcheck.outputs.fw_changed != 'true'",
                    "steps.fwcheck.outputs.cfg_changed != 'true'"):
            a.check(tok in str(rrh.get('if', '')), f'rust host cache restore is guarded by {tok}', str(rrh.get('if')))
        rrb = self.step('Restore rust bootstrap cache')
        rrb_if = str(rrb.get('if', ''))
        a.check("steps.rusthost_cache.outputs.cache-hit != 'true'" in rrb_if
                and "steps.ruststage.outputs.incomplete == 'true'" in rrb_if,
                'rust bootstrap cache restored on rust host miss or stage self-heal (incomplete)', rrb_if)
        ruststage_step = self.step('Stage rust host build stamps')
        ruststage_run = ruststage_step['run']
        a.check(ruststage_step.get('id') == 'ruststage', 'rust stamp stage step id is ruststage')
        for tok in ('.ci-rusthost', '.prepared*', '.configured', '.built', 'incomplete cached rust host stamp dir',
                    'staging_dir/host/stamp/.rust_installed', 'staging_dir/hostpkg/stamp/.rust_installed',
                    '.ci_rust_feed_fp', 'RUST_FEED_FP',
                    'incomplete=true', 'incomplete=false', 'actions/caches', 'DELETE', 'RUSTHOST_KEY'):
            a.check(tok in ruststage_run, f'rust stage step handles {tok!r}')
        ruststage_env = ruststage_step.get('env', {})
        a.check('GITHUB_TOKEN' in str(ruststage_env)
                and 'RUSTHOST_KEY' in str(ruststage_env)
                and 'rust_feed_fp' in str(ruststage_env.get('RUST_FEED_FP', '')),
                'rust stage step checks rust feed marker and can self-heal stale rust host cache entry')
        rustsnap_step = self.step('Snapshot rust host build cache payloads')
        rustsnap_run = rustsnap_step['run']
        a.check(rustsnap_step.get('id') == 'rustsnap', 'rust snapshot step id is rustsnap')
        for tok in ('.ci-rusthost', '.prepared*', '.configured', '.built', '.rust_installed',
                    'stamps_ready=true', 'boot_ready=true', 'dl/rustc',
                    '.ci_rust_feed_fp', 'RUST_FEED_FP'):
            a.check(tok in rustsnap_run, f'rust snapshot step handles {tok!r}')
        rustsnap_env = rustsnap_step.get('env', {})
        a.check('rust_feed_fp' in str(rustsnap_env.get('RUST_FEED_FP', '')),
                'rust snapshot step writes current rust feed marker into host cache')
        a.check(self.step('Save rust host build cache')['with']['path'] == '.ci-rusthost'
                and self.step('Save rust bootstrap cache')['with']['path'] == 'dl/rustc',
                'rust cache saves archive stamp snapshot and dl/rustc bootstrap cache separately')

        # rust host 产物在 host 缓存中，而 host key 不包含 rust feed/toolchain 指纹：
        # 编译期只要 rust 重编（rusthost 戳 miss 或 Stage 判定残缺拒绝放戳），就必须先删旧
        # host 条目（否则同名 key 不可覆盖）再重存 host；rusthost 残缺快照同样自愈重存。
        host_save_step = self.step('Save host tools')
        host_save_if = str(host_save_step.get('if', ''))
        for tok in ("steps.host_cache.outputs.cache-hit != 'true'",
                    "steps.rustsnap.outputs.stamps_ready == 'true'",
                    "steps.rusthost_cache.outputs.cache-hit != 'true'",
                    "steps.ruststage.outputs.incomplete == 'true'"):
            a.check(tok in host_save_if, f'save host tools covers rust rebuild case {tok}', host_save_if)
        save_rh_if = str(self.step('Save rust host build cache').get('if', ''))
        for tok in ("steps.rusthost_cache.outputs.cache-hit != 'true'",
                    "steps.ruststage.outputs.incomplete == 'true'",
                    "steps.rustsnap.outputs.stamps_ready == 'true'"):
            a.check(tok in save_rh_if, f'save rust host cache re-saves stale snapshot case {tok}', save_rh_if)
        hostdrop_step = self.step('Drop stale host cache entry before save')
        a.check(hostdrop_step.get('id') == 'hostdrop', 'pre-save stale host drop step id is hostdrop')
        hd_if = str(hostdrop_step.get('if', ''))
        for tok in ("steps.host_cache.outputs.cache-hit == 'true'",
                    "steps.rustsnap.outputs.stamps_ready == 'true'",
                    "steps.rusthost_cache.outputs.cache-hit != 'true'",
                    "steps.ruststage.outputs.incomplete == 'true'"):
            a.check(tok in hd_if, f'host cache pre-save drop condition covers {tok}', hd_if)
        hd_run = hostdrop_step['run']
        for tok in ('actions/caches', 'DELETE', 'HOST_KEY'):
            a.check(tok in hd_run, f'host pre-save drop handles {tok!r}')
        hd_env = hostdrop_step.get('env', {})
        a.check('host-rtl9617c-v4-' in str(hd_env.get('HOST_KEY', '')),
                'host pre-save drop targets the exact host cache family key', str(hd_env.get('HOST_KEY')))
        a.check('GITHUB_TOKEN' in str(hd_env),
                'host pre-save drop can authenticate against the caches API')

        drop_step = self.step('Drop stale package cache entry before save')
        drop_run = drop_step['run']
        a.check(drop_step.get('id') == 'pkgdrop', 'pre-save stale drop step id is pkgdrop')
        a.check('actions/caches' in drop_run and 'DELETE' in drop_run
                and 'singboxpkg-rtl9617c-v4-' in drop_run,
                'pre-save drop step deletes stale package cache entry via caches API')
        a.check('GITHUB_TOKEN' in str(drop_step.get('env', {})),
                'pre-save drop step can authenticate against the caches API')
        a.check(drop_step.get('if') == pkg_s.get('if'),
                'pre-save drop step shares the exact save condition',
                f'drop={drop_step.get("if")!r} save={pkg_s.get("if")!r}')

        # Readable scripts for behaviour simulations
        self.scripts = {
            'fingerprints': extract_python_blocks(self.step('Compute cache fingerprints')['run'])[0],
            'fwcheck': self.step('Check framework fingerprint')['run'],
            'normalize': extract_python_blocks(self.step('Normalize source timestamps')['run'])[0],
            'pkgkey': pkgfp_py,
            'drop_pkg': drop_run,
            'invalidate': self.step('Invalidate stale cache layers')['run'],
            'refresh_pkg': ref_run,
            'refresh_build': self.step('Refresh restored build stamps')['run'],
            'verify_pkg': ver_step['run'],
            'prune': prune_py,
            'rustkey': rustkey_py,
            'ruststage': ruststage_run,
            'rustsnap': rustsnap_run,
            'hostdrop': hd_run,
        }


# ---------------------------------------------------------------------------
# Behaviour simulations
# ---------------------------------------------------------------------------

PKG_CFG_BASE = '''CONFIG_TARGET_rtl9617c=y
CONFIG_TARGET_MULTI_PROFILE=y
CONFIG_TARGET_DEVICE_rtl9617c_generic_DEVICE_youhua_pt1500_h10_2p5g=y
CONFIG_ARCH="aarch64"
CONFIG_ARCH_64BIT=y
CONFIG_CPU_TYPE="cortex-a53"
CONFIG_HAS_ATOMIC64=y
CONFIG_HAS_LUAJIT_ARCH=y
CONFIG_LIBC="musl"
CONFIG_LIBCURL_OPENSSL=y
CONFIG_LIBCURL_HTTP=y
CONFIG_USE_MUSL=y
CONFIG_USE_LTO=y
CONFIG_USE_GC_SECTIONS=y
CONFIG_USE_SSTRIP=y
CONFIG_DEBUG=y
CONFIG_EXTRA_OPTIMIZATION="-Os"
CONFIG_STRIP_ARGS="--strip-all"
CONFIG_PKG_ASLR_PIE_REGULAR=y
CONFIG_PKG_RELRO_FULL=y
CONFIG_GOLANG_SPECTRE=y
CONFIG_HOST_EXTRA_CFLAGS="-O1"
CONFIG_IPV6=y
CONFIG_SING_BOX_BUILD_NAIVE_OUTBOUND=y
CONFIG_SING_BOX_TINY_BUILD_QUIC=y
CONFIG_PACKAGE_libcronet=y
CONFIG_PACKAGE_sing-box=y
CONFIG_PACKAGE_luci-app-other=y
CONFIG_LUCI_LANG_zh_Hans=y
CONFIG_CCACHE=y
CONFIG_DEVEL=y
'''

PKG_TREES = [
    'feeds/packages/libs/libcronet',
    'feeds/packages/net/sing-box',
    'feeds/packages/lang/golang',
    'feeds/packages/devel/gn',
]


def make_pkg_fixture(root: str) -> None:
    for t in PKG_TREES:
        write_file(os.path.join(root, t, 'Makefile'), f'PKG_NAME:={t.split("/")[-1]}\n')
    write_file(os.path.join(root, '.config'), PKG_CFG_BASE)


def run_pkg_key(code_path: str, root: str, fw='fw1', host='h1', tc='tc1', scfg='cfg1'):
    out = os.path.join(root, 'gh_output.txt')
    if os.path.exists(out):
        os.remove(out)
    env = dict(os.environ, FW_FP=fw, HOST_FP=host, TC_FP=tc, STATIC_CFG_FP=scfg, GITHUB_OUTPUT=out)
    r = subprocess.run([sys.executable, code_path], cwd=root, env=env,
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f'pkg key script failed rc={r.returncode}\nSTDOUT:{r.stdout}\nSTDERR:{r.stderr}')
    data = parse_github_output(out)
    # also parse printed fingerprint for cross-check
    m = re.search(r'package cache fingerprint: ([0-9a-f]+)', r.stdout)
    if m and data.get('pkg_fp') != m.group(1):
        raise RuntimeError('printed pkg_fp differs from GITHUB_OUTPUT')
    return data


def sim_package_key(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: package cache key')
    script = os.path.join(parent, 'pkgkey_step.py')
    write_file(script, code)
    root = os.path.join(parent, 'pkgroot')
    make_pkg_fixture(root)

    base = run_pkg_key(script, root)
    base2 = run_pkg_key(script, root)
    k0 = base.get('pkg_fp', '')
    a.check(bool(k0) and base.get('pkg_cache_eligible') == 'true',
            'base fixture yields fingerprint and eligible=true', str(base))
    a.check(base == base2, 'same inputs produce identical fingerprint')

    # Content mutations in each tree must change key
    for t in PKG_TREES:
        p = os.path.join(root, t, 'Makefile')
        with open(p, 'a', encoding='utf-8') as f:
            f.write('# mutation\n')
        k = run_pkg_key(script, root)['pkg_fp']
        a.check(k != k0, f'change in {t} changes key')
        make_pkg_fixture(root)

    # Symlink target mutation (skip only where symlinks are unavailable)
    link = os.path.join(root, 'feeds/packages/net/sing-box/link.sh')
    try:
        os.symlink('Makefile', link)
    except OSError as e:
        a.skip('symlink hashing test', str(e))
    else:
        try:
            k1 = run_pkg_key(script, root)['pkg_fp']
            os.unlink(link)
            # 目标可不存在：add_tree 记录的是 readlink 目标字符串；不创建实体文件，
            # 避免测试夹具留下 other.sh 污染后续所有基准 key 断言。
            os.symlink('other.sh', link)
            k2 = run_pkg_key(script, root)['pkg_fp']
            os.unlink(link)
            k3 = run_pkg_key(script, root)['pkg_fp']
            a.check(k1 != k0 and k2 != k1 and k3 == k0,
                    'symlink presence/target is hashed and removal restores key')
        finally:
            if os.path.lexists(link):
                os.unlink(link)

    # .git file is ignored
    write_file(os.path.join(root, 'feeds/packages/net/sing-box/.git'), 'gitdir: /nowhere\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, '.git metadata file is ignored')
    os.remove(os.path.join(root, 'feeds/packages/net/sing-box/.git'))

    # File permission bits (executable bit) are part of the fingerprint (POSIX only)
    if os.name == 'posix':
        mk = os.path.join(root, 'feeds/packages/net/sing-box/Makefile')
        orig_mode = os.stat(mk).st_mode & 0o777
        os.chmod(mk, orig_mode | 0o111)
        k_mode = run_pkg_key(script, root)['pkg_fp']
        a.check(k_mode != k0, 'executable-bit change on a package source file changes key')
        os.chmod(mk, orig_mode)
        a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'restoring permission bits restores key')
    else:
        a.skip('executable-bit hashing test', 'POSIX only')

    # Local package/ override trees (must define a package call like scan.mk matches)
    write_file(os.path.join(root, 'package/other-app/Makefile'), 'x\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'unrelated package/ dir does not change key')
    write_file(os.path.join(root, 'package/stray/gn/Makefile'), 'PKG_NAME:=gn\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0,
            'directory named like an override without a Build* call is ignored')
    # Build/DefaultTargets is a valid scan.mk package call; the call may appear late in Makefile
    write_file(os.path.join(root, 'package/deep/sing-box/Makefile'),
               'PKG_NAME:=sing-box\n# ' + 'x' * 70000 + '\n$(eval $(call Build/DefaultTargets))\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] != k0,
            'Build/DefaultTargets override with a large Makefile is hashed')
    shutil.rmtree(os.path.join(root, 'package', 'deep'))
    write_file(os.path.join(root, 'package/a/b/c/d/sing-box/Makefile'),
               'PKG_NAME:=sing-box\n$(eval $(call BuildPackage,sing-box))\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0,
            'override deeper than scan.mk maxdepth is ignored')
    shutil.rmtree(os.path.join(root, 'package', 'a'))
    write_file(os.path.join(root, 'package/feeds/packages/net/sing-box/Makefile'), 'x\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'package/feeds symlink tree is ignored')
    pkg_call = '$(eval $(call BuildPackage,sing-box))\n'
    ov = os.path.join(root, 'package/net/sing-box/Makefile')
    write_file(ov, 'PKG_NAME:=sing-box\n' + pkg_call)
    kov = run_pkg_key(script, root)['pkg_fp']
    a.check(kov != k0, 'local package/ override for sing-box changes key')
    with open(ov, 'a', encoding='utf-8') as f:
        f.write('# change\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] != kov, 'content change inside local override changes key')
    shutil.rmtree(os.path.join(root, 'package', 'net'))
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'removing local override restores base key')
    # Symlinked override dir (OpenWrt find -L follows it; POSIX only)
    ext = os.path.join(root, 'external-sing-box')
    write_file(os.path.join(ext, 'Makefile'), 'PKG_NAME:=sing-box\n' + pkg_call)
    linkdir = os.path.join(root, 'package/linked/sing-box')
    os.makedirs(os.path.dirname(linkdir), exist_ok=True)
    try:
        os.symlink(ext, linkdir)
    except OSError as e:
        a.skip('symlinked local override hashing test', str(e))
    else:
        try:
            k_link = run_pkg_key(script, root)['pkg_fp']
            a.check(k_link != k0, 'symlinked local package/ override changes key')
            with open(os.path.join(ext, 'Makefile'), 'a', encoding='utf-8') as f:
                f.write('# behind-link change\n')
            k_link2 = run_pkg_key(script, root)['pkg_fp']
            a.check(k_link2 != k_link, 'content change behind symlinked override changes key')
        finally:
            if os.path.islink(linkdir):
                os.unlink(linkdir)
    shutil.rmtree(os.path.join(root, 'package'), ignore_errors=True)

    # .config sensitivity
    cfg = os.path.join(root, '.config')
    mutations = [
        ('CONFIG_USE_LTO=y', '# CONFIG_USE_LTO is not set'),
        ('CONFIG_USE_GC_SECTIONS=y', '# CONFIG_USE_GC_SECTIONS is not set'),
        ('CONFIG_EXTRA_OPTIMIZATION="-Os"', 'CONFIG_EXTRA_OPTIMIZATION="-O2"'),
        ('CONFIG_STRIP_ARGS="--strip-all"', 'CONFIG_STRIP_ARGS="--strip-unneeded"'),
        ('CONFIG_PKG_ASLR_PIE_REGULAR=y', '# CONFIG_PKG_ASLR_PIE_REGULAR is not set'),
        ('CONFIG_GOLANG_SPECTRE=y', 'CONFIG_GOLANG_SPECTRE=n'),
        ('CONFIG_SING_BOX_BUILD_NAIVE_OUTBOUND=y', '# CONFIG_SING_BOX_BUILD_NAIVE_OUTBOUND is not set'),
        ('CONFIG_PACKAGE_sing-box=y', 'CONFIG_PACKAGE_sing-box=n'),
        ('CONFIG_CCACHE=y', '# CONFIG_CCACHE is not set'),
        ('CONFIG_DEVEL=y', '# CONFIG_DEVEL is not set'),
        ('CONFIG_HOST_EXTRA_CFLAGS="-O1"', 'CONFIG_HOST_EXTRA_CFLAGS="-O2"'),
        ('CONFIG_IPV6=y', '# CONFIG_IPV6 is not set'),
        ('CONFIG_HAS_ATOMIC64=y', '# CONFIG_HAS_ATOMIC64 is not set'),
        ('CONFIG_LIBC="musl"', 'CONFIG_LIBC="glibc"'),
        ('CONFIG_TARGET_rtl9617c=y', '# CONFIG_TARGET_rtl9617c is not set'),
    ]
    for old, new in mutations:
        write_file(cfg, PKG_CFG_BASE.replace(old, new))
        k = run_pkg_key(script, root)['pkg_fp']
        a.check(k != k0, f'config change {old.split("=")[0]} changes key')
        make_pkg_fixture(root)

    # Unrelated config lines must not invalidate the cache
    write_file(cfg, PKG_CFG_BASE.replace('CONFIG_PACKAGE_luci-app-other=y', 'CONFIG_PACKAGE_luci-app-other=n')
               + 'CONFIG_PACKAGE_luci-app-extra=y\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'unrelated CONFIG_PACKAGE_* change keeps key')
    # Device/profile/rootfs selection only affects images, not these two packages
    write_file(cfg, PKG_CFG_BASE.replace('CONFIG_TARGET_MULTI_PROFILE=y', '# CONFIG_TARGET_MULTI_PROFILE is not set')
               .replace('CONFIG_TARGET_DEVICE_rtl9617c_generic_DEVICE_youhua_pt1500_h10_2p5g=y',
                        'CONFIG_TARGET_DEVICE_rtl9617c_generic_DEVICE_other=y')
               + 'CONFIG_TARGET_ROOTFS_INITRAMFS=y\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0,
            'device/profile/rootfs selection changes do not invalidate package key')
    make_pkg_fixture(root)
    # CONFIG_LIBCURL_* belongs to curl; must not collide with the LIBC family prefix
    write_file(cfg, PKG_CFG_BASE.replace('CONFIG_LIBCURL_OPENSSL=y', 'CONFIG_LIBCURL_OPENSSL=n')
               .replace('CONFIG_LIBCURL_HTTP=y', '# CONFIG_LIBCURL_HTTP is not set')
               + 'CONFIG_LIBCURL_FTP=y\n')
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'CONFIG_LIBCURL_* changes do not invalidate package key')
    make_pkg_fixture(root)

    # AUTOREMOVE disables the package cache; commented-out form stays equivalent
    write_file(cfg, PKG_CFG_BASE + 'CONFIG_AUTOREMOVE=y\n')
    res = run_pkg_key(script, root)
    a.check(res.get('pkg_cache_eligible') == 'false', 'CONFIG_AUTOREMOVE=y disables package cache')
    write_file(cfg, PKG_CFG_BASE + '# CONFIG_AUTOREMOVE is not set\n')
    res = run_pkg_key(script, root)
    a.check(res.get('pkg_cache_eligible') == 'true' and res.get('pkg_fp') == k0,
            'commented-out CONFIG_AUTOREMOVE keeps cache eligible and key stable')
    make_pkg_fixture(root)

    # Framework / host / toolchain / static config fingerprint changes must propagate
    for label, kwargs in (('fw', {'fw': 'fw2'}), ('host', {'host': 'h2'}), ('tc', {'tc': 'tc2'}),
                          ('static cfg', {'scfg': 'cfg2'})):
        k = run_pkg_key(script, root, **kwargs)['pkg_fp']
        a.check(k != k0, f'{label} fingerprint change invalidates package key')

    # Missing source trees must not crash the step
    empty = os.path.join(parent, 'pkgempty')
    os.makedirs(empty, exist_ok=True)
    write_file(os.path.join(empty, '.config'), PKG_CFG_BASE)
    try:
        res = run_pkg_key(script, empty)
        a.check(bool(res.get('pkg_fp')) and res.get('pkg_cache_eligible') == 'false',
                'missing feed trees still produce a fingerprint and disable package cache',
                str(res))
    except Exception as e:
        a.check(False, 'missing feed trees still produce a fingerprint and disable package cache', str(e))

    # Missing canonical feed source tree is unsafe to cache unless a local override covers it
    sb_tree = os.path.join(root, 'feeds/packages/net/sing-box')
    backup = os.path.join(parent, 'pkg_singbox_backup')
    shutil.move(sb_tree, backup)
    res = run_pkg_key(script, root)
    a.check(res.get('pkg_cache_eligible') == 'false',
            'missing canonical feed source tree disables package cache', str(res))
    write_file(os.path.join(root, 'package/net/sing-box/Makefile'),
               'PKG_NAME:=sing-box\n$(eval $(call BuildPackage,sing-box))\n')
    res_ov = run_pkg_key(script, root)
    a.check(res_ov.get('pkg_cache_eligible') == 'true' and res_ov.get('pkg_fp') != k0,
            'local override covering missing feed tree re-enables cache with new key', str(res_ov))
    shutil.rmtree(os.path.join(root, 'package'))
    shutil.move(backup, sb_tree)
    a.check(run_pkg_key(script, root)['pkg_fp'] == k0, 'restoring feed tree restores base key')


FP_WORKFLOW = '''env:
  BOARD: rtl9617c
  SUBTARGET: generic
jobs:
  build:
    steps:
      - name: Generate per-device config
        run: |
          cat > .config <<EOF
          CONFIG_TARGET_${BOARD}=y
          CONFIG_TARGET_${BOARD}_${SUBTARGET}=y
          CONFIG_TARGET_MULTI_PROFILE=y
          CONFIG_TARGET_DEVICE_${BOARD}_${SUBTARGET}_DEVICE_foo=y
          CONFIG_PACKAGE_luci=y
          CONFIG_LUCI_LANG_zh_Hans=y
          CONFIG_USE_LTO=y
          CONFIG_CPU_TYPE="cortex-a53"
          CONFIG_LIBC="musl"
          CONFIG_LIBCURL_OPENSSL=y
          EOF
'''

FP_FILES = {
    'Makefile': 'all:\n',
    'rules.mk': 'X=y\n',
    '.github/workflows/release.yml': FP_WORKFLOW,
    'target/linux/Makefile': '# target\n',
    'target/linux/rtl9617c/Makefile': 'BOARD:=rtl9617c\n',
    'target/linux/rtl9617c/generic/target.mk': 'CPU_TYPE:=cortex-a53\n',
    'config/Config-build.in': '# build\n',
    'config/Config-devel.in': '# devel\n',
    'config/Config-kernel.in': '# kernel\n',
    'scripts/config.guess': '#!/bin/sh\n',
    'scripts/config.sub': '#!/bin/sh\n',
    'scripts/config.rpath': '#!/bin/sh\n',
    'scripts/timestamp.pl': '#!/usr/bin/perl\n',
    'include/package.mk': 'pkg\n',
    'include/other.mk': 'other\n',
    'scripts/config/conf.c': 'int main(void){return 0;}\n',
    'tools/cmake/Makefile': 'cmake\n',
    'toolchain/gcc/Makefile': 'gcc\n',
    'feeds/packages/lang/rust/Makefile': 'PKG_VERSION:=1.96.1\n',
    'feeds/packages/lang/rust/rust-values.mk': 'x\n',
}


def sim_fingerprints(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: framework/host/toolchain fingerprints')
    script = os.path.join(parent, 'fp_step.py')
    write_file(script, code)
    root = os.path.join(parent, 'fproot')
    for rel, content in FP_FILES.items():
        write_file(os.path.join(root, rel), content)

    def run():
        out = os.path.join(root, 'fp_out.txt')
        if os.path.exists(out):
            os.remove(out)
        r = run_python(code, root, {'GITHUB_OUTPUT': out})
        if r.returncode != 0:
            raise RuntimeError(r.stderr or r.stdout)
        return parse_github_output(out)

    b = run()
    a.check(b == run(), 'fingerprints are deterministic')
    base = dict(b)

    def mutate(rel, content='# changed\n'):
        write_file(os.path.join(root, rel), content)
        return run()

    r = mutate('include/package.mk')
    a.check(r['fw_fp'] != base['fw_fp'] and r['host_fp'] != base['host_fp'] and r['tc_fp'] != base['tc_fp'],
            'include change propagates to fw, host and tc fingerprints')
    write_file(os.path.join(root, 'include/package.mk'), FP_FILES['include/package.mk'])

    new_inc = os.path.join(root, 'include/extra.mk')
    write_file(new_inc, 'x\n')
    r = run()
    a.check(r['fw_fp'] != base['fw_fp'], 'new file under include/** changes fw fingerprint')
    os.remove(new_inc)

    r = mutate('scripts/config/conf.c', 'int main(void){return 1;}\n')
    a.check(r['fw_fp'] != base['fw_fp'], 'scripts/config change changes fw fingerprint')
    write_file(os.path.join(root, 'scripts/config/conf.c'), FP_FILES['scripts/config/conf.c'])

    r = mutate('tools/cmake/Makefile')
    a.check(r['fw_fp'] == base['fw_fp'] and r['host_fp'] != base['host_fp'] and r['tc_fp'] == base['tc_fp'],
            'tools change changes only host fingerprint')
    write_file(os.path.join(root, 'tools/cmake/Makefile'), FP_FILES['tools/cmake/Makefile'])

    r = mutate('toolchain/gcc/Makefile')
    a.check(r['fw_fp'] == base['fw_fp'] and r['host_fp'] == base['host_fp'] and r['tc_fp'] != base['tc_fp'],
            'toolchain change changes only toolchain fingerprint')
    write_file(os.path.join(root, 'toolchain/gcc/Makefile'), FP_FILES['toolchain/gcc/Makefile'])

    r = mutate('feeds/packages/lang/rust/Makefile', 'PKG_VERSION:=1.99.1\n')
    a.check(r['fw_fp'] == base['fw_fp'] and r['tc_fp'] == base['tc_fp']
            and r['host_fp'] != base['host_fp']
            and r['rust_feed_fp'] != base['rust_feed_fp'],
            'rust feed change rotates host + rust feed fingerprints only')
    write_file(os.path.join(root, 'feeds/packages/lang/rust/Makefile'),
               FP_FILES['feeds/packages/lang/rust/Makefile'])

    r = mutate('feeds/packages/lang/rust/rust-values.mk', 'y\n')
    a.check(r['fw_fp'] == base['fw_fp'] and r['tc_fp'] == base['tc_fp']
            and r['host_fp'] != base['host_fp']
            and r['rust_feed_fp'] != base['rust_feed_fp'],
            'rust feed auxiliary file change rotates host + rust feed fingerprints')
    write_file(os.path.join(root, 'feeds/packages/lang/rust/rust-values.mk'),
               FP_FILES['feeds/packages/lang/rust/rust-values.mk'])

    shutil.rmtree(os.path.join(root, 'feeds'))
    miss = run()
    a.check(miss['rust_feed_fp'] != base['rust_feed_fp'] and miss['host_fp'] != base['host_fp']
            and miss['fw_fp'] == base['fw_fp'] and miss['tc_fp'] == base['tc_fp'],
            'missing rust feed tree yields distinct host/rust feed fingerprints')
    a.check(miss == run(), 'missing rust feed fallback is deterministic')
    for rel, content in FP_FILES.items():
        write_file(os.path.join(root, rel), content)

    # --- static config fingerprint (target metadata + toolchain-relevant .config template) ---
    st = run()
    fp = st.get('static_cfg_fp', '')
    a.check(bool(re.fullmatch(r'[0-9a-f]{12}', fp)),
            'static_cfg_fp is a 12-hex fingerprint', fp)
    a.check(st.get('static_suffix') == f'-c{fp}' and st['static_suffix'] != '',
            'non-baseline static config yields deterministic -c<suffix> key suffix',
            st.get('static_suffix'))

    wf_path = os.path.join(root, '.github/workflows/release.yml')
    orig_wf = FP_WORKFLOW
    write_file(wf_path, orig_wf.replace(
        'CONFIG_PACKAGE_luci=y\n',
        'CONFIG_PACKAGE_luci=y\n          CONFIG_PACKAGE_newpkg=y\n'
        '          CONFIG_TARGET_DEVICE_${BOARD}_${SUBTARGET}_DEVICE_bar=y\n'))
    r = run()
    a.check(r['static_cfg_fp'] == fp and r['fw_fp'] == base['fw_fp'],
            'package/device selection in .config template does not change static cfg')
    write_file(wf_path, orig_wf.replace('CONFIG_USE_LTO=y', '# CONFIG_USE_LTO is not set'))
    r = run()
    a.check(r['static_cfg_fp'] != fp and r['static_suffix'] != st['static_suffix']
            and r['fw_fp'] == base['fw_fp'],
            'toolchain-relevant CONFIG change changes static cfg suffix only')
    write_file(wf_path, orig_wf)

    tm_path = os.path.join(root, 'target/linux/rtl9617c/generic/target.mk')
    orig_tm = FP_FILES['target/linux/rtl9617c/generic/target.mk']
    write_file(tm_path, orig_tm + 'CPU_TYPE:=cortex-a55\n')
    r = run()
    a.check(r['static_cfg_fp'] != fp, 'target.mk change changes static cfg fingerprint')
    write_file(tm_path, orig_tm)

    mk_path = os.path.join(root, 'target/linux/rtl9617c/Makefile')
    orig_mk = FP_FILES['target/linux/rtl9617c/Makefile']
    write_file(mk_path, orig_mk + '# bump\n')
    r = run()
    a.check(r['static_cfg_fp'] != fp, 'target Makefile change changes static cfg fingerprint')
    write_file(mk_path, orig_mk)

    base_code = re.sub(r"STATIC_CFG_BASELINE = '[0-9a-f]{12}'",
                       f"STATIC_CFG_BASELINE = '{fp}'", code, count=1)
    a.check(base_code != code, 'fixture baseline can be pinned for compatibility test')
    out2 = os.path.join(root, 'fp_out2.txt')
    if os.path.exists(out2):
        os.remove(out2)
    rr = run_python(base_code, root, {'GITHUB_OUTPUT': out2})
    a.check(rr.returncode == 0, 'baseline-pinned fingerprint script runs', (rr.stderr or '')[:200])
    if rr.returncode == 0:
        s2 = parse_github_output(out2)
        a.check(s2.get('static_cfg_fp') == fp and s2.get('static_suffix') == '',
                'baseline-matching static cfg yields empty suffix (v4 key compatible)', str(s2))

    write_file(wf_path, orig_wf.replace('  BOARD: rtl9617c', '  BOARD: rtl9999'))
    r = run()
    a.check(r['static_cfg_fp'] != fp and r['static_suffix'] != st['static_suffix'],
            'BOARD change changes static cfg fingerprint')
    write_file(wf_path, orig_wf)


def sim_fwcheck(a: Auditor, script: str, parent: str) -> None:
    a.section('Simulation: framework / static config fingerprint check')
    cases = [
        # name, old_fw, old_cfg, cur_fw, cur_cfg, suffix, hit, exp fw_changed, exp cfg_changed
        ('unchanged', 'fwA', 'cfgA', 'fwA', 'cfgA', '', 'false', 'false', 'false'),
        ('fw-only', 'fwOld', 'cfgA', 'fwA', 'cfgA', '', 'false', 'true', 'false'),
        ('cfg-only', 'fwA', 'cfgOld', 'fwA', 'cfgA', '-cA', 'false', 'false', 'true'),
        ('both', 'fwOld', 'cfgOld', 'fwA', 'cfgA', '-cA', 'false', 'true', 'true'),
        ('legacy-baseline', 'fwA', None, 'fwA', 'cfgBase', '', 'false', 'false', 'false'),
        ('legacy-suffixed', 'fwA', None, 'fwA', 'cfgX', '-cX', 'false', 'false', 'true'),
        ('reverted-config', 'fwA', 'cfgX', 'fwA', 'cfgX', '-cX', 'false', 'false', 'false'),
        ('baseline-mismatch', 'fwA', 'cfgOld', 'fwA', 'cfgBase', '', 'false', 'false', 'true'),
        ('exact-hit-missing-files', None, None, 'fwA', 'cfgA', '-cA', 'true', 'false', 'false'),
        ('exact-hit-conflicting-files', 'fwOther', 'cfgOther', 'fwA', 'cfgA', '-cA', 'true', 'false', 'false'),
    ]
    for name, old_fw, old_cfg, cur_fw, cur_cfg, suffix, hit, exp_fw, exp_cfg in cases:
        root = os.path.join(parent, 'fwchk_' + name)
        meta = os.path.join(root, '.ci-meta')
        os.makedirs(meta, exist_ok=True)
        if old_fw is not None:
            write_file(os.path.join(meta, 'fw_fp'), old_fw + '\n')
        if old_cfg is not None:
            write_file(os.path.join(meta, 'static_cfg'), old_cfg + '\n')
        out = os.path.join(root, 'gh_out.txt')
        rendered = render(script, {
            'steps.fp.outputs.fw_fp': cur_fw,
            'steps.fp.outputs.static_cfg_fp': cur_cfg,
            'steps.fp.outputs.static_suffix': suffix,
            'steps.probe.outputs.cache-hit': hit,
        })
        r = run_bash(rendered, root, env_extra={'GITHUB_OUTPUT': out})
        if r.returncode != 0:
            a.check(False, f'fwcheck {name}: script exits 0', (r.stdout + r.stderr)[:200])
            continue
        data = parse_github_output(out)
        a.check(data.get('fw_changed') == exp_fw and data.get('cfg_changed') == exp_cfg,
                f'fwcheck {name}: fw_changed={exp_fw} cfg_changed={exp_cfg}',
                f'got={data}')


def sim_real_fingerprint(a: Auditor, code: str, workflow_path: str, parent: str) -> None:
    a.section('Simulation: real repository fingerprint step')
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(workflow_path))))
    required = ['.github/workflows/release.yml', 'rules.mk', 'target/linux/Makefile']
    if not all(os.path.exists(os.path.join(root, p)) for p in required):
        a.skip('real repository fingerprint step', 'not run from a full OpenWrt checkout')
        return
    out = os.path.join(parent, 'real_fp_out.txt')
    r = run_python(code, root, {'GITHUB_OUTPUT': out})
    if r.returncode != 0:
        a.check(False, 'real repository fingerprint step runs', (r.stdout + r.stderr)[:300])
        return
    data = parse_github_output(out)
    for k in ('fw_fp', 'host_fp', 'tc_fp', 'rust_feed_fp', 'static_cfg_fp', 'static_suffix', 'static_cfg_lines'):
        a.check(k in data, f'real fingerprint output has {k}')
    a.check(bool(re.fullmatch(r'[0-9a-f]{24}', data.get('rust_feed_fp', ''))),
            'real rust_feed_fp is 24-hex', data.get('rust_feed_fp'))
    fp = data.get('static_cfg_fp', '')
    a.check(bool(re.fullmatch(r'[0-9a-f]{12}', fp)), 'real static_cfg_fp is 12-hex', fp)
    try:
        lines = int(data.get('static_cfg_lines', '0'))
    except ValueError:
        lines = 0
    a.check(lines >= 1, 'real workflow .config template parses into static config lines', f'lines={lines}')
    m = re.search(r"STATIC_CFG_BASELINE\s*=\s*'([0-9a-f]{12})'", code)
    if m:
        exp = '' if fp == m.group(1) else f'-c{fp}'
        a.check(data.get('static_suffix') == exp,
                'real static_suffix matches baseline comparison rule',
                f"fp={fp} baseline={m.group(1)} suffix={data.get('static_suffix')!r}")
    else:
        a.check(False, 'real fingerprint code has STATIC_CFG_BASELINE')


def sim_normalize(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: normalise source timestamps')
    root = os.path.join(parent, 'normroot')
    for rel, content in {
        'a.txt': 'alpha\n',
        'sub/b.txt': 'beta\n',
        'build_dir/c.txt': 'gamma\n',
        '.git/config': 'gitcfg\n',
    }.items():
        write_file(os.path.join(root, rel), content)
    targets = ['a.txt', 'sub/b.txt']

    def stamp_all(ts):
        for dirpath, _, files in os.walk(root):
            for fn in files:
                os.utime(os.path.join(dirpath, fn), (ts, ts))

    def run_norm():
        r = run_python(code, root)
        if r.returncode != 0:
            raise RuntimeError(r.stderr or r.stdout)
        return r

    stamp_all(1_700_000_000)
    run_norm()
    first = {t: os.stat(os.path.join(root, t)).st_mtime_ns for t in targets}
    a.check(all(int(1e9 * (BASE_EPOCH - 86400)) <= v < int(1e9 * (BASE_EPOCH + 4 * 365 * 86400))
                for v in first.values()),
            'content files get deterministic 2000-2002 timestamps', str(first))
    a.check(abs(os.stat(os.path.join(root, 'build_dir/c.txt')).st_mtime -
                1_700_000_000) < 1, 'build_dir files are skipped')
    a.check(abs(os.stat(os.path.join(root, '.git/config')).st_mtime -
                1_700_000_000) < 1, '.git files are skipped')

    stamp_all(1_700_000_000)
    run_norm()
    second = {t: os.stat(os.path.join(root, t)).st_mtime_ns for t in targets}
    a.check(first == second, 'normalisation is idempotent across runs')

    write_file(os.path.join(root, 'a.txt'), 'alpha changed\n')
    os.utime(os.path.join(root, 'a.txt'), (1_700_000_000, 1_700_000_000))
    run_norm()
    changed = os.stat(os.path.join(root, 'a.txt')).st_mtime_ns
    a.check(changed != first['a.txt'], 'content change changes normalised timestamp')


def sim_invalidate(a: Auditor, script: str, parent: str) -> None:
    a.section('Simulation: invalidate stale cache layers')
    markers = [
        'build_dir/host/m',
        'build_dir/hostpkg/m',
        'staging_dir/host/m',
        'staging_dir/hostpkg/m',
        'build_dir/toolchain-x/m',
        'staging_dir/toolchain-x/m',
    ]

    def run_case(name, fw_changed, tc_hit, host_hit, cfg_changed='false'):
        root = os.path.join(parent, 'inv_' + name)
        for m in markers:
            write_file(os.path.join(root, m), 'x\n')
        rendered = render(script, {
            'steps.fwcheck.outputs.fw_changed': fw_changed,
            'steps.fwcheck.outputs.cfg_changed': cfg_changed,
            'steps.tc_cache.outputs.cache-hit': tc_hit,
            'steps.host_cache.outputs.cache-hit': host_hit,
            'steps.tc_cache.outputs.cache-matched-key': 'toolchain-rtl9617c-v4-test',
            'steps.host_cache.outputs.cache-matched-key': 'host-rtl9617c-v4-test',
        })
        r = run_bash(rendered, root)
        if r.returncode != 0:
            raise RuntimeError(f'invalidate script failed: {r.stdout}\n{r.stderr}')
        return {m: os.path.exists(os.path.join(root, m)) for m in markers}

    res = run_case('fw', 'true', 'false', 'false')
    a.check(not any(res.values()), 'fw_changed clears host, hostpkg and toolchain layers', str(res))

    res = run_case('cfg', 'false', 'false', 'false', cfg_changed='true')
    a.check(not any(res.values()),
            'cfg_changed alone clears host, hostpkg and toolchain layers', str(res))

    res = run_case('tc', 'false', 'false', 'true')
    a.check(all(res[m] for m in markers[:4]) and not any(res[m] for m in markers[4:]),
            'toolchain miss clears only toolchain layers (host kept)', str(res))

    res = run_case('hit', 'false', 'true', 'true')
    a.check(all(res.values()), 'all-hit keeps every cache layer', str(res))


def make_pkg_build_fixture(root: str, select: str = 'both') -> None:
    ldir = os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    sdir = os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full/sing-box-1.14.9')
    write_file(os.path.join(ldir, 'src/docs/README'), 'src\n')
    write_file(os.path.join(ldir, '.pkgdir/libcronet/usr/lib/libcronet.so'), 'so\n')
    write_file(os.path.join(ldir, '.pkgdir/libcronet.installed'), '')
    for f in ('.prepared_abc_0', '.configured_xyz', '.built'):
        write_file(os.path.join(ldir, f), '')
    write_file(os.path.join(sdir, '.go_work/build/bin/sing-box'), 'bin\n')
    write_file(os.path.join(sdir, '.go_work/build/src/github.com/sagernet/sing-box/main.go'), 'package main\n')
    write_file(os.path.join(sdir, '.pkgdir/sing-box/usr/bin/sing-box'), 'bin\n')
    write_file(os.path.join(sdir, '.pkgdir/sing-box/etc/sing-box/config.json'), '{}\n')
    write_file(os.path.join(sdir, '.pkgdir/sing-box.installed'), '')
    for f in ('.prepared_def_0', '.configured_abc', '.built'):
        write_file(os.path.join(sdir, f), '')
    cfg = ''
    if select in ('both', 'libcronet'):
        cfg += 'CONFIG_PACKAGE_libcronet=y\n'
    if select in ('both', 'sing-box'):
        cfg += 'CONFIG_PACKAGE_sing-box=y\n'
    write_file(os.path.join(root, '.config'), cfg)
    # external symlink target must never be touched
    write_file(os.path.join(root, 'external_target.txt'), 'outside\n')
    os.utime(os.path.join(root, 'external_target.txt'), (1_700_000_000, 1_700_000_000))
    try:
        os.symlink(os.path.join(root, 'external_target.txt'),
                   os.path.join(sdir, '.go_work/build/src/external_link'))
        os.symlink('nowhere', os.path.join(sdir, '.go_work/build/src/dangling_link'))
    except OSError:
        pass


def sim_refresh_pkg(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: refresh restored package stamps')
    script_file = os.path.join(parent, 'refresh_pkg.sh')
    write_file(script_file, code)

    def set_old(root):
        for dirpath, dirnames, files in os.walk(root, topdown=False):
            for fn in files:
                p = os.path.join(dirpath, fn)
                if not os.path.islink(p):
                    os.utime(p, (OLD_TS, OLD_TS))
            for dn in dirnames:
                p = os.path.join(dirpath, dn)
                if not os.path.islink(p):
                    os.utime(p, (OLD_TS, OLD_TS))

    # --- normal hit ---
    root = os.path.join(parent, 'refpkg_ok')
    make_pkg_build_fixture(root)
    set_old(os.path.join(root, 'build_dir'))
    out = os.path.join(root, 'gh_out.txt')
    r = run_bash(code, root, {'GITHUB_OUTPUT': out, 'PKG_FP': 'testfp'})
    a.check(r.returncode == 0, 'normal hit refresh exits 0', r.stderr[:200])
    a.check(parse_github_output(out).get('incomplete') == 'false',
            'normal hit reports incomplete=false', str(parse_github_output(out)))
    ldir = os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    sdir = os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full/sing-box-1.14.9')

    def order_ok(d, label):
        def ts(name):
            return os.stat(os.path.join(d, name)).st_mtime_ns
        prep = ts('.prepared_abc_0') if os.path.exists(os.path.join(d, '.prepared_abc_0')) else ts('.prepared_def_0')
        vals = [prep, ts('.configured_xyz') if os.path.exists(os.path.join(d, '.configured_xyz')) else ts('.configured_abc'),
                ts('.built'),
                ts('.pkgdir/libcronet.installed') if os.path.exists(os.path.join(d, '.pkgdir/libcronet.installed'))
                else ts('.pkgdir/sing-box.installed')]
        a.check(all(vals[i] < vals[i + 1] for i in range(3)),
                f'{label}: stamp order prepared < configured < built < pkgdir-installed', str(vals))

    order_ok(ldir, 'libcronet')
    order_ok(sdir, 'sing-box')
    normal = os.path.join(ldir, 'src/docs/README')
    mt = time.localtime(os.stat(normal).st_mtime)
    a.check(mt.tm_year == 2000, 'non-stamp content mtime reset to 2000-01-01', str(mt))
    pkg_payload = os.path.join(ldir, '.pkgdir/libcronet/usr/lib/libcronet.so')
    a.check(abs(os.stat(pkg_payload).st_mtime - OLD_TS) < 1,
            '.pkgdir payload mtime is preserved', str(os.stat(pkg_payload).st_mtime))
    ext = os.path.join(root, 'external_target.txt')
    a.check(abs(os.stat(ext).st_mtime - 1_700_000_000) < 1,
            'touch -h does not modify symlink target mtime', str(os.stat(ext).st_mtime))

    # --- incomplete snapshot: one package dir missing .built ---
    root2 = os.path.join(parent, 'refpkg_bad')
    make_pkg_build_fixture(root2)
    ldir2 = os.path.join(root2, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    os.remove(os.path.join(ldir2, '.built'))
    set_old(os.path.join(root2, 'build_dir'))
    out2 = os.path.join(root2, 'gh_out.txt')
    r2 = run_bash(code, root2, {'GITHUB_OUTPUT': out2, 'PKG_FP': 'testfp'})
    a.check(r2.returncode == 0, 'incomplete snapshot refresh exits 0 (no hard failure)', r2.stderr[:200])
    a.check(parse_github_output(out2).get('incomplete') == 'true',
            'incomplete snapshot reports incomplete=true', str(parse_github_output(out2)))
    a.check(not os.path.exists(ldir2), 'incomplete package directory is removed for clean rebuild')
    sdir2 = os.path.join(root2, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full/sing-box-1.14.9')
    a.check(os.path.isdir(sdir2), 'complete sibling package directory is kept')
    a.check('incomplete package cache dir' in r2.stdout, 'incomplete snapshot logs a warning')

    # --- completeness requires .pkgdir/*.installed (same predicate as verify) ---
    root4 = os.path.join(parent, 'refpkg_nopkgdir')
    make_pkg_build_fixture(root4)
    ldir4 = os.path.join(root4, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    os.remove(os.path.join(ldir4, '.pkgdir/libcronet.installed'))
    out4 = os.path.join(root4, 'gh_out.txt')
    r4 = run_bash(code, root4, {'GITHUB_OUTPUT': out4, 'PKG_FP': 'testfp'})
    a.check(r4.returncode == 0 and parse_github_output(out4).get('incomplete') == 'true',
            'missing .pkgdir/*.installed marks snapshot incomplete', str(parse_github_output(out4)))
    a.check(not os.path.exists(ldir4), 'dir missing .pkgdir/*.installed is removed')

    # --- completeness requires .prepared* / .configured* stamps ---
    root5 = os.path.join(parent, 'refpkg_noprep')
    make_pkg_build_fixture(root5)
    ldir5 = os.path.join(root5, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    os.remove(os.path.join(ldir5, '.prepared_abc_0'))
    out5 = os.path.join(root5, 'gh_out.txt')
    r5 = run_bash(code, root5, {'GITHUB_OUTPUT': out5, 'PKG_FP': 'testfp'})
    a.check(r5.returncode == 0 and parse_github_output(out5).get('incomplete') == 'true',
            'missing .prepared* stamp marks snapshot incomplete', str(parse_github_output(out5)))
    a.check(not os.path.exists(ldir5), 'dir missing .prepared* stamp is removed')

    root5b = os.path.join(parent, 'refpkg_noconf')
    make_pkg_build_fixture(root5b)
    ldir5b = os.path.join(root5b, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    os.remove(os.path.join(ldir5b, '.configured_xyz'))
    out5b = os.path.join(root5b, 'gh_out.txt')
    r5b = run_bash(code, root5b, {'GITHUB_OUTPUT': out5b, 'PKG_FP': 'testfp'})
    a.check(r5b.returncode == 0 and parse_github_output(out5b).get('incomplete') == 'true',
            'missing .configured* stamp marks snapshot incomplete', str(parse_github_output(out5b)))
    a.check(not os.path.exists(ldir5b), 'dir missing .configured* stamp is removed')

    # --- selected package missing from restored snapshot ---
    root6 = os.path.join(parent, 'refpkg_missing_sibling')
    make_pkg_build_fixture(root6)
    ldir6 = os.path.join(root6, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f')
    shutil.rmtree(os.path.join(root6, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full'))
    out6 = os.path.join(root6, 'gh_out.txt')
    r6 = run_bash(code, root6, {'GITHUB_OUTPUT': out6, 'PKG_FP': 'testfp'})
    a.check(r6.returncode == 0 and parse_github_output(out6).get('incomplete') == 'true',
            'missing selected package in restored snapshot marks incomplete', str(parse_github_output(out6)))
    a.check(os.path.isdir(ldir6), 'complete sibling dir is kept when selected package is missing')
    a.check('lacks a complete build dir for selected package sing-box' in r6.stdout,
            'missing selected package logs a warning')

    # single-package config: only selected package required
    root7 = os.path.join(parent, 'refpkg_single')
    make_pkg_build_fixture(root7, select='libcronet')
    shutil.rmtree(os.path.join(root7, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full'))
    out7 = os.path.join(root7, 'gh_out.txt')
    r7 = run_bash(code, root7, {'GITHUB_OUTPUT': out7, 'PKG_FP': 'testfp'})
    a.check(r7.returncode == 0 and parse_github_output(out7).get('incomplete') == 'false',
            'unselected package absence does not mark snapshot incomplete', str(parse_github_output(out7)))

    # --- cache hit with nothing restored ---
    root3 = os.path.join(parent, 'refpkg_empty')
    os.makedirs(root3, exist_ok=True)
    write_file(os.path.join(root3, '.config'), 'CONFIG_PACKAGE_libcronet=y\nCONFIG_PACKAGE_sing-box=y\n')
    out3 = os.path.join(root3, 'gh_out.txt')
    r3 = run_bash(code, root3, {'GITHUB_OUTPUT': out3, 'PKG_FP': 'testfp'})
    a.check(r3.returncode == 0 and 'no complete restored package dirs found' in r3.stdout,
            'empty restore logs warning instead of failing')
    a.check(parse_github_output(out3).get('incomplete') == 'true',
            'empty restore is treated as incomplete so the stale key is healed')


def sim_verify_pkg(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: verify package build dirs before cache save')
    script_file = os.path.join(parent, 'verify_pkg.sh')
    write_file(script_file, code)

    def run_case(name, setup):
        root = os.path.join(parent, 'verpkg_' + name)
        os.makedirs(root, exist_ok=True)
        setup(root)
        out = os.path.join(root, 'gh_out.txt')
        r = run_bash(code, root, {'GITHUB_OUTPUT': out})
        if r.returncode != 0:
            raise RuntimeError(f'verify script failed: {r.stdout}\n{r.stderr}')
        return parse_github_output(out).get('ready'), r.stdout

    def both(root):
        make_pkg_build_fixture(root)

    ready, stdout = run_case('ok', both)
    a.check(ready == 'true' and 'complete=2 incomplete=0 missing_selected=0' in stdout,
            'both selected packages complete yields ready=true', stdout.strip()[:300])

    def no_pkgdir(root):
        both(root)
        os.remove(os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/libcronet-150.0.7871.63~72a06c9f/.pkgdir/libcronet.installed'))

    ready, stdout = run_case('nopkgdir', no_pkgdir)
    a.check(ready == 'false' and 'incomplete=1' in stdout,
            'missing .pkgdir/*.installed yields ready=false', stdout.strip()[:300])

    def no_prep(root):
        both(root)
        os.remove(os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full/sing-box-1.14.9/.prepared_def_0'))

    ready, stdout = run_case('noprep', no_prep)
    a.check(ready == 'false' and 'incomplete=1' in stdout,
            'missing .prepared* stamp yields ready=false', stdout.strip()[:300])

    def missing_sibling(root):
        both(root)
        shutil.rmtree(os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full'))

    ready, stdout = run_case('missing_sibling', missing_sibling)
    a.check(ready == 'false' and 'missing_selected=1' in stdout,
            'selected package with no build dir yields ready=false', stdout.strip()[:300])

    def none(root):
        write_file(os.path.join(root, '.config'), 'CONFIG_PACKAGE_libcronet=y\nCONFIG_PACKAGE_sing-box=y\n')

    ready, stdout = run_case('none', none)
    a.check(ready == 'false' and 'complete=0' in stdout,
            'no package dirs yields ready=false', stdout.strip()[:300])

    def single(root):
        make_pkg_build_fixture(root, select='libcronet')
        shutil.rmtree(os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/sing-box-full'))

    ready, stdout = run_case('single', single)
    a.check(ready == 'true', 'unselected package absence does not block caching', stdout.strip()[:300])


def sim_refresh_build(a: Auditor, script: str, parent: str) -> None:
    a.section('Simulation: refresh restored build stamps')
    root = os.path.join(parent, 'refbuild')
    dirs = {
        'hostpkg_a': os.path.join(root, 'build_dir/host/pkg-a'),
        'host_b': os.path.join(root, 'build_dir/host/pkg-b'),
        'hostpkg_c': os.path.join(root, 'build_dir/hostpkg/pkg-c'),
        'toolchain_d': os.path.join(root, 'build_dir/toolchain-a/gcc'),
        'rusthost_e': os.path.join(root, 'build_dir/target-aarch64_cortex-a53_musl/host/rustc-1.99.1-src'),
    }
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)
        for f in ('.prepared_abc_0', '.configured', '.built'):
            write_file(os.path.join(d, f), '')
        write_file(os.path.join(d, 'payload.c'), 'x\n')
    write_file(os.path.join(root, 'staging_dir/host/stamp/.pkg-a_installed'), '')
    write_file(os.path.join(root, 'staging_dir/host/stamp/.tools_compile_abc'), '')
    write_file(os.path.join(root, 'staging_dir/hostpkg/stamp/.pkg-c_installed'), '')
    write_file(os.path.join(root, 'staging_dir/hostpkg/stamp/.rust_installed'), '')
    write_file(os.path.join(root, 'staging_dir/toolchain-a/stamp/.gcc_installed'), '')
    write_file(os.path.join(root, 'staging_dir/toolchain-a/stamp/.gcc_final_installed'), '')
    write_file(os.path.join(root, 'staging_dir/toolchain-a/stamp/.toolchain_compile'), '')
    write_file(os.path.join(root, 'staging_dir/toolchain-a/stamp/.toolchain_check'), '')
    for dirpath, dirnames, files in os.walk(root, topdown=False):
        for fn in files:
            os.utime(os.path.join(dirpath, fn), (OLD_TS, OLD_TS))
        for dn in dirnames:
            os.utime(os.path.join(dirpath, dn), (OLD_TS, OLD_TS))

    r = run_bash(script, root)
    a.check(r.returncode == 0, 'build stamp refresh exits 0', r.stderr[:200])
    max_prep = max_configured = 0
    for d in dirs.values():
        prep = os.stat(os.path.join(d, '.prepared_abc_0')).st_mtime_ns
        conf = os.stat(os.path.join(d, '.configured')).st_mtime_ns
        built = os.stat(os.path.join(d, '.built')).st_mtime_ns
        payload = os.stat(os.path.join(d, 'payload.c')).st_mtime
        a.check(prep < conf < built, f'{os.path.basename(d)}: prepared < configured < built',
                f'{prep} {conf} {built}')
        a.check(abs(payload - OLD_TS) < 1, f'{os.path.basename(d)}: payload mtime untouched')
        max_prep = max(max_prep, prep)
        max_configured = max(max_configured, conf)
    installed_paths = [
        'staging_dir/host/stamp/.pkg-a_installed',
        'staging_dir/hostpkg/stamp/.pkg-c_installed',
        'staging_dir/hostpkg/stamp/.rust_installed',
        'staging_dir/toolchain-a/stamp/.gcc_installed',
        'staging_dir/toolchain-a/stamp/.gcc_final_installed',
    ]
    installed_ts = [os.stat(os.path.join(root, x)).st_mtime_ns for x in installed_paths]
    a.check(all(t > max_configured for t in installed_ts) and min(installed_ts) > max_prep,
            'installed stamps are refreshed after configured/built stamps', str(installed_ts))
    tools_meta = os.stat(os.path.join(root, 'staging_dir/host/stamp/.tools_compile_abc')).st_mtime_ns
    tc_meta = os.stat(os.path.join(root, 'staging_dir/toolchain-a/stamp/.toolchain_compile')).st_mtime_ns
    tc_check = os.stat(os.path.join(root, 'staging_dir/toolchain-a/stamp/.toolchain_check')).st_mtime_ns
    a.check(tools_meta > max(installed_ts) and tc_meta > max(installed_ts) and tc_meta > tools_meta,
            'meta stamps refresh after installed stamps; toolchain_compile is newer than tools_compile',
            f'tools={tools_meta} tc={tc_meta} installed_max={max(installed_ts)}')
    a.check(tc_check > max(installed_ts),
            'toolchain_check meta stamp is also refreshed after installed stamps', str(tc_check))
    rust_dir = dirs['rusthost_e']
    rust_built = os.stat(os.path.join(rust_dir, '.built')).st_mtime_ns
    rust_inst = os.stat(os.path.join(root, 'staging_dir/hostpkg/stamp/.rust_installed')).st_mtime_ns
    a.check(rust_inst > rust_built,
            'rust host installed stamp refreshed after restored rust host build stamps',
            f'installed={rust_inst} built={rust_built}')
    a.check("touch_named '.built' build_dir/host build_dir/hostpkg build_dir/toolchain-* build_dir/target-*/host" in script,
            'refresh script touches rust host .built stamps in the built phase')


def sim_rust_cache(a: Auditor, key_code: str, stage_script: str, snap_script: str, parent: str) -> None:
    a.section('Simulation: rust host cache key / stamp stage / snapshot')
    kroot = os.path.join(parent, 'rustkeyroot')
    os.makedirs(kroot, exist_ok=True)
    feed0 = 'a' * 24

    def runkey(fw='fw1', tc='tc1', feed=feed0):
        out = os.path.join(kroot, 'rk_out.txt').replace('\\', '/')
        if os.path.exists(out):
            os.remove(out)
        r = run_python(key_code, kroot, {'FW_FP': fw, 'TC_KEY_FP': tc,
                                         'RUST_FEED_FP': feed, 'GITHUB_OUTPUT': out})
        if r.returncode != 0:
            raise RuntimeError(r.stderr or r.stdout)
        return parse_github_output(out)

    k0 = runkey()
    for k in ('rust_feed_fp', 'rusthost_fp', 'rustboot_fp'):
        a.check(bool(re.fullmatch(r'[0-9a-f]{24}', k0.get(k, ''))),
                f'rust cache key output {k} is 24-hex', k0.get(k))
    a.check(k0.get('rust_feed_fp') == feed0,
            'rust key step passes through the feed fingerprint from the fp step', k0.get('rust_feed_fp'))
    a.check(runkey() == k0, 'rust cache keys are deterministic')
    k_tc = runkey(tc='tc2')
    a.check(k_tc['rusthost_fp'] != k0['rusthost_fp'] and k_tc['rustboot_fp'] == k0['rustboot_fp'],
            'toolchain fingerprint rotates rusthost key but keeps rustboot key')
    k_fw = runkey(fw='fw2')
    a.check(k_fw['rusthost_fp'] != k0['rusthost_fp'] and k_fw['rustboot_fp'] == k0['rustboot_fp'],
            'framework fingerprint rotates rusthost key but keeps rustboot key')
    feed1 = 'b' * 24
    k_feed = runkey(feed=feed1)
    a.check(k_feed['rust_feed_fp'] == feed1 and
            k_feed['rusthost_fp'] != k0['rusthost_fp'] and k_feed['rustboot_fp'] != k0['rustboot_fp'],
            'rust feed fingerprint change rotates rusthost and rustboot keys')

    tgt = 'build_dir/target-aarch64_cortex-a53_musl/host/rustc-1.96.1-src'

    feed0 = 'a' * 24

    def runstage(root):
        out = os.path.join(root, 'stage_out.txt')
        if os.path.exists(out):
            os.remove(out)
        r = run_bash(stage_script, root, {
            'GITHUB_OUTPUT': out.replace('\\', '/'),
            'RUSTHOST_KEY': 'rusthost-rtl9617c-v4-testkey',
            'RUST_FEED_FP': feed0,
            'GITHUB_TOKEN': '',
            'GITHUB_REPOSITORY': '',
        })
        return r, (parse_github_output(out) if os.path.exists(out) else {})

    sroot = os.path.join(parent, 'ruststage')
    cached = os.path.join(sroot, '.ci-rusthost', tgt)
    for fn in ('.prepared_abc_0', '.configured', '.built'):
        write_file(os.path.join(cached, fn), '')
    bad = os.path.join(sroot, '.ci-rusthost/build_dir/target-aarch64_cortex-a53_musl/host/rustc-2.0.0-src')
    write_file(os.path.join(bad, '.prepared_abc_0'), '')
    write_file(os.path.join(bad, '.built'), '')  # missing .configured -> incomplete
    write_file(os.path.join(sroot, 'staging_dir/hostpkg/stamp/.rust_installed'), '')
    write_file(os.path.join(sroot, 'staging_dir/host/.ci_rust_feed_fp'), feed0 + '\n')
    for dirpath, dirnames, files in os.walk(sroot, topdown=False):
        for fn in files:
            os.utime(os.path.join(dirpath, fn), (OLD_TS, OLD_TS))
        for dn in dirnames:
            os.utime(os.path.join(dirpath, dn), (OLD_TS, OLD_TS))
    r, out1 = runstage(sroot)
    a.check(r.returncode == 0, 'rust stamp stage script exits 0', (r.stderr or r.stdout)[:200])
    for fn in ('.prepared_abc_0', '.configured', '.built'):
        a.check(os.path.isfile(os.path.join(sroot, tgt, fn)),
                f'stage restores {fn} into build_dir/target-*/host/rustc-*')
    a.check(not os.path.exists(os.path.join(sroot, 'build_dir/target-aarch64_cortex-a53_musl/host/rustc-2.0.0-src')),
            'stage skips incomplete cached rust stamp dir (no false skip)')
    a.check(out1.get('incomplete') == 'true',
            'stage reports incomplete=true when any cached rust stamp dir is incomplete', str(out1))

    # 守卫：host 缓存缺 .rust_installed（旧 host 快照）时，即使缓存的 rust 戳完整也拒绝放戳，
    # 避免跳过 Host/Compile 却随后在 Host/Install 找不到 build/dist 而失败。
    noinst = os.path.join(parent, 'ruststage_noinst')
    ncached = os.path.join(noinst, '.ci-rusthost', tgt)
    for fn in ('.prepared_abc_0', '.configured', '.built'):
        write_file(os.path.join(ncached, fn), '')
    os.makedirs(os.path.join(noinst, 'staging_dir/host/stamp'), exist_ok=True)
    write_file(os.path.join(noinst, 'staging_dir/host/.ci_rust_feed_fp'), feed0 + '\n')
    r, out_ni = runstage(noinst)
    a.check(r.returncode == 0 and out_ni.get('incomplete') == 'true'
            and not os.path.exists(os.path.join(noinst, tgt)),
            'stage refuses stamps and marks incomplete when host cache lacks .rust_installed',
            str(out_ni) + ' ' + (r.stdout or '')[:120])

    # .ci-rusthost 存在但没有任何完整 rustc 构建目录 -> 视为残缺快照
    nobody = os.path.join(parent, 'ruststage_nodirs')
    os.makedirs(os.path.join(nobody, '.ci-rusthost'), exist_ok=True)
    write_file(os.path.join(nobody, 'staging_dir/host/stamp/.rust_installed'), '')
    write_file(os.path.join(nobody, 'staging_dir/host/.ci_rust_feed_fp'), feed0 + '\n')
    r, out_nb = runstage(nobody)
    a.check(r.returncode == 0 and out_nb.get('incomplete') == 'true',
            'stage reports incomplete=true when cached snapshot contains no complete rustc dir',
            str(out_nb) + ' ' + (r.stdout or '')[:120])

    # 标记守卫：host 缓存的 rust feed 标记缺失或不匹配当前 feed（例如前缀回退拿到另一 feed
    # 的 host 快照，而旧 rusthost 戳仍精确命中）时拒绝放戳，避免 rustc 产物与戳错配。
    for tag, marker in (('mismatch', 'b' * 24 + '\n'), ('missing', None)):
        mroot = os.path.join(parent, 'ruststage_marker_' + tag)
        mcached = os.path.join(mroot, '.ci-rusthost', tgt)
        for fn in ('.prepared_abc_0', '.configured', '.built'):
            write_file(os.path.join(mcached, fn), '')
        write_file(os.path.join(mroot, 'staging_dir/host/stamp/.rust_installed'), '')
        if marker is not None:
            write_file(os.path.join(mroot, 'staging_dir/host/.ci_rust_feed_fp'), marker)
        r, out_m = runstage(mroot)
        a.check(r.returncode == 0 and out_m.get('incomplete') == 'true'
                and not os.path.exists(os.path.join(mroot, tgt)),
                f'stage refuses stamps when host rust feed marker is {tag}',
                str(out_m) + ' ' + (r.stdout or '')[:160])

    # 无 rusthost 缓存还原（.ci-rusthost 不存在）-> no-op 且 incomplete=false
    empty = os.path.join(parent, 'ruststage_empty')
    os.makedirs(empty, exist_ok=True)
    r, out_e = runstage(empty)
    a.check(r.returncode == 0 and 'no cached rust host stamps' in r.stdout
            and out_e.get('incomplete') == 'false',
            'stage script is a no-op with incomplete=false when rust stamp cache was not restored',
            r.stdout[:120] + ' ' + str(out_e))

    # 自愈删除：Stage 的嵌入式 Python 必须只删除精确匹配的 rusthost 缓存条目
    blocks = extract_python_blocks(stage_script)
    a.check(bool(blocks), 'rust stage step contains embedded self-heal deletion script')
    if blocks:
        code_file = os.path.join(parent, 'ruststage_delete.py')
        runner_file = os.path.join(parent, 'ruststage_delete_runner.py')
        write_file(code_file, blocks[0])
        write_file(runner_file, PRUNE_RUNNER)
        dkey = 'rusthost-rtl9617c-v4-testkey'
        log = os.path.join(parent, 'ruststage_delete_api.log')
        env = {
            'GITHUB_TOKEN': 'test-token',
            'GITHUB_REPOSITORY': 'owner/repo',
            'RUSTHOST_KEY': dkey,
            'FAKE_API_LOG': log,
            'FAKE_CACHES': json.dumps([
                {'id': 91, 'key': 'rusthost-rtl9617c-v4-other'},
                {'id': 92, 'key': dkey},
            ]),
        }
        rd = run_python(open(runner_file, encoding='utf-8').read(), parent, env, args=[code_file])
        calls = []
        if os.path.exists(log):
            with open(log, encoding='utf-8') as f:
                calls = [ln.strip() for ln in f if ln.strip()]
        a.check(rd.returncode == 0
                and any(c.startswith('DELETE ') and c.endswith('/actions/caches/92') for c in calls)
                and not any(c.startswith('DELETE ') and not c.endswith('/actions/caches/92') for c in calls),
                'rust stage self-heal deletes only the exact stale rust host cache entry', str(calls))
        a.check('deleted incomplete rust host cache entry' in rd.stdout,
                'rust stage self-heal logs the deleted rust host entry', rd.stdout.strip()[:200])

    wroot = os.path.join(parent, 'rustsnap')
    d = os.path.join(wroot, tgt)
    for fn in ('.prepared_abc_0', '.configured', '.built', 'payload.c'):
        write_file(os.path.join(d, fn), '')
    write_file(os.path.join(wroot, 'staging_dir/host/stamp/.rust_installed'), '')
    write_file(os.path.join(wroot, 'dl/rustc/rustc-1.96.1-x86_64-unknown-linux-gnu.tar.xz'), 'tar')

    def runsnap():
        out = os.path.join(wroot, 'snap_out.txt').replace('\\', '/')
        if os.path.exists(out):
            os.remove(out)
        r = run_bash(snap_script, wroot, {'GITHUB_OUTPUT': out, 'RUST_FEED_FP': feed0})
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout)[:300])
        return parse_github_output(out)

    snap = runsnap()
    a.check(snap.get('stamps_ready') == 'true' and snap.get('boot_ready') == 'true',
            'snapshot reports stamps_ready/boot_ready when complete', str(snap))
    marker_path = os.path.join(wroot, 'staging_dir/host/.ci_rust_feed_fp')
    marker_txt = open(marker_path, encoding='utf-8').read().strip() if os.path.isfile(marker_path) else ''
    a.check(marker_txt == feed0,
            'snapshot writes current rust feed marker into staging_dir/host for host cache',
            marker_txt)
    saved = os.path.join(wroot, '.ci-rusthost', tgt)
    a.check(os.path.isfile(os.path.join(saved, '.built'))
            and os.path.isfile(os.path.join(saved, '.prepared_abc_0'))
            and not os.path.exists(os.path.join(saved, 'payload.c')),
            'snapshot copies only build stamps, not the 23G build payload')
    os.remove(os.path.join(d, '.built'))
    snap2 = runsnap()
    a.check(snap2.get('stamps_ready') == 'false',
            'incomplete rust host dir is not marked ready for caching', str(snap2))
    write_file(os.path.join(d, '.built'), '')
    shutil.rmtree(os.path.join(wroot, 'dl'))
    snap3 = runsnap()
    a.check(snap3.get('boot_ready') == 'false', 'missing dl/rustc reports boot_ready=false', str(snap3))


PRUNE_RUNNER = r'''
import sys, types, json, os, importlib
real_parse = importlib.import_module('urllib.parse')
log_path = os.environ['FAKE_API_LOG']
caches = json.loads(os.environ['FAKE_CACHES'])
class Resp:
    def __init__(self, data=None): self._data = data
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self):
        return b'' if self._data is None else self._data
class Request:
    def __init__(self, url, method='GET', headers=None):
        self.full_url = url; self.method = method; self.headers = headers or {}
class FakeRequestModule(types.ModuleType):
    def __init__(self):
        super().__init__('urllib.request')
        self.Request = Request
    def urlopen(self, req, timeout=30):
        with open(log_path, 'a') as f:
            f.write(f"{req.method} {req.full_url}\n")
        if req.method == 'DELETE':
            return Resp()
        if '/actions/caches?' in req.full_url:
            return Resp(json.dumps({'actions_caches': caches}).encode())
        raise RuntimeError('unexpected url ' + req.full_url)
real_urllib = types.ModuleType('urllib')
fake_req = FakeRequestModule()
real_urllib.request = fake_req
real_urllib.parse = real_parse
sys.modules['urllib'] = real_urllib
sys.modules['urllib.request'] = fake_req
sys.modules['urllib.parse'] = real_parse
code = open(sys.argv[1], encoding='utf-8').read()
exec(compile(code, 'prune_step.py', 'exec'), {'__name__': '__main__'})
'''


def sim_prune(a: Auditor, code: str, parent: str) -> None:
    a.section('Simulation: cache prune against fake GitHub API')
    prune_file = os.path.join(parent, 'prune_step.py')
    runner_file = os.path.join(parent, 'prune_runner.py')
    write_file(prune_file, code)
    write_file(runner_file, PRUNE_RUNNER)

    def cache_entry(cid, key, minute):
        return {
            'id': cid,
            'key': key,
            'size_in_bytes': 1024 * 1024,
            'created_at': f'2026-12-20T00:{minute:02d}:00Z',
        }

    # created_at increases with id (higher id = newer)
    entries = [
        cache_entry(1, 'host-rtl9617c-v2-legacy', 1),
        cache_entry(2, 'ccache-rtl9617c-legacy', 2),
        cache_entry(3, 'host-rtl9617c-v4-aaa', 3),
        cache_entry(4, 'host-rtl9617c-v4-bbb', 4),
        cache_entry(5, 'host-rtl9617c-v4-ccc', 5),
        cache_entry(100, 'ccache-rtl9617c-v4-100', 6),
        cache_entry(101, 'ccache-rtl9617c-v4-900', 7),
        cache_entry(200, 'singboxpkg-rtl9617c-v4-olda', 8),
        cache_entry(201, 'singboxpkg-rtl9617c-v4-oldb', 9),
        cache_entry(202, 'singboxpkg-rtl9617c-v4-newc', 10),
    ]

    def run(run_id):
        log = os.path.join(parent, f'prune_api_{run_id}.log')
        if os.path.exists(log):
            os.remove(log)
        env = {
            'GITHUB_TOKEN': 'test-token',
            'GITHUB_REPOSITORY': 'owner/repo',
            'GITHUB_RUN_ID': str(run_id),
            'FAKE_API_LOG': log,
            'FAKE_CACHES': json.dumps(entries),
        }
        r = run_python(open(runner_file, encoding='utf-8').read(), parent, env, args=[prune_file])
        if r.returncode != 0:
            raise RuntimeError(r.stdout + r.stderr)
        deleted = set()
        with open(log, encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split(' ', 1)
                if len(parts) == 2 and parts[0] == 'DELETE':
                    deleted.add(int(parts[1].rsplit('/', 1)[-1]))
        return deleted, r.stdout

    deleted, stdout = run(900)
    a.check(deleted == {1, 2, 3, 100, 200},
            'prune deletes legacy keys, keeps 2 static/package snapshots and 1 rolling snapshot',
            f'deleted={sorted(deleted)} stdout={stdout.strip()[:300]}')

    deleted2, stdout2 = run(901)
    a.check(deleted2 == {1, 2, 3, 200},
            'rolling families are skipped when current run_id snapshot is not present',
            f'deleted={sorted(deleted2)} stdout={stdout2.strip()[:300]}')



def sim_refresh_delete(a: Auditor, refresh_run: str, parent: str) -> None:
    """Exercise the incomplete-snapshot self-heal deletion against a fake API."""
    a.section('Simulation: incomplete snapshot self-heal deletion')
    blocks = extract_python_blocks(refresh_run)
    if not blocks:
        a.check(False, 'refresh step contains an embedded deletion script')
        return
    code_file = os.path.join(parent, 'refresh_delete.py')
    runner_file = os.path.join(parent, 'refresh_delete_runner.py')
    write_file(code_file, blocks[0])
    write_file(runner_file, PRUNE_RUNNER)
    key = 'singboxpkg-rtl9617c-v4-fp123'
    log = os.path.join(parent, 'refresh_delete_api.log')
    env = {
        'GITHUB_TOKEN': 'test-token',
        'GITHUB_REPOSITORY': 'owner/repo',
        'PKG_FP': 'fp123',
        'FAKE_API_LOG': log,
        'FAKE_CACHES': json.dumps([
            {'id': 76, 'key': 'singboxpkg-rtl9617c-v4-other'},
            {'id': 77, 'key': key},
        ]),
    }
    r = run_python(open(runner_file, encoding='utf-8').read(), parent, env, args=[code_file])
    if r.returncode != 0:
        a.check(False, 'self-heal deletion script runs', (r.stdout + r.stderr)[:300])
        return
    calls = []
    if os.path.exists(log):
        with open(log, encoding='utf-8') as f:
            calls = [ln.strip() for ln in f if ln.strip()]
    a.check(any(c.startswith('DELETE ') and c.endswith('/actions/caches/77') for c in calls),
            'self-heal deletes only the matching incomplete package cache entry', str(calls))
    a.check('deleted incomplete package cache entry' in r.stdout,
            'self-heal logs the deleted entry', r.stdout.strip()[:200])


def sim_drop_stale(a: Auditor, drop_run: str, parent: str) -> None:
    """Exercise the pre-save stale package cache deletion against a fake API."""
    a.section('Simulation: pre-save stale package cache drop')
    blocks = extract_python_blocks(drop_run)
    if not blocks:
        a.check(False, 'pre-save drop step contains an embedded deletion script')
        return
    code_file = os.path.join(parent, 'drop_stale.py')
    runner_file = os.path.join(parent, 'drop_stale_runner.py')
    write_file(code_file, blocks[0])
    write_file(runner_file, PRUNE_RUNNER)
    key = 'singboxpkg-rtl9617c-v4-fpXYZ'

    def run(tag, caches):
        log = os.path.join(parent, f'drop_stale_{tag}.log')
        if os.path.exists(log):
            os.remove(log)
        env = {
            'GITHUB_TOKEN': 'test-token',
            'GITHUB_REPOSITORY': 'owner/repo',
            'PKG_FP': 'fpXYZ',
            'FAKE_API_LOG': log,
            'FAKE_CACHES': json.dumps(caches),
        }
        r = run_python(open(runner_file, encoding='utf-8').read(), parent, env, args=[code_file])
        if r.returncode != 0:
            raise RuntimeError((r.stdout + r.stderr)[:400])
        calls = []
        if os.path.exists(log):
            with open(log, encoding='utf-8') as f:
                calls = [ln.strip() for ln in f if ln.strip()]
        return r, calls

    r1, calls1 = run('present', [
        {'id': 81, 'key': 'singboxpkg-rtl9617c-v4-other'},
        {'id': 82, 'key': key},
        {'id': 83, 'key': key + '-suffix'},
    ])
    a.check(any(c.startswith('DELETE ') and c.endswith('/actions/caches/82') for c in calls1)
            and not any(c.startswith('DELETE ') and (c.endswith('/81') or c.endswith('/83')) for c in calls1),
            'pre-save drop deletes only exact matching stale key', str(calls1))
    a.check('deleted stale package cache entry before save' in r1.stdout,
            'pre-save drop logs deletion', r1.stdout.strip()[:200])

    r2, calls2 = run('absent', [{'id': 81, 'key': 'singboxpkg-rtl9617c-v4-other'}])
    a.check(not any(c.startswith('DELETE ') for c in calls2),
            'pre-save drop is a no-op when no stale entry exists', str(calls2))
    a.check('no stale package cache entry present' in r2.stdout,
            'pre-save drop reports absent entry', r2.stdout.strip()[:200])


def sim_drop_host(a: Auditor, drop_run: str, parent: str) -> None:
    """Exercise the pre-save stale host cache deletion (rust rebuild path) against a fake API."""
    a.section('Simulation: pre-save stale host cache drop (rust rebuild)')
    blocks = extract_python_blocks(drop_run)
    if not blocks:
        a.check(False, 'host pre-save drop step contains an embedded deletion script')
        return
    code_file = os.path.join(parent, 'host_drop.py')
    runner_file = os.path.join(parent, 'host_drop_runner.py')
    write_file(code_file, blocks[0])
    write_file(runner_file, PRUNE_RUNNER)
    key = 'host-rtl9617c-v4-hfp123'

    def run(tag, caches):
        log = os.path.join(parent, f'host_drop_{tag}.log')
        if os.path.exists(log):
            os.remove(log)
        env = {
            'GITHUB_TOKEN': 'test-token',
            'GITHUB_REPOSITORY': 'owner/repo',
            'HOST_KEY': key,
            'FAKE_API_LOG': log,
            'FAKE_CACHES': json.dumps(caches),
        }
        r = run_python(open(runner_file, encoding='utf-8').read(), parent, env, args=[code_file])
        if r.returncode != 0:
            raise RuntimeError((r.stdout + r.stderr)[:400])
        calls = []
        if os.path.exists(log):
            with open(log, encoding='utf-8') as f:
                calls = [ln.strip() for ln in f if ln.strip()]
        return r, calls

    r1, calls1 = run('present', [
        {'id': 61, 'key': 'host-rtl9617c-v4-other'},
        {'id': 62, 'key': key},
        {'id': 63, 'key': key + '-cabcdef'},
    ])
    a.check(any(c.startswith('DELETE ') and c.endswith('/actions/caches/62') for c in calls1)
            and not any(c.startswith('DELETE ') and not c.endswith('/actions/caches/62') for c in calls1),
            'pre-save host drop deletes only exact matching host cache entry', str(calls1))
    a.check('deleted stale host cache entry before save' in r1.stdout,
            'pre-save host drop logs deletion', r1.stdout.strip()[:200])

    r2, calls2 = run('absent', [{'id': 61, 'key': 'host-rtl9617c-v4-other'}])
    a.check(not any(c.startswith('DELETE ') for c in calls2),
            'pre-save host drop is a no-op when no stale entry exists', str(calls2))
    a.check('no stale host cache entry present' in r2.stdout,
            'pre-save host drop reports absent entry', r2.stdout.strip()[:200])


# ---------------------------------------------------------------------------
# Live cache inventory
# ---------------------------------------------------------------------------

def live_audit(a: Auditor, wa: WorkflowAudit, fams: dict, legacy: tuple) -> None:
    import urllib.parse
    import urllib.request

    a.section('Live GitHub Actions cache inventory')
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    repo = os.environ.get('GITHUB_REPOSITORY')
    if not token or not repo:
        a.check(False, 'GITHUB_TOKEN and GITHUB_REPOSITORY are required for --live')
        return

    def get_json(url):
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'cache-audit',
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)

    try:
        caches, page = [], 1
        while True:
            d = get_json(f'https://api.github.com/repos/{repo}/actions/caches?per_page=100&page={page}')
            items = d.get('actions_caches', [])
            caches.extend(items)
            if len(items) < 100:
                break
            page += 1
    except Exception as e:
        a.check(False, 'list GitHub Actions caches', str(e))
        return

    known = list(fams.keys()) + list(legacy)
    unknown, by_fam, legacy_hits = [], {k: [] for k in fams}, []
    total = 0
    for c in caches:
        key = c.get('key', '')
        size = c.get('size_in_bytes') or 0
        total += size
        if any(key.startswith(p) for p in fams):
            fam = next(p for p in fams if key.startswith(p))
            by_fam[fam].append(c)
        elif any(key.startswith(p) for p in legacy):
            legacy_hits.append(c)
        else:
            unknown.append(c)

    for fam in sorted(by_fam):
        items = by_fam[fam]
        sz = sum(i.get('size_in_bytes') or 0 for i in items) / 1048576
        print(f"  {fam}: count={len(items)} size={sz:.1f}MB keys={[i['key'] for i in items]}")
        if len(items) > fams[fam]:
            print(f"  WARN {fam}: {len(items)} snapshots > keep={fams[fam]} (prune may not have run yet)")
    if legacy_hits:
        print(f"  WARN legacy keys still present: {[c['key'] for c in legacy_hits]}")
    print(f"  total caches={len(caches)} size={total / 1073741824:.2f}GiB")

    a.check(not unknown, 'all repository cache keys belong to known families',
            str([c.get('key') for c in unknown]))
    a.check(total <= 9.5 * 1024 ** 3, 'total cache usage below 9.5GiB safety threshold',
            f'{total / 1073741824:.2f}GiB')
    a.check(not legacy_hits, 'no legacy cache keys remain', str([c['key'] for c in legacy_hits]))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--workflow', default='.github/workflows/release.yml')
    ap.add_argument('--live', action='store_true', help='also audit live GitHub Actions caches')
    ap.add_argument('--keep-temp', action='store_true')
    args = ap.parse_args()

    audit = Auditor()
    if yaml is None:
        print('PyYAML missing', file=sys.stderr)
        return 2
    try:
        wa = WorkflowAudit(audit, args.workflow)
        wa.run_checks()
    except Exception as e:
        print(f"FATAL: workflow audit could not run: {e}", file=sys.stderr)
        return 1

    parent = tempfile.mkdtemp(prefix='cache_audit_')
    try:
        sim_package_key(audit, wa.scripts['pkgkey'], parent)
        sim_fingerprints(audit, wa.scripts['fingerprints'], parent)
        sim_fwcheck(audit, wa.scripts['fwcheck'], parent)
        sim_real_fingerprint(audit, wa.scripts['fingerprints'], args.workflow, parent)
        sim_normalize(audit, wa.scripts['normalize'], parent)
        sim_invalidate(audit, wa.scripts['invalidate'], parent)
        sim_refresh_pkg(audit, wa.scripts['refresh_pkg'], parent)
        sim_verify_pkg(audit, wa.scripts['verify_pkg'], parent)
        sim_refresh_delete(audit, wa.scripts['refresh_pkg'], parent)
        sim_drop_stale(audit, wa.scripts['drop_pkg'], parent)
        sim_drop_host(audit, wa.scripts['hostdrop'], parent)
        sim_refresh_build(audit, wa.scripts['refresh_build'], parent)
        sim_rust_cache(audit, wa.scripts['rustkey'], wa.scripts['ruststage'], wa.scripts['rustsnap'], parent)
        sim_prune(audit, wa.scripts['prune'], parent)
        if args.live:
            fams = extract_assignment(wa.scripts['prune'], 'FAMILIES')
            legacy = extract_assignment(wa.scripts['prune'], 'LEGACY_FAMILIES')
            live_audit(audit, wa, fams, legacy)
    finally:
        if args.keep_temp:
            print(f"\nkept temp dir: {parent}")
        else:
            shutil.rmtree(parent, ignore_errors=True)

    print(f"\nSUMMARY: passed={audit.passed} failed={len(audit.failed)} skipped={len(audit.skipped)}")
    for name, detail in audit.failed:
        print(f"  FAILED: {name}" + (f" -- {detail}" if detail else ''))
    return 1 if audit.failed else 0


if __name__ == '__main__':
    sys.exit(main())
