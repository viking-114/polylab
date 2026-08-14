"""
Lab 4-6 — 需要外部数据源, 目前是接口占位。

这三个策略的骨架、风控、评估路径和前三个完全一样, 缺的只是数据源。
引擎发现 requires 里的数据源没配置时会跳过并说明原因, 不会静默产生假结果。
故意不用随机数填充: 一个跑在假数据上的策略会给你一份假的业绩单。
"""
from ..core.base import Lab, OrderIntent
from ..core import book as bk


class SportsOddsLab(Lab):
    """
    Lab 4 — 冷门体育/电竞赛前定价偏离。
    需要: 外部博彩赔率源(去掉抽水后的隐含概率)。
    接上数据源后, 把 fair_prob 换成真实计算即可。
    """
    lab_id = "sports_odds"
    description = "冷门体育相对博彩隐含概率的偏离"
    requires = ("odds_feed",)
    min_resolved_trades = 100
    DEFAULTS = dict(min_edge=0.05, size_usd=15.0)

    def __init__(self, **params):
        p = dict(self.DEFAULTS); p.update(params)
        super().__init__(**p)

    def fair_prob(self, view):
        """TODO: 接入赔率源。返回 {token_id: 隐含概率} 或 None。"""
        return None

    def on_snapshot(self, view, ctx):
        fair = self.fair_prob(view)
        if not fair:
            return []
        out = []
        for tid, b in view.books.items():
            if tid not in fair or not b.asks:
                continue
            ask = b.asks[0][0]
            edge = fair[tid] - ask
            if edge < self.params["min_edge"]:
                continue
            if bk.depth_usd(b.asks) < self.params["size_usd"] * 2:
                continue
            out.append(OrderIntent(
                lab_id=self.lab_id, condition_id=view.market.condition_id,
                token_id=tid, side="buy", shares=self.params["size_usd"] / ask,
                reason=f"odds edge fair={fair[tid]:.3f} ask={ask:.3f}"))
        return out


class WeatherLab(SportsOddsLab):
    """
    Lab 5 — 天气市场。需要: NOAA / ECMWF 预报源。
    这是唯一一个能拿到"与结算标准同源的公开预测数据"的品类。
    """
    lab_id = "weather"
    description = "天气市场相对数值预报的偏离"
    requires = ("forecast_feed",)
    min_resolved_trades = 60

    def fair_prob(self, view):
        """TODO: 接入预报源, 把预报分布映射成结算条件的概率。"""
        return None


class ClauseLab(Lab):
    """
    Lab 6 — 结算条款歧义。需要: LLM 接口。
    逐字读 resolution criteria, 找条款与大众理解之间的缝。
    与延迟完全无关, 是 LLM 真正派得上用场的地方。

    重要: 这个 lab 的输出必须留完整推理记录, 否则事后无法区分
    "策略对了" 和 "运气好"。
    """
    lab_id = "clause"
    description = "结算条款与市场共识的偏离"
    requires = ("llm",)
    min_resolved_trades = 30
    DEFAULTS = dict(min_edge=0.08, size_usd=15.0, min_confidence=0.7)

    def __init__(self, **params):
        p = dict(self.DEFAULTS); p.update(params)
        super().__init__(**p)

    def analyze(self, view):
        """TODO: 送 market.resolution_src 给 LLM, 返回 (token_id, prob, confidence, 推理)。"""
        return None

    def on_snapshot(self, view, ctx):
        r = self.analyze(view)
        if not r:
            return []
        tid, prob, conf, rationale = r
        b = view.books.get(tid)
        if not b or not b.asks or conf < self.params["min_confidence"]:
            return []
        ask = b.asks[0][0]
        if prob - ask < self.params["min_edge"]:
            return []
        return [OrderIntent(
            lab_id=self.lab_id, condition_id=view.market.condition_id,
            token_id=tid, side="buy", shares=self.params["size_usd"] / ask,
            reason=f"clause edge prob={prob:.3f} ask={ask:.3f} conf={conf:.2f}",
            meta={"rationale": rationale})]
