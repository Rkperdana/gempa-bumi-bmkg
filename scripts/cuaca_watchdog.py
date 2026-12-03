#!/usr/bin/env python3
"""Recover only absent/stalled weather keepers, using GitHub's publisher lock."""
import datetime as dt
import json
import os
import subprocess


def api(path, method='GET', fields=()):
    cmd=['gh','api',path,'--method',method]
    for field in fields:
        cmd += ['-f',field]
    output=subprocess.check_output(cmd)
    return json.loads(output) if output.strip() else {}


def healthy(state, created, now):
    stamps=[created]
    for key in ('last_collection_at','last_publication_at'):
        if state.get(key): stamps.append(state[key])
    latest=max(dt.datetime.fromisoformat(s.replace('Z','+00:00')) for s in stamps)
    return (now-latest).total_seconds() <= 1800


def main():
    repo=os.environ['GITHUB_REPOSITORY'];now=dt.datetime.now(dt.timezone.utc)
    state=json.load(open('data/dataloka-cuaca-state.json'))
    runs=api(f'repos/{repo}/actions/workflows/dataloka-wp-cuaca-keeper.yml/runs?per_page=30')['workflow_runs']
    active=[r for r in runs if r['status'] in ('in_progress','queued','pending','waiting')]
    for run in active:
        if run['status'] == 'in_progress' and healthy(state,run['created_at'],now):
            print('Keeper healthy or already queued:',run['id']);return
    for run in active:
        if run['status'] != 'in_progress':
            continue
        print('Cancel stalled weather keeper:',run['id'])
        api(f'repos/{repo}/actions/runs/{run["id"]}/cancel','POST')
    if any(r['status'] != 'in_progress' for r in active):
        print('Replacement already queued');return
    # The shared concurrency group prevents a replacement from publishing until
    # cancellation completes. Never force-cancel or affect earthquake workflows.
    api(f'repos/{repo}/actions/workflows/dataloka-wp-cuaca-keeper.yml/dispatches','POST',('ref=main',))
    print('Requested weather keeper recovery')

if __name__=='__main__': main()
