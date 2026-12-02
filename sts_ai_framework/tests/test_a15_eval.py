import unittest

from selectcard.src.a15_data import evaluation_schedule
from sts_ai_framework.headless.a15_eval import promotion


def outcome(boss, floor, entered=True):
    return dict(boss=boss, terminal_floor=floor, entered_boss=entered,
                status="complete" if floor is not None else "aborted")


class A15EvaluationTest(unittest.TestCase):
    def test_promotion_is_paired_and_retains_confirmed_censored_boss_passes(self):
        pairs = []
        for case in evaluation_schedule():
            rows = dict(legacy=outcome("fail", 33),
                        finetuned=outcome("pass", 40))
            pairs.append({**case, "arms": rows})
        # A valid kill survives a later, censored stop. An unobserved kill never becomes a failure.
        pairs[0]["arms"]["finetuned"] = outcome("pass", None)
        pairs[1]["arms"]["finetuned"] = outcome("unknown", None)
        s = promotion(pairs)
        self.assertTrue(s["promotion_recommended"])
        self.assertEqual(s["act2_boss"]["pairs"], 159)
        self.assertEqual(s["terminal_floor"]["pairs"], 158)
        self.assertEqual(s["arms"]["finetuned"]["pass"], 159)
        self.assertEqual(s["arms"]["finetuned"]["unknown"], 1)

    def test_missing_one_roles_known_pairs_is_not_a_pass(self):
        pairs = []
        for case in evaluation_schedule():
            candidate = outcome("unknown", None) if case["role"] == "WATCHER" else outcome("pass", 50)
            pairs.append({**case, "arms": dict(legacy=outcome("fail", 30), finetuned=candidate)})
        report = promotion(pairs)
        self.assertFalse(report["conditions"]["known_pairs"])
        self.assertFalse(report["promotion_recommended"])
