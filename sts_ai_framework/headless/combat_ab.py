"""Run a frozen three-arm search comparison on the current Linux collector."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

from battle_engine.state import load
from battle_engine.worker import Worker
from . import agent
from .batch import lane_lock
from .collection import iter_episode_records
from .flow import terminal_facts
from .layout import runtime_files
from .live_confirmation import SeededMatcher
from .replay import verify_replay
from .value_ab import boss_win, paired_stats, scoped_permits, sha

ARMS = tuple(agent.EXPERIMENT_ARMS)
MODEL_SHA = "4edad4153c3a571b1fbb248af2e45b553c3d7bbc43b65e0f9f6406fbe7598130"
SCHEMA = "headless-combat-search-ab-v2"
MODULE = "sts_ai_framework.headless.combat_ab"
PREFIX = "aiplayspire-combat-search-ab-"
BASE = Path("/home/ubuntu/headless-spire-poc")
ENV_KEYS = ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
GIB = 2**30
TURN_SMOKE_PEAK_LIMIT = 960 * 2**20
REQUIRED_SMOKE_SEED = 202611270950000
SOURCE = Path(__file__).resolve().parents[2]


def schedule(phase):
    rounds, base = {"smoke": (1, REQUIRED_SMOKE_SEED), "formal": (20, 202611270951000)}[phase]
    return [dict(role=role, seed=base+4*r+i) for r in range(rounds)
            for i, role in enumerate(agent.ROLES)]


def native_path(batch):
    worker = batch / "native-bin/battle-engine-worker"
    if worker.resolve(strict=True) != worker:
        raise ValueError("Candidate worker must be a regular file in the batch")
    return worker


def idle(root, own_unit):
    units = subprocess.check_output(
        ["systemctl", "list-units", "--type=service", "--state=active,activating,deactivating",
         "--plain", "--no-legend", "--no-pager"], text=True)
    busy = [unit for line in units.splitlines() if line.strip()
            for unit in [line.split()[0]] if unit.startswith(("headless-", "aiplayspire-"))
            and unit not in ("headless-spire-state.service", own_unit)]
    if busy:
        raise RuntimeError("Other collector service is active: " + ", ".join(busy))
    gates = (root / "ALLOW_RUN_SMOKE", root / "ALLOW_COLLECTION", BASE / "ALLOW_COLLECTION",
             Path("/home/ubuntu/aiplayspire-runtime/ALLOW_COLLECTION"))
    if any(p.exists() or p.is_symlink() for p in gates):
        raise RuntimeError("Another collection permit exists")
    disk_guard(root, 5)


def disk_guard(root, gib):
    if shutil.disk_usage(root).free < gib*GIB:
        raise RuntimeError(f"Less than {gib:g} GiB of free disk")


def freeze(root, batch, checkpoint, *, cpus=None, phases=("smoke", "formal")):
    checkpoint = checkpoint.resolve(strict=True)
    if sha(checkpoint) != MODEL_SHA:
        raise ValueError("A15 epoch-3 checkpoint SHA-256 mismatch")
    if cpus is None:
        cpus, cores = [], set()
        for cpu in sorted(os.sched_getaffinity(0)):
            core = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text().strip()
            if core not in cores:
                cores.add(core)
                cpus.append(cpu)
            if len(cpus) == len(ARMS):
                break
        if len(cpus) != len(ARMS):
            raise RuntimeError("Expected three available CPU cores")
    native = native_path(batch)
    paths = set(runtime_files(root, native))
    paths.update(root / name for name in ("profile-baseline-manifest.json", "combat-search.json",
                 "repo/deploy/headless/run-current-collector.sh", "repo/deploy/headless/release_worker.py"))
    paths.update((checkpoint, BASE / "upstream/lib/gson-2.8.8.jar", BASE / "toolchains/jdk21/bin/java",
                  native.with_name(native.name + ".release.json"),
                  SOURCE / "battle_engine/tests/fixtures/ironclad.json",
                  SOURCE / "deploy/headless/run-combat-search-ab.sh",
                  SOURCE / "selectcard/policy/vanilla_catalog.json"))
    catalog = (SOURCE/"cardcrawl").resolve(strict=True)
    if catalog != (root/"repo/cardcrawl").resolve(strict=True):
        raise ValueError("Expected the current collector's vanilla content catalog")
    paths.add(catalog/"helpers/MonsterHelper.java")
    for directory in (catalog/"cards", catalog/"relics", catalog/"potions"):
        paths.update(directory.rglob("*.java"))
    for directory in (BASE/"upstream/out", BASE/"upstream/data", BASE/"probe-classes",
                      root/"profile-baseline", root/"classes", SOURCE/"sts_ai_framework",
                      SOURCE/"battle_engine", SOURCE/"selectcard"):
        if not directory.is_dir():
            raise ValueError(f"Missing runtime input: {directory}")
        paths.update(f for f in directory.rglob("*.py" if directory.is_relative_to(SOURCE) else "*")
                     if f.is_file())
    files = {str(p): sha(p) for p in sorted(paths)}
    return dict(schema=SCHEMA, ascension=15, value_rule="legacy", evaluation_only=True,
                native={"path": str(native), "sha256": files[str(native)]},
                model={"path": str(checkpoint), "sha256": MODEL_SHA},
                cpus=dict(zip(ARMS, cpus)), search={arm: agent.experiment_search(arm) for arm in ARMS},
                files=files,
                cases={phase: schedule(phase) for phase in phases})


def preflight(root, batch, checkpoint, own_unit, *, phases=("smoke", "formal")):
    idle(root, own_unit)
    subprocess.run(["bash", str(root/"repo/deploy/headless/run-current-collector.sh"), "--preflight"],
                   stdout=sys.stderr, check=True)
    native = native_path(batch)
    subprocess.run([sys.executable, str(root/"repo/deploy/headless/release_worker.py"), "verify", str(native)],
                   check=True)
    manifest = freeze(root, batch, checkpoint, phases=phases)
    subprocess.run([sys.executable, "-c",
                    "import sys; from sts_ai_framework.headless.policy import HeadlessValuePolicy; "
                    "HeadlessValuePolicy(sys.argv[1])", str(checkpoint)],
                   stdout=sys.stderr, check=True)
    state = load(SOURCE / "battle_engine/tests/fixtures/ironclad.json")
    with closing(Worker(native)) as worker:
        for arm, settings in manifest["search"].items():
            reply = worker.execute(dict(settings, snapshot=state, operation="search"), settings["timeout_ms"])
            agent.check_experiment_reply(reply, settings)
            print(f"{arm} native preflight: {reply['metrics']['search_stop_reason']}", file=sys.stderr)
    return manifest


def load_json(path):
    return json.loads(path.read_bytes())


def verify_permits(root, batch):
    agent.check_permits(root)
    if any((root / name).read_text(encoding="utf-8") != batch.name
           for name in ("ALLOW_RUN_SMOKE", "ALLOW_COLLECTION")):
        raise ValueError("Combat experiment does not own the collection permits")


def run_lane(root, batch, phase, arm):
    manifest = load_json(batch/"manifest.json")
    os.sched_setaffinity(0, {manifest["cpus"][arm]})
    signal.signal(signal.SIGTERM, agent.request_stop)
    signal.signal(signal.SIGINT, agent.request_stop)
    verify_permits(root, batch)
    checkpoint = Path(manifest["model"]["path"])
    native = native_path(batch)
    if (sha(checkpoint) != MODEL_SHA or manifest["search"][arm] != agent.experiment_search(arm)
            or manifest["native"] != {"path": str(native), "sha256": sha(native)}):
        raise ValueError("Experiment lane settings drifted")
    target = batch / phase / arm
    collector = agent.HeadlessCollector(root, str(root/"tools/start-session.sh"), str(native),
                                        checkpoint, ascension=15, value_rule="legacy",
                                        output_root=target, experiment_arm=arm)
    for case in manifest["cases"][phase]:
        verify_permits(root, batch)
        disk_guard(root, 2)
        seed, role = case["seed"], case["role"]
        ledger = target / f"{seed}.json"
        if ledger.exists():
            raise ValueError("Experiment attempts must not be repeated")
        attempt_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{SCHEMA}:{batch.name}:{phase}:{arm}:{seed}").hex
        result = collector.episode(role, seed, attempt_id=attempt_id)
        agent.save_json(ledger, result)
        print(json.dumps(dict(case, arm=arm, status=result["status"], error=result.get("error"))),
              flush=True)
    agent.save_json(target/"resources.json", agent.resource_sample(None, None))


def audit_attempt(native, path, arm, case):
    result = load_json(path/f"{case['seed']}.json")
    if (result["role"], result["seed"]) != (case["role"], case["seed"]):
        raise ValueError("Attempt identity differs from the experiment manifest")
    row = dict(status=result["status"], boss="unknown", terminal_floor=None, win=None, heart=None,
               value_decisions=0, search_calls=0, boundary_choices=0, memory_limit_hits=0, expanded_nodes=0, result=result)
    archive = result.get("path")
    if not archive:
        if row["status"] != "aborted":
            raise ValueError("Terminal result has no archived trajectory")
        return row, None, []
    archive = Path(archive).resolve(strict=True)
    if not archive.is_relative_to(path/"episodes"):
        raise ValueError("Trajectory escaped experiment directory")
    replay = verify_replay(archive, native, require_complete=False)
    if (replay["episode_sha256"], replay["status"], replay["final_chain"]) != (
            result["sha256"], row["status"], result["final_chain"]):
        raise ValueError("Trajectory result differs from replay")
    row["replay"] = replay
    start = before = transition = None
    latencies = []
    with closing(iter_episode_records(archive)) as stream:
        header = next(stream)
        policy = header["policy"]
        if (header["role"], header["seed"], policy.get("ascension"), policy.get("value_rule"),
                policy.get("model_sha256"), policy.get("combat"), policy.get("combat_search_settings"),
                policy.get("attempt_id")) != (case["role"], case["seed"], 15, "legacy", MODEL_SHA,
                                               arm, agent.experiment_search(arm), result["attempt_id"]):
            raise ValueError("Episode identity differs from the experiment manifest")
        for event in stream:
            if event["type"] == "transition":
                transition = event
                decision = event["policy"]
                if decision["policy"] == arm:
                    metrics = decision["metrics"]
                    agent.check_experiment_reply({"supported": True, "metrics": metrics}, agent.experiment_search(arm))
                    latencies.append(metrics["request_wall_ms"])
                    row["boundary_choices"] += metrics["search_stop_reason"] == "SUPPORTED_BOUNDARY_FALLBACK"
                    row["memory_limit_hits"] += metrics.get("memory_limit_hit") is True
                    row["expanded_nodes"] += metrics["expanded_nodes"]
                row["value_decisions"] += decision["policy"] == "format12-post-action-value"
            elif event["type"] == "observation":
                raw = event["state"]
                if start is None:
                    start = raw
                    if raw["floor"] != 0:
                        raise ValueError("Experiment did not start on floor zero")
                if transition is not None and boss_win(before, raw, transition["effect"]):
                    row["boss"] = "pass"
                before = raw
                transition = None
            elif event["type"] == "footer" and event["terminal"] is not None:
                terminal = event["terminal"]
                row.update(terminal_floor=terminal["native_floor"], win=terminal["outcome"] == "victory",
                           heart=terminal["heart"])
    if row["boss"] == "unknown" and before is not None:
        terminal = terminal_facts(before) if before["phase"] == "GAME_OVER" else None
        if terminal and terminal["outcome"] == "defeat" and before["act"] <= 2:
            row["boss"] = "fail"
        elif before["act"] >= 3:
            raise ValueError("Reached Act III without a verified Act II Boss receipt")
    row["search_calls"] = len(latencies)
    return row, start, latencies


def matched(starts):
    if any(starts[a] is None for a in ARMS):
        return False
    for arm in ARMS[1:]:
        first, other = starts[ARMS[0]], starts[arm]
        matcher = SeededMatcher()
        matcher.match(first, other)
        for key in ("observedKeys", "act_boss", "dialogOptions", "dialogOptionEnabled"):
            matcher.compare(first.get(key), other.get(key), key)
    return True


def outcome_bounds(values):
    values = [(int(v == "pass"), 1-int(v == "fail")) for v in values]
    return [sum(v[i] for v in values)/len(values) for i in (0, 1)]


def summarize(groups, latencies):
    summary, pairs = {}, {}
    for arm in ARMS:
        rows = [g["arms"][arm] for g in groups]
        boss = [r["boss"] for r in rows]
        wins = [r["win"] for r in rows if r["win"] is not None]
        floors = [r["terminal_floor"] for r in rows if r["terminal_floor"] is not None]
        elapsed = sum(r["result"].get("resources", {}).get("elapsed_seconds", 0) for r in rows)
        delays = sorted(latencies[arm])
        errors = Counter(r["result"].get("error", "unspecified") for r in rows if r["status"] == "aborted")
        limit_hits = sum(r["memory_limit_hits"] for r in rows)
        expansions = sum(r["expanded_nodes"] for r in rows)
        summary[arm] = dict(boss=dict(Counter(boss)), boss_rate_bounds=outcome_bounds(boss),
                            boss_by_role={role: dict(Counter(g["arms"][arm]["boss"]
                                for g in groups if g["role"] == role)) for role in agent.ROLES},
                            verified_terminals=len(wins), wins=sum(wins),
                            win_rate=sum(wins)/len(wins) if wins else None,
                            heart_wins=sum(r["heart"] is True for r in rows),
                            heart_rate=sum(r["heart"] is True for r in rows)/len(wins) if wins else None,
                            terminal_floor_mean=sum(floors)/len(floors) if floors else None,
                            aborted=sum(errors.values()), abort_reasons=dict(errors),
                            attempt_wall_seconds=elapsed,
                            valid_runs_per_lane_hour=len(wins)*3600/elapsed if elapsed else None,
                            search_calls=len(delays), search_over_5s=sum(x > 5000 for x in delays),
                            boundary_choices=sum(r["boundary_choices"] for r in rows),
                            worker_peak_rss_bytes=max(r["result"].get("resources", {}).get("worker_peak_rss_bytes", 0)
                                                      for r in rows),
                            memory_limit_hits=limit_hits, memory_limit_rate=limit_hits/len(delays) if delays else None,
                            expanded_nodes=expansions, expanded_nodes_per_search=expansions/len(delays) if delays else None,
                            search_p50_ms=delays[math.ceil(.5*len(delays))-1] if delays else None,
                            search_p95_ms=delays[math.ceil(.95*len(delays))-1] if delays else None)
    bounds_map = {"pass": (1, 1), "fail": (0, 0), "unknown": (0, 1)}
    for a, b in combinations(ARMS, 2):
        known, lo, hi = defaultdict(list), 0, 0
        for group in groups:
            u, v = (group["arms"][arm]["boss"] for arm in (a, b))
            if not group["start_matched"]:
                u = v = "unknown"
            lo += bounds_map[v][0]-bounds_map[u][1]
            hi += bounds_map[v][1]-bounds_map[u][0]
            if "unknown" not in (u, v):
                known[group["role"]].append(int(v == "pass")-int(u == "pass"))
        stats = paired_stats(known)
        bounds = [lo/len(groups), hi/len(groups)]
        ci = stats["ci95"] if all(known[r] for r in agent.ROLES) else None
        conclusion = ("B_higher" if ci and ci[0] > 0 and bounds[0] > 0 else
                      "A_higher" if ci and ci[1] < 0 and bounds[1] < 0 else "not_resolved")
        pairs[b+" minus "+a] = {**stats, "conclusion": conclusion,
                                "known_pairs_by_role": {r: len(known[r]) for r in agent.ROLES},
                                "full_cohort_delta_bounds": bounds}
    return dict(arms=summary, boss_deltas=pairs)


def smoke_passes(report):
    forbidden = ("worker_exit", "invalid_worker", "worker_response", "timeoutexpired",
                 "verify", "unverified", "stale", "mismatch", "execution_deadline",
                 "brokenpipe", "processlookuperror", "jsondecodeerror")
    peaks = [report["resources"][arm].get("cgroup_memory_peak_bytes")
             for arm, (mode, _) in agent.EXPERIMENT_ARMS.items() if mode == "turn"]
    return (all(type(peak) is int and 0 < peak <= TURN_SMOKE_PEAK_LIMIT for peak in peaks)
            and any(g["seed"] == REQUIRED_SMOKE_SEED and g["arms"]["legacy-deep"]["win"] is not None
                    for g in report["groups"])
            and all(g["start_matched"] and all(r["search_calls"] and r["value_decisions"]
                                          for r in g["arms"].values()) for g in report["groups"])
            and all(s["verified_terminals"] >= 3 and not
                    any(x in reason.lower() for reason in s["abort_reasons"] for x in forbidden)
                    for s in report["arms"].values())
            and all(r["cgroup_memory_events"].get("oom") == 0
                    and r["cgroup_memory_events"].get("oom_kill") == 0
                    for r in report["resources"].values()))


def launch_phase(root, batch, phase, manifest, own_unit):
    out = batch/phase
    out.mkdir()
    for arm in ARMS:
        (out/arm).mkdir()
    started = time.monotonic()
    children = []
    try:
        for arm in ARMS:
            unit = f"{PREFIX}{batch.name}-{phase}-{arm}.service"
            cmd = ["sudo", "-n", "systemd-run", "--quiet", "--wait", "--pipe", "--collect",
                   f"--unit={unit}", f"--uid={os.getuid()}", f"--gid={os.getgid()}",
                   f"--working-directory={root/'saves'}", f"--property=BindsTo={own_unit}",
                   f"--property=AllowedCPUs={manifest['cpus'][arm]}", "--property=CPUQuota=100%",
                   "--property=MemoryMax=1G", "--property=MemorySwapMax=0"]
            cmd.extend(f"--setenv={key}={os.environ[key]}" for key in ENV_KEYS)
            cmd.extend([sys.executable, "-u", "-m", MODULE, "--root", str(root), "--batch", batch.name,
                        "--phase", phase, "--arm", arm])
            with (out/arm/"runner.log").open("x", encoding="utf-8") as log:
                children.append((unit, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)))
        while any(proc.poll() is None for _, proc in children):
            if any(proc.poll() not in (None, 0) for _, proc in children):
                break
            time.sleep(2)
        if any(proc.poll() != 0 for _, proc in children):
            raise RuntimeError(f"{phase} lane stopped; see {out}/*/runner.log")
    finally:
        for unit, proc in children:
            if proc.poll() is None:
                subprocess.run(["sudo", "-n", "systemctl", "stop", unit], check=False)
            proc.wait()
    game_wall = time.monotonic()-started
    native = native_path(batch)
    groups, latencies = [], {arm: [] for arm in ARMS}
    for case in manifest["cases"][phase]:
        arms, starts = {}, {}
        for arm in ARMS:
            arms[arm], starts[arm], ms = audit_attempt(native, out/arm, arm, case)
            latencies[arm].extend(ms)
        groups.append({**case, "start_matched": matched(starts), "arms": arms})
    report = dict(**summarize(groups, latencies), groups=groups, wall_seconds=game_wall,
                  resources={arm: load_json(out/arm/"resources.json") for arm in ARMS})
    agent.save_json(out/"comparison.json", report)
    return report


def run(root, batch, checkpoint, own_unit, *, phases=("smoke", "formal")):
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    status_path = batch/"status.json"
    if (batch/"manifest.json").exists() or status_path.exists():
        raise ValueError("Batch already started")
    with lane_lock(root):
        try:
            agent.save_json(status_path, {"status": "preflight"})
            manifest = preflight(root, batch, checkpoint, own_unit, phases=phases)
            agent.save_json(batch/"manifest.json", manifest)
            cpus = list(manifest["cpus"].values())
            if "smoke" in phases:
                agent.save_json(status_path, {"status": "smoke"})
                with scoped_permits(root, batch.name):
                    smoke = launch_phase(root, batch, "smoke", manifest, own_unit)
                if not smoke_passes(smoke):
                    agent.save_json(status_path, {"status": "smoke_failed"})
                    return 2
                if freeze(root, batch, checkpoint, cpus=cpus, phases=phases) != manifest:
                    raise ValueError("Runtime inputs changed after smoke")
                if "formal" not in phases:
                    agent.save_json(status_path, {"status": "smoke_complete"})
                    return 0
            idle(root, own_unit)
            agent.save_json(status_path, {"status": "formal"})
            with scoped_permits(root, batch.name):
                formal = launch_phase(root, batch, "formal", manifest, own_unit)
            if freeze(root, batch, checkpoint, cpus=cpus, phases=phases) != manifest:
                raise ValueError("Runtime inputs changed during formal runs")
            agent.save_json(batch/"comparison.json", formal)
            agent.save_json(status_path, {"status": "complete"})
            return 0
        except (Exception, KeyboardInterrupt) as error:
            agent.save_json(status_path, {"status": "stopped", "error": repr(error)})
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--checkpoint", type=Path)
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument("--run", action="store_true")
    execution.add_argument("--smoke-only", action="store_true")
    execution.add_argument("--formal-only", action="store_true", help="skip smoke and launch the formal cohort")
    parser.add_argument("--phase", choices=("smoke", "formal"), help=argparse.SUPPRESS)
    parser.add_argument("--arm", choices=ARMS, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = args.root.resolve(strict=True)
    if root != (BASE/"current-collector").resolve(strict=True):
        parser.error("Expected the current collector root")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,42}", args.batch):
        parser.error("Invalid batch name")
    batch = root/"reports/combat-search-ab"/args.batch
    if batch.resolve(strict=True) != batch:
        parser.error("Batch must not resolve outside its designated location")
    unit = f"{PREFIX}{batch.name}.service"
    if args.arm is not None and args.phase is not None:
        run_lane(root, batch, args.phase, args.arm)
        return 0
    if args.checkpoint is None or args.arm is not None or args.phase is not None:
        parser.error("Specify the shared --checkpoint")
    if args.run or args.smoke_only or args.formal_only:
        cgroup = Path("/proc/self/cgroup").read_text()
        if not any(line.endswith("/"+unit) for line in cgroup.splitlines()):
            parser.error(f"Run inside {unit} so child lanes follow the supervisor lifecycle")
        phases = ("formal",) if args.formal_only else ("smoke",) if args.smoke_only else ("smoke", "formal")
        return run(root, batch, args.checkpoint, unit, phases=phases)
    print(json.dumps(preflight(root, batch, args.checkpoint, unit), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
