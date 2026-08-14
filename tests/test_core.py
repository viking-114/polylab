"""核心正确性测试。CI 里跑这些, 挂了就别 push。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from polylab.core import book as bk
from polylab.core.broker import PaperBroker, RiskLimits
from polylab.core.base import OrderIntent
from polylab.core import stats as st


def test_walk_book_not_midprice():
    """成交价必须是走档位的加权均价, 不能是中间价。"""
    bids = [[0.40, 100]]
    asks = [[0.50, 10], [0.55, 10], [0.60, 100]]
    f = bk.execute_taker(bids, asks, "buy", 25, taker_bps=0, max_slippage_bps=None)
    assert abs(f.avg_price - (10*0.50 + 10*0.55 + 5*0.60) / 25) < 1e-9
    assert f.avg_price > bk.mid_price(bids, asks), "吃深度后均价必须差于中间价"


def test_partial_fill():
    f = bk.execute_taker([[0.4, 100]], [[0.5, 10]], "buy", 50,
                         taker_bps=0, max_slippage_bps=None)
    assert f.shares == 10 and f.filled_ratio == 0.2


def test_fee_applied():
    f = bk.execute_taker([[0.4, 100]], [[0.5, 1000]], "buy", 100,
                         taker_bps=100, max_slippage_bps=None)
    assert f.fee > 0, "手续费不能为零"


def test_lab_isolation():
    """两个 lab 的账户必须完全独立。"""
    b = PaperBroker(1000.0)
    bids, asks = [[0.4, 500]], [[0.5, 500]]
    marks = {"t": 0.45}
    b.submit(OrderIntent("a", "c", "t", "buy", 20, reason="x"), bids, asks, marks)
    assert b.account("b").cash == 1000.0
    assert b.account("a").cash < 1000.0
    assert b.account("b").positions.get("t", 0) == 0


def test_risk_position_cap():
    b = PaperBroker(1000.0, RiskLimits(max_position_pct=0.01))
    r = b.submit(OrderIntent("a", "c", "t", "buy", 1000, reason="huge"),
                 [[0.4, 1e6]], [[0.5, 1e6]], {"t": 0.45})
    assert r is None and any("position size" in x["why"] for x in b.rejections)


def test_depth_check():
    b = PaperBroker(1000.0)
    r = b.submit(OrderIntent("a", "c", "t", "buy", 20, reason="thin"),
                 [[0.4, 1]], [[0.5, 1]], {"t": 0.45})
    assert r is None


def test_sidak_correction_gets_stricter():
    """挑的策略越多, 门槛必须越高。"""
    assert st.critical_z(6) > st.critical_z(1)
    assert st.critical_z(1) > 1.9


def test_gate_flags_null_profit_as_bug():
    class L:
        min_resolved_trades = 10
    verdict, why = st.gate(L(), {"n": 5, "total_pnl": 10.0},
                           {"n": 100, "t_stat": 9.0, "total_pnl": 500.0}, 3)
    assert verdict == "BUG"


def test_gate_requires_sample_size():
    class L:
        min_resolved_trades = 50
    verdict, _ = st.gate(L(), {"n": 5, "total_pnl": -3.0},
                         {"n": 10, "t_stat": 9.0, "total_pnl": 500.0}, 3)
    assert verdict == "HOLD"


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"  PASS {name}")
            except AssertionError as e:
                fails += 1; print(f"  FAIL {name}: {e}")
    print(f"\n{'全部通过' if not fails else str(fails) + ' 个失败'}")
    sys.exit(1 if fails else 0)
