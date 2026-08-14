"""
回放引擎。按时间戳严格推进, 每个 Lab 只能看到"当下及以前"。

前瞻偏差的防线有三层:
  1. MarketView 是 frozen dataclass, 只装当前快照 + 已截断的历史
  2. 快照按 ts 全局排序后单向消费, 引擎自己也拿不到未来
  3. 结算只在 resolved_ts <= 当前时间时才触发

挂单(maker)成交是简化模拟: 若后续某个快照里对手价穿过你的挂单价, 判定成交。
这会高估成交率、低估逆向选择 —— 已在 labs/market_making.py 里标注。
"""

import json
import uuid
from collections import defaultdict

from ..core import book as bk
from ..core.base import Book, LabContext, Market, MarketView
from ..core.broker import PaperBroker, RiskLimits


def _load_markets(conn):
    out = {}
    for r in conn.execute("""SELECT condition_id, question, token_ids, outcomes,
                                    end_date, neg_risk, category, resolution_src
                             FROM markets"""):
        out[r[0]] = Market(
            condition_id=r[0], question=r[1],
            token_ids=tuple(json.loads(r[2] or "[]")),
            outcomes=tuple(json.loads(r[3] or "[]")),
            end_date=r[4], neg_risk=bool(r[5]),
            category=r[6], resolution_src=r[7],
        )
    return out


def _days_left(end_date, now_ts):
    from datetime import datetime
    try:
        e = datetime.fromisoformat((end_date or "").replace("Z", "+00:00"))
        n = datetime.fromisoformat(now_ts.replace("Z", "+00:00"))
        return (e - n).total_seconds() / 86400
    except Exception:
        return None


