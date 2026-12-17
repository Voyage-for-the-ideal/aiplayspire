"""Offline native-combat planning/verification; no client, worker, or executor."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import math
import re
from uuid import UUID

from battle_engine.state import projection, context
from battle_engine.state_keys import has_state_key, matching_state_keys
from .state import HeadlessStateMapper, HeadlessContractError, _int, _text
from ..models import GameAction, GameState

SCHEMA = "headless-combat-v1"
RNG_POLICY = "headless-b354a9ee-v1"
STREAMS = ("monster", "map", "event", "merchant", "card", "treasure", "relic", "potion", "monster_hp", "ai", "shuffle", "card_random", "misc", "headless")
MODELLED = ("ai", "card_random", "misc", "monster_hp", "potion", "shuffle", "card", "headless")


def _json(v): return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_rng(snapshot):
    r = snapshot.get("_headless_rng")
    if snapshot.get("_engine") != "headless" or not isinstance(r, dict) or r.get("schema") != "headless-rng-v1" or r.get("policy") != RNG_POLICY:
        raise HeadlessContractError("Missing exact headless RNG policy")
    if set(r.get("streams", {})) != set(STREAMS): raise HeadlessContractError("Expected 14 exact run RNG streams")
    for name, stream in [*r["streams"].items(), ("math", r.get("math", {}))]:
        for word in ("state0", "state1"):
            if not isinstance(stream.get(word), str) or re.fullmatch("[0-9a-f]{16}", stream[word]) is None:
                raise HeadlessContractError("RNG words must be fixed-width hexadecimal strings")
        if int(stream["state0"], 16) | int(stream["state1"], 16) == 0: raise HeadlessContractError("Zero RNG state")
        if name != "math":
            count = _int(stream.get("counter"), "rng counter", 0, 10000000)
            if _int(snapshot["rng_state"].get(name + "_rng_counter"), "counter alias", 0, 10000000) != count: raise HeadlessContractError("RNG counter mismatch")
    return r


def _api(command):
    kind = command.get("type")
    if kind == "END": return {"type": "end_turn"}
    if kind == "HAND_SELECT_CONFIRM": return {"type": "proceed"}
    if kind in ("HAND_SELECT","GRID_SELECT"): return {"type": "choose", "choice_index": _int(command.get("card_index"), "selection index", 0)}
    if kind not in ("CARD", "POTION"): raise HeadlessContractError("Unsupported native combat command")
    index_name = "card_index" if kind == "CARD" else "potion_index"
    index = _int(command.get(index_name), index_name, 0)
    target = _int(command.get("monster_index"), "monster index", -1)
    result = {"type": "play" if kind == "CARD" else "potion", index_name: index}
    if target >= 0: result["target_index"] = target
    return result


def is_gambler_selection(raw):
    snapshot=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and snapshot.get('screen_name')=='HAND_SELECT'
            and snapshot.get('hand_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.GamblingChipActionState')


def is_liquid_selection(raw):
    snapshot=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and snapshot.get('screen_name')=='GRID'
            and snapshot.get('grid_card_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.BetterDiscardPileToHandActionState')


def is_fetch_selection(raw):
    s=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and s.get('screen_name')=='GRID'
            and s.get('grid_card_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.FetchCardGridActionState')


def is_headbutt_selection(raw):
    snapshot=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and snapshot.get('screen_name')=='GRID'
            and snapshot.get('grid_card_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.DiscardPileToTopOfDeckActionState')


def is_elixir_selection(raw):
    s=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and s.get('screen_name')=='HAND_SELECT'
            and s.get('hand_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.ElixirExhaustActionState')


def is_single_hand(raw):
    s=raw.get('combat',{}).get('snapshot',{})
    return (raw.get('phase')=='CARD_SELECT' and s.get('screen_name')=='HAND_SELECT' and
            s.get('hand_select_screen_state',{}).get('current_action_state',{}).get('state_class')=='savestate.actions.SingleHandActionState')


def is_native_combat_selection(raw): return is_single_hand(raw) or is_fetch_selection(raw) or is_gambler_selection(raw) or is_elixir_selection(raw) or is_liquid_selection(raw) or is_headbutt_selection(raw)


def _liquid_potion(snapshot,command):
    return (command.get('type')=='POTION' and snapshot['player_state']['potions'][command['potion_index']]['id']=='LiquidMemories')


def _selection_queue(view,allow_wait,expect_heal=False,*,opening_player=None):
    queue=view.get('action_queue')
    if not isinstance(queue,list) or len(queue)>(6 if opening_player else 3) or view.get('card_queue_state')!=[]:
        raise HeadlessContractError('Unexpected executable selection continuation')
    refresh=wait=heal=False
    tongs=False; plasma_slots=set()
    for action in queue:
        if not isinstance(action,dict): raise HeadlessContractError('Invalid selection continuation row')
        kind=action.get('state_class')
        if kind=='savestate.actions.HandCheckActionState':
            state=action.get('state',{})
            if (refresh or wait or not isinstance(state,dict) or type(state.get('owner_index')) is not int
                    or state['owner_index']!=-1 or state.get('derived_refresh') is not True):
                raise HeadlessContractError('Invalid derived hand refresh')
            refresh=True
        elif kind=='savestate.actions.OrnithopterHealActionState':
            s=action.get('state')
            if (not refresh or wait or heal or not expect_heal or not isinstance(s,dict)
                    or s!={'source_index':-1,'target_index':-1,'amount':5}
                    or any(type(v) is not int for v in s.values())):
                raise HeadlessContractError('Unexpected Ornithopter heal')
            heal=True
        elif kind=='savestate.actions.WaitActionState':
            if not allow_wait or wait: raise HeadlessContractError('Unexpected selection presentation wait')
            wait=True
        elif kind=='savestate.actions.SelectionWarpedTongsActionState':
            if (opening_player is None or tongs or action.get('state')!={}
                    or not any(r['relic_id']=='WarpedTongs' for r in opening_player['relics'])):
                raise HeadlessContractError('Unexpected Warped Tongs continuation')
            tongs=True
        elif kind=='savestate.actions.SelectionPlasmaEnergyActionState':
            state=action.get('state',{});slot=state.get('orb_slot')
            orbs=opening_player['orbs'] if opening_player is not None else []
            if (type(slot) is not int or not 0<=slot<len(orbs) or slot in plasma_slots
                    or orbs[slot]['lookup_key']!='Plasma' or type(state.get('amount')) is not int
                    or state!={'orb_slot':slot,'amount':orbs[slot]['passive_amount']}):
                raise HeadlessContractError('Unexpected Plasma continuation')
            plasma_slots.add(slot)
        else: raise HeadlessContractError('Unexpected executable selection continuation')
    if heal!=expect_heal:raise HeadlessContractError('Missing Ornithopter heal')


def _gambler_evidence(snapshot, *, elixir=False):
    h=snapshot['hand_select_screen_state'];current=h['current_action_state']
    if elixir:
        if (current.get('state_class')!='savestate.actions.ElixirExhaustActionState'
                or _json(current.get('state'))!=_json({'owner_index':-1,'amount':99,'is_random':False,'any_number':True,'can_pick_zero':True})
                or not h.get('action_queue') or h['action_queue'][0].get('state_class')!='savestate.actions.HandCheckActionState'):
            raise HeadlessContractError('Invalid Elixir exhaust continuation')
    elif current.get('state_class')!='savestate.actions.GamblingChipActionState' or type(current.get('state',{}).get('notchip')) is not bool:
        raise HeadlessContractError('Invalid Gambler selection controls')
    if (h.get('num_cards_to_select')!=99 or h.get('any_number') is not True
            or h.get('can_pick_zero') is not True or h.get('were_cards_retrieved') is not False):
        raise HeadlessContractError('Invalid Gambler selection controls')
    _selection_queue(h,not elixir,(elixir or current['state']['notchip']) and
                     any(r['relic_id']=='Toy Ornithopter' for r in snapshot['player_state']['relics']),
                     opening_player=snapshot['player_state'] if not elixir and not current['state']['notchip'] else None)
    selected=[c['uuid'] for c in h['selected_cards']];remaining=[c['uuid'] for c in snapshot['player_state']['hand']]
    if len(set(selected+remaining))!=len(selected+remaining): raise HeadlessContractError('Duplicate Gambler selection UUID')
    return {'schema':'headless-elixir-selection-v1' if elixir else 'headless-gambler-selection-v1','selected':selected,'remaining':remaining,
            'count':99,'any_number':True,'can_pick_zero':True}


def _liquid_evidence(snapshot):
    view=snapshot['grid_card_select_screen_state'];current=view['current_action_state'];data=current.get('state',{})
    count=_int(data.get('number_of_cards'),'Liquid Memories amount',1,2)
    if (current.get('state_class')!='savestate.actions.BetterDiscardPileToHandActionState'
            or data.get('owner_index')!=-1 or data.get('optional') is not False
            or data.get('set_cost') is not True or data.get('new_cost')!=0 or view.get('num_cards')!=count
            or any(view.get(k) is not False for k in ('any_number','for_clarity','for_upgrade','for_transform','for_purge','confirm_screen_up','is_just_for_confirming'))):
        raise HeadlessContractError('Invalid Liquid Memories controls')
    p=snapshot['player_state'];options=view.get('group_cards');selected=view.get('selected_cards')
    if not isinstance(options,list) or not isinstance(selected,list) or options!=p['discard_pile'] or len(options)<=count or len(selected)>=count:
        raise HeadlessContractError('Liquid Memories discard/partial selection mismatch')
    if count!=(2 if any(r['relic_id']=='SacredBark' for r in p['relics']) else 1):
        raise HeadlessContractError('Liquid Memories potency mismatch')
    ids=[c['uuid'] for c in options];chosen=[c['uuid'] for c in selected]
    if len(set(ids))!=len(ids) or len(set(chosen))!=len(chosen) or any(c not in options for c in selected):
        raise HeadlessContractError('Liquid Memories selected card identity mismatch')
    _selection_queue(view,False,any(r['relic_id']=='Toy Ornithopter' for r in p['relics']))
    return {'schema':'headless-liquid-selection-v1','options':ids,'selected':chosen,'count':count,'new_cost':0}


def _skill_autoplay(s, screen, pending, *, hand=False, random_autoplay=False):
    """Prove that each same-UUID replay is a copy, not a second physical card."""
    p = s['player_state']
    physical = [c for pile in _BATTLE_PILES for c in p[pile]]
    if hand:
        physical += screen['selected_cards'] + screen['current_action_state']['state']['hidden']
    seen = {c['uuid'] for c in physical}
    if len(seen) != len(physical):
        raise HeadlessContractError('Duplicate skill selection pile UUID')

    def same_card(a, b):
        return all(a.get(key) == b.get(key) for key in ('uuid', 'card_id', 'times_upgraded', 'cost', 'misc'))

    original = next((c for c in physical if c['uuid'] == pending['uuid']), None)
    purge = pending.get('purge_on_use', False)
    if (original is not None and (not purge or original.get('purge_on_use') or not same_card(original, pending))
            or original is None and purge and not random_autoplay):
        raise HeadlessContractError('Invalid skill selection replay original')
    seen.add(pending['uuid'])
    cards = screen['card_queue_state']
    if not isinstance(cards, list) or len(cards) > (12 if random_autoplay else 5):
        raise HeadlessContractError('Invalid skill selection autoplay length')
    if not isinstance(p['limbo'], list):
        raise HeadlessContractError('Invalid skill selection limbo')
    limbo = list(p['limbo'])
    if purge and original is not None and pending in limbo:
        limbo.remove(pending)
    bound = []
    for row in cards:
        c = row['card']
        replay, target = row['ignore_energy_total'], row['monster_index']
        if (type(replay) is not bool or row['autoplay_card'] is not True
                or c['dont_trigger_on_use_card'] is not False):
            raise HeadlessContractError('Invalid skill selection autoplay item')
        if replay:
            if (purge and original is None or c['purge_on_use'] is not True
                    or row['random_target'] is not False or type(target) is not int or target != -1
                    or not same_card(c, pending) or c['cost_for_turn'] != pending['cost_for_turn'] or c not in limbo):
                raise HeadlessContractError('Invalid same-instance skill replay')
            limbo.remove(c)
        else:
            if (c['uuid'] in seen or row['random_target'] is not random_autoplay
                    or (target is not None or not (c['purge_on_use'] or c['exhaust']) if random_autoplay else
                        c['purge_on_use'] or type(target) is not int or not 0 <= target < len(s['cur_map_node_state']['monster_data']))):
                raise HeadlessContractError('Invalid skill selection autoplay target/identity')
            seen.add(c['uuid'])
        bound.append((c, replay, target, _int(row['energy_on_use'], 'Skill autoplay energy', 0)))
    if limbo or (any(power['power_id'] == 'DuplicationPower' and power['amount'] == 0 for power in p['creature']['powers'])
                 and not any(replay for _, replay, _, _ in bound)):
        raise HeadlessContractError('Skill replay does not match limbo or spent copy power')
    return bound


def _fetch_evidence(s):
    p=s['player_state'];v=s['grid_card_select_screen_state']
    a=v['current_action_state']['state'];source=a.get('source_card');seek=source=='Seek';omni=source=='Omniscience'
    secret=source in ('Secret Weapon','Secret Technique')
    n=_int(a.get('number_of_cards'),'fetch count',1,2);c=p.get('card_in_use')
    if (not (seek or omni or secret or source=='Hologram') or not isinstance(c,dict) or c.get('card_id')!=source
            or c['times_upgraded'] not in (0,1) or n!=(1+c['times_upgraded'] if seek else 1)
            or a!={'source_card':source,'owner_index':-1,'number_of_cards':n} or v['num_cards']!=n
            or any(v.get(k) is not False for k in ('any_number','for_clarity','for_upgrade','for_transform','for_purge','confirm_screen_up','is_just_for_confirming'))):
        raise HeadlessContractError('Invalid fetch controls')
    pile=p['draw_pile' if seek or omni or secret else 'discard_pile'];group=v['group_cards'];chosen=v['selected_cards']
    ids=[r['uuid'] for r in group];selected=[r['uuid'] for r in chosen]
    if (not secret and len(group)!=len(pile) or len(group)<n+int(not omni) or any(row not in pile for row in group)
            or not (seek or omni or secret) and group!=pile or len(set(ids))!=len(ids)
            or len(selected)>=n or len(set(selected))!=len(selected) or any(row not in group for row in chosen)):
        raise HeadlessContractError('Invalid fetch source pile or selected UUID')
    q=v['action_queue'];intrinsic=seek or omni or c['times_upgraded']==0
    exhaust=intrinsic or any(row['power_id']=='Corruption' for row in p['creature']['powers'])
    purge=c.get('purge_on_use',False)
    if (q!=_skill_selection_queue(p,c,exhaust) or c.get('_private',{})!={}
            or c['exhaust'] is not intrinsic or c.get('dont_trigger_on_use_card')):
        raise HeadlessContractError('Invalid fetch cleanup or pending UUID')
    def view(card):
        return {'uuid':card['uuid'],'id':card['card_id'],'upgrades':card['times_upgraded'],'cost':card['cost'],
                'turn_cost':card['cost_for_turn'],'free':card['free_to_play_once'],'retain':card['retain'],'exhaust':card['exhaust']}
    pending=dict(view(c),exhaust=exhaust)
    if purge:pending['purge']=True
    queued=[]
    for next_card,replay,target,energy in _skill_autoplay(s,v,c,random_autoplay=omni):
        pending_row=dict(view(next_card),purge=next_card['purge_on_use'],energy=energy)
        if replay or not omni:pending_row['target']=target
        queued.append(pending_row)
    evidence={'schema':'headless-fetch-grid-v1','source':source,'options':ids,'selected':selected,'count':n,
              'pending_card':pending}
    if queued:evidence['autoplay_queue']=queued
    return evidence

def _orange_pellets_triggered(player):
    relic=next((row for row in player['relics'] if row['relic_id']=='OrangePellets'),None)
    if relic is None:return False
    private=relic.get('_private',{})
    return all(private.get('OrangePellets.'+kind) is False for kind in ('ATTACK','SKILL','POWER'))


def _skill_selection_queue(player, card, exhaust=False):
    """Bind all known effects and their order around use-card cleanup."""
    queue=[]
    def append(name, **state):
        queue.append({'state_class':'savestate.actions.'+name,'state':state})
    if card['card_id']=='Burning Pact':
        append('SelectionDrawActionState',kind='burning_pact',amount=2+card['times_upgraded'])
    for power in player['creature']['powers']:
        power_id=power['power_id']
        if power_id=='Hex':
            append('SelectionHexActionState',amount=_int(power['amount'],'Hex Dazed count',1))
        elif power_id=='After Image':
            append('SelectionAfterImageActionState',amount=_int(power['amount'],'After Image block',1))
        elif power_id=='Panache' and power['amount']==5:
            append('SelectionPanacheActionState',amount=_int(power['_private']['PanachePower.damage'],'Panache damage',1))
        elif power_id=='DuplicationPower' and power['amount']==0:
            append('RemoveSpecificPowerActionState',ownerIndex=-1,powerId=power_id)
    for row in player['relics']:
        if row['relic_id']=='InkBottle' and row['counter']==0:
            append('SelectionDrawActionState',kind='ink_bottle',amount=1)
        elif row['relic_id']=='OrangePellets' and _orange_pellets_triggered(player):
            append('SelectionOrangePelletsActionState')
        elif row['relic_id']=='Letter Opener' and row['counter']==0:
            append('SelectionLetterOpenerActionState',amount=5)
    append('UseCardActionState',card=card,targetIndex=-2,exhaustCard=exhaust,returnToHand=False,reboundCard=False)
    powers={power['power_id']:power['amount'] for power in player['creature']['powers']}
    if card.get('block',0)>0 and 'NoBlockPower' not in powers and powers.get('Juggernaut',0)>0:
        append('SelectionJuggernautActionState',amount=_int(powers['Juggernaut'],'Juggernaut damage',1))
    return queue


def _native_selection_evidence(snapshot):
    if snapshot['screen_name']=='HAND_SELECT' and snapshot['hand_select_screen_state']['current_action_state']['state_class']=='savestate.actions.SingleHandActionState':
        return _single_hand_evidence(snapshot)
    if snapshot['screen_name']=='HAND_SELECT':return _gambler_evidence(snapshot,elixir=snapshot['hand_select_screen_state']['current_action_state']['state_class']=='savestate.actions.ElixirExhaustActionState')
    if snapshot['grid_card_select_screen_state']['current_action_state']['state_class']=='savestate.actions.FetchCardGridActionState':return _fetch_evidence(snapshot)
    if snapshot['grid_card_select_screen_state']['current_action_state']['state_class']=='savestate.actions.DiscardPileToTopOfDeckActionState':return _headbutt_evidence(snapshot)
    return _liquid_evidence(snapshot)


def _from_havoc(snapshot, card):
    played=snapshot.get('cards_played_this_combat',[])
    return (isinstance(card,dict) and isinstance(played,list) and len(played)>=2
            and all(isinstance(row,dict) for row in played[-2:])
            and isinstance(played[-2].get('card_state'),dict)
            and played[-2]['card_state'].get('card_id')=='Havoc'
            and played[-1].get('card_state')==card)


def _single_hand_evidence(s):
    h=s['hand_select_screen_state'];a=h['current_action_state']['state'];p=s['player_state']
    c=p['card_in_use'];source=a['source'];up=c['times_upgraded'];copies=a['copies']
    forethought=source=='Forethought';any_number=forethought and up==1
    variant=a.get('variant')
    havoc_dual=variant=='havoc_dual_wield'
    havoc_single=variant=='havoc_single_hand'
    havoc=havoc_dual or havoc_single
    purge=c.get('purge_on_use',False)
    powers=p['creature']['powers']
    exhaust=c['exhaust'] or any(power['power_id']=='Corruption' for power in powers) or havoc
    count=99 if any_number else 1
    def fail(tag):
        raise HeadlessContractError('Invalid single-hand source, controls or cleanup: '+tag+
                                    ' source='+str(source)+' variant='+str(variant))
    if (set(a)!={'source','copies','owner_index','hidden'}|({'variant'} if variant else set())
            or variant not in (None,'havoc_dual_wield','havoc_single_hand','echo_recycle_queue','echo_recycle_copy')):
        fail('variant_fields')
    if havoc_dual and (source!='Dual Wield' or purge):
        fail('havoc_owner')
    if havoc_single and purge:
        fail('havoc_owner')
    if havoc and (p.get('limbo')!=[] or not _from_havoc(s,c)):
        fail('havoc_history')
    if source not in ('Armaments','True Grit','Dual Wield','Burning Pact','Forethought','Night Terror','Recycle') or c['card_id']!=source or up not in (0,1):
        fail('source_upgrade')
    if up and source=='Armaments' or not up and source=='True Grit' or a['owner_index']!=-1:
        fail('upgrade_owner')
    if copies!=(3 if source=='Night Terror' else 1+up if source=='Dual Wield' else 1) or h['num_cards_to_select']!=count:
        fail('copies_count')
    if any(h.get(k) is not False for k in ('were_cards_retrieved','up_to')):
        fail('controls')
    if h.get('any_number') is not any_number or h.get('can_pick_zero') is not any_number:
        fail('any_number')
    if c.get('dont_trigger_on_use_card') or c.get('_private'):
        fail('card_flags')
    if h['action_queue']!=_skill_selection_queue(p,c,exhaust):
        fail('action_queue')
    hidden=[x['uuid'] for x in a['hidden']];selected=[x['uuid'] for x in h['selected_cards']];remaining=[x['uuid'] for x in p['hand']]
    autoplay=_skill_autoplay(s,h,c,hand=True)
    if (havoc and autoplay or variant=='echo_recycle_copy' and (not purge or autoplay)
            or variant=='echo_recycle_queue' and (purge or not any(replay for _,replay,_,_ in autoplay))):
        raise HeadlessContractError('Invalid recorded single-hand autoplay variant')
    queued=[]
    for card,replay,target,energy in autoplay:
        queued.append({'uuid':card['uuid'],'id':card['card_id'],'upgrades':card['times_upgraded'],'cost':card['cost'],
                       'turn_cost':card['cost_for_turn'],'free':card['free_to_play_once'],'retain':card['retain'],
                       'target':target,'energy':energy,
                       **({'purge':True} if replay else {})})
    if (len(selected)>(10 if any_number else 1)
            or len(selected)+len(remaining)<(1 if any_number else 2)
            or source in ('True Grit','Burning Pact','Forethought','Night Terror','Recycle') and hidden):
        raise HeadlessContractError('Invalid single-hand UUID lineage')
    return {'schema':'headless-single-hand-v1','remaining':remaining,'hidden':hidden,'selected':selected,'copies':copies,
            'pending_card':{'uuid':c['uuid'],'id':source,'upgrades':up,'cost':c['cost'],'turn_cost':c['cost_for_turn'],
                            'free':c['free_to_play_once'],'retain':c['retain'],'exhaust':exhaust,
                            **({'purge':True} if purge else {})},
            **({'autoplay_queue':queued} if queued else {}),
            **({'count':count,'any_number':any_number} if forethought else {})}


def _headbutt_evidence(snapshot):
    view=snapshot['grid_card_select_screen_state'];p=snapshot['player_state'];current=view['current_action_state']
    if (current.get('state_class')!='savestate.actions.DiscardPileToTopOfDeckActionState'
            or current.get('state')!={'owner_index':-1} or view.get('num_cards')!=1
            or any(view.get(k) is not False for k in ('any_number','for_clarity','for_upgrade','for_transform','for_purge','confirm_screen_up','is_just_for_confirming'))
            or view.get('selected_cards')!=[] or view.get('group_cards')!=p['discard_pile'] or len(p['discard_pile'])<=1
            or not isinstance(view.get('card_queue_state'),list) or not isinstance(p.get('limbo'),list)):
        raise HeadlessContractError('Invalid Headbutt selection controls')
    queue=view.get('action_queue')
    copies=view['card_queue_state'];limbo=p['limbo']
    first=next(iter(snapshot['cur_map_node_state']['monster_data']),None)
    sharp=next((pw for pw in first['creature']['powers'] if pw['power_id']=='Sharp Hide'),None) if first else None
    if not isinstance(queue,list):raise HeadlessContractError('Unexpected Headbutt executable continuation')
    expected=set()
    if sharp is not None:
        if first['creature']['id']!='TheGuardian':raise HeadlessContractError('Invalid pending Headbutt Sharp Hide damage')
        _int(sharp['amount'],'Sharp Hide damage',1);expected.add('sharp')
    powers={pw['power_id']:pw['amount'] for pw in p['creature']['powers']}
    if copies:
        power=next((v for v in p['creature']['powers'] if v['power_id'] in ('Double Tap','DuplicationPower')),None)
        if len(copies)!=1 or power is None or type(power.get('amount')) is not int or power['amount']<0:
            raise HeadlessContractError('Invalid pending Headbutt replay order or Double Tap owner')
        if power['amount']==0:
            expected.add('remove:'+power['power_id'])
    if powers.get('Pen Nib')==1:expected.add('remove:Pen Nib')
    if powers.get('Vigor') is not None:expected.add('remove:Vigor')
    rage=powers.get('Rage',0)
    if rage:_int(rage,'Rage block',1);expected.add('rage')
    panache=next((pw for pw in p['creature']['powers'] if pw['power_id']=='Panache' and pw['amount']==5),None)
    if panache:
        panache_damage=_int(panache.get('_private',{}).get('PanachePower.damage'),'Panache damage',1)
        expected.add('panache')
    relics={row['relic_id']:row for row in p['relics']}
    for relic,key in (('Kunai','kunai'),('Shuriken','shuriken'),('InkBottle','ink'),
                      ('Nunchaku','nunchaku'),('Ornamental Fan','fan')):
        if relic in relics and relics[relic]['counter']==0:expected.add(key)
    if 'Pen Nib' in relics and relics['Pen Nib']['counter']==9 and 'Pen Nib' not in powers:expected.add('penbuff')
    if _orange_pellets_triggered(p):expected.add('pellets')
    seen=set();index=0
    while index<len(queue) and queue[index].get('state_class')!='savestate.actions.UseCardActionState':
        row=queue[index];kind=row.get('state_class');state=row.get('state');key=None
        if kind=='savestate.actions.HeadbuttSharpHideActionState':
            key='sharp';valid=state=={'owner_index':0,'target_index':-1,'amount':sharp['amount']} if sharp else False
        elif kind=='savestate.actions.RemoveSpecificPowerActionState':
            key='remove:'+str(state.get('powerId') if isinstance(state,dict) else None)
            valid=state=={'ownerIndex':-1,'powerId':key[7:]}
        elif kind=='savestate.actions.HeadbuttRageBlockActionState':
            key='rage';valid=state=={'owner_index':-1,'amount':rage}
        elif kind in ('savestate.actions.HeadbuttKunaiActionState','savestate.actions.HeadbuttShurikenActionState'):
            key='kunai' if 'Kunai' in kind else 'shuriken';valid=state=={'owner_index':-1,'amount':1}
        elif kind=='savestate.actions.SelectionDrawActionState':
            key='ink';valid=state=={'kind':'ink_bottle','amount':1}
        elif kind=='savestate.actions.SelectionPanacheActionState':
            key='panache';valid=panache is not None and state=={'amount':panache_damage}
        elif kind=='savestate.actions.SelectionOrangePelletsActionState':
            key='pellets';valid=state=={}
        elif kind=='savestate.actions.HeadbuttNunchakuActionState':
            key='nunchaku';valid=state=={'amount':1}
        elif kind=='savestate.actions.HeadbuttOrnamentalFanActionState':
            key='fan';valid=state=={'amount':4}
        elif kind=='savestate.actions.HeadbuttPenNibActionState':
            key='penbuff';valid=state=={'owner_index':-1,'amount':1}
        else:raise HeadlessContractError('Unexpected Headbutt executable continuation')
        if key not in expected or key in seen or not valid:raise HeadlessContractError('Invalid pending Headbutt followup')
        seen.add(key);index+=1
    if seen!=expected:raise HeadlessContractError('Invalid pending Headbutt followup set')
    queue=queue[index:]
    if not queue or queue[0].get('state_class')!='savestate.actions.UseCardActionState':
        raise HeadlessContractError('Unexpected Headbutt executable continuation')
    data=queue[0].get('state',{});card=p.get('card_in_use')
    variant=data.get('variant')
    havoc=(variant=='havoc_headbutt' and _from_havoc(snapshot,card) and not card.get('purge_on_use')
           and not copies and not limbo)
    if (not isinstance(card,dict) or card.get('card_id')!='Headbutt' or data.get('card')!=card
            or variant not in (None,'havoc_headbutt') or variant=='havoc_headbutt' and not havoc
            or data.get('exhaustCard') is not havoc or data.get('returnToHand') is not False or data.get('reboundCard') is not False
            or card.get('exhaust') is not False or type(card.get('purge_on_use')) is not bool
            or card.get('dont_trigger_on_use_card') is not False or card.get('_private',{})!={}):
        raise HeadlessContractError('Invalid Headbutt cleanup card')
    target=_int(data.get('targetIndex'),'Headbutt source target',0)
    if target>=len(snapshot['cur_map_node_state']['monster_data']):raise HeadlessContractError('Invalid Headbutt cleanup target')
    creature=snapshot['cur_map_node_state']['monster_data'][target]['creature']
    stasis=next((power for power in creature['powers'] if power['power_id']=='Stasis'),None)
    stasis_owner=(creature['id']=='BronzeOrb' and creature['current_health']==0 and creature['is_dying'] is True
                  and creature['half_dead'] is False and stasis is not None)
    stasis_queued=(len(queue)>1 and queue[1].get('state_class')=='savestate.actions.HeadbuttStasisReturnActionState')
    if stasis_owner!=stasis_queued:raise HeadlessContractError('Invalid Headbutt Stasis owner')
    if stasis_queued:
        state=queue[1].get('state',{}); returned=stasis.get('card')
        if (not isinstance(returned,dict) or not isinstance(returned.get('uuid'),str) or not returned['uuid']
                or stasis.get('amount')!=-1 or type(state.get('owner_index')) is not int
                or state!={'owner_index':target,'to_discard':len(p['hand'])==10,'card':returned}
                or type(state.get('to_discard')) is not bool or returned['uuid']==card['uuid']
                or any(c['uuid']==returned['uuid'] for pile in ('hand','draw_pile','discard_pile','exhaust_pile','limbo') for c in p[pile])):
            raise HeadlessContractError('Invalid pending Headbutt Stasis card')
        queue=[queue[0],*queue[2:]]
        if len(queue)==2 and queue[1].get('state',{}).get('kind')!='gremlin_horn':
            raise HeadlessContractError('Unexpected action after Headbutt Stasis return')
    if len(queue)>2:raise HeadlessContractError('Unexpected Headbutt executable continuation')
    if copies:
        item=copies[0];copy=item.get('card',{})
        if (card['purge_on_use'] or copy.get('purge_on_use') is not True or copy.get('dont_trigger_on_use_card') is not False
                or copy.get('exhaust') is not False or limbo!=[copy] or item.get('monster_index')!=target or type(item.get('monster_index')) is not int
                or type(item.get('energy_on_use')) is not int or item['energy_on_use']<0 or item.get('ignore_energy_total') is not True
                or item.get('autoplay_card') is not True or item.get('random_target') is not False
                or any(copy.get(k)!=card[k] for k in ('uuid','card_id','cost','cost_for_turn','times_upgraded','base_damage'))):
            raise HeadlessContractError('Invalid pending Headbutt replay copy or target')
    elif limbo and not (card['purge_on_use'] and limbo==[card]):
        raise HeadlessContractError('Invalid Headbutt limbo state')
    if len(queue)==2:
        tail=queue[1];facts=tail.get('state',{});m=snapshot['cur_map_node_state']['monster_data'][target]
        creature=m['creature']
        powers={pw['power_id']:pw['amount'] for pw in creature['powers']}
        if (tail.get('state_class')!='savestate.actions.HeadbuttMonsterTailState' or type(facts.get('owner_index')) is not int
                or facts['owner_index']!=target or set(facts)!={'owner_index','kind'} or not (
                    facts.get('kind')=='plated_armor_minus_one' and powers.get('Plated Armor',0)>0
                    or facts.get('kind')=='flight_minus_one' and m['creature']['id']=='Byrd' and powers.get('Flight',0)>0
                    or facts.get('kind')=='malleable_block' and powers.get('Malleable',0)>3
                    or facts.get('kind')=='malleable_then_reactive' and m['creature']['id']=='WrithingMass'
                    and powers.get('Malleable',0)>3 and powers.get('Compulsive')==-1
                    or facts.get('kind')=='guardian_defensive_mode' and m['creature']['id']=='TheGuardian'
                    and 'Mode Shift' in powers and powers['Mode Shift']<=0 and m['_private'].get('TheGuardian.closeUpTriggered') is True
                    or facts.get('kind')=='darkling_repeat_regrow' and m['creature']['id']=='Darkling'
                    and m['creature']['current_health']<=0 and m['creature'].get('half_dead') is True
                    and m.get('next_move')==4 and m.get('intent_name')=='UNKNOWN'
                    or facts.get('kind')=='darkling_gremlin_horn_then_regrow' and 'Gremlin Horn' in relics
                    and not copies and not card['purge_on_use'] and creature['id']=='Darkling'
                    and creature['current_health']==0 and creature.get('half_dead') is True
                    and m.get('next_move')==4 and m.get('intent_name')=='UNKNOWN'
                    and any(row['creature']['current_health']>0 for row in snapshot['cur_map_node_state']['monster_data'])
                    or facts.get('kind')=='curl_up' and creature['id'] in ('FuzzyLouseDefensive','FuzzyLouseNormal')
                    and creature['current_health']>0 and powers.get('Curl Up',0)>0
                    and any(pw['power_id']=='Curl Up' and pw.get('_private',{}).get('CurlUpPower.triggered') is True
                            for pw in creature['powers'])
                    or facts.get('kind')=='lagavulin_wake' and creature['id']=='Lagavulin'
                    and creature['current_health']>0 and m.get('next_move')==4 and m.get('intent_name')=='STUN'
                    and m['_private'].get('Lagavulin.isOutTriggered') is True and m['_private'].get('Lagavulin.isOut') is False
                    or facts.get('kind')=='gremlin_horn' and 'Gremlin Horn' in relics and not copies and not card['purge_on_use']
                    and creature['current_health']==0 and creature.get('is_dying') is True and creature.get('half_dead') is False
                    and any(row['creature']['current_health']>0 for row in snapshot['cur_map_node_state']['monster_data']))):
            raise HeadlessContractError('Invalid pending Headbutt monster effect')
    options=[c['uuid'] for c in p['discard_pile']]
    matches=[(pile,c) for pile in ('hand','draw_pile','discard_pile','exhaust_pile') for c in p[pile] if c['uuid']==card['uuid']]
    if (len(set(options))!=len(options) or (not card['purge_on_use'] and bool(matches)) or
            card['purge_on_use'] and (len(matches)!=1 or matches[0][0]!='discard_pile' or matches[0][1].get('purge_on_use',False) is not False or
                                       any(matches[0][1].get(k)!=card[k] for k in ('card_id','cost','times_upgraded')))):
        raise HeadlessContractError('Duplicate Headbutt selection UUID')
    return {'schema':'headless-headbutt-selection-v1','options':options,'selected':[],'count':1,
            'pending_card':{'uuid':card['uuid'],'id':'Headbutt','upgrades':card['times_upgraded'],'cost':card['cost'],
                'turn_cost':card['cost_for_turn'],'free':card['free_to_play_once'],'retain':card['retain'],'target':target}}


_AUDITED_MONSTER_FLAGS = {
    'TheCollector': ('initialSpawn', 'ultUsed'),
    'TimeEater': ('usedHaste', 'firstTurn'),
    'BronzeOrb': ('usedStasis',),
    'Donu': ('isAttacking',), 'Deca': ('isAttacking',),
    'CorruptHeart': ('isFirstMove',),
}
_AUDITED_MONSTER_COUNTS = {
    'TheCollector': ('turnsTaken',), 'SpireShield': ('moveCount',),
    'SpireSpear': ('moveCount',), 'CorruptHeart': ('moveCount', 'buffCount'),
}


def _private_invariants(snapshot):
    """Keep unmapped primitive source facts stable until an explicit adapter exists."""
    out = {}; p = snapshot["player_state"]
    def add(key, row, *, owner_hp=None, owner_slot=None):
        values = dict(row.get("_private", {}))
        for relic, field in (('HoveringKite', 'HoveringKite.triggeredThisTurn'),
                             ('Emotion Chip', 'EmotionChip.pulse')):
            if key == 'relic:' + relic:
                if type(values.get(field)) is not bool:
                    raise HeadlessContractError('Invalid latch: ' + field)
                del values[field]  # Imported and compared in the native key.
        if key == 'relic:OrangePellets':
            keys=['OrangePellets.'+kind for kind in ('ATTACK','SKILL','POWER')]
            if any(type(values.get(k)) is not bool for k in keys) or all(values[k] for k in keys):
                raise HeadlessContractError('Invalid Orange Pellets latches')
            for k in keys: del values[k]  # Native full key tracks all three mutable flags.
        if key.startswith('player-power:') and re.fullmatch(r'TheBomb(?:0|[1-9][0-9]*)',row.get('power_id','')):
            _int(int(row['power_id'][7:]),'TheBomb instance',0,2147483647)
            _int(row.get('amount'),'TheBomb countdown',1,3)
            _int(values.get('TheBombPower.damage'),'TheBombPower.damage',1,127)
            del values['TheBombPower.damage']
        if key == 'player-power:Combust':
            _int(values.get('CombustPower.hpLoss'), 'CombustPower.hpLoss', 1, 127)
            # Imported exactly as native combustHpLoss and compared in the full
            # key, so stacking may change it. Other private fields stay frozen.
            del values['CombustPower.hpLoss']
        if key == 'player-power:Echo Form':
            _int(values.get('EchoPower.cardsDoubledThisTurn'), 'Echo copies this turn', 0, 127)
            del values['EchoPower.cardsDoubledThisTurn']  # Bound by the full native key.
        if key == 'player-power:Rebound':
            if values.get('ReboundPower.justEvoked') is not False:
                raise HeadlessContractError('Unsettled Rebound power')
            del values['ReboundPower.justEvoked']
        if key == 'relic:Art of War':
            for field in ('ArtOfWar.firstTurn', 'ArtOfWar.gainEnergyNext'):
                if type(values.get(field)) is not bool:
                    raise HeadlessContractError('Invalid Art of War latch: '+field)
                del values[field]  # Included in the full native key.
        if key == 'player-power:Mantra':
            # Source constant; the actual amount/presence and resulting stance
            # are compared in the native state key, not frozen as a latch.
            if type(values.get('MantraPower.PRAYER_REQUIRED')) is not int or values['MantraPower.PRAYER_REQUIRED'] != 10:
                raise HeadlessContractError('Invalid Mantra threshold')
            del values['MantraPower.PRAYER_REQUIRED']
        if key=='player-power:Panache':
            _int(values.get('PanachePower.damage'),'PanachePower.damage',1,32767)
            _int(row['amount'],'Panache countdown',1,5)
            del values['PanachePower.damage']
        if key.startswith('monster:') and key.endswith(':GremlinThief'):
            if values.get('GremlinThief.thiefDamage') != (10 if snapshot['ascension_level'] >= 2 else 9):
                raise HeadlessContractError('Gremlin Thief damage conflicts with ascension')
            del values['GremlinThief.thiefDamage']  # Constructor constant, including on fresh summons.
        if key.startswith('monster:') and key.endswith(':GremlinTsundere'):
            asc = snapshot['ascension_level']
            for field, amount in (('bashDmg', 8 if asc >= 2 else 6),
                                  ('blockAmt', 11 if asc >= 17 else 8 if asc >= 7 else 7)):
                name = 'GremlinTsundere.' + field
                if type(values.get(name)) is not int or values[name] != amount:
                    raise HeadlessContractError('Shield Gremlin amount conflicts with ascension: ' + field)
                del values[name]  # Constructor constants already used by native, including on births.
        if key.startswith('monster:') and key.rsplit(':',1)[-1] in {'Exploder','Spiker'}:
            kind=key.rsplit(':',1)[-1]
            field,limit=('Exploder.turnCount',3) if kind=='Exploder' else ('Spiker.thornsCount',6)
            _int(values.get(field), field, 0, limit)
            del values[field]  # Source counter imported into the compared native miscInfo.
        if key.startswith('monster:') and key.endswith(':Transient'):
            _int(values.get('Transient.count'), 'Transient.count', 0, 6)
            del values['Transient.count']  # Bound to intent and exact native state by the importer.
        if key.startswith('monster:') and key.endswith(':GiantHead'):
            _int(values.get('GiantHead.count'), 'GiantHead.count', -6, 4)
            del values['GiantHead.count']  # The exact counter is advanced and compared in native miscInfo.
        if key.startswith('monster:') and key.endswith(':Nemesis'):
            values.pop('Nemesis.fireTimer', None)  # Particle-emission clock, not a combat timer.
            _int(values.get('Nemesis.scytheCooldown'), 'Nemesis.scytheCooldown', -1000000, 2)
            del values['Nemesis.scytheCooldown']  # Advances in the exact native key.
        if key.startswith('monster:'):
            identity = row['creature']['id']
            for field in _AUDITED_MONSTER_FLAGS.get(identity, ()):
                name = identity + '.' + field
                if type(values.get(name)) is not bool:
                    raise HeadlessContractError('Invalid latch: ' + name)
                del values[name]
            for field in _AUDITED_MONSTER_COUNTS.get(identity, ()):
                name = identity + '.' + field
                _int(values.get(name), name, 0, 1000000)
                del values[name]
            if identity == 'TorchHead':
                timer = values.get('TorchHead.fireTimer')
                if type(timer) not in (int, float) or not math.isfinite(timer):
                    raise HeadlessContractError('Invalid Torch Head particle timer')
                del values['TorchHead.fireTimer']
        if key.startswith('monster:') and key.endswith(':TheCollector'):
            timer=values.get('TheCollector.fireTimer')
            if type(timer) not in (int,float) or not math.isfinite(timer):
                raise HeadlessContractError('Invalid Collector particle timer')
            del values['TheCollector.fireTimer']
        if key.startswith('monster:') and key.endswith(':BronzeAutomaton'):
            _int(values.get('BronzeAutomaton.numTurns'), 'Bronze Automaton move counter', 0, 4)
            del values['BronzeAutomaton.numTurns']  # Checked against observed move progression.
        if key.startswith('monster:') and key.endswith(':Maw'):
            _int(values.get('Maw.turnCount'), 'Maw.turnCount', 2, 1000000)
            if type(values.get('Maw.roared')) is not bool:
                raise HeadlessContractError('Invalid Maw roar latch')
            # Both fields are advanced and compared in native miscInfo.
            del values['Maw.turnCount'], values['Maw.roared']
        if key.startswith('monster:') and key.endswith(':WrithingMass'):
            if type(values.get('WrithingMass.usedMegaDebuff')) is not bool:
                raise HeadlessContractError('Invalid Writhing Mass curse latch')
            del values['WrithingMass.usedMegaDebuff']  # Compared in native miscInfo.
        if key.startswith('monster:') and key.endswith(':AwakenedOne'):
            for field in ('form1', 'firstTurn', 'animateParticles', 'saidPower'):
                name = 'AwakenedOne.' + field
                if type(values.get(name)) is not bool:
                    raise HeadlessContractError('Invalid Awakened One flag: ' + field)
                del values[name]  # Phase/first turn are compared natively; the other latches are visual/audio only.
            timer = values.get('AwakenedOne.fireTimer')
            if type(timer) not in (int, float) or not math.isfinite(timer):
                raise HeadlessContractError('Invalid Awakened One particle timer')
            del values['AwakenedOne.fireTimer']
        for name in list(values):
            field = name.rsplit(".", 1)[-1]
            if key.startswith("monster:") and key.endswith(":GremlinWizard") and field == "currentCharge":
                _int(values[name], "GremlinWizard.currentCharge", 0, 3)
                del values[name]; continue  # Imported exactly into the compared native miscInfo, not inferred from history.
            if key.startswith('monster:') and key.endswith(':SlaverRed') and field == 'usedEntangle':
                if type(values[name]) is not bool: raise HeadlessContractError('Invalid red slaver entangle latch')
                del values[name]; continue  # Imported into, advanced, and compared in native miscInfo.
            if key.startswith("monster:") and key.endswith(":BookOfStabbing") and field == "stabCount":
                count = _int(values[name], "BookOfStabbing.stabCount", 1)
                if row["creature"]["current_health"] > 0 and row["next_move"] == 1 and row.get("move_hits") != count:
                    raise HeadlessContractError("Book of Stabbing private count conflicts with multi-stab intent")
                del values[name]; continue  # Imported exactly into native miscInfo; prediction/key compares its progression.
            if key.startswith("monster:") and key.endswith(":Champ"):
                if field in ("forgeTimes", "numTurns"):
                    _int(values[name], "Champ."+field, 0, 2 if field == "forgeTimes" else 1000000)
                    del values[name]; continue  # Exact counters occupy the compared native miscInfo.
                if field in ("thresholdReached", "firstTurn"):
                    if type(values[name]) is not bool: raise HeadlessContractError("Invalid Champ flag: "+field)
                    del values[name]; continue  # Phase is modeled; first-turn speech latch has explicit progression below.
                if field == "forgeThreshold" and values[name] != 2:
                    raise HeadlessContractError("Invalid Champ forge threshold")
            if key.startswith("monster:") and key.endswith(":Byrd") and field == "isFlying":
                if row["creature"]["current_health"] > 0 and values[name] is not any(v["power_id"] == "Flight" for v in row["creature"]["powers"]):
                    raise HeadlessContractError("Byrd flight latch conflicts with Flight power")
                del values[name]; continue  # Death clears powers but leaves this now-unused latch unchanged.
            if row.get("power_id") == "Flight" and field == "storedAmount":
                if values[name] != (4 if snapshot["ascension_level"] >= 17 else 3): raise HeadlessContractError("Flight stored amount conflicts with ascension")
                del values[name]; continue
            if key.startswith("monster:") and key.endswith(":SphericGuardian") and field == "secondMove":
                if values[name] is not (row["next_move"] == 2): raise HeadlessContractError("Spheric Guardian second-move latch conflicts with move")
                del values[name]; continue
            if key.startswith("monster:") and key.endswith(":Chosen") and field == "usedHex":
                if values[name] is not (4 in row["move_history"]): raise HeadlessContractError("Chosen Hex latch conflicts with source history")
                del values[name]; continue
            if key.startswith("monster:") and key.rsplit(":", 1)[-1] in {"SpikeSlime_L", "AcidSlime_L"} and field == "splitTriggered":
                if row["creature"]["current_health"] > 0 and values[name] is not (row["next_move"] == 3): raise HeadlessContractError("Large slime split latch conflicts with move")
                del values[name]; continue  # The split move fully determines its pending behavior.
            if key.startswith("monster:") and key.endswith(":Hexaghost") and field in {"orbActiveCount", "burnUpgraded"}:
                explicit = "active_orbs" if field == "orbActiveCount" else "burn_upgraded"
                if row.get(explicit) != values[name]: raise HeadlessContractError("Hexaghost explicit/private state conflict")
                del values[name]; continue  # Both are restored into the native monster key.
            if key.startswith("monster:") and key.endswith(":TheGuardian") and field in {"dmgTaken", "dmgThreshold", "isOpen", "closeUpTriggered"}:
                private = row["_private"]; threshold = private["TheGuardian.dmgThreshold"]
                power = next((v for v in row["creature"]["powers"] if v["power_id"] == "Mode Shift"), None)
                opened = power is not None
                tail=snapshot.get('grid_card_select_screen_state',{}).get('action_queue',[])
                pending=(snapshot.get('screen_name')=='GRID' and len(tail)>=2 and tail[-1].get('state_class')=='savestate.actions.HeadbuttMonsterTailState'
                         and tail[-1].get('state')=={'kind':'guardian_defensive_mode','owner_index':owner_slot})
                if (private["TheGuardian.isOpen"] is not opened or private["TheGuardian.closeUpTriggered"] is not (pending or not opened)
                        or pending and (not opened or power['amount']>0)
                        or private["TheGuardian.dmgTaken"] != (threshold-power["amount"] if opened and not pending else 0)):
                    raise HeadlessContractError("Guardian private threshold conflicts with modeled Mode Shift")
                del values[name]; continue  # Threshold is imported into miscInfo; remaining damage is a native power.
            if key == "relic:Red Skull" and field == "isActive":
                creature = p["creature"]
                if values[name] is not (creature["current_health"] <= creature["max_health"]/2):
                    raise HeadlessContractError("Red Skull activation conflicts with HP")
                del values[name]; continue  # Strength and HP are both restored in the native key.
            if key == "relic:Centennial Puzzle" and name == "CentennialPuzzle.usedThisCombat":
                if type(values[name]) is not bool: raise HeadlessContractError("Invalid Centennial Puzzle latch")
                del values[name]; continue  # Restored as native once-per-combat relic availability, in the compared relic bits.
            if key == "relic:Necronomicon" and name == "Necronomicon.activated":
                if type(values[name]) is not bool:raise HeadlessContractError("Invalid Necronomicon latch")
                del values[name];continue # Turn latch is restored in the native key.
            if key.startswith("monster:") and key.endswith(":Dagger") and name=="SnakeDagger.firstMove":
                if values[name] is not False:raise HeadlessContractError("Unsettled Dagger first move")
                del values[name];continue # First roll is finished before a stable combat boundary.
            if key.startswith("monster:") and key.rsplit(":", 1)[-1] in {"Looter", "Mugger"}:
                if field in ("slashCount", "stolenGold"):
                    _int(values[name], field, 0)
                    del values[name]; continue  # Exact gold is imported; slash progression is checked below.
            if key.startswith("monster:") and key.endswith(":Lagavulin"):
                if field in ("idleCount", "debuffTurnCount"):
                    _int(values[name], "Lagavulin."+field, 0, 3 if field == "idleCount" else 2)
                    del values[name]; continue  # Exact per-action progression is checked separately below.
                if field in ("isOut", "isOutTriggered"):
                    expected = row["next_move"] != 5
                    if field=="isOut" and snapshot.get("screen_name")=="GRID":
                        queue=snapshot.get("grid_card_select_screen_state",{}).get("action_queue",[])
                        if any(q.get("state")=={"owner_index":owner_slot,"kind":"lagavulin_wake"} and
                               q.get("state_class")=="savestate.actions.HeadbuttMonsterTailState" for q in queue):
                            expected=False
                    if values[name] is not expected: raise HeadlessContractError("Lagavulin wake flag conflicts with current move")
                    del values[name]; continue  # Current move and ASLEEP power are in the native state key.
            if key.startswith("monster:") and key.endswith(":Cultist") and name in {"Cultist.saidPower", "Cultist.talky"}:
                del values[name]; continue  # Speech/SFX only; no gameplay branch.
            if key.startswith("monster:") and name in {"LouseNormal.isOpen", "LouseDefensive.isOpen"}:
                del values[name]; continue  # Animation posture, not Curl Up gameplay status.
            if row.get("power_id") == "Curl Up" and field == "triggered":
                if type(values[name]) is not bool: raise HeadlessContractError("Invalid Curl Up latch")
                # A multi-hit can trigger the latch, then kill its owner before
                # the queued RemoveSpecificPowerAction executes. The dead
                # monster cannot use that latch again; an alive triggered owner
                # must be bound to the exact Headbutt owner and continuation.
                tail=snapshot.get('grid_card_select_screen_state',{}).get('action_queue',[])
                pending=(snapshot.get('screen_name')=='GRID' and owner_slot is not None and len(tail)>=2
                         and tail[-1]=={'state_class':'savestate.actions.HeadbuttMonsterTailState',
                                        'state':{'kind':'curl_up','owner_index':owner_slot}})
                if (owner_hp is None or owner_hp>0) and values[name] is not pending:
                    raise HeadlessContractError("Live monster Curl Up latch conflicts with Headbutt continuation")
                del values[name]; continue  # Power presence/amount and owner HP are in the native key.
            if row.get("power_id") == "Ritual":
                if field == "onPlayer" and values[name] == key.startswith("player-power:"):
                    del values[name]; continue
                if field == "skipFirst" and values[name] == row.get("just_applied", False):
                    del values[name]; continue
            explicit = {"justApplied": "just_applied", "energyGainAmount": "energy_gain_amount"}.get(field)
            if explicit is not None and explicit in row:
                if values[name] != row[explicit]: raise HeadlessContractError("Conflicting explicit/private power state")
                del values[name]  # Already restored and compared in the native key.
        if values:
            if key in out and out[key] != values: raise HeadlessContractError("Conflicting source private state")
            out[key] = values
    for pile in ("master_deck", "hand", "draw_pile", "discard_pile", "exhaust_pile"):
        for c in p[pile]: add(("master:" if pile == "master_deck" else "combat:") + c["uuid"], c)
    for c in snapshot.get('hand_select_screen_state',{}).get('selected_cards',[]):
        add('combat:'+c['uuid'],c)
    for c in snapshot.get('grid_card_select_screen_state',{}).get('selected_cards',[]):
        add('combat:'+c['uuid'],c)
    for c in snapshot.get('hand_select_screen_state',{}).get('selected_cards',[]): add('combat:'+c['uuid'],c)
    for r in p["relics"]: add("relic:" + r["relic_id"], r)
    for power in p["creature"]["powers"]: add("player-power:" + power["power_id"], power)
    for i, m in enumerate(snapshot["cur_map_node_state"]["monster_data"]):
        position = m["creature"].get("draw_x", i)
        if m["creature"]["id"] in {"Looter","Mugger"}:
            position=f"slot{i}"  # Escaping animates draw_x; unchanged source slot and identity are bound by the native key.
        add(f'monster:{position}:{m["creature"]["id"]}', m,owner_slot=i)
        for power in m["creature"]["powers"]:
            add(f'monster-power:{position}:' + power["power_id"], power,
                owner_hp=m['creature']['current_health'],owner_slot=i)
            if power['power_id'] == 'Stasis' and m['creature']['current_health'] > 0:
                card = power['card']
                add('combat:' + card['uuid'], card)
    return out


def _private_match(expected, snapshot, command=None, *, bronze_birth=False):
    actual = _private_invariants(snapshot)
    if any(actual.get(key) != value for key, value in expected.items()): return False
    for key in actual.keys()-expected.keys():
        # The checked native projection/roster/RNG proves these exact new slime
        # births. Their only unmapped fields are stable spawn coordinates and
        # the not-yet-triggered split latch; freeze these on subsequent actions.
        identity = key.rsplit(":", 1)[-1]
        if bronze_birth and key.startswith('monster:') and identity=='BronzeOrb':
            continue  # Exact slots and latches are bound by _bronze_progress.
        if not key.startswith("monster:") or identity not in {"SpikeSlime_L", "AcidSlime_L"}: return False
        values = actual[key]
        if set(values) != {identity+".saveX", identity+".saveY"}: return False
        if any(type(values[identity+"."+axis]) not in (int, float) or not math.isfinite(values[identity+"."+axis]) for axis in ("saveX", "saveY")): return False
    return True


def _bronze_progress(before, after):
    old=before['cur_map_node_state']['monster_data']
    new=after['cur_map_node_state']['monster_data']
    def boss(rows):
        return next((m for m in rows if m['creature']['id']=='BronzeAutomaton'),None)
    a,b=boss(old),boss(new)
    if a is None:
        return b is None, False
    if b is None:return False, False
    old_turns=a['_private']['BronzeAutomaton.numTurns']
    new_turns=b['_private']['BronzeAutomaton.numTurns']
    rolled=b['move_history']!=a['move_history']
    remaining=0 if old_turns==4 else old_turns+int(a['next_move']!=2)
    if new_turns!=(remaining if rolled else old_turns):return False, False
    orbs=[m for m in new if m['creature']['id']=='BronzeOrb']
    if rolled and a['next_move']==4:
        slots=[m['creature']['id'] for m in new]
        valid=(old_turns==0 and b['next_move']==1 and not any(m['creature']['id']=='BronzeOrb' for m in old)
               and slots==['BronzeOrb','BronzeAutomaton','BronzeOrb']
               and all(m['move_history']==[m['next_move']]
                       and m['_private']=={'BronzeOrb.count':i,'BronzeOrb.usedStasis':m['next_move']==3}
                       and m['next_move'] in (1,2,3) for i,m in enumerate(orbs)))
        return valid,valid
    return True,False


def _monster_turn_ran(before, after, command):
    if after['turn']!=before['turn']+1:return False
    if command['type']=='END':return True
    if command['type']!='CARD':return False
    hand = before.get('player_state', {}).get('hand', [])
    index = command.get('card_index')
    return type(index) is int and 0 <= index < len(hand) and hand[index]['card_id'] in {'Conclude', 'Meditate'}


def _lagavulin_progress(before, after, command):
    left = before["cur_map_node_state"]["monster_data"]; right = after["cur_map_node_state"]["monster_data"]
    for a, b in zip(left, right):
        if a["creature"]["id"] != "Lagavulin" or b["creature"]["current_health"] <= 0: continue
        x, y = a.get("_private", {}), b.get("_private", {})
        ended = _monster_turn_ran(before,after,command)
        for field in ("idleCount", "debuffTurnCount"):
            key = "Lagavulin."+field
            if key not in x or key not in y: return False
            expected = x[key]
            if ended:
                # Poison/orbs can wake it before takeTurn(), changing Sleep to STUN.
                # The actual executed move is bound by the compared native history.
                if len(b["move_history"]) < 2: return False
                executed = b["move_history"][-2]
                if field == "idleCount" and executed == 5: expected += 1
                if field == "debuffTurnCount" and executed == 3: expected += 1
                if field == "debuffTurnCount" and executed == 1: expected = 0
            if y[key] != expected: return False
    return True


def _thief_progress(before, after, command):
    for a, b in zip(before["cur_map_node_state"]["monster_data"], after["cur_map_node_state"]["monster_data"]):
        identity = a["creature"]["id"]
        if identity not in {"Looter", "Mugger"} or b["creature"]["current_health"] <= 0: continue
        key = identity+".slashCount"; x, y = a.get("_private", {}), b.get("_private", {})
        if key not in x or key not in y: return False
        expected = x[key]
        if _monster_turn_ran(before,after,command):
            if len(b["move_history"]) < 2: return False
            expected += b["move_history"][-2] in (1, 4)
        if y[key] != expected: return False
    return True


def _champ_progress(before, after, command):
    for a, b in zip(before["cur_map_node_state"]["monster_data"], after["cur_map_node_state"]["monster_data"]):
        if a["creature"]["id"] != "Champ" or b["creature"]["current_health"] <= 0: continue
        x, y = a.get("_private", {}), b.get("_private", {})
        key = "Champ.firstTurn"
        if key not in x or key not in y: return False
        took_turn = (_monster_turn_ran(before, after, command)
                     and y.get("Champ.numTurns") != x.get("Champ.numTurns"))
        if y[key] is not (False if took_turn else x[key]): return False
    return True


@dataclass(frozen=True)
class CombatFrame:
    run_id: str
    sequence: int
    raw_json: str
    state_json: str
    snapshot_json: str | None
    legal_json: tuple[str, ...]

    @property
    def state(self): return GameState.model_validate_json(self.state_json)
    @property
    def snapshot(self): return json.loads(self.snapshot_json) if self.snapshot_json is not None else None
    @property
    def token(self): return hashlib.sha256((self.run_id + "\n" + self.raw_json).encode()).hexdigest()
    @property
    def legal_actions(self): return tuple(GameAction.model_validate_json(s) for s in self.legal_json)


@dataclass(frozen=True)
class CombatPlan:
    before: CombatFrame
    action_json: str
    command_json: str
    prediction_json: str

    @property
    def api_action(self): return GameAction.model_validate_json(self.action_json)
    @property
    def native_method(self): return {"CARD": "playCard", "POTION": "usePotion", "END": "endTurn", "HAND_SELECT":"chooseHandCard", "GRID_SELECT":"chooseGridCard", "HAND_SELECT_CONFIRM":"confirmHandSelect"}[json.loads(self.command_json)["type"]]
    @property
    def native_args(self):
        c = json.loads(self.command_json)
        if c['type'] in ('HAND_SELECT','GRID_SELECT'): return (c['card_index'],)
        if c['type']=='HAND_SELECT_CONFIRM': return ()
        return () if c["type"] == "END" else (c["card_index"] if c["type"] == "CARD" else c["potion_index"], c["monster_index"])


class HeadlessCombatBridge:
    def __init__(self): self._mapper = HeadlessStateMapper()

    def observe(self, raw, *, run_id, sequence):
        _text(run_id, "combat run/branch"); _int(sequence, "combat sequence", 0)
        frozen = _json(raw); raw = json.loads(frozen)
        trial = copy.deepcopy(self._mapper)
        state = trial.map_state(raw, run_id=run_id, sequence=sequence)
        snapshot, legal = None, []
        elixir=is_elixir_selection(raw);gambler=is_gambler_selection(raw) or elixir;liquid=is_liquid_selection(raw);headbutt=is_headbutt_selection(raw);fetch=is_fetch_selection(raw);single=is_single_hand(raw);selection=single or gambler or liquid or headbutt or fetch
        if raw["phase"] == "PLAYER_TURN" or selection:
            combat = raw.get("combat", {})
            if combat.get("schema") != SCHEMA: raise HeadlessContractError("Missing structured combat snapshot")
            snapshot = combat["snapshot"]; validate_rng(snapshot)
            p = snapshot["player_state"]
            if (snapshot["floor_num"], snapshot["act_num"], snapshot["ascension_level"], p["chosen_class_name"]) != (state.floor, state.act, state.ascension_level, state.character):
                raise HeadlessContractError("Snapshot identity mismatch")
            _int(snapshot["turn"], "combat turn", 1)
            if (snapshot['screen_name']!=('HAND_SELECT' if gambler or single else 'GRID' if liquid or headbutt or fetch else 'NONE') or snapshot['is_screen_up'] is not selection
                    or snapshot["cur_map_node_state"]["phase_name"] != "COMBAT" or state.room_phase != "COMBAT"):
                raise HeadlessContractError("Snapshot is not a normal combat decision")
            if single:
                evidence=_single_hand_evidence(snapshot);choice=evidence['pending_card']['id']
                purpose={'True Grit':'exhaust','Burning Pact':'exhaust','Armaments':'upgrade','Dual Wield':'duplicate_combat',
                         'Forethought':'forethought','Night Terror':'nightmare','Recycle':'exhaust'}[choice]
                controls=raw['interaction']['selection'];ui=raw['cardSelection']
                any_number=evidence.get('any_number',False)
                single_confirm=any_number or bool(evidence['selected'])
                if (controls.get('purpose')!=purpose or ui.get('kind')!='hand' or controls.get('kind')!='hand'
                        or controls.get('count')!=evidence.get('count',1) or controls.get('locked') is not False
                        or controls.get('any_number') is not any_number or controls.get('can_pick_zero') is not any_number
                        or controls.get('can_confirm') is not single_confirm
                        or [c['uuid'] for c in ui['options']]!=evidence['remaining']
                        or [c['uuid'] for c in ui['selected']]!=evidence['selected']
                        or choice=='Dual Wield' and controls.get('copies')!=evidence['copies']):
                    raise HeadlessContractError('Single-hand visible/hidden controls or UUID mismatch')
            if gambler:
                evidence=_gambler_evidence(snapshot,elixir=elixir)
                controls=raw.get('interaction',{}).get('selection',{})
                ui=raw.get('cardSelection',{})
                if (controls.get('purpose')!=('exhaust' if elixir else 'gamble') or ui.get('kind')!='hand'
                        or [c['uuid'] for c in ui.get('options',[])]!=evidence['remaining']
                        or [c['uuid'] for c in ui.get('selected',[])]!=evidence['selected']):
                    raise HeadlessContractError('Gambler UI/snapshot identity mismatch')
                expected_controls={'kind':'hand','count':99,'locked':False,'can_confirm':True,'any_number':True,'can_pick_zero':True,'auto_confirm':False}
                if any(type(controls.get(k)) is not type(v) or controls[k]!=v for k,v in expected_controls.items()):
                    raise HeadlessContractError('Gambler UI control mismatch')
                if [(c['uuid'],c['card_id'],c['times_upgraded'],c['cost'],c['cost_for_turn']) for c in snapshot['hand_select_screen_state']['selected_cards']]!=[(c.uuid,c.id,c.upgrades,c.cost,c.cost_for_turn) for c in state.grid_selected_cards]:
                    raise HeadlessContractError('Gambler selected card attributes mismatch')
            if liquid or headbutt or fetch:
                evidence=_fetch_evidence(snapshot) if fetch else _headbutt_evidence(snapshot) if headbutt else _liquid_evidence(snapshot);controls=raw.get('interaction',{}).get('selection',{});ui=raw.get('cardSelection',{})
                if (controls.get('purpose')!=(evidence['source'].lower().replace(' ','_') if fetch else 'topdeck' if headbutt else 'liquid_memories') or ui.get('kind')!='grid'
                        or [c['uuid'] for c in ui.get('options',[])]!=evidence['options']
                        or [c['uuid'] for c in ui.get('selected',[])]!=evidence['selected']):
                    raise HeadlessContractError('Liquid Memories UI/snapshot identity mismatch')
                expected_controls={'kind':'grid','count':evidence['count'],'locked':False,'can_confirm':False,
                                   'any_number':False,'can_pick_zero':False,'auto_confirm':True}
                if any(type(controls.get(k)) is not type(v) or controls[k]!=v for k,v in expected_controls.items()):
                    raise HeadlessContractError('Liquid Memories UI controls mismatch')
                if fetch and [(c['uuid'],c['card_id'],c['times_upgraded'],c['cost'],c['cost_for_turn']) for c in snapshot['grid_card_select_screen_state']['group_cards']]!=[(c.uuid,c.id,c.upgrades,c.cost,c.cost_for_turn) for c in state.grid_cards]:
                    raise HeadlessContractError('Fetch option attributes do not match the source cards')
                if [(c['uuid'],c['card_id'],c['times_upgraded'],c['cost'],c['cost_for_turn']) for c in snapshot['grid_card_select_screen_state']['selected_cards']]!=[(c.uuid,c.id,c.upgrades,c.cost,c.cost_for_turn) for c in state.grid_selected_cards]:
                    raise HeadlessContractError('Liquid Memories selected card attributes mismatch')
            # Supported selectors have already checked the in-flight copy
            # identities, including physical originals sharing the UUID.
            if ((p["card_in_use"] is not None or p["limbo"]) and not (headbutt or fetch or single)
                    or p["is_ending_turn"] is not False or snapshot["end_turn_queued"] is not False):
                raise HeadlessContractError("In-flight combat state")
            for pile, observed in (("master_deck", state.deck), ("hand", state.hand), ("draw_pile", state.draw_pile), ("discard_pile", state.discard_pile), ("exhaust_pile", state.exhaust_pile)):
                rows = p[pile]
                if [(c["uuid"], c["card_id"], c["times_upgraded"], c["cost"], c["cost_for_turn"]) for c in rows] != [(c.uuid, c.id, c.upgrades, c.cost, c.cost_for_turn) for c in observed]:
                    raise HeadlessContractError("Observation/snapshot card identity mismatch")
            # Public-state equality also verifies energy, HP, all monster slots, and potions.
            view = projection(snapshot)
            if (view["hp"], view["max_hp"], view["block"], view["energy"], p["creature"]["gold"]) != (state.player.current_hp, state.player.max_hp, state.player.block, state.player.energy, state.player.gold):
                raise HeadlessContractError("Snapshot player mismatch")
            if [(r["relic_id"], r["counter"]) for r in p["relics"]] != [(r.id, r.counter) for r in state.relics]:
                raise HeadlessContractError("Relic state differs")
            if view["monsters"] != [{"id": m.id, "hp": m.current_hp, "max_hp": m.max_hp, "block": m.block} for m in state.monsters]:
                raise HeadlessContractError("Original monster target slots differ")
            if view["potions"] != [p.id for p in state.potions]: raise HeadlessContractError("Potion slots differ")
            for c in combat["legal_actions"]:
                api = _api(c)
                if c["type"] == "CARD":
                    i = c["card_index"]
                    if i >= len(p["hand"]) or c.get("uuid") != p["hand"][i]["uuid"]: raise HeadlessContractError("Stale legal card UUID")
                    target = state.hand[i].target in ("ENEMY", "SELF_AND_ENEMY")
                    if target != (c["monster_index"] >= 0): raise HeadlessContractError("Card target type mismatch")
                elif c["type"] == "POTION":
                    i = c["potion_index"]
                    if i >= len(state.potions) or state.potions[i].is_empty or state.potions[i].id != c.get("id"): raise HeadlessContractError("Stale legal potion slot")
                    if state.potions[i].requires_target != (c["monster_index"] >= 0): raise HeadlessContractError("Potion target type mismatch")
                elif c['type']=='HAND_SELECT':
                    i=c['card_index']
                    if not (single or gambler) or i>=len(p['hand']) or c.get('uuid')!=p['hand'][i]['uuid']: raise HeadlessContractError('Stale Gambler legal UUID')
                elif c['type']=='HAND_SELECT_CONFIRM' and not (gambler or single and single_confirm): raise HeadlessContractError('Unexpected hand confirmation')
                elif c['type']=='GRID_SELECT':
                    i=c['card_index']
                    if not (liquid or headbutt or fetch) or i>=len(evidence['options']) or c.get('uuid')!=evidence['options'][i]:
                        raise HeadlessContractError('Stale Liquid Memories legal UUID')
                if c.get("monster_index", -1) >= 0:
                    i = c["monster_index"]
                    monsters = snapshot["cur_map_node_state"]["monster_data"]
                    if i >= len(monsters) or monsters[i]["creature"].get("is_dead") or monsters[i].get("escaped") or monsters[i]["creature"].get("is_escaping"):
                        raise HeadlessContractError("Illegal monster target")
                encoded = _json(api)
                if encoded in legal: raise HeadlessContractError("Duplicate legal combat action")
                legal.append(encoded)
            if single:
                required={_json({'type':'choose','choice_index':i}) for i in range(len(p['hand']))}
                if single_confirm:required.add(_json({'type':'proceed'}))
                if set(legal)!=required:raise HeadlessContractError('Incomplete single-hand legal actions')
            if gambler:
                required={_json({'type':'choose','choice_index':i}) for i in range(len(p['hand']))}|{_json({'type':'proceed'})}
                if set(legal)!=required: raise HeadlessContractError('Incomplete Gambler legal controls')
            if liquid or headbutt or fetch:
                required={_json({'type':'choose','choice_index':i}) for i in range(len(evidence['options']))}
                if set(legal)!=required: raise HeadlessContractError('Incomplete Liquid Memories legal controls')
            data = state.model_dump(exclude_unset=True)
            for i, c in enumerate(data["hand"]): c["is_playable"] = any(a.get("type") == "play" and a["card_index"] == i for a in map(json.loads, legal))
            for i, potion in enumerate(data["potions"]): potion["can_use"] = any(a.get("type") == "potion" and a["potion_index"] == i for a in map(json.loads, legal))
            data["is_end_turn_button_enabled"] = _json({"type": "end_turn"}) in legal
            if single:data.update(can_proceed=single_confirm,grid_purpose=purpose,grid_num_cards=evidence.get('count',1),choice_list=[c.name for c in state.hand])
            if gambler:data.update(can_proceed=True,grid_purpose='exhaust' if elixir else 'gamble',grid_num_cards=99,choice_list=[c.name for c in state.hand])
            if liquid or fetch:data.update(can_proceed=False,grid_purpose=evidence['source'].lower() if fetch else 'liquid_memories',grid_num_cards=evidence['count'],choice_list=[c.name for c in state.grid_cards])
            state = GameState(**data)
        result = CombatFrame(run_id, sequence, frozen, _json(state.model_dump(exclude_unset=True)), _json(snapshot) if snapshot is not None else None, tuple(legal))
        self._mapper = trial
        return result

    @staticmethod
    def prepare(frame, response):
        if frame.snapshot is None or response.get("supported") is not True or response.get("rng_restore_mode") != "exact_state":
            raise HeadlessContractError("Expected exact-state native search response")
        commands = response.get("commands", [])
        if len(commands) != 1: raise HeadlessContractError("Expected one native command")
        row = commands[0]; command = json.loads(row["command"]); api = _json(_api(command))
        if api not in frame.legal_json: raise HeadlessContractError("Search command is not natively legal")
        raw=json.loads(frame.raw_json)
        if is_liquid_selection(raw) and command.get('type')!='GRID_SELECT': raise HeadlessContractError('Wrong Liquid Memories command family')
        if is_fetch_selection(raw) and command.get('type')!='GRID_SELECT': raise HeadlessContractError('Wrong fetch command')
        if is_headbutt_selection(raw) and command.get('type')!='GRID_SELECT': raise HeadlessContractError('Wrong Headbutt command family')
        if (is_gambler_selection(raw) or is_elixir_selection(raw) or is_single_hand(raw)) and command.get('type') not in ('HAND_SELECT','HAND_SELECT_CONFIRM'): raise HeadlessContractError('Wrong native hand selection command family')
        if row.get("expected_before") != projection(frame.snapshot) or row.get("expected_context") != context(frame.snapshot):
            raise HeadlessContractError("Search response refers to another snapshot")
        for key in ("expected_after", "expected_screen", "expected_native_key", "expected_exact_rng", "unmodelled_rng"):
            if key not in response: raise HeadlessContractError("Missing prediction evidence: " + key)
        if not has_state_key(response, "expected_native_key", nullable=True):
            raise HeadlessContractError("Invalid native prediction key")
        if response["expected_native_key"] is None and response.get("terminal_prediction") not in ("victory", "defeat") and response.get("expected_screen") not in ("GRID", "HAND_SELECT", "CARD_REWARD"):
            raise HeadlessContractError("Native boundary requires a dedicated continuation contract")
        if is_native_combat_selection(raw) or response.get('expected_selection') is not None or _liquid_potion(frame.snapshot,command):
            uuids=response.get('expected_card_uuids')
            if not isinstance(uuids,dict) or set(uuids)!={'hand','draw_pile','discard_pile','exhaust_pile'}:
                raise HeadlessContractError('Native selection prediction needs exact card UUIDs')
            opens_menu=(_omniscience_scry_source(raw,command,response) is not None
                        or _omniscience_discard_source(raw,command,response) is not None
                        or _omniscience_meditate_source(raw,command,response) is not None)
            if response.get('expected_screen') in ('HAND_SELECT','GRID') and not opens_menu and not isinstance(response.get('expected_selection'),dict):
                raise HeadlessContractError('Native selection prediction needs selection evidence')
            if response.get('expected_screen') in ('HAND_SELECT','GRID') and not opens_menu and not has_state_key(response,'expected_selection_native_key'):
                raise HeadlessContractError('Native selection prediction needs full native guard key')
        prediction = copy.deepcopy(response)
        prediction["source_private_invariants"] = _private_invariants(frame.snapshot)
        return CombatPlan(frame, api, _json(command), _json(prediction))

    @staticmethod
    def validate_before(plan, current):
        return current.run_id == plan.before.run_id and current.sequence >= plan.before.sequence and current.token == plan.before.token


def validate_selection_import(frame, fingerprint):
    """Bind a passive selection handoff to a native import of this exact after-frame."""
    raw=json.loads(frame.raw_json);s=frame.snapshot
    if s is None or not is_native_combat_selection(raw):
        raise HeadlessContractError('Expected a native combat selection after-frame')
    validate_rng(s);_private_invariants(s)
    if not isinstance(fingerprint,dict):raise HeadlessContractError('Missing native selection import evidence')
    if (fingerprint.get('supported') is not True or fingerprint.get('rng_restore_mode')!='exact_state'
            or fingerprint.get('projection')!=projection(s)
            or fingerprint.get('selection')!=_native_selection_evidence(s)
            or fingerprint.get('exact_rng')!={k:s['_headless_rng']['streams'][k] for k in MODELLED}
            or not has_state_key(fingerprint,'selection_native_key')
            or 'native_key' not in fingerprint or fingerprint['native_key'] is not None):
        raise HeadlessContractError('Native selection after-frame import evidence mismatch')


_BATTLE_PILES = ('hand','draw_pile','discard_pile','exhaust_pile')


def _stasis_uuids(snapshot):
    result = {}
    for i, row in enumerate(snapshot.get('cur_map_node_state', {}).get('monster_data', ())):
        creature = row['creature']
        if creature['id'] == 'BronzeOrb' and creature['current_health'] > 0:
            for power in creature['powers']:
                if power['power_id'] == 'Stasis':
                    result[str(i)] = power['card']['uuid']
    return result


def _known_combat_uuids(snapshot):
    p=snapshot['player_state']
    seen={c['uuid'] for pile in (*_BATTLE_PILES,'master_deck') for c in p[pile]}
    seen.update(_stasis_uuids(snapshot).values())
    pending=p.get('card_in_use')
    if pending:seen.add(pending['uuid'])
    for key in ('grid_card_select_screen_state','hand_select_screen_state'):
        view=snapshot.get(key) or {}
        for row in view.get('card_queue_state',[]):
            if row.get('card'):seen.add(row['card']['uuid'])
        seen.update(c['uuid'] for c in view.get('selected_cards',[]))
        seen.update(c['uuid'] for c in view.get('current_action_state',{}).get('state',{}).get('hidden',[]))
    return seen


def _selection_lineage(before, after, expected, actual):
    if actual==expected:return True
    if not (isinstance(expected,dict) and isinstance(actual,dict)
            and expected.get('source')==actual.get('source')=='Omniscience'):
        return False
    want=copy.deepcopy(expected)
    seen=_known_combat_uuids(before)|{c['uuid'] for pile in _BATTLE_PILES for c in after['player_state'][pile]}
    for predicted,observed in zip(
            [want['pending_card'],*want.get('autoplay_queue',[])],
            [actual['pending_card'],*actual.get('autoplay_queue',[])]):
        uid=observed['uuid']
        if predicted['uuid'] is None:
            if not predicted.get('purge') or not isinstance(uid,str) or uid in seen:return False
            predicted['uuid']=uid
        seen.add(uid)
    return want==actual


def _normal_card_lineage(before, after, expected):
    """Existing cards keep their exact UUID; a generated slot must have a fresh identity."""
    if not isinstance(expected,dict) or set(expected)!=set(_BATTLE_PILES): return False
    source=_known_combat_uuids(before)
    seen=set()
    for pile in _BATTLE_PILES:
        observed=[c['uuid'] for c in after['player_state'][pile]]
        slots=expected[pile]
        if not isinstance(slots,list) or len(observed)!=len(slots): return False
        for uid,want in zip(observed,slots):
            if uid in seen or (uid in source if want is None else uid!=want): return False
            seen.add(uid)
    return True


def _identical_dazed_exhaust_lineage(before, after, expected, command):
    """Bind the same Ethereal instances when identical Dazed exhausts commute."""
    if command.get('type')!='END' or not isinstance(expected,dict):return False
    old,new=before['player_state'],after['player_state']
    prefix=len(old['exhaust_pile'])
    observed=new['exhaust_pile']
    planned=expected.get('exhaust_pile',[])
    if len(observed)!=len(planned) or len(observed)-prefix<2:return False
    if [c['uuid'] for c in observed[:prefix]]!=[c['uuid'] for c in old['exhaust_pile']]:return False
    if any(r['relic_id'] in ('Dead Branch',"Charon's Ashes") for r in old['relics']):return False
    if any(p['power_id']=='Dark Embrace' for p in old['creature']['powers']):return False
    before_hand={c['uuid']:c for c in old['hand']}
    tail=[c['uuid'] for c in observed[prefix:]]
    predicted_tail=planned[prefix:]
    if any(not isinstance(u,str) for u in predicted_tail) or sorted(tail)!=sorted(predicted_tail) or len(set(tail))!=len(tail):return False
    fields=('card_id','times_upgraded','cost','cost_for_turn','misc','is_ethereal','free_to_play_once','retain')
    dazed=('Dazed',0,-2,-2,0,True,False,False)
    if any(tuple(c.get(k) for k in fields)!=dazed or tuple(before_hand.get(c['uuid'],{}).get(k) for k in fields)!=dazed
           for c in observed[prefix:]):return False
    return _normal_card_lineage(before,after,{**expected,'exhaust_pile':planned[:prefix]+tail})


def _omniscience_scry_source(raw, command, predicted):
    source=raw.get('interaction',{}).get('selection',{})
    target=predicted.get('expected_menu_picker')
    if (source.get('purpose')!='omniscience' or command['type']!='GRID_SELECT'
            or predicted.get('expected_screen')!='GRID' or not isinstance(target,dict)
            or (target.get('kind'),target.get('purpose'))!=('grid','scry')):
        return None
    options=raw['cardSelection']['options']
    idx=command['card_index']
    scry_limits={'CutThroughFate':(2,1),'ThirdEye':(3,2),'JustLucky':(1,1)}
    if 0<=idx<len(options):
        card=options[idx]
        player=raw['player']
        relics={r['id'] for r in player['relics']}
        if card['id'] in scry_limits:
            base,increment=scry_limits[card['id']]
            limit=base+increment*card['timesUpgraded']
        elif card['id']=='Insight' and 'Melange' in relics:
            old=raw['combat_receipt']['rng']['streams']['shuffle']
            new=predicted['expected_exact_rng']['shuffle']
            if new['counter']<=old['counter']:return None
            limit=3
        else:
            queue=raw.get('combat',{}).get('snapshot',{}).get('grid_card_select_screen_state',{}).get('card_queue_state',[])
            queued=next((q['card'] for q in queue if q['card']['card_id'] in scry_limits),None)
            if queued is None:return None
            base,increment=scry_limits[queued['card_id']]
            limit=base+increment*queued['times_upgraded']
        limit+=2*('GoldenEye' in relics)
        count=target.get('count');specs=target.get('options')
        draw=predicted.get('expected_after',{}).get('draw_pile')
        known={c['uuid']:(c['id'],c['timesUpgraded']) for pile in ('hand','drawPile','discardPile','exhaustPile') for c in player[pile]}
        if (type(count) is int and 1<=count<=limit and isinstance(specs,list)
                and len(specs)==(min(count,len(draw)) if draw is not None else count)
                and all(set(spec)=={'id','upgrades','uuid'} and known.get(spec['uuid'])==(spec['id'],spec['upgrades']) for spec in specs)):
            return card['uuid']
    return None


def _omniscience_scry_play(snapshot, source, played_uuid):
    """Bind the one play that opened Scry after an Omniscience choice."""
    if played_uuid==source:return True
    queue=(snapshot.get('grid_card_select_screen_state') or {}).get('card_queue_state',[])
    if queue and isinstance(queue[0].get('card'),dict) and played_uuid==queue[0]['card'].get('uuid'):
        return True
    return isinstance(played_uuid,str) and played_uuid not in _known_combat_uuids(snapshot)


def _omniscience_discard_source(raw,command,predicted):
    target=predicted.get('expected_menu_picker')
    if (raw.get('interaction',{}).get('selection',{}).get('purpose')!='omniscience'
            or command['type']!='GRID_SELECT' or predicted.get('expected_screen')!='HAND_SELECT'
            or not isinstance(target,dict) or (target.get('kind'),target.get('purpose'),target.get('count'))!=('hand','discard',1)):
        return None
    options=raw['cardSelection']['options'];idx=command['card_index']
    if not 0<=idx<len(options):return None
    picked=options[idx]
    if picked['id']=='Survivor' and target.get('source_uuid')==picked['uuid']:
        return picked['uuid']
    return None


def _omniscience_meditate_source(raw,command,predicted):
    target=predicted.get('expected_meditate')
    if (raw.get('interaction',{}).get('selection',{}).get('purpose')!='omniscience'
            or command['type']!='GRID_SELECT' or predicted.get('expected_screen')!='GRID' or not isinstance(target,dict)):
        return None
    options=raw['cardSelection']['options'];idx=command['card_index']
    if 0<=idx<len(options):
        card=options[idx]
        if card['id']=='Meditate' and target=={'uuid':card['uuid'],'count':1+int(card['timesUpgraded']>0)}:
            return card
    return None


def _omniscience_victory(before, after, command, predicted, sequence):
    from .event_receipts import _victory_hp
    # Rewards clear combat history. Bind the grid request to the chosen card
    # before cleanup and check the surviving deck, player and combat RNG.
    if (before.get('interaction',{}).get('selection',{}).get('purpose')!='omniscience'
            or command['type']!='GRID_SELECT' or predicted.get('terminal_prediction')!='victory'
            or after.get('phase')!='REWARD'):return False
    idx=command['card_index']
    options=before['cardSelection']['options']
    if not 0<=idx<len(options):return False
    selected=options[idx]
    if selected['type']!='ATTACK':return False
    lesson=selected['id']=='LessonLearned'
    previous=before['player'];player=after['player']
    receipt=after.get('driver_receipt',{})
    forecast=predicted['expected_after']
    decks=(previous['masterDeck'],player['masterDeck'])
    expected_deck=predicted.get('expected_master_deck',[])
    expected_upgrades=sum(c['timesUpgraded']!=d['upgrades'] for c,d in zip(decks[0],expected_deck))
    bound=receipt.get('card_uuid')==selected['uuid']
    if (receipt.get('method')!='chooseGridCard' or receipt.get('args')!=[idx] or receipt.get('sequence')!=sequence
            or not bound and not (lesson and receipt.get('card_uuid') is None)
            or [c['uuid'] for c in decks[0]]!=[c['uuid'] for c in decks[1]]
            or any(c['id']!=d['id'] or c['misc']!=d['misc'] for c,d in zip(*decks))
            or len(expected_deck)!=len(decks[0])
            or sum(c['timesUpgraded']!=d['timesUpgraded'] for c,d in zip(*decks))!=expected_upgrades
            or not lesson and (decks[0]!=decks[1] or player['gold']!=previous['gold'])
            or (player['hp'],player['maxHp'])!=(_victory_hp(previous['relics'],forecast),forecast['max_hp'])
            or [p['id'] for p in player['potions']]!=forecast['potions']):return False
    actual=after['combat_receipt']['rng']['streams']
    exact=predicted['expected_exact_rng']
    if any(actual[k]!=exact[k] for k in ('ai','card_random','headless','monster_hp','shuffle')):return False
    if actual['misc']!=exact['misc']:
        from .event_receipts import Stream
        if (before.get('room')!='MonsterRoomBoss' or after.get('room')!=before['room']
                or before.get('runMode',{}).get('is_daily')):return False
        gold_rng=Stream(exact['misc']);gold=95+gold_rng.bounded(11)
        if before['ascension']>=13:gold=(3*gold+2)//4
        if any(r['id']=='Golden Idol' for r in previous['relics']):gold=(5*gold+2)//4
        if (gold_rng.state()!=actual['misc'] or
                [r['amount'] for r in after['interaction']['rewards'] if r['type']=='GOLD']!=[gold]):return False
    extras=predicted['unmodelled_rng']
    if any(actual[k]!=extras[k] for k in ('monster','map','event','merchant')):return False
    return [(c['id'],c['timesUpgraded'],c['cost'],c['costForTurn']) for c in decks[1]]==[
        (c['id'],c['upgrades'],c['cost'],c['turn_cost']) for c in predicted['expected_master_deck']]


def _headbutt_victory(before,after,command,predicted,sequence):
    """Rewards erased the grid and combat history; bind the pick before cleanup."""
    from .event_receipts import _victory_hp
    if (not is_headbutt_selection(before) or before['interaction']['selection']['purpose']!='topdeck'
            or command['type']!='GRID_SELECT' or predicted.get('terminal_prediction')!='victory'
            or after['phase']!='REWARD' or before['roomPhase']!='COMBAT'
            or any(before[k]!=after[k] for k in ('seed','floor','act','room','map','history','observedKeys'))
            or any(before['runMode'].get(k) for k in ('is_trial','is_endless'))):return False
    idx=command['card_index'];options=before['cardSelection']['options']
    if not 0<=idx<len(options):return False
    native=before['combat']['snapshot'];uid=options[idx]['uuid']
    driver=after['driver_receipt']
    if (native['player_state']['card_in_use']['card_id']!='Headbutt'
            or native['grid_card_select_screen_state']['group_cards'][idx]['uuid']!=uid
            or (driver.get('method'),driver.get('args'),driver.get('sequence'),driver.get('card_uuid'))
                !=('chooseGridCard',[idx],sequence,uid)):return False
    old,new=before['player'],after['player'];forecast=predicted['expected_after']
    relics=old['relics'];ids={r['id'] for r in relics};cleric=int('FaceOfCleric' in ids)
    hp=_victory_hp(relics,forecast,predicted.get('expected_self_repair',0))
    hp+=cleric*('Mark of the Bloom' not in ids)
    if ((new['hp'],new['maxHp'],new['gold'])!=(hp,forecast['max_hp']+cleric,old['gold'])
            or [p['id'] for p in new['potions']]!=forecast['potions']
            or old['masterDeck']!=new['masterDeck']
            or [(c['id'],c['timesUpgraded'],c['cost'],c['costForTurn']) for c in new['masterDeck']]
              !=[(c['id'],c['upgrades'],c['cost'],c['turn_cost']) for c in predicted['expected_master_deck']]):return False
    rng=after['combat_receipt']['rng']['streams'];exact=predicted['expected_exact_rng'];extra=predicted['unmodelled_rng']
    return (all(rng[k]==exact[k] for k in ('ai','card_random','headless','monster_hp','shuffle','misc'))
            and all(rng[k]==extra[k] for k in ('monster','map','event','merchant')))


def _menu_picker_match(plan, raw, predicted):
    """Bind a menu-routed picker to its predicted options and stable public state."""
    target=predicted['expected_menu_picker']; view=raw.get('cardSelection',{})
    controls=raw.get('interaction',{}).get('selection',{})
    discard=(target['kind'],target['purpose'])==('hand','discard')
    exhume=(target['kind'],target['purpose'])==('grid','retrieve_exhaust')
    setup=(target['kind'],target['purpose'],target.get('source_action'))==('hand','topdeck','SetupAction')
    uses_confirm=not (discard or exhume or setup)
    if (any(controls.get(k)!=target[k] for k in ('kind','purpose','count'))
            or controls.get('locked') is not False or controls.get('can_confirm') is not uses_confirm
            or controls.get('can_pick_zero') is not uses_confirm or controls.get('any_number') is not uses_confirm
            or (discard or exhume or setup) and controls.get('auto_confirm') is not True
            or setup and controls.get('source_action')!='SetupAction'
            or view.get('kind')!=target['kind'] or view.get('selected')!=[]):return False
    p=raw['player'];forecast=predicted['expected_after']
    if (raw['combat_receipt']['turn']!=forecast['turn']
            or any(p[key]!=forecast[k] for key,k in
                (('hp','hp'),('maxHp','max_hp'),('block','block'),('energy','energy')))
            or [x['id'] for x in p['potions']]!=forecast['potions']):return False
    if [(m['id'],m['hp'],m['maxHp'],m['block']) for m in raw['monsters'] if m['hp']>0]!=[
            (m['id'],m['hp'],m['max_hp'],m['block']) for m in forecast['monsters'] if m['hp']>0]:return False
    raw_piles=dict(zip(_BATTLE_PILES,('hand','drawPile','discardPile','exhaustPile')))
    cards={k:p[v] for k,v in raw_piles.items()}
    if not _normal_card_lineage(plan.before.snapshot,{'player_state':cards},predicted.get('expected_card_uuids')):
        return False
    for pile,actual in cards.items():
        if [(c['id'],c['timesUpgraded'],c['cost'],c['costForTurn']) for c in actual]!=[
              (c['id'],c['upgrades'],c['cost'],c['turn_cost']) for c in forecast[pile]]:return False
    expected=target['options'];options=view.get('options',[])
    if exhume:
        pile=[c for c in cards['exhaust_pile'] if c['id']!='Exhume']
    else:
        pile=cards['hand'] if target['kind']=='hand' else cards['draw_pile'][::-1][:len(expected)]
    return (len(expected)==len(options)==len(pile) and all(
        choice['uuid']==card['uuid'] and (choice['id'],choice['timesUpgraded'])==(spec['id'],spec['upgrades'])
        and (spec['uuid'] is None or spec['uuid']==choice['uuid'])
        for spec,choice,card in zip(expected,options,pile)))


def _discovery_picker_match(plan, raw, predicted):
    """Bind a menu-routed Discovery picker to the predicted combat state."""
    forecast=predicted['expected_after'];p=raw['player']
    if (raw['combat_receipt']['turn']!=forecast['turn']
            or any(p[key]!=forecast[k] for key,k in
                (('hp','hp'),('maxHp','max_hp'),('block','block'),('energy','energy')))
            or [x['id'] for x in p['potions']]!=forecast['potions']):return False
    if [(m['id'],m['hp'],m['maxHp'],m['block']) for m in raw['monsters'] if m['hp']>0]!=[
            (m['id'],m['hp'],m['max_hp'],m['block']) for m in forecast['monsters'] if m['hp']>0]:return False
    names=dict(zip(_BATTLE_PILES,('hand','drawPile','discardPile','exhaustPile')))
    cards={k:p[v] for k,v in names.items()}
    if not _normal_card_lineage(plan.before.snapshot,{'player_state':cards},predicted.get('expected_card_uuids')):
        return False
    return all([(c['id'],c['timesUpgraded'],c['cost'],c['costForTurn']) for c in cards[pile]]==[
        (c['id'],c['upgrades'],c['cost'],c['turn_cost']) for c in forecast[pile]] for pile in _BATTLE_PILES)


def verify_distilled_foreign_reward(origin, picker, landed, method, args, *, run_id, worker):
    """Return None outside this path. Verify both linked receipts and simulate the pending potion queue."""
    raw=picker['state']
    controls=raw.get('interaction',{}).get('card_reward',{})
    opened=raw.get('driver_receipt') or {}
    if (method!='chooseRewardCard' or controls.get('source_action')!='ForeignInfluenceAction'
            or opened.get('method')!='usePotion'):
        return None
    from .receipt import verify_driver
    try:
        if origin is None or len(args)!=1 or type(args[0]) is not int or args[0]<0:
            return 'UNVERIFIED'
        driver_args=opened['args']
        if len(driver_args)!=2 or type(driver_args[0]) is not int or driver_args[0]<0 or driver_args[1]!=-1:
            return 'UNVERIFIED'
        # Sealed trajectory observation rows store the driver request ID in
        # the receipt; live envelopes also carry a separate request ID.
        def envelope(row):
            return row if 'request_id' in row else dict(row,request_id=row['state']['driver_receipt']['request_id'])
        verify_driver(origin,envelope(picker),'usePotion',driver_args)
        verify_driver(picker,envelope(landed),method,args)
        if (origin['state']['phase'],raw['phase'],landed['state']['phase'])!=('PLAYER_TURN','CARD_PICK','PLAYER_TURN'):
            return 'UNVERIFIED'
        bridge=HeadlessCombatBridge()
        start=bridge.observe(origin['state'],run_id=run_id,sequence=origin['sequence'])
        if start.snapshot['player_state']['potions'][driver_args[0]]['id']!='DistilledChaos':
            return 'UNVERIFIED'
        req=dict(operation='predict',snapshot=start.snapshot,timeout_ms=1000,reuse_path=False,
                 command=dict(type='POTION',potion_index=driver_args[0],monster_index=-1))
        opened_prediction=worker.execute(req,1000)
        if not opened_prediction.get('expected_foreign_influence'):
            return 'UNVERIFIED'
        middle=bridge.observe(raw,run_id=run_id,sequence=picker['sequence'])
        if verify_combat_effect(bridge.prepare(start,opened_prediction),middle,{})!='APPLIED':
            return 'UNVERIFIED'
        prediction=worker.execute(dict(req,foreign_reward_index=args[0]),1000)
        end=bridge.observe(landed['state'],run_id=run_id,sequence=landed['sequence'])
        offers={c['uuid'] for c in raw['cardRewardOptions']}
        if offers & _known_combat_uuids(end.snapshot):
            return 'UNVERIFIED'
        fingerprint=worker.execute(dict(operation='fingerprint',snapshot=end.snapshot),1000)
        return verify_combat_effect(bridge.prepare(start,prediction),end,fingerprint)
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):
        return 'UNVERIFIED'


def _scry_picker_match(plan, raw, predicted):
    """Bind a menu-routed native Scry boundary when no native snapshot is exported."""
    controls=raw.get('interaction',{}).get('selection',{});view=raw.get('cardSelection',{})
    if (controls.get('kind')!='grid' or controls.get('purpose')!='scry'
            or controls.get('locked') is not False or controls.get('can_confirm') is not True
            or controls.get('any_number') is not True or controls.get('can_pick_zero') is not True
            or controls.get('auto_confirm') is not True or view.get('kind')!='grid' or view.get('selected')!=[]):
        return False
    forecast=predicted['expected_after'];p=raw['player']
    if (raw['combat_receipt']['turn']!=forecast['turn']
            or any(p[key]!=forecast[k] for key,k in
                (('hp','hp'),('maxHp','max_hp'),('block','block'),('energy','energy')))
            or [x['id'] for x in p['potions']]!=forecast['potions']):return False
    visible=predicted.get('expected_scry_monsters',forecast['monsters'])
    if [(m['id'],m['hp'],m['maxHp'],m['block']) for m in raw['monsters'] if m['hp']>0 and not m.get('isEscaping',False)]!=[
            (m['id'],m['hp'],m['max_hp'],m['block']) for m in visible if m['hp']>0]:return False
    names=dict(zip(_BATTLE_PILES,('hand','drawPile','discardPile','exhaustPile')))
    cards={k:p[v] for k,v in names.items()}
    if not _normal_card_lineage(plan.before.snapshot,{'player_state':cards},predicted.get('expected_card_uuids')):
        return False
    if not all([(c['id'],c['timesUpgraded'],c['cost'],c['costForTurn']) for c in cards[pile]]==[
            (c['id'],c['upgrades'],c['cost'],c['turn_cost']) for c in forecast[pile]] for pile in _BATTLE_PILES):
        return False
    count=controls.get('count');options=view.get('options',[])
    if type(count) is not int or count<1 or len(options)!=min(count,len(cards['draw_pile'])):return False
    top=cards['draw_pile'][::-1][:len(options)]
    return all((choice.get('uuid'),choice.get('id'),choice.get('timesUpgraded'))==
               (card['uuid'],card['id'],card['timesUpgraded']) for choice,card in zip(options,top))


def _meditate_picker_match(plan, after, original, raw, command, predicted):
    method=command['type']
    autoplay=None
    if method=='CARD':
        index=command['card_index']
        source=plan.before.snapshot['player_state']['hand'][index]
        card=original['player']['hand'][index]
        if (source['card_id'],source['uuid'])!=('Meditate',card['uuid']) or card['id']!='Meditate':return False
        driver_args=('playCard',[index,command['monster_index']],source['uuid'])
    elif method=='GRID_SELECT':
        card=_omniscience_meditate_source(original,command,predicted)
        if card is None:return False
        driver_args=('chooseGridCard',[command['card_index']],card['uuid'])
    elif method=='END':
        evidence=predicted.get('expected_meditate')
        if not isinstance(evidence,dict) or not any(p['id']=='Mayhem' and p['amount']>0 for p in original['player']['powers']):
            return False
        card=next((c for k in ('drawPile','discardPile') for c in original['player'][k]
                   if c['uuid']==evidence.get('uuid') and c['id']=='Meditate'),None)
        if card is None:return False
        driver_args=('endTurn',[],None)
    elif method=='POTION':
        idx=command['potion_index'];player=original['player'];evidence=predicted.get('expected_meditate')
        if (not 0<=idx<len(player['potions']) or player['potions'][idx]['id']!='DistilledChaos'
                or raw['player']['potions'][idx]['empty'] is not True or not isinstance(evidence,dict)):
            return False
        limit=6 if any(r['id']=='SacredBark' for r in player['relics']) else 3
        top=player['drawPile'][::-1][:limit]
        position=next((i for i,c in enumerate(top) if c['uuid']==evidence.get('uuid') and c['id']=='Meditate'),None)
        if position is None:return False
        card=top[position];autoplay=[c['uuid'] for c in top[:position+1]]
        if evidence!={'uuid':card['uuid'],'count':1+int(card['timesUpgraded']>0)}:return False
        driver_args=('usePotion',[idx,command['monster_index']],None)
    else:return False
    receipt=raw['combat_receipt']
    previous=original['combat_receipt']
    driver=raw['driver_receipt']
    if ((driver.get('method'),driver.get('args'),driver.get('card_uuid'))!=driver_args
            or driver.get('sequence')!=after.sequence):return False
    if (receipt['played_card_uuids']!=previous['played_card_uuids']+(autoplay or [card['uuid']])
            or receipt['room_class']!=previous['room_class'] or receipt['battle_over'] is not False):return False
    count=1+int(card['timesUpgraded']>0)
    controls=raw['interaction']['selection'];view=raw['cardSelection']
    required=dict(kind='grid',purpose='meditate',count=count,locked=False,can_confirm=False,
                  any_number=False,can_pick_zero=False,auto_confirm=True)
    if (any(type(controls.get(k)) is not type(v) or controls[k]!=v for k,v in required.items())
            or view.get('kind')!='grid' or view.get('selected')!=[]):return False
    discard=raw['player']['discardPile']; options=view['options']
    keys=('uuid','id','timesUpgraded','cost','costForTurn')
    return (len(discard)>count and len(options)==len(discard)
            and all(tuple(c[k] for k in keys)==tuple(d[k] for k in keys) for c,d in zip(options,discard))
            and _discovery_picker_match(plan,raw,predicted))


def verify_combat_effect(plan, after, fingerprint):
    """Fingerprint must come from importing this exact observed snapshot, not an ACK."""
    if after.run_id != plan.before.run_id or after.sequence <= plan.before.sequence: return "REJECTED"
    if after.token == plan.before.token: return "PENDING"
    predicted = json.loads(plan.prediction_json)
    gambler=(is_native_combat_selection(json.loads(plan.before.raw_json)) or predicted.get('expected_selection') is not None
             or _liquid_potion(plan.before.snapshot,json.loads(plan.command_json)))
    if after.snapshot is None:
        original=json.loads(plan.before.raw_json)
        command=json.loads(plan.command_json)
        discard_source=_omniscience_discard_source(original,command,predicted)
        source=discard_source or _omniscience_scry_source(original,command,predicted)
        meditate=_omniscience_meditate_source(original,command,predicted)
        raw = json.loads(after.raw_json); before = plan.before.state; state = after.state
        if gambler and source is None and meditate is None and predicted.get('expected_screen')!='CARD_REWARD':
            try:
                driver=raw.get('driver_receipt',{})
                hand_victory=(is_single_hand(original) and command['type']=='HAND_SELECT_CONFIRM'
                              and predicted.get('terminal_prediction')=='victory' and raw.get('phase')=='REWARD'
                              and (driver.get('method'),driver.get('args'),driver.get('sequence'))
                              ==('confirmHandSelect',[],after.sequence))
                if hand_victory:
                    from .event_receipts import _victory_hp
                    forecast=predicted['expected_after']
                    if (raw['player']['masterDeck']!=original['player']['masterDeck']
                            or state.player.current_hp!=_victory_hp(original['player']['relics'],forecast)
                            or state.player.max_hp!=forecast['max_hp']):return 'UNVERIFIED'
                elif not (_headbutt_victory(original,raw,command,predicted,after.sequence)
                          or _omniscience_victory(original,raw,command,predicted,after.sequence)):return 'UNVERIFIED'
            except (KeyError,TypeError,ValueError):return 'UNVERIFIED'
        receipt = raw.get("combat_receipt", {})
        if (before.floor, before.act, before.character) != (state.floor, state.act, state.character): return "REJECTED"
        outcome = predicted.get("terminal_prediction")
        if predicted.get("expected_screen") in ("GRID", "HAND_SELECT", "CARD_REWARD") and state.screen_type == predicted["expected_screen"] and state.room_phase == "COMBAT":
            cause = command["type"] != "CARD" or plan.before.snapshot["player_state"]["hand"][command["card_index"]]["uuid"] in receipt.get("played_card_uuids", [])
            if source is not None:
                previous=original['combat_receipt']
                played=receipt.get('played_card_uuids')
                driver=raw.get('driver_receipt',{});idx=command['card_index']
                old=previous['played_card_uuids']
                delta=played[len(old):] if isinstance(played,list) and played[:len(old)]==old else []
                scry_delta=delta
                if not discard_source:
                    queue=plan.before.snapshot.get('grid_card_select_screen_state',{}).get('card_queue_state',[])
                    for entry in queue:
                        if len(scry_delta)<=1 or scry_delta[0]!=entry['card']['uuid']:break
                        scry_delta=scry_delta[1:]
                progression=(delta==[discard_source] if discard_source else
                        (len(scry_delta)==1 and _omniscience_scry_play(plan.before.snapshot,source,scry_delta[0])
                        or len(scry_delta)==2 and scry_delta[0]==source and scry_delta[1]!=source
                        and _omniscience_scry_play(plan.before.snapshot,source,scry_delta[1])))
                cause=(progression
                       and driver.get('method')=='chooseGridCard' and driver.get('args')==[idx]
                       and driver.get('card_uuid')==source and driver.get('sequence')==after.sequence
                       and receipt.get('room_class')==previous['room_class'] and receipt.get('battle_over') is False)
            streams = receipt.get("rng", {}).get("streams", {})
            exact = {k: streams.get(k) for k in MODELLED}
            if predicted.get('expected_foreign_influence') is not None:
                reward=raw.get('interaction',{}).get('card_reward',{})
                spec=predicted['expected_foreign_influence']
                cards=raw.get('cardRewardOptions',[])
                try:
                    matched=(reward.get('source_action')=='ForeignInfluenceAction'
                             and reward.get('free_for_turn') is spec['free_for_turn']
                             and reward.get('discovery') is True and reward.get('skip') is True and reward.get('copies')==1
                             and len(cards)==3 and len({c['uuid'] for c in cards})==3 and all(c['uuid'] for c in cards)
                             and [{'id':c['id'],'upgrades':c['timesUpgraded'],'turn_cost':c['costForTurn']} for c in cards]==spec['offers']
                             and _discovery_picker_match(plan,raw,predicted))
                except (KeyError,TypeError,ValueError):matched=False
                extras={k:streams.get(k) for k in STREAMS if k not in MODELLED}
                return 'APPLIED' if cause and matched and exact==predicted['expected_exact_rng'] and extras==predicted['unmodelled_rng'] else 'UNVERIFIED'
            if predicted.get('expected_menu_picker') is not None:
                extras={k:streams.get(k) for k in STREAMS if k not in MODELLED}
                try:matched=_menu_picker_match(plan,raw,predicted)
                except (KeyError,TypeError,ValueError):matched=False
                return "APPLIED" if cause and exact==predicted["expected_exact_rng"] and extras==predicted['unmodelled_rng'] and matched else "UNVERIFIED"
            if predicted.get('expected_discovery') is not None:
                d=predicted['expected_discovery'];reward=raw.get('interaction',{}).get('card_reward',{})
                cards=raw.get('cardRewardOptions',[])
                selection=original.get('interaction',{}).get('selection',{})
                if selection.get('purpose')=='omniscience' and command['type']=='GRID_SELECT':
                    idx=command['card_index'];options=original.get('cardSelection',{}).get('options',[])
                    cause=(0<=idx<len(options) and receipt.get('played_card_uuids')==
                           original['combat_receipt']['played_card_uuids']+[options[idx]['uuid']])
                if (reward.get('source_action')!='DiscoveryAction' or reward.get('free_for_turn') is not True
                        or reward.get('copies')!=d['copies'] or [c.get('id') for c in cards]!=d['offers']
                        or len({c.get('uuid') for c in cards})!=3 or any(not c.get('uuid') for c in cards)
                        or {k:streams.get(k) for k in STREAMS if k not in MODELLED}!=predicted['unmodelled_rng']
                        or not _discovery_picker_match(plan,raw,predicted)):return 'UNVERIFIED'
            if (predicted.get('expected_screen')=='GRID' and predicted.get('expected_selection') is None
                    and predicted.get('expected_menu_picker') is None and predicted.get('expected_discovery') is None):
                extras={k:streams.get(k) for k in STREAMS if k not in MODELLED}
                try:
                    purpose=raw.get('interaction',{}).get('selection',{}).get('purpose')
                    matched=(_meditate_picker_match(plan,after,original,raw,command,predicted) if purpose=='meditate'
                             else _scry_picker_match(plan,raw,predicted))
                except (KeyError,IndexError,TypeError,ValueError):matched=False
                return 'APPLIED' if cause and exact==predicted['expected_exact_rng'] and extras==predicted['unmodelled_rng'] and matched else 'UNVERIFIED'
            return "APPLIED" if cause and exact == predicted["expected_exact_rng"] else "UNVERIFIED"
        if outcome == "victory":
            original = json.loads(plan.before.raw_json)
            causal = receipt.get("room_class") == original.get("room") and receipt.get("battle_over") is True and receipt.get("room_phase") == "COMPLETE" and receipt.get("active_monsters") == 0
            command = json.loads(plan.command_json)
            if command["type"] == "CARD":
                uid = plan.before.snapshot["player_state"]["hand"][command["card_index"]]["uuid"]
                driver = raw.get("driver_receipt", {})
                card_bound = uid in receipt.get("played_card_uuids", []) or (driver.get("method") == "playCard" and driver.get("card_uuid") == uid and driver.get("sequence") == after.sequence)
                causal = causal and card_bound
            else:card_bound = True
            # Elite reward generation advances card/potion/relic/treasure RNG,
            # but Reptomancer's death and the reward screen do not advance misc.
            if causal and receipt.get('room_class')=='MonsterRoomElite' and any(
                    m['creature']['id']=='Reptomancer' for m in plan.before.snapshot['cur_map_node_state']['monster_data']):
                causal=receipt.get('rng',{}).get('streams',{}).get('misc')==predicted['expected_exact_rng']['misc']
            if not causal and card_bound and raw.get('phase')=='EVENT':
                from .event_receipts import colosseum_slavers_return
                played=(plan.before.snapshot['player_state']['hand'][command['card_index']]['card_id']
                        if command['type']=='CARD' else None)
                try: return 'APPLIED' if colosseum_slavers_return(original,raw,predicted,played) else 'UNVERIFIED'
                except (KeyError,TypeError,ValueError,AttributeError): return 'UNVERIFIED'
            return "APPLIED" if causal and state.player.current_hp > 0 and receipt.get("player_dead") is False else "UNVERIFIED"
        if outcome == "defeat":
            terminal = raw.get("interaction", {}).get("flow", {}).get("terminal", {}) or {}
            return "APPLIED" if terminal.get("outcome") == "defeat" and receipt.get("player_dead") is True else "UNVERIFIED"
        return "UNVERIFIED"
    s = after.snapshot
    if not gambler and not _normal_card_lineage(plan.before.snapshot, s, predicted.get('expected_card_uuids')):
        if not _identical_dazed_exhaust_lineage(plan.before.snapshot,s,predicted.get('expected_card_uuids'),json.loads(plan.command_json)):
            return 'UNVERIFIED'
    if gambler:
        try: actual_selection=_native_selection_evidence(s) if s['screen_name'] in ('HAND_SELECT','GRID') else None
        except (KeyError,TypeError,HeadlessContractError): return 'UNVERIFIED'
        if (not _selection_lineage(plan.before.snapshot,s,predicted.get('expected_selection'),actual_selection)
                or fingerprint.get('selection')!=actual_selection
                or actual_selection is not None and not matching_state_keys(
                    predicted,'expected_selection_native_key',fingerprint,'selection_native_key')
                or not _normal_card_lineage(plan.before.snapshot,s,predicted.get('expected_card_uuids'))):
            return 'UNVERIFIED'
    actual_rng = {k: s["_headless_rng"]["streams"][k] for k in MODELLED}
    extras = {k: v for k, v in s["_headless_rng"]["streams"].items() if k not in MODELLED}
    bronze_ok,bronze_birth=_bronze_progress(plan.before.snapshot,s)
    matched = (fingerprint.get("supported") is True and fingerprint.get("rng_restore_mode") == "exact_state"
        and fingerprint.get("projection") == projection(s) == predicted["expected_after"]
        and fingerprint.get("exact_rng") == actual_rng == predicted["expected_exact_rng"]
        and matching_state_keys(predicted,"expected_native_key",fingerprint,"native_key",nullable=True)
        and extras == predicted["unmodelled_rng"] and _private_match(
            predicted["source_private_invariants"], s, json.loads(plan.command_json),bronze_birth=bronze_birth)
        and _stasis_uuids(s) == predicted.get("expected_stasis_uuids", {})
        and bronze_ok
        and _lagavulin_progress(plan.before.snapshot, s, json.loads(plan.command_json))
        and _thief_progress(plan.before.snapshot, s, json.loads(plan.command_json))
        and _champ_progress(plan.before.snapshot, s, json.loads(plan.command_json))
        and after.state.screen_type == predicted["expected_screen"])
    return "APPLIED" if matched else "UNVERIFIED"
