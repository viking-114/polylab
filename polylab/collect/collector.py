"""
真实数据采集器。VPS 上常驻跑这个 —— 它攒的快照是整个系统唯一能回答
"有没有真 alpha"的东西。合成数据永远回答不了。

只存原始订单簿档位, 不存衍生指标: 指标随时能重算, 快照错过就永远没了。
"""
import json
import time
from datetime import datetime, timezone

import httpx

from ..core.db import connect

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
REQ_DELAY = 0.15


def now():
    return datetime.now(timezone.utc).isoformat()


def _get(client, url, params=None, tries=3):
    for i in range(tries):
        try:
            r = client.get(url, params=params, timeout=20.0)
            if r.status_code == 429:
                time.sleep(2 ** i); continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(1 + i)
    return None


def _jf(v, default):
    """Gamma 有些字段返回 JSON 字符串, 有些直接是 list, 两种都兜住。"""
    if v is None:
        return default
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return default


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_markets(client, page=100, max_pages=100):
    """
    扫全站活跃市场。

    Gamma 把 limit 硬顶在 100 —— 请求 500 也只返回 100。所以:
      - offset 必须按**实际返回条数**推进, 不能按请求的页大小
      - 终止条件只能是"这一页空了", 不能是"返回数 < 请求数" —— 后者会让
        第一页就被误判成最后一页, 全站扫描退化成只看前 100 个市场
    """
    out, off = [], 0
    for _ in range(max_pages):
        b = _get(client, f"{GAMMA}/markets",
                 {"active": "true", "closed": "false", "limit": page, "offset": off})
        if not b:
            break
        out.extend(b)
        off += len(b)
        time.sleep(REQ_DELAY)
    return out


def fetch_book(client, token_id):
    b = _get(client, f"{CLOB}/book", {"token_id": token_id})
    if not b:
        return None
    lv = lambda k: [[_f(x.get("price")), _f(x.get("size"))] for x in (b.get(k) or [])]
    return (sorted(lv("bids"), key=lambda x: -(x[0] or 0)),
            sorted(lv("asks"), key=lambda x: (x[0] or 1)))


def upsert_market(conn, m):
    cid = m.get("conditionId") or m.get("condition_id")
    if not cid:
        return None
    ts = now()
    conn.execute("""INSERT INTO markets (condition_id, slug, question, category,
        end_date, neg_risk, token_ids, outcomes, resolution_src, first_seen, last_seen, raw)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(condition_id) DO UPDATE SET
          last_seen=excluded.last_seen, raw=excluded.raw, end_date=excluded.end_date""",
        (cid, m.get("slug"), m.get("question"), m.get("category"), m.get("endDate"),
         1 if m.get("negRisk") else 0,
         json.dumps(_jf(m.get("clobTokenIds"), [])),
         json.dumps(_jf(m.get("outcomes"), [])),
         m.get("description") or m.get("resolutionSource"), ts, ts, json.dumps(m)))
    conn.execute("""INSERT OR REPLACE INTO market_stats
        (condition_id, ts, volume_total, volume_24h, liquidity) VALUES (?,?,?,?,?)""",
        (cid, ts, _f(m.get("volumeNum") or m.get("volume")),
         _f(m.get("volume24hr")), _f(m.get("liquidityNum") or m.get("liquidity"))))
    return cid


def collect_once(db_path, max_vol_24h=20000.0, limit=400):
    """扫全站, 对成交量低于阈值的长尾市场抓订单簿快照。"""
    conn = connect(db_path)
    n_books = 0
    now_iso = now()
    with httpx.Client(headers={"User-Agent": "polylab/0.1"}) as c:
        markets = fetch_markets(c)
        picked = []
        for m in markets:
            cid = upsert_market(conn, m)
            if not cid:
                continue
            if (_f(m.get("volume24hr")) or 0) > max_vol_24h:
                continue
            if not m.get("enableOrderBook", True):
                continue
            end = m.get("endDate") or ""
            # 僵尸市场: end_date 早已过去, Gamma 却仍标 active/未 closed ——
            # 多半卡在 UMA 争议里, 可能永远不结算。不剔掉的话它们会排在
            # "临近结算优先"的最前面白占名额(实测约 96 个), 而 residual 的
            # days_left 检查本来就会把负值全跳过。
            if end and end < now_iso:
                continue
            picked.append((end or "9999", cid, _jf(m.get("clobTokenIds"), [])))
        conn.commit()

        # 合格市场(约 2000)远多于 limit, 所以"取哪 400 个"必须是有意识的选择,
        # 不能听凭 Gamma 的默认返回顺序。按 end_date 升序 —— 临近结算的优先:
        #   - 契合 residual(它本来就只碰 10 天内结算的)
        #   - 结算得快 = 已结算交易数攒得快 = 晋级判定能早点跑得动
        # 代价是远期市场基本采不到。ISO 时间串可直接字典序比较;
        # 没有 end_date 的用 "9999" 兜底, 排到最后。
        picked.sort(key=lambda x: x[0])

        for _, cid, tokens in picked[:limit]:
            for tid in tokens:
                r = fetch_book(c, tid)
                time.sleep(REQ_DELAY)
                if not r:
                    continue
                conn.execute("""INSERT OR REPLACE INTO book_snapshots
                    (condition_id, token_id, ts, bids, asks) VALUES (?,?,?,?,?)""",
                    (cid, tid, now(), json.dumps(r[0]), json.dumps(r[1])))
                n_books += 1
            conn.commit()
    conn.close()
    return {"markets_seen": len(markets), "markets_tracked": len(picked), "books": n_books}


def collect_resolutions(db_path):
    """回填已结算市场的结果。没有这张表, 回测算不出真实盈亏。"""
    conn = connect(db_path)
    # 只回查 end_date 已过的市场。开放中的市场永远不会写进 resolutions
    # (下面 not closed 就 continue), 不加这个条件的话它们每轮都被重查一遍,
    # 而 markets 表只增不减 —— 开销会随采集时间无限膨胀, 每轮迟早超过采集间隔。
    rows = conn.execute("""SELECT condition_id, token_ids FROM markets
        WHERE condition_id NOT IN (SELECT condition_id FROM resolutions)
          AND end_date IS NOT NULL AND end_date <> '' AND end_date < ?""",
        (now(),)).fetchall()
    n = 0
    with httpx.Client(headers={"User-Agent": "polylab/0.1"}) as c:
        for cid, _ in rows:
            d = _get(c, f"{GAMMA}/markets", {"condition_ids": cid})
            time.sleep(REQ_DELAY)
            if not d:
                continue
            m = d[0] if isinstance(d, list) and d else d
            if not m.get("closed"):
                continue
            prices = _jf(m.get("outcomePrices"), [])
            try:
                widx = max(range(len(prices)), key=lambda i: float(prices[i]))
            except Exception:
                continue
            conn.execute("""INSERT OR REPLACE INTO resolutions
                (condition_id, resolved_ts, winning_index) VALUES (?,?,?)""",
                (cid, m.get("endDate") or now(), widx))
            n += 1
    conn.commit(); conn.close()
    return {"resolved": n}


def run_forever(db_path, interval=300, max_vol_24h=20000.0):
    while True:
        try:
            r = collect_once(db_path, max_vol_24h)
            print(f"[{now()}] {r}", flush=True)
            collect_resolutions(db_path)
        except Exception as e:
            print(f"[{now()}] collector error: {e}", flush=True)
        time.sleep(interval)
