from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import torch

try:
    from .inference import STSInferenceEngine
    from .multiscale import ValueOutputs
    from .data_contract import MULTISCALE_HAZARD_DIM
    from .value_rules import ValueRule
except ImportError:
    from inference import STSInferenceEngine
    from multiscale import ValueOutputs
    from data_contract import MULTISCALE_HAZARD_DIM
    from value_rules import ValueRule


class ValueRulesTest(TestCase):
    def test_24_floor_weight_flips_a_more_expensive_tradeoff_only_before_34(self):
        candidates = [
            dict(expected_floor=30., heart_probability=0.05, reach_34=0.4),
            dict(expected_floor=28.5, heart_probability=0.05, reach_34=0.5),
        ]
        for d in candidates:
            d['value'] = (d['expected_floor'] + 3 * d['heart_probability']) / 60
        self.assertEqual(max(range(2), key=lambda i: ValueRule.REACH34.score(33, candidates[i])), 0)
        self.assertEqual(max(range(2), key=lambda i: ValueRule.REACH34_V2.score(33, candidates[i])), 1)
        self.assertAlmostEqual(ValueRule.REACH34_V2.score(33, candidates[1]),
                               (28.5 + 3 * 0.05 + 24 * 0.5) / 84)
        self.assertEqual(ValueRule.REACH34_V2.score(34, candidates[1]), candidates[1]['value'])

    def test_candidate_ranking_flips_and_reverts_at_floor_34(self):
        choices = [
            {'expected_floor': 30., 'heart_probability': 0.05, 'reach_34': 0.4},
            {'expected_floor': 29.5, 'heart_probability': 0.05, 'reach_34': 0.5},
        ]
        for d in choices:
            d['value'] = (d['expected_floor'] + 3 * d['heart_probability']) / 60
        engine = STSInferenceEngine.__new__(STSInferenceEngine)
        engine._evaluate_state_distribution = Mock(side_effect=lambda s, _: choices[s['candidate']])
        for rule, floor, winner in [(ValueRule.LEGACY, 33, 0), (ValueRule.REACH34, 33, 1),
                                     (ValueRule.REACH34, 34, 0)]:
            engine.value_rule = rule
            engine._evaluate_state_distribution.reset_mock()
            self.assertEqual(max(range(2), key=lambda i: engine.evaluate_state(
                {'floor': floor, 'candidate': i})), winner)
            self.assertEqual(engine._evaluate_state_distribution.call_count, 2)

    def test_inference_exposes_existing_distribution_at_one_forward_per_choice(self):
        engine = STSInferenceEngine.__new__(STSInferenceEngine)
        engine.model = SimpleNamespace(model_config={'resolution_mode': 'multiscale'})
        zero = torch.zeros(1, MULTISCALE_HAZARD_DIM)
        engine._model_logits = Mock(return_value=ValueOutputs(zero, zero, torch.zeros(1)))
        state = {'floor': 33}
        old = engine.evaluate_state_distribution(state)
        self.assertEqual(old['reach_34'], old['survival'][34])
        self.assertEqual(engine.evaluate_state(state), old['value'])
        engine.value_rule = ValueRule.REACH34
        engine._model_logits.reset_mock()
        self.assertAlmostEqual(engine.evaluate_state(state),
            (old['expected_floor'] + 3 * old['heart_probability'] + 8 * old['reach_34']) / 68)
        engine._model_logits.assert_called_once_with(state)
        self.assertEqual(engine.evaluate_state_distribution(state), old)
        self.assertEqual(engine.evaluate_state({'floor': 34}),
                         engine.evaluate_state_distribution({'floor': 34})['value'])
