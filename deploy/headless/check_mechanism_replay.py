"""Compare real Java frames from MechanismAuditReplay with the native worker."""
import argparse
from contextlib import closing
import json
from pathlib import Path

from battle_engine.state import projection
from battle_engine.worker import Worker
from sts_ai_framework.headless.combat import (
    MODELLED, _bronze_progress, _normal_card_lineage, _private_invariants, _private_match, _stasis_uuids,
)


def compare(worker, before, after, command):
    predicted = worker.execute({'operation': 'predict', 'snapshot': before, 'command': command}, 2000)
    actual = worker.execute({'operation': 'fingerprint', 'snapshot': after}, 2000)
    if not predicted['supported'] or not actual['supported']:
        raise AssertionError({'predict': predicted.get('reason'), 'fingerprint': actual.get('reason')})
    streams = after['_headless_rng']['streams']
    bronze_ok, bronze_birth = _bronze_progress(before, after)
    checks = {
        'projection': predicted['expected_after'] == projection(after) == actual['projection'],
        'native_key': predicted['expected_native_key'] == actual['native_key'],
        'rng': predicted['expected_exact_rng'] == actual['exact_rng'] == {k: streams[k] for k in MODELLED},
        'other_rng': predicted['unmodelled_rng'] == {k: v for k, v in streams.items() if k not in MODELLED},
        'uuid': _normal_card_lineage(before, after, predicted['expected_card_uuids']),
        'stasis': _stasis_uuids(after) == predicted.get('expected_stasis_uuids', {}),
        'private': bronze_ok and _private_match(_private_invariants(before), after, command, bronze_birth=bronze_birth),
    }
    if not all(checks.values()):
        pro = projection(after)
        forecast = predicted['expected_after']
        raise AssertionError({
            'checks': checks,
            'projection_diffs': {k: [forecast[k], pro[k]] for k in pro if forecast[k] != pro[k]},
            'key_diffs': [(i, a, b) for i, (a, b) in enumerate(zip(
                predicted['expected_native_key'], actual['native_key'])) if a != b][:6],
        })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', required=True, type=Path)
    parser.add_argument('traces', nargs='+', type=Path)
    args = parser.parse_args()
    errors = []
    with closing(Worker(args.worker)) as worker:
        for trace in args.traces:
            data = json.loads(trace.read_text(encoding='utf-8'))
            frames = [entry['combat']['snapshot'] for entry in data['frames']]
            for before, after, command in zip(frames[:-1], frames[1:], data['commands'], strict=True):
                try:
                    compare(worker, before, after, command)
                except AssertionError as e:
                    errors.append(f"{trace.stem} turn {before['turn']}: {e}")
            print(trace.stem, len(frames) - 1, 'real Java transitions checked')
    if errors:
        raise SystemExit('\n'.join(errors))


if __name__ == '__main__':
    main()
