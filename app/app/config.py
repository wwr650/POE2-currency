"""全局配置：数据源、路径、抓取间隔、R2 存储。"""
from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------- 路径
BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------- .env 加载

def _load_dotenv() -> None:
    """轻量级 .env 文件加载（不依赖 python-dotenv）。

    读取项目根目录下的 .env 文件，将 KEY=VALUE 写入 os.environ（不覆盖已有值）。
    """
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            # 不覆盖系统已有的环境变量
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv()

DATA_DIR = BASE_DIR / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

#: 最新快照（项目根目录，需求指定，便于用户直接查看）
LATEST_JSON = BASE_DIR / "summary.json"
#: 带元数据的最新快照
LATEST_META_JSON = DATA_DIR / "summary.json"
#: 历史快照索引
INDEX_JSON = DATA_DIR / "index.json"
#: SQLite 主存储
DB_PATH = DATA_DIR / "prices.db"
#: 收益配置
PROFIT_CONFIGS = DATA_DIR / "profit_configs.json"
#: 自定义道具
CUSTOM_ITEMS = DATA_DIR / "custom_items.json"
#: 日志
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"

# ---------------------------------------------------------------- Cloudflare R2 存储
#: R2 配置（本地密钥通过 .env 或系统环境变量注入）
R2_ACCOUNT_ID = os.getenv("POE2_R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.getenv("POE2_R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.getenv("POE2_R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.getenv("POE2_R2_BUCKET", "poe2-currency")
R2_PREFIX = os.getenv("POE2_R2_PREFIX", "archives/")
#: R2 是否可用（三项必填齐全才启用）
R2_ENABLED = bool(R2_ACCOUNT_ID and R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY)
#: 本地归档 zip 存放目录
R2_ARCHIVE_DIR = DATA_DIR / "archives"
#: R2 同步状态文件（记录已下载归档，防重复）
R2_STATUS_FILE = DATA_DIR / "r2_status.json"

for _d in (DATA_DIR, SNAPSHOT_DIR, LOG_DIR, R2_ARCHIVE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- 数据源
#: 原始价格 API（仅供 GitHub Actions 抓取脚本 scripts/fetch_summary.py 使用，
#: 本地服务不再直接抓取，统一消费 Actions 提交回仓库的数据）
API_URL = os.getenv("POE2_API_URL", "https://poecurrency.top/api/summary?version=2")
API_TIMEOUT = float(os.getenv("POE2_API_TIMEOUT", "15"))
API_RETRIES = int(os.getenv("POE2_API_RETRIES", "3"))
API_BACKOFF = float(os.getenv("POE2_API_BACKOFF", "2.0"))  # 指数退避基数（秒）
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36 PoE2Dashboard/1.0"
)

# ---------------------------------------------------------------- 仓库数据同步
#: 定时同步间隔（小时）：从 GitHub 仓库拉取 Actions 抓取的最新数据
REPO_SYNC_INTERVAL_HOURS = float(os.getenv("POE2_REPO_SYNC_INTERVAL_HOURS", "1"))
#: 启动时从 GitHub 仓库拉取 Actions 定时抓取的最新数据（两种启动方式均生效）
SYNC_REPO_ON_STARTUP = os.getenv("POE2_SYNC_REPO_ON_STARTUP", "1") not in ("0", "false", "False")
#: 数据分支（Actions 每小时把抓取结果提交到该分支，默认 data）
REPO_BRANCH = os.getenv("POE2_REPO_BRANCH", "data")
#: 定时/手动同步时，是否通过 GitHub API 列出仓库 data/snapshots/ 并增量回填
#: 本地库缺失的历史快照（关闭后只同步根目录最新一份 summary.json）
REPO_SYNC_HISTORY = os.getenv("POE2_REPO_SYNC_HISTORY", "1") not in ("0", "false", "False")
#: 启动同步时最多补拉最近多少份缺失快照（设为 0 则启动时只同步最新一份 summary.json，
#: 缺失历史交给定时/手动同步）。默认 12 份（约 12 小时），既不会拖慢首屏，
#: 又能保证双击 start.bat 后看板拿到 Actions 最新提交的数据
REPO_SYNC_STARTUP_HISTORY = int(os.getenv("POE2_REPO_SYNC_STARTUP_HISTORY", "12"))
#: 可选：GitHub Token，提升 Contents API 速率限制（匿名 60/小时，带 Token 5000/小时）
GITHUB_TOKEN = os.getenv("POE2_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN") or ""
#: 仓库中历史快照目录（Actions 每小时把抓取结果提交到这里）
SNAPSHOT_REPO_DIR = "data/snapshots"

# ---------------------------------------------------------------- 服务
HOST = os.getenv("POE2_HOST", "127.0.0.1")
PORT = int(os.getenv("POE2_PORT", "8000"))
REQUEST_TIMEOUT_MS = 10_000

# ---------------------------------------------------------------- 汇率
#: 计算 d->e 汇率时优先使用的道具（英文名）
RATE_ITEM_ORDER = ("Divine Orb", "Chaos Orb", "Mirror of Kalandra")
#: 兜底汇率（仅当历史中完全没有可用汇率时使用）
FALLBACK_D_TO_E = 800.0

#: 历史折线图可选时间窗（小时）
HISTORY_WINDOWS = {"24h": 24, "7d": 168, "30d": 720, "all": 24 * 365}


def ensure_dirs() -> None:
    for _d in (DATA_DIR, SNAPSHOT_DIR, LOG_DIR, R2_ARCHIVE_DIR):
        _d.mkdir(parents=True, exist_ok=True)
