"""Versioned inference utilities, independent of the checkpoint format."""

from enum import Enum


class ValueRule(str, Enum):
    LEGACY = "legacy"
    REACH34 = "reach34-v1"

    def score(self, floor, distribution):
        if self is ValueRule.REACH34 and floor < 34:
            return (distribution["expected_floor"] + 3 * distribution["heart_probability"]
                    + 8 * distribution["reach_34"]) / 68
        return distribution["value"]
