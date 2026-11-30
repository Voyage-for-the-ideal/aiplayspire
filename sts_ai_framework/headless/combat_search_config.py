"""Frozen search settings for the Linux collector and its launcher."""
import json

from battle_engine.profiles import TURN_POLICIES


def read_combat_search(path):
    cfg = json.loads(path.read_text(encoding="utf-8"))
    required = {"search_profile", "search_policy", "max_expansions", "timeout_ms"}
    if not isinstance(cfg, dict) or not required <= cfg.keys() <= required | {
            "lane_memory_soft_limit_bytes", "reuse_path"}:
        raise ValueError("Unexpected combat-search.json settings")
    policy, profile = cfg["search_policy"], cfg["search_profile"]
    if policy not in TURN_POLICIES or profile not in ("FAST", "BALANCED", "DEEP"):
        raise ValueError("Invalid combat search policy/profile")
    for key, low, high in (("max_expansions", 1, 1_000_000),
                           ("timeout_ms", 0 if policy == "legacy" else 1, 90_000)):
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError("Invalid combat " + key)
    if "reuse_path" in cfg and type(cfg["reuse_path"]) is not bool:
        raise ValueError("Invalid combat reuse_path")
    if "lane_memory_soft_limit_bytes" in cfg:
        limit = cfg["lane_memory_soft_limit_bytes"]
        if type(limit) is not int or not 1 <= limit < 2**63 or (policy != "layered-v1" and profile != "DEEP"):
            raise ValueError("Invalid combat lane_memory_soft_limit_bytes")
    return cfg


def configured_search_options(settings):
    settings = settings or {}
    options = {key: settings[key] for key in ("reuse_path", "lane_memory_soft_limit_bytes") if key in settings}
    if "lane_memory_soft_limit_bytes" in options:
        options["operation"] = "search"
    return options


def verify_configured_limit(reply, options):
    limit = options.get("lane_memory_soft_limit_bytes")
    if limit is not None:
        metrics = reply.get("metrics", {})
        if (metrics.get("lane_memory_soft_limit_bytes") != limit or
                type(metrics.get("memory_limit_hit")) is not bool):
            raise ValueError("Native worker did not apply the configured memory guard")
