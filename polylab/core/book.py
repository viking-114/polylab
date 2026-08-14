"""
订单簿成交模拟。整个系统最容易出错、也最要命的一块。

铁律: 成交价永远由"走订单簿"算出, 绝不使用中间价。
在流动性薄的市场上, 中间价和真实成交价能差 5-15 分, 足以把纸面盈利翻成实盘亏损。
"""

from dataclasses import dataclass

# Polymarket 费用模型: taker 收费, maker 免费(且有返佣)
# fee = bps/10000 * min(price, 1-price) * shares
DEFAULT_TAKER_BPS = 100.0   # 保守估计, 上线前用真实成交校准
DEFAULT_MAKER_BPS = 0.0


@dataclass
class Fill:
    shares: float          # 成交股数 (0 表示没成交)
    avg_price: float       # 走完档位后的加权均价
    cost: float            # 现金流出/流入(不含费)
    fee: float
    slippage_bps: float    # 相对盘口最优价的恶化 = 深度冲击, 用来校准模型
    filled_ratio: float    # 部分成交比例
    spread_cost_bps: float = 0.0   # 跨价差成本, 相对中间价


def mid_price(bids, asks):
    if not bids or not asks:
        return None
    return (bids[0][0] + asks[0][0]) / 2.0


def walk(levels, target_shares):
    """沿档位吃单, 返回 (成交股数, 加权均价)。levels 已按有利顺序排好。"""
    remaining = target_shares
    notional = 0.0
    filled = 0.0
    for price, size in levels:
        if remaining <= 1e-9:
            break
        take = min(remaining, size)
        notional += take * price
        filled += take
        remaining -= take
    if filled <= 1e-9:
        return 0.0, 0.0
    return filled, notional / filled


def execute_taker(bids, asks, side, shares, taker_bps=DEFAULT_TAKER_BPS,
                  max_slippage_bps=None):
    """
    吃单成交。side: 'buy' 走 asks, 'sell' 走 bids。
    max_slippage_bps: 超过就整单放弃(模拟你自己的滑点保护)。
    """
    levels = asks if side == "buy" else bids
    if not levels:
        return Fill(0, 0, 0, 0, 0, 0)

    m = mid_price(bids, asks)
    best = levels[0][0]
    filled, avg = walk(levels, shares)
    if filled <= 1e-9:
        return Fill(0, 0, 0, 0, 0, 0, 0)

    # 滑点 = 相对盘口最优价的恶化, 即纯粹的深度冲击。
    # 不用中间价做基准: 那会把"跨价差"算进滑点, 在价差 5 分的长尾市场里
    # 任何合理的滑点保护都会把全部订单拦掉。跨价差成本单独记在 spread_cost_bps。
    if best > 0:
        slip = (avg - best) / best * 10000 if side == "buy" else (best - avg) / best * 10000
    else:
        slip = 0.0
    if m and m > 0:
        spread_cost = (avg - m) / m * 10000 if side == "buy" else (m - avg) / m * 10000
    else:
        spread_cost = 0.0

    if max_slippage_bps is not None and slip > max_slippage_bps:
        return Fill(0, 0, 0, 0, slip, 0, spread_cost)

    fee = taker_bps / 10000.0 * min(avg, 1.0 - avg) * filled
    cost = filled * avg
    return Fill(
        shares=filled,
        avg_price=avg,
        cost=cost if side == "buy" else -cost,
        fee=fee,
        slippage_bps=slip,
        filled_ratio=filled / shares if shares else 0.0,
        spread_cost_bps=spread_cost,
    )


def depth_usd(levels, n=5):
    """前 n 档的名义美元深度。用来做下单前的容量检查。"""
    return sum(p * s for p, s in levels[:n])


def spread(bids, asks):
    if not bids or not asks:
        return None
    return asks[0][0] - bids[0][0]
