#!/usr/bin/env python3
"""One-off controlled weather deployment and authenticated readback."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import time
from cuaca_watchdog import api
from dataloka_wp_cuaca import WeatherWordPress, UTC, instant, hash_value, canonical_province

REPO=os.environ['GITHUB_REPOSITORY']
START=dt.datetime.now(UTC)


def state():
    subprocess.run(['git','fetch','origin','main'],check=True,stdout=subprocess.DEVNULL)
    return json.loads(subprocess.check_output(['git','show','origin/main:data/dataloka-cuaca-state.json']))


def runs():
    return api(f'repos/{REPO}/actions/workflows/dataloka-wp-cuaca-keeper.yml/runs?per_page=30')['workflow_runs']


def main():
    before=state()
    own_sha=os.environ['GITHUB_SHA']
    # Only sessions predating this explicitly triggered deployment are eligible.
    old=[r for r in runs() if r['status']=='in_progress' and instant(r['created_at'])<START
         and r['head_sha']!=own_sha]
    deadline=time.monotonic()+360
    while old:
        current=state()
        if not current.get('pending') and not current.get('draft_intents'):
            for run in old:
                print('Controlled weather code handoff:',run['id'],flush=True)
                api(f'repos/{REPO}/actions/runs/{run["id"]}/cancel','POST')
            break
        if time.monotonic()>deadline:
            raise RuntimeError('Weather writes still pending; healthy publisher left running')
        time.sleep(30)
    old_ids={r['id'] for r in old}
    # Shared concurrency ensures the successor cannot overlap a cancelling job.
    if not any(r['id'] not in old_ids and r['status'] in ('queued','pending','waiting','in_progress') for r in runs()):
        api(f'repos/{REPO}/actions/workflows/dataloka-wp-cuaca-keeper.yml/dispatches','POST',('ref=main',))
    deadline=time.monotonic()+900
    complete=False
    while time.monotonic()<deadline:
        current=state()
        stamp=current.get('last_publish_cycle_at')
        if stamp and instant(stamp)>=START and str(current.get('runner_id')) not in {str(i) for i in old_ids}:
            if not current.get('pending'):
                complete=True;break
        print('Waiting for verified cycle; pending=',len(current.get('pending',{})),flush=True)
        time.sleep(30)
    current=state()
    periods=current.get('province_periods',{})
    selected={k:v for k,v in periods.items() if v.get('day')==START.astimezone(dt.timezone(dt.timedelta(hours=7))).date().isoformat()}
    ids=sorted({v['post_id'] for v in selected.values()})
    wp=WeatherWordPress(os.environ['WP_USERNAME'],os.environ['WP_APP_PASSWORD'])
    posts=wp.call('GET','posts',{'include':','.join(map(str,ids)),'per_page':100,'context':'edit'}) if ids else []
    verified=[]
    for post in posts:
        record=next(v for v in selected.values() if v['post_id']==post['id'])
        raw=post.get('content',{}).get('raw','')
        meta={k:str(post.get('meta',{}).get(k,'')) for k in ('_yoast_wpseo_focuskw','_yoast_wpseo_title','_yoast_wpseo_metadesc')}
        ok=(post['status']=='publish' and int(post.get('featured_media') or 0)>0 and
            'dataloka-nowcast:' in raw and all(meta.values()))
        row={'id':post['id'],'url':post['link'],'status':post['status'],'featured_media':post.get('featured_media'),
             'published_at':post.get('date_gmt'),'modified_at':post.get('modified_gmt'),'verified':ok,
             'ledger_body_matches':hash_value(raw)==record.get('last_wp_digest'),
             'ledger_seo_matches':hash_value(json.dumps(meta,sort_keys=True,ensure_ascii=False))==record.get('yoast_meta_digest')}
        verified.append(row)
        print('WORDPRESS READBACK',json.dumps(row),flush=True)
    baseline=before.get('province_periods',{})
    created=[v['post_id'] for k,v in periods.items() if k not in baseline]
    updated=[v['post_id'] for k,v in periods.items() if k in baseline and v.get('last_wp_digest')!=baseline[k].get('last_wp_digest')]
    report={'checked_at':dt.datetime.now(UTC).isoformat(),'complete_cycle':complete,
            'heartbeat':current.get('last_checked_at'),'collection_at':current.get('last_collection_at'),
            'publication_at':current.get('last_publication_at'),'runner_id':current.get('runner_id'),
            'active_provinces':current.get('active_province_count'),'website_active_count':current.get('website_active_count'),
            'pending_count':len(current.get('pending',{})),'pending':current.get('pending',{}),
            'source_errors':current.get('source_errors',[]),'unread_urls':current.get('unread_urls',[]),
            'created_ids':created,'updated_ids':updated,'verified_posts':verified,
            'last_publish_cycle':current.get('last_publish_cycle')}
    Path('nowcast-production-report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
    summary={k:v for k,v in report.items() if k not in ('verified_posts','pending')}
    print(json.dumps(summary,indent=2),flush=True)
    if not complete or any(not p['verified'] for p in verified):
        raise RuntimeError('Production acceptance incomplete; inspect report instead of claiming success')

if __name__=='__main__': main()
