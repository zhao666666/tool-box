"""任务目录清理：按目录 mtime 删除超龄的 jobs/<id>，防止磁盘无限增长。"""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def cleanup_jobs(data_dir: Path, max_age_days: float) -> list[str]:
    """删除 mtime 超过 max_age_days 的任务目录，返回被删除的目录名清单。"""
    if not data_dir.is_dir():
        return []
    cutoff = time.time() - max_age_days * 86400
    removed: list[str] = []
    for entry in sorted(data_dir.iterdir()):
        if not entry.is_dir():
            continue
        try:
            stale = entry.stat().st_mtime < cutoff
        except OSError:
            continue
        if not stale:
            continue
        try:
            shutil.rmtree(entry)
        except OSError:
            logger.warning("过期任务目录删除失败：%s", entry, exc_info=True)
            continue
        removed.append(entry.name)
    if removed:
        logger.info("已清理 %d 个过期任务目录", len(removed))
    return removed
