"""只运行本地exe，验证置信度加权、来源簇去重及质量维度隔离。"""
import copy
import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConfidenceTests(unittest.TestCase):
    def setUp(self):
        self.base = json.loads((ROOT / "manual_test/input.directional-smoke.json").read_text(encoding="utf-8"))
        self.base["atomic_claims"] = self.base["atomic_claims"][:1]
        self.base["logic_edges"] = []
        cid = self.base["atomic_claims"][0]["claim_id"]
        self.base["jury_opinions"] = [g for g in self.base["jury_opinions"] if g["claim_id"] == cid]
        e = self.base["atomic_claims"][0]["evidence"][0]
        e.update(nli_label="support", nli_confidence=.95, original_source_id="S1")
        self.base["atomic_claims"][0]["evidence"] = [e]

    def predict(self, request, config):
        with tempfile.TemporaryDirectory(dir=ROOT / "manual_test") as folder:
            path = Path(folder) / "input.json"
            path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            model = Path(folder) / "model.json"
            model.write_text(json.dumps(config), encoding="utf-8")
            return subprocess.run([str(ROOT / "build-mingw/news_qualifier.exe"), "predict",
                "--model", str(model), "--input", str(path), "--stdout"],
                capture_output=True, encoding="utf-8")

    def config(self):
        return json.loads((ROOT / "config/model_config.smoke_finite.json").read_text(encoding="utf-8"))

    def evaluate(self, evidence, beta=2.0, mu=2.0):
        request = copy.deepcopy(self.base)
        request["atomic_claims"][0]["evidence"] = evidence
        config = self.config()
        config["optimized_parameters"].update(direction_smoothing_beta=beta, refute_multiplier_mu=mu)
        result = self.predict(request, config)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)["qualification_result"]
        return value["layer_2_evidence_sufficiency"]["claims"][0], value["layer_5_multi_dimensional_aggregation"]["claims"][0]

    def evidence(self, label="support", confidence=.95, source="S1", eid="E1"):
        e = copy.deepcopy(self.base["atomic_claims"][0]["evidence"][0])
        e.update(evidence_id=eid, original_source_id=source, nli_label=label, nli_confidence=confidence)
        return e

    def test_conflicting_directions_use_confidence(self):
        equal, _ = self.evaluate([self.evidence(), self.evidence("refute", .95, "S2", "E2")])
        unequal, _ = self.evaluate([self.evidence(), self.evidence("refute", .55, "S2", "E2")])
        for score in (equal, unequal):
            s, r = score["support_strength"], score["refute_strength"]
            self.assertAlmostEqual(score["direction"], (s-2*r)/(s+2*r+2), places=6)
        self.assertLess(equal["direction"], 0)
        self.assertGreater(unequal["direction"], equal["direction"])

    def test_quality_and_sufficiency_do_not_depend_on_confidence(self):
        high, mh = self.evaluate([self.evidence(confidence=.95)])
        low, ml = self.evaluate([self.evidence(confidence=.15)])
        self.assertLess(low["support_strength"], high["support_strength"])
        self.assertLess(low["content_score"], high["content_score"])
        self.assertEqual(high["sufficiency_score"], low["sufficiency_score"])
        self.assertEqual(mh["dimensions"]["source"], ml["dimensions"]["source"])
        self.assertEqual(mh["dimensions"]["independence"], ml["dimensions"]["independence"])

    def test_same_source_uses_max_weighted_contribution(self):
        single, _ = self.evaluate([self.evidence(confidence=.8)])
        repeated, _ = self.evaluate([self.evidence(confidence=.8), self.evidence(confidence=.3, eid="E2")])
        self.assertEqual(single["support_strength"], repeated["support_strength"])
        self.assertEqual(single["sufficiency_score"], repeated["sufficiency_score"])

    def test_neutral_and_zero_confidence_never_create_direction(self):
        for evidence in ([self.evidence("neutral", .99)], [self.evidence(confidence=0)]):
            score, _ = self.evaluate(evidence)
            self.assertEqual(score["direction"], 0)
            self.assertEqual(score["content_score"], .5)
            self.assertGreater(score["sufficiency_score"], 0)

    def test_refute_and_no_evidence_boundaries(self):
        false, _ = self.evaluate([self.evidence("refute")])
        empty, _ = self.evaluate([])
        self.assertLess(false["direction"], 0)
        self.assertEqual(empty["content_score"], .5)
        self.assertEqual(empty["sufficiency_score"], 0)

    def test_event_time_accepts_null_and_preserves_strings_without_affecting_scores(self):
        baseline = None
        for event_time in (None, "2026-10", "发稿前"):
            request = copy.deepcopy(self.base)
            request["event_time"] = event_time
            result = self.predict(request, self.config())
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["event_time"], event_time)
            if baseline is None:
                baseline = output["qualification_result"]
            else:
                self.assertEqual(output["qualification_result"], baseline)
        for event_time in (0, False, [], {}, ""):
            request = copy.deepcopy(self.base)
            request["event_time"] = event_time
            result = self.predict(request, self.config())
            self.assertEqual(result.returncode, 2)
            self.assertIn("event_time", result.stderr)

    def test_legacy_model_version_is_rejected(self):
        for version in ("mc-score-optimized-v1", "mc-score-optimized-v2-nli-confidence"):
            with self.subTest(version=version):
                config = self.config()
                config["algorithm_version"] = version
                result = self.predict(self.base, config)
                self.assertEqual(result.returncode, 3)
                self.assertIn("v3-smoothed-direction", result.stderr)

    def test_support_only_distinguishes_independent_evidence(self):
        scores = []
        for count in (1, 2, 5):
            score, _ = self.evaluate([self.evidence(source=f"S{i}", eid=f"E{i}") for i in range(count)])
            s = score["support_strength"]
            self.assertAlmostEqual(score["direction"], s/(s+2), places=6)
            self.assertAlmostEqual(score["content_score"], 1/(1+math.exp(-4*s/(s+2))), places=6)
            scores.append(score["content_score"])
        self.assertLess(scores[0], scores[1])
        self.assertLess(scores[1], scores[2])

    def test_two_supports_balance_one_refute(self):
        score, _ = self.evaluate([self.evidence(source="S1", eid="E1"),
            self.evidence(source="S2", eid="E2"), self.evidence("refute", source="S3", eid="E3")])
        self.assertAlmostEqual(score["support_strength"], 2*score["refute_strength"])
        self.assertAlmostEqual(score["direction"], 0)
        self.assertAlmostEqual(score["content_score"], .5)

    def test_config_overrides_do_not_change_evidence_dimensions(self):
        evidence = [self.evidence(), self.evidence("refute", .55, "S2", "E2")]
        baseline, mb = self.evaluate(evidence)
        changed, mc = self.evaluate(evidence, beta=.5, mu=1)
        s, r = changed["support_strength"], changed["refute_strength"]
        self.assertAlmostEqual(changed["direction"], (s-r)/(s+r+.5), places=6)
        self.assertNotEqual(changed["content_score"], baseline["content_score"])
        for field in ("support_strength", "refute_strength", "sufficiency_score", "evidence_clusters"):
            self.assertEqual(baseline[field], changed[field])
        for field in ("sufficiency", "source", "independence", "jury", "consensus"):
            self.assertEqual(mb["dimensions"][field], mc["dimensions"][field])

    def test_invalid_or_missing_direction_parameters_are_rejected(self):
        for field, invalid in (("direction_smoothing_beta", 0), ("direction_smoothing_beta", -1),
                ("refute_multiplier_mu", .9), ("refute_multiplier_mu", 0),
                ("direction_smoothing_beta", "2"), ("refute_multiplier_mu", None)):
            with self.subTest(field=field, invalid=invalid):
                config = self.config()
                config["optimized_parameters"][field] = invalid
                result = self.predict(self.base, config)
                self.assertEqual(result.returncode, 3)
                self.assertIn(field, result.stderr)
        for field in ("direction_smoothing_beta", "refute_multiplier_mu"):
            config = self.config()
            del config["optimized_parameters"][field]
            result = self.predict(self.base, config)
            self.assertEqual(result.returncode, 3)
            self.assertIn(field, result.stderr)

    def test_both_smoke_models_load_with_explicit_parameters(self):
        for name in ("finite", "infinite"):
            config = json.loads((ROOT / f"config/model_config.smoke_{name}.json").read_text(encoding="utf-8"))
            self.assertEqual(config["optimized_parameters"]["direction_smoothing_beta"], 2)
            self.assertEqual(config["optimized_parameters"]["refute_multiplier_mu"], 2)
            result = self.predict(self.base, config)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
