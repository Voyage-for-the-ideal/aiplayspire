"""Paired, held-out A15 evaluation of a frozen parent and an eligible value head."""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import uuid

from selectcard.src.a15_data import PARENT_SHA, SCHEMA, evaluation_schedule, read_json
from . import agent
from .a15_collect import available, forbid_other_batches
from .batch import lane_lock
from .flow import terminal_facts
from .live_confirmation import SeededMatcher
from .replay import verify_replay
from .value_ab import SEARCH, boss_room, boss_win, check_idle, frozen_inputs, scoped_permits, sha, summarize

ARMS = ("legacy", "finetuned")
MODULE = "sts_ai_framework.headless.a15_eval"


def promotion(pairs):
    report = summarize(pairs, candidate=ARMS[1])
    known = Counter(p["role"] for p in pairs if all(r["boss"] != "unknown" for r in p["arms"].values()))
    boss, floor = report["act2_boss"]["ci95"], report["terminal_floor"]["ci95"]
    counts = report["arms"]
    abort_delta = (counts[ARMS[1]]["aborted"] - counts[ARMS[0]]["aborted"]) / len(pairs)
    conditions = dict(known_pairs=sum(known.values()) >= 120 and all(known[r] >= 25 for r in agent.ROLES),
                      boss_ci=boss is not None and boss[0] > 0,
                      floor_ci=floor is not None and floor[0] >= -1,
                      aborted=abort_delta <= .05)
    return {**report, "known_pairs_by_role": {r: known[r] for r in agent.ROLES},
            "abort_delta": abort_delta, "conditions": conditions,
            "promotion_recommended": all(conditions.values())}


def validate_checkpoint_inputs(root, collection, inputs):
    ai = collection / "dataset/dataset_manifest.json"
    ai_manifest = read_json(ai)
    offline = read_json(inputs / "offline-report.json")
    selected = offline.get("selected")
    if (ai_manifest["schema"] != SCHEMA or ai_manifest["source_schema"] != "headless-a15-v1"
            or not ai_manifest["coverage"]["passed"] or not selected or not selected["offline_gate_passed"]
            or offline["schema"] != SCHEMA or offline["parent_sha256"] != PARENT_SHA
            or offline["datasets"]["ai"] != sha(ai)):
        raise ValueError("A15 candidate is missing eligible offline and collection evidence")
    candidate = (inputs / selected["file"]).resolve(strict=True)
    if not candidate.is_relative_to(inputs) or candidate.parent != inputs or sha(candidate) != selected["checkpoint_sha256"]:
        raise ValueError("A15 candidate does not match the offline report")
    from selectcard.src.checkpointing import load_checkpoint
    import torch

    baseline = root / "value-format12.pth"
    if sha(baseline) != PARENT_SHA:
        raise ValueError("Parent checkpoint differs from the frozen A15 parent")
    a, _, _ = load_checkpoint(baseline)
    b, _, _ = load_checkpoint(candidate)
    for key in ("model_config", "vocabulary", "global_feature_encoder", "default_heart_bonus_floors"):
        if a[key] != b[key]:
            raise ValueError(f"Candidate changed inference contract: {key}")
    if (a["model_state_dict"].keys() != b["model_state_dict"].keys()
            or any(not torch.equal(value, b["model_state_dict"][k]) for k, value in a["model_state_dict"].items()
                   if not k.startswith("value_head."))):
        raise ValueError("Candidate changed frozen tensors")
    training = b["metadata"]["finetune"]
    if (training["schema"], training["parent_sha256"], training["datasets"], training["epoch"]) != (
            SCHEMA, PARENT_SHA, offline["datasets"], selected["epoch"]):
        raise ValueError("Candidate training provenance differs")
    return {arm: {"path": str(path), "sha256": sha(path)}
            for arm, path in zip(ARMS, (baseline, candidate))}


def audit_attempt(arm_root, arm, result, case, checkpoint, worker):
    row = dict(status=result["status"], boss="unknown", entered_boss=False, terminal_floor=None,
               last_floor=None, attempt=result)
    if not result.get("path"):
        if result["status"] != "aborted":
            raise ValueError("Completed A15 evaluation has no trajectory")
        return row, None, None
    path = Path(result["path"]).resolve(strict=True)
    if not path.is_relative_to(arm_root / "episodes") or sha(path) != result["sha256"]:
        raise ValueError("A15 paired evaluation archive identity differs")
    replay = verify_replay(path, worker, require_complete=False)
    if (replay["episode_sha256"], replay["status"], replay["final_chain"]) != (
            result["sha256"], result["status"], result["final_chain"]):
        raise ValueError("A15 replay does not match result")
    start = prev = action = None
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        h = json.loads(next(stream))["record"]
        p = h["policy"]
        if (h["role"], h["seed"], p["ascension"], p["value_rule"], p["combat_search_settings"],
                p["model_sha256"], p["attempt_id"]) != (case["role"], case["seed"], 15, "legacy",
                SEARCH, checkpoint["sha256"], result["attempt_id"]):
            raise ValueError(f"A15 {arm} episode header differs from frozen pair")
        for line in stream:
            e = json.loads(line)["record"]
            if e["type"] == "transition":
                action = e
            elif e["type"] == "observation":
                raw = e["state"]
                if start is None:
                    if raw["floor"] != 0:
                        raise ValueError("Paired A15 trial did not start on floor 0")
                    start = raw
                row["entered_boss"] |= boss_room(raw)
                if action is not None and boss_win(prev, raw, action["effect"]):
                    row["boss"] = "pass"
                prev, action = raw, None
            elif e["type"] == "footer":
                row["last_floor"] = e["last_floor"]
                if e["terminal"] is not None:
                    row["terminal_floor"] = e["terminal"]["native_floor"]
    if prev is not None and row["boss"] == "unknown":
        terminal = terminal_facts(prev) if prev["phase"] == "GAME_OVER" else None
        if terminal and terminal["outcome"] == "defeat" and prev["act"] <= 2:
            row["boss"] = "fail"
        elif prev["act"] >= 3:
            raise ValueError("Act III lacks A15 Boss victory evidence")
    row["replay"] = replay
    return row, start, {k: v for k, v in p.items() if k not in ("model_sha256", "attempt_id")}


