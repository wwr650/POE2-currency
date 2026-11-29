"""Cloudflare R2 日级归档同步模块。

本地应用启动时调用 ``sync_from_r2()``，从 R2 下载尚未同步的日级归档 zip，
解压到 ``data/snapshots/``，再调用 ``storage.save_groups()`` 入库 SQLite。

配置来自 ``app.config``：
    R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET
    R2_ENABLED — 三项齐全才激活，否则本模块静默跳过。

状态文件 ``data/r2_status.json`` 记录已同步的归档日期列表，避免重复下载。
"""
from __future__ import annotations

import json
import logging
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from . import config, storage

log = logging.getLogger(__name__)


def _client():
    """创建 S3 兼容客户端指向 Cloudflare R2。"""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=f"https://{config.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=config.R2_ACCESS_KEY_ID,
        aws_secret_access_key=config.R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4", connect_timeout=15, read_timeout=60),
    )


# ─────────────────────────────────────────────────────────── 状态管理
def _load_status() -> dict[str, Any]:
    """读取本地 R2 同步状态。"""
    try:
        return json.loads(config.R2_STATUS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {"synced_dates": [], "last_sync": None}


def _save_status(status: dict[str, Any]) -> None:
    """保存 R2 同步状态。"""
    config.R2_STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.R2_STATUS_FILE.write_text(
        json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ─────────────────────────────────────────────────────────── R2 操作
def download_manifest(s3) -> dict[str, Any] | None:
    """从 R2 下载 latest_manifest.json，解析归档列表。"""
    try:
        resp = s3.get_object(Bucket=config.R2_BUCKET, Key="latest_manifest.json")
        return json.loads(resp["Body"].read().decode("utf-8"))
    except Exception as exc:
        log.warning("下载 R2 manifest 失败：%s", exc)
        return None


def download_archive(s3, key: str) -> bytes | None:
    """下载指定 key 的 zip 归档，返回二进制内容。"""
    try:
        resp = s3.get_object(Bucket=config.R2_BUCKET, Key=key)
        return resp["Body"].read()
    except Exception as exc:
        log.warning("下载 R2 归档 %s 失败：%s", key, exc)
        return None


def extract_zip(zip_bytes: bytes, target_dir: Path) -> list[Path]:
    """解压 zip 到目标目录，返回解压出的文件列表。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    extracted = []
    with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zf:
        for name in zf.namelist():
            if not name.endswith(".json"):
                continue
            out_path = target_dir / name
            # 安全：防止 zip path traversal
            if not str(out_path.resolve()).startswith(str(target_dir.resolve())):
                log.warning("跳过可疑 zip 条目：%s", name)
                continue
            with zf.open(name) as src, open(out_path, "wb") as dst:
                dst.write(src.read())
            extracted.append(out_path)
    return extracted


# ─────────────────────────────────────────────────────────── 入库
def ingest_snapshot_file(path: Path, existing: set[str]) -> dict[str, Any] | None:
    """把单个解压出来的快照文件入库（跳过已有时间点）。"""
    payload = storage.read_json(path, None)
    if not payload:
        return None
    from . import parser
    data = parser.data_of(payload)
    if not data:
        return None
    meta = parser.meta_of(payload)
    fetched_at = str(meta.get("fetched_at") or "") or storage.iso_from_latest_datetime(data)
    key = str(fetched_at)[:19]
    if key and key in existing:
        return {"skipped_dup": True}
    summary = storage.save_groups(
        data, source=f"r2:{path.name}", fetched_at=fetched_at,
        write_snapshot_file=False, write_latest=False,
    )
    if key:
        existing.add(key)
    return summary


# ─────────────────────────────────────────────────────────── 主入口
def sync_from_r2() -> dict[str, Any]:
    """从 R2 同步历史日级归档（启动时调用）。

    返回同步结果摘要字典，不抛异常。
    """
    if not config.R2_ENABLED:
        return {"ok": True, "skipped": True, "reason": "R2 未配置（缺少环境变量）"}

    s3 = _client()

    # 获取 manifest
    manifest = download_manifest(s3)
    if not manifest or not manifest.get("archives"):
        return {"ok": True, "synced": 0, "reason": "R2 manifest 为空或不存在"}

    # 加载本地已同步状态
    status = _load_status()
    synced_dates = set(status.get("synced_dates", []))

    # 找出未同步的归档
    pending = [a for a in manifest["archives"] if a.get("date") not in synced_dates]
    if not pending:
        log.info("R2 同步检查：%s 个归档已全部同步", len(manifest["archives"]))
        return {"ok": True, "synced": 0, "reason": "无新增归档",
                "total_archives": len(manifest["archives"])}

    log.info("R2 发现 %s 个未同步归档（共 %s 个）", len(pending), len(manifest["archives"]))

    # 准备入库去重集合
    storage.init_db()
    existing_stamps = storage.existing_snapshot_stamps()

    total_ingested = 0
    total_skipped = 0
    new_dates = []

    for archive in pending:
        date = archive.get("date", "")
        key = archive.get("key", "")
        if not key:
            continue

        # 下载 zip
        zip_bytes = download_archive(s3, key)
        if zip_bytes is None:
            log.warning("跳过归档 %s（下载失败）", date)
            continue

        # 解压到 data/snapshots/
        extracted = extract_zip(zip_bytes, config.SNAPSHOT_DIR)
        log.debug("归档 %s 解压出 %s 个文件", date, len(extracted))

        # 保存 zip 到本地 archives 目录（可选，用于校验）
        local_zip = config.R2_ARCHIVE_DIR / f"poe2_{date}.zip"
        try:
            local_zip.write_bytes(zip_bytes)
        except OSError:
            pass  # 非关键，不影响入库

        # 逐个入库
        ingested = 0
        for fpath in extracted:
            try:
                res = ingest_snapshot_file(fpath, existing_stamps)
                if res and not res.get("skipped_dup"):
                    ingested += 1
                else:
                    total_skipped += 1
            except Exception as exc:
                log.warning("入库快照 %s 失败：%s", fpath.name, exc)

        total_ingested += ingested
        new_dates.append(date)
        log.info("归档 %s：解压 %s，新增入库 %s", date, len(extracted), ingested)

    # 更新状态
    if new_dates:
        synced_dates.update(new_dates)
        status["synced_dates"] = sorted(synced_dates)
        status["last_sync"] = storage.now_iso()
        status["total_snapshots"] = storage.snapshot_count()
        _save_status(status)

    result = {
        "ok": True,
        "synced": len(new_dates),
        "ingested": total_ingested,
        "skipped_dup": total_skipped,
        "total_archives": len(manifest["archives"]),
        "snapshot_total": storage.snapshot_count(),
    }
    log.info("R2 同步完成：%s", result)
    return result


def r2_status() -> dict[str, Any]:
    """返回当前 R2 同步状态摘要（供 API 查询）。"""
    if not config.R2_ENABLED:
        return {"enabled": False}
    status = _load_status()
    return {
        "enabled": True,
        "bucket": config.R2_BUCKET,
        "synced_count": len(status.get("synced_dates", [])),
        "last_sync": status.get("last_sync"),
        "total_snapshots": storage.snapshot_count(),
    }
