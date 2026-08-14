"""polylab CLI —— VPS 上就跑这个。"""

import argparse
import json
import os
import sys

from .core import stats as st
from .labs import REGISTRY, ALL_LABS
from .sim import synthetic, replay


def _mk_labs(names):
    if not names or names == ["all"]:
        chosen = ALL_LABS
    else:
        chosen = [REGISTRY[n] for n in names]
    out, skipped = [], []
    for cls in chosen:
        if cls.requires:
            skipped.append((cls.lab_id, cls.requires))
            continue
        out.append(cls())
    return out, skipped


def cmd_synth(args):
    for sc in (args.scenarios or list(synthetic.SCENARIOS)):
        path = os.path.join(args.outdir, f"synth_{sc}.db")
        info = synthetic.generate(path, scenario=sc, n_markets=args.markets,
                                  days=args.days, seed=args.seed)
        print(f"  {sc:<16} {info['snapshots']:>7} 快照 -> {path}")


def cmd_verify(args):
    """完整验证流程: 空对照 + 灵敏度。这一步不通过, 后面全部免谈。"""
    labs, skipped = _mk_labs(args.labs)
    if skipped:
        for lid, req in skipped:
            print(f"  跳过 {lid}: 缺少数据源 {req}")
    print(f"\n参与验证的 lab: {[l.lab_id for l in labs]}\n")

    null_path = os.path.join(args.outdir, "synth_null.db")
    if not os.path.exists(null_path):
        print("先跑 polylab synth", file=sys.stderr)
        return 1

    print("=" * 78)
    print("闸 1 — 空对照 (有效市场)。所有策略必须亏钱, 赚钱即 bug。")
    print("=" * 78)
    r_null = replay.run(null_path, labs, starting_cash=args.cash,
                        data_source="synthetic:null", segment="null")
    null_m = {lid: st.trade_metrics(v["account"]) for lid, v in r_null["results"].items()}
    for lid, m in null_m.items():
        flag = "  <== BUG: 有效市场里不该赚钱" if m["n"] > 0 and m["total_pnl"] > 0 else ""
        print(f"  {lid:<16} {m['n']:>4} 笔  PnL {m['total_pnl']:>9.2f}  "
              f"手续费 {m['total_fees']:>7.2f}{flag}")

    print("\n" + "=" * 78)
    print("闸 2 — 灵敏度 (植入已知偏差)。策略必须抓得到, 抓不到说明根本没触发。")
    print("=" * 78)
    for sc in ("residual_edge", "negrisk_edge"):
        p = os.path.join(args.outdir, f"synth_{sc}.db")
        if not os.path.exists(p):
            continue
        labs2, _ = _mk_labs(args.labs)
        r = replay.run(p, labs2, starting_cash=args.cash,
                       data_source=f"synthetic:{sc}", segment="edge")
        print(f"\n  [{sc}]")
        for lid, v in r["results"].items():
            m = st.trade_metrics(v["account"])
            print(f"    {lid:<16} {m['n']:>4} 笔  PnL {m['total_pnl']:>9.2f}  "
                  f"胜率 {m['win_rate']*100:>4.0f}%")
    print("\n注: 合成数据只验证代码正确和策略会触发, 不证明有真实 alpha。")
    return 0


