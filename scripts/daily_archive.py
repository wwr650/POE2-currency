#!/usr/bin/env python
"""每日归档脚本：将前一天的快照打包上传 R2，然后删除本地原始文件。

设计给 GitHub Actions ``daily-archive-r2.yml`` 工作流使用：

    python scripts/daily_archive.py [YYYY-MM-DD]

环境变量（必填）：
    R2_ACCOUNT_ID          Cloudflare Account ID
    R2_ACCESS_KEY_ID       R2 API Token Access Key
    R2_SECRET_ACCESS_KEY   R2 API Token Secret Key
    R2_BUCKET              Bucket 名称（默认 poe2-snapshots）

可选环境变量：
    R2_PREFIX              归档前缀（默认 archives/）
    TZ                     时区（Action 中设为 Asia/Shanghai）

行为：
    1. 确定目标日期（参数传入或北京时间前一天）
    2. 匹配 data/snapshots/summary_YYYYMMDD_*.json
    3. 打包为 zip → 上传到 R2 archives/YYYY/MM/poe2_YYYY-MM-DD.zip
    4. 更新 R2 中的 latest_manifest.json
    5. 删除已归档的本地文件
    6. 追加 data/archive_log.json
    7. 幂等：若 R2 已存在该 zip 则跳过上传，仅执行清理
"""
from __future__ import annotations

import json
import os
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import boto3
from botocore.config import Config

