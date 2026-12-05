# polylab

## Overview

`polylab` is a research workbench for Polymarket long-tail strategies featuring six isolated strategy labs under a unified paper orderbook matching engine, risk controller, and promotion gate.

**Designed to prevent self-deception rather than curve-fit profits:**
- **Martingale null-control synthetic testing**: Generates efficient-market price paths where any valid strategy must lose money to fees and spread — immediately exposing lookahead bias, mid-price fill bugs, or missing fee accounting.
- **Sensitivity (edge) sanity checks**: Verifies strategies reliably trigger on known injected market inefficiencies before testing on real collected snapshots.
- **Sidak multiple-testing correction**: Applies strict `critical_z(6)` promotion thresholds and pre-registered `min_resolved_trades` gates to guard against multi-strategy overfitting.

---

Polymarket 长尾策略实验台。六个互相隔离的策略实验室，统一的纸面撮合、风控和晋级评估。

**这个系统的设计目标不是赚钱，是不让你骗自己。**

---

## 三件必须先想明白的事

**1. 合成数据不能证明策略赚钱。**
数据是你按假设造的，策略在上面盈利只说明它和你的假设自洽。合成数据只做两件事：

- **空对照（null）**：生成一个价格恰好等于条件概率的有效市场。任何策略在这里**必须亏钱**，亏掉手续费和价差那么多。谁在空对照上赚钱，谁就有 bug——前瞻偏差、用中间价成交、漏算手续费，三类致命错误都在这里现形。
- **灵敏度（edge）**：人为植入已知大小的偏差，策略必须抓得到。抓不到说明根本没触发。

跑完这两个，你知道的是「代码没坏、策略会动」。有没有真 alpha，只有真实采集的快照能回答。

> 开发过程中空对照抓到的第一个 bug 就在数据生成器里：早期版本让价格「向真实结果收敛」，把未来信息塞进了历史价格，任何买高价临近结算票的策略都凭空赢。现在的价格路径是鞅（`_martingale_paths`），结果由路径终点决定，而不是反过来。

**2. 「跑六个选最好的」本身是一台过拟合机器。**
六个纯噪音的策略里，最好的那个看起来一定不错。所以晋级门槛做了 Šidák 多重比较校正——你从几个里挑，就要为挑这件事付多少代价。`stats.critical_z(6)` 明显严于 `critical_z(1)`。

**3. 门槛必须预注册。**
每个 lab 的 `min_resolved_trades` 写死在类属性里。跑完再回来改，git 会记住。

---

## 三道晋级闸门

只有 `PROMOTE` 才允许接触真钱。

| 闸 | 检查 | 不过的含义 |
|---|---|---|
| 1 | 空对照上不能盈利 | `BUG` — 代码有问题，先修 |
| 2 | 已结算交易数 ≥ 预注册下限 | `HOLD` — 继续攒数据 |
| 3 | holdout 段 t 值 ≥ Šidák 校正临界值 | `HOLD` / `KILL` |

数据按时间切成 train / validate / holdout。调参只许用 train，**holdout 只看一次**，看完不管结果如何都不许回去改参数。这一条靠纪律，程序管不住你。

---

## 实验室隔离契约

每个 Lab 是封闭单元：

- 自己的虚拟本金、持仓、成交记录，按 `lab_id` 分区
- 只能通过只读的 `MarketView`（frozen dataclass，只含当前及历史）看数据
- 看不到其他 Lab 的任何状态
- 只能返回 `OrderIntent`，撮合和风控由外部统一执行——策略疯了，风控还得能刹住车

新增策略只要继承 `Lab` 并实现 `on_snapshot`，其余全部复用。

### 六个实验室

| lab_id | 方向 | 状态 |
|---|---|---|
| `residual` | 临近结算残值 | 已实现 |
| `market_making` | 长尾双边做市 | 已实现（成交模型待校准，见下） |
| `negrisk` | 多结果篮子套利 | 已实现 |
| `sports_odds` | 冷门体育相对博彩隐含概率 | 接口就绪，缺赔率源 |
| `weather` | 天气市场相对数值预报 | 接口就绪，缺预报源 |
| `clause` | 结算条款歧义 | 接口就绪，缺 LLM 接入 |

后三个故意**不用随机数填充**。一个跑在假数据上的策略会给你一份假的业绩单，引擎发现数据源缺失会跳过并说明原因。

---

## 用法

```bash
pip install -r requirements.txt

python -m polylab.cli labs                    # 列出实验室
python -m polylab.cli synth                   # 生成合成数据集
python -m polylab.cli verify                  # 空对照 + 灵敏度（先过这关）

python -m polylab.cli collect --db data/live.db --interval 300   # 真实采集，VPS 常驻
python -m polylab.cli run --db data/live.db                      # 三段回放 + 晋级判定
```

## VPS 部署

```bash
REPO_URL=git@github.com:<你>/polylab.git bash deploy/setup-vps.sh
journalctl -u polylab-collector -f
```

采集阶段**不需要任何密钥**，`.env` 保持为空。systemd unit 里已经锁死了权限。私钥只在真钱阶段才引入，而那一步的前提是三道闸门全过。

---

## 已知限制（别假装它们不存在）

**挂单成交模型是最弱的一环。** 目前判定逻辑是「后续快照里对手价穿过你的挂单价即成交」，这意味着 maker 单**只在市场朝不利方向移动时成交**——纯逆向选择，没有任何良性成交。这个模型极度悲观，`market_making` 在所有场景下都巨亏很可能是模型问题而不是策略问题。**在用真实小额挂单校准成交率之前，不要相信 `market_making` 的任何回测结果，也不要因为它亏就淘汰它。**

**快照频率决定了能测什么。** 5 分钟一次的快照测不了任何秒级机会。如果 `negrisk` 的机会存活时间中位数接近你的采集间隔，说明这个方向在拼速度——而拼速度你赢不了，该淘汰。

**结算数据靠回填。** `resolutions` 表来自 Gamma 的 `outcomePrices`，UMA 争议期的市场可能状态不准。

**滑点 ≠ 跨价差。** `slippage_bps` 只记录相对盘口最优价的深度冲击，跨价差成本单独记在 `spread_cost_bps`。混用这两个会让你在长尾市场里拦掉所有订单（第一版就是这么错的）。
