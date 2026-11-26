"""Explicit player rules for structured CommunicationMod events."""
from typing import Optional

from .models import GameState


# The non-combat button kind in each event's INTRO menu.
_NONCOMBAT_KIND = {"MaskedBandits": "EFFECT", "MysteriousSphere": "LEAVE"}
MIND_BLOOM_HP_FLOOR = "mind_bloom_hp_floor"


def structured_event_rule(state: GameState) -> Optional[tuple[int, str]]:
    """Return a rule's enabled action index and policy name, if applicable."""
    if state.screen_type != "EVENT" or state.room_phase == "COMBAT":
        return None
    event, player = state.event, state.player
    if (event is None or event.semantics_status != "KNOWN" or event.phase != "INTRO"
            or player is None or player.max_hp <= 0):
        return None

    hp_margin = 10 * player.current_hp - player.max_hp
    if event.class_name == "MindBloom":
        if hp_margin > 0:
            selected_effect = "start_combat"  # I am War
        elif hp_margin < 0 and state.floor is not None and state.floor > 41:
            selected_effect = "full_heal"  # I am Healthy
        else:
            return None
        choices = (choice for choice in event.choices if any(
            effect.type == selected_effect for outcome in choice.outcomes for effect in outcome.effects
        ))
        policy = MIND_BLOOM_HP_FLOOR
    else:
        noncombat_kind = _NONCOMBAT_KIND.get(event.class_name)
        if noncombat_kind is None:
            return None
        kind = "COMBAT" if hp_margin >= 0 else noncombat_kind
        choices = (choice for choice in event.choices if choice.kind == kind)
        policy = "combat_hp_threshold"

    action_index = next((choice.action_index for choice in choices
                         if choice.enabled and choice.action_index is not None), None)
    return (action_index, policy) if action_index is not None else None
