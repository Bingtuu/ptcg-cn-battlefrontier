"""Optional / local-only resource guards for offline pytest.

CI and clean cloud checkouts do not ship the owner's Windows card DB,
gitignored local config, the ptcgdb SDK, or optional torch. Tests that
need those resources skip with an explicit reason; when the resources
ARE present the same tests run unchanged.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# Owner 本机 Windows 主库路径（既有测试惯例；CI / 云端不存在则跳过）
LOCAL_DB_PATH = Path(r"C:/Vibe Project/Pokearena/data/ptcg-cn.db")
LOCAL_CONFIG_PATH = Path("config/battlefrontier.local.yml")

REASON_PTCGDB = "未安装 ptcgdb SDK（本地数据层，CI 不下载）"
REASON_TORCH = "未安装可选依赖 torch（M12 训练侧）"
REASON_LOCAL_DB = "本机无 ptcg-cn.db 或未安装 ptcgdb"
REASON_LOCAL_CONFIG = "本机无 config/battlefrontier.local.yml"


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


HAS_PTCGDB = module_available("ptcgdb")
HAS_TORCH = module_available("torch")
HAS_LOCAL_DB = LOCAL_DB_PATH.exists()
HAS_LOCAL_CONFIG = LOCAL_CONFIG_PATH.is_file()

requires_ptcgdb = pytest.mark.skipif(not HAS_PTCGDB, reason=REASON_PTCGDB)
requires_torch = pytest.mark.skipif(not HAS_TORCH, reason=REASON_TORCH)
requires_local_db = pytest.mark.skipif(
    not (HAS_PTCGDB and HAS_LOCAL_DB), reason=REASON_LOCAL_DB)
requires_local_config = pytest.mark.skipif(
    not HAS_LOCAL_CONFIG, reason=REASON_LOCAL_CONFIG)


def skip_unless_local_db() -> None:
    if not HAS_PTCGDB:
        pytest.skip(REASON_PTCGDB)
    if not HAS_LOCAL_DB:
        pytest.skip(REASON_LOCAL_DB)