def run_lane(root, out, lane):
    os.sched_setaffinity(0, {lane})
    signal.signal(signal.SIGINT, agent.request_stop)
    signal.signal(signal.SIGTERM, agent.request_stop)
    m = read_json(out / "manifest.json")
    if m["cases"] != evaluation_schedule():
        raise ValueError("A15 held-out schedule changed")
    destination = out / f"lane{lane}"
    collectors = {}
    for arm in ARMS:
        arm_root = destination / arm
        arm_root.mkdir()
        cp = m["checkpoints"][arm]
        if sha(cp["path"]) != cp["sha256"]:
            raise ValueError("A15 evaluation checkpoint changed")
        collectors[arm] = agent.HeadlessCollector(root, str(root / "tools/start-session.sh"),
            str(root / "native-bin/battle-engine-worker"), cp["path"], ascension=15,
            value_rule="legacy", output_root=arm_root)
    for case in (c for c in m["cases"] if c["lane"] == lane):
        for arm in case["order"]:
            available(root)
            result = collectors[arm].episode(case["role"], case["seed"])
            agent.save_json(destination / arm / f"{case['seed']}.json", result)


def evaluate(root, collection, inputs):
    check_idle(root)
    forbid_other_batches()
    available(root)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with lane_lock(root):
        check_idle(root)
        forbid_other_batches()
        cps = validate_checkpoint_inputs(root, collection, inputs)
        frozen = frozen_inputs(root, PARENT_SHA)
        capture = read_json(collection / "manifest.json")
        captured = capture["files"]
        if (capture["schema"], capture["ascension"], capture["model_sha256"], capture["search"]) != (
                SCHEMA, 15, PARENT_SHA, SEARCH) or any(frozen.get(k) != v for k, v in captured.items()):
            raise ValueError("Evaluation changes the frozen A15 collection runtime")
        out = root / "reports/a15-evaluation" / uuid.uuid4().hex
        out.mkdir(parents=True)
        cases = evaluation_schedule()
        agent.save_json(out / "manifest.json", dict(schema=SCHEMA, ascension=15, cases=cases,
            evaluation_only=True, files=frozen, checkpoints=cps, search=SEARCH, value_rule="legacy",
            offline_sha256=sha(inputs / "offline-report.json")))
        print(f"A15 evaluation: {out}", flush=True)
        children = []
        with scoped_permits(root, out.name):
            try:
                for lane in (0, 1):
                    lane_dir = out / f"lane{lane}"
                    lane_dir.mkdir()
                    with (lane_dir / "runner.log").open("x") as log:
                        children.append(subprocess.Popen([sys.executable, "-u", "-m", MODULE, "--root",
                            str(root), "--out", str(out), "--lane", str(lane)], stdout=log, stderr=subprocess.STDOUT))
                for child in children:
                    if child.wait() != 0:
                        raise RuntimeError("A15 evaluation lane stopped")
            finally:
                for child in children:
                    if child.poll() is None:
                        child.terminate()
                    child.wait()
        pairs, shared = [], None
        native = root / "native-bin/battle-engine-worker"
        for c in cases:
            rows, starts = {}, {}
            for arm in ARMS:
                path = out / f"lane{c['lane']}" / arm
                result = read_json(path / f"{c['seed']}.json")
                rows[arm], starts[arm], policy = audit_attempt(path, arm, result, c, cps[arm], native)
                if policy is not None:
                    if shared is not None and shared != policy:
                        raise ValueError("A15 paired arms differed in more than the checkpoint")
                    shared = policy
            if all(v is not None for v in starts.values()):
                matcher = SeededMatcher()
                a, b = (starts[arm] for arm in ARMS)
                matcher.match(a, b)
                for key in ("observedKeys", "act_boss", "dialogOptions", "dialogOptionEnabled"):
                    matcher.compare(a.get(key), b.get(key), key)
            pairs.append({**c, "arms": rows, "start_matched": all(v is not None for v in starts.values())})
        if (frozen_inputs(root, PARENT_SHA) != frozen
                or any(sha(p["path"]) != p["sha256"] for p in cps.values())):
            raise ValueError("A15 evaluation inputs drifted")
        summary = promotion(pairs)
        agent.save_json(out / "comparison.json", {**summary, "pairs": pairs, "shared_policy": shared})
        print(json.dumps(summary), flush=True)
    return summary


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--collection", type=Path)
    p.add_argument("--inputs", type=Path)
    p.add_argument("--out", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--lane", type=int, choices=(0, 1), help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    root = a.root.resolve(strict=True)
    if a.lane is not None:
        run_lane(root, a.out, a.lane)
        return
    if a.collection is None or a.inputs is None:
        p.error("--collection and --inputs are required")
    collection, inputs = a.collection.resolve(strict=True), a.inputs.resolve(strict=True)
    if not collection.is_relative_to(root / "reports/a15-value-head") or not inputs.is_relative_to(root / "reports"):
        raise ValueError("A15 evaluation requires isolated result directories")
    evaluate(root, collection, inputs)


if __name__ == "__main__":
    main()
