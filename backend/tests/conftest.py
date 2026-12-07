"""测试夹具：每个用例前重置示例数据，避免跨模块用例互相污染。"""
import pytest

from app.store import store


@pytest.fixture(autouse=True)
def _reset_seed_rows():
    store.reset_seed()
    yield
