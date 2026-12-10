import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
from scripts import predictions

class PredictionIntegration(unittest.TestCase):
    def test_slate_uses_local_nba_model_only_for_nba(self):
        game = {'id': 'new', 'probability': .49, 'status': 'Scheduled',
                'date': (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).isoformat()}
        updated = {**game, 'probability': .531}
        with patch.object(predictions, 'fetch', return_value={'games': [game]}), \
             patch.object(predictions.subprocess, 'run') as command:
            command.return_value.stdout = json.dumps([updated])
            _, result = predictions.slate(('Basketball','pro','2026-12-10'))
            self.assertEqual(result[0][1], .531)
            command.assert_called_once()
            command.reset_mock()
            _, result = predictions.slate(('Basketball','college','2026-12-10'))
            self.assertEqual(result[0][1], .49)
            command.assert_not_called()
    def test_missing_local_archive_falls_back_to_api(self):
        game = {'id':'new','probability':.49,'status':'Scheduled'}
        with patch.object(predictions,'fetch',return_value={'games':[game]}), \
             patch.object(predictions.subprocess,'run',side_effect=OSError('missing')):
            _, result=predictions.slate(('Basketball','pro','2026-12-10'))
            self.assertEqual(result[0][1],.49)
    def test_saved_records_are_frozen_and_new_records_capture_model(self):
        now=dt.datetime.now(dt.timezone.utc)
        from zoneinfo import ZoneInfo
        day=now.astimezone(ZoneInfo('America/Detroit')).date().isoformat()
        old={'slate':['Basketball','pro',day],'side':'away','team':'Away','recorded':now.isoformat(),'result':None}
        game={'id':'new','status':'Scheduled','date':(now+dt.timedelta(days=1)).isoformat(),
              'probability':.531,'baselineProbability':.49,'home':{'name':'Home'},'away':{'name':'Away'},
              'adaptive':{'shadow':{'used':True,'weight':.1},'signals':{}}}
        def slate(job):
            return job, [(game,.531),({**game,'id':'old'},.531)] if job==('Basketball','pro',day) else []
        with tempfile.TemporaryDirectory() as directory:
            path=pathlib.Path(directory)/'predictions.json'
            path.write_text(json.dumps({'Basketball/pro/old':old}))
            with patch.object(predictions,'FILE',path),patch.object(predictions,'slate',side_effect=slate):
                predictions.main()
            rows=json.loads(path.read_text())
            self.assertEqual(rows['Basketball/pro/old'],old)
            self.assertEqual(rows['Basketball/pro/new']['side'],'home')
            self.assertEqual(rows['Basketball/pro/new']['model'],'adaptive')
            self.assertEqual(rows['Basketball/pro/new']['probability'],.531)
            self.assertEqual(rows['Basketball/pro/new']['baseline_probability'],.49)
            self.assertEqual(rows['Basketball/pro/new']['shadow_weight'],.1)
