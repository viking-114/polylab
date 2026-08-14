"""
评估与晋级闸门。

这个模块存在的理由: 你打算同时跑 6 个策略然后"选跑赢的那个上真钱"。
这个动作本身就是一台过拟合机器 —— 6 个纯噪音的策略里, 最好的那个看起来
一定不错。所以晋级门槛必须为"你从几个里挑"这件事付出代价。

三道闸:
  闸 1  空对照: 在 NULL 合成数据上必须亏钱。赚钱 = 代码有 bug, 直接拦下。
  闸 2  样本量: 已结算交易数达到该 lab 预注册的下限。
  闸 3  统计显著 + 多重比较校正: t 统计量须超过按 lab 数量校正后的临界值,
        且必须在从未用于调参的 holdout 段上通过。

任何一闸不过, 不许上真钱。门槛写死在代码里, 不许跑完再回来改 —— 这一条
靠纪律, 不靠程序, 但至少让改动会留在 git 历史里。
"""

import math

# Šidák 校正后的双侧临界 z 值 (alpha_family = 0.05)
def critical_z(n_labs, alpha=0.05):
    if n_labs < 1:
        n_labs = 1
    alpha_each = 1 - (1 - alpha) ** (1.0 / n_labs)
    # 正态分位数的有理近似 (Acklam), 双侧
    p = 1 - alpha_each / 2
    return _norm_ppf(p)


def _norm_ppf(p):
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    pl, ph = 0.02425, 1 - 0.02425
    if p < pl:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > ph:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


def trade_metrics(account):
    """按已结算交易算, 未结算持仓不计入 —— 浮盈不是盈利。"""
    trades = account.closed_trades
    n = len(trades)
    if n == 0:
        return {"n": 0, "total_pnl": 0.0, "mean_pnl": 0.0, "std_pnl": 0.0,
                "t_stat": 0.0, "win_rate": 0.0, "worst": 0.0,
                "roi": 0.0, "total_fees": sum(f["fee"] for f in account.fills)}
    pnls = [t["pnl"] for t in trades]
    total = sum(pnls)
    mean = total / n
    var = sum((x - mean) ** 2 for x in pnls) / (n - 1) if n > 1 else 0.0
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 0 else 0.0
    fees = sum(f["fee"] for f in account.fills)
    return {
        "n": n, "total_pnl": total, "mean_pnl": mean, "std_pnl": std,
        "t_stat": t, "win_rate": sum(1 for x in pnls if x > 0) / n,
        "worst": min(pnls), "total_fees": fees,
        "roi": total / account.starting_cash if account.starting_cash else 0.0,
        "avg_slippage_bps": (sum(f["slippage_bps"] for f in account.fills) /
                             len(account.fills)) if account.fills else 0.0,
    }


def gate(lab, null_metrics, holdout_metrics, n_labs, alpha=0.05):
    """
    返回 (verdict, reasons)。verdict ∈ {PROMOTE, HOLD, KILL, BUG}
    """
    reasons = []

    # 闸 1 —— 空对照
    if null_metrics is None:
        reasons.append("未跑空对照测试")
        return "HOLD", reasons
    if null_metrics["n"] > 0 and null_metrics["total_pnl"] > 0:
        reasons.append(
            f"空对照上盈利 {null_metrics['total_pnl']:+.2f} —— 有效市场里不该赚钱。"
            f"检查: 前瞻偏差 / 用中间价成交 / 漏算手续费")
        return "BUG", reasons
    reasons.append(f"空对照通过 (PnL {null_metrics['total_pnl']:+.2f}, 符合预期的亏损)")

    # 闸 2 —— 样本量
    n = holdout_metrics["n"]
    if n < lab.min_resolved_trades:
        reasons.append(f"样本不足: {n} < 预注册下限 {lab.min_resolved_trades}")
        return "HOLD", reasons
    reasons.append(f"样本量通过 ({n} 笔已结算)")

    # 闸 3 —— 校正后的显著性
    zc = critical_z(n_labs, alpha)
    t = holdout_metrics["t_stat"]
    if holdout_metrics["total_pnl"] <= 0:
        reasons.append(f"holdout 段亏损 {holdout_metrics['total_pnl']:+.2f}")
        return "KILL", reasons
    if t < zc:
        reasons.append(
            f"t={t:.2f} 未达 {n_labs} 个策略校正后的临界值 {zc:.2f} —— "
            f"从多个策略里挑最好的必须付这个代价")
        return "HOLD", reasons

    reasons.append(f"显著性通过 t={t:.2f} >= {zc:.2f} (Šidák, {n_labs} labs)")
    return "PROMOTE", reasons


def format_report(rows):
    """rows: [(lab_id, metrics, verdict, reasons)]"""
    out = []
    head = (f"{'lab':<16}{'笔数':>6}{'总盈亏':>10}{'ROI':>8}{'胜率':>7}"
            f"{'t':>7}{'最差':>9}{'滑点bps':>9}  判定")
    out.append(head)
    out.append("-" * len(head))
    for lab_id, m, verdict, _ in rows:
        out.append(f"{lab_id:<16}{m['n']:>6}{m['total_pnl']:>10.2f}"
                   f"{m['roi']*100:>7.1f}%{m['win_rate']*100:>6.0f}%"
                   f"{m['t_stat']:>7.2f}{m['worst']:>9.2f}"
                   f"{m.get('avg_slippage_bps', 0):>9.1f}  {verdict}")
    return "\n".join(out)
