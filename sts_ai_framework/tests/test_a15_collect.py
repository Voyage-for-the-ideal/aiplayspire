from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from selectcard.src.a15_data import evaluation_schedule, schedule, seed_key, select_rows
from selectcard.src.data_contract import MASK_COLUMNS
from sts_ai_framework.headless.agent import save_json
from sts_ai_framework.headless import a15_collect as a15


class A15CollectionTest(unittest.TestCase):
    def test_reward_source_filters_out_combat_picker_and_event_rewards(self):
        pick = SimpleNamespace(native_method="chooseRewardCard", native_args=(0,),
            evidence_json='{"kind":"take_card","card":{"id":"Bash","upgrades":1}}')
        bridge = SimpleNamespace(observe=lambda *a, **k: SimpleNamespace(actions=[pick]))
        raw = dict(phase="CARD_PICK", room="MonsterRoom", roomPhase="COMPLETE")
        before = dict(state=raw, sequence=12)
        rec = dict(effect="APPLIED", native_method="chooseRewardCard", native_args=[0])
        self.assertEqual(a15.reward_candidate(before, rec, bridge, "run"),
                         {"action": "pick_card", "target": "Bash+1"})
        for changes in ({"roomPhase": "COMBAT"}, {"room": "EventRoom"}, {"phase": "CARD_SELECT"}):
            self.assertIsNone(a15.reward_candidate({**before, "state": {**raw, **changes}}, rec, bridge, "run"))

    def test_schedule_quotas_and_separate_evaluation(self):
        s = schedule()
        self.assertEqual(len({c["seed"] for c in s}), 1200)
        self.assertEqual(set(Counter((c["lane"], c["role"]) for c in s).values()), {100})
        self.assertEqual(set(Counter((c["lane"], c["role"]) for c in s if c["split"] == "val").values()), {20})
        self.assertEqual(set(Counter((c["lane"], c["role"]) for c in s if c["pilot"]).values()), {5})
        e = evaluation_schedule()
        self.assertEqual(len(e), 160)
        self.assertFalse({c["seed"] for c in s} & {c["seed"] for c in e})
        self.assertEqual(set(Counter((c["lane"], c["role"], tuple(c["order"])) for c in e).values()), {10})

    def test_resume_consumes_interrupted_attempt_and_rejects_another_seed(self):
        c = schedule()[0]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d); (p / "reports").mkdir()
            uid = a15.attempt_id(c)
            marker = p / "reports" / f"attempt-{uid}.json"
            self.assertIsNone(a15.recover_attempt(p, c))
            contents = dict(attempt_id=uid, role=c["role"], seed=c["seed"], status="running")
            save_json(marker, contents)
            r = a15.recover_attempt(p, c)
            self.assertEqual(r["status"], "aborted")
            self.assertIsNone(r["terminal"])
            save_json(marker, {**contents, "seed": 100})
            with self.assertRaisesRegex(ValueError, "frozen seed"):
                a15.recover_attempt(p, c)

    def test_censored_prefix_confirms_progress_without_a_terminal_label(self):
        sample, label, reached, defeat = a15.label_outcome({"status": "aborted", "terminal": None},
                                                           34, True, False)
        self.assertEqual(sample, dict(terminal_known=False, terminal_floor=34, heart_victory=None))
        self.assertEqual(label, "aborted_after_boss")
        self.assertTrue(reached)
        self.assertFalse(defeat)

    def test_pilot_needs_42_and_every_lane_role(self):
        rows = [{"case": c, "rows": [1]} for c in schedule() if c["pilot"]]
        self.assertTrue(a15.pilot_passes(rows))
        for row in rows:
            if (row["case"]["lane"], row["case"]["role"]) == (0, "IRONCLAD"):
                row["rows"] = []
        self.assertFalse(a15.pilot_passes(rows))  # 55 is still insufficient when a cell is empty.

    def test_per_episode_limits_do_not_depend_on_outcome(self):
        rows = [dict(floor=f, decision_id=str(f), **{k: True for k in MASK_COLUMNS}) for f in range(1, 51)]
        sample = select_rows(rows, "train", 42)
        self.assertEqual(Counter(0 if r["floor"] < 17 else 1 if r["floor"] < 34 else 2 for r in sample),
                         {0: 4, 1: 6, 2: 2})
        self.assertEqual(select_rows(rows, "val", 42), rows)
        self.assertEqual(seed_key(str((1 << 64) - 1)), seed_key(-1))

    def test_modified_trajectory_is_rejected_before_replay(self):
        c = schedule()[0]
        with tempfile.TemporaryDirectory() as d:
            batch = Path(d)
            lane = batch / "lane0"
            (lane / "reports").mkdir(parents=True)
            (lane / "episodes").mkdir()
            raw = lane / "episodes/fake.jsonl.gz"
            raw.write_bytes(b"changed")
            result = dict(attempt_id=a15.attempt_id(c), status="complete", seed=c["seed"], role=c["role"],
                          path=str(raw), sha256="original")
            save_json(lane / f"{c['seed']}.json", result)
            save_json(lane / "reports" / f"attempt-{result['attempt_id']}.json", {**result, "result": result})
            with patch.object(a15, "read_episode") as replay:
                with self.assertRaisesRegex(RuntimeError, "path or digest"):
                    a15.audit_case(batch, batch, c, {})
                replay.assert_not_called()
