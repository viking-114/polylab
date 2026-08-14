"""
Lab 3 — 多结果市场内部一致性 (negrisk)

假设: 互斥穷尽的多结果市场里, 所有结果 YES 最优卖价之和 < 1 时, 全买一篮子
是扣费后的无风险套利。头部卷烂了, 长尾多结果市场可能没人盯。

致命风险: 窗口短。一旦发现自己在拼速度, 说明这个方向对你不成立 —— 引擎会
记录机会存活时间, 用它决定是否淘汰这个 lab。
"""
from ..core.base import Lab, OrderIntent
from ..core import book as bk


class NegRiskLab(Lab):
    lab_id = "negrisk"
    description = "多结果市场 YES 价格和 < 1 的篮子套利"
    min_resolved_trades = 40

    DEFAULTS = dict(min_edge=0.02, size_usd=25.0, max_legs=8)

    def __init__(self, **params):
        p = dict(self.DEFAULTS); p.update(params)
        super().__init__(**p)

    def on_snapshot(self, view, ctx):
        if not view.market.neg_risk:
            return []
        p = self.params
        legs = []
        for tid, b in view.books.items():
            if not b.asks:
                return []              # 有腿没报价就凑不成篮子
            legs.append((tid, b.asks[0][0], b))
        if not (2 <= len(legs) <= p["max_legs"]):
            return []

        total = sum(a for _, a, _ in legs)
        edge = 1.0 - total
        if edge < p["min_edge"]:
            return []

        per_leg = p["size_usd"]
        for _, _, b in legs:
            if bk.depth_usd(b.asks) < per_leg * 2:
                return []   # 容量由最薄的腿决定

        return [OrderIntent(
            lab_id=self.lab_id, condition_id=view.market.condition_id,
            token_id=tid, side="buy", shares=per_leg / ask,
            max_slippage_bps=80,
            reason=f"negrisk basket sum={total:.3f} edge={edge:.3f}",
            meta={"basket_sum": total, "legs": len(legs)},
        ) for tid, ask, _ in legs]
