import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from sts_ai_framework import __main__ as desktop
from sts_ai_framework.models import ActionType, GameAction
from sts_ai_framework.run_events import RunEvents, SCHEMA
from sts_ai_framework.run_log import LOGGER_NAME
from sts_ai_framework.tests.test_main_loop import make_state


def read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class RunEventsTests(unittest.TestCase):
    def test_records_combat_from_changed_polls_and_rotates_at_run_boundary(self):
        combat = make_state()
        over = make_state(screen_type="GAME_OVER")
        over.game_over_reason = "DEATH"
        with tempfile.TemporaryDirectory() as tmp:
            events = RunEvents(tmp)
            events.observe(make_state(screen_type="MAIN_MENU"))
            self.assertEqual([], list(Path(tmp).iterdir()))
            events.observe(combat)
            first, = Path(tmp).glob("*.jsonl")
            events.observe(combat)
            combat.player.current_hp -= 5
            events.observe(combat)
            events.observe(over)
            events.observe(over)
            first_rows = read_events(first)

            self.assertEqual(["run_start", "battle_start", "battle_state",
                              "battle_state", "battle_end", "run_end"],
                             [row["event"] for row in first_rows])
            self.assertEqual([50, 45], [row["player"]["hp"] for row in first_rows
                                       if row["event"] == "battle_state"])
            self.assertEqual("DEATH", first_rows[-1]["game_over_reason"])
            self.assertTrue(all(row["schema"] == SCHEMA and row["run_id"] == first.stem
                                for row in first_rows))

            events.observe(make_state(screen_type="MAP", room_phase="COMPLETE"))
            events.finish("interrupted")
            events.finish("shutdown")
            second, = set(Path(tmp).glob("*.jsonl")) - {first}
            self.assertEqual(["run_start", "run_end"], [row["event"] for row in read_events(second)])
            self.assertEqual("interrupted", read_events(second)[-1]["reason"])

    def test_acting_receipts_distinguish_failure_timeout_and_immediate_evidence(self):
        state = make_state(room_phase="COMPLETE", screen_type="GRID", choice_list=["Bash"])
        later = state.model_copy(update={"grid_confirm_up": True})
        action = GameAction(type=ActionType.CHOOSE, choice_index=0)
        with tempfile.TemporaryDirectory() as tmp:
            events = RunEvents(tmp)
            events.observe(state)
            failed = events.decision(state, action)
            desktop._record_submission(events, failed, submitted=False, effective=None)
            immediate = events.decision(state, action)
            desktop._record_submission(events, immediate, submitted=True, effective=True)
            timed_out = events.decision(state, action)
            desktop._record_submission(events, timed_out, submitted=True, effective=False)
            pending = desktop._PendingSubmission(state, action, 10.0, timed_out)
            self.assertIsNone(pending.status_at(state, 24.99, 15.0))
            self.assertEqual("confirmed", pending.status_at(later, 14.0, 15.0))
            events.outcome(timed_out, pending.status_at(state, 25.0, 15.0), "poll")
            events.outcome(timed_out, "confirmed", "poll")  # no duplicate terminal receipt
            unresolved = events.decision(state, action)
            self.assertIsNone(events.decision(state, GameAction(type=ActionType.WAIT)))
            events.finish("state_unavailable")
            path, = Path(tmp).glob("*.jsonl")
            rows = read_events(path)
            outcomes = [(row["decision_id"], row["status"], row["method"])
                        for row in rows if row["event"] == "decision_outcome"]
            self.assertEqual([(failed, "submit_failed", "submit"),
                              (immediate, "confirmed", "immediate"),
                              (timed_out, "rejected_timeout", "poll")], outcomes)
            self.assertEqual([unresolved], rows[-1]["unresolved_decision_ids"])

    def test_loop_writes_legacy_event_lines_and_confirms_only_on_later_poll(self):
        before = make_state(room_phase="COMPLETE", screen_type="GRID", choice_list=["Bash"])
        over = make_state(screen_type="GAME_OVER")
        over.game_over_reason = "VICTORY"
        client = Mock()
        # Initial connectivity, first decision, immediate unchanged state, another
        # unchanged poll, then terminal evidence of a state transition.
        client.get_state.side_effect = [before, before, before, before, over, KeyboardInterrupt]
        client.submit_action.return_value = (True, {"queued": True}, "submitted")
        agent = Mock()
        agent.choose_action.return_value = GameAction(type=ActionType.CHOOSE, choice_index=0)
        logger = logging.getLogger(LOGGER_NAME)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(desktop, "RUN_LOG_DIR", tmp), \
                patch.object(desktop, "GameClient", return_value=client), \
                patch.object(desktop, "LLMAgent", return_value=agent), \
                patch.object(desktop, "install_stdout_tee", return_value=Mock()), \
                patch.object(desktop.time, "sleep"), \
                patch.object(desktop.logging, "shutdown"), \
                patch.object(logger, "handlers", []), \
                patch.object(logger, "propagate", logger.propagate), \
                patch.object(logger, "level", logger.level), \
                patch.object(sys, "argv", ["desktop", "--no-auto-restart"]):
            try:
                desktop.main()
                client.submit_action.assert_called_once()
                text, = Path(tmp).glob("*.log")
                text_log = text.read_text(encoding="utf-8")
                self.assertIn("EVENT action=choose", text_log)
                self.assertIn("EVENT result=choose | submitted=True | effective=False", text_log)
                self.assertIn("EVENT event=run_end", text_log)
                stream, = Path(tmp).glob("*.jsonl")
                self.assertEqual(["run_start", "decision", "decision_outcome", "run_end"],
                                 [row["event"] for row in read_events(stream)])
                self.assertEqual(("confirmed", "poll"), tuple(read_events(stream)[2][key]
                                                               for key in ("status", "method")))
            finally:
                for handler in logger.handlers:
                    handler.close()

    def test_io_failure_warns_once_without_disrupting_polls(self):
        state = make_state()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "not-a-directory"
            path.touch()
            events = RunEvents(path)
            with self.assertLogs(LOGGER_NAME, logging.WARNING) as logs:
                events.observe(state)
                events.observe(state)
            self.assertEqual(1, len(logs.records))
            self.assertTrue(path.is_file())
