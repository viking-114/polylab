"""
Lab 2 — 长尾做市 (market_making)

假设: 冷门市场价差宽, 挂双边赚价差。平台不收 maker 费还有返佣。
为什么大机器人不来: 日成交几百美元, 摆一天赚不到人家一分钟的钱。
致命风险: 库存。被单边扫完就是裸头寸。

已知简化: 挂单成交依赖"后续快照里价格穿过挂单价"来判定(见 sim/replay.py)。
这会高估成交率并低估逆向选择 —— 上线前必须用真实小额挂单校准。
"""
from ..core.base import Lab, OrderIntent
from ..core import book as bk


class MarketMakingLab(Lab):
    lab_id = "market_making"
    description = "长尾低流动性市场双边做市"
    min_resolved_trades = 80

    DEFAULTS = dict(
        min_spread=0.04,
        max_vol_24h=5000.0,
        min_price=0.10, max_price=0.90,
        quote_inset=0.01,
        size_usd=15.0,
        max_inventory_usd=60.0,
    )

    def __init__(self, **params):
        p = dict(self.DEFAULTS); p.update(params)
        super().__init__(**p)

    def on_snapshot(self, view, ctx):
        p = self.params
        if (view.stats.get("volume_24h") or 0) > p["max_vol_24h"]:
            return []

        out = []
        for tid, b in view.books.items():
            sp = bk.spread(b.bids, b.asks)
            if sp is None or sp < p["min_spread"]:
                continue
            mid = bk.mid_price(b.bids, b.asks)
            if mid is None or not (p["min_price"] <= mid <= p["max_price"]):
                continue

            inv = ctx.position(tid) * mid
            if abs(inv) >= p["max_inventory_usd"]:
                if inv > 0 and b.asks:
                    out.append(OrderIntent(
                        lab_id=self.lab_id, condition_id=view.market.condition_id,
                        token_id=tid, side="sell",
                        shares=min(ctx.position(tid), p["size_usd"] / mid),
                        order_type="maker",
                        limit_price=round(b.asks[0][0] - p["quote_inset"], 3),
                        reason=f"mm inventory unwind inv={inv:.1f}"))
                continue

            bid_px = round(b.bids[0][0] + p["quote_inset"], 3)
            ask_px = round(b.asks[0][0] - p["quote_inset"], 3)
            if ask_px - bid_px < 0.01:
                continue
            out.append(OrderIntent(
                lab_id=self.lab_id, condition_id=view.market.condition_id,
                token_id=tid, side="buy", shares=p["size_usd"] / bid_px,
                order_type="maker", limit_price=bid_px,
                reason=f"mm quote bid spread={sp:.3f}"))
            if ctx.position(tid) > 0:
                out.append(OrderIntent(
                    lab_id=self.lab_id, condition_id=view.market.condition_id,
                    token_id=tid, side="sell",
                    shares=min(ctx.position(tid), p["size_usd"] / ask_px),
                    order_type="maker", limit_price=ask_px,
                    reason=f"mm quote ask spread={sp:.3f}"))
        return out
