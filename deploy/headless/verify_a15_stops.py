"""Recheck the stopped A15 comparison from captured boundaries or real Java prefixes."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shlex
import shutil
import tempfile

from battle_engine.worker import Worker
from sts_ai_framework.headless.agent import ROLES, require, save_json, verify_driver
from sts_ai_framework.headless.collection import iter_episode_records
from sts_ai_framework.headless.combat import (
    HeadlessCombatBridge, is_native_combat_selection, is_single_hand, verify_combat_effect,
)
from sts_ai_framework.headless.interaction import IroncladInteractionBridge, verify_effect
from sts_ai_framework.headless.live_confirmation import SeededMatcher, sha
from sts_ai_framework.headless.replay import command


def load(path):
    return json.loads(path.read_bytes())


class OutcomeMismatch(ValueError):
    def __init__(self, effect, **evidence):
        super().__init__("Unverified action effect: " + effect)
        self.evidence = evidence


def cases(campaign):
    rows = []
    for arm in "ABC":
        for path in sorted((campaign / arm).glob("lane*/reports/attempt-*.json")):
            row = load(path)
            if row["status"] != "aborted" or "Collection stop requested" in row["result"]["error"]:
                continue
            result = row["result"]
            diag = Path(result["diagnostic"]).resolve(strict=True)
            episode = Path(result["path"]).resolve(strict=True)
            if not (diag.is_relative_to(campaign) and episode.is_relative_to(campaign)):
                raise ValueError("Evidence outside stopped campaign")
            if sha(episode) != result["sha256"]:
                raise ValueError("Episode checksum differs")
            rows.append((arm, row, diag, episode))
    return rows


def recheck(case, worker_path, launcher=None):
    arm, row, path, episode = case
    diag = load(path)
    run = diag["episode_id"]
    combat, menu = HeadlessCombatBridge(), IroncladInteractionBridge(characters=ROLES)
    steps = []
    with closing(Worker(worker_path)) as native:
        def probe(snapshot):
            return native.execute({"operation": "fingerprint", "snapshot": snapshot}, 1000)

        def prepare(frame, action, args):
            state, seq = frame["state"], frame["sequence"]
            if state["phase"] == "PLAYER_TURN" or is_native_combat_selection(state):
                b = combat.observe(state, run_id=run, sequence=seq)
                request = {"snapshot": b.snapshot, "search_profile": "DEEP"}
                if action is None:
                    request.update(operation="search", max_expansions=200, timeout_ms=1000, reuse_path=False)
                else:
                    request.update(operation="predict", command=command(action, args), timeout_ms=1000)
                p = combat.prepare(b, require(native.execute(request, 1000)))
                if action is not None and (p.native_method, list(p.native_args)) != (action, args):
                    raise ValueError("Native action identity changed")
                return p, True, p.native_method, list(p.native_args)
            b = menu.observe(state, run_id=run, sequence=seq)
            matches = [a for a in b.actions if (a.native_method, list(a.native_args)) == (action, args)]
            if len(matches) != 1:
                raise ValueError("Menu action identity changed")
            return menu.prepare(b, matches[0].api_action), False, action, args

        def verify(before, after, setup):
            plan, use_native, method, args = setup
            verify_driver(before, after, method, args)
            state, seq = after["state"], after["sequence"]
            if use_native:
                a = combat.observe(state, run_id=run, sequence=seq)
                proof=probe(a.snapshot) if a.snapshot else {}
                effect = verify_combat_effect(plan, a, proof)
            else:
                a = menu.observe_outcome(state, run_id=run, sequence=seq, combat=combat, import_snapshot=probe)
                result=verify_effect(plan, a)
                proof={"menu":result.reason}
                effect = result.status
            if effect != "APPLIED":
                raise OutcomeMismatch(effect, method=method, args=args, before=before, after=after, proof=proof,
                                      prediction=json.loads(plan.prediction_json) if use_native else None)
            steps.append({"method": method, "args": args, "phase": state["phase"], "sequence": seq})
            return after

        action, args = diag.get("method"), diag.get("args")
        if action is None and diag.get("prediction"):
            recorded = json.loads(diag["prediction"]["commands"][0]["command"])
            if recorded["type"] != "CARD":
                raise ValueError("Expected a recorded, not-yet-issued card command")
            action, args = "playCard", [recorded["card_index"], recorded["monster_index"]]

        if launcher is None:
            setup = prepare(diag["before"], action, args)
            if diag.get("after"):
                verify(diag["before"], diag["after"], setup)
                return "captured_action_passed", steps
            return "pre_action_passed", steps

        with closing(Worker(launcher)) as java:
            def send(frame, method, args):
                return require(java.execute({"operation": "action", "expected_state_token": frame["state_token"],
                                             "method": method, "args": args}, 15000))

            boot = require(java.execute({"operation": "state"}, 15000))
            raw = diag["before"]["state"]
            frame = require(java.execute({"operation": "new_run", "expected_state_token": boot["state_token"],
                    "seed": row["seed"], "character": row["role"], "ascension": raw["ascension"]}, 15000))
            matcher = SeededMatcher()
            with closing(iter_episode_records(episode)) as records:
                for rec in records:
                    if rec["type"] == "observation":
                        if rec["sequence"] != frame["sequence"]:
                            raise ValueError("Prefix sequence changed")
                        matcher.match(rec["state"], frame["state"])
                    elif rec["type"] == "transition":
                        method, args0 = rec["native_method"], rec["native_args"]
                        next_frame = send(frame, method, args0)
                        verify_driver(frame, next_frame, method, args0)
                        frame = next_frame
            if frame["sequence"] != diag["before"]["sequence"]:
                raise ValueError("Did not reach original decision")
            matcher.match(raw, frame["state"])
            setup = prepare(frame, action, args)
            frame = verify(frame, send(frame, setup[2], setup[3]), setup)
            if diag.get("after") is None and action == "playCard":
                if not is_single_hand(frame["state"]):
                    raise ValueError("Recycle did not open the native hand selector")
                for method, args0 in (("chooseHandCard", [0]), ("confirmHandSelect", [])):
                    setup = prepare(frame, method, args0)
                    frame = verify(frame, send(frame, method, args0), setup)
                if is_native_combat_selection(frame["state"]):
                    raise ValueError("Recycle did not settle back into the battle")
    return "original_stop_crossed", steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "campaign", "worker", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--classes", type=Path, help="Enable real Java replay with this class overlay")
    parser.add_argument("--profile", type=Path, help="Frozen root containing profile-baseline and its manifest")
    parser.add_argument("--baseline", action="store_true", help="Use original A/B/C workers and recorded frames")
    parser.add_argument("--select", nargs="+", default=[])
    opt = parser.parse_args()
    opt.root = opt.root.resolve(strict=True)
    opt.campaign = opt.campaign.resolve(strict=True)
    rows = cases(opt.campaign)
    if len(rows) != 84 or (opt.baseline and opt.classes):
        raise ValueError("Expected 84 archived technical stops and recorded-only baseline")
    rows = [r for r in rows if not opt.select or r[1]["attempt_id"] in opt.select]
    opt.output.mkdir()
    frozen_plan = load(opt.campaign / "plan.json")

    def task(case):
        arm, row, diag, _episode = case
        report = {"arm": arm, "seed": row["seed"], "role": row["role"], "attempt": row["attempt_id"],
                  "archived_error": row["result"]["error"], "diagnostic_sha256": sha(diag)}
        worker = opt.worker
        if opt.baseline and arm in "BC":
            worker = opt.campaign / "candidate/battle-engine-worker"
        report["worker_sha256"] = sha(worker)
        if opt.baseline and report["worker_sha256"] != frozen_plan["arms"][arm]["worker_sha"]:
            raise ValueError("Baseline worker differs from the campaign")
        try:
            if opt.classes:
                frozen = opt.profile or opt.root
                report["profile_sha256"] = sha(frozen/"profile-baseline-manifest.json")
                if report["profile_sha256"] != frozen_plan["profile_sha"]:
                    raise ValueError("Replay profile differs from original profile")
                p = opt.root.parent
                with tempfile.TemporaryDirectory(prefix="replay-", dir=opt.output) as name:
                    session = Path(name).resolve()
                    (session/"ALLOW_RUN_SMOKE").write_text("A15 original failure replay only\n")
                    save = session/"save"
                    shutil.copytree(frozen/"profile-baseline", save)
                    cp = ":".join(map(str,(opt.classes,opt.root/"classes",p/"upstream/out",p/"upstream/lib/gson-2.8.8.jar")))
                    script = session/"launch"
                    java = [str(p/"toolchains/jdk21/bin/java"),"-Xms32m","-Xmx420m","-XX:+UseSerialGC",
                            "-XX:ActiveProcessorCount=1","-Djava.awt.headless=true","-cp",cp,
                            "HeadlessSession",str(p/"upstream/data"),str(save),str(session)]
                    script.write_text("#!/bin/sh\ncd "+shlex.quote(str(save))+"\nexec "+shlex.join(java)+"\n")
                    script.chmod(0o700)
                    report["status"], report["steps"] = recheck(case, worker, script)
            else:
                report["status"], report["steps"] = recheck(case, worker)
        except Exception as exc:
            report.update(status="failed", error=repr(exc))
            if isinstance(exc,OutcomeMismatch):
                save_json(opt.output/(row["attempt_id"]+".mismatch"), exc.evidence)
        save_json(opt.output/(row["attempt_id"]+".json"), report)
        return report

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(task, rows))
    save_json(opt.output/"summary.json", result)
    successes = sum(r["status"] != "failed" for r in result)
    print(f"{successes}/{len(result)} passed; {len(result)-successes} rejected", flush=True)
    return int(successes != (0 if opt.baseline else len(result)))


if __name__ == "__main__":
    raise SystemExit(main())
