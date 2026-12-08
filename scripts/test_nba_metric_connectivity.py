"""Regression tests for NBA metric collection. No network or production writes."""
import datetime as dt
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import nba_pilot as p

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 8, 12, tzinfo=UTC)

class MetricsTest(unittest.TestCase):
    def test_recent_form_uses_season_history_without_local_archive(self):
        games = [(NOW-dt.timedelta(days=i+1), str(i), '2', True) for i in range(5)]
        previous = [(NOW-dt.timedelta(days=30+i), str(i+20), '3', True) for i in range(5)]
        def prior(team, season, cutoff):
            return games if team == '1' else previous
        with patch.object(p,'prior_games',side_effect=prior), patch.object(p,'box_totals',return_value={'1':(110,), '2':(100,)}):
            self.assertGreater(p.historical_form('1',2027,NOW), .5)

    def test_style_profile_from_box_scores(self):
        recent = [(NOW-dt.timedelta(days=i+1),str(i),'2',True) for i in range(5)]
        def team(id, paint, orb, drb):
            return {'team':{'id':id},'statistics':[{'name':k,'displayValue':str(v)} for k,v in
                    [('pointsInPaint',paint),('offensiveRebounds',orb),('defensiveRebounds',drb)]]}
        payload = {'boxscore':{'teams':[team('1',50,10,30),team('2',40,8,32)]}}
        with patch.object(p,'prior_games',return_value=recent), patch.object(p,'espn_json',return_value=payload), patch.object(p,'box_totals',return_value={'1':(110,100,40,12,80),'2':(100,100,37,9,80)}):
            result=p.style_profile('1',2027,NOW)
            self.assertEqual(len(result),6)
            self.assertAlmostEqual(result[0],50)
            self.assertAlmostEqual(result[1],36)
            self.assertAlmostEqual(result[2],100*10/42)

    def test_matchup_direction_and_missing_data(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            with patch.object(p,'style_profile',side_effect=lambda team,*args: (40,30,20,45,33,22) if team=='1' else (50,36,26,40,30,20)):
                row=p.matchup_sample({'id':'1'},{'id':'2'},.5,NOW,pool)
                self.assertGreater(row['adjusted'], .5)
                self.assertEqual(set(row['components']),{'paint','perimeter','rebounding'})
            with patch.object(p,'style_profile',return_value=None):
                self.assertIsNone(p.matchup_sample({'id':'1'},{'id':'2'},.5,NOW,pool))

    def test_latest_odds_and_matchup_are_graded_only_pregame(self):
        row={'tip':'2026-12-09T00:00:00Z','initial':{'at':'2026-12-08T10:00:00Z','baseline':.5,'features':{'market':None}},
             'latest':{'at':'2026-12-08T12:00:00Z','baseline':.5,'features':{'market':.08}},
             'quality':{'matchup_advantage':{'at':'2026-12-08T12:00:00Z','baseline':.5,'adjusted':.52}},
             'result':1,'result_at':'2026-12-09T04:00:00Z'}
        pairs=p.adaptive_adjustments(row)
        self.assertAlmostEqual(pairs['market'][1],.02)
        self.assertAlmostEqual(pairs['matchup_advantage'][1],.02)
        self.assertEqual(p.adaptive_policy({'g':row})['matchup_advantage']['games'],1)
        self.assertEqual(p.adaptive_policy({'g':row})['matchup_advantage']['weight'],0)
        row['quality']['matchup_advantage']['at']='2026-12-09T01:00:00Z'
        self.assertNotIn('matchup_advantage',p.adaptive_adjustments(row))

if __name__ == '__main__':
    unittest.main()
