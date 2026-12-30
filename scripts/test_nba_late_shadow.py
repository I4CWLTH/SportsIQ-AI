"""Offline regression tests — no account, network, tickets or production writes."""
import datetime as dt
import json
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import nba_late_shadow as s

UTC = dt.timezone.utc
TIP = dt.datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
AT = TIP - dt.timedelta(minutes=30)
DAY = '2026-12-30'
GAME = dict(id='1', date=TIP.isoformat(), state='pre', status='Scheduled',
            away=dict(id='A',name='Away'), home=dict(id='H',name='Home'),
            probability=.61, baselineProbability=.6)
EARLY = dict(recorded=(TIP-dt.timedelta(hours=24)).isoformat(),
             side='home', team='Home', result=None, slate=['Basketball','pro',DAY],
             model_version=s.MODEL, probability=.61, baseline_probability=.6,
             weighted_signals={'net_rating':{'weight':2,'delta':.01}}, shadow_weight=.05)

def basic(side, n):
    return dict(side=side, metric_count=n, shadow_weight=.05,
                weighted_signals={'net_rating':{'weight':2,'delta':.01}})

def quote_event(state='pre'):
    return dict(id='1', date=TIP.isoformat(), competitions=[dict(
      status={'type':{'state':state}}, odds=[{'provider':{'name':'Example'},
        'moneyline':{'away':{'close':{'odds':'+150'}},
                     'home':{'close':{'odds':'-170'}}}}])])


