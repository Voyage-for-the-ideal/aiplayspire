"""Bind the installed Java classes, Release worker and Python sources to one build."""
import argparse
import hashlib
import json
from pathlib import Path


MANIFEST = "release-components.json"


def inventory(root):
    paths = [root / name for name in ("native-bin/battle-engine-worker",
              "native-bin/battle-engine-worker.release.json", "tools/start-session.sh")]
    classes = root / "classes"
    for name in ("HeadlessSession", "HeadlessCombatExport", "HeadlessInteractionExport", "HeadlessFlowKernel"):
        paths.append(classes / f"{name}.class")
    paths.extend(classes.rglob("*.class"))
    for pkg in ("battle_engine", "sts_ai_framework", "selectcard"):
        base = root / "repo" / pkg
        if not base.is_dir() or base.is_symlink():
            raise ValueError(f"Missing installed package: {pkg}")
        paths.extend(base.rglob("*.py"))
    paths.extend((root / "repo/deploy/headless").glob("*.py"))
    result = {}
    for path in sorted(set(paths)):
        if not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError(f"Expected a regular installed component: {path}")
        with path.open("rb") as fp:
            result[path.relative_to(root).as_posix()] = hashlib.file_digest(fp, "sha256").hexdigest()
    return {"schema": "headless-release-components-v1", "files": result}


def verify(root):
    path = root / MANIFEST
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing verified Java/worker/Python release manifest")
    expected = json.loads(path.read_text(encoding="utf-8"))
    actual = inventory(root)
    if expected != actual:
        old = expected.get("files", {}) if isinstance(expected, dict) else {}
        current = actual["files"]
        changed = sorted(p for p in old.keys() | current.keys() if old.get(p) != current.get(p))
        raise ValueError("Installed release is mixed: " + ", ".join(changed[:8]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inventory", "verify"))
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        root = args.root.resolve(strict=True)
        if args.mode == "inventory":
            print(json.dumps(inventory(root), indent=2))
        else:
            verify(root)
    except (OSError, ValueError) as error:
        parser.exit(78, f"HEADLESS_RELEASE_MISMATCH: {error}\n")


if __name__ == "__main__":
    main()
