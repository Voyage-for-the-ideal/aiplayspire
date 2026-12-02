"""Run and audit the frozen A10 value-only comparison on the current Linux collector."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import signal
import statistics
import subprocess
import sys
import time
import uuid

from selectcard.src.value_rules import ValueRule
from .collection import iter_episode_records
from . import agent
from .batch import lane_lock
from .flow import terminal_facts
from .layout import runtime_files
from .live_confirmation import SeededMatcher
from .replay import verify_replay

A, B = ValueRule.LEGACY.value, ValueRule.REACH34.value
ARMS = (A, B)
CANDIDATES = (B, ValueRule.REACH34_V2.value)
PERMITS = ('ALLOW_RUN_SMOKE', 'ALLOW_COLLECTION')
SEARCH = {'search_policy': 'legacy', 'search_profile': 'DEEP',
          'max_expansions': 15000, 'timeout_ms': 0}


def schedule(smoke=False, *, candidate=B):
    arms = (A, candidate)
    base = 202611240349000 if smoke else 202611240340000
    return [
        dict(role=role, seed=base + round_no * 4 + index,
             lane=(round_no + index) % 2,
             order=list(arms if (round_no // 2 + index) % 2 == 0 else arms[::-1]))
        for round_no in range(1 if smoke else 20)
        for index, role in enumerate(agent.ROLES)
    ]


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def frozen_inputs(root, model_sha256):
    native = root / 'native-bin/battle-engine-worker'
    model = root / 'value-format12.pth'
    if sha(model) != model_sha256:
        raise ValueError('Server checkpoint does not match the local .env checkpoint SHA-256')
    # Archived receipts keep their actual legacy provenance. Never launch a
    # different search under the old cohort identity.
    if SEARCH['search_policy'] != agent.TURN_POLICY:
        raise ValueError('This frozen experiment requires the historical runtime (Git 710280f)')
    if agent.read_combat_search(root / 'combat-search.json') != SEARCH:
        raise ValueError('Current combat-search.json differs from the frozen A/B search settings')
    base = root.parent
    files = set(runtime_files(root, native))
    files.update(root / p for p in ('value-format12.pth', 'combat-search.json',
                 'profile-baseline-manifest.json', 'native-bin/battle-engine-worker.release.json',
                 'repo/deploy/headless/run-value-ab.sh', 'repo/deploy/headless/run-current-collector.sh'))
    files.update(base / p for p in ('upstream/lib/gson-2.8.8.jar', 'toolchains/jdk21/bin/java'))
    for directory in (base / 'upstream/out', base / 'upstream/data', base / 'probe-classes',
                      root / 'profile-baseline', root / 'repo/sts_ai_framework',
                      root / 'repo/selectcard/src', root / 'repo/battle_engine'):
        if not directory.is_dir():
            raise ValueError(f'Missing A/B runtime input: {directory}')
        code = directory.is_relative_to(root / 'repo')
        files.update(p for p in directory.rglob('*.py' if code else '*') if p.is_file())
    return {p.relative_to(base).as_posix(): sha(p) for p in sorted(files)}


def check_idle(root, *, own_permits=False):
    """Ignore the read-only state service, never other collector units or global permits."""
    units = subprocess.check_output(
        ['systemctl', 'list-units', '--type=service', '--state=active,activating,deactivating',
         '--plain', '--no-legend', '--no-pager'], text=True)
    active = [line.split()[0] for line in units.splitlines() if line.split()
              and line.split()[0].startswith('headless-')
              and line.split()[0] != 'headless-spire-state.service']
    if active:
        raise RuntimeError('Server busy: ' + ', '.join(active))
    gates = [root.parent / 'ALLOW_COLLECTION', Path('/home/ubuntu/aiplayspire-runtime/ALLOW_COLLECTION')]
    if not own_permits:
        gates.extend(root / name for name in PERMITS)
    if any(p.exists() or p.is_symlink() for p in gates):
        raise RuntimeError('Another batch has an open collection permit')
    if shutil.disk_usage(root).free < 5 * 2**30:
        raise RuntimeError('A/B requires at least 5 GiB free')


@contextmanager
def scoped_permits(root, token):
    created = []
    try:
        for name in PERMITS:
            path = root / name
            with path.open('x', encoding='utf-8') as f:
                created.append(path)
                f.write(token)
        yield
    finally:
        for path in reversed(created):
            if path.is_file() and not path.is_symlink() and path.read_text(encoding='utf-8') == token:
                path.unlink()


def boss_room(raw):
    return raw.get('act') == 2 and raw.get('room') == 'MonsterRoomBoss'


def boss_win(before, after, effect):
    receipt = after.get('combat_receipt', {})
    return (effect == 'APPLIED' and boss_room(before) and boss_room(after) and
            before.get('roomPhase') == 'COMBAT' and
            receipt.get('room_class') == 'MonsterRoomBoss' and receipt.get('battle_over') is True and
            receipt.get('room_phase') == 'COMPLETE' and receipt.get('active_monsters') == 0 and
            receipt.get('player_dead') is False and after['player']['hp'] > 0)


def read_attempt(result, case, rule, out, model_sha, native):
    row = dict(status=result['status'], boss='unknown', entered_boss=False,
               terminal_floor=None, last_floor=None, value_decisions=0, attempt=result)
    filename = result.get('path')
    if not filename:
        if result['status'] != 'aborted':
            raise ValueError('Non-aborted attempt is missing its trajectory')
        return row, None, None
    path = Path(filename).resolve(strict=True)
    if not path.is_relative_to(out / rule / 'episodes') or sha(path) != result['sha256']:
        raise ValueError('Trajectory output path or digest differs')
    replay = verify_replay(path, native, require_complete=False)
    if (replay['status'], replay['final_chain']) != (result['status'], result['final_chain']):
        raise ValueError('Trajectory result differs from replay')
    row['replay'] = replay
    start = before = transition = None
    with closing(iter_episode_records(path)) as source:
        header = next(source)
        policy = header['policy']
        if (header['role'], header['seed'], policy.get('ascension'), policy.get('value_rule'),
                policy.get('model_sha256'), policy.get('combat_search_settings'),
                policy.get('attempt_id')) != (case['role'], case['seed'], 10, rule, model_sha,
                                              SEARCH, result['attempt_id']):
            raise ValueError('A/B trajectory identity differs from the manifest')
        for entry in source:
            if entry['type'] == 'transition':
                transition = entry
                if entry['policy'].get('policy') == 'format12-post-action-value':
                    row['value_decisions'] += 1
            elif entry['type'] == 'observation':
                raw = entry['state']
                if start is None:
                    start = raw
                    if raw['floor'] != 0:
                        raise ValueError('An A/B run must start at floor 0')
                row['entered_boss'] |= boss_room(raw)
                if transition is not None and boss_win(before, raw, transition['effect']):
                    row['boss'] = 'pass'
                before = raw
            elif entry['type'] == 'footer':
                row['last_floor'] = entry['last_floor']
                if entry['terminal'] is not None:
                    row['terminal_floor'] = entry['terminal']['native_floor']
    if row['boss'] == 'unknown' and before is not None:
        terminal = terminal_facts(before) if before['phase'] == 'GAME_OVER' else None
        if terminal and terminal['outcome'] == 'defeat' and before['act'] <= 2:
            row['boss'] = 'fail'
        elif before['act'] >= 3:
            raise ValueError('Reached Act III without a verified Act II Boss victory receipt')
    return row, start, {k: v for k, v in policy.items() if k not in ('value_rule', 'attempt_id')}


def paired_stats(groups):
    groups = [values for values in groups.values() if values]
    differences = [x for values in groups for x in values]
    if len(differences) < 2:
        return dict(pairs=len(differences), mean_delta=differences[0] if differences else None,
                    ci95=None, b_win=sum(x > 0 for x in differences), tie=sum(x == 0 for x in differences),
                    b_loss=sum(x < 0 for x in differences), conclusion='insufficient_pairs')
    rng = random.Random(34)
    n = len(differences)
    means = sorted(sum(sum(rng.choices(values, k=len(values))) for values in groups) / n
                   for _ in range(10_000))
    interval = (means[250], means[9749])
    return dict(pairs=n, mean_delta=statistics.mean(differences), ci95=interval,
                b_win=sum(x > 0 for x in differences), tie=sum(x == 0 for x in differences),
                b_loss=sum(x < 0 for x in differences),
                conclusion='B_higher' if interval[0] > 0 else 'A_higher' if interval[1] < 0
                else 'not_resolved')


def summarize(pairs, *, candidate=B):
    rules = (A, candidate)
    delta_floor, delta_boss, both_entered = (defaultdict(list) for _ in range(3))
    arms = {arm: Counter() for arm in rules}
    common = {arm: Counter() for arm in rules}
    for pair in pairs:
        a, b = (pair['arms'][arm] for arm in rules)
        role = pair['role']
        for arm, row in zip(rules, (a, b)):
            arms[arm][row['boss']] += 1
            arms[arm]['aborted'] += row['status'] == 'aborted'
        if a['terminal_floor'] is not None and b['terminal_floor'] is not None:
            delta_floor[role].append(b['terminal_floor'] - a['terminal_floor'])
        if 'unknown' not in (a['boss'], b['boss']):
            diff = int(b['boss'] == 'pass') - int(a['boss'] == 'pass')
            delta_boss[role].append(diff)
            for arm, row in zip(rules, (a, b)):
                common[arm]['known_passes'] += row['boss'] == 'pass'
            if a['entered_boss'] and b['entered_boss']:
                both_entered[role].append(diff)
                for arm, row in zip(rules, (a, b)):
                    common[arm]['both_entered_passes'] += row['boss'] == 'pass'
    counts = {}
    for arm, c in arms.items():
        counts[arm] = {'pass': c['pass'], 'fail': c['fail'], 'unknown': c['unknown'],
                       'aborted': c['aborted'], 'pass_rate_bounds':
                       [c['pass'] / len(pairs), (c['pass'] + c['unknown']) / len(pairs)],
                       'known_pair_passes': common[arm]['known_passes'],
                       'both_entered_passes': common[arm]['both_entered_passes']}
    return dict(cohort_pairs=len(pairs), arms=counts, terminal_floor=paired_stats(delta_floor),
                act2_boss=paired_stats(delta_boss), act2_boss_both_entered=paired_stats(both_entered))


def run_lane(root, out, cases, core, *, candidate=B):
    os.sched_setaffinity(0, {core})
    signal.signal(signal.SIGINT, agent.request_stop)
    signal.signal(signal.SIGTERM, agent.request_stop)
    collectors = {}
    for arm in (A, candidate):
        output = out / arm
        output.mkdir()
        collectors[arm] = agent.HeadlessCollector(root, str(root / 'tools/start-session.sh'),
            str(root / 'native-bin/battle-engine-worker'), root / 'value-format12.pth',
            ascension=10, value_rule=arm, output_root=output)
    for case in cases:
        for arm in case['order']:
            result = collectors[arm].episode(case['role'], case['seed'])
            agent.save_json(out / arm / f"{case['seed']}.json", result)


def run_phase(root, out, cases, cpus, model_sha, *, candidate=B):
    out.mkdir()
    agent.save_json(out / 'schedule.json', cases)
    children = []
    try:
        for lane, core in enumerate(cpus):
            lane_dir = out / f'lane{lane}'
            lane_dir.mkdir()
            command = [sys.executable, '-m', 'sts_ai_framework.headless.value_ab', '--root', str(root),
                       '--lane', str(lane), '--phase-dir', str(out), '--cpu', str(core),
                       '--candidate', candidate]
            with (lane_dir / 'runner.log').open('x', encoding='utf-8') as log:
                children.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT))
        while any(child.poll() is None for child in children):
            if any(child.poll() not in (None, 0) for child in children):
                break
            time.sleep(1)
        if any(child.poll() != 0 for child in children):
            raise RuntimeError(f'A/B worker failed; see {out}/lane*/runner.log')
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            child.wait()
    pairs = []
    common_policy = None
    for case in cases:
        lane_dir = out / f"lane{case['lane']}"
        rows, starts = {}, {}
        for arm in (A, candidate):
            result = json.loads((lane_dir / arm / f"{case['seed']}.json").read_text(encoding='utf-8'))
            rows[arm], starts[arm], policy = read_attempt(result, case, arm, lane_dir, model_sha,
                                                           root / 'native-bin/battle-engine-worker')
            if policy is not None:
                if common_policy is not None and common_policy != policy:
                    raise ValueError('The arms differed in more than their value rule')
                common_policy = policy
        verified_start = all(start is not None for start in starts.values())
        if verified_start:
            matcher = SeededMatcher()
            matcher.match(starts[A], starts[candidate])
            for key in ('observedKeys', 'act_boss', 'dialogOptions', 'dialogOptionEnabled'):
                matcher.compare(starts[A].get(key), starts[candidate].get(key), key)
        pairs.append({**case, 'start_matched': verified_start, 'arms': rows})
    report = {**summarize(pairs, candidate=candidate), 'pairs': pairs, 'common_policy': common_policy}
    agent.save_json(out / 'comparison.json', report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--model-sha256')
    parser.add_argument('--candidate', choices=CANDIDATES, default=B)
    parser.add_argument('--run', action='store_true', help='Launch smoke and then the frozen comparison; otherwise preflight only')
    parser.add_argument('--lane', type=int, choices=(0, 1), help=argparse.SUPPRESS)
    parser.add_argument('--phase-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--cpu', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = args.root.resolve(strict=True)
    candidate = args.candidate
    if args.lane is not None:
        cases = json.loads((args.phase_dir / 'schedule.json').read_text(encoding='utf-8'))
        if cases != schedule(smoke=args.phase_dir.name == 'smoke', candidate=candidate):
            raise ValueError('A/B schedule changed')
        run_lane(root, args.phase_dir / f'lane{args.lane}', [c for c in cases if c['lane'] == args.lane],
                 args.cpu, candidate=candidate)
        return
    if args.model_sha256 is None:
        parser.error('--model-sha256 from the local .env checkpoint is required')
    check_idle(root)
    cpus = sorted(os.sched_getaffinity(0))[:2]
    if len(cpus) != 2:
        raise RuntimeError('Two single-core lanes are required')
    model_sha = args.model_sha256.lower()
    frozen = frozen_inputs(root, model_sha)
    if not args.run:
        print(json.dumps({'status': 'ready', 'model_sha256': model_sha, 'search': SEARCH,
                          'cpus': cpus, 'rules': [A, candidate]}))
        return
    # Preserve scoped permits even if the supervisor receives SIGTERM.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with lane_lock(root):
        check_idle(root)
        batch = root / 'reports/value-ab' / uuid.uuid4().hex
        batch.mkdir(parents=True)
        print(f'A/B reports: {batch}', flush=True)
        smoke_cases, formal_cases = schedule(True, candidate=candidate), schedule(candidate=candidate)
        agent.save_json(batch / 'manifest.json', {'ascension': 10, 'model_sha256': model_sha,
            'files_sha256': frozen, 'cpus': cpus, 'search': SEARCH, 'rules': [A, candidate],
            'smoke': smoke_cases, 'formal': formal_cases, 'evaluation_only': True})
        with scoped_permits(root, batch.name):
            smoke = run_phase(root, batch / 'smoke', smoke_cases, cpus, model_sha, candidate=candidate)
            if (not all(pair['start_matched'] and all(row['value_decisions'] > 0
                    for row in pair['arms'].values()) for pair in smoke['pairs'])
                    or any(counts['aborted'] == 4 for counts in smoke['arms'].values())):
                raise RuntimeError('Smoke requires four matched starts, scoring in both arms, and a terminal in each arm')
            check_idle(root, own_permits=True)
            if frozen_inputs(root, model_sha) != frozen:
                raise ValueError('Runtime inputs drifted after smoke')
            formal = run_phase(root, batch / 'formal', formal_cases, cpus, model_sha, candidate=candidate)
            if frozen_inputs(root, model_sha) != frozen or formal['common_policy'] != smoke['common_policy']:
                raise ValueError('Runtime or policy drifted during the comparison')
        agent.save_json(batch / 'comparison.json', formal)
        print(json.dumps({k: v for k, v in formal.items() if k not in ('pairs', 'common_policy')}))


if __name__ == '__main__':
    main()
