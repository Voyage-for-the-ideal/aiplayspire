"""Collect and admit a frozen three-lane A15 cohort; no production changes."""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import uuid

from selectcard.src.a15_data import PARENT_SHA, SCHEMA, export_ai, read_json, schedule, seed_key, select_rows
from ..llm_agent_parts.value_payload import value_state_payload
from . import agent
from .batch import lane_lock
from .interaction import IroncladInteractionBridge
from .layout import runtime_files
from .replay import verify_replay
from .state import HeadlessStateMapper
from .value_ab import PERMITS, SEARCH, boss_room, boss_win, check_idle, frozen_inputs, scoped_permits, sha

MODULE = "sts_ai_framework.headless.a15_collect"
UNIT = "aiplayspire-a15-data"
COMBAT_ROOMS = {"MonsterRoom", "MonsterRoomElite"}


def attempt_id(case):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{SCHEMA}:{case['seed']}").hex


def plan_identity(root):
    native = root / "native-bin/battle-engine-worker"
    bound = {p.relative_to(root).as_posix(): sha(p) for p in runtime_files(root, native)}
    bound["combat-search.json"] = sha(root / "combat-search.json")
    return dict(schema=SCHEMA, ascension=15, model_sha256=PARENT_SHA, search=SEARCH, cases=schedule(),
                files=frozen_inputs(root, PARENT_SHA), episode_runtime=bound,
                profile_sha256=sha(root / "profile-baseline-manifest.json"), cpus=[0, 1, 2])


def validate_manifest(root, batch):
    manifest = read_json(batch / "manifest.json")
    if manifest != plan_identity(root):
        raise ValueError("Frozen A15 collection manifest changed")
    return manifest


def available(root, *, beginning=False):
    minimum = 10 if beginning else 4
    if shutil.disk_usage(root).free < minimum * 2**30:
        raise RuntimeError(f"A15 collector paused: free disk below {minimum} GiB")


def forbid_other_batches():
    units = subprocess.check_output(["systemctl", "list-units", "--type=service",
        "--state=active,activating,deactivating", "--plain", "--no-legend", "--no-pager"], text=True)
    if any(line.strip().startswith("aiplayspire-value-ab-") for line in units.splitlines()):
        raise RuntimeError("An A/B batch is active")


def recover_attempt(lane, case):
    """A started seed is consumed even if the process died before sealing it."""
    uid = attempt_id(case)
    marker = lane / "reports" / f"attempt-{uid}.json"
    if not marker.is_file():
        return None
    record = read_json(marker)
    if (record["attempt_id"], record["role"], record["seed"]) != (uid, case["role"], case["seed"]):
        raise ValueError("Attempt marker does not match its frozen seed")
    if record["status"] == "running":
        return dict(attempt_id=uid, role=case["role"], seed=case["seed"], status="aborted", censored=True,
                    terminal=None, last_floor=None, error="interrupted_before_seal")
    result = record["result"]
    if (result.get("attempt_id"), result.get("role"), result.get("seed"), result.get("status")) != (
            uid, case["role"], case["seed"], record["status"]):
        raise ValueError("Attempt result does not match its marker")
    return result


def authorized(root, batch):
    agent.check_permits(root)
    if any((root / p).read_text(encoding="utf-8") != batch.name for p in PERMITS):
        raise ValueError("A15 permit belongs to another batch")


def collect_lane(root, batch, lane_number, phase):
    os.sched_setaffinity(0, {lane_number})
    signal.signal(signal.SIGTERM, agent.request_stop)
    signal.signal(signal.SIGINT, agent.request_stop)
    m = validate_manifest(root, batch)
    target = batch / f"lane{lane_number}"
    authorized(root, batch)
    collector = agent.HeadlessCollector(root, str(root / "tools/start-session.sh"),
        str(root / "native-bin/battle-engine-worker"), root / "value-format12.pth",
        ascension=15, max_actions=3000, value_rule="legacy", output_root=target)
    for case in m["cases"]:
        if case["lane"] != lane_number or case["pilot"] != (phase == "pilot"):
            continue
        authorized(root, batch)
        available(root)
        ledger = target / f"{case['seed']}.json"
        previous = recover_attempt(target, case)
        if ledger.exists():
            if previous is None or previous != read_json(ledger):
                raise ValueError("A15 ledger disagrees with attempt marker")
            continue
        if previous is None:
            previous = collector.episode(case["role"], case["seed"], attempt_id=attempt_id(case))
        agent.save_json(ledger, previous)


