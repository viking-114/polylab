"""
纸面撮合 + 风控。所有 Lab 共用一个实例, 但账目按 lab_id 严格分区。

风控独立于策略: 策略疯了, 风控还得能刹住车。
"""

from dataclasses import dataclass, field

from . import book as bk


@dataclass
class RiskLimits:
    max_position_pct: float = 0.03      # 单笔最多占本金 3%
    max_concurrent_pct: float = 0.30    # 总敞口上限
    daily_loss_pct: float = 0.03        # 日亏损达标即暂停该 lab 到次日
    min_depth_multiple: float = 2.0     # 订单簿深度须为下单量的 N 倍
    max_slippage_bps: float = 300.0


@dataclass
class Account:
    lab_id: str
    starting_cash: float
    cash: float
    positions: dict = field(default_factory=dict)   # token_id -> shares
    cost_basis: dict = field(default_factory=dict)  # token_id -> 累计成本
    fills: list = field(default_factory=list)
    closed_trades: list = field(default_factory=list)  # 已结算的盈亏
    paused_until: str = ""
    day_start_equity: float = 0.0
    day_key: str = ""

    def equity(self, marks: dict):
        v = self.cash
        for tid, sh in self.positions.items():
            v += sh * marks.get(tid, 0.0)
        return v


class PaperBroker:
    def __init__(self, starting_cash=1000.0, limits: RiskLimits = None,
                 taker_bps=bk.DEFAULT_TAKER_BPS):
        self.starting_cash = starting_cash
        self.limits = limits or RiskLimits()
        self.taker_bps = taker_bps
        self.accounts = {}
        self.rejections = []

    def account(self, lab_id) -> Account:
        if lab_id not in self.accounts:
            self.accounts[lab_id] = Account(
                lab_id=lab_id,
                starting_cash=self.starting_cash,
                cash=self.starting_cash,
                day_start_equity=self.starting_cash,
            )
        return self.accounts[lab_id]

    # ------------------------------------------------------------ 风控

    def _reject(self, intent, why):
        self.rejections.append({"lab": intent.lab_id, "why": why,
                                "market": intent.condition_id, "reason": intent.reason})
        return None

    def _check(self, intent, acct, bids, asks, marks):
        L = self.limits
        if acct.paused_until:
            return "lab paused"

        price = asks[0][0] if intent.side == "buy" else (bids[0][0] if bids else 0)
        if price <= 0:
            return "no price"

        notional = intent.shares * price
        equity = acct.equity(marks)
        if equity <= 0:
            return "equity depleted"

        if notional > equity * L.max_position_pct:
            return f"position size {notional:.2f} > {L.max_position_pct:.1%} of equity"

        gross = sum(abs(sh) * marks.get(t, 0.0) for t, sh in acct.positions.items())
        if intent.side == "buy" and (gross + notional) > equity * L.max_concurrent_pct:
            return "concurrent exposure cap"

        if intent.side == "buy" and notional > acct.cash:
            return "insufficient cash"

        # 深度检查只针对主动吃单; maker 是被动成交, 不适用
        if intent.order_type != "maker":
            levels = asks if intent.side == "buy" else bids
            if bk.depth_usd(levels) < notional * L.min_depth_multiple:
                return "insufficient book depth"

        if intent.side == "sell" and acct.positions.get(intent.token_id, 0) < intent.shares - 1e-9:
            return "no position to sell"
        return None

    def mark_day(self, acct, day_key, marks):
        """跨日重置日亏损计数, 并解除暂停。"""
        if acct.day_key != day_key:
            acct.day_key = day_key
            acct.day_start_equity = acct.equity(marks)
            acct.paused_until = ""

    # ------------------------------------------------------------ 撮合

    def submit(self, intent, bids, asks, marks, ts=""):
        acct = self.account(intent.lab_id)
        why = self._check(intent, acct, bids, asks, marks)
        if why:
            return self._reject(intent, why)

        slip_cap = min(intent.max_slippage_bps or 1e9, self.limits.max_slippage_bps)
        bps = bk.DEFAULT_MAKER_BPS if intent.order_type == "maker" else self.taker_bps
        fill = bk.execute_taker(bids, asks, intent.side, intent.shares,
                                taker_bps=bps, max_slippage_bps=slip_cap)
        if fill.shares <= 1e-9:
            return self._reject(intent, "no fill / slippage cap")

        if intent.side == "buy":
            acct.cash -= (fill.cost + fill.fee)
            acct.positions[intent.token_id] = acct.positions.get(intent.token_id, 0) + fill.shares
            acct.cost_basis[intent.token_id] = acct.cost_basis.get(intent.token_id, 0) + fill.cost
        else:
            acct.cash += (-fill.cost - fill.fee)
            acct.positions[intent.token_id] = acct.positions.get(intent.token_id, 0) - fill.shares
            # 按比例摊销成本
            basis = acct.cost_basis.get(intent.token_id, 0)
            held = acct.positions[intent.token_id] + fill.shares
            if held > 0:
                acct.cost_basis[intent.token_id] = basis * (1 - fill.shares / held)

        acct.fills.append({
            "ts": ts, "token": intent.token_id, "side": intent.side,
            "shares": fill.shares, "price": fill.avg_price, "fee": fill.fee,
            "slippage_bps": fill.slippage_bps,
            "spread_cost_bps": fill.spread_cost_bps, "reason": intent.reason,
            "condition_id": intent.condition_id,
        })

        # 日亏损熔断
        eq = acct.equity(marks)
        if acct.day_start_equity > 0:
            dd = (acct.day_start_equity - eq) / acct.day_start_equity
            if dd >= self.limits.daily_loss_pct:
                acct.paused_until = ts or "paused"
        return fill

    # ------------------------------------------------------------ 结算

    def settle(self, lab_id, token_id, won: bool, ts=""):
        """市场结算: 持有的 token 按 1 或 0 兑付。"""
        acct = self.account(lab_id)
        sh = acct.positions.pop(token_id, 0.0)
        if abs(sh) < 1e-9:
            return
        basis = acct.cost_basis.pop(token_id, 0.0)
        payout = sh * (1.0 if won else 0.0)
        acct.cash += payout
        acct.closed_trades.append({
            "ts": ts, "token": token_id, "shares": sh,
            "basis": basis, "payout": payout, "pnl": payout - basis,
        })
