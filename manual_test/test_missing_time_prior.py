"""只用合成声明检查缺失时间先验；不对真实400篇新闻评分。"""
import copy
import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
V3="mc-score-optimized-v3-smoothed-direction"

class MissingTimePriorTests(unittest.TestCase):
    # 【测试输入】隔离来源与时间因子，沿用已知合法的单条合成声明。
    def setUp(self):
        self.request=json.loads((ROOT/'manual_test/input.directional-smoke.json').read_text(encoding='utf-8'))
        self.request['atomic_claims']=self.request['atomic_claims'][:1]
        self.request['logic_edges']=[]
        self.request['jury_opinions']=self.request['jury_opinions'][:1]
        self.config=json.loads((ROOT.parent/'algorithm_materials_v2/qualifier_model.sandbox.json').read_text(encoding='utf-8'))

    # 【进程校验】临时目录边界经核对，结果只读到内存，不保存真实新闻评分。
    def predict(self,config=None):
        parent=(ROOT/'manual_test').resolve()
        with tempfile.TemporaryDirectory(dir=parent) as folder:
            work=Path(folder).resolve();self.assertTrue(work.is_relative_to(parent))
            (work/'input.json').write_text(json.dumps(self.request,ensure_ascii=False),encoding='utf-8')
            (work/'model.json').write_text(json.dumps(config or self.config),encoding='utf-8')
            return subprocess.run([str(ROOT/'build-mingw/news_qualifier.exe'),'predict','--input',str(work/'input.json'),
                '--model',str(work/'model.json'),'--stdout'],capture_output=True,encoding='utf-8',timeout=30)

    # 【检查中间量】不能只看最终分数，要核对间隔、先验标记与可靠性基线。
    def assessment(self):
        result=self.predict();self.assertEqual(result.returncode,0,result.stderr)
        value=json.loads(result.stdout)
        self.assertEqual(value['qualification_result']['algorithm_version'],self.config['algorithm_version'])
        return value['qualification_result']['layer_1_evidence_authenticity']['claims'][0]['evidence'][0]

    def test_sensitive_missing_either_or_both_dates_uses_30_days(self):
        c=self.request['atomic_claims'][0];e=c['evidence'][0]
        for a,b in [(None,None),(20000,None),(None,20010)]:
            with self.subTest(claim_day=a,evidence_day=b):
                c.update(time_sensitive=True,event_day=a);e['event_day']=b
                score=self.assessment()
                self.assertAlmostEqual(score['timeliness'],math.exp(-0.3),places=12)
                self.assertTrue(score['used_missing_time_prior'])
                self.assertEqual(score['effective_time_gap_days'],30)

    def test_non_sensitive_missing_dates_stays_one(self):
        c=self.request['atomic_claims'][0];c.update(time_sensitive=False,event_day=None);c['evidence'][0]['event_day']=None
        score=self.assessment();self.assertEqual(score['timeliness'],1)
        self.assertFalse(score['used_missing_time_prior']);self.assertIsNone(score['effective_time_gap_days'])

    def test_known_dates_use_actual_absolute_gap(self):
        c=self.request['atomic_claims'][0];c.update(time_sensitive=True,event_day=20000)
        for day in (19990,20010):
            c['evidence'][0]['event_day']=day;score=self.assessment()
            self.assertAlmostEqual(score['timeliness'],math.exp(-0.1),places=12)
            self.assertEqual(score['effective_time_gap_days'],10);self.assertFalse(score['used_missing_time_prior'])

    def test_prior_is_configurable(self):
        self.request['atomic_claims'][0].update(time_sensitive=True,event_day=None)
        self.config['fixed_parameters'].update(missing_time_gap_days=7,time_decay_per_day=0.02)
        self.assertAlmostEqual(self.assessment()['timeliness'],math.exp(-0.14),places=12)

    def test_v3_defaults_to_30_days_without_explicit_prior(self):
        self.config['algorithm_version']=V3;del self.config['fixed_parameters']['missing_time_gap_days']
        self.request['atomic_claims'][0].update(time_sensitive=True,event_day=None)
        score=self.assessment()
        self.assertAlmostEqual(score['timeliness'],math.exp(-0.3),places=12)
        self.assertEqual(score['effective_time_gap_days'],30)
        self.assertTrue(score['used_missing_time_prior'])

    def test_zero_gap_can_be_explicitly_configured(self):
        self.request['atomic_claims'][0].update(time_sensitive=True,event_day=None)
        self.config['fixed_parameters']['missing_time_gap_days']=0
        score=self.assessment();self.assertEqual(score['timeliness'],1)
        self.assertTrue(score['used_missing_time_prior'])

    def test_invalid_or_misversioned_config_rejected(self):
        for kind in ('negative','null','string','bool','old_v4'):
            config=copy.deepcopy(self.config)
            if kind=='negative':config['fixed_parameters']['missing_time_gap_days']=-1
            elif kind=='null':config['fixed_parameters']['missing_time_gap_days']=None
            elif kind=='string':config['fixed_parameters']['missing_time_gap_days']='30'
            elif kind=='bool':config['fixed_parameters']['missing_time_gap_days']=True
            else:config['algorithm_version']='mc-score-optimized-v4-missing-time-prior'
            result=self.predict(config);self.assertEqual(result.returncode,3,result.stderr)

    def test_official_registry_baseline(self):
        self.request['atomic_claims'][0]['time_sensitive']=False
        self.assertAlmostEqual(self.assessment()['base_reliability'],0.9)

if __name__=='__main__':
    unittest.main()
