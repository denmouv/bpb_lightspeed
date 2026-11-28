"""sim.m5_game_run —— S5.151 sim M5 Part2 真游戏互搏批跑编排器（S5.151 P2）。

职责（S5.51/52/53 基建，portable backend 多实例）：
  1. prep    —— 任务依赖就位 + 任务分片文件：
     - seed save 目录复制到任务根（launch.py s553 槽从
       <BPB_WORK_DIR>/../save_backup_20260829_s524 读——相对路径依赖）
     - <任务根>/layout/eval/results/s553/ 目录 + {tag}_tasks_{iid}.jsonl
       （每实例一对 × FIGHTS/PAIR 场；任务行 {pidx,oidx}，重复=多场）
  2. launch  —— 调 train/launch.py --probe s553（探针 pck 须已构建为
     <BPB_WORK_DIR>/pcks/BackpackBattles_probeS553.pure.pck）跑一轮
     （先清 %TEMP% 探针 data/log 防跨轮累积，坑 S527-1 家族）；
     duration 默认 3600s 兜底——实例探针 DONE 后自 quit，monitor 全退早返
  3. status  —— 读各实例 data FIGHT 计数 vs 任务文件：打印完成/剩余；
     --truncate 截断任务文件（删已完成前 N 行——探针逐行消费；
     崩溃/超时实例重跑只跑剩余场次；已完成实例文件清空 → 下轮即 DONE 快退）
  4. table   —— 调 m5_real_table.main（data → canonical real 行表 +
     m5.layout_pairs.v1 + 审计），产出 <runtime>/artifacts/{tag}/

自愈纪律：实例崩溃由 launch monitor 记录（坑 105）退出 → status 判
不足 → 截断 → ≥2min 冷却（轮间天然满足，坑 168）→ 再 launch；单对
FIGHTS=40 预算缓冲探针 err=fb_no_trigger 跳过场（每实例预计损耗 ≤2）。
样本对（同层池，8 对 × 40 场预算 ≥300 有效场；布局=BuildEntry 静态，
层=p_n band，均以互搏战斗实例 dump 为准）：

  A m5g-3~421   3-6   (5v5)   E m5g-374~419  10-14 (14v13)
  B m5g-0~422   3-6   (5v4)   F m5g-411~413  10-14 (10v13)
  C m5g-2~287   7-9   (9v8)   G m5g-110~155  15+   (25v20)
  D m5g-414~415 7-9   (7v7)   H m5g-226~201  15+   (27v29)

用法（BPB_WORK_DIR=<runtime> 前置）：
  python -m sim.m5_game_run prep --reset
  python -m sim.m5_game_run launch --duration 3600
  python -m sim.m5_game_run status --truncate
  python -m sim.m5_game_run table
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from .m5_real_table import main as real_table_main  # noqa: E402

TAG = "m5p2"
INSTANCES = ["A", "B", "C", "D", "E", "F", "G", "H"]
FIGHTS_PER_PAIR = 40
# 对表 = scan 全量实测后的 entries 序（当前库过滤后可能 < 423 条——
# entries 仅含有效 run）→ prep 读 m5_pick_pairs 生成的 pairs_m5p2.json
# （放任务根，随 seed save 一起部署）；列表顺序 = 实例 A..H 对映
PAIRS_FILE_NAME = "pairs_m5p2.json"
SEED_DIR_NAME = "save_backup_20260829_s524"
# launch.py s553 槽依赖相对路径（BASE=<runtime>）
DEPS = ["layout/eval/results/s553"]


def _base() -> Path:
    return Path(os.environ.get("BPB_WORK_DIR", ".")).resolve()


def _load_pairs() -> list:
    """读对表 JSON（任务根 pairs_m5p2.json）→ [(pair_id,pidx,oidx,band)]。"""
    pf = _task_root() / PAIRS_FILE_NAME
    if not pf.exists():
        raise SystemExit("[m5_game_run] 缺对表 " + str(pf) +
                         "——先跑 sim.m5_pick_pairs --scan <scan输出> " +
                         "--out " + PAIRS_FILE_NAME)
    data = json.loads(pf.read_text(encoding="utf-8"))
    out = []
    for pr in data["pairs"]:
        out.append((pr["id"], pr["pidx"], pr["oidx"], pr["band"]))
    return out


def _task_root() -> Path:
    return _base().parent


def _home_root() -> Path:
    """主工作区根（D:/denmouv/backpack）。

    任务 worktree 结构硬性固定：repo 在 <tasks/{task}/repo> → 主区根 =
    __file__ 上溯 9 级（sim→python→code→825→repo→{task}→tasks→work→825
    →根）；校验后返回，防结构漂移静默错位。"""
    here = Path(__file__).resolve()
    root = here.parents[9]
    if not ((root / ".pi").is_dir() and
            (root / "825" / "work" / "portable_train").is_dir()):
        raise SystemExit("[m5_game_run] 主工作区根校验失败: " + str(root))
    return root


def _tasks_dir() -> Path:
    return _task_root() / DEPS[0]


def _task_file(iid: str) -> Path:
    return _tasks_dir() / f"{TAG}_tasks_{iid}.jsonl"


def _data_file(iid: str) -> Path:
    temp = Path(os.environ.get(
        "TEMP", r"C:\Users\Administrator\AppData\Local\Temp"))
    return temp / f"bpb_s553_{TAG}{iid}_data.txt"


def _log_file(iid: str) -> Path:
    temp = Path(os.environ.get(
        "TEMP", r"C:\Users\Administrator\AppData\Local\Temp"))
    return temp / f"bpb_s553_{TAG}{iid}.txt"


def _count_fights(iid: str) -> int:
    p = _data_file(iid)
    if not p.exists():
        return 0
    n = 0
    for line in p.read_text(encoding="utf-8",
                            errors="replace").splitlines():
        if line.startswith("FIGHT "):
            n += 1
    return n


def cmd_prep(args: argparse.Namespace) -> int:
    """依赖目录/seed save/任务分片就位（幂等；--reset 强制重建任务文件）。"""
    base = _base()
    task_root = _task_root()
    home = _home_root()
    seed_src = home / "825" / "work" / SEED_DIR_NAME
    seed_dst = task_root / SEED_DIR_NAME
    if not seed_dst.is_dir():
        if not seed_src.is_dir():
            print(f"[m5_game_run] 缺 seed save 源: {seed_src}", file=sys.stderr)
            return 1
        shutil.copytree(seed_src, seed_dst)
        print(f"[m5_game_run] seed save -> {seed_dst}")
    else:
        print(f"[m5_game_run] seed save 已在: {seed_dst}")
    tdir = _tasks_dir()
    tdir.mkdir(parents=True, exist_ok=True)
    if base.name == "runtime" or True:
        pass  # 无额外依赖
    changed = 0
    pairs = _load_pairs()
    if len(pairs) != len(INSTANCES):
        raise SystemExit("[m5_game_run] 对表须 8 对（现 " + str(len(pairs)) +
                         "）——先跑 sim.m5_pick_pairs 生成 " +
                         PAIRS_FILE_NAME)
    for (pair_id, pidx, oidx, band), iid in zip(pairs, INSTANCES):
        tf = _task_file(iid)
        if tf.exists() and not args.reset:
            n = sum(1 for _ in tf.open(encoding="utf-8"))
            print(f"[m5_game_run] {tf.name}: 已存在 {n} 行（跳过；"
                  f"--reset 重建）")
            continue
        with tf.open("w", encoding="utf-8") as f:
            for _ in range(FIGHTS_PER_PAIR):
                f.write(json_line(pidx, oidx))
        changed += 1
        print(f"[m5_game_run] {tf.name}: {FIGHTS_PER_PAIR} 行 "
              f"{pair_id} ({band})")
    print(f"[m5_game_run] prep done: {changed} 任务文件写入 "
          f"（每实例 {FIGHTS_PER_PAIR} 场预算）")
    return 0


def json_line(pidx: int, oidx: int) -> str:
    return json.dumps({"pidx": pidx, "oidx": oidx},
                      separators=(",", ":")) + "\n"


def cmd_launch(args: argparse.Namespace) -> int:
    """跑一轮互搏（launch.py s553 槽）。先清 TEMP 探针输出防跨轮累积
    （坑 S527-1 家族：追加模式跨实验累积——每轮必清，不设开关）。"""
    for iid in INSTANCES:
        for p in (_data_file(iid), _log_file(iid)):
            if p.exists():
                p.unlink()
    launch = Path(__file__).resolve().parents[1] / "train" / "launch.py"
    # m5_game_run.py 在 python/sim/ → parents[1] = python/ → train/launch.py
    if not launch.exists():
        print(f"[m5_game_run] launch.py 缺失: {launch}", file=sys.stderr)
        return 1
    env = dict(os.environ)
    env["BPB_WORK_DIR"] = str(_base())
    cmd = [sys.executable, str(launch), "--probe", "s553",
           "--instances", ",".join(INSTANCES), "--tag", TAG,
           "--mode", "backend", "--net-mode", "block",
           "--duration", str(args.duration)]
    print("[m5_game_run] " + " ".join(cmd))
    rc = subprocess.call(cmd, env=env)
    print(f"[m5_game_run] launch 轮结束 rc={rc}")
    return rc


def cmd_status(args: argparse.Namespace) -> int:
    """打印各实例完成/剩余；--truncate 截断任务文件（续跑面）。"""
    total_fights = 0
    remain_total = 0
    for iid in INSTANCES:
        tf = _task_file(iid)
        if not tf.exists():
            print(f"[m5_game_run] {iid}: 任务文件缺失")
            continue
        raw_lines = tf.read_text(encoding="utf-8").splitlines()
        lines = [ln for ln in raw_lines if ln.strip()]
        n_done = _count_fights(iid)
        n_line = len(lines)
        remain = max(0, n_line - n_done)
        done_flag = ""
        if n_done >= n_line and n_done > 0:
            done_flag = " COMPLETE"
        print(f"[m5_game_run] {iid}: FIGHT={n_done}/{n_line} "
              f"remain={remain}{done_flag}")
        total_fights += n_done
        if args.truncate and remain < n_line and n_line > 0:
            keep = lines[n_done:] if n_done < n_line else []
            with tf.open("w", encoding="utf-8") as f:
                f.write("\n".join(keep) + ("\n" if keep else ""))
            print(f"[m5_game_run] {iid}: 任务文件截断为 {len(keep)} 行")
        remain_total += remain
    print(f"[m5_game_run] total FIGHT={total_fights} "
          f"remain_lines={remain_total}")
    if total_fights >= FIGHTS_PER_PAIR * len(INSTANCES):
        print("[m5_game_run] 全部实例达预算 —— 批跑完成")
    return 0


def cmd_table(args: argparse.Namespace) -> int:
    """data → canonical real 行表/布局对/审计（落 <runtime>/artifacts/）。"""
    return real_table_main(["--tag", TAG,
                            "--instances", ",".join(INSTANCES)])


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sim.m5_game_run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_prep = sub.add_parser("prep", help="依赖就位 + 任务分片")
    p_prep.add_argument("--reset", action="store_true",
                        help="强制重建任务文件")
    p_launch = sub.add_parser("launch", help="跑一轮互搏批跑")
    p_launch.add_argument("--duration", type=int, default=3600,
                          help="launch monitor 兜底秒数（默认 3600）")
    p_status = sub.add_parser("status", help="完成度/续跑截断")
    p_status.add_argument("--truncate", action="store_true",
                          help="按已完成 FIGHT 数截断任务文件")
    sub.add_parser("table", help="落表（canonical real 行 + 布局对）")
    args = ap.parse_args(argv)
    if args.cmd == "prep":
        return cmd_prep(args)
    if args.cmd == "launch":
        return cmd_launch(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "table":
        return cmd_table(args)
    ap.error(f"未知子命令 {args.cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
