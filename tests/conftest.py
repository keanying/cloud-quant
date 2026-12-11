import os
import tempfile

# 测试中：无条件禁止实盘，数据目录用临时目录
os.environ["QTW_FORBID_LIVE"] = "1"
os.environ.pop("QTW_ALLOW_LIVE_ORDERS", None)
_tmp = tempfile.mkdtemp(prefix="qtw-test-")
os.environ["QTW_DATA_DIR"] = os.path.join(_tmp, "data")
os.environ["QTW_OUTPUT_DIR"] = os.path.join(_tmp, "output")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_shield():
    """熔断 / 实时 ATR 是进程内状态：每个测试从干净状态开始，避免前一个测试的推送价触发插针保护。"""
    from qtw import ratr, shield
    shield.reset()
    ratr.clear_cache()
    from qtw.paths import DATA_DIR
    for f in [DATA_DIR / "slippage.json", DATA_DIR / "native_stops.json", *DATA_DIR.glob("trail_*.json")]:
        f.unlink(missing_ok=True)
    yield
