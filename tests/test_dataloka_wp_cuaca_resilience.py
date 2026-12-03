"""Offline integration tests; no production load."""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dataloka_wp_cuaca as p
from save_cuaca_state import merge
from test_dataloka_wp_cuaca import example, DummyWP


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=p.UTC)

    def test_total_source_failure_does_not_advance_success_heartbeat(self):
        state={'alerts':{},'last_checked_at':'2026-11-22T00:00:00+00:00'}
        p.collect([],state,self.now,failed_urls=[p.NOWCAST_WEB])
        self.assertNotIn('last_collection_at',state)
        self.assertEqual(state['last_checked_at'],'2026-11-22T00:00:00+00:00')
        self.assertEqual(state['last_collection_attempt_at'],self.now.isoformat())

    def test_twenty_provinces_serial_and_no_repeat_requests(self):
        entries = [dict(example(), region=f'Province {i}', key=str(i)) for i in range(20)]
        wp, state = DummyWP(), {'alerts': {}}
        self.assertEqual(p.process(entries, 'live', self.now, wp, state), 20)
        self.assertFalse(state['pending'])
        self.assertEqual(p.process(entries, 'live', self.now, wp, state), 0)
        self.assertEqual(len(wp.calls), 20)

    def test_identifier_and_sent_churn_does_not_touch_wp(self):
        entry, wp, state = example(), DummyWP(), {'alerts': {}}
        p.process([entry], 'live', self.now, wp, state)
        changed = dict(entry, key='rotated', identifier='rotated', issued='2026-11-22T11:20:00+07:00')
        self.assertEqual(p.process([changed], 'live', self.now, wp, state), 0)
        self.assertEqual(len(wp.calls), 1)

    def test_semantic_area_order_and_reduction(self):
        e = dict(example(), description='Hujan akan terjadi pada siang hari khususnya di A, B, dan C. Kondisi ini berbahaya.')
        self.assertEqual(p.fingerprint(e), p.fingerprint(dict(e, description=' Hujan akan terjadi pada siang hari khususnya di C, A, dan B.  Kondisi ini berbahaya. ')))
        self.assertNotEqual(p.fingerprint(e), p.fingerprint(dict(e, description=e['description'].replace('A, B, dan C','A dan C'))))
        self.assertNotEqual(p.fingerprint(e), p.fingerprint(dict(e, expires='2026-11-22T13:30:00+07:00')))

    def test_all_period_boundaries_local_zones(self):
        for offset, region in [(7,'Jawa Barat'), (8,'Bali'), (9,'Papua')]:
            zone=dt.timezone(dt.timedelta(hours=offset))
            for hour, period in [(6,'Pagi'), (12,'Siang'), (15,'Sore'), (18,'Malam')]:
                now=dt.datetime(2026,11,22,hour,5,tzinfo=zone)
                e=dict(example(),region=region,issued=(now-dt.timedelta(minutes=20)).isoformat(),
                       effective=(now-dt.timedelta(minutes=15)).isoformat(),expires=(now+dt.timedelta(hours=1)).isoformat())
                handoff=p.morning_handoff(e,now)
                self.assertEqual(p.period_details(handoff),(now.date(),'Pagi' if hour==6 else period))
                self.assertEqual(p.period_details(dict(e,issued=now.astimezone(p.UTC).isoformat())),(now.date(),period))

    def test_newer_website_supersedes_readable_cap(self):
        e=example(); url=p.NOWCAST_WEB+'/32'
        newer=dict(e,source='bmkg-website',url=url,issued='2026-11-22T11:20:00+07:00')
        entries=[e]
        with mock.patch.object(p,'fetch_web',return_value='page'), mock.patch.object(p,'web_listing',return_value={url:('Jawa Barat',p.instant(e['effective']),p.instant(e['expires']))}), mock.patch.object(p,'parse_web_alert',return_value=newer):
            p.collect_web_fallback(entries,{},self.now,[])
        self.assertEqual(entries,[newer])

    def test_older_website_does_not_replace_newer_cap(self):
        e=example(); url=p.NOWCAST_WEB+'/32'; old=dict(e,source='bmkg-website',url=url,issued='2026-11-22T10:50:00+07:00')
        entries=[e]
        with mock.patch.object(p,'fetch_web',return_value='page'), mock.patch.object(p,'web_listing',return_value={url:('Jawa Barat',p.instant(e['effective']),p.instant(e['expires']))}), mock.patch.object(p,'parse_web_alert',return_value=old):
            p.collect_web_fallback(entries,{},self.now,[])
        self.assertEqual(entries,[e])

    def test_rate_limit_preserves_queue_and_retry_after(self):
        wp=p.WeatherWordPress('test','test')
        err=urllib.error.HTTPError('https://dataloka.id',429,'busy',{'Retry-After':'1200'},None)
        with mock.patch.object(p.urllib.request,'urlopen',side_effect=err) as request, mock.patch.object(p.time,'sleep'):
            with self.assertRaises(RuntimeError): wp.request('GET','posts')
        self.assertEqual(request.call_count,1)
        self.assertEqual(wp.retry_after,1200)
        with mock.patch.object(p.urllib.request,'urlopen') as blocked:
            with self.assertRaisesRegex(RuntimeError,'circuit open'): wp.request('POST','posts',payload={})
            blocked.assert_not_called()
        state={'alerts':{}}; fake=DummyWP(); fake.retry_after=1200
        with mock.patch.object(fake,'save',side_effect=RuntimeError('HTTP 429')):
            with self.assertRaises(RuntimeError): p.process([example()],'live',self.now,fake,state)
        self.assertEqual(p.instant(state['publish_retry_at']),self.now+dt.timedelta(seconds=1200))
        self.assertEqual(p.process(None,'live',self.now,fake,state),0)
        self.assertTrue(state['pending'])

    def test_expiry_and_explicit_revocation_enqueue_status_only(self):
        entry=example(); state={'alerts':{}};wp=DummyWP()
        p.process([entry],'live',self.now,wp,state)
        p.collect([],state,p.instant(entry['expires'])+dt.timedelta(seconds=1))
        self.assertFalse(state['pending'])
        self.assertEqual(list(state['status_updates'].values()),['berakhir'])
        state.pop('status_updates')
        p.collect([],state,self.now,cancelled=[entry['identifier']])
        self.assertEqual(list(state['status_updates'].values()),['dicabut oleh BMKG'])

    def test_merge_disjoint_publications_and_pending_deletion(self):
        base={'alerts':{},'pending':{'a':{'key':'a'}},'draft_intents':{}}
        local=copy.deepcopy(base);remote=copy.deepcopy(base)
        local['alerts']['a']={'post_id':1};local['pending'].pop('a');local['draft_intents']['c']=[{'digest':'x'}]
        remote['alerts']['b']={'post_id':2};remote['pending']['b']={'key':'b'}
        result=merge(base,local,remote)
        self.assertEqual(result['alerts'],{'a':{'post_id':1},'b':{'post_id':2}})
        self.assertEqual(result['pending'],{'b':{'key':'b'}})
        self.assertEqual(result['draft_intents'],local['draft_intents'])

    def test_merge_never_drops_conflicting_post_id(self):
        with self.assertRaises(ValueError):
            merge({'alerts':{}},{'alerts':{'a':{'post_id':1}}},{'alerts':{'a':{'post_id':2}}})

    def test_watchdog_distinguishes_working_and_stalled_keeper(self):
        from cuaca_watchdog import healthy
        recent=(self.now-dt.timedelta(minutes=10)).isoformat()
        stale=(self.now-dt.timedelta(minutes=45)).isoformat()
        self.assertTrue(healthy({'last_collection_at':recent},stale,self.now))
        self.assertTrue(healthy({'last_publication_at':recent},stale,self.now))
        self.assertFalse(healthy({'last_checked_at':recent},stale,self.now))
        self.assertTrue(healthy({},recent,self.now))

    def test_real_git_concurrent_tree_changes_no_force_or_rebase(self):
        script=Path(p.ROOT)/'scripts/save_cuaca_state.py'
        def run(cwd,*args):
            return subprocess.check_output(args,cwd=cwd,stderr=subprocess.STDOUT).decode()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); remote=root/'remote';a=root/'a';b=root/'b'
            run(root,'git','init','--bare',str(remote));run(root,'git','clone',str(remote),str(a))
            run(a,'git','config','user.name','test');run(a,'git','config','user.email','test@example.invalid')
            run(a,'git','checkout','-b','main');(a/'data').mkdir()
            (a/p.STATE.name).unlink(missing_ok=True)
            state=a/'data/dataloka-cuaca-state.json';state.write_text(json.dumps({'version':1,'alerts':{},'pending':{}}))
            run(a,'git','add','.');run(a,'git','commit','-m','base');run(a,'git','push','origin','main')
            run(root,'git','clone','-b','main',str(remote),str(b));run(b,'git','config','user.name','test');run(b,'git','config','user.email','test@example.invalid')
            (b/'unrelated').write_text('keep');remote_state={'version':1,'alerts':{'remote':{'post_id':2}},'pending':{}}
            (b/'data/dataloka-cuaca-state.json').write_text(json.dumps(remote_state))
            run(b,'git','add','.');run(b,'git','commit','-m','other writer');run(b,'git','push','origin','main')
            local={'version':1,'alerts':{'local':{'post_id':1}},'pending':{}};state.write_text(json.dumps(local))
            head=run(a,'git','rev-parse','HEAD');run(a,sys.executable,str(script))
            self.assertEqual(run(a,'git','rev-parse','HEAD'),head)
            self.assertEqual(run(a,'git','show','origin/main:unrelated').strip(),'keep')
            merged=json.loads(state.read_text());self.assertEqual(len(merged['alerts']),2)
            # Second save uses acknowledged baseline, not stale HEAD.
            merged['last_checked_at']='2026-12-03T06:00:00+00:00';state.write_text(json.dumps(merged))
            run(a,sys.executable,str(script))
            self.assertEqual(len(json.loads(state.read_text())['alerts']),2)

if __name__=='__main__': unittest.main()
