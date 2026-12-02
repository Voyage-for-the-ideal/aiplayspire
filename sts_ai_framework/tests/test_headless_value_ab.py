import gzip
import json
from pathlib import Path
import tempfile
import unittest
from collections import Counter
from unittest.mock import patch

from sts_ai_framework.headless import value_ab as ab


def boss(**changes):
    return {**dict(act=2, room='MonsterRoomBoss', roomPhase='COMBAT', floor=33,
                   player={'hp': 20}, phase='PLAYER_TURN'), **changes}


class ValueABTest(unittest.TestCase):
    def test_busy_server_rejects_a1_without_opening_permits(self):
        units = 'headless-spire-state.service loaded active running\nheadless-a1-1200-lane0.service loaded active running\n'
        with tempfile.TemporaryDirectory() as directory, patch.object(ab.subprocess, 'check_output', return_value=units):
            root = Path(directory)
            with self.assertRaisesRegex(RuntimeError, 'headless-a1-1200-lane0'):
                ab.check_idle(root)
            self.assertEqual(list(root.iterdir()), [])

    def test_frozen_schedule_balances_roles_cores_and_order(self):
        main, smoke = ab.schedule(), ab.schedule(True)
        self.assertEqual(len({c['seed'] for c in main + smoke}), 84)
        self.assertEqual(len(smoke), 4)
        blocks = Counter((c['role'], c['lane'], tuple(c['order'])) for c in main)
        self.assertEqual(list(blocks.values()), [5] * 16)

    def test_v2_changes_only_the_candidate_arm(self):
        candidate = 'reach34-v2'
        for smoke in (False, True):
            old, new = ab.schedule(smoke), ab.schedule(smoke, candidate=candidate)
            self.assertEqual(len(old), len(new))
            for before, after in zip(old, new):
                self.assertEqual(after, {**before, 'order': [candidate if a == ab.B else a for a in before['order']]})
        result = dict(boss='pass', terminal_floor=35, entered_boss=True, status='complete')
        comparison = ab.summarize([{'role': 'IRONCLAD', 'arms': {ab.A: result, candidate: result}}],
                                  candidate=candidate)
        self.assertEqual(set(comparison['arms']), {ab.A, candidate})
        self.assertEqual(comparison['terminal_floor']['mean_delta'], 0)

    def test_win_requires_boss_identity_verified_effect_and_survival(self):
        before = boss()
        after = boss(combat_receipt=dict(room_class='MonsterRoomBoss', battle_over=True,
                         room_phase='COMPLETE', active_monsters=0, player_dead=False))
        self.assertTrue(ab.boss_win(before, after, 'APPLIED'))
        self.assertFalse(ab.boss_win(before, after, 'UNVERIFIED'))
        self.assertFalse(ab.boss_win(before, {**after, 'player': {'hp': 0}}, 'APPLIED'))
        self.assertFalse(ab.boss_win(before, {**after, 'room': 'TreasureRoomBoss'}, 'APPLIED'))
        self.assertFalse(ab.boss_win({**before, 'act': 1}, {**after, 'act': 1}, 'APPLIED'))

    def test_a_censored_verified_win_still_counts_but_floor_is_not_terminal(self):
        case = ab.schedule(True)[0]
        header = dict(role=case['role'], seed=case['seed'], policy={
            'ascension': 10, 'value_rule': ab.B, 'model_sha256': 'model',
            'combat_search_settings': ab.SEARCH, 'attempt_id': 'attempt'})
        start = dict(type='observation', state=dict(floor=0, act=1, room='NeowRoom'))
        transition = dict(type='transition', effect='APPLIED',
                          policy={'policy': 'format12-post-action-value'})
        before = dict(type='observation', state=boss())
        after = dict(type='observation', state=boss(combat_receipt={
            'room_class': 'MonsterRoomBoss', 'battle_over': True, 'room_phase': 'COMPLETE',
            'active_monsters': 0, 'player_dead': False}))
        footer = dict(type='footer', last_floor=33, terminal=None)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episodes = root / ab.B / 'episodes'
            episodes.mkdir(parents=True)
            path = episodes / 'censored.jsonl.gz'
            result = dict(path=str(path), status='aborted', final_chain='chain', attempt_id='attempt')
            for did_win in (True, False):
                events = [dict(type='header', **header), start, transition, before]
                if did_win:
                    events.extend([transition, after])
                with gzip.open(path, 'wt', encoding='utf-8') as file:
                    for event in [*events, footer]:
                        file.write(json.dumps({'record': event}) + '\n')
                result['sha256'] = ab.sha(path)
                with patch.object(ab, 'verify_replay', return_value={'status': 'aborted', 'final_chain': 'chain'}):
                    row, _, _ = ab.read_attempt(result, case, ab.B, root, 'model', 'worker')
                    with self.assertRaisesRegex(ValueError, 'identity differs'):
                        ab.read_attempt(result, {**case, 'seed': 42}, ab.B, root, 'model', 'worker')
                self.assertEqual(row['boss'], 'pass' if did_win else 'unknown')
                self.assertEqual(row['last_floor'], 33)
                self.assertIsNone(row['terminal_floor'])

    def test_summary_uses_pairs_and_does_not_impute_censored_data(self):
        def row(boss_result, floor=None, entered=True):
            return dict(boss=boss_result, terminal_floor=floor, entered_boss=entered,
                        status='aborted' if floor is None else 'complete')
        pairs = [
            {**c, 'arms': dict(zip(ab.ARMS, arms))}
            for c, arms in zip(ab.schedule(True),
                [(row('fail', 33), row('pass', 51)),
                 (row('fail', 12, False), row('pass')),
                 (row('unknown'), row('pass', 42)),
                 (row('pass', 40), row('fail', 32))])
        ]
        report = ab.summarize(pairs)
        self.assertEqual(report['terminal_floor']['pairs'], 2)
        self.assertEqual(report['terminal_floor']['mean_delta'], 5)
        self.assertEqual(report['act2_boss']['pairs'], 3)
        self.assertAlmostEqual(report['act2_boss']['mean_delta'], 1/3)
        self.assertEqual(report['act2_boss_both_entered']['pairs'], 2)
        self.assertEqual(report['arms'][ab.A]['pass_rate_bounds'], [0.25, 0.5])
        self.assertEqual(report['arms'][ab.B]['both_entered_passes'], 1)
        self.assertEqual(report['arms'][ab.B]['aborted'], 1)

    def test_scoped_permits_keep_existing_gate_and_clean_owned_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / 'ALLOW_COLLECTION'
            existing.write_text('other')
            with self.assertRaises(FileExistsError), ab.scoped_permits(root, 'this'):
                self.fail('A second collector got a permit')
            self.assertEqual(existing.read_text(), 'other')
            self.assertFalse((root / 'ALLOW_RUN_SMOKE').exists())
            existing.unlink()
            with self.assertRaisesRegex(RuntimeError, 'failed'), ab.scoped_permits(root, 'this'):
                self.assertTrue(existing.is_file())
                raise RuntimeError('failed')
            self.assertFalse(existing.exists())

    def test_experiment_output_keeps_gate_at_runtime_and_separates_episodes(self):
        from sts_ai_framework.headless.collection import EpisodeWriter
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / 'reports' / 'experiment'
            out.mkdir(parents=True)
            (out / 'ALLOW_COLLECTION').write_text('not the runtime permit')
            with self.assertRaisesRegex(ValueError, 'collection gate'):
                EpisodeWriter(root, role='IRONCLAD', seed=1, policy={}, output_root=out)
            (root / 'ALLOW_COLLECTION').write_text('allowed')
            writer = EpisodeWriter(root, role='IRONCLAD', seed=1, policy={}, output_root=out)
            saved = writer.finish(error='test')
            self.assertEqual(Path(saved['path']).parent, out / 'episodes')
            self.assertFalse((root / 'episodes').exists())


if __name__ == '__main__':
    unittest.main()