def cmd_run(args):
    """在真实采集库上回放, 按 train/validate/holdout 三段切。"""
    labs, skipped = _mk_labs(args.labs)
    for lid, req in skipped:
        print(f"  跳过 {lid}: 缺少数据源 {req}")

    import sqlite3
    conn = sqlite3.connect(args.db)
    row = conn.execute("SELECT MIN(ts), MAX(ts) FROM book_snapshots").fetchone()
    conn.close()
    if not row or not row[0]:
        print("库里没有快照。先跑采集器攒数据。", file=sys.stderr)
        return 1
    lo, hi = row
    print(f"数据范围 {lo} .. {hi}")

    # 时间三分: 调参只许用 train, holdout 只看一次
    segs = _split(lo, hi)
    null_path = os.path.join(args.outdir, "synth_null.db")
    null_m = None
    if os.path.exists(null_path):
        labs_n, _ = _mk_labs(args.labs)
        rn = replay.run(null_path, labs_n, starting_cash=args.cash,
                        data_source="synthetic:null", segment="null", persist=False)
        null_m = {lid: st.trade_metrics(v["account"]) for lid, v in rn["results"].items()}

    rows = []
    for name, (a, b) in segs.items():
        labs_s, _ = _mk_labs(args.labs)
        r = replay.run(args.db, labs_s, starting_cash=args.cash,
                       ts_from=a, ts_to=b, segment=name, data_source="replay")
        print(f"\n--- {name}  [{a} .. {b}) ---")
        seg_rows = []
        for lid, v in r["results"].items():
            m = st.trade_metrics(v["account"])
            verdict = "-"
            if name == "holdout":
                lab = next(l for l in labs_s if l.lab_id == lid)
                verdict, why = st.gate(lab, (null_m or {}).get(lid), m, len(labs_s))
                rows.append((lid, m, verdict, why))
            seg_rows.append((lid, m, verdict, []))
        print(st.format_report(seg_rows))

    if rows:
        print("\n" + "=" * 78)
        print("晋级判定 (只有 PROMOTE 才允许接触真钱)")
        print("=" * 78)
        for lid, m, verdict, why in rows:
            print(f"\n{lid}: {verdict}")
            for w in why:
                print(f"   - {w}")
    return 0


def _split(lo, hi, ratios=(0.5, 0.25, 0.25)):
    from datetime import datetime
    a = datetime.fromisoformat(lo.replace("Z", "+00:00"))
    b = datetime.fromisoformat(hi.replace("Z", "+00:00"))
    span = (b - a).total_seconds()
    t1 = a.timestamp() + span * ratios[0]
    t2 = t1 + span * ratios[1]
    f = lambda t: datetime.fromtimestamp(t, tz=a.tzinfo).isoformat()
    return {"train": (lo, f(t1)), "validate": (f(t1), f(t2)), "holdout": (f(t2), hi)}


def cmd_collect(args):
    from .collect.collector import run_forever, collect_once, collect_resolutions
    if args.once:
        print(collect_once(args.db, args.max_vol))
        print(collect_resolutions(args.db))
        return 0
    run_forever(args.db, interval=args.interval, max_vol_24h=args.max_vol)


def cmd_labs(args):
    for cls in ALL_LABS:
        req = f"  [需要: {', '.join(cls.requires)}]" if cls.requires else ""
        print(f"  {cls.lab_id:<16} {cls.description}{req}")
        print(f"  {'':<16} 预注册最小样本 {cls.min_resolved_trades} 笔")


def main(argv=None):
    p = argparse.ArgumentParser(prog="polylab")
    p.add_argument("--outdir", default="data")
    p.add_argument("--cash", type=float, default=1000.0)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("synth", help="生成合成数据集")
    s.add_argument("--scenarios", nargs="*")
    s.add_argument("--markets", type=int, default=150)
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--seed", type=int, default=42)
    s.set_defaults(func=cmd_synth)

    v = sub.add_parser("verify", help="空对照 + 灵敏度验证")
    v.add_argument("--labs", nargs="*", default=["all"])
    v.set_defaults(func=cmd_verify)

    r = sub.add_parser("run", help="在真实采集库上回放并判定晋级")
    r.add_argument("--db", required=True)
    r.add_argument("--labs", nargs="*", default=["all"])
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("collect", help="采集真实订单簿快照")
    c.add_argument("--db", default="data/live.db")
    c.add_argument("--interval", type=int, default=300)
    c.add_argument("--max-vol", type=float, default=20000.0)
    c.add_argument("--once", action="store_true")
    c.set_defaults(func=cmd_collect)

    l = sub.add_parser("labs", help="列出所有实验室")
    l.set_defaults(func=cmd_labs)

    args = p.parse_args(argv)
    os.makedirs(args.outdir, exist_ok=True)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