# ── 配置 ──────────────────────────────────────────────────────────────────────
R2_ACCOUNT_ID = os.environ.get("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.environ.get("R2_BUCKET", "poe2-currency")
R2_PREFIX = os.environ.get("R2_PREFIX", "archives/")

SNAPSHOT_DIR = Path("data/snapshots")
ARCHIVE_LOG = Path("data/archive_log.json")
MANIFEST_KEY = "latest_manifest.json"
LOG_KEY = "archive_log.json"


def get_r2_client():
    """创建 S3 兼容客户端指向 Cloudflare R2。"""
    if not all([R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY]):
        print("❌ R2 环境变量未配置（R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY）")
        sys.exit(1)
    return boto3.client(
        "s3",
        endpoint_url=f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4", connect_timeout=15, read_timeout=60),
    )


def get_target_date(arg: str | None) -> str:
    """确定归档目标日期（北京时间）。"""
    if arg and arg.strip():
        date_str = arg.strip()
        # 验证格式
        datetime.strptime(date_str, "%Y-%m-%d")
        return date_str
    # 前一天（TZ 环境变量已在 Action 中设为 Asia/Shanghai）
    tz = timezone(timedelta(hours=8))
    yesterday = datetime.now(tz) - timedelta(days=1)
    return yesterday.strftime("%Y-%m-%d")


def find_snapshots(date_str: str) -> list[Path]:
    """查找目标日期的快照文件。"""
    date_compact = date_str.replace("-", "")  # YYYYMMDD
    pattern = f"summary_{date_compact}_*.json"
    if not SNAPSHOT_DIR.exists():
        return []
    return sorted(SNAPSHOT_DIR.glob(pattern))


def create_zip(files: list[Path], date_str: str) -> tuple[BytesIO, int]:
    """将快照文件打包为 zip（DEFLATED 压缩），返回内存中的 zip 和原始总大小。"""
    buffer = BytesIO()
    total_raw = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in files:
            zf.write(f, arcname=f.name)
            total_raw += f.stat().st_size
    buffer.seek(0)
    return buffer, total_raw


def r2_key_exists(s3, key: str) -> bool:
    """检查 R2 中是否已存在指定 key。"""
    try:
        s3.head_object(Bucket=R2_BUCKET, Key=key)
        return True
    except s3.exceptions.ClientError:
        return False
    except Exception:
        return False


def upload_archive(s3, buffer: BytesIO, key: str, zip_size: int, file_count: int, date_str: str) -> dict:
    """上传 zip 到 R2 并返回归档记录。"""
    s3.put_object(
        Bucket=R2_BUCKET,
        Key=key,
        Body=buffer,
        ContentType="application/zip",
    )
    return {
        "date": date_str,
        "key": key,
        "size": zip_size,
        "file_count": file_count,
        "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
    }


def load_manifest(s3) -> dict:
    """从 R2 下载 latest_manifest.json，不存在则返回空结构。"""
    try:
        resp = s3.get_object(Bucket=R2_BUCKET, Key=MANIFEST_KEY)
        return json.loads(resp["Body"].read().decode("utf-8"))
    except Exception:
        return {"updated_at": "", "archives": []}


def save_manifest(s3, manifest: dict) -> None:
    """回写 manifest 到 R2。"""
    body = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    s3.put_object(Bucket=R2_BUCKET, Key=MANIFEST_KEY, Body=body, ContentType="application/json")


def update_archive_log(s3, log_entry: dict) -> None:
    """追加操作日志到 R2 archive_log.json。"""
    try:
        resp = s3.get_object(Bucket=R2_BUCKET, Key=LOG_KEY)
        logs = json.loads(resp["Body"].read().decode("utf-8"))
    except Exception:
        logs = []
    logs.append(log_entry)
    # 只保留最近 365 条
    logs = logs[-365:]
    body = json.dumps(logs, ensure_ascii=False, indent=2).encode("utf-8")
    s3.put_object(Bucket=R2_BUCKET, Key=LOG_KEY, Body=body, ContentType="application/json")


def write_local_log(log_entry: dict) -> None:
    """写入本地 data/archive_log.json（供 data 分支 commit）。"""
    ARCHIVE_LOG.parent.mkdir(parents=True, exist_ok=True)
    logs = []
    if ARCHIVE_LOG.exists():
        try:
            logs = json.loads(ARCHIVE_LOG.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            logs = []
    logs.append(log_entry)
    logs = logs[-30:]  # 本地只保留最近 30 条
    ARCHIVE_LOG.write_text(
        json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def delete_snapshots(files: list[Path]) -> int:
    """删除已归档的快照文件，返回实际删除数。"""
    deleted = 0
    for f in files:
        try:
            f.unlink()
            deleted += 1
        except OSError as exc:
            print(f"  ⚠️ 删除 {f.name} 失败：{exc}")
    return deleted


def main() -> int:
    # 确定目标日期
    date_str = get_target_date(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"📅 归档目标日期：{date_str}")

    # 查找快照文件
    files = find_snapshots(date_str)
    if not files:
        print(f"⚠️ data/snapshots/ 中未找到 {date_str} 的快照文件，跳过归档。")
        return 0

    print(f"📦 找到 {len(files)} 个快照文件")

    # 连接 R2
    s3 = get_r2_client()

    # 构建 R2 key
    year, month = date_str[:4], date_str[5:7]
    r2_key = f"{R2_PREFIX}{year}/{month}/poe2_{date_str}.zip"

    # 幂等检查：若已存在则跳过上传，仅清理
    if r2_key_exists(s3, r2_key):
        print(f"ℹ️ R2 已存在 {r2_key}，跳过上传，仅执行本地清理。")
        archive_record = {
            "date": date_str,
            "key": r2_key,
            "file_count": len(files),
            "created_at": "skipped (already exists)",
        }
    else:
        # 打包
        zip_buffer, raw_size = create_zip(files, date_str)
        zip_size = len(zip_buffer.getvalue())
        print(f"   原始: {raw_size / 1024 / 1024:.2f} MB → 压缩后: {zip_size / 1024 / 1024:.2f} MB")

        # 上传
        archive_record = upload_archive(s3, zip_buffer, r2_key, zip_size, len(files), date_str)
        print(f"   ✅ 已上传到 R2: {r2_key}")

        # 更新 manifest
        manifest = load_manifest(s3)
        # 移除同日期旧记录（如有）
        manifest["archives"] = [a for a in manifest["archives"] if a.get("date") != date_str]
        manifest["archives"].append(archive_record)
        manifest["archives"].sort(key=lambda a: a["date"])
        manifest["updated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        save_manifest(s3, manifest)
        print(f"   📋 manifest 已更新（共 {len(manifest['archives'])} 个归档）")

    # 删除本地已归档文件
    deleted = delete_snapshots(files)
    print(f"🗑️ 已删除 {deleted}/{len(files)} 个本地快照文件")

    # 写入操作日志
    log_entry = {
        "action": "daily_archive",
        "date": date_str,
        "key": r2_key,
        "files_found": len(files),
        "files_deleted": deleted,
        "at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
    }
    update_archive_log(s3, log_entry)
    write_local_log(log_entry)
    print(f"📝 日志已记录")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
