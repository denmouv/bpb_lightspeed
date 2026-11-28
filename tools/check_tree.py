"""仓库自检：文件清单指纹、禁用目录与禁用文件。

用法（仓库根）：

    python tools/check_tree.py          # 校验（失败退出码 1）
    python tools/check_tree.py --write  # 重算并写回 VERSION.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_PATH = ROOT / "VERSION.json"
SCHEMA = "bpb.public.tree.v1"

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv"}
SKIP_FILES = {"VERSION.json"}
FORBIDDEN_DIRS = {"825", "web", "eval", "train", "tools_internal"}
FORBIDDEN_GLOBS = ("*.pck", "decrypted*", "extracted*", "*.gde", "*.tscn", "*.import")


def iter_files() -> list[Path]:
    out: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name in SKIP_FILES:
            continue
        out.append(path)
    return out


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(files: list[Path]) -> tuple[str, list[dict[str, str]]]:
    rows = []
    for path in files:
        rows.append(
            {
                "path": path.relative_to(ROOT).as_posix(),
                "sha256": sha256_of(path),
            }
        )
    rows.sort(key=lambda row: row["path"])
    blob = "\n".join(f"{row['sha256']}  {row['path']}" for row in rows)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest(), rows


def check_forbidden(files: list[Path]) -> list[str]:
    problems = []
    for path in files:
        rel = path.relative_to(ROOT)
        for part in rel.parts[:-1]:
            if part in FORBIDDEN_DIRS:
                problems.append(f"禁用目录：{rel.as_posix()}")
                break
        for pattern in FORBIDDEN_GLOBS:
            if path.match(pattern):
                problems.append(f"禁用文件：{rel.as_posix()}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出树自检")
    parser.add_argument("--write", action="store_true", help="重算并写回 VERSION.json")
    args = parser.parse_args(argv)

    files = iter_files()
    problems = check_forbidden(files)
    if problems:
        for item in problems:
            print(item)
        return 1

    digest, rows = manifest(files)
    counts = {
        "total": len(rows),
        "sim_modules": sum(1 for r in rows if r["path"].startswith("code/python/sim/") and r["path"].endswith(".py")),
        "layout_modules": sum(1 for r in rows if r["path"].startswith("code/python/layout/") and r["path"].endswith(".py")),
        "data_files": sum(1 for r in rows if r["path"].startswith("data/catalogs/")),
    }

    if args.write:
        previous = {}
        if VERSION_PATH.is_file():
            previous = json.loads(VERSION_PATH.read_text(encoding="utf-8"))
        payload = {
            "schema": SCHEMA,
            "sim_version": previous.get("sim_version", "1.995"),
            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "counts": counts,
            "manifest_sha256": digest,
            "files": rows,
        }
        VERSION_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"已写 VERSION.json：{counts}，指纹 {digest[:16]}…")
        return 0

    if not VERSION_PATH.is_file():
        print("缺 VERSION.json；先跑 --write")
        return 1
    payload = json.loads(VERSION_PATH.read_text(encoding="utf-8"))
    if payload.get("schema") != SCHEMA:
        print(f"VERSION.json schema 不符：{payload.get('schema')!r}")
        return 1
    if payload.get("manifest_sha256") != digest:
        print("清单指纹不符：重算 %s…，记录 %s…" % (digest[:16], str(payload.get("manifest_sha256"))[:16]))
        return 1
    if payload.get("counts") != counts:
        print(f"文件计数不符：重算 {counts}，记录 {payload.get('counts')}")
        return 1
    print(f"自检通过：{counts['total']} 文件，指纹 {digest[:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
