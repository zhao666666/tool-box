"""任务目录清理机制与保留期配置测试。"""
import os
import time
from pathlib import Path

from app.core.cleanup import cleanup_jobs
from app.main import _retention_days


def test_cleanup_jobs_removes_expired_and_keeps_fresh(tmp_path: Path):
    """验证超过保留期的任务目录被删除，新任务目录及非目录文件得到保留。"""
    now = time.time()
    day = 86400

    # 1. 超过 7 天的旧任务目录（8 天前）
    old_dir = tmp_path / "old_job_001"
    old_dir.mkdir()
    (old_dir / "output.docx").write_bytes(b"old")
    os.utime(old_dir, (now - 8 * day, now - 8 * day))

    # 2. 未超期的任务目录（2 天前）
    fresh_dir = tmp_path / "fresh_job_002"
    fresh_dir.mkdir()
    (fresh_dir / "output.docx").write_bytes(b"fresh")
    os.utime(fresh_dir, (now - 2 * day, now - 2 * day))

    # 3. 根目录下的普通文件（不应被当作任务目录删除）
    keep_file = tmp_path / "summary.txt"
    keep_file.write_text("keep me")
    os.utime(keep_file, (now - 10 * day, now - 10 * day))

    removed = cleanup_jobs(tmp_path, max_age_days=7)

    assert removed == ["old_job_001"]
    assert not old_dir.exists()
    assert fresh_dir.exists()
    assert keep_file.exists()


def test_cleanup_jobs_handles_nonexistent_or_empty_dir(tmp_path: Path):
    """验证目录不存在或为空时安全返回空列表。"""
    non_existent = tmp_path / "not_found"
    assert cleanup_jobs(non_existent, max_age_days=7) == []

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert cleanup_jobs(empty_dir, max_age_days=7) == []


def test_retention_days_configurable(monkeypatch):
    """验证环境变量 DATA_RETENTION_DAYS 支持自定义调整与非法值回退。"""
    # 默认值 7 天
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    assert _retention_days() == 7.0

    # 自定义有效天数
    monkeypatch.setenv("DATA_RETENTION_DAYS", "3")
    assert _retention_days() == 3.0

    monkeypatch.setenv("DATA_RETENTION_DAYS", "0.5")
    assert _retention_days() == 0.5

    # 非法字符串回退默认 7 天
    monkeypatch.setenv("DATA_RETENTION_DAYS", "invalid_number")
    assert _retention_days() == 7.0

    # 负数截断为 0.0
    monkeypatch.setenv("DATA_RETENTION_DAYS", "-5")
    assert _retention_days() == 0.0