class ShadowTest(unittest.TestCase):
    def test_window_and_post_tip_rejection(self):
        self.assertTrue(s.eligible(GAME, AT))
        for offset in (36,2,0,-1):
            self.assertFalse(s.eligible(GAME,TIP-dt.timedelta(minutes=offset)))
        self.assertFalse(s.eligible(dict(GAME,state='in'),AT))

    def test_early_is_frozen_and_valid(self):
        picks={'Basketball/pro/1':EARLY}
        row=s.early_pick(GAME,picks,AT)
        self.assertEqual(row['metric_count'],4)  # 2 baseline + 1 weighted + AI
        self.assertEqual(row['probability'],.61)
        self.assertIsNone(s.early_pick(GAME,{'Basketball/pro/1':dict(EARLY,recorded=AT.isoformat())},AT))
        self.assertIsNone(s.early_pick(GAME,{'Basketball/pro/1':dict(EARLY,result='Yes')},AT))
        self.assertIsNone(s.early_pick(GAME,{'Basketball/pro/1':dict(EARLY,model_version='old')},AT))
        self.assertNotIn('metric_count',EARLY)

    def test_quote_requires_named_two_sided_pregame_market(self):
        row=s.extract_quote([quote_event()],GAME,AT)
        self.assertEqual((row['away'],row['home']),(150,-170))
        self.assertIsNone(s.extract_quote([quote_event('in')],GAME,AT))
        self.assertIsNone(s.extract_quote([quote_event()],GAME,TIP))
        self.assertIsNone(s.extract_quote([dict(quote_event(),id='2')],GAME,AT))
        event=quote_event()
        event['competitions'][0]['odds'][0]['moneyline']['home']['close']['odds']=None
        self.assertIsNone(s.extract_quote([event],GAME,AT))

    def test_grade_does_not_change_early_or_late_and_never_backfills(self):
        row=dict(tip=TIP.isoformat(),status='pending',early=basic('home',9),late=basic('away',10))
        early=json.dumps(row['early'])
        final=dict(GAME,status='Final',state='post',score='101 – 99')
        self.assertFalse(s.grade(row,final,AT))
        self.assertTrue(s.grade(row,final,TIP+dt.timedelta(hours=3)))
        self.assertEqual(row['winner'],'away')
        self.assertEqual(row['status'],'settled')
        self.assertEqual(json.dumps(row['early']),early)
        missed=dict(tip=TIP.isoformat(),status='awaiting_refresh',early=basic('home',9))
        self.assertTrue(s.grade(missed,final,TIP+dt.timedelta(hours=3)))
        self.assertEqual(missed['status'],'missed_refresh')
        self.assertNotIn('late',missed)
        self.assertFalse(s.grade(row,final,TIP+dt.timedelta(hours=4)))

    def test_rescheduled_excluded(self):
        row=dict(tip=TIP.isoformat(),status='pending')
        self.assertTrue(s.grade(row,dict(GAME,date=(TIP+dt.timedelta(days=1)).isoformat()),AT))
        self.assertEqual(row['status'],'rescheduled')

    def test_matched_report_correct_and_no_fake_odds(self):
        rows=[dict(status='settled',winner='away',early=basic('home',9),
                   late=dict(basic('away',11),quote={'home':-170,'away':150})),
              dict(status='settled',winner='home',early=basic('home',10),late=basic('home',12)),
              dict(status='missed_refresh',winner='home',early=basic('away',6))]
        result=s.summarize(rows)
        self.assertEqual(result['paired_settled'],2)
        self.assertEqual(result['quoted_paired'],1)
        self.assertEqual(result['missed_refresh'],1)
        self.assertEqual(result['early']['accuracy'],50)
        self.assertEqual(result['late']['accuracy'],100)
        self.assertEqual(result['early']['fixed_pnl'],0)
        self.assertEqual(result['late']['fixed_pnl'],1000)
        self.assertEqual(result['early']['common_late_quote_pnl'],-500)
        self.assertEqual(result['late']['common_late_quote_pnl'],750)
        self.assertEqual(result['comparison']['average_metrics_delta'],2)
        self.assertEqual(result['late']['all_12'],1)
        self.assertEqual(result['late']['input_participation']['net_rating'],2)
        self.assertIsNone(s.summarize([])['early']['accuracy'])
        self.assertIsNone(s.summarize(rows[1:])['late']['common_late_quote_roi'])

    def test_real_node_scorer_with_fresh_fixture_and_no_archive_write(self):
        current=dt.datetime.now(UTC)
        tip=(current+dt.timedelta(minutes=29)).isoformat()
        at=(current-dt.timedelta(seconds=2)).isoformat()
        captured=current.isoformat()
        game=dict(id='g',date=tip,state='pre',probability=.49,
                  away={'id':'A'},home={'id':'H'})
        latest=dict(at=at,baseline=.49,teams=[{'id':'A'},{'id':'H'}],
                    features={'market':.2},shadow_probability=.8)
        refine={k:dict(at=at,baseline=.49,value=.3) for k in
                ('injury_impact_v2','fatigue_v2','recent_form_v2')}
        quality={k:dict(at=at,baseline=.49,adjusted=.53) for k in
                 ('net_rating','matchup_advantage','shooting_efficiency','schedule_strength')}
        entry=dict(tip=tip,initial=latest,latest=latest,refined=refine,quality=quality,
                   weighted_latest=dict(at=at,injury_impact_v2=refine['injury_impact_v2'],
                                        rim_size=dict(at=at,matchup={'away':80,'home':81})))
        root=Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as directory:
            tmp=Path(directory)
            (tmp/'scripts').mkdir()
            for path in ('nba-adaptive.js','package.json','scripts/apply_nba_late_shadow.mjs'):
                shutil.copy(root/path,tmp/path)
            archive=tmp/'nba-pilot.json'
            archive.write_text(json.dumps({'games':{},'completed':{},'adaptive_policy':{}}))
            text=archive.read_text()
            command=['node','scripts/apply_nba_late_shadow.mjs']
            payload=dict(game=game,entry=entry,capturedAt=captured)
            run=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True,cwd=tmp,check=True)
            result=s.compact_pick(json.loads(run.stdout),captured)
            self.assertEqual(result['metric_count'],12)
            self.assertEqual(result['side'],'home')
            self.assertEqual(archive.read_text(),text)
            payload['game']['date']=(current-dt.timedelta(seconds=1)).isoformat()
            reject=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True,cwd=tmp)
            self.assertNotEqual(reject.returncode,0)
            self.assertEqual(archive.read_text(),text)

    def test_full_run_keeps_inputs_immutable_and_writes_only_shadow(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)
            archive=path/'nba-pilot.json'
            predictions=path/'predictions.json'
            output=path/'nba-late-shadow.json'
            archive.write_text(json.dumps({'games':{},'completed':{}}))
            predictions.write_text(json.dumps({'Basketball/pro/1':EARLY}))
            pick=dict(basic('away',11),recorded=AT.isoformat(),minutes_before_tip=30)
            with patch.object(s,'FILE',output),patch.object(s,'PREDICTIONS',predictions), \
                 patch.object(s.pilot,'ARCHIVE',archive),patch.object(s,'now',return_value=AT), \
                 patch.object(s,'fetch',return_value={'games':[GAME]}),patch.object(s,'refresh',return_value=pick) as refresh:
                s.main()
                s.main()
                self.assertEqual(refresh.call_count,1)
            rows=json.loads(output.read_text())['games']
            self.assertEqual(rows['1']['status'],'pending')
            self.assertEqual(rows['1']['early']['side'],'home')
            self.assertEqual(rows['1']['late']['side'],'away')
            self.assertEqual(json.loads(predictions.read_text()),{'Basketball/pro/1':EARLY})
            self.assertEqual(json.loads(archive.read_text()),{'games':{},'completed':{}})

if __name__ == '__main__':
    unittest.main()
