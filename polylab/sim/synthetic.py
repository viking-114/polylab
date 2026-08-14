"""
合成市场生成器。

**这个模块的用途必须说清楚, 否则会被严重误用。**

合成数据不能证明策略赚钱 —— 数据是你按假设造的, 策略在上面盈利只说明它和
你的假设自洽。它只能做两件事, 而这两件事都很重要:

  1. NULL (空对照): 生成一个价格恰好等于真实概率的完全有效市场。
     在这里任何策略都**必须亏钱**, 亏掉手续费和价差那么多。
     谁在 NULL 上赚钱, 谁就有 bug —— 前瞻偏差 / 用了中间价成交 / 漏算手续费,
     这三类致命错误都会在这里现形。这是上线前最有价值的一道闸门。

  2. EDGE (灵敏度): 人为植入一个已知大小的定价偏差。
     策略必须能抓到它。抓不到说明策略根本没被触发, 或者阈值设错了。

跑完这两个, 你知道的是"代码没坏、策略会动"。
是否有真实 alpha, 只有真实采集的快照能回答。
"""

import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone

SCENARIOS = ("null", "residual_edge", "negrisk_edge")


def _iso(dt):
    return dt.replace(tzinfo=timezone.utc).isoformat()


def _make_book(true_price, spread, depth_shares, tick=0.01, levels=5, rng=None):
    """围绕给定价格造一个有深度的订单簿。"""
    rng = rng or random
    half = spread / 2.0
    bid0 = max(tick, round(true_price - half, 3))
    ask0 = min(1 - tick, round(true_price + half, 3))
    if ask0 <= bid0:
        ask0 = min(1 - tick, bid0 + tick)
    bids, asks = [], []
    for i in range(levels):
        bids.append([round(max(tick, bid0 - i * tick), 3),
                     round(depth_shares * rng.uniform(0.6, 1.6), 1)])
        asks.append([round(min(1 - tick, ask0 + i * tick), 3),
                     round(depth_shares * rng.uniform(0.6, 1.6), 1)])
    return bids, asks



def _martingale_paths(true_p, n_steps, rng):
    """
    生成一组鞅路径, 每步 p_{t+1} = p_t + sigma*sqrt(p_t*(1-p_t))*dW。
    这个形式在 0 和 1 处自然吸收, 且 E[p_{t+1} | p_t] = p_t —— 即价格永远是
    最终结果的无偏估计。多结果市场每步重新归一化以保持和为 1。
    """
    n = len(true_p)
    paths = [[p] for p in true_p]
    sigma = 1.6 / max(1, n_steps) ** 0.5
    for _ in range(n_steps - 1):
        nxt = []
        for i in range(n):
            p = paths[i][-1]
            step = sigma * (p * (1 - p)) ** 0.5 * rng.gauss(0, 1)
            nxt.append(min(1.0, max(0.0, p + step)))
        s = sum(nxt)
        if s <= 0:
            nxt = list(true_p); s = sum(nxt)
        for i in range(n):
            paths[i].append(nxt[i] / s)
    return paths


