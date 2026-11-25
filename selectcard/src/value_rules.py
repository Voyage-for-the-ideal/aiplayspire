"""Versioned inference utilities, independent of the checkpoint format."""

from enum import Enum


class ValueRule(str, Enum):
    LEGACY = "legacy"
    REACH34 = "reach34-v1"
    REACH34_V2 = "reach34-v2"

    def score(self, floor, distribution):
        weight = {ValueRule.REACH34: 8, ValueRule.REACH34_V2: 24}.get(self, 0)
        if weight and floor < 34:
            return (distribution["expected_floor"] + 3 * distribution["heart_probability"]
                    + weight * distribution["reach_34"]) / (60 + weight)
        return distribution["value"]
