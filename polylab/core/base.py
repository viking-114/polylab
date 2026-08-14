"""
实验室隔离契约。

每个 Lab 是一个封闭单元:
  - 自己的虚拟本金, 自己的持仓, 自己的成交记录 (按 lab_id 分区)
  - 只能通过只读的 MarketView 看数据, 看不到别的 Lab 的任何状态
  - 只能返回 OrderIntent, 不能自己动账 —— 撮合和风控由外部统一执行
  - 拿到的 view 里没有任何未来数据 (回放引擎保证这一点)

这个隔离是刻意的: 六个策略必须能独立评估、独立淘汰。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Market:
    condition_id: str
    question: str
    token_ids: tuple
    outcomes: tuple
    end_date: Optional[str]
    neg_risk: bool
    category: Optional[str] = None
    resolution_src: Optional[str] = None


@dataclass(frozen=True)
class Book:
    token_id: str
    ts: str
    bids: tuple   # ((price, size), ...) 由高到低
    asks: tuple   # ((price, size), ...) 由低到高


@dataclass(frozen=True)
class MarketView:
    """
    只读市场快照。Lab 拿到的唯一输入。
    刻意做成 frozen + 只含当前及历史, 从类型上杜绝前瞻偏差。
    """
    now: str
    market: Market
    books: dict          # token_id -> Book (当前)
    stats: dict          # volume_24h / liquidity 等
    history: tuple = ()  # 过去的 Book 列表, 由引擎按时间截断后传入

    def book(self, token_id):
        return self.books.get(token_id)

    def primary(self):
        """二元市场的第一个 token (通常是 YES)。"""
        return self.books.get(self.market.token_ids[0]) if self.market.token_ids else None


@dataclass
class OrderIntent:
    """Lab 的输出。只是意图, 成不成交由撮合层说了算。"""
    lab_id: str
    condition_id: str
    token_id: str
    side: str                 # buy / sell
    shares: float
    order_type: str = "taker"  # taker / maker
    limit_price: Optional[float] = None
    max_slippage_bps: Optional[float] = 300.0
    reason: str = ""          # 必填的人话理由, 事后审计用
    meta: dict = field(default_factory=dict)


@dataclass
class LabContext:
    """Lab 能看到的自己的状态。看不到别人的。"""
    lab_id: str
    cash: float
    positions: dict          # token_id -> shares
    equity: float
    trade_count: int
    paused: bool = False
    params: dict = field(default_factory=dict)

    def position(self, token_id):
        return self.positions.get(token_id, 0.0)

    def exposure_pct(self, token_id, price):
        if self.equity <= 0:
            return 0.0
        return abs(self.position(token_id) * price) / self.equity


class Lab(ABC):
    """所有策略实验室的基类。"""

    lab_id: str = "unnamed"
    description: str = ""
    # 声明这个策略是否依赖外部数据源(没有就跑不了, 引擎会跳过并说明)
    requires: tuple = ()

    #: 预注册的晋级门槛 —— 必须在跑之前写死, 不许事后改
    min_resolved_trades: int = 50

    def __init__(self, **params):
        self.params = params

    @abstractmethod
    def on_snapshot(self, view: MarketView, ctx: LabContext) -> list:
        """返回 OrderIntent 列表。无动作返回 []。"""
        ...

    def on_resolution(self, view: MarketView, ctx: LabContext, outcome_index: int):
        """市场结算时回调, 可选。"""
        return []
