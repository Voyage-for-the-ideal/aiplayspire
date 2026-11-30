import json
from pathlib import Path
import os
import sys
import tempfile
import unittest

from battle_engine.state import load
from battle_engine.worker import Worker
from sts_ai_framework.headless.agent import read_combat_search
from sts_ai_framework.headless.combat_search_config import configured_search_options, verify_configured_limit

ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(os.environ.get("BATTLE_ENGINE_WORKER", ROOT / "bin" /
                             ("battle-engine-worker.exe" if os.name == "nt" else "battle-engine-worker")))


class UnlimitedSearchTest(unittest.TestCase):
    def test_pinned_server_policy(self):
        config = ROOT.parent / "deploy/headless/combat-search.local-deep.json"
        self.assertEqual(read_combat_search(config), dict(search_policy="legacy", search_profile="DEEP",
                                                         max_expansions=15000, timeout_ms=0))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "combat-search.json"
            path.write_text(json.dumps(dict(read_combat_search(config), search_policy="layered-v1")))
            with self.assertRaises(ValueError): read_combat_search(path)

    def test_production_layered_preset_passes_frozen_search_options(self):
        config = ROOT.parent / "deploy/headless/combat-search.layered-v1.json"
        settings = read_combat_search(config)
        self.assertEqual((settings["search_policy"], settings["search_profile"],
                          settings["max_expansions"], settings["timeout_ms"]),
                         ("layered-v1", "DEEP", 1_000_000, 5000))
        limit = 896 * 2**20
        options = configured_search_options(settings)
        self.assertEqual(options, dict(reuse_path=False, lane_memory_soft_limit_bytes=limit, operation="search"))
        with self.assertRaisesRegex(ValueError, "memory guard"):
            verify_configured_limit({"metrics": {}}, options)
        verify_configured_limit(dict(metrics=dict(lane_memory_soft_limit_bytes=limit, memory_limit_hit=False)), options)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "combat-search.json"
            for changes in ({"timeout_ms": 0}, {"reuse_path": 0}, {"lane_memory_soft_limit_bytes": False}):
                path.write_text(json.dumps({**settings, **changes}))
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    read_combat_search(path)

    @unittest.skipUnless(WORKER.exists(), "Build the native worker")
    def test_worker_uses_expansion_budget_without_clock(self):
        snapshot = load(ROOT / "tests/fixtures/ironclad.json")
        w = Worker(WORKER)
        self.addCleanup(w.close)
        base = dict(snapshot=snapshot, search_profile="DEEP", search_policy="legacy", timeout_ms=0, max_expansions=30)
        r = w.execute(base, 0)
        self.assertTrue(r["supported"], r)
        self.assertEqual(r["metrics"]["requested_timeout_ms"], 0)
        self.assertEqual(r["metrics"]["requested_expansions"], 30)
        self.assertLessEqual(r["metrics"]["expanded_nodes"], 30)
        self.assertNotEqual(r["metrics"]["search_stop_reason"], "TIMEOUT")
        self.assertFalse(w.execute(dict(base, search_policy="layered-v1"), 2000)["supported"])

    @unittest.skipUnless(WORKER.exists(), "Build the native worker")
    def test_supervisor_can_cancel_an_unlimited_request(self):
        def closed():
            raise ValueError("Collection stop requested")
        w = Worker(WORKER)
        self.addCleanup(w.close)
        with self.assertRaisesRegex(ValueError, "Collection stop requested"):
            w.execute({}, 0, check_cancel=closed)
        self.assertIsNone(w.process)

    @unittest.skipUnless(sys.platform == "linux" and WORKER.exists()
                         and Path("/sys/fs/cgroup/cgroup.controllers").is_file(),
                         "Requires a Linux cgroup v2 worker")
    def test_opt_in_guard_stops_before_first_expansion_and_worker_keeps_serving(self):
        worker = Worker(WORKER)
        self.addCleanup(worker.close)
        snapshot = load(ROOT / "tests/fixtures/ironclad.json")
        request = dict(snapshot=snapshot, operation="search", search_profile="DEEP", max_expansions=30,
                       timeout_ms=5000, lane_memory_soft_limit_bytes=1)
        for policy in ("legacy", "layered-v1"):
            with self.subTest(policy=policy):
                stopped = worker.execute(dict(request, search_policy=policy), 5000)
                self.assertTrue(stopped["supported"], stopped)
                metrics = stopped["metrics"]
                self.assertTrue(metrics["memory_limit_hit"])
                self.assertEqual(metrics["search_stop_reason"], "MEMORY_LIMIT")
                self.assertEqual(metrics["expanded_nodes"], 0)
                self.assertEqual(len(stopped["commands"]), 1)
                later = worker.execute(dict(request, search_policy=policy, lane_memory_soft_limit_bytes=2**50), 5000)
                self.assertTrue(later["supported"], later)
                self.assertIs(later["metrics"]["memory_limit_hit"], False)
                self.assertGreater(later["metrics"]["expanded_nodes"], 0)
                self.assertEqual(metrics["worker_generation"], later["metrics"]["worker_generation"])
        self.assertFalse(worker.execute(dict(request, search_mode="mcts"), 5000)["supported"])
