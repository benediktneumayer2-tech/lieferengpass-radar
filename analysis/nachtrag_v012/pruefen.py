"""Verify the registered JSON digests and the file bytes listed in the addendum."""
import argparse
import ast
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDENDUM_DIR = Path(__file__).resolve().parent
PLAN = "models/pruefplan.json"
PLAN_HASH = "35a230a0a9bd8da4810849d5599442d33bb44769431bfc29be093b8fd6974479"
ADDENDUM = str((ADDENDUM_DIR / "nachtrag_v0_1_2.json").relative_to(ROOT))
SOURCE = "src/stockout_at"
SCRIPTS = ("auswertung.py", "pruefen.py", "rueckblick.py")
HASH_LINE = re.compile(rb' "sha256": "([a-f0-9]{64})"(,?)')


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def registered_json(path: Path) -> dict:
    raw = path.read_bytes()
    lines = raw.split(b"\n")
    matches = [(i, m) for i, line in enumerate(lines) if (m := HASH_LINE.fullmatch(line))]
    if len(matches) != 1 or lines[-2:] != [b"}", b""]:
        raise ValueError(f"{path}: expected one top-level hash line and a final LF")
    index, match = matches[0]
    del lines[index]
    if not match[2]:
        if lines[index] != b"}" or not lines[index - 1].endswith(b","):
            raise ValueError(f"{path}: unexpected separator before last member")
        lines[index - 1] = lines[index - 1][:-1]
    actual = hashlib.sha256(b"\n".join(lines[:-1])).hexdigest()
    if actual != match[1].decode("ascii"):
        raise ValueError(f"{path}: incorrect embedded SHA-256, calculated {actual}")
    return json.loads(raw)


def verify_original(root: Path) -> dict:
    plan = registered_json(root / PLAN)
    if plan["sha256"] != PLAN_HASH:
        raise ValueError("Unexpected registered plan digest")
    for spec in plan["verfahren"].values():
        path = root / spec["datei"]
        if registered_json(path)["sha256"] != spec["sha256"]:
            raise ValueError(f"{path}: differs from the original plan")
    return plan


def verify_addendum(root: Path) -> dict:
    addendum = registered_json(root / ADDENDUM)
    for name, spec in addendum["dateien"].items():
        path = root / name
        if file_hash(path) != spec["datei_sha256"]:
            raise ValueError(f"{path}: differs from the release manifest")
        if "json_sha256" in spec and registered_json(path)["sha256"] != spec["json_sha256"]:
            raise ValueError(f"{path}: differs from the declared JSON digest")
    return addendum


def module_file(root: Path, name: str) -> Path | None:
    base = root / "src" / name.replace(".", "/")
    return next((path for path in (base.with_suffix(".py"), base / "__init__.py") if path.is_file()), None)


def imported_files(root: Path) -> list[str]:
    """Files under src/stockout_at/ that the addendum scripts import, directly or through other modules, from any
    import statement in the code, including those inside functions."""
    todo, seen = [(root / ADDENDUM).parent / name for name in SCRIPTS], set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        package = path.parent.relative_to(root / "src").parts if path.is_relative_to(root / SOURCE) else ()
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join([*package[:len(package) + 1 - node.level], *([node.module] if node.module else [])]
                                ) if node.level else node.module
                names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
            else:
                continue
            for name in names:
                parts = name.split(".")
                if parts[0] == "stockout_at":
                    todo += [file for i in range(len(parts)) if (file := module_file(root, ".".join(parts[:i + 1])))]
    return sorted(path.relative_to(root).as_posix() for path in seen if path.is_relative_to(root / SOURCE))


def verify_source(root: Path, addendum: dict) -> list[str]:
    """Files of the computed import closure and files in the addendum that are missing from either or differ."""
    declared, closure = addendum["quellcode"]["dateien"], imported_files(root)
    return sorted(name for name in declared.keys() | set(closure)
                  if name not in closure or declared.get(name) != file_hash(root / name))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", action="store_true", help="check the original frozen files alone")
    args = parser.parse_args()
    plan = verify_original(ROOT)
    for name in [PLAN, *(spec["datei"] for spec in plan["verfahren"].values())]:
        print(f'{registered_json(ROOT / name)["sha256"]}  {name}')
    if not args.original:
        addendum = verify_addendum(ROOT)
        changed = verify_source(ROOT, addendum)
        if changed:
            raise ValueError(f"src files differ from the addendum: {', '.join(changed)}")
        print(f'{addendum["sha256"]}  {ADDENDUM} ({len(addendum["dateien"])} linked files and the '
              f'{len(addendum["quellcode"]["dateien"])} imported files under {SOURCE}/ verified)')


if __name__ == "__main__":
    main()
