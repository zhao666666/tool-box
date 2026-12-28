"""pytest 公共夹具：测试隔离，避免写入真实任务目录。"""
import pytest


@pytest.fixture(autouse=True)
def isolated_data_dir(monkeypatch, tmp_path):
    """将任务数据目录隔离到临时目录，测试结束后自动恢复。"""
    from app.api import routes

    monkeypatch.setattr(routes, "DATA_DIR", tmp_path / "jobs")
