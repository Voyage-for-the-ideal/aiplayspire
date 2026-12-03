from copy import deepcopy
import unittest

from run_search_speed_campaign import ROLES, decide, plan_cases


class CampaignGateTest(unittest.TestCase):
    def reports(self):
        a = dict(attempts=[{"role": role, "seed": i} for i, role in enumerate(ROLES)],
                 by_role={role: dict(complete=12, act2_pass=4, victories=2) for role in ROLES},
                 bosses={"2": {"Champ": 2, "Collector": 2}, "3": {"Awakened One": 2, "Time Eater": 2}},
                 complete_per_hour=10, mean_terminal_floor=33,
                 replay_errors={}, validation_faults={}, mean_game_seconds=100, mean_search_seconds=90)
        b, c = deepcopy(a), deepcopy(a)
        b["complete_per_hour"], c["complete_per_hour"] = 11, 13
        return {"A": a, "B": b, "C": c}

    def test_seed_assignment_is_reproducible_disjoint_and_balanced(self):
        a, b = (plan_cases("example", split, rounds) for split, rounds in (("pilot", 6), ("formal", 100)))
        seeds = set()
        for lanes, rounds in ((a, 6), (b, 100)):
            self.assertEqual(len(lanes), 2)
            for lane in lanes:
                self.assertEqual(len(lane), rounds * 4)
                for role in ROLES:
                    self.assertEqual(sum(x["role"] == role for x in lane), rounds)
                for x in lane:
                    self.assertNotIn(x["seed"], seeds)
                    seeds.add(x["seed"])
        self.assertEqual(a, plan_cases("example", "pilot", 6))

    def test_gate_accepts_fastest_only_when_quality_and_throughput_pass(self):
        reports = self.reports()
        self.assertEqual(decide(reports)["selected"], "C")
        reports["C"]["validation_faults"]["case"] = "Unverified action"
        self.assertEqual(decide(reports)["selected"], "B")
        reports["B"]["by_role"]["THE_SILENT"]["act2_pass"] -= 1
        self.assertEqual(decide(reports)["selected"], "A")

    def test_gate_blocks_speed_only_and_unpaired_or_same_boss_cohorts(self):
        reports = self.reports()
        reports["B"]["complete_per_hour"] = 10.4
        self.assertEqual(decide(reports)["selected"], "A")
        reports["C"]["attempts"][0]["seed"] = 99
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            decide(reports)
        reports["A"]["bosses"]["2"] = {"Champ": 6}
        with self.assertRaisesRegex(ValueError, "varied bosses"):
            decide(reports)
