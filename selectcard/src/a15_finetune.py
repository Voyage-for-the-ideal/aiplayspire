"""Value-head pilot; separates training, offline selection and online acceptance."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import copy
import json
import math
from pathlib import Path
import random
import statistics
import sys

import numpy as np
import torch
from torch.utils.data import default_collate

from .a15_data import (PARENT_SHA, ROLES, SCHEMA, audit_files, evaluation_schedule, human_sample,
                       schedule, seed_key, write_dataset, write_json)
from .checkpointing import load_checkpoint, save_checkpoint
from .config import Config
from .dataset import STSDataset
from .live_contract import file_sha256
from .model import STSValueNetwork
from .multiscale import distribution
from .train import EGG_RELIC_IDS, _split_batch, monotonic_counterfactual_loss
from .value_loss import value_loss_components
from .value_metrics import nll_metrics

SETTINGS = dict(seed=42, epochs=3, batch_size=64, lr=3e-5, weight_decay=.01, gradient_clip=1.,
                live_per_role=12, human_per_role=4, scope="value_head")
OBJECTIVE_FIELDS = dict(VALUE_LOSS_MODE="mode", FAR_LOSS_WEIGHT="far_loss_weight",
    MEAN_LOSS_WEIGHT="mean_loss_weight", HEART_HEAD_LOSS_WEIGHT="heart_loss_weight",
    KEY_HEAD_LOSS_WEIGHT="key_loss_weight", MONOTONIC_LOSS_WEIGHT="monotonic_loss_weight",
    BASELINE_ENTROPY_FLOOR="baseline_entropy_floor", RESOLUTION_MODE="resolution_mode")


def reserved_seeds():
    return {seed_key(c["seed"]) for c in schedule()+evaluation_schedule()}


def prepare_human(archive, out):
    reserved = reserved_seeds()
    rows, info = human_sample(archive, reserved)
    return write_dataset(out, rows, "human-a15plus-v1", dict(reserved_seeds=sorted(reserved), **info))


def configure_head(model):
    for name, parameter in model.named_parameters():
        parameter.requires_grad_(name.startswith("value_head."))
    parameters = [p for p in model.parameters() if p.requires_grad]
    if not parameters:
        raise ValueError("No value head parameters found")
    return parameters


def audit_frozen(state, parent):
    if state.keys() != parent.keys():
        raise ValueError("Checkpoint architecture changed")
    for name, tensor in state.items():
        if not name.startswith("value_head.") and not torch.equal(tensor, parent[name]):
            raise ValueError(f"Frozen checkpoint tensor changed: {name}")


@contextmanager
def inherited_objective(obj):
    before = {k: getattr(Config, k) for k in OBJECTIVE_FIELDS}
    try:
        for k, v in OBJECTIVE_FIELDS.items():
            setattr(Config, k, obj[v])
        yield
    finally:
        for k, v in before.items():
            setattr(Config, k, v)


@contextmanager
def cuda_ieee_fp32():
    matmul, cudnn = torch.backends.cuda.matmul, torch.backends.cudnn
    if hasattr(torch.backends, "fp32_precision"):
        knobs = [(backend, "fp32_precision", "ieee") for backend in (torch.backends, matmul, cudnn)]
    else:
        knobs = [(backend, "allow_tf32", False) for backend in (matmul, cudnn)]
    previous = [(backend, attr, getattr(backend, attr)) for backend, attr, _ in knobs]
    try:
        for backend, attr, value in knobs:
            setattr(backend, attr, value)
        with torch.autocast(device_type="cuda", enabled=False):
            yield
    finally:
        for backend, attr, value in reversed(previous):
            setattr(backend, attr, value)


def cuda_peak(device):
    return dict(peak_allocated_mib=round(torch.cuda.max_memory_allocated(device) / 2**20, 1),
                peak_reserved_mib=round(torch.cuda.max_memory_reserved(device) / 2**20, 1))


def validate_membership(seed, role, split, is_ai):
    seed = seed_key(seed)
    if is_ai:
        case = AI_SEEDS.get(seed)
        if case is None or (case["role"], case["split"]) != (role, split):
            raise ValueError("AI row falls outside its assigned role/split")
    elif seed in RESERVED:
        raise ValueError("Historical seed overlaps a collection or evaluation seed")
    return seed


AI_SEEDS = {seed_key(c["seed"]): c for c in schedule()}
RESERVED = reserved_seeds()


def load_records(path, vocabulary, encoder, architecture, *, is_ai):
    records = {}
    seen = {}
    for split in ("train", "val"):
        data = STSDataset(path, vocabulary, encoder, split,
            max_seq_len=architecture["item_token_budget"], max_upgrade=architecture["max_upgrade"],
            max_count=architecture["max_count"], use_map_context=architecture["use_map_context"],
            resolution_mode=architecture["resolution_mode"])
        metadata = []
        for file in data.files:
            import pandas as pd
            metadata.extend(pd.read_parquet(file, columns=["seed_group", "character", "run_id", "ascension"]
                                           ).itertuples(index=False, name=None))
        if len(metadata) != len(data):
            raise ValueError("A15 row inventory differs from tensor dataset")
        groups = defaultdict(list)
        for i, (seed, role, run_id, ascension) in enumerate(metadata):
            seed = validate_membership(seed, role, split, is_ai)
            identity = (split, role, run_id)
            if seen.setdefault(seed, identity) != identity:
                raise ValueError("Seed group crosses split, role or run identity")
            if (is_ai and ascension != 15) or (not is_ai and not 15 <= ascension <= 20):
                raise ValueError("A15 data mix has invalid difficulty")
            groups[role].append((seed, data[i]))
        if set(groups) != set(ROLES):
            raise ValueError(f"A15 {split} has missing roles")
        records[split] = groups
    return records


def cycled(rows, rng):
    while True:
        indexes = list(range(len(rows)))
        rng.shuffle(indexes)
        for i in indexes:
            yield rows[i][1]


def batches(ai, human, rng):
    steps = math.ceil(max(map(len, ai.values())) / SETTINGS["live_per_role"])
    streams = {r: (cycled(ai[r], rng), cycled(human[r], rng)) for r in ROLES}
    for _ in range(steps):
        rows = [next(stream) for r in ROLES for stream, n in zip(streams[r], (12, 4)) for _ in range(n)]
        rng.shuffle(rows)
        yield default_collate(rows)


def run_batch(model, batch):
    device = next(model.parameters()).device
    batch = tuple(t.to(device) for t in batch)
    base, context, keys = _split_batch(batch, model.model_config["use_map_context"])
    seq, upgrades, counts, globals_, characters, bosses, _, _, _, _ = base
    kwargs = {} if context is None else dict(keys_features=context[0], map_rooms=context[1], map_flags=context[2],
        history_rooms=context[3], history_dist=context[4], map_outgoing_mask=context[5])
    result = model(seq, upgrades, counts, globals_, characters, bosses, **kwargs, return_keys=context is not None)
    outputs, key_logits = result if context is not None else (result, None)
    return base, context, keys, outputs, key_logits


def training_loss(model, batch, band_weights, hazard_rates, eggs):
    base, context, keys, logits, key_logits = run_batch(model, batch)
    seq, upgrades, counts, globals_, characters, bosses, floors, targets, masks, terminal = base
    key_labels, key_masks = keys if keys is not None else (None, None)
    losses = value_loss_components(logits, targets, masks, floors, globals_, band_weights, hazard_rates,
        terminal_floors=terminal, key_logits=key_logits, key_labels=key_labels, key_masks=key_masks)
    monoton = monotonic_counterfactual_loss(model, logits, seq, upgrades, counts, globals_, characters,
        bosses, floors, eggs, context=context, key_labels=key_labels, key_masks=key_masks)
    return losses["total"] + Config.MONOTONIC_LOSS_WEIGHT * monoton


def backward_batch(model, batch, band_weights, hazard_rates, eggs, parameters):
    loss = training_loss(model, batch, band_weights, hazard_rates, eggs)
    if not torch.isfinite(loss):
        raise ValueError("Non-finite A15 loss")
    loss.backward()
    torch.nn.utils.clip_grad_norm_(parameters, SETTINGS["gradient_clip"], error_if_nonfinite=True)
    return loss.detach()


def macro_by_seed(groups):
    if not groups:
        raise ValueError("No observed outcomes for required A15 metric")
    return statistics.mean(statistics.mean(v) for v in groups.values())


@torch.no_grad()
def evaluate(model, records, common_rates, *, historical=False):
    model.eval()
    role_bce, role_mae, sizes = {}, {}, {}
    probs, labels, masks, weights = [], [], [], []
    for role in ROLES:
        rows = records[role]
        near, terminal_errors = defaultdict(list), defaultdict(list)
        row_counts = Counter(seed for seed, _ in rows)
        for offset in range(0, len(rows), 64):
            chunk = rows[offset:offset+64]
            base, _, _, output, _ = run_batch(model, default_collate([r for _, r in chunk]))
            floor, y, mask, last = base[-4:]
            d = distribution(output, floor, model.model_config["resolution_mode"])
            pred = torch.cat((d["milestones"], d["heart_probability"][:, None]), 1).cpu().numpy()
            f, t, known = floor.cpu().numpy(), last.cpu().numpy(), mask[:, -1].bool().cpu().numpy()
            endpoints = np.array((17, 34, 51, 57))
            reached = t[:, None] >= endpoints
            valid = (f[:, None] < endpoints) & (known[:, None] | reached)
            if historical:
                probs.append(pred)
                labels.append(np.column_stack((reached, y[:, -1].cpu().numpy())))
                masks.append(np.column_stack((valid, known)))
                weights.extend(1/row_counts[seed] for seed, _ in chunk)
                continue
            p34 = np.clip(pred[:, 1].astype(np.float64), 1e-7, 1-1e-7)
            bce = -np.where(reached[:, 1], np.log(p34), np.log1p(-p34))
            err = np.abs(d["expected_floor"].cpu().numpy().astype(np.float64) - t)
            for i, (seed, _) in enumerate(chunk):
                if valid[i, 1] and 17 <= f[i] <= 32:
                    near[seed].append(float(bce[i]))
                if known[i]:
                    terminal_errors[seed].append(float(err[i]))
        if not historical:
            role_bce[role] = macro_by_seed(near)
            role_mae[role] = macro_by_seed(terminal_errors)
            sizes[role] = len(near)
    if historical:
        result = nll_metrics(np.concatenate(probs), np.concatenate(labels), np.concatenate(masks),
                             common_rates, weights)
        return float(result["common_nll"])
    return dict(reach34=statistics.mean(role_bce.values()), reach34_by_role=role_bce,
                floor_mae=statistics.mean(role_mae.values()), floor_mae_by_role=role_mae,
                act2_seeds_by_role=sizes)


def offline_gate(parent, candidate):
    return (candidate["reach34"] < parent["reach34"] and
            all(candidate["reach34_by_role"][r] <= parent["reach34_by_role"][r] + .02 for r in ROLES) and
            candidate["floor_mae"] <= parent["floor_mae"] + .5 and
            candidate["human_common_nll"] <= parent["human_common_nll"] + .02)


def train_pilot(ai_dir, human_dir, parent_path, out, *, device="cpu"):
    if device not in ("cpu", "cuda"):
        raise ValueError("A15 device must be cpu or cuda")
    if device == "cpu":
        return _train_pilot(ai_dir, human_dir, parent_path, out, torch.device("cpu"))
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA requested but unavailable; A15 training did not fall back to CPU")
    target = torch.device("cuda", torch.cuda.current_device())
    torch.cuda.reset_peak_memory_stats(target)
    try:
        with cuda_ieee_fp32():
            return _train_pilot(ai_dir, human_dir, parent_path, out, target)
    except torch.OutOfMemoryError:
        print(json.dumps(dict(event="cuda_oom", device=str(target), **cuda_peak(target))),
              file=sys.stderr, flush=True)
        raise


def _train_pilot(ai_dir, human_dir, parent_path, out, device):
    on_cuda = device.type == "cuda"
    runtime = dict(device=str(device), precision="fp32", torch=str(torch.__version__))
    if on_cuda:
        runtime.update(gpu=torch.cuda.get_device_name(device), cuda=torch.version.cuda, tf32=False)
    ai_manifest = audit_files(ai_dir, "headless-a15-v1")
    human_manifest = audit_files(human_dir, "human-a15plus-v1")
    if not ai_manifest["coverage"]["passed"] or not human_manifest["historical_coverage_passed"]:
        raise ValueError("A15 role/split coverage gate failed; see the dataset manifest")
    if file_sha256(parent_path) != PARENT_SHA or ai_manifest["parent_sha256"] != PARENT_SHA:
        raise ValueError("A15 parent does not match the frozen checkpoint")
    out = Path(out)
    if out.exists():
        raise FileExistsError(out)
    print(json.dumps(dict(event="loading_a15", runtime=runtime)), flush=True)
    torch.set_num_threads(4)
    torch.manual_seed(SETTINGS["seed"])
    rng = random.Random(SETTINGS["seed"])
    parent, vocabulary, encoder = load_checkpoint(parent_path, map_location="cpu")
    architecture, metadata = parent["model_config"], parent["metadata"]
    objective = metadata["training_objective"]
    stats = metadata["baseline_statistics"]
    common = stats["common"]["global"]["rates"]
    rates = stats["resolution_statistics"][architecture["resolution_mode"]]["rates"]
    band_weights = torch.tensor(metadata["dataset"]["difficulty_weights"], dtype=torch.float32)
    if band_weights.shape != (6,) or not torch.isfinite(band_weights).all() or (band_weights[3:] <= 0).any():
        raise ValueError("Parent A15+ weights are incomplete")
    ai = load_records(ai_dir, vocabulary, encoder, architecture, is_ai=True)
    human = load_records(human_dir, vocabulary, encoder, architecture, is_ai=False)
    model = STSValueNetwork(**architecture).cpu()
    model.load_state_dict(parent["model_state_dict"])
    checkpoint_model = copy.deepcopy(model) if on_cuda else model
    model.to(device)
    band_weights = band_weights.to(device)
    rates = torch.as_tensor(rates, dtype=torch.float32, device=device)
    parameters = configure_head(model)
    eggs = [vocabulary.item2id[n] for n in EGG_RELIC_IDS if n in vocabulary.item2id]
    fingerprints = {name: file_sha256(Path(p) / "dataset_manifest.json")
                    for name, p in (("ai", ai_dir), ("historical", human_dir))}

    def metrics():
        result = evaluate(model, ai["val"], common)
        result["human_common_nll"] = evaluate(model, human["val"], common, historical=True)
        if not math.isfinite(result["human_common_nll"]):
            raise ValueError("Missing historical common NLL coverage")
        return result

    with inherited_objective(objective):
        preflight = None
        if on_cuda:
            smoke_batch = next(batches(ai["train"], human["train"], random.Random(SETTINGS["seed"])))
            if len(smoke_batch[0]) != SETTINGS["batch_size"]:
                raise ValueError("CUDA preflight requires a full A15 batch")
            model.eval()
            with torch.random.fork_rng(devices=[device.index]):
                loss = backward_batch(model, smoke_batch, band_weights, rates, eggs, parameters)
            model.zero_grad(set_to_none=True)
            checkpoint_model.load_state_dict(model.state_dict())
            if not all(torch.equal(t, parent["model_state_dict"][name])
                       for name, t in checkpoint_model.state_dict().items()):
                raise ValueError("CUDA preflight changed a parent tensor")
            preflight = dict(batch_size=len(smoke_batch[0]), loss=float(loss), **cuda_peak(device))
            print(json.dumps(dict(event="cuda_preflight_passed", **preflight)), flush=True)
        out.mkdir(parents=True, exist_ok=False)
        optimizer = torch.optim.AdamW(parameters, lr=SETTINGS["lr"], weight_decay=SETTINGS["weight_decay"])
        parent_metrics = metrics()
        print(json.dumps(dict(event="parent_metrics", metrics=parent_metrics)), flush=True)
        trials = []
        for epoch in range(1, SETTINGS["epochs"]+1):
            if on_cuda:
                torch.cuda.reset_peak_memory_stats(device)
            # Frozen trunk stays in eval mode; gradients still reach value_head.
            model.eval()
            losses = []
            for batch in batches(ai["train"], human["train"], rng):
                optimizer.zero_grad(set_to_none=True)
                loss = backward_batch(model, batch, band_weights, rates, eggs, parameters)
                optimizer.step()
                losses.append(float(loss))
            if on_cuda:
                checkpoint_model.load_state_dict(model.state_dict())
            snapshot = checkpoint_model.state_dict()
            audit_frozen(snapshot, parent["model_state_dict"])
            report = metrics()
            filename = f"epoch-{epoch}.pth"
            trial = dict(epoch=epoch, average_loss=statistics.mean(losses), steps=len(losses),
                         file=filename, metrics=report, offline_gate_passed=offline_gate(parent_metrics, report))
            if on_cuda:
                trial["cuda_memory"] = cuda_peak(device)
            new_metadata = copy.deepcopy(metadata)
            new_metadata["finetune"] = dict(schema=SCHEMA, settings=SETTINGS, epoch=epoch,
                parent_sha256=PARENT_SHA, datasets=fingerprints, runtime=runtime, promotable=False)
            checkpoint = out / filename
            save_checkpoint(checkpoint, checkpoint_model, architecture, vocabulary, encoder, new_metadata)
            restored, _, _ = load_checkpoint(checkpoint, map_location="cpu")
            if not all(torch.equal(value, restored["model_state_dict"][name])
                       for name, value in snapshot.items()):
                raise ValueError("A15 checkpoint changed during round trip")
            trials.append({**trial, "checkpoint_sha256": file_sha256(checkpoint)})
            write_json(out / f"epoch-{epoch}.json", trials[-1])
            print(json.dumps(trials[-1]), flush=True)
        if file_sha256(parent_path) != PARENT_SHA:
            raise ValueError("Parent changed during A15 tuning")
        if audit_files(ai_dir, "headless-a15-v1") != ai_manifest or audit_files(human_dir, "human-a15plus-v1") != human_manifest:
            raise ValueError("A15 dataset changed during training")
    # First select by the primary criterion, then enforce the independent guards.
    best = min(trials, key=lambda row: (row["metrics"]["reach34"], row["epoch"]))
    result = dict(schema=SCHEMA, parent_sha256=PARENT_SHA, datasets=fingerprints, settings=SETTINGS, runtime=runtime,
                  parent_metrics=parent_metrics, trials=trials, selected=best if best["offline_gate_passed"] else None,
                  best_epoch=best["epoch"], evaluation_only=True)
    if on_cuda:
        result["cuda_preflight"] = preflight
    write_json(out / "offline-report.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    p = subs.add_parser("human")
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p = subs.add_parser("train")
    for k in ("ai", "human", "parent", "out"):
        p.add_argument("--"+k, type=Path, required=True)
    p.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = parser.parse_args(argv)
    if args.cmd == "human":
        m = prepare_human(args.archive, args.out)
        print(json.dumps({k: m[k] for k in ("historical_coverage_passed", "seed_counts", "row_counts")}))
    else:
        r = train_pilot(args.ai, args.human, args.parent, args.out, device=args.device)
        print(json.dumps({"offline_gate_passed": r["selected"] is not None, "best_epoch": r["best_epoch"]}))


if __name__ == "__main__":
    main()
