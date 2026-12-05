"""使用 MoviePilot 的隔离配置、临时数据库和网络守卫加载本仓 V3 插件。"""

import os
from pathlib import Path

from app.testing.bootstrap import prepare_v3_backend
from app.testing.network import block_real_network  # noqa: F401

# 宿主引导会复用环境变量中的配置目录，测试进程应始终使用独立的 SQLite。
os.environ.pop("CONFIG_DIR", None)
os.environ["DB_TYPE"] = "sqlite"
prepare_v3_backend(Path(__file__).resolve().parents[2])
