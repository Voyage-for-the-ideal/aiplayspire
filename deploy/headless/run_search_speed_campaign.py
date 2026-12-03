"""Run a scoped A15 search comparison, then start an independent 800-case batch."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess
import sys
import time


ROLES = ("IRONCLAD", "THE_SILENT", "DEFECT", "WATCHER")
ROOMS = ("MonsterRoom", "MonsterRoomElite", "MonsterRoomBoss")
MODEL_SHA = "4edad4153c3a571b1fbb248af2e45b553c3d7bbc43b65e0f9f6406fbe7598130"
GIB = 1024**3


def load(path):
    return json.loads(path.read_text())


def save(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def plan_cases(name, split, rounds):
    return [[{"seed": int.from_bytes(hashlib.sha256(f"{name}:{split}:{i}:{role}:{r}".encode()).digest()[:7], "big"),
              "role": role, "round": r + 1}
             for r in range(rounds) for role in ROLES] for i in (0, 1)]


def counts(rows):
    by_role = {role: {"attempted": 0, "complete": 0, "aborted": 0, "act2_pass": 0,
                     "victories": 0, "heart": 0, "floors": [], "duration_seconds": []} for role in ROLES}
    for row in rows:
        c = by_role[row["role"]]
        c["attempted"] += 1
        c[row["status"]] += 1
        c["duration_seconds"].append(row["seconds"])
        if row["status"] == "complete":
            t = row["terminal"]
            c["act2_pass"] += t["act"] >= 3
            c["victories"] += t["outcome"] == "victory"
            c["heart"] += bool(t["heart"] and t["outcome"] == "victory")
            c["floors"].append(t["native_floor"])
    for c in by_role.values():
        floors, times = c.pop("floors"), c.pop("duration_seconds")
        c["mean_terminal_floor"] = statistics.mean(floors) if floors else None
        c["mean_duration_seconds"] = statistics.mean(times) if times else None
        c["median_duration_seconds"] = statistics.median(times) if times else None
    return by_role


def identity(r):
    return (r["role"], r["seed"])


def decide(reports):
    base = reports["A"]
    if not all(c["complete"] for c in base["by_role"].values()) or base["replay_errors"]:
        raise ValueError("Reference needs replay-verified normal endings in all four roles")
    if any(len(base["bosses"][str(act)]) < 2 for act in (2, 3)):
        raise ValueError("Reference did not observe varied bosses in both Act II and Act III")
    def compare(left, right, minimum):
        a, b = reports[left], reports[right]
        if sorted(map(identity, a["attempts"])) != sorted(map(identity, b["attempts"])):
            raise ValueError("Unpaired campaign attempts")
        gain = b["complete_per_hour"] / a["complete_per_hour"] - 1 if a["complete_per_hour"] else None
        roles_ok = all(b["by_role"][role][k] >= a["by_role"][role][k]
                       for role in ROLES for k in ("complete", "act2_pass", "victories"))
        quality = (roles_ok and b["mean_terminal_floor"] is not None
                   and b["mean_terminal_floor"] >= a["mean_terminal_floor"]
                   and not (set(b["replay_errors"]) - set(a["replay_errors"]))
                   and not (set(b["validation_faults"]) - set(a["validation_faults"])))
        return {"quality_passed": quality, "throughput_gain": gain,
                "passed": quality and gain is not None and gain >= minimum,
                "search_seconds_delta": b["mean_search_seconds"] - a["mean_search_seconds"],
                "mean_game_seconds_delta": b["mean_game_seconds"] - a["mean_game_seconds"]}
    ba, cb, ca = compare("A", "B", 0.05), compare("B", "C", 0.10), compare("A", "C", 0)
    choice = "C" if ba["passed"] and cb["passed"] and ca["quality_passed"] else "B" if ba["passed"] else "A"
    return {"selected": choice, "B_vs_A": ba, "C_vs_B": cb, "C_vs_A": ca}


def lane(root, batch, phase, i):
    from sts_ai_framework.headless import agent
    from sts_ai_framework.headless.collection import iter_episode_records
    from sts_ai_framework.headless.combat_search_config import read_combat_search

    plan = load(batch / "plan.json")
    spec = plan["arms"][phase]
    stage = Path(plan["formal_path"]) if phase == "F" else batch / phase
    out = stage / f"lane{i}"
    cases = plan["formal" if phase == "F" else "pilot"][i]
    native, config = Path(spec["worker"]), Path(spec["config"])
    model = batch / "epoch-3.pth"
    launcher = batch / "start-session.sh"
    for item, key in ((native, "worker_sha"), (config, "config_sha")):
        if digest(item) != spec[key]:
            raise ValueError(f"Frozen arm file changed: {item}")
    if digest(launcher) != plan["launcher_sha"] or digest(model) != MODEL_SHA:
        raise ValueError("Frozen launch input changed")
    if digest(root / "profile-baseline-manifest.json") != plan["profile_sha"]:
        raise ValueError("Frozen profile changed")
    signal.signal(signal.SIGTERM, agent.request_stop)
    signal.signal(signal.SIGINT, agent.request_stop)
    os.environ["BATCH_RUNTIME_ROOT"] = str(root)
    os.environ["BATCH_SESSIONS"] = str(out / "sessions")
    collector = agent.HeadlessCollector(root, str(launcher), str(native), model, ascension=15, output_root=out)
    collector.runtime_search = read_combat_search(config)
    collector.search_profile = collector.runtime_search["search_profile"]
    collector.runtime_hashes[config.relative_to(root).as_posix()] = spec["config_sha"]
    collector.runtime_hashes[launcher.relative_to(root).as_posix()] = plan["launcher_sha"]
    if collector.model_sha != MODEL_SHA or collector.profile_sha != plan["profile_sha"]:
        raise ValueError("Collector loaded wrong model or profile")
    began = time.time()
    rows = []
    bad_boots = 0
    for case in cases:
        if agent._STOP_REQUESTED:
            return 130
        if shutil.disk_usage(out).free < 2 * GIB:
            raise ValueError("Disk free below 2 GiB reserve")
        save(out / "progress.json", {"state": "running", "active": case, "counts": counts(rows)})
        start = time.monotonic()
        result = collector.episode(case["role"], case["seed"])
        seconds = time.monotonic() - start
        if identity(result) != identity(case):
            raise ValueError("Episode identity drift")
        bosses = {}
        search_ms = calls = 0
        path = result.get("path")
        if path:
            bad_boots = 0
            with closing(iter_episode_records(path)) as records:
                header = next(records)
                p = header["policy"]
                if (identity(header) != identity(case) or p["model_sha256"] != MODEL_SHA
                    or p["profile_manifest_sha256"] != plan["profile_sha"] or p["ascension"] != 15
                    or p["combat_search_settings"] != collector.runtime_search
                    or p["runtime_sha256"][native.relative_to(root).as_posix()] != spec["worker_sha"]):
                    raise ValueError("Trace header does not match frozen inputs")
                if not rows:
                    save(out / "first-header.json", header)
                if phase != "F":
                    for rec in records:
                        if rec["type"] == "transition":
                            m = rec["policy"].get("metrics")
                            if m and m.get("backend") == "cpp":
                                calls += 1
                                search_ms += m["search_ms"]
                        if rec["type"] == "observation":
                            s = rec["state"]
                            if s.get("act_boss"):
                                bosses.setdefault(s["act"], s["act_boss"])
        else:
            bad_boots += 1
        row = {**case, **result, "seconds": seconds, "search_seconds": search_ms/1000,
               "search_calls": calls, "bosses": bosses}
        rows.append(row)
        save(out / "ledger.json", {"attempts": rows, "started": began, "ended": time.time()})
        if bad_boots == 3:
            raise ValueError("Three consecutive attempts failed before a trajectory was created")
    save(out / "progress.json", {"state": "finished", "active": None, "counts": counts(rows)})
    return 0


def snapshot_benchmark(root, batch, old):
    from battle_engine.worker import Worker
    from sts_ai_framework.headless.collection import iter_episode_records
    from sts_ai_framework.headless.combat import HeadlessCombatBridge
    from sts_ai_framework.headless.combat_search_config import read_combat_search, configured_search_options

    plan = load(batch / "plan.json")
    states = batch / "snapshots"
    states.mkdir()
    limits = {(role, room): 3 for role in ROLES for room in ROOMS}
    old_rows = [load(p) for p in old.glob("lane*/reports/attempt-*.json")]
    old_rows = sorted([r for r in old_rows if r["status"] == "complete"],
                      key=lambda r: hashlib.sha256(str(r["seed"]).encode()).digest())
    fixtures = []
    for row in old_rows:
        role, seed = identity(row)
        if not any(limits[role, room] for room in ROOMS):
            continue
        bridge = HeadlessCombatBridge()
        with closing(iter_episode_records(row["result"]["path"])) as records:
            header = next(records)
            used = set()
            for record in records:
                s = record.get("state", {})
                room = s.get("room")
                if s.get("phase") != "PLAYER_TURN" or room not in ROOMS or room in used or not limits[role, room]:
                    continue
                frame = bridge.observe(s, run_id=header["episode_id"], sequence=record["sequence"])
                path = states / f"{role}-{room}-{seed}.json"
                save(path, frame.snapshot)
                fixtures.append({"role": role, "room": room, "seed": seed, "file": path.name, "sha": digest(path)})
                limits[role, room] -= 1
                used.add(room)
    if any(limits.values()):
        raise ValueError(f"Insufficient historical snapshots: {limits}")
    save(batch / "snapshot-manifest.json", fixtures)

    def execute(arm, snapshot, mode):
        spec = plan["arms"][arm]
        cfg = read_combat_search(Path(spec["config"]))
        opts = configured_search_options(cfg) if mode == "timed" else {"reuse_path": False}
        timeout, cap = (cfg["timeout_ms"], cfg["max_expansions"]) if mode == "timed" else (60000, 500)
        with closing(Worker(spec["worker"])) as worker:
            if mode == "fingerprint":
                res = worker.execute({"operation": "fingerprint", "snapshot": snapshot}, 1000)
            else:
                res = worker.execute({"operation": "search", "snapshot": snapshot, "max_expansions": cap,
                                      "timeout_ms": timeout, "search_profile": cfg["search_profile"],
                                      "search_policy": cfg["search_policy"], **opts}, timeout)
        if not res.get("supported"):
            raise ValueError(f"{arm} {mode}: {res.get('reason')}")
        return res

    rows = []
    fixed_rows = []
    exact = ("expanded_nodes", "dedup_checks", "duplicates", "max_completed_turns",
             "selected_completed_turns", "search_stop_reason")
    for i, fixture in enumerate(fixtures):
        snapshot = load(states / fixture["file"])
        old_key, new_key = (execute(arm, snapshot, "fingerprint") for arm in "AB")
        if old_key != new_key:
            raise ValueError(f"Public fingerprint changed: {fixture}")
        ref, cand = (execute(arm, snapshot, "fixed") for arm in "AB")
        if ([ref["metrics"][k] for k in exact] != [cand["metrics"][k] for k in exact]
            or {k: v for k, v in ref.items() if k != "metrics"} != {k: v for k, v in cand.items() if k != "metrics"}):
            raise ValueError(f"Fixed-expansion search changed: {fixture}")
        for arm, result in zip("AB", (ref, cand)):
            fixed_rows.append({**fixture, "arm": arm, **result["metrics"]})
        save(batch / "snapshot-fixed-results.json", fixed_rows)
        for arm in ("ABC"[i % 3:] + "ABC"[:i % 3]):
            result = execute(arm, snapshot, "timed")
            rows.append({**fixture, "arm": arm, **result["metrics"]})
        save(batch / "snapshot-results.json", rows)
    def totals(data, arms):
        return {arm: {key: sum(row[key] for row in data if row["arm"] == arm)
                      for key in ("search_ms", "planner_us", "dedup_ns", "expanded_nodes")} for arm in arms}
    save(batch / "snapshot-summary.json", {"paired": len(fixtures), "fixed_parity": True,
         "timed_totals": totals(rows, "ABC"), "fixed_totals": totals(fixed_rows, "AB")})


def reduce_stage(stage, expected, native, replay):
    from sts_ai_framework.headless.replay import verify_replay

    lanes = [load(stage / f"lane{i}" / "ledger.json") for i in (0, 1)]
    rows = [r for data in lanes for r in data["attempts"]]
    for i in (0, 1):
        if list(map(identity, lanes[i]["attempts"])) != list(map(identity, expected[i])):
            raise ValueError("Lane did not execute its exact frozen schedule")
    by_role = counts(rows)
    valid = [r for r in rows if r["status"] == "complete"]
    wall = max(l["ended"] for l in lanes) - min(l["started"] for l in lanes)
    errors = {}
    faults = {}
    evidence = stage / "replay-results.json"
    replay_rows = []
    if replay:
        for row in rows:
            name = f'{row["role"]}/{row["seed"]}'
            error = row.get("error") or ""
            if any(k in error.lower() for k in ("unverified action", "fingerprint", "receipt", "replay", "validation")):
                faults[name] = error
            if not row.get("path"):
                continue
            try:
                result = verify_replay(row["path"], native, require_complete=row["status"] == "complete")
            except Exception as error:
                errors[name] = repr(error)
                replay_rows.append({"case": name, "error": repr(error)})
            else:
                replay_rows.append({"case": name, **result})
            save(evidence, replay_rows)
    bosses = {str(a): dict(Counter(r["bosses"][str(a)] for r in rows if str(a) in r["bosses"])) for a in (1, 2, 3)}
    report = {"attempts": rows, "by_role": by_role, "seconds": wall, "complete_per_hour": 3600*len(valid)/wall,
              "mean_terminal_floor": statistics.mean([r["terminal"]["native_floor"] for r in valid]) if valid else None,
              "mean_game_seconds": statistics.mean(r["seconds"] for r in rows),
              "mean_search_seconds": statistics.mean(r["search_seconds"] for r in rows) if replay else None,
              "replay_errors": errors, "validation_faults": faults, "bosses": bosses}
    save(stage / "summary.json", report)
    return report


def orchestrate(root, batch, old):
    import fcntl
    from sts_ai_framework.headless.combat_search_config import read_combat_search

    name = "aiplayspire-" + batch.name
    profile = root / "profile-baseline-manifest.json"
    reference = root / "native-bin/battle-engine-worker"
    candidate = batch / "candidate/battle-engine-worker"
    py = sys.executable
    status = batch / "orchestrator.json"
    plan_path = batch / "plan.json"
    permits = []
    active = []
    phase = "preflight"
    def stop(signum, _frame):
        raise InterruptedError(f"Signal {signum}")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def run_units(jobs, directory):
        with ExitStack() as stack:
            processes = []
            for suffix, argv, log in jobs:
                unit = name + "-" + suffix + ".service"
                active.append(unit)
                props = ["Type=exec", "User=ubuntu", "Group=ubuntu", "CPUQuota=100%",
                         "MemoryMax=1G", "MemorySwapMax=0", "OOMPolicy=stop", "PrivateNetwork=yes",
                         "PrivateTmp=yes", "PrivateDevices=yes", "ProtectSystem=strict", "ProtectHome=read-only",
                         "NoNewPrivileges=yes", "KillMode=mixed", "TimeoutStopSec=90",
                         f"BindsTo={name}.service", f"ReadWritePaths={log.parent}",
                         f"StandardOutput=append:{log}", "StandardError=inherit"]
                command = ["sudo", "-n", "systemd-run", "--quiet", "--wait", "--collect", f"--unit={unit}",
                           f"--working-directory={directory}"]
                command += [item for prop in props for item in ("-p", prop)]
                command += [f"--setenv={k}={os.environ[k]}" for k in
                            ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "OMP_NUM_THREADS",
                             "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")]
                launching = stack.enter_context((log.parent / (log.stem + "-launch.log")).open("ab"))
                processes.append((unit, subprocess.Popen(command + argv, stdout=launching, stderr=subprocess.STDOUT)))
            while processes:
                for unit, proc in processes[:]:
                    if (rc := proc.poll()) is not None:
                        if rc:
                            raise RuntimeError(f"{unit} failed ({rc}); see lane logs")
                        active.remove(unit)
                        processes.remove((unit, proc))
                if processes:
                    time.sleep(2)

    def run_lanes(arm, stage):
        stage.mkdir()
        jobs = []
        for i in (0, 1):
            path = stage / f"lane{i}"
            (path / "sessions").mkdir(parents=True)
            argv = [py, "-u", __file__, "lane", str(root), str(batch), arm, str(i)]
            jobs.append((f"{arm.lower()}-lane{i}", argv, path / "agent.log"))
        run_units(jobs, root / "saves")

    with (root / "reports/headless-batch.lock").open("ab") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if plan_path.exists() or not (batch / "build-evidence/verified").is_file():
                raise ValueError("Campaign already initialized, or candidate build is unverified")
            save(status, {"state": "running", "phase": phase})
            sudo = subprocess.check_output(["systemctl", "list-units", "--type=service",
                "--state=active,activating,deactivating", "--plain", "--no-legend", "headless*", "aiplayspire*"], text=True)
            if any(line.split()[0] not in ("headless-spire-state.service", name+".service") for line in sudo.splitlines() if line.strip()):
                raise ValueError("Another headless job is active")
            if shutil.disk_usage(batch).free < 8 * GIB:
                raise ValueError("Expected at least 8 GiB free before comparison")
            available = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                             if line.startswith("MemAvailable:"))
            if len(os.sched_getaffinity(0)) < 4 or available < 2_400_000:
                raise ValueError("Expected four CPUs and roughly 2.3 GiB available memory")
            tool = root / "repo/deploy/headless/release_worker.py"
            for worker in (reference, candidate):
                subprocess.run([py, str(tool), "verify", str(worker)], check=True)
            subprocess.run([py, str(root / "tools/check-profile.py"), str(root)], check=True)
            cfg = read_combat_search(root / "combat-search.json")
            if (cfg["search_policy"], cfg["timeout_ms"], cfg["max_expansions"], cfg["reuse_path"]) != (
                "layered-v1", 5000, 1_000_000, False
            ):
                raise ValueError("Unexpected A reference settings")
            model = batch / "epoch-3.pth"
            if digest(model) != MODEL_SHA:
                raise ValueError("Wrong frozen fine-tuned model")
            launcher = batch / "start-session.sh"
            old_launcher = (root / "tools/start-session.sh").read_text()
            root_line = 'W="$(realpath -e "$(dirname "$0")/..")"'
            if old_launcher.count(root_line) != 1 or old_launcher.count("$W/sessions") != 2:
                raise ValueError("Deployed launcher shape changed")
            launcher.write_text(old_launcher.replace(root_line, 'W="$(realpath -e "${BATCH_RUNTIME_ROOT:?}")"')
                                .replace("$W/sessions", "${BATCH_SESSIONS:?}"))
            launcher.chmod(0o550)
            plan = {"pilot": plan_cases(batch.name, "validation", 6), "formal": plan_cases(batch.name, "formal", 100),
                    "formal_path": str(batch.with_name(batch.name.replace("search-speed", "epoch3-local-profile-800"))),
                    "profile_sha": digest(profile), "launcher_sha": digest(launcher), "model_sha": MODEL_SHA, "arms": {}}
            seen = {row["seed"] for l in load(old/"plan.json")["lanes"] for row in l}
            for split in ("pilot", "formal"):
                for sub in plan[split]:
                    for case in sub:
                        if case["seed"] in seen:
                            raise ValueError("Overlapping seeds")
                        seen.add(case["seed"])
            for arm in "ABC":
                file = batch / f"combat-{arm}.json"
                save(file, dict(cfg, timeout_ms=2500 if arm == "C" else 5000))
                worker = reference if arm == "A" else candidate
                plan["arms"][arm] = {"worker": str(worker), "worker_sha": digest(worker),
                                     "config": str(file), "config_sha": digest(file)}
            save(plan_path, plan)
            for gate in ("ALLOW_RUN_SMOKE", "ALLOW_COLLECTION"):
                path = root / gate
                with path.open("x") as stream:
                    stream.write(name + "\n")
                permits.append(path)

            phase = "snapshots"
            save(status, {"state": "running", "phase": phase})
            run_units([("snapshots", [py, "-u", __file__, "snapshots", str(root), str(batch), str(old)],
                        batch / "snapshot.log")], root / "saves")
            reports = {}
            for arm in "ABC":
                phase = f"paired-{arm}"
                save(status, {"state": "running", "phase": phase})
                stage = batch / arm
                run_lanes(arm, stage)
                phase += "-replay"
                save(status, {"state": "running", "phase": phase})
                reports[arm] = reduce_stage(stage, plan["pilot"], plan["arms"][arm]["worker"], True)
            phase = "gate"
            decision = decide(reports)
            save(batch / "decision.json", decision)
            plan["arms"]["F"] = plan["arms"][decision["selected"]]
            selected = batch / decision["selected"]
            used_bytes = sum(p.stat().st_size for p in selected.rglob("*") if p.is_file())
            projected = max(8*GIB, 2*GIB + 1.25*800*used_bytes/48)
            if shutil.disk_usage(batch).free < projected:
                raise ValueError(f"Insufficient disk for planned 800 attempts and reserve: {int(projected)} bytes")
            save(plan_path, plan)
            formal = Path(plan["formal_path"])
            phase = "formal-800"
            save(status, {"state": "running", "phase": phase, "selected": decision["selected"], "formal": str(formal)})
            run_lanes("F", formal)
            reduce_stage(formal, plan["formal"], plan["arms"]["F"]["worker"], False)
            save(status, {"state": "finished", "phase": phase, "selected": decision["selected"], "formal": str(formal)})
        except BaseException as error:
            save(status, {"state": "stopped" if isinstance(error, InterruptedError) else "failed",
                          "phase": phase, "error": repr(error)})
            raise
        finally:
            try:
                if active:
                    subprocess.run(["sudo", "-n", "systemctl", "stop", *active], check=False, timeout=130)
            finally:
                for path in permits:
                    if path.is_file() and not path.is_symlink() and path.read_text() == name + "\n":
                        path.unlink()


def main():
    mode, raw_root, raw_batch, *args = sys.argv[1:]
    root = Path(raw_root).resolve(strict=True)
    batch = Path(raw_batch).resolve(strict=True)
    if batch.parent != root / "reports" or not batch.name.startswith("a15-search-speed-"):
        raise ValueError("Expected scoped campaign under current collector reports")
    if mode == "lane":
        phase, index = args
        if phase not in "ABCF" or index not in ("0", "1"):
            raise ValueError("Unknown campaign lane")
        return lane(root, batch, phase, int(index))
    old = Path(args[0]).resolve(strict=True)
    if old.parent != root / "reports" or not (old / "archive/SHA256SUMS").is_file():
        raise ValueError("Expected archived original batch")
    if mode == "snapshots":
        return snapshot_benchmark(root, batch, old)
    if mode == "run":
        return orchestrate(root, batch, old)
    raise ValueError("Unknown campaign mode")


if __name__ == "__main__":
    raise SystemExit(main())
