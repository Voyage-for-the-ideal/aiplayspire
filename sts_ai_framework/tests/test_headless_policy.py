import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sts_ai_framework.headless.policy import HeadlessValuePolicy
from sts_ai_framework.headless.interaction import IroncladInteractionBridge, verify_effect
from sts_ai_framework.tests.test_headless_interaction import pick, reward, card, event, we_meet
from sts_ai_framework.tests.test_structured_events import mind_bloom_event


class HeadlessPolicyTest(unittest.TestCase):
    def policy(self):
        policy = HeadlessValuePolicy.__new__(HeadlessValuePolicy)
        policy._skipped_rewards = set(); policy._match_memory = {}
        policy.engine = SimpleNamespace(_apply_choice=lambda state, action: action,
                                        evaluate_state=lambda action: int(action.get("action") == "skip"))
        return policy

    def test_declined_reward_is_not_reopened_forever(self):
        policy = self.policy(); bridge = IroncladInteractionBridge()
        source = pick([card()]); before = bridge.observe(source, run_id="run", sequence=1)
        action, _ = policy.choose(before); self.assertEqual(action.native_method, "skipRewardCard")
        source = reward([{"type": "CARD", "card_uuids": [card()["uuid"]]}])
        frame = bridge.observe(source, run_id="run", sequence=2)
        action, _ = policy.choose(frame); self.assertEqual(action.native_method, "proceed")
        source["interaction"]["rewards"][0]["card_uuids"] = ["00000000-0000-0000-0000-000000000009"]
        frame = bridge.observe(source, run_id="run", sequence=3)
        action, _ = policy.choose(frame); self.assertEqual(action.native_method, "openCardReward")

    def test_reward_decline_memory_is_scoped_to_episode(self):
        policy = self.policy(); policy._skipped_rewards.add(("old", (card()["uuid"],)))
        source = reward([{"type": "CARD", "card_uuids": [card()["uuid"]]}])
        frame = IroncladInteractionBridge().observe(source, run_id="new", sequence=1)
        action, _ = policy.choose(frame); self.assertEqual(action.native_method, "openCardReward")

    def test_episode_start_clears_visible_memory(self):
        policy = self.policy(); policy._skipped_rewards.add(('old', ('uuid',)))
        policy._match_memory[('old', 1, 8)] = {0:'Strike_R'}
        policy.begin_episode()
        self.assertEqual(policy._skipped_rewards, set()); self.assertEqual(policy._match_memory, {})

    def test_library_uses_precomputed_offers_before_opening_grid(self):
        source = event(
            effects=[{"type": "choose_generated_card", "count": 1,
                      "card_ids": [f"card-{i}" for i in range(20)]}],
            phase="0", followup="GENERATED_CARD_GRID", kind="CARD_REWARD",
        )
        view = source["interaction"]["event"]
        view.update(id="The Library", class_name="TheLibrary", decision_kind="COMPLEX")
        heal = event(effects=[{"type": "gain_hp", "amount": 20}])["interaction"]["event"]["choices"][0]
        view["choices"].append(dict(heal, button_index=1, action_index=1))
        frame = IroncladInteractionBridge().observe(source, run_id="run", sequence=1)
        policy = self.policy()
        policy.engine.evaluate_state = lambda c: sum(
            20 if e["type"] == "gain_hp" else 30 * (e["card_id"] == "card-13")
            for e in c["effects"]
        )
        action, meta = policy.choose(frame)
        self.assertEqual((0,), action.native_args)
        self.assertEqual(30, meta["score"])

    def test_mind_bloom_rule_maps_native_button_and_preserves_value_scoring_at_boundaries(self):
        for floor, hp, disabled, expected_button, expected_index, uses_rule in [
            (40, 9, None, 0, 0, True),
            (42, 7, None, 2, 2, True),
            (42, 7, 0, 2, 1, True),
            (42, 7, 2, 0, 0, False),
            (42, 8, None, 2, 2, False),
            (41, 7, None, 2, 2, False),
        ]:
            with self.subTest(floor=floor, hp=hp, disabled=disabled):
                source = event()
                source.update(floor=floor, act=3)
                source["player"].update(hp=hp, maxHp=80)
                menu = mind_bloom_event(floor)
                if disabled is not None:
                    menu["choices"][disabled].update(enabled=False, action_index=None)
                    for index, choice in enumerate(c for c in menu["choices"] if c["enabled"]):
                        choice["action_index"] = index
                source["interaction"]["event"] = menu
                frame = IroncladInteractionBridge().observe(source, run_id="run", sequence=1)
                policy = self.policy()
                policy.engine.evaluate_state = Mock(side_effect=lambda c: int(
                    any(e["type"] in ("gain_gold", "full_heal") for e in c["effects"])
                ))
                action, meta = policy.choose(frame)
                self.assertEqual("chooseDialogOption", action.native_method)
                self.assertEqual((expected_button,), action.native_args)
                self.assertEqual(expected_index, action.api_action.choice_index)
                if uses_rule:
                    self.assertEqual("mind_bloom_hp_floor", meta["policy"])
                    policy.engine.evaluate_state.assert_not_called()
                else:
                    self.assertEqual("format12-post-action-value", meta["policy"])
                    self.assertTrue(policy.engine.evaluate_state.called)

    def test_mind_bloom_heal_is_confirmed_when_omamori_blocks_doubt(self):
        from sts_ai_framework.tests.test_headless_flow import enrich

        source = event()
        source.update(floor=42, act=3, room="EventRoom", roomPhase="EVENT", seed=1,
                      runMode={"is_daily": False, "is_endless": False, "is_trial": False,
                               "is_beta": False, "chose_seed": True, "special_seed": None})
        enrich(source, event_class="MindBloom")
        source["interaction"].update(event=mind_bloom_event(42), event_transitions={})
        source["player"].update(hp=7, maxHp=80, relics=[{"id": "Omamori", "name": "Omamori", "counter": 1}])
        after = copy.deepcopy(source)
        leave = event(effects=[], phase="LEAVE", followup="MAP", kind="CONTINUE")["interaction"]["event"]
        after["interaction"]["event"] = dict(leave, id="MindBloom", class_name="MindBloom", decision_kind="FORCED")
        after["player"]["hp"] = 80
        after["player"]["relics"][0]["counter"] = 0

        bridge = IroncladInteractionBridge()
        before = bridge.observe(source, run_id="run", sequence=1)
        action, _ = self.policy().choose(before)
        plan = bridge.prepare(before, action.api_action)
        self.assertEqual((2,), plan.action.native_args)
        self.assertEqual("APPLIED", verify_effect(plan, bridge.observe(after, run_id="run", sequence=2)).status)
        after["player"]["relics"][0]["counter"] = 1
        self.assertEqual("UNVERIFIED", verify_effect(plan, bridge.observe(after, run_id="run", sequence=3)).status)

    def test_we_meet_again_multiple_costs_follow_existing_event_dispatch(self):
        frame=IroncladInteractionBridge().observe(we_meet(),run_id='run',sequence=1)
        kinds=('lose_potion','lose_gold','remove_card',None)
        for selected in range(4):
            with self.subTest(selected=selected):
                policy=self.policy();seen=[]
                def apply(state,action):
                    seen.append(copy.deepcopy(action))
                    return action
                def evaluate(action):
                    effects=action['effects']
                    first=effects[0]['type'] if effects else None
                    return int(first==kinds[selected])
                policy.engine=SimpleNamespace(_apply_choice=apply,evaluate_state=evaluate)
                action,meta=policy.choose(frame)
                self.assertEqual(action.native_method,'chooseDialogOption')
                self.assertEqual(action.native_args,(selected,))
                self.assertEqual(meta['policy'],'format12-post-action-value')
                self.assertEqual(len(seen),4)
                self.assertTrue(all(a['action']=='composite_event' for a in seen))

    def test_we_meet_again_value_simulation_removes_the_selected_upgraded_instance(self):
        frame=IroncladInteractionBridge().observe(we_meet(),run_id='run',sequence=1)
        policy=self.policy();seen=[]
        def apply(state,action):
            result=copy.deepcopy(state)
            for effect in action['effects']:
                if effect['type']=='lose_gold':result['gold']-=effect['amount']
                elif effect['type']=='remove_card':result['deck'].remove(effect['card_id'])
            seen.append(result)
            return result
        policy.engine=SimpleNamespace(_apply_choice=apply,evaluate_state=lambda state:-len(state['deck']))
        action,_=policy.choose(frame)
        self.assertEqual(action.native_args,(2,))
        self.assertEqual(seen[2]['deck'],['Searing Blow'])
        self.assertEqual(frame.state.deck[1].reference,'Searing Blow+1')

    def test_we_meet_again_disabled_costs_keep_native_indices_without_new_candidates(self):
        source=we_meet();costs=source['interaction']['we_meet_again']['costs']
        costs.pop('0');costs.pop('2')
        source['player']['potions']=[{'id':'Potion Slot','name':'slot','empty':True,'targetRequired':False}]
        source['player']['masterDeck']=[card(1,id='Strike_R',rarity='BASIC',timesUpgraded=0)]
        choices=source['interaction']['event']['choices']
        for i in (0,2):choices[i].update(enabled=False,action_index=None)
        choices[1]['action_index']=0;choices[3]['action_index']=1
        frame=IroncladInteractionBridge().observe(source,run_id='run',sequence=1)
        self.assertEqual([a.native_args for a in frame.actions],[(1,),(3,)])
        policy=self.policy();seen=[]
        policy.engine=SimpleNamespace(_apply_choice=lambda state,action:seen.append(action) or action,
                                      evaluate_state=lambda action:int(bool(action['effects'])))
        action,_=policy.choose(frame)
        self.assertEqual(action.native_args,(1,))
        self.assertEqual(action.api_action.choice_index,0)
        self.assertEqual(len(seen),2)
