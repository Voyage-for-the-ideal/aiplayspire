import json
import sys
from typing import Optional

from colorama import Fore, Style

from ..config import EVENT_DECISION_POLICY
from ..models import ActionType, GameAction, GameState
from ..run_log import log_event
from .value_payload import value_state_payload


class ActionMixin:
    def choose_action(self, state: GameState) -> Optional[GameAction]:
        if not hasattr(self, "skipped_card_rewards_count"):
            self.skipped_card_rewards_count = 0

        self._sync_pending_event_state(state)

        if self.last_screen_type not in ["COMBAT_REWARD", "CARD_REWARD"] and state.screen_type == "COMBAT_REWARD":
            self.skipped_card_rewards_count = 0

        # 强制逻辑：从商店购买界面返回房间后，自动前进
        if self.last_screen_type == "SHOP_SCREEN" and state.screen_type == "SHOP_ROOM" and state.can_proceed:
            print(Fore.YELLOW + "检测到刚离开商店购买界面，自动前进..." + Style.RESET_ALL)
            self.last_screen_type = state.screen_type
            return GameAction(type=ActionType.PROCEED)

        self.last_screen_type = state.screen_type

        # BattleAiMod owns every combat-time choice screen too (for example
        # Discovery/Foreign Influence).  Do not let the route AI choose cards
        # for a combat card's effect.
        if state.room_phase == "COMBAT":
            return GameAction(type=ActionType.WAIT)

        # 商店房间没有真正的选择：Java 侧只暴露一个 "shop" 选项，执行它才会
        # 模拟点击商人并打开购买界面。这是确定动作，本地直接决定，不能为了
        # 一个唯一答案等一次外部 LLM 网络往返（那会让进店多等数秒）。
        if state.screen_type == "SHOP_ROOM":
            return self._handle_shop_room(state)

        if state.screen_type == "REST":
            return self._handle_rest_room(state)

        # Every MAP state stays on the deterministic local path, including
        # incomplete payloads handled by the planner's fallback modes.
        if state.screen_type == "MAP":
            return self._get_map_action(state)

        # Prefer locale-independent structured event semantics. Text parsing remains
        # available only for older servers which do not expose state.event.
        if state.screen_type == "EVENT" and state.event is not None:
            action = self._get_structured_event_decision(state)
            if action is not None:
                return action
            if state.event.semantics_status == "KNOWN" and not any(
                choice.enabled and choice.action_index is not None for choice in state.event.choices
            ):
                return GameAction(type=ActionType.WAIT)

        if state.screen_type == "EVENT" and getattr(state, "choice_list", None):
            unknown_event = state.event is None or state.event.semantics_status != "KNOWN"
            if self.value_engine is not None and unknown_event:
                if state.event is None:
                    print(Fore.MAGENTA + "旧版服务端事件：使用文字解析和本地价值网络..." + Style.RESET_ALL)
                else:
                    print(Fore.MAGENTA + "事件语义未知：使用文字解析和本地价值网络..." + Style.RESET_ALL)
                action = self._get_model_event_decision(state)
                if action is not None:
                    return action

        # 强制拦截：GRID 界面 — 通用卡牌选择处理 (purge/upgrade/transform/duplicate)
        if state.screen_type == "GRID":
            # Neow 开场 talk 硬编码
            if state.floor == 0:
                choice_list = getattr(state, "choice_list", None)
                if choice_list and "talk" in str(choice_list[0]).lower():
                    print(Fore.MAGENTA + "自动跳过 Neow 开场对话..." + Style.RESET_ALL)
                    return GameAction(type=ActionType.CHOOSE, choice_index=0)

            # The Library and similar events present generated card rewards in
            # GridCardSelectScreen rather than CardRewardScreen. Their grid
            # purpose is not a deck-operation purpose, so route them before the
            # generic purge/upgrade/transform/duplicate handler.
            pending_event = getattr(self, "_pending_event", None) or {}
            generated_card_grid = (
                getattr(state, "grid_purpose", "") == "generated_card_reward"
                or pending_event.get("followup") == "GENERATED_CARD_GRID"
            )
            if generated_card_grid and not state.grid_confirm_up and self.value_engine is not None:
                print(Fore.MAGENTA + "正在使用本地价值网络 (Value Network) 进行生成卡牌选择..." + Style.RESET_ALL)
                action = self._get_model_card_decision(state)
                if action is not None:
                    return action

            grid_action = self._handle_grid_selection(state)
            if grid_action is not None:
                return grid_action

        # 强制拦截：COMBAT_REWARD 直接由本地固定规则处理
        if state.screen_type == "COMBAT_REWARD":
            return self._handle_combat_reward(state)

        # CHEST：默认直接开箱；持 Cursed Key 时由价值网络权衡开箱(期望)与离开
        if state.screen_type == "CHEST":
            return self._handle_chest(state)

        # === COMBAT MODULE DISABLED - outsourced to masterspire BattleAiMod.jar ===
        if state.screen_type == "NONE" and state.room_phase == "COMBAT":
            sys.stdout.write(f"\r{Fore.YELLOW}等待外部战斗AI (BattleAiMod) 决策中...{Style.RESET_ALL}")
            sys.stdout.flush()
            return GameAction(type=ActionType.WAIT)

        # ====== 插入本地模型拦截 (例如选卡时) ======
        if state.screen_type == "SHOP_SCREEN" and self.value_engine is not None and getattr(state, "choice_list", None):
            print(Fore.MAGENTA + "正在使用本地价值网络 (Value Network) 进行商店购买决策..." + Style.RESET_ALL)
            action = self._get_model_shop_decision(state)
            if action is not None:
                return action

        if state.screen_type == "CARD_REWARD" and self.value_engine is not None and getattr(state, "choice_list", None):
            print(Fore.MAGENTA + "正在使用本地价值网络 (Value Network) 进行选卡..." + Style.RESET_ALL)
            action = self._get_model_card_decision(state)
            if action is not None:
                # 若选卡结果为跳过/取消/跳出，则卡牌奖励不会消失，我们需要记录以防止死循环
                if getattr(action, "type", None) in [ActionType.CANCEL, ActionType.PROCEED, ActionType.SKIP]:
                    if not hasattr(self, "skipped_card_rewards_count"):
                        self.skipped_card_rewards_count = 0
                    self.skipped_card_rewards_count += 1
                return action

        if state.screen_type == "BOSS_REWARD":
            if not any(str(choice).strip() for choice in state.choice_list or []):
                return None
            if self.value_engine is not None:
                print(Fore.MAGENTA + "正在使用本地价值网络 (Value Network) 进行Boss遗物决策..." + Style.RESET_ALL)
                return self._get_model_boss_reward_decision(state)
        # ==================================

        # ====== 事件永不调用 LLM（expectimax 策略）：结构化与文本解析都失败时走安全回退 ======
        if state.screen_type == "EVENT" and EVENT_DECISION_POLICY == "expectimax":
            event = getattr(state, "event", None)
            log_event(
                event="event_llm_blocked",
                event_id=getattr(event, "id", None),
                phase=getattr(event, "phase", None),
                decision_kind=getattr(event, "decision_kind", None),
                floor=state.floor,
            )
            return self._build_safe_fallback_action(state)

        prompt = self._format_state_for_prompt(state)
        self._write_debug_prompt(state, prompt)

        print(Fore.CYAN + "正在思考..." + Style.RESET_ALL)

        try:
            # 网关上的模型名即完整标识（如 "smart/reasoning" 是路由别名），不可剥离前缀：
            # 截断成 "reasoning" 会被网关拒绝（403 key not allowed to access model）。
            # 仅做 .strip()，因模型列表中可能出现带尾随空格的名字。
            model = self.model_name.strip()
            try:
                response = self.llm_client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": "你是一个《杀戮尖塔》专家 AI。你会为了胜利而进行最优操作。请只输出 JSON。"},
                        {"role": "user", "content": prompt},
                    ],
                    response_format={"type": "json_object"},
                )
            except Exception as response_format_error:
                error_text = str(response_format_error).lower()
                if "response_format" not in error_text and "json_object" not in error_text:
                    raise
                response = self.llm_client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": "你是一个《杀戮尖塔》专家 AI。你会为了胜利而进行最优操作。请只输出 JSON，不要包含Markdown代码块。"},
                        {"role": "user", "content": prompt},
                    ],
                )

            choice = response.choices[0]
            content = choice.message.content
            if not isinstance(content, str) or not content.strip():
                # 推理模型在 token 预算耗尽时可能只产出 reasoning 而 content 为空。
                # 显式抛错以走既有 fallback，并让 finish_reason 可见
                # （否则会在 _clean_json_string 里以 NoneType.strip 的含混错误暴露）。
                raise ValueError(f"LLM 返回空 content (finish_reason={choice.finish_reason})")

            print(Fore.GREEN + f"LLM 响应: {content}" + Style.RESET_ALL)

            content = self._clean_json_string(content)
            action_dict = json.loads(content)

            # Auto-correction for common LLM mistakes
            if "action" in action_dict and "type" not in action_dict:
                action_dict["type"] = action_dict["action"]
            if action_dict.get("type") == "use_potion":
                action_dict["type"] = "potion"

            # 选择态严格只接受 choose + choice_index
            if self._is_choice_state(state):
                if action_dict.get("type") == "choose" and isinstance(action_dict.get("choice_index"), int):
                    requested_index = action_dict["choice_index"]
                    event_safe = (
                        state.screen_type != "EVENT"
                        or self._is_safe_event_action_index(state, requested_index)
                    )
                    mapped_action = self._map_unified_choice_to_action(state, requested_index) if event_safe else None
                    if mapped_action:
                        if state.screen_type == "EVENT":
                            self._remember_event_followup(state, requested_index)
                        return mapped_action

                print(Fore.YELLOW + "选择态返回无效动作，回退到 choice_list 的第一个选项。" + Style.RESET_ALL)
                if state.screen_type == "EVENT" and state.event is not None:
                    safe_choice = next(
                        (choice for choice in state.event.choices
                         if choice.enabled and choice.action_index is not None
                         and self._is_safe_event_action_index(state, choice.action_index)),
                        None,
                    )
                    if safe_choice is not None:
                        self._remember_event_followup(state, safe_choice.action_index)
                        return GameAction(type=ActionType.CHOOSE, choice_index=safe_choice.action_index)
                unified_choices = self._build_unified_choices(state)
                if unified_choices:
                    return unified_choices[0][1]

            if self._is_button_state(state):
                if action_dict.get("type") == "proceed" and state.can_proceed:
                    return GameAction(type=ActionType.PROCEED)
                if action_dict.get("type") == "cancel" and state.can_cancel:
                    return GameAction(type=ActionType.CANCEL)

                if state.can_proceed:
                    print(Fore.YELLOW + "按钮态返回无效动作，回退为 proceed。" + Style.RESET_ALL)
                    return GameAction(type=ActionType.PROCEED)
                if state.can_cancel:
                    print(Fore.YELLOW + "按钮态返回无效动作，回退为 cancel。" + Style.RESET_ALL)
                    return GameAction(type=ActionType.CANCEL)

            return GameAction(**action_dict)

        except Exception as e:
            print(Fore.RED + f"生成行动时出错: {e}" + Style.RESET_ALL)
            return self._build_safe_fallback_action(state)

    def _sync_pending_event_state(self, state: GameState) -> None:
        pending = getattr(self, "_pending_event", None)
        if not pending:
            return
        if state.floor != pending.get("floor"):
            self._pending_event = None
            self._pending_grid = None
            return
        if state.screen_type == "EVENT" and state.event is not None:
            if state.event.id != pending.get("event_id"):
                self._pending_event = None
                self._pending_grid = None
            return
        if state.screen_type in ("GRID", "CARD_REWARD", "COMBAT_REWARD"):
            return
        if state.room_phase == "COMBAT":
            return
        self._pending_event = None
        if state.screen_type != "GRID":
            self._pending_grid = None

    def _confirm_grid_selection(self, purpose: str) -> GameAction:
        print(Fore.MAGENTA + f"GRID操作完成 ({purpose}), 点击确认..." + Style.RESET_ALL)
        self._pending_grid = None
        self.intended_purge_card = None
        self.intended_smith_card = None
        return GameAction(type=ActionType.CHOOSE, choice_index=0)

    def _handle_grid_selection(self, state: GameState):
        """Universal GRID card selection handler.

        Supports purge, upgrade, transform, duplicate with multi-card selection.
        Returns a GameAction or None (falls through to LLM).
        """
        choice_list = state.choice_list or []
        # CommunicationMod advertises confirm only while the live button is enabled.
        confirm_available = bool(choice_list) and str(choice_list[0]).lower() == "confirm"
        if state.grid_confirm_up:
            # Preview can clear selectedCards and retain stale targets. Never re-select there.
            if confirm_available:
                return self._confirm_grid_selection(state.grid_purpose)
            return GameAction(type=ActionType.WAIT)
        if not choice_list:
            return None

        # Step 1: Determine grid purpose and num_to_select
        purpose, target_ids, num_to_select, selected_count = self._prepare_grid_targets(state)
        if not purpose or not target_ids:
            effective_purpose = purpose or getattr(state, "grid_purpose", None)
            if (effective_purpose == "purge"
                    and getattr(state, "grid_cards", None) is not None
                    and getattr(state, "can_cancel", False)):
                self._pending_grid = None
                self.intended_purge_card = None
                return GameAction(type=ActionType.CANCEL)
            return None

        if confirm_available:
            return self._confirm_grid_selection(purpose)

        # Still need to select more cards
        if selected_count < num_to_select and selected_count < len(target_ids):
            card_to_select = target_ids[selected_count]

            # Prefer the structured, locale-independent GRID metadata.  It also
            # represents the exact legal target set, unlike the player's deck.
            selected_uuids = {card.uuid for card in getattr(state, "grid_selected_cards", None) or []}
            for card in getattr(state, "grid_cards", None) or []:
                if (card.reference == card_to_select and card.choice_index is not None
                        and card.uuid not in selected_uuids):
                    if hasattr(self, "_pending_grid") and self._pending_grid:
                        self._pending_grid["selected_count"] = selected_count + 1
                    print(Fore.MAGENTA +
                        f"GRID选择 [{selected_count + 1}/{num_to_select}] ({purpose}): {card.name}" +
                        Style.RESET_ALL)
                    return GameAction(type=ActionType.CHOOSE, choice_index=card.choice_index)

            target_name = None
            for card in state.deck:
                if card.reference == card_to_select:
                    target_name = card.name.lower()
                    break

            if target_name:
                for i, choice_text in enumerate(choice_list):
                    if target_name in str(choice_text).lower():
                        if hasattr(self, "_pending_grid") and self._pending_grid:
                            self._pending_grid["selected_count"] = selected_count + 1
                        print(Fore.MAGENTA +
                            f"GRID选择 [{selected_count + 1}/{num_to_select}] ({purpose}): {target_name}" +
                            Style.RESET_ALL)
                        return GameAction(type=ActionType.CHOOSE, choice_index=i)

            # A stale intent must never be retried forever.  In particular,
            # Smith can no longer offer a card after it was upgraded.
            print(Fore.YELLOW +
                f"GRID: 目标卡牌 {card_to_select} 不在可选列表中，清除失效意图。" +
                Style.RESET_ALL)
            self._pending_grid = None
            self.intended_purge_card = None
            self.intended_smith_card = None
            if getattr(state, "can_cancel", False):
                return GameAction(type=ActionType.CANCEL)
            return GameAction(type=ActionType.WAIT)

        return None

    def _prepare_grid_targets(self, state: GameState):
        """Determine grid purpose and target card IDs.

        Priority chain:
        1. Java metadata (state.grid_purpose, state.grid_num_cards)
        2. Python context (_pending_grid from prior decision)
        3. Old intended_purge_card / intended_smith_card flags (backward compat)
        4. On-the-fly evaluation via value_engine.rank_cards_for_purpose()

        Returns (purpose, target_ids, num_to_select, selected_count) or (None, None, 0, 0).
        """
        # Determine purpose
        purpose = getattr(state, "grid_purpose", None) or ""
        if not purpose:
            pending = getattr(self, "_pending_grid", None)
            if pending:
                purpose = pending.get("purpose", "")
            elif getattr(self, "intended_smith_card", None):
                purpose = "upgrade"
            elif getattr(self, "intended_purge_card", None):
                purpose = "purge"

        if not purpose or purpose == "unknown":
            return None, None, 0, 0

        num_to_select = getattr(state, "grid_num_cards", None) or 1

        # Get or compute target_ids
        target_ids = None
        selected_count = getattr(state, "grid_selected_count", 0) or 0

        pending = getattr(self, "_pending_grid", None)
        stale_purge_target = False
        if pending and pending.get("purpose") == purpose:
            target_ids = pending.get("target_ids", [])
            # num_to_select from pending takes priority if set
            if pending.get("num_to_select"):
                num_to_select = pending["num_to_select"]

            # The structured GRID list is authoritative.  A shop decision can
            # have been made against a previous deck snapshot, so discard a
            # stale purge intent and rerank using only cards actually offered.
            if purpose == "purge" and getattr(state, "grid_cards", None) is not None:
                legal_grid_ids = {card.reference for card in state.grid_cards}
                if (not target_ids
                        or any(card_id not in legal_grid_ids for card_id in target_ids)):
                    target_ids = []
                    stale_purge_target = True
                    pending["target_ids"] = []

        # Backward compat: old single-card flags
        if not target_ids:
            if purpose == "upgrade" and getattr(self, "intended_smith_card", None):
                target_ids = [self.intended_smith_card]
                self._pending_grid = {
                    "purpose": purpose,
                    "target_ids": target_ids,
                    "num_to_select": num_to_select,
                    "selected_count": 0,
                }
            elif (purpose == "purge" and not stale_purge_target
                  and getattr(self, "intended_purge_card", None)):
                target_ids = [self.intended_purge_card]
                self._pending_grid = {
                    "purpose": purpose,
                    "target_ids": target_ids,
                    "num_to_select": num_to_select,
                    "selected_count": 0,
                }

        # On-the-fly evaluation via value network (relic-triggered grids etc.)
        if not target_ids and self.value_engine is not None:
            current_state = value_state_payload(state)

            # Never target non-upgradeable cards (notably Necronomicurse), and
            # keep curses out of transforms where a non-curse exists.
            exclude_ids = set()
            grid_cards = getattr(state, "grid_cards", None)
            if grid_cards is not None:
                legal_ids = {card.reference for card in grid_cards}
                exclude_ids.update(card.reference for card in state.deck if card.reference not in legal_ids)
                if purpose == "purge" and stale_purge_target:
                    # Ensure ranking cannot inspect cards outside the live GRID,
                    # even if a custom value engine ignores exclude_ids.
                    current_state["deck"] = [card.reference for card in grid_cards]
            if purpose == "transform":
                exclude_ids.update(card.reference for card in state.deck if card.type == "CURSE")
            elif purpose == "upgrade":
                exclude_ids.update({
                    card.reference for card in state.deck
                    if card.type == "CURSE" or not card.can_upgrade
                })

            target_ids = self.value_engine.rank_cards_for_purpose(
                current_state, purpose, num_to_select, exclude_ids=exclude_ids or None
            )

            if target_ids and num_to_select > 1 and grid_cards is not None:
                # Ranking returns unique references; GRID selects actual card
                # instances. Expand duplicates, then fill mandatory slots from
                # the legal grid if there are too few non-curse targets.
                counts = {}
                for card in grid_cards:
                    counts[card.reference] = counts.get(card.reference, 0) + 1
                expanded = []
                for ref in dict.fromkeys(target_ids):
                    expanded.extend([ref] * counts.pop(ref, 0))
                for card in grid_cards:
                    if counts.get(card.reference, 0):
                        expanded.append(card.reference)
                        counts[card.reference] -= 1
                target_ids = expanded[:num_to_select]

            if target_ids:
                self._pending_grid = {
                    "purpose": purpose,
                    "target_ids": target_ids,
                    "num_to_select": num_to_select,
                    "selected_count": 0,
                }
                print(Fore.MAGENTA +
                    f"GRID自动评估 ({purpose}): 选定目标={target_ids}" +
                    Style.RESET_ALL)

        if not target_ids:
            return None, None, 0, 0

        return purpose, target_ids, num_to_select, selected_count

    def _clean_json_string(self, content: str) -> str:
        """清理 LLM 返回的字符串，尝试提取 JSON"""
        content = content.strip()
        if content.startswith("```"):
            start = content.find("{")
            end = content.rfind("}")
            if start != -1 and end != -1:
                return content[start : end + 1]
        return content