def generate(db_path, scenario="null", n_markets=120, days=30,
             snapshots_per_day=12, seed=42, thin=True):
    """
    造一个和真实采集库结构完全一致的合成库, 回放引擎不需要知道数据是真是假。
    thin=True 模拟长尾市场: 价差宽、深度薄、成交量低。
    """
    assert scenario in SCENARIOS, f"unknown scenario {scenario}"
    rng = random.Random(seed)
    conn = sqlite3.connect(db_path)
    from ..core.db import SCHEMA
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM markets")
    conn.execute("DELETE FROM book_snapshots")
    conn.execute("DELETE FROM market_stats")
    conn.execute("DELETE FROM resolutions")

    t0 = datetime.utcnow() - timedelta(days=days)

    for m in range(n_markets):
        neg = (scenario == "negrisk_edge") and (m % 3 == 0)
        n_out = rng.choice([3, 4]) if neg else 2
        cid = f"synth-{scenario}-{m:04d}"
        tokens = [f"{cid}-t{i}" for i in range(n_out)]

        # 真实概率。二元市场里 token0 的真概率, 多结果则归一化。
        if neg:
            raw = [rng.uniform(0.05, 1.0) for _ in range(n_out)]
            s = sum(raw)
            true_p = [x / s for x in raw]
        else:
            true_p = [rng.betavariate(0.7, 0.7)]
            true_p.append(1 - true_p[0])

        life_days = rng.uniform(2, min(days, 20))
        start = t0 + timedelta(days=rng.uniform(0, max(0.1, days - life_days)))
        end = start + timedelta(days=life_days)

        conn.execute("""INSERT OR REPLACE INTO markets
            (condition_id, slug, question, category, end_date, neg_risk,
             token_ids, outcomes, resolution_src, first_seen, last_seen, raw)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cid, cid, f"[synthetic {scenario}] market {m}", "synthetic",
             _iso(end), 1 if neg else 0, json.dumps(tokens),
             json.dumps([f"O{i}" for i in range(n_out)]),
             "synthetic - no real resolution criteria",
             _iso(start), _iso(end), "{}"))

        # 价格路径必须是鞅: p_t = 给定 t 时刻信息的无偏估计。
        # 结果由路径终点决定, 而不是让价格去"收敛到已知结果" ——
        # 后者会把未来信息塞进历史价格, 任何"买临近结算的高价票"策略都会
        # 凭空赢, 空对照就失去意义。(这个 bug 第一版真的写出来了, 被空对照抓到。)
        n_steps = max(2, int(life_days * snapshots_per_day))
        paths = _martingale_paths(true_p, n_steps, rng)
        winner = max(range(n_out), key=lambda i: paths[i][-1])
        conn.execute("""INSERT OR REPLACE INTO resolutions
            (condition_id, resolved_ts, winning_index) VALUES (?,?,?)""",
            (cid, _iso(end), winner))

        n_snaps = n_steps
        for k in range(n_snaps):
            frac = k / (n_snaps - 1)
            ts = start + timedelta(days=life_days * frac)
            days_left = life_days * (1 - frac)

            for i, tid in enumerate(tokens):
                p = paths[i][min(k, n_steps - 1)]
                p = min(0.99, max(0.01, p))

                sp = rng.uniform(0.03, 0.10) if thin else rng.uniform(0.005, 0.02)
                depth = rng.uniform(30, 150) if thin else rng.uniform(500, 3000)

                # ---- 场景差异: 只在这里植入偏差 ----
                if scenario == "residual_edge" and days_left < 5 and p > 0.88:
                    p = max(0.85, p - 0.05)      # 系统性低估临近结算的赢家
                elif scenario == "negrisk_edge" and neg:
                    p = p * 0.82                 # 篮子和压到 1 以下(需盖过各腿半价差)
                # scenario == "null": 不做任何植入, 价格即真实概率

                bids, asks = _make_book(p, sp, depth, rng=rng)
                conn.execute("""INSERT OR REPLACE INTO book_snapshots
                    (condition_id, token_id, ts, bids, asks) VALUES (?,?,?,?,?)""",
                    (cid, tid, _iso(ts), json.dumps(bids), json.dumps(asks)))

            conn.execute("""INSERT OR REPLACE INTO market_stats
                (condition_id, ts, volume_total, volume_24h, liquidity)
                VALUES (?,?,?,?,?)""",
                (cid, _iso(ts), rng.uniform(500, 20000),
                 rng.uniform(50, 3000) if thin else rng.uniform(5e4, 1e6),
                 rng.uniform(100, 2000)))

    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM book_snapshots").fetchone()[0]
    conn.close()
    return {"scenario": scenario, "markets": n_markets, "snapshots": n, "db": db_path}