def label_outcome(footer, reached, boss_passed, died_in_boss):
    terminal = footer.get("terminal")
    known = footer["status"] == "complete" and terminal is not None
    if footer["status"] not in ("complete", "aborted") or (footer["status"] == "complete") != known:
        raise ValueError("Invalid A15 outcome")
    heart = bool(known and terminal["heart"])
    # Format 12 uses the observed floor as the lower bound in censored rows.
    progress = (57 if heart else terminal["native_floor"]) if known else reached
    if known:
        label = ("complete_pass" if boss_passed else "boss_defeat" if died_in_boss else "earlier_defeat")
    else:
        label = "aborted_after_boss" if boss_passed else "aborted"
    return (dict(terminal_known=known, terminal_floor=progress, heart_victory=heart if known else None),
            label, progress >= 34, known and died_in_boss and not boss_passed)


def reward_choice(spec):
    evidence = json.loads(spec.evidence_json)
    kind = evidence["kind"]
    if kind == "take_card":
        card = evidence["card"]
        return {"action": "pick_card", "target": card["id"] + (
                "+" + str(card["upgrades"]) if card["upgrades"] else "")}
    if kind in ("skip_card", "bowl"):
        return {"action": "skip" if kind == "skip_card" else "singing_bowl"}
    return None


def reward_candidate(before, record, bridge, run):
    raw = before["state"]
    if (raw["phase"] != "CARD_PICK" or raw["room"] not in COMBAT_ROOMS
            or raw["roomPhase"] != "COMPLETE" or record["effect"] != "APPLIED"):
        return None
    frame = bridge.observe(raw, run_id=run, sequence=before["sequence"])
    matches = [s for s in frame.actions if s.native_method == record["native_method"]
               and list(s.native_args) == record["native_args"]]
    if len(matches) != 1:
        raise ValueError("Reward action lost its unique source candidate")
    return reward_choice(matches[0])


