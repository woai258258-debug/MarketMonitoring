# -*- coding: utf-8 -*-
"""
check_build_needed.py — 判断是否要跑 run_yesterday.py（写 GitHub Actions 用）

退出码：0 = 需要构建；1 = 不需要（已有当日结果）
判定：
  1. data.json 里已有目标日 → 跳过
  2. raw_days/<date>.json 帖子数 >= --min-posts → 构建（正常路径）
  3. 有部分采集数据且北京时间 < 12 点 → 构建（早晨补跑）
  4. 北京时间 < 3 点 → 构建（自然窗口，哪怕数据少也走一次降级/兜底）
"""
import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from beijing_time import now_beijing_naive  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="目标日 YYYY-MM-DD（默认昨天）")
    ap.add_argument("--min-posts", type=int, default=800)
    args = ap.parse_args()

    now = now_beijing_naive()
    if args.date:
        target = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        target = now.date() - timedelta(days=1)
    ds = target.strftime("%Y-%m-%d")

    data_path = ROOT / "data.json"
    if data_path.exists():
        try:
            data = json.load(open(data_path, encoding="utf-8"))
            if any(d.get("date") == ds for d in data.get("daily_trends", [])):
                print(f"[判定] {ds} 已有结果，跳过构建")
                return 1
        except Exception as e:
            print(f"[判定] 读取 data.json 失败: {e}（继续）")

    raw_path = ROOT / "raw_days" / f"{target:%Y%m%d}.json"
    n = 0
    if raw_path.exists():
        try:
            n = len(json.load(open(raw_path, encoding="utf-8")))
        except Exception:
            n = 0
    print(f"[判定] {ds} 采集库 {n} 条（阈值 {args.min_posts}），当前 {now:%H:%M}")

    if n >= args.min_posts:
        return 0
    if n > 0 and now.hour < 12:
        return 0
    if now.hour < 3:
        return 0
    print(f"[判定] {ds} 数据不足且已过补跑窗口，跳过（等待采集器补数据后再跑）")
    return 1


if __name__ == "__main__":
    sys.exit(main())