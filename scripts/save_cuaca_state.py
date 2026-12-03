#!/usr/bin/env python3
"""Publish only the weather ledger on the latest tree; never rebase runner code."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

STATE = 'data/dataloka-cuaca-state.json'
MISSING = object()


def merge(base, local, remote, path=()):
    if local == remote or remote == base:
        return copy.deepcopy(local)
    if local == base:
        return copy.deepcopy(remote)
    if isinstance(local, dict) and isinstance(remote, dict):
        base = base if isinstance(base, dict) else {}
        # Conflicting publication identities require human reconciliation, not loss.
        if local.get('post_id') and remote.get('post_id') and local['post_id'] != remote['post_id']:
            raise ValueError('Conflicting WordPress post IDs at ' + '.'.join(path))
        out = {}
        for key in base.keys() | local.keys() | remote.keys():
            b, l, r = base.get(key, MISSING), local.get(key, MISSING), remote.get(key, MISSING)
            if l is MISSING:
                if r is not MISSING and r != b:
                    out[key] = copy.deepcopy(r)
            elif r is MISSING:
                if l != b:
                    out[key] = copy.deepcopy(l)
            else:
                out[key] = merge(b, l, r, path + (key,))
        return out
    if path and path[-1].endswith('_at') and isinstance(local, str) and isinstance(remote, str):
        return max(local, remote)
    if path and path[0] == 'draft_intents' and isinstance(local, list) and isinstance(remote, list):
        return [json.loads(v) for v in dict.fromkeys(json.dumps(x, sort_keys=True) for x in remote + local)]
    # Single-publisher coordination makes simultaneous edits to the same field
    # exceptional. Fail closed and retain the local file instead of guessing.
    raise ValueError('Concurrent weather state edit at ' + '.'.join(path))


def git(*args, input=None, env=None):
    return subprocess.check_output(['git', *args], input=input, env=env).decode().strip()


def save():
    if not Path(STATE).exists():
        return
    gitdir = Path(git('rev-parse', '--absolute-git-dir'))
    baseline = gitdir / 'cuaca-save-base.json'
    local = json.loads(Path(STATE).read_text())
    base = json.loads(baseline.read_text() if baseline.exists() else git('show', 'HEAD:' + STATE))
    git('config', 'user.name', 'github-actions[bot]')
    git('config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
    for attempt in range(5):
        git('fetch', 'origin', 'main')
        head = git('rev-parse', 'origin/main')
        remote = json.loads(git('show', head + ':' + STATE))
        merged = merge(base, local, remote)
        raw = (json.dumps(merged, indent=2, ensure_ascii=False) + '\n').encode()
        if merged != remote:
            blob = git('hash-object', '-w', '--stdin', input=raw)
            with tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / 'index'))
                git('read-tree', head, env=env)
                git('update-index', '--add', '--cacheinfo', '100644', blob, STATE, env=env)
                tree = git('write-tree', env=env)
            commit = git('commit-tree', tree, '-p', head, input=b'data: reconcile Dataloka weather ledger\n')
            result = subprocess.run(['git', 'push', 'origin', commit + ':refs/heads/main'])
            if result.returncode:
                time.sleep(min(2 ** attempt, 8))
                continue
        Path(STATE).write_bytes(raw)
        baseline.write_bytes(raw)
        print('Weather ledger persisted without changing runner code')
        return
    raise RuntimeError('Cannot persist weather ledger after five safe attempts; local state retained')


if __name__ == '__main__':
    save()