def read_episode(path, case, manifest, result, worker):
    from selectcard.src.inference import STSInferenceEngine
    from selectcard.src.live_contract import value_fingerprint
    from selectcard.src.live_value_data import value_row

    try:
        with gzip.open(path, "rt", encoding="utf-8") as source:
            header = json.loads(next(source))["record"]
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        return dict(case=case, outcome="quarantined", rows=[], exclusions={"unreadable_archive": str(exc)})
    policy = header["policy"]
    expected = dict(ascension=15, combat_search_settings=SEARCH, value_rule="legacy", combat="native-deep",
                    noncombat="format12-value+existing-router", segment_length=1, dedup_mode="default",
                    tactical_ordering=True, model_sha256=PARENT_SHA, runtime_sha256=manifest["episode_runtime"],
                    profile_manifest_sha256=manifest["profile_sha256"], attempt_id=attempt_id(case))
    if (header["seed"], header["role"], policy) != (case["seed"], case["role"], expected):
        raise RuntimeError("A15 episode identity differs from frozen collection")
    try:
        proof = verify_replay(path, worker, require_complete=False)
        if (proof["episode_sha256"], proof["final_chain"], proof["status"], proof["native_sha256"]) != (
                result["sha256"], result["final_chain"], result["status"],
                manifest["episode_runtime"]["native-bin/battle-engine-worker"]):
            raise ValueError("Independent replay does not match the A15 ledger")
    except (ValueError, RuntimeError, OSError) as exc:
        return dict(case=case, outcome="quarantined", rows=[], exclusions={"independent_replay": str(exc)})
    game = HeadlessStateMapper()
    bridge = IroncladInteractionBridge(characters=agent.ROLES)
    engine = STSInferenceEngine.__new__(STSInferenceEngine)  # Hypothetical choice only; no model evaluation.
    run = header["episode_id"]
    collected, exclusions = [], Counter()
    before = prior = transition = footer = None
    passed = died = False
    with gzip.open(path, "rt", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)["record"]
            if row["type"] == "transition":
                transition = row
            elif row["type"] == "footer":
                footer = row
            elif row["type"] == "observation":
                raw = row["state"]
                mapped = game.map_state(raw, run_id=run, sequence=row["sequence"])
                if before is None and (raw["floor"], raw["ascension"]) != (0, 15):
                    raise RuntimeError("A15 episode did not start on the expected floor and ascension")
                if transition is not None:
                    passed |= boss_win(before["state"], raw, transition["effect"])
                    died |= boss_room(before["state"]) and raw["phase"] == "GAME_OVER"
                    choice = reward_candidate(before, transition, bridge, run)
                    if choice is not None:
                        actual = value_state_payload(mapped)
                        predicted = engine._apply_choice(value_state_payload(prior), choice)
                        if value_fingerprint(actual) == value_fingerprint(predicted):
                            collected.append((str(row["sequence"]), actual))
                        else:
                            exclusions["candidate_after_state_mismatch"] += 1
                    transition = None
                before, prior = row, mapped
    if sha(path) != proof["episode_sha256"]:
        raise RuntimeError("Episode changed during export")
    if before is None:
        return dict(case=case, outcome="aborted", rows=[], reach34=False, boss_defeat=False,
                    terminal_known=False, episode_sha256=proof["episode_sha256"], proof=proof)
    outcome, label, reach34, boss_defeat = label_outcome(footer, before["state"]["floor"], passed, died)
    start = dict(character=case["role"], ascension=15, run_id=run, seed_group=seed_key(case["seed"]))
    rows = []
    for ident, state in collected:
        try:
            sample = value_row(start, {"decision_id": ident, "intent_id": ident}, outcome, state)
        except ValueError as exc:
            if str(exc) != "item_cap_exceeded":
                raise
            exclusions[str(exc)] += 1
            continue
        rows.append({**sample, "split": case["split"]})
    return dict(case=case, outcome=label, rows=select_rows(rows, case["split"], case["seed"]),
                reach34=reach34, boss_defeat=boss_defeat, terminal_known=outcome["terminal_known"],
                episode_sha256=proof["episode_sha256"], proof=proof, exclusions=dict(exclusions))


def audit_case(root, batch, case, manifest):
    lane = batch / f"lane{case['lane']}"
    result = read_json(lane / f"{case['seed']}.json")
    if result != recover_attempt(lane, case):
        raise RuntimeError("Result changed since it was sealed")
    path = result.get("path")
    if not path:
        if result["status"] != "aborted":
            raise RuntimeError("Only aborted attempts may lack a trajectory")
        return dict(case=case, outcome="aborted", rows=[], reach34=False, boss_defeat=False,
                    terminal_known=False, exclusions={"no_sealed_trajectory": 1})
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(lane / "episodes") or sha(path) != result["sha256"]:
        raise RuntimeError("A15 archive path or digest differs")
    return read_episode(path, case, manifest, result, root / "native-bin/battle-engine-worker")


def pilot_passes(audits):
    return (len(audits) == 60 and sum(bool(a["rows"]) for a in audits) >= 42 and
            {(a["case"]["lane"], a["case"]["role"]) for a in audits if a["rows"]} ==
            {(i, role) for i in range(3) for role in agent.ROLES})


