import pytest

from erp.server import start_in_thread


@pytest.fixture
def erp(tmp_path):
    h = start_in_thread(db_path=tmp_path / "erp.sqlite", drop_dir=tmp_path / "drop")
    yield h
    h.stop()
