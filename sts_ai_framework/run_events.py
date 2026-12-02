from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import tempfile
from typing import Optional

from .models import ActionType, GameAction, GameState
from .run_lifecycle import is_lifecycle_state
from .run_log import LOGGER_NAME


SCHEMA = "sts-ai-run/v1"
LOG = logging.getLogger(LOGGER_NAME)


class RunEvents:
    """One JSONL stream per observed desktop run, separate from text logging."""

    def __init__(self, directory: str):
        self.directory = Path(directory)
        self._file = None
        self._run_id = None
        self._disabled = False
        self._decision_seq = 0
        self._pending = set()
        self._battle = None
        self._last_battle_state = None
        self._last_floor = None

    def _io_failed(self, error: OSError) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
        self._file = None
        self._disabled = True
        LOG.warning("Run JSONL disabled: %s", error)

    def _emit(self, event: str, **fields) -> None:
        if self._file is None:
            return
        record = dict(schema=SCHEMA, run_id=self._run_id, event=event,
                      ts=datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields)
        try:
            self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._file.flush()
        except OSError as error:
            self._io_failed(error)

    @staticmethod
    def _battle_state(state: GameState) -> dict:
        return {
            "screen": state.screen_type,
            "player": {"hp": state.player.current_hp, "block": state.player.block,
                       "energy": state.player.energy},
            "hand_size": len(state.hand),
            "draw_pile_size": state.draw_pile_size,
            "discard_pile_size": state.discard_pile_size,
            "exhaust_pile_size": state.exhaust_pile_size,
            "monsters": [{"index": m.index, "id": m.id, "hp": m.current_hp,
                          "block": m.block, "intent": m.intent} for m in state.monsters],
        }

    def _end_battle(self, reason: str) -> None:
        if self._battle is not None:
            act, floor = self._battle
            self._emit("battle_end", act=act, floor=floor, reason=reason)
            self._battle = None
            self._last_battle_state = None

    def observe(self, state: GameState) -> None:
        if self._disabled:
            return
        if is_lifecycle_state(state):
            if state.screen_type == "GAME_OVER":
                self._last_floor = state.floor
                self.finish("game_over", game_over_reason=state.game_over_reason)
            else:
                self.finish("left_run")
            return
        if state.player is None:
            return
        if self._file is None:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                prefix = datetime.now().strftime("run_%Y%m%d_%H%M%S_")
                self._file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                                         newline="\n", dir=self.directory,
                                                         prefix=prefix, suffix=".jsonl", delete=False)
            except OSError as error:
                self._io_failed(error)
                return
            self._run_id = Path(self._file.name).stem
            self._emit("run_start", floor=state.floor, act=state.act,
                       character=state.character, ascension=state.ascension_level)
        self._last_floor = state.floor
        if state.room_phase != "COMBAT":
            self._end_battle("left_combat")
            return
        if self._battle != (state.act, state.floor):
            self._end_battle("room_changed")
            self._battle = (state.act, state.floor)
            self._emit("battle_start", act=state.act, floor=state.floor)
        summary = self._battle_state(state)
        if summary != self._last_battle_state:
            self._emit("battle_state", act=state.act, floor=state.floor, **summary)
            self._last_battle_state = summary

    def decision(self, state: GameState, action: GameAction) -> Optional[int]:
        if self._file is None or action.type == ActionType.WAIT:
            return None
        self._decision_seq += 1
        decision_id = self._decision_seq
        self._pending.add(decision_id)
        self._emit("decision", decision_id=decision_id, act=state.act, floor=state.floor,
                   screen=state.screen_type, action=action.to_api_payload())
        return decision_id

    def outcome(self, decision_id: Optional[int], status: str, method: str) -> None:
        if decision_id not in self._pending:
            return
        self._pending.remove(decision_id)
        self._emit("decision_outcome", decision_id=decision_id, status=status, method=method)

    def finish(self, reason: str, **fields) -> None:
        if self._file is None:
            self._pending.clear()
            return
        self._end_battle(reason)
        self._emit("run_end", floor=self._last_floor, reason=reason,
                   unresolved_decision_ids=sorted(self._pending), **fields)
        self._pending.clear()
        if self._file is not None:
            try:
                self._file.close()
            except OSError as error:
                self._io_failed(error)
        self._file = None
        self._run_id = None
        self._last_floor = None