def run(db_path, labs, starting_cash=1000.0, limits=None,
        data_source="replay", segment="all", ts_from=None, ts_to=None,
        run_id=None, persist=True, taker_bps=bk.DEFAULT_TAKER_BPS):
    """
    labs: Lab 实例列表。每个 lab 拿到独立账户, 互相看不到。
    ts_from / ts_to: 时间切片, 用来做 train / validate / holdout 分段。
    """
    from ..core.db import connect
    conn = connect(db_path)
    run_id = run_id or uuid.uuid4().hex[:12]
    markets = _load_markets(conn)
    broker = PaperBroker(starting_cash, limits or RiskLimits(), taker_bps)

    # 结算表
    resolutions = {r[0]: (r[1], r[2]) for r in
                   conn.execute("SELECT condition_id, resolved_ts, winning_index FROM resolutions")}
    settled = set()

    # 最新统计
    stats_cache = {}
    stat_rows = conn.execute(
        "SELECT condition_id, ts, volume_24h, liquidity FROM market_stats ORDER BY ts")
    stats_by_time = defaultdict(dict)
    for cid, ts, v24, liq in stat_rows:
        stats_by_time[cid][ts] = {"volume_24h": v24, "liquidity": liq}

    # 按时间戳分组的快照
    q = "SELECT ts, condition_id, token_id, bids, asks FROM book_snapshots"
    cond, args = [], []
    if ts_from:
        cond.append("ts >= ?"); args.append(ts_from)
    if ts_to:
        cond.append("ts < ?"); args.append(ts_to)
    if cond:
        q += " WHERE " + " AND ".join(cond)
    q += " ORDER BY ts"

    current = defaultdict(dict)      # cid -> {token_id: Book}
    marks = {}                       # token_id -> 最新中间价
    pending_makers = defaultdict(list)
    opportunity_life = defaultdict(list)

    batch, batch_ts = [], None
    rows = list(conn.execute(q, args))

    def flush(ts):
        if not batch:
            return
        touched = set()
        for cid, tid, bids, asks in batch:
            b = Book(token_id=tid, ts=ts, bids=tuple(bids), asks=tuple(asks))
            current[cid][tid] = b
            m = bk.mid_price(bids, asks)
            if m:
                marks[tid] = m
            touched.add(cid)
        batch.clear()

        day_key = ts[:10]

        for cid in touched:
            mk = markets.get(cid)
            if not mk:
                continue
            # 取该市场当前时点最新的统计
            st = {}
            for sts, sv in stats_by_time.get(cid, {}).items():
                if sts <= ts:
                    st = sv
            st = dict(st)
            st["days_left"] = _days_left(mk.end_date, ts)

            view = MarketView(now=ts, market=mk, books=dict(current[cid]), stats=st)

            for lab in labs:
                acct = broker.account(lab.lab_id)
                broker.mark_day(acct, day_key, marks)
                ctx = LabContext(
                    lab_id=lab.lab_id, cash=acct.cash,
                    positions=dict(acct.positions),
                    equity=acct.equity(marks),
                    trade_count=len(acct.fills),
                    paused=bool(acct.paused_until),
                    params=lab.params,
                )
                try:
                    intents = lab.on_snapshot(view, ctx) or []
                except Exception as e:      # 一个 lab 崩了不能带塌全场
                    broker.rejections.append({"lab": lab.lab_id, "why": f"error: {e}",
                                              "market": cid, "reason": ""})
                    continue

                for it in intents:
                    b = current[cid].get(it.token_id)
                    if not b:
                        continue
                    if it.order_type == "maker":
                        pending_makers[it.token_id].append((ts, it))
                        continue
                    if it.meta.get("basket_sum") is not None:
                        opportunity_life[lab.lab_id].append(ts)
                    broker.submit(it, list(b.bids), list(b.asks), marks, ts)

        # 挂单成交判定: 价格穿过挂单价
        for tid, queue in list(pending_makers.items()):
            b = None
            for cid in touched:
                if tid in current[cid]:
                    b = current[cid][tid]
                    break
            if not b:
                continue
            keep = []
            for placed_ts, it in queue:
                crossed = (
                    (it.side == "buy" and b.asks and b.asks[0][0] <= it.limit_price) or
                    (it.side == "sell" and b.bids and b.bids[0][0] >= it.limit_price)
                )
                if crossed:
                    fake_bids = [[it.limit_price, it.shares]]
                    fake_asks = [[it.limit_price, it.shares]]
                    broker.submit(it, fake_bids, fake_asks, marks, ts)
                elif ts != placed_ts:
                    pass          # 一个周期没成交就撤单, 避免陈单幻觉
                else:
                    keep.append((placed_ts, it))
            pending_makers[tid] = keep

        # 到期结算
        for cid, (rts, widx) in resolutions.items():
            if cid in settled or not rts or rts > ts:
                continue
            mk = markets.get(cid)
            if not mk:
                continue
            for i, tid in enumerate(mk.token_ids):
                for lab in labs:
                    broker.settle(lab.lab_id, tid, won=(i == widx), ts=ts)
            settled.add(cid)

    for ts, cid, tid, bj, aj in rows:
        if batch_ts is not None and ts != batch_ts:
            flush(batch_ts)
        batch_ts = ts
        batch.append((cid, tid, json.loads(bj), json.loads(aj)))
    if batch_ts:
        flush(batch_ts)

    # 收尾: 未结算持仓按最后中间价标记
    results = {}
    for lab in labs:
        acct = broker.account(lab.lab_id)
        results[lab.lab_id] = {
            "account": acct,
            "final_equity": acct.equity(marks),
            "starting_cash": acct.starting_cash,
            "n_fills": len(acct.fills),
            "n_resolved": len(acct.closed_trades),
        }

    if persist:
        _persist(conn, run_id, labs, broker, data_source, segment)
    conn.commit()
    conn.close()
    return {"run_id": run_id, "results": results, "broker": broker,
            "rejections": broker.rejections}


def _persist(conn, run_id, labs, broker, data_source, segment):
    for lab in labs:
        acct = broker.account(lab.lab_id)
        for i, f in enumerate(acct.fills):
            conn.execute("""INSERT OR REPLACE INTO run_trades
                (run_id, lab_id, seq, ts, condition_id, token_id, side,
                 shares, price, fee, slippage_bps, reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id, lab.lab_id, i, f["ts"], f["condition_id"], f["token"],
                 f["side"], f["shares"], f["price"], f["fee"],
                 f["slippage_bps"], f["reason"]))
        conn.execute("""INSERT OR REPLACE INTO runs
            (run_id, lab_id, ts, data_source, segment, params, metrics)
            VALUES (?,?,?,?,?,?,?)""",
            (run_id, lab.lab_id, "", data_source, segment,
             json.dumps(lab.params, default=str), "{}"))
