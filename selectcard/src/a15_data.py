"""Explicit, seed-isolated format-12 data for the A15 value-head pilot."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from sts_ai_framework.headless.agent import ROLES
from .live_contract import file_sha256

SCHEMA = "a15-value-head-v1"
COLLECT_SEED = 202611250510000
EVAL_SEED = 202611250520000
PARENT_SHA = "6215bf90230007beb0646bdcd4161943a66f2743569cb54a57dcae1b32ba6bd3"


def order(token):
    return hashlib.sha256(f"{SCHEMA}:{token}".encode()).digest()


def seed_key(seed):
    if isinstance(seed, bool) or (not isinstance(seed, int)
            and (not isinstance(seed, str) or not seed.lstrip("-").isdigit())):
        raise ValueError("Expected a traceable integral seed")
    value = int(seed)
    if not -(1 << 63) <= value < (1 << 64):
        raise ValueError("Seed outside the 64-bit contract")
    return str(value % (1 << 64))


def schedule():
    rows = []
    for lane in range(3):
        validation = {
            i: set(sorted(range(100), key=lambda n: order(COLLECT_SEED + 400 * lane + 4 * n + i))[:20])
            for i in range(4)
        }
        for n in range(100):
            for i, role in enumerate(ROLES):
                rows.append(dict(lane=lane, role=role, seed=COLLECT_SEED + 400 * lane + 4 * n + i,
                                 split="val" if n in validation[i] else "train", pilot=n < 5))
    return rows


def evaluation_schedule():
    return [dict(role=role, seed=EVAL_SEED + 4*n+i, lane=(n+i) % 2,
                 order=["legacy", "finetuned"] if (n//2+i) % 2 == 0 else ["finetuned", "legacy"])
            for n in range(40) for i, role in enumerate(ROLES)]


def select_rows(rows, split, seed):
    from .data_contract import MASK_COLUMNS
    always = [row for row in rows if any(row[k] for k in MASK_COLUMNS)]
    if split != "train":
        return always
    return [r for lo, hi, limit in ((0, 17, 4), (17, 34, 6), (34, 58, 2))
            for r in sorted((x for x in always if lo <= x["floor"] < hi),
                            key=lambda x: order(f"{seed}:{x['decision_id']}"))[:limit]]


def coverage(audits):
    counts = {(r, s): Counter() for r in ROLES for s in ("train", "val")}
    seeds = set()
    for item in audits:
        case = item["case"]
        key = seed_key(case["seed"])
        if key in seeds:
            raise ValueError("Duplicate AI seed group")
        seeds.add(key)
        count = counts[case["role"], case["split"]]
        count[item["outcome"]] += 1
        if item["outcome"] == "quarantined":
            continue
        rows = item["rows"]
        if rows:
            count["admitted"] += 1
            count["rows"] += len(rows)
            count["reach34"] += bool(item["reach34"])
            count["boss_defeat"] += bool(item["boss_defeat"])
        if any(17 <= row["floor"] <= 32 for row in rows):
            if item["reach34"]:
                count["act2_positive"] += 1
            elif item["terminal_known"]:
                count["act2_negative"] += 1
    missing = []
    for role in ROLES:
        for split, minimum in (("train", {"reach34": 20, "boss_defeat": 15}),
                               ("val", {"act2_positive": 5, "act2_negative": 5})):
            for metric, threshold in minimum.items():
                actual = counts[role, split][metric]
                if actual < threshold:
                    missing.append(dict(role=role, split=split, metric=metric, actual=actual, required=threshold))
    return {"passed": not missing, "missing": missing,
            "by_role_split": {f"{r}:{s}": dict(c) for (r, s), c in counts.items()}}


def write_json(path, data):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_dataset(out, rows, kind, extra):
    import pandas as pd
    from .data_contract import PREPROCESSING_VERSION, FILTER_VERSION, VALUE_TARGET_SCHEMA, HAZARD_ENDPOINTS
    from .map_context import MAP_CONTEXT_VERSION
    from .outcome_statistics import OutcomeAccumulator
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    groups = defaultdict(list)
    for row in rows:
        groups[row["split"]].append(row)
    files = {}
    accumulator = OutcomeAccumulator()
    for split, group in groups.items():
        for offset in range(0, len(group), 128):
            f = out / f"{split}_valid_chunk_{offset//128:05d}.parquet"
            frame = pd.DataFrame(group[offset:offset+128])
            frame.to_parquet(f, index=False)
            if split == "train":
                accumulator.add(frame)
            files[f.name] = file_sha256(f)
    manifest = dict(schema=SCHEMA, source_schema=kind, preprocessing_version=PREPROCESSING_VERSION,
                    filter_version=FILTER_VERSION, value_target_schema=VALUE_TARGET_SCHEMA,
                    hazard_endpoints=list(HAZARD_ENDPOINTS), map_context_version=MAP_CONTEXT_VERSION,
                    state_timing="post_action", files=files,
                    training_outcome_counts=accumulator.manifest_counts(),
                    row_counts={k: len(v) for k, v in groups.items()}, **extra)
    write_json(out / "dataset_manifest.json", manifest)
    return manifest


def audit_files(out, kind):
    out = Path(out)
    m = read_json(out / "dataset_manifest.json")
    if m["schema"] != SCHEMA or m["source_schema"] != kind:
        raise ValueError("Wrong A15 source schema")
    if {p.name: file_sha256(p) for p in out.glob("*.parquet")} != m["files"]:
        raise ValueError("A15 parquet inventory or hash changed")
    return m


def export_ai(batch, out, audits):
    # Never accept a partial batch as a complete training cohort.
    by_seed = {a["case"]["seed"]: a for a in audits}
    if len(audits) != 1200 or [by_seed[c["seed"]]["case"] for c in schedule()] != schedule():
        raise ValueError("AI data require the fixed 1200-attempt schedule")
    gate = coverage(audits)
    rows = [r for a in audits for r in a["rows"]]
    m = write_dataset(out, rows, "headless-a15-v1", dict(parent_sha256=PARENT_SHA, coverage=gate,
        collection_manifest_sha256=file_sha256(Path(batch) / "manifest.json"),
        reserved_seeds=[seed_key(c["seed"]) for c in schedule()+evaluation_schedule()],
        audits=[dict(seed=a["case"]["seed"], outcome=a["outcome"], episode_sha256=a.get("episode_sha256"),
                     proof=a.get("proof"), exclusions=a.get("exclusions")) for a in audits]))
    write_json(Path(out) / "coverage.json", gate)
    return m


def human_sample(archive, reserved):
    """Hash entire archive files into the outer cohort, then split unique seeds."""
    import gzip
    from .boss_context import BossContextResolver
    from .build_boss_context import _observed_bosses
    from .content_catalog import VanillaContentCatalog
    from .data_pipeline import RunRejected, _discover_files, _load_runs, process_run
    from .enrich_boss_context import visible_boss_for_sample
    archive = Path(archive).resolve(strict=True)
    files = sorted(_discover_files(archive))
    if not files:
        raise ValueError("No historical archive files")
    catalog, bosses = VanillaContentCatalog.from_repo(), BossContextResolver()
    groups = {(r, s): {} for r in ROLES for s in ("train", "val")}
    seen, sources, exclusions = set(reserved), {}, Counter()
    for low, high in ((0, 1), (1, 3)):
        for filepath in files:
            f = Path(filepath)
            name = f.relative_to(archive).as_posix()
            if not low <= int.from_bytes(order(name), "big") % 100 < high:
                continue
            # Record only input files actually read; verify before and after the read.
            sources[name] = file_sha256(f)
            try:
                records = _load_runs(f)
            except (OSError, ValueError, gzip.BadGzipFile):
                exclusions["unreadable_file"] += 1
                if file_sha256(f) != sources[name]:
                    raise ValueError("Historical file changed during read")
                continue
            for record in records:
                event = record.get("event") if isinstance(record, dict) else None
                if not isinstance(event, dict):
                    event = record
                if not isinstance(event, dict) or type(event.get("ascension_level")) is not int or event["ascension_level"] < 15:
                    continue
                try:
                    seed = seed_key(event.get("seed_played"))
                except ValueError:
                    exclusions["untraceable_seed"] += 1
                    continue
                if seed in seen:
                    continue
                split = "val" if int.from_bytes(order("human-holdout:"+seed), "big") % 4 == 0 else "train"
                raw_role = event.get("character_chosen")
                cap = 300 if split == "train" else 100
                if raw_role not in ROLES:
                    continue
                target = groups[raw_role, split]
                last = max(target, key=order) if len(target) >= cap else None
                if last is not None and order(seed) >= order(last):
                    continue
                try:
                    run = process_run(event, catalog, min_ascension=15)
                    context = {**bosses.resolve_run(event), **_observed_bosses(event)}
                except (RunRejected, ValueError) as exc:
                    exclusions[str(exc)] += 1
                    continue
                # A history room and a card_reward row must both identify a combat offer.
                path = event.get("path_per_floor") or []
                rows = []
                for i, row in enumerate(run["rows"]):
                    floor = row["floor"]
                    if row.get("decision_type") != "card_reward" or floor < 1 or floor > len(path) or path[floor-1] not in ("M", "E"):
                        continue
                    row = {**row, "seed_group": seed, "split": split, "decision_id": str(i),
                           "visible_boss": visible_boss_for_sample(floor, row["decision_type"], row["ascension"], context)}
                    rows.append(row)
                selected = select_rows(rows, split, seed)
                if selected:
                    if run["character"] != raw_role:
                        raise ValueError("Historical role disagrees with the game record")
                    seen.add(seed)
                    target[seed] = selected
                    if last is not None:
                        del target[last]
            if file_sha256(f) != sources[name]:
                raise ValueError("Historical file changed during read")
        if all(len(g) >= (100 if s == "train" else 30) for (_, s), g in groups.items()):
            break
    admitted = [row for (_, split), group in groups.items()
                for seed in sorted(group, key=order)[:(300 if split == "train" else 100)]
                for row in group[seed]]
    counts = {f"{r}:{s}": len(g) for (r, s), g in groups.items()}
    passed = all(len(g) >= (100 if s == "train" else 30) for (_, s), g in groups.items())
    return admitted, dict(historical_coverage_passed=passed, seed_counts=counts, sources=sources,
                          exclusions=dict(exclusions))
