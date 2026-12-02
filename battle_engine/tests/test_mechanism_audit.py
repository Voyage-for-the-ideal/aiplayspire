"""Regression tests for the 2026-12-02 mechanism audit."""
from copy import deepcopy
import unittest

from battle_engine.worker import Worker
from sts_ai_framework.headless.combat import _private_invariants, _private_match, _stasis_uuids
from sts_ai_framework.headless.state import HeadlessContractError
from sts_ai_framework.tests.test_headless_combat import combat_raw

from .test_headless_batch160_release2 import card
from .test_headless_priority_monsters import EXE, snapshot

END = {'type': 'END'}


def play(index=0, target=-1):
    return {'type': 'CARD', 'card_index': index, 'monster_index': target}


def relic(s, identity, **fields):
    s['player_state']['relics'].append({'relic_id': identity, 'counter': -1, '_private': fields})
    return s['player_state']['relics'][-1]['_private']


def roster(key):
    for i, row in enumerate(key):
        if isinstance(row, list) and row[0:1] == ['logical-source-targets-v1']:
            return key[i + 1:i + 1 + row[1]]
    raise AssertionError('missing logical monster roster')


def collector(move=1, turns=0, ult=False):
    s, boss = snapshot('TheCollector', move, 'UNKNOWN', {
        'TheCollector.turnsTaken': turns, 'TheCollector.ultUsed': ult,
        'TheCollector.initialSpawn': move == 1, 'TheCollector.fireTimer': 0.04})
    boss['creature']['draw_x'] = 1500
    boss['enemy_slots'] = [-1, -1]
    if move != 1:
        s['cur_map_node_state']['monster_data'][:0] = [torch(970), torch(1155)]
        boss['enemy_slots'] = [0, 1]
    return s, boss


def torch(x, hp=40):
    _, m = snapshot('TorchHead', 1, 'ATTACK', {'TorchHead.fireTimer': 0.03},
                    [{'power_id': 'Minion', 'amount': -1}], hp=hp)
    m['creature'].update(draw_x=x, current_health=hp, max_health=40, is_dying=hp == 0)
    m.update(move_history=[1, 1], move_base_damage=7)
    return m


def bronze_orb(count, move, used, held=None):
    powers = [{'power_id': 'Minion', 'amount': -1}]
    if held is not None:
        powers.append({'power_id': 'Stasis', 'amount': -1, 'card': held})
    _, m = snapshot('BronzeOrb', move, 'STRONG_DEBUFF' if move == 3 else 'ATTACK',
                    {'BronzeOrb.count': count, 'BronzeOrb.usedStasis': used}, powers, hp=55)
    m['creature']['draw_x'] = 1140 if count == 0 else 1640
    return m


class AuditPrivateTests(unittest.TestCase):
    def test_torch_head_only_ignores_finite_render_clock(self):
        s, m = snapshot('TorchHead', 1, 'ATTACK', {'TorchHead.fireTimer': 0.03})
        before = _private_invariants(s)
        m['_private']['TorchHead.fireTimer'] = 0.01
        self.assertTrue(_private_match(before, s, END))
        m['_private']['TorchHead.unmapped'] = False
        self.assertFalse(_private_match(before, s, END))
        for malformed in (False, float('inf'), '0.03'):
            m['_private']['TorchHead.fireTimer'] = malformed
            with self.assertRaisesRegex(HeadlessContractError, 'Torch Head'):
                _private_match(before, s, END)


