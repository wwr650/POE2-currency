#!/usr/bin/env python
"""一次性历史数据迁移：将现有 data/snapshots/ 中的全部快照按日期分组打包上传 R2。

用法：
    python scripts/migrate_to_r2.py [--dry-run] [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]

环境变量（必填）：
    POE2_R2_ACCOUNT_ID          Cloudflare Account ID
    POE2_R2_ACCESS_KEY_ID       R2 API Token Access Key
    POE2_R2_SECRET_ACCESS_KEY   R2 API Token Secret Key
    POE2_R2_BUCKET              Bucket 名称（默认 poe2-snapshots）

特性：
    - 按日期分组，每天一个 zip
    - 幂等：已存在于 R2 的日期跳过
    - 断点续传：进度写入 data/migrate_progress.json
    - --dry-run 模式只列出将要上传的内容，不实际上传
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import boto3
from botocore.config import Config

# ── 加载 .env 文件 ────────────────────────────────────────────────────────────
def _load_dotenv() -> None:
    """轻量级 .env 加载（与 app/config.py 同逻辑）。"""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv()

# ── 配置 ──────────────────────────────────────────────────────────────────────
R2_ACCOUNT_ID = os.environ.get("POE2_R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.environ.get("POE2_R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.environ.get("POE2_R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.environ.get("POE2_R2_BUCKET", "poe2-currency")
R2_PREFIX = os.environ.get("POE2_R2_PREFIX", "archives/")

SNAPSHOT_DIR = Path("data/snapshots")
PROGRESS_FILE = Path("data/migrate_progress.json")
MANIFEST_KEY = "latest_manifest.json"

_SNAPSHOT_RE = re.compile(r"summary_(\d{4})(\d{2})(\d{2})_(\d{6})")


def get_client():
    if not all([R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY]):
        print("❌ R2 环境变量未配置，请先设置 POE2_R2_* 变量")
        sys.exit(1)
    return boto3.client(
        "s3",
        endpoint_url=f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4", connect_timeout=15, read_timeout=120),
    )


def load_progress() -> set[str]:
    """加载已完成的日期集合。"""
    try:
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        return set(data.get("completed_dates", []))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def save_progress(completed: set[str]) -> None:
    """保存进度。"""
    PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS_FILE.write_text(json.dumps({
        "completed_dates": sorted(completed),
        "count": len(completed),
        "updated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def group_snapshots_by_date() -> dict[str, list[Path]]:
    """扫描快照目录，按日期分组。"""
    groups: dict[str, list[Path]] = defaultdict(list)
    if not SNAPSHOT_DIR.exists():
        return groups
    for f in sorted(SNAPSHOT_DIR.glob("summary_*.json")):
        m = _SNAPSHOT_RE.search(f.name)
        if not m:
            continue
        date_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        groups[date_str].append(f)
    return dict(groups)


def create_day_zip(files: list[Path]) -> tuple[BytesIO, int, int]:
    """将一天的快照打包为 zip，返回 (buffer, raw_size, zip_size)。"""
    buffer = BytesIO()
    raw_size = sum(f.stat().st_size for f in files)
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in files:
            zf.write(f, arcname=f.name)
    zip_size = buffer.tell()
    buffer.seek(0)
    return buffer, raw_size, zip_size


def r2_key_exists(s3, key: str) -> bool:
    try:
        s3.head_object(Bucket=R2_BUCKET, Key=key)
        return True
    except Exception:
        return False


def load_manifest(s3) -> dict:
    try:
        resp = s3.get_object(Bucket=R2_BUCKET, Key=MANIFEST_KEY)
        return json.loads(resp["Body"].read().decode("utf-8"))
    except Exception:
        return {"updated_at": "", "archives": []}


def save_manifest(s3, manifest: dict) -> None:
    body = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    s3.put_object(Bucket=R2_BUCKET, Key=MANIFEST_KEY, Body=body, ContentType="application/json")


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移历史快照到 R2")
    parser.add_argument("--dry-run", action="store_true", help="仅列出计划，不上传")
    parser.add_argument("--start-date", help="起始日期 YYYY-MM-DD（含）")
    parser.add_argument("--end-date", help="结束日期 YYYY-MM-DD（含）")
    args = parser.parse_args()

    print("=" * 60)
    print("  PoE2 快照历史迁移 → Cloudflare R2")
    print("=" * 60)

    # 分组
    groups = group_snapshots_by_date()
    if not groups:
        print(f"❌ {SNAPSHOT_DIR} 中未找到快照文件")
        return 1

    # 按日期排序
    all_dates = sorted(groups.keys())

    # 过滤范围
    if args.start_date:
        all_dates = [d for d in all_dates if d >= args.start_date]
    if args.end_date:
        all_dates = [d for d in all_dates if d <= args.end_date]

    # 加载进度
    completed = load_progress()
    pending_dates = [d for d in all_dates if d not in completed]

    total_files = sum(len(groups[d]) for d in all_dates)
    total_pending = sum(len(groups[d]) for d in pending_dates)
    total_size = sum(f.stat().st_size for d in all_dates for f in groups[d])

    print(f"\n📊 统计：")
    print(f"   日期范围：{all_dates[0]} ~ {all_dates[-1]}")
    print(f"   总天数：{len(all_dates)}")
    print(f"   总文件：{total_files}，总计 {total_size / 1024 / 1024:.1f} MB")
    print(f"   已迁移：{len(completed)} 天")
    print(f"   待迁移：{len(pending_dates)} 天（{total_pending} 个文件）")

    if args.dry_run:
        print("\n🔍 DRY-RUN 模式，不会实际上传：")
        for d in pending_dates[:10]:
            print(f"   {d}: {len(groups[d])} 文件")
        if len(pending_dates) > 10:
            print(f"   ... 还有 {len(pending_dates) - 10} 天")
        return 0

    if not pending_dates:
        print("\n✅ 所有历史快照已迁移完毕！")
        return 0

    # 连接 R2
    s3 = get_client()
    manifest = load_manifest(s3)
    existing_dates = {a["date"] for a in manifest.get("archives", [])}

    print(f"\n🚀 开始迁移 {len(pending_dates)} 天数据...\n")

    migrated = 0
    skipped_remote = 0
    failed = 0

    for i, date_str in enumerate(pending_dates, 1):
        files = groups[date_str]
        year, month = date_str[:4], date_str[5:7]
        r2_key = f"{R2_PREFIX}{year}/{month}/poe2_{date_str}.zip"

        # 双重幂等：本地进度 + 远端检查
        if date_str in existing_dates:
            completed.add(date_str)
            skipped_remote += 1
            continue
        if r2_key_exists(s3, r2_key):
            completed.add(date_str)
            skipped_remote += 1
            continue

        # 打包
        try:
            zip_buf, raw_size, zip_size = create_day_zip(files)
        except Exception as exc:
            print(f"  [{i}/{len(pending_dates)}] {date_str}: ❌ 打包失败 - {exc}")
            failed += 1
            continue

        # 上传
        try:
            s3.put_object(
                Bucket=R2_BUCKET, Key=r2_key, Body=zip_buf,
                ContentType="application/zip",
            )
        except Exception as exc:
            print(f"  [{i}/{len(pending_dates)}] {date_str}: ❌ 上传失败 - {exc}")
            failed += 1
            continue

        # 更新 manifest
        record = {
            "date": date_str,
            "key": r2_key,
            "size": zip_size,
            "file_count": len(files),
            "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        }
        manifest["archives"].append(record)
        manifest["archives"].sort(key=lambda a: a["date"])
        manifest["updated_at"] = record["created_at"]

        completed.add(date_str)
        migrated += 1

        ratio = (1 - zip_size / raw_size) * 100 if raw_size else 0
        print(f"  [{i}/{len(pending_dates)}] {date_str}: "
              f"{len(files)} 文件 {raw_size/1024:.0f}KB → {zip_size/1024:.0f}KB ({ratio:.0f}% 压缩)")

        # 每 10 天保存一次进度 + 更新 manifest
        if migrated % 10 == 0:
            save_progress(completed)
            save_manifest(s3, manifest)

    # 最终保存
    save_progress(completed)
    save_manifest(s3, manifest)

    print(f"\n{'=' * 60}")
    print(f"  迁移完成！")
    print(f"  新上传：{migrated} 天")
    print(f"  跳过（已存在）：{skipped_remote} 天")
    print(f"  失败：{failed} 天")
    print(f"  总计已迁移：{len(completed)}/{len(all_dates)} 天")
    print(f"{'=' * 60}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
