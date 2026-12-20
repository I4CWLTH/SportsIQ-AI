import datetime as dt
import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import college_pilot as c

class CollegeTests(unittest.TestCase):
    def test_twelve_signals_and_no_double_count(self):
        p,s=c.score(.61,{"recordEdge":.085,"homeEdge":.025},{})
        self.assertEqual(len(s),12)
        self.assertEqual(p,.61)
        self.assertEqual(sum(v["available"] for v in s.values()),2)
        self.assertTrue(all(s[k]["delta"] is None for k in c.POLICY))

    def test_caps_and_pick_flip(self):
        p,s=c.score(.53,{"recordEdge":.005,"homeEdge":.025},{k:-1000 for k in c.POLICY})
        self.assertAlmostEqual(p,.41)
        self.assertLess(p,.5)
        self.assertAlmostEqual(sum(s[k]["delta"] for k in c.POLICY),p-.53,places=6)
        for g,cap in c.GROUP_LIMITS.items():
            self.assertLessEqual(sum(abs(v["delta"]) for v in s.values() if v.get("group")==g),cap+1e-6)

    def test_no_phantom_injury(self):
        self.assertIsNone(c.absence(None))
        self.assertIsNone(c.absence({"available":False,"players":[]}))
        self.assertEqual(c.absence({"available":True,"players":[]}),0)
        self.assertIsNone(c.absence({"available":True,"players":[{"out":True}]}))

    def test_prior_completed_only(self):
        def item(id,status,offset):
            tip=(dt.datetime(2026,12,21,tzinfo=c.UTC)+dt.timedelta(hours=offset)).isoformat()
            return {"id":id,"date":tip,"competitions":[{"date":tip,"status":{"type":status},"neutralSite":True,"competitors":[{"team":{"id":"1"},"homeAway":"home","score":{"value":81}},{"team":{"id":"2"},"homeAway":"away","score":{"value":70}}]}]}
        final={"completed":True,"state":"post","description":"Final"}
        rows=[item("1",final,-8),item("2",final,-2),item("3",final,5),item("4",{"completed":False,"state":"pre"},-10)]
        with patch.object(c,"schedule",return_value=rows):
            r=c.past("1",2027,dt.datetime(2026,12,21,tzinfo=c.UTC))
        self.assertEqual([g["id"] for g in r],["1"])
        self.assertEqual(r[0]["margin"],11)
        self.assertFalse(r[0]["away"])

    def test_unpaired_and_canceled_excluded(self):
        def rec(id,winner,b,e):
            _,signals=c.score(.55,{"recordEdge":.025,"homeEdge":.025},{"fatigue":.1})
            return {"tip":"2026-12-21T12:00:00Z","teamIds":{"home":str(id),"away":"2"},"baselineSide":b,"enhancedSide":e,
                    "baselineProbability":.55,"enhancedProbability":.45,"signals":signals,"completed":None if winner=="pending" else {"winner":winner}}
        archive={"games":{"1":rec(1,"away","home","away"),"2":rec(2,"home","home","away"),"3":rec(3,None,"home","away"),"4":rec(4,"pending","home","away")}}
        r=c.report(archive)
        self.assertEqual((r["graded"],r["pending"],r["excluded"],r["baselineCorrect"],r["enhancedCorrect"],r["helped"],r["harmed"]),(2,1,1,1,1,1,1))

    def test_quote_validation(self):
        self.assertAlmostEqual(c.moneyline("-150"),.6)
        self.assertAlmostEqual(c.moneyline("+150"),.4)
        self.assertIsNone(c.moneyline("-3.5"))
        self.assertIsNone(c.moneyline(None))

    def test_pregame_snapshot_never_runs_after_tip(self):
        tip="2020-01-01T00:00:00Z"
        g={"date":tip,"probability":.55,"factors":{},"state":"pre"}
        with patch.object(c,"past") as past:
            self.assertIsNone(c.snapshot(g,dt.datetime(2019,12,31,tzinfo=c.UTC)))
        past.assert_not_called()

    def test_grade_uses_actual_winner_not_reference_pick(self):
        row={"tip":"2026-01-01T00:00:00Z","completed":None}
        a={"games":{"11":row}}
        c.grade(a,{"Basketball/college/11":{"side":"away","result":"No"}})
        self.assertEqual(row["completed"]["winner"],"home")

if __name__=="__main__":unittest.main()
