import copy
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sts_ai_framework.headless import agent, combat_ab as ab


class CombatSearchABTests(unittest.TestCase):
    def test_cohort_is_disjoint_and_shared(self):
        smoke, formal = ab.schedule("smoke"), ab.schedule("formal")
        self.assertEqual(Counter(c["role"] for c in smoke), dict.fromkeys(agent.ROLES, 1))
        self.assertEqual(Counter(c["role"] for c in formal), dict.fromkeys(agent.ROLES, 20))
        self.assertEqual(len({c["seed"] for c in smoke+formal}), 84)
        self.assertEqual(len(formal)*len(ab.ARMS), 240)

    def test_formal_only_keeps_preflight_and_skips_smoke(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = root / "batch"
            batch.mkdir()
            checkpoint = root / "epoch-3.pth"
            phases = ("formal",)
            manifest = {"cpus": dict(zip(ab.ARMS, range(3))), "cases": {"formal": ab.schedule("formal")}}
            with patch.object(ab.signal, "signal"), patch.object(ab, "idle"), \
                    patch.object(ab, "preflight", return_value=manifest) as preflight, \
                    patch.object(ab, "freeze", return_value=manifest) as freeze, \
                    patch.object(ab, "launch_phase", return_value={"arms": {}}) as launch, \
                    patch.object(ab, "smoke_passes") as smoke_passes:
                self.assertEqual(ab.run(root, batch, checkpoint, "test.service", phases=phases), 0)
            preflight.assert_called_once_with(root, batch, checkpoint, "test.service", phases=phases)
            launch.assert_called_once_with(root, batch, "formal", manifest, "test.service")
            freeze.assert_called_once_with(root, batch, checkpoint, cpus=[0, 1, 2], phases=phases)
            smoke_passes.assert_not_called()
            self.assertEqual(ab.load_json(batch/"status.json")["status"], "complete")
            self.assertFalse((root/"ALLOW_COLLECTION").exists())

    def test_arm_budget_and_reply_contract(self):
        for arm, (mode, policy) in agent.EXPERIMENT_ARMS.items():
            settings = agent.experiment_search(arm)
            self.assertEqual((settings["search_mode"], settings["search_policy"]), (mode, policy))
            self.assertEqual((settings["timeout_ms"], settings["max_expansions"]), (5000, 1000000))
            self.assertFalse(settings["reuse_path"])
            reply = dict(supported=True, metrics={**settings, "requested_timeout_ms": 5000,
                                                 "requested_expansions": 1000000, "cache_hit": False})
            if mode == "turn":
                self.assertEqual(settings["lane_memory_soft_limit_bytes"], 896 * 2**20)
                reply["metrics"]["memory_limit_hit"] = False
                invalid = dict(reply, metrics={**reply["metrics"], "memory_limit_hit": 0})
                with self.assertRaisesRegex(ValueError, "memory guard mismatch"):
                    agent.check_experiment_reply(invalid, settings)
            else:
                self.assertNotIn("lane_memory_soft_limit_bytes", settings)
            agent.check_experiment_reply(reply, settings)
            for change in ({"search_mode": "wrong"}, {"cache_hit": True},
                           {"requested_timeout_ms": 250}, {"segment_length": 2}):
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    agent.check_experiment_reply(dict(reply, metrics={**reply["metrics"], **change}), settings)
            with self.assertRaisesRegex(ValueError, "mismatch"):
                agent.check_experiment_reply(dict(reply, continuations=[{}]), settings)

    def test_unknown_boss_outcome_is_not_a_defeat(self):
        self.assertEqual(ab.outcome_bounds(["pass", "unknown", "fail", "unknown"]), [.25, .75])
        groups = []
        for i, case in enumerate(ab.schedule("smoke")):
            arms = {}
            for arm in ab.ARMS:
                unknown = arm == "mcts" and i == 0
                arms[arm] = dict(boss="unknown" if unknown else "pass" if arm == "mcts" else "fail",
                                 win=None if unknown else False, terminal_floor=None if unknown else 30,
                                 heart=False, boundary_choices=0, search_calls=1, value_decisions=1,
                                 memory_limit_hits=int(arm == "legacy-deep"), expanded_nodes=100,
                                 status="aborted" if unknown else "complete",
                                 result={"resources": {"elapsed_seconds": 60}, "error": "test"})
            groups.append(dict(case, start_matched=True, arms=arms))
        summary = ab.summarize(groups, dict.fromkeys(ab.ARMS, [100, 5200]))
        self.assertEqual(summary["arms"]["mcts"]["boss_rate_bounds"], [.75, 1.0])
        self.assertEqual(summary["arms"]["mcts"]["search_over_5s"], 1)
        self.assertEqual(summary["arms"]["legacy-deep"]["memory_limit_hits"], 4)
        self.assertEqual(summary["arms"]["legacy-deep"]["expanded_nodes"], 400)
        pair = summary["boss_deltas"]["mcts minus legacy-deep"]
        self.assertEqual(pair["pairs"], 3)
        self.assertEqual(pair["full_cohort_delta_bounds"], [.75, 1.0])
        self.assertEqual(pair["conclusion"], "not_resolved")
        resources = {arm: {"cgroup_memory_events": {"oom": 0, "oom_kill": 0},
                           "cgroup_memory_peak_bytes": 960 * 2**20} for arm in ab.ARMS}
        report = dict(summary, groups=groups, resources=resources)
        self.assertTrue(ab.smoke_passes(report))
        changed = copy.deepcopy(report)
        changed["resources"]["legacy-deep"]["cgroup_memory_peak_bytes"] += 1
        self.assertFalse(ab.smoke_passes(changed))
        changed = copy.deepcopy(report)
        changed["groups"][0]["arms"]["legacy-deep"]["win"] = None
        self.assertFalse(ab.smoke_passes(changed))
        for reason in ("TimeoutExpired(...)", "worker_exit:9", "Unverified action effect"):
            changed = copy.deepcopy(report)
            changed["arms"]["mcts"]["abort_reasons"] = {reason: 1}
            self.assertFalse(ab.smoke_passes(changed))
        resources["mcts"]["cgroup_memory_events"]["oom"] = 1
        self.assertFalse(ab.smoke_passes(report))