@unittest.skipUnless(EXE.is_file(), 'Build the native worker')
class AuditNativeTests(unittest.TestCase):
    def setUp(self):
        self.worker = Worker(EXE)
        self.addCleanup(self.worker.close)

    def request(self, state, command=None):
        req = {'operation': 'fingerprint', 'snapshot': state}
        if command is not None:
            req.update(operation='predict', command=command)
        return self.worker.execute(req, 2000)

    def supported(self, s, cmd=None):
        r = self.request(s, cmd)
        self.assertTrue(r['supported'], r)
        return r

    def rejected(self, s, field):
        r = self.request(s)
        self.assertFalse(r['supported'], r)
        self.assertIn(field, r['reason'])

    def test_hovering_kite_first_manual_discard_only_and_true_turn_start(self):
        s = combat_raw('THE_SILENT')['combat']['snapshot']
        p = s['player_state']
        p['hand'] = [card('Calculated Gamble', 101, 0), card('Strike_G', 102), card('Defend_G', 103)]
        p['draw_pile'] = [card('Strike_G', i) for i in range(201, 208)]
        flag = relic(s, 'HoveringKite', **{'HoveringKite.triggeredThisTurn': False})
        fresh = self.supported(s)['native_key']
        trigger = self.supported(s, play())
        self.assertEqual(trigger['expected_after']['energy'], 4)
        passive = self.supported(s, END)
        self.assertEqual(passive['expected_after']['energy'], 3)
        flag['HoveringKite.triggeredThisTurn'] = True
        self.assertNotEqual(fresh, self.supported(s)['native_key'])
        self.assertEqual(self.supported(s, play())['expected_after']['energy'], 3)
        self.assertEqual(self.supported(s, END)['expected_native_key'], passive['expected_native_key'])
        flag['HoveringKite.triggeredThisTurn'] = 1
        self.rejected(s, 'HoveringKite.triggeredThisTurn')

    def test_emotion_chip_impulse_uses_mixed_orbs_and_cables(self):
        s = combat_raw('DEFECT')['combat']['snapshot']
        p = s['player_state']
        p.update(max_orbs=4, orbs=[
            {'lookup_key': name, 'passive_amount': passive, 'evoke_amount': evoke}
            for name, passive, evoke in (('Plasma', 1, 2), ('Frost', 2, 5), ('Dark', 6, 6), ('Lightning', 3, 8))
        ])
        relic(s, 'Cables')
        latch = relic(s, 'Emotion Chip', **{'EmotionChip.pulse': False})
        quiet = self.supported(s, END)['expected_after']
        first = self.supported(s)['native_key']
        latch['EmotionChip.pulse'] = True
        self.assertNotEqual(first, self.supported(s)['native_key'])
        impulse = self.supported(s, END)['expected_after']
        self.assertEqual(impulse['energy']-quiet['energy'], 2)
        self.assertEqual(impulse['block']-quiet['block'], 2)
        self.assertEqual(impulse['orbs'][2]['dark']-quiet['orbs'][2]['dark'], 6)
        self.assertEqual(quiet['monsters'][0]['hp']-impulse['monsters'][0]['hp'], 3)
        latch.clear()
        self.rejected(s, 'EmotionChip.pulse')

    def test_emotion_chip_checks_actual_hp_loss_not_damage_attempts(self):
        s = combat_raw('DEFECT')['combat']['snapshot']
        p = s['player_state']
        p.update(max_orbs=1, orbs=[{'lookup_key': 'Frost', 'passive_amount': 2, 'evoke_amount': 5}])
        p['hand'] = [card('Regret', 101, -2)]
        relic(s, 'Emotion Chip', **{'EmotionChip.pulse': False})
        hurt = self.supported(s, END)['expected_after']
        self.assertEqual(hurt['hp'], p['creature']['current_health'] - 1)
        self.assertEqual(hurt['block'], 2)
        negated = deepcopy(s)
        q = negated['player_state']
        q['creature']['powers'] = [{'power_id': 'Buffer', 'amount': 1}]
        buffered = self.supported(negated, END)['expected_after']
        self.assertEqual((buffered['hp'], buffered['block']), (p['creature']['current_health'], 0))
        q['creature']['powers'] = []
        relic(negated, 'TungstenRod')
        reduced = self.supported(negated, END)['expected_after']
        self.assertEqual((reduced['hp'], reduced['block']), (p['creature']['current_health'], 0))

    def test_collector_buff_uses_a9_block_threshold_not_a4_strength_threshold(self):
        s, _ = collector(3, turns=2)
        for asc, block in ((3, 15), (4, 15), (5, 15), (8, 15), (9, 18), (18, 18), (19, 23)):
            with self.subTest(ascension=asc):
                s['ascension_level'] = asc
                result = self.supported(s, END)
                boss = next(row for row in result['expected_after']['monsters'] if row['id'] == 'TheCollector')
                self.assertEqual(block, boss['block'])

    def test_collector_curse_uses_a19_threshold_and_updates_independent_counter(self):
        s, boss = collector(4, turns=3)
        for asc, layers in ((18, 3), (19, 5)):
            s['ascension_level'] = asc
            r = self.supported(s, END)
            self.assertEqual([row for row in r['expected_native_key'] if isinstance(row, list) and len(row) == 2],
                             [[3, layers], [5, layers], [6, layers]])
            self.assertEqual(roster(r['expected_native_key'])[-1][27], (4 << 2) | 2)
        boss['_private']['TheCollector.ultUsed'] = True
        self.rejected(s, 'TheCollector')

    def test_collector_summons_then_reuses_exact_slot_without_losing_old_corpse(self):
        s, _ = collector()
        r = self.supported(s, END)
        self.assertEqual([m['id'] for m in r['expected_after']['monsters']], ['TorchHead', 'TorchHead', 'TheCollector'])
        self.assertEqual(r['expected_exact_rng']['monster_hp']['counter'], s['rng_state']['monster_hp_rng_counter']+4)
        self.assertEqual(r['expected_exact_rng']['ai']['counter'], s['rng_state']['ai_rng_counter']+3)
        self.assertEqual(roster(r['expected_native_key'])[-1][27], 4)
        s, boss = collector(5, turns=5, ult=True)
        rows = s['cur_map_node_state']['monster_data']
        rows[0] = torch(970, 0)
        r = self.supported(s, END)
        self.assertEqual([m['id'] for m in r['expected_after']['monsters']],
                         ['TorchHead', 'TorchHead', 'TorchHead', 'TheCollector'])
        self.assertEqual([m['hp'] > 0 for m in r['expected_after']['monsters']], [True, False, True, True])
        boss['enemy_slots'] = [1, 0]
        self.rejected(s, 'TheCollector.enemySlots')

    def test_time_eater_latches_on_roll_before_haste_executes(self):
        s, m = snapshot('TimeEater', 3, 'DEFEND_BUFF', {'TimeEater.firstTurn': True, 'TimeEater.usedHaste': False},
                        [{'power_id': 'Time Warp', 'amount': 0}], hp=35)
        self.assertEqual(roster(self.supported(s)['native_key'])[0][27], 2)
        r = self.supported(s, END)
        haste = roster(r['expected_native_key'])[0]
        self.assertEqual(haste[27], 1)
        self.assertEqual(haste[2], 35)
        self.assertEqual(r['expected_exact_rng']['ai']['counter'], s['rng_state']['ai_rng_counter']+1)
        m.update(next_move=5, move_history=[3, 5], intent_name='BUFF')
        m['_private'].update({'TimeEater.firstTurn': False, 'TimeEater.usedHaste': True})
        self.assertEqual(roster(self.supported(s)['native_key'])[0][8], haste[8])
        r = self.supported(s, END)
        self.assertEqual(roster(r['expected_native_key'])[0][2], 40)
        self.assertEqual(roster(r['expected_native_key'])[0][27], 1)
        m['_private']['TimeEater.usedHaste'] = False
        self.rejected(s, 'TimeEater.usedHaste')

    def test_duo_flips_independently_and_single_deca_gets_a19_plating(self):
        s, deca = snapshot('Deca', 2, 'DEFEND_BUFF', {'Deca.isAttacking': False})
        _, donu = snapshot('Donu', 0, 'ATTACK', {'Donu.isAttacking': True})
        s['cur_map_node_state']['monster_data'].append(donu)
        s['ascension_level'] = 19
        paired = self.supported(s, END)
        self.assertEqual([m[27] for m in roster(paired['expected_native_key'])], [1, 0])
        self.assertEqual([m[18] for m in roster(paired['expected_native_key'])], [3, 3])
        self.assertEqual(paired['expected_exact_rng']['ai']['counter'], s['rng_state']['ai_rng_counter']+2)
        donu['creature'].update(current_health=0, is_dead=True)
        single = self.supported(s, END)
        self.assertEqual([m[18] for m in roster(single['expected_native_key'])], [3])
        deca['_private']['Deca.isAttacking'] = True
        self.rejected(s, 'Deca.isAttacking')

    def test_act_four_per_enemy_counters_and_heart_buff_count(self):
        s, shield = snapshot('SpireShield', 1, 'ATTACK_DEBUFF', {'SpireShield.moveCount': 1})
        _, spear = snapshot('SpireSpear', 1, 'ATTACK_DEBUFF', {'SpireSpear.moveCount': 1})
        s['cur_map_node_state']['monster_data'].append(spear)
        ends = self.supported(s, END)
        self.assertEqual([m[27] for m in roster(ends['expected_native_key'])], [2, 2])
        self.assertEqual(ends['expected_exact_rng']['ai']['counter'], s['rng_state']['ai_rng_counter']+2)
        shield['_private']['SpireShield.moveCount'] = 3
        self.rejected(s, 'SpireShield.moveCount')
        s, heart = snapshot('CorruptHeart', 4, 'BUFF', {'CorruptHeart.moveCount': 3,
                             'CorruptHeart.buffCount': 1, 'CorruptHeart.isFirstMove': False})
        r = self.supported(s, END)
        self.assertEqual(roster(r['expected_native_key'])[0][27], 4)
        self.assertEqual(roster(r['expected_native_key'])[0][-1], 2)
        s['player_state'].update(chosen_class_name='WATCHER', hand=[card('Vault', 101, 3)])
        skipped = self.supported(s, play())
        self.assertEqual(roster(skipped['expected_native_key'])[0][27], 3)
        self.assertEqual(roster(skipped['expected_native_key'])[0][-1], 1)
        self.assertEqual(skipped['expected_exact_rng']['ai'], s['_headless_rng']['streams']['ai'])
        heart['_private']['CorruptHeart.buffCount'] = True
        self.rejected(s, 'CorruptHeart.buffCount')

    def test_spire_guard_back_attack_and_a18_burn_order(self):
        s, shield = snapshot('SpireShield', 1, 'ATTACK_DEBUFF', {'SpireShield.moveCount': 1},
                             [{'power_id': 'BackAttack', 'amount': -1}])
        _, spear = snapshot('SpireSpear', 1, 'ATTACK_DEBUFF', {'SpireSpear.moveCount': 1})
        s['cur_map_node_state']['monster_data'].append(spear)
        s['ascension_level'] = 19
        p = s['player_state']
        p['creature'].update(flip_horizontal=False, powers=[{'power_id': 'Surrounded', 'amount': -1}])
        p['draw_pile'] = [card('Defend_R', i) for i in range(101, 107)]
        right = self.supported(s, END)
        self.assertEqual([c['id'] for c in right['expected_after']['hand'][:2]], ['Burn', 'Burn'])
        self.assertEqual(right['expected_card_uuids']['hand'][:2], [None, None])
        self.assertEqual(right['expected_exact_rng']['card_random'], s['_headless_rng']['streams']['card_random'])
        p['creature']['flip_horizontal'] = True
        left = self.supported(s, END)
        self.assertEqual(left['expected_after']['hp']-right['expected_after']['hp'], 1)
        shield['creature']['powers'][0]['amount'] = 1
        self.rejected(s, 'BackAttack')

    def test_both_orbs_hold_uuid_separately_and_return_the_right_card(self):
        s, automaton = snapshot('BronzeAutomaton', 1, 'ATTACK', {'BronzeAutomaton.numTurns': 1})
        automaton['creature']['draw_x'] = 1390
        s['turn'] = 2
        automaton['move_history'] = [4, 1]
        left, right = card('Defend_R', 101), card('Strike_R', 102)
        l, r = bronze_orb(0, 1, True, left), bronze_orb(1, 1, True, right)
        l['creature']['current_health'] = 1
        s['cur_map_node_state']['monster_data'] = [l, automaton, r]
        self.assertEqual(_stasis_uuids(s), {'0': left['uuid'], '2': right['uuid']})
        predicted = self.supported(s, play(target=0))
        self.assertIn(left['uuid'], predicted['expected_card_uuids']['hand'])
        self.assertEqual(predicted['expected_stasis_uuids'], {'2': right['uuid']})

        p = s['player_state']
        p['hand'] = [card('Defend_R', 201 + i) for i in range(10)]
        p['potions'] = [{'id': 'Fire Potion', 'slot': 0}]
        potion = {'type': 'POTION', 'potion_index': 0, 'monster_index': 0}
        returned = self.supported(s, potion)
        self.assertIn(left['uuid'], returned['expected_card_uuids']['discard_pile'])
        self.assertNotIn(left['uuid'], returned['expected_card_uuids']['hand'])
        r['creature']['powers'][1]['card']['uuid'] = left['uuid']
        self.rejected(s, 'StasisPower.card.uuid')

    def test_selected_stasis_is_latched_and_executes_against_the_draw_pile(self):
        s, m = snapshot('BronzeOrb', 3, 'STRONG_DEBUFF', {'BronzeOrb.count': 0, 'BronzeOrb.usedStasis': True})
        p = s['player_state']
        rare = card('Offering', 101, 0)
        p['draw_pile'] = [card('Strike_R', 102), rare]
        r = self.supported(s, END)
        self.assertEqual(r['expected_stasis_uuids'], {'0': rare['uuid']})
        self.assertEqual(r['expected_exact_rng']['card_random']['counter'], s['rng_state']['card_random_rng_counter']+1)
        self.assertEqual(roster(r['expected_native_key'])[0][27], 1)
        m['_private']['BronzeOrb.usedStasis'] = False
        self.rejected(s, 'BronzeOrb.usedStasis')