def launch_phase(root, batch, phase):
    units = [f"{UNIT}-{batch.name}-l{i}-{phase}" for i in range(3)]
    children = []
    try:
        for i, unit in enumerate(units):
            command = [sys.executable, "-u", "-m", MODULE, "--root", str(root),
                       "--batch", batch.name, "--lane", str(i), "--phase", phase]
            args = ["sudo", "-n", "systemd-run", "--quiet", "--wait", "--collect", "--pipe",
                    f"--unit={unit}", "--uid=ubuntu", "--gid=ubuntu", f"--working-directory={root/'saves'}",
                    f"--property=AllowedCPUs={i}", "--property=CPUQuota=100%", "--property=MemoryMax=1G",
                    "--property=MemorySwapMax=0", f"--property=BindsTo={UNIT}.service",
                    f"--property=After={UNIT}.service"]
            for key in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "OMP_NUM_THREADS",
                        "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
                args.append(f"--setenv={key}={os.environ[key]}")
            with (batch / f"lane{i}" / f"{phase}-{uuid.uuid4().hex[:8]}.log").open("x") as log:
                children.append(subprocess.Popen([*args, *command], stdout=log, stderr=subprocess.STDOUT))
        for child in children:
            if child.wait() != 0:
                raise RuntimeError(f"A15 {phase} lane stopped; inspect archived lane logs")
    finally:
        for unit, child in zip(units, children):
            if child.poll() is None:
                subprocess.run(["sudo", "-n", "systemctl", "stop", unit], check=False)
                child.wait()


def collect(root, batch, *, resume):
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    check_idle(root)
    forbid_other_batches()
    available(root, beginning=not resume)
    with lane_lock(root):
        check_idle(root)
        forbid_other_batches()
        subprocess.run([sys.executable, str(root / "repo/deploy/headless/release_worker.py"), "verify",
                        str(root / "native-bin/battle-engine-worker")], check=True)
        subprocess.run([sys.executable, str(root / "tools/check-profile.py"), str(root)], check=True)
        if not {0, 1, 2}.issubset(os.sched_getaffinity(0)):
            raise RuntimeError("A15 requires CPU IDs 0, 1 and 2")
        if resume:
            manifest = validate_manifest(root, batch)
        else:
            if any(batch.parent.glob("*/manifest.json")):
                raise RuntimeError("Use --resume for the existing fixed A15 schedule")
            manifest = plan_identity(root)
            batch.mkdir(parents=True)
            agent.save_json(batch / "manifest.json", manifest)
            for i in range(3):
                (batch / f"lane{i}").mkdir()
            (batch / "audits").mkdir()
        if (batch / "dataset").exists():
            raise FileExistsError("A15 dataset already exported")
        with scoped_permits(root, batch.name):
            launch_phase(root, batch, "pilot")
            audits = []
            for case in (c for c in manifest["cases"] if c["pilot"]):
                result = audit_case(root, batch, case, manifest)
                agent.save_json(batch / "audits" / f"{case['seed']}.json", result)
                audits.append(result)
            passed = pilot_passes(audits)
            agent.save_json(batch / "pilot.json", {"passed": passed, "usable": sum(bool(a["rows"]) for a in audits)})
            if not passed:
                raise RuntimeError("First 60 A15 attempts did not pass the data admission gate")
            validate_manifest(root, batch)
            launch_phase(root, batch, "formal")
        validate_manifest(root, batch)
        for case in (c for c in manifest["cases"] if not c["pilot"]):
            result = audit_case(root, batch, case, manifest)
            agent.save_json(batch / "audits" / f"{case['seed']}.json", result)
            audits.append(result)
        m = export_ai(batch, batch / "dataset", audits)
        print(json.dumps(m["coverage"], ensure_ascii=False), flush=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--lane", type=int, choices=range(3))
    p.add_argument("--phase", choices=("pilot", "formal"))
    a = p.parse_args(argv)
    if not a.batch.isalnum() or not 6 <= len(a.batch) <= 24:
        p.error("Expected an alphanumeric A15 batch ID")
    root = a.root.resolve(strict=True)
    batch = root / "reports/a15-value-head" / a.batch
    if batch.resolve() != batch:
        raise ValueError("A15 output path is redirected")
    if a.lane is not None:
        if a.phase is None:
            p.error("--phase is required for a lane")
        collect_lane(root, batch, a.lane, a.phase)
    else:
        collect(root, batch, resume=a.resume)


if __name__ == "__main__":
    main()
