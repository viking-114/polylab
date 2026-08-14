"""
Lab 1 — 临近结算残值 (residual)

假设: 事件实质已定但市场仍挂在 0.9x, 因为有人不愿等结算或需要资金周转。
买入并持有到结算, 赚那几个点的确定性溢价。

为什么大机器人不来: 单笔绝对收益小, 资金占用久, 容量对大资金没意义。
edge 来源: 耐心 + 资金占用意愿。完全不依赖延迟 —— 这是它最适合单人小资金的地方。
致命风险: 0.96 也会翻车, 翻一次吃掉二十几次利润。尾部控制就是这个策略的全部。
"""
from ..core.base import Lab, OrderIntent
from ..core import book as bk


class ResidualLab(Lab):
    lab_id = "residual"
    description = "临近结算的高确定性残值"
    min_resolved_trades = 60          # 极端概率策略需要更大样本才看得出尾部

    DEFAULTS = dict(
        min_price=0.90,        # 只碰 ask >= 0.90 的
        max_price=0.985,       # 高于此点收益覆盖不了手续费+尾部
        max_days_left=10.0,    # 资金占用上限
        min_days_left=0.05,    # 太近可能已进入争议窗口
        min_edge=0.015,        # (1 - ask) 至少要有的绝对收益
        size_usd=20.0,
    )

    def __init__(self, **params):
        p = dict(self.DEFAULTS); p.update(params)
        super().__init__(**p)

    def on_snapshot(self, view, ctx):
        p = self.params
        dl = view.stats.get("days_left")
        if dl is None or not (p["min_days_left"] <= dl <= p["max_days_left"]):
            return []

        out = []
        for tid, b in view.books.items():
            if not b.asks or not b.bids:
                continue
            ask = b.asks[0][0]
            if not (p["min_price"] <= ask <= p["max_price"]):
                continue
            edge = 1.0 - ask
            if edge < p["min_edge"]:
                continue
            if ctx.position(tid) > 0:            # 已有仓不加码
                continue
            shares = p["size_usd"] / ask
            if bk.depth_usd(b.asks) < p["size_usd"] * 2:
                continue
            out.append(OrderIntent(
                lab_id=self.lab_id, condition_id=view.market.condition_id,
                token_id=tid, side="buy", shares=shares,
                max_slippage_bps=150,
                reason=f"residual ask={ask:.3f} edge={edge:.3f} d={dl:.1f}",
                meta={"ask": ask, "days_left": dl},
            ))
        return out
