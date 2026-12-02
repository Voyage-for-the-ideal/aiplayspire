from typing import List, Optional, Dict, Any
from pydantic import BaseModel, ConfigDict, Field
from enum import Enum


class Card(BaseModel):
    index: int
    choice_index: Optional[int] = None
    uuid: str
    id: str
    name: str
    cost: int
    cost_for_turn: int
    type: str = "UNKNOWN"
    target: str = "UNKNOWN"
    is_playable: bool = True
    description: Optional[str] = None
    rarity: str = "UNKNOWN"
    upgrades: int = 0
    is_bottled: bool = False
    can_upgrade: bool = True
    misc: int = 0
    # Already emitted by the bridge; None distinguishes absent data from zero.
    damage: Optional[int] = None
    base_damage: Optional[int] = None
    block: Optional[int] = None
    base_block: Optional[int] = None
    magic_number: Optional[int] = None
    base_magic_number: Optional[int] = None
    exhausts: Optional[bool] = None

    @property
    def reference(self) -> str:
        """Model-input form of this card: ``ID`` or ``ID+N``.

        The Java bridge sends the base ``cardID`` (immutable under upgrade) and
        ``timesUpgraded`` as separate fields, so the level must be folded back in
        here.  This mirrors the training convention (``reconstructor``) and
        ``selectcard.card_input.normalize_card_reference``; a parity test pins
        the two together.  Deliberately a property, not a field, so the
        serialized schema does not change.
        """
        if self.upgrades <= 0:
            return self.id
        return f"{self.id}+{self.upgrades}"

class PlayerState(BaseModel):
    current_hp: int
    max_hp: int
    block: int
    energy: int
    gold: int

class MonsterState(BaseModel):
    name: str
    id: str
    current_hp: int
    max_hp: int
    block: int
    intent: str
    index: Optional[int] = None # Filled by client
    move: Optional["MonsterMoveState"] = None


class MonsterMoveState(BaseModel):
    damage: Optional[int] = None
    hits: Optional[int] = None

class PotionState(BaseModel):
    index: int
    id: str
    name: str
    is_empty: bool = False
    can_use: bool = False
    can_discard: bool = False
    requires_target: bool = False

class RelicState(BaseModel):
    id: str
    name: str
    counter: int = -1


class KeyState(BaseModel):
    ruby: bool = False
    emerald: bool = False
    sapphire: bool = False


class EventRoomChances(BaseModel):
    """Current effective outcome distribution for an event-map room."""

    elite: float = 0.0
    monster: float = 0.10
    shop: float = 0.03
    treasure: float = 0.02
    event: float = 0.85


class PathHistoryEntry(BaseModel):
    """One already-resolved map step; never contains future encounter data."""

    floor: Optional[int] = None
    selected_symbol: str = "?"
    resolved_symbol: str = "?"


class RewardChoice(BaseModel):
    """Structured combat/chest reward aligned with ``choice_list`` by index."""
    choice_index: int
    type: str
    relic_id: Optional[str] = None
    key_type: Optional[str] = None
    linked_reward_index: Optional[int] = None
    amount: Optional[int] = None
    potion_id: Optional[str] = None

class MapEdgeState(BaseModel):
    x: int
    y: int
    winged: bool = False


class MapNodeState(BaseModel):
    x: int
    y: int
    symbol: str = "?"
    lane_index_from_left: int = -1
    human_label: str = ""
    is_current: bool = False
    burning: bool = False
    children: List[MapEdgeState] = []


class MapChoiceState(BaseModel):
    choice_index: int
    x: int
    y: int
    symbol: str = "?"
    lane_index_from_left: int = -1
    human_label: str = ""
    winged: bool = False
    burning: bool = False


class CurrentMapNodeState(BaseModel):
    x: int
    y: int
    symbol: str = "?"
    lane_index_from_left: int = -1
    human_label: str = ""


class MapPositionState(BaseModel):
    floor: int
    lane_index_from_left: int
    symbol: str = "?"
    human_label: str = ""


class EventEffect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    amount: Optional[int] = None
    count: Optional[int] = None
    card_id: Optional[str] = None
    card_ids: List[str] = Field(default_factory=list)
    relic_id: Optional[str] = None
    purpose: Optional[str] = None
    pool: Optional[str] = None
    encounter: Optional[str] = None
    id: Optional[str] = None
    result: Optional[str] = None
    percent: Optional[int] = None
    min: Optional[int] = None
    max: Optional[int] = None
    pattern: Optional[str] = None
    exclude_ids: List[str] = Field(default_factory=list)
    unavoidable_hp_loss: Optional[int] = None
    final_dmg: Optional[int] = None
    book_relics: List[str] = Field(default_factory=list)
    slot: Optional[int] = None
    revealed_card_id: Optional[str] = None


class EventOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    probability: Optional[float] = None
    effects: List[EventEffect] = Field(default_factory=list)


class EventChoiceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    button_index: int
    action_index: Optional[int] = None
    enabled: bool
    label: str
    kind: str = "UNKNOWN"
    outcomes: List[EventOutcome] = Field(default_factory=list)
    followup: str = "NONE"


