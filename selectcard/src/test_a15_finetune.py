from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import torch

from sts_ai_framework.llm_agent_parts.value_payload import value_state_payload
from . import a15_finetune as ft
from .a15_data import write_dataset, seed_key
from .checkpointing import load_checkpoint, save_checkpoint
from .live_contract import file_sha256
from .live_smoke import fixture_state, synthetic_pipeline
from .live_value_data import value_row


def row(role, split, seed, floor, terminal, *, known=True):
    state = value_state_payload(fixture_state(character=role, ascension_level=15, act=2, floor=floor))
    run = dict(character=role, ascension=15, run_id=f"run-{seed}", seed_group=seed_key(seed))
    r = value_row(run, dict(decision_id="pick", intent_id="pick"),
                  dict(terminal_known=known, terminal_floor=terminal, heart_victory=False if known else None), state)
    return {**r, "split": split}


class A15FinetuneTest(unittest.TestCase):
    def test_seed_membership_rejects_cross_source_and_cross_split(self):
        seed, case = next(iter(ft.AI_SEEDS.items()))
        self.assertEqual(ft.validate_membership(seed, case["role"], case["split"], True), seed)
        with self.assertRaisesRegex(ValueError, "overlaps"):
            ft.validate_membership(seed, case["role"], "train", False)
        with self.assertRaisesRegex(ValueError, "outside"):
            ft.validate_membership(seed, case["role"], "val" if case["split"] == "train" else "train", True)
        with self.assertRaisesRegex(ValueError, "overlaps"):
            ft.validate_membership(max(ft.RESERVED, key=int), case["role"], "val", False)

    def test_head_training_roundtrip_keeps_frozen_tensors(self):
        self._check_head_training_roundtrip(device="cpu")

    def test_cuda_request_does_not_fall_back(self):
        with patch.object(torch.cuda, "is_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "CUDA requested but unavailable"):
                ft.train_pilot(None, None, None, None, device="cuda")

    @unittest.skipUnless(torch.cuda.is_available(), "requires a CUDA GPU")
    def test_cuda_head_training_roundtrip_keeps_frozen_tensors(self):
        self._check_head_training_roundtrip(device="cuda")

    def _check_head_training_roundtrip(self, *, device):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            torch.set_num_threads(1)
            synthetic_pipeline(root / "fixture")
            ancestor, vocab, encoder = load_checkpoint(root / "fixture/synthetic-parent.pth")
            model = ft.STSValueNetwork(**ancestor["model_config"])
            model.load_state_dict(ancestor["model_state_dict"])
            ancestor["metadata"]["dataset"]["difficulty_weights"] = [0., 0., 0., 1., 1., 1.]
            parent = root / "parent.pth"
            save_checkpoint(parent, model, model.model_config, vocab, encoder, ancestor["metadata"])
            sha = file_sha256(parent)
            ai, human = [], []
            i = 0
            for role in ft.ROLES:
                for split in ("train", "val"):
                    seeds = [k for k,c in ft.AI_SEEDS.items() if (c["role"],c["split"]) == (role,split)][:2]
                    ai.extend([row(role, split, seeds[0], 20, 35, known=False),
                               row(role, split, seeds[1], 23, 32)])
                    i += 2
                    human.extend([row(role, split, i+201, 20, 38),
                                  row(role, split, i+202, 23, 29)])
            write_dataset(root / "ai", ai, "headless-a15-v1", {"parent_sha256": sha, "coverage": {"passed": True}})
            write_dataset(root / "human", human, "human-a15plus-v1", {"historical_coverage_passed": True})
            with patch.object(ft, "PARENT_SHA", sha):
                kwargs = {"device": "cuda"} if device == "cuda" else {}
                report = ft.train_pilot(root / "ai", root / "human", parent, root / "trials", **kwargs)
            self.assertEqual(torch.device(report["runtime"]["device"]).type, device)
            self.assertEqual(len(report["trials"]), 3)
            if device == "cuda":
                self.assertEqual(report["cuda_preflight"]["batch_size"], 64)
                self.assertFalse(report["runtime"]["tf32"])
                self.assertTrue(all(t["cuda_memory"]["peak_allocated_mib"] > 0 for t in report["trials"]))
            child, _, _ = load_checkpoint(root / "trials/epoch-1.pth")
            self.assertTrue(all(t.device.type == "cpu" for t in child["model_state_dict"].values()))
            ft.audit_frozen(child["model_state_dict"], ancestor["model_state_dict"])
            self.assertTrue(any(name.startswith("value_head.") and not torch.equal(
                value, ancestor["model_state_dict"][name]) for name, value in child["model_state_dict"].items()))
            self.assertEqual(file_sha256(parent), sha)
