#!/usr/bin/env python
"""一次性创建 data 分支（保留代码 + 当天数据）。

用法：
    python scripts/setup_data_branch.py [--force]

行为：
    1. 从当前 main HEAD 创建 data 分支（保留所有代码文件）
    2. 删除非当天历史快照（只保留今天的文件作为初始数据）
    3. 提交并推送到 origin/data

如果 data 分支已存在，默认跳过。加 --force 覆盖。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
TODAY = datetime.now(TZ).strftime("%Y%m%d")
SNAPSHOT_DIR = Path("data/snapshots")


def run(cmd: str, check: bool = True) -> str:
    """执行命令并返回 stdout。"""
    print(f"  $ {cmd}")
    result = subprocess.run(
        cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and result.returncode != 0:
        print(f"  ❌ 失败：{result.stderr.strip()}")
        sys.exit(1)
    return result.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="创建 data 分支")
    parser.add_argument("--force", action="store_true", help="强制重建（删除已有 data 分支）")
    parser.add_argument("--dry-run", action="store_true", help="仅显示计划操作")
    args = parser.parse_args()

    # 确认在 main 分支
    current = run("git branch --show-current")
    if current != "main":
        print(f"⚠️  当前在 {current} 分支，请先切到 main")
        return 1

    # 检查 data 分支是否已存在
    branches = run("git branch --list data")
    remote_branches = run("git branch -r --list origin/data")
    if branches or remote_branches:
        if args.force:
            print(f"  data 分支已存在，--force 模式将重建")
        else:
            print(f"ℹ️  data 分支已存在，跳过创建。使用 --force 重建。")
            return 0

    # 统计当天文件
    today_files = list(SNAPSHOT_DIR.glob(f"summary_{TODAY}_*.json"))
    all_files = list(SNAPSHOT_DIR.glob("summary_*.json"))
    old_files = [f for f in all_files if f not in today_files]

    print(f"\n📋 计划：")
    print(f"   当天日期：{TODAY}")
    print(f"   当天快照：{len(today_files)} 个（保留）")
    print(f"   历史快照：{len(old_files)} 个（从 data 分支初始提交中排除）")
    print(f"   代码文件：app/, scripts/, requirements.txt（保留）")

    if args.dry_run:
        print("\n🔍 DRY-RUN 模式，不执行任何操作。")
        return 0

    if not old_files and not today_files:
        print("⚠️  没有找到任何快照文件，data 分支将为空。")

    print("\n🚀 开始创建 data 分支...\n")

    # 创建 data 分支（从 main HEAD）
    run("git branch data main")
    print()

    # 在 data 分支上操作
    run("git checkout data")
    print()

    # 删除非当天历史快照
    if old_files:
        print(f"\n🗑️ 删除 {len(old_files)} 个历史快照...")
        # 使用 git rm 批量删除
        batch_size = 50
        for i in range(0, len(old_files), batch_size):
            batch = old_files[i:i + batch_size]
            paths = " ".join(f'"{f}"' for f in batch)
            run(f"git rm -f {paths}", check=False)
        print()

    # 提交
    run('git config user.name "wwr650"')
    run('git config user.email "wwr650@users.noreply.github.com"')

    # Check if there's anything to commit
    status = run("git status --porcelain")
    if status:
        run('git commit -m "init: data 分支（保留代码 + 当天快照）"')
    else:
        print("  工作树干净（无需额外 commit）")

    # 推送
    print("\n📤 推送到 origin/data...")
    run("git push origin data")

    # 切回 main
    run("git checkout main")

    print("\n✅ data 分支创建完成！")
    print(f"   - 包含代码文件（app/, scripts/, requirements.txt）")
    print(f"   - 保留当天 {len(today_files)} 个快照")
    print(f"   - 已推送到 origin/data")
    print(f"\n下一步：")
    print(f"   1. 到 GitHub Settings → Secrets 配置 R2 密钥")
    print(f"   2. 推送本次代码变更到 main（触发 sync-code-to-data）")
    print(f"   3. 手动触发 fetch-summary.yml 验证")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