class EventState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    class_name: str
    phase: str
    semantics_status: str
    decision_kind: str
    choices: List[EventChoiceState] = Field(default_factory=list)

class GameState(BaseModel):
    # In-run fields. Menu states (MAIN_MENU/CHAR_SELECT) omit them, so every
    # field must stay optional with a safe default.
    player: Optional[PlayerState] = None
    deck: List[Card] = []
    relics: List[RelicState] = []
    hand: List[Card] = []
    draw_pile: List[Card] = []
    discard_pile: List[Card] = []
    exhaust_pile: List[Card] = []
    draw_pile_size: int = 0
    discard_pile_size: int = 0
    exhaust_pile_size: int = 0
    monsters: List[MonsterState] = []
    potions: List[PotionState] = []
    floor: Optional[int] = None
    act: Optional[int] = None
    room_phase: Optional[str] = None
    first_room_chosen: bool = False
    map_ascii: str = ""
    map_position: Optional[MapPositionState] = None
    map_choices_human: List[str] = []
    map_nodes: List[MapNodeState] = []
    current_map_node: Optional[CurrentMapNodeState] = None
    current_map_choices: List[MapChoiceState] = []
    screen_type: Optional[str] = "NONE"
    post_boss_card_reward: bool = False
    choice_list: Optional[List[str]] = []
    reward_card_ids: Optional[List[str]] = []
    card_reward_cards: List[Card] = Field(default_factory=list)
    reward_choices: List[RewardChoice] = Field(default_factory=list)
    grid_cards: List[Card] = Field(default_factory=list)
    grid_selected_cards: List[Card] = Field(default_factory=list)
    shop_inventory: List[Dict[str, Any]] = Field(default_factory=list)
    shop_purge_cost: Optional[int] = None
    shop_purge_available: bool = False
    # Split/group metadata, deliberately excluded from policy features.
    seed_group: Optional[str] = None
    run_mode: Optional[Dict[str, Any]] = None
    keys: KeyState = Field(default_factory=KeyState)
    event_chances: EventRoomChances = Field(default_factory=EventRoomChances)
    path_history: List[PathHistoryEntry] = Field(default_factory=list)
    can_proceed: bool = False
    can_cancel: bool = False
    grid_selected_count: int = 0
    grid_confirm_up: bool = False
    grid_num_cards: int = 1
    grid_purpose: str = ""
    visible_boss: str = "NO_BOSS"
    next_boss: str = "UNKNOWN"
    is_end_turn_button_enabled: bool = False
    event: Optional[EventState] = None
    # Chest fields (CHEST screens only; absent on older servers). Contents are
    # pre-rolled at room entry, before a Cursed Key curse would resolve on open.
    chest_boss: Optional[bool] = None
    chest_gold_reward: Optional[bool] = None
    chest_gold_amount: Optional[int] = None
    chest_relic_tier: Optional[str] = None
    # Run identity (in-run states)
    character: Optional[str] = None
    # Run-lifecycle fields: game_over_reason on GAME_OVER (defeat/victory/unlock),
    # the rest on CHAR_SELECT.
    game_over_reason: Optional[str] = None
    selected_character: Optional[str] = None
    ascension_mode: Optional[bool] = None
    ascension_level: Optional[int] = None
    ascension_max: Optional[int] = None

class ActionType(str, Enum):
    PLAY = "play"
    POTION = "potion"
    DISCARD_POTION = "discard_potion"
    END_TURN = "end_turn"
    WAIT = "wait"
    PROCEED = "proceed"
    CHOOSE = "choose"
    SKIP = "skip"
    CANCEL = "cancel"
    SET_ASCENSION = "set_ascension"

class GameAction(BaseModel):
    type: ActionType
    card_index: Optional[int] = Field(None, description="Index of the card in hand to play (0-based)")
    potion_index: Optional[int] = Field(None, description="Index of the potion slot to use (0-based)")
    target_index: Optional[int] = Field(None, description="Index of the target monster (0-based)")
    choice_index: Optional[int] = Field(None, description="Index of the choice to make (0-based)")
    level: Optional[int] = Field(None, description="Ascension level for set_ascension (0 disables ascension mode)")

    def to_api_payload(self) -> Dict[str, Any]:
        payload = {"type": self.type.value}
        if self.card_index is not None:
            payload["card_index"] = self.card_index
            payload["card"] = self.card_index
        if self.potion_index is not None:
            payload["potion_index"] = self.potion_index
        if self.target_index is not None:
            payload["target_index"] = self.target_index
            payload["target"] = self.target_index
        if self.choice_index is not None:
            payload["choice_index"] = self.choice_index
        if self.level is not None:
            payload["level"] = self.level
        return payload


def visible_boss_of(state: "GameState") -> str:
    """Visible-boss for value-network state builders.

    Prefers the formal ``visible_boss`` field, which carries the Java-side
    semantic gating (boss rewards, boss relics, floor 0 -> NO_BOSS).  Falls
    back to the legacy ``next_boss`` field only for old CommunicationMod
    clients that never emit the formal field.
    """
    value = getattr(state, "visible_boss", None)
    if value:
        return value
    return getattr(state, "next_boss", None) or "NO_BOSS"
