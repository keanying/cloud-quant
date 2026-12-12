# QTW 量化交易控制台 v3（OKX / Gate.io · 页面版）

面向 kean 的**系统化**加密货币交易 Web 控制台：配置 OKX 或 Gate.io API Key、真实历史回测、做多 / 做空 / 现货进出场时机、后台自动买卖（默认纸面）。
界面视觉按 kean 提供的参考稿实现：彩色渐变底 + 悬浮圆角平板 + 深紫胶囊侧栏 + 卡片 / 快速摘要 / 右侧列表。

> ⚠️ **这是系统化纸面 / 研究工具，不构成投资建议。实盘交易可能亏损全部本金。**
>
> **数据：只用 OKX / Gate.io 官方公共接口的真实行情，纸面交易与回测都不需要 API Key；不使用任何模拟 / 合成 / 插值数据，请求失败直接报错。**
> 默认 **纸面模式**；实盘需要通过五道闸门（见下文），本版本开发与测试中**从未发送过任何实盘或交易所模拟盘订单**。

## 一键启动

**最简单：双击 `run.py`**（Windows 上若双击打开的是编辑器，就双击 `run.bat`）。不需要命令行，它会：

1. 首次运行自动创建 `.venv` 并安装依赖（默认源失败会自动换清华镜像重试）；
2. 检测能否直连 OKX，连不上时自动尝试本机代理（Clash 7890 / 7897、v2rayN 10809 等）；
3. 启动服务并用浏览器打开 `http://127.0.0.1:8787/`；已在运行则只打开页面。

关掉窗口即停止服务。端口、打开哪个页面、代理地址都在 `run.py` 顶部「可改设置」里（用记事本改）。默认纸面模式，不下真实订单。需要 Python 3.10+（python.org 安装时勾选 “Add python.exe to PATH”）。

命令行方式（Linux / macOS / Git Bash）：

```bash
cd /workspace/quant-trading-web
./start.sh            # 首次自动创建 .venv 并安装依赖；若已在跑则幂等退出
./ensure_up.sh        # 24/7 保活：health 已 ok 则跳过，否则 nohup 后台拉起并写 data/qtw.pid / data/server.log
# 打开 http://127.0.0.1:8787
```

可选：`QTW_PORT=9000 ./start.sh` 换端口；`QTW_MASTER_PASSPHRASE='你的口令' ./start.sh` 用口令派生主密钥（见“密钥存储”）。`ensure_up.sh` 默认强制 `QTW_ALLOW_LIVE_ORDERS=0`（除非你事先已显式 export=1）。

## 网络 / 代理（国内访问 OKX）

OKX 的 WebSocket / REST 在部分网络（尤其是国内）会出现 `ConnectionResetError`（连接被重置）或 `gaierror`（DNS 解析失败）。这不是策略故障：系统不会编造价格，会自动改用官方 REST 轮询；Gate 行情仍可独立工作。日志在连续失败几次后会收成一条警告，重连间隔按 5 秒、10 秒、20 秒……最长 5 分钟递增，避免每分钟刷屏。

**在 Windows（CMD）里先开本地代理再启动**（端口改成你自己的代理端口，常见为 Clash 的 7890）：

```bat
cd /d D:\PRD\cloud_quant
set HTTPS_PROXY=http://127.0.0.1:7890
set HTTP_PROXY=http://127.0.0.1:7890
.venv\Scripts\python -m qtw serve
```

PowerShell：

```powershell
cd D:\PRD\cloud_quant
$env:HTTPS_PROXY="http://127.0.0.1:7890"
$env:HTTP_PROXY="http://127.0.0.1:7890"
.venv\Scripts\python -m qtw serve
```

若用 Git Bash，在同一终端里 `export HTTPS_PROXY=http://127.0.0.1:7890 HTTP_PROXY=http://127.0.0.1:7890` 后执行 `./start.sh`。

也可以只设 `QTW_PROXY`（优先级最高，WebSocket 与 REST 都会走它）：

```bat
set QTW_PROXY=http://127.0.0.1:7890
```

`set QTW_PROXY=none` 可强制直连（忽略系统里已有的 `HTTPS_PROXY`）。环境变量必须在**启动进程的同一个窗口**里设置，设好后重启本程序才会生效。

其他可选变量：

| 变量 | 作用 |
|---|---|
| `QTW_OKX_REST_HOST` | 指定官方 REST 域名，例如 `openapi.okx.com` 或 `www.okx.com`（推荐前者）。地区站账户才用 `us.okx.com` / `eea.okx.com` / `tr.okx.com`。 |
| `QTW_OKX_WS_HOST` | 指定官方 WebSocket 域名，默认 `ws.okx.com`。地区站才用 `wsus.okx.com` / `wseea.okx.com`。 |
| `QTW_DISABLE_OKX_WS=1` | 不连 OKX WebSocket，OKX 价格只走官方 REST 轮询；Gate 实时连接不受影响。 |

只使用 OKX 文档里的官方域名。`aws.okx.com` / `wsaws.okx.com` 已于 2025-04-28 停用；WebSocket `:8443` 已于 2026-10-31 对公网停止，默认不再尝试。顶部行情状态若显示「REST 兜底」或「OKX 不可达」，点击可看到原因和上述配置建议。

命令行（不开页面也能用）：

```bash
.venv/bin/python -m qtw backtest --venue okx --bars 1500   # 回测并写 CSV
.venv/bin/python -m qtw signals                              # 打印当前信号
.venv/bin/python -m qtw cycle                                # 执行一次纸面调仓
.venv/bin/python -m pytest -q                                # 单元测试
```

## 页面

单页前端（`static/index.html` + `static/js/*.js`，浅色鼠尾草绿）。布局全部流式：卡片按行自动换行 / 拉伸，没有固定最大宽度，左侧导航只有图标（悬停显示名称），手机上导航栏移到底部。
每张卡片都有标题和一句白话说明（这块是干什么的）；不常用的参数收在「更多参数 / 高级设置」折叠区，技术细节收在 **!** 叹号里。右上角「查看」切换机器人，所有页面跟着切换。

| 路由 | 页面 | 内容 |
|---|---|---|
| `#/home` | 总览 | 账户资金与资金曲线、现在在做什么、4 个关键数字、持仓、行情（点一行看 K 线） |
| `#/auto` | 自动交易 | 总开关（立即检查一次 / 紧急停止）、机器人列表（一行一个，带开关）、持仓与策略方向表（策略方向 / 持仓方向 / 数量 / 开仓价 / 现价 / 盈亏 / 止损价 / 下一步，每行可单独平仓，另有一键全部平仓）；表上方一行风控状态（熔断是否生效、今天回撤），被熔断的币标「插针保护」等，移动止损生效时止损价下标「移动止损·保本 / 跟随 / 锁利」 |
| `#/market` | 行情 | 币种列表、系统怎么看这个币（判断 / 状态 / 止损 / 计划金额 / 下次检查）、实时 K 线（可切 1m / 5m / 15m / 30m / 1h / 4h / 1d，★ = 策略周期，只有它画均线和信号），鼠标移到 K 线上显示开 / 高 / 低 / 收、涨跌额、涨跌幅、振幅、成交额（交易所原样返回的 USDT 成交额）；主动量机器人可展开买卖力量热力格；「实时波动与风控」折叠区：该币熔断状态、1m / 5m / 15m / 1h / 1d 实时 ATR、ρ_micro / ρ_macro、大周期方向、毫米级止损宽度、方案杠杆（仅参考；实际杠杆见持仓表） |
| `#/backtest` | 回测 | 常用参数直接显示、其余收在「更多参数」；结果：4 个数字、资金曲线、回撤、每一笔交易、CSV |
| `#/orders` | 交易记录 | 4 个数字 + 标签页：持仓（平仓 / 暂停 / 恢复 / 全部平仓）、已完成交易、成交明细、下单日志 |
| `#/risk` | 策略设置 | 常用设置（每笔最多亏、每个币最多买、起始资金、交易哪些币）；高级设置（策略参数、手续费、检查频率）；自动调参（每个机器人开关 + 现在调一次 + 上次结果）；极端行情风控（每个机器人：熔断 / 动态仓位 / 移动止损 / 止损方式，实盘限价开仓）；每个机器人一张卡；危险操作 |
| `#/lab` | 风控测试 | 选 90 / 180 / 300 天 → 开始测试：把当前机器人的历史交易放到 OKX 1 分钟 K 线上逐分钟重放，表格对比各项风控的收益、回撤、夏普、前半 / 后半、加滑点后的结果和严格结论，下方资金曲线 |
| `#/settings` | 账户与实盘 | 数据来源 + 一行连接状态、实盘开关与 5 项检查、OKX / Gate API 密钥 |
| `#/help` | 帮助 | 每个页面是干什么的、名词解释、三个机器人怎么赚钱、风险提示 |

旧链接 `/autotrade`、`/classic` 会跳到 `#/auto`。

## 已约定规则

| 项目 | 设定 |
|---|---|
| 标的池 | BTC / ETH / BNB / SOL / XRP / ADA / DOGE / AVAX 的 USDT 对（页面可改） |
| 行情 | OKX 或 Gate.io 官方**公共** REST（无需密钥） |
| 起始纸面资金 | 1000 USDT |
| 品种 | 多空都走 USDT 永续（`split` 模式做多用现货，现货永远 1 倍） |
| 永续杠杆 | **逐仓 10–100 倍**（2026-12-12 起，`risk.leverage_min / leverage_max`），按止损距离逐笔自动选，强平线至少在止损 2 倍远处；`leverage_max = 1` 回到 1 倍规则 |
| 单笔最大风险 | 权益 × 5%（只可调低）——不管多少倍杠杆，亏到止损最多亏这么多 |
| 单币最大权重 | 20%（只可调低；开杠杆时按保证金算） |
| 总敞口 | ≤ 1 × 权益（开杠杆时按保证金合计算）；另加：全部持仓同时打到止损合计最多亏 20%（`max_total_risk`）；同时入场多个币时等比缩放 |
| 手续费假设 | 分市场 taker：现货 10 bps（0.10%）、永续 5.1 bps（0.051%），按实际账户费率；maker 8 / 2 bps 记录备用 |
| 交付格式 | CSV |
| 界面时区 | Asia/Shanghai（北京时间）；API 另附 `*_la`（美西）与 `*_sh`（北京时间） |

## 策略：`dual_ma_trend_4h_v1`

* 只用**已收盘**的 4h K 线（OKX 用 `confirm=1`，Gate 用 `window_closed=true`，并再按收盘时间二次过滤）。
* SMA20 > SMA60 → **做多 → 现货**；SMA20 < SMA60 → **做空 → USDT 永续**；否则空仓。
* 仓位：`名义 = 权益 × 5% ÷ (2 × ATR14 / 价格)`，再受 20% 权重与总敞口限制。
* 入场：信号生效后的下一个执行周期，按最新公共价（现货最新价 / 永续标记价）成交。
* 离场：收盘出现反向或归零信号；或价格触及 **入场价 ∓ 2×ATR** 止损。止损后保持空仓，直到信号方向改变。
* 回测：第 t 根收盘信号 → 第 t+1 根**开盘**成交；止损按盘中高低价检查；权益按收盘价计价（单元测试验证无前视）。

## 实时行情（官方公共 WebSocket，无需 Key）

| 交易所 | 连接 | 频道 |
|---|---|---|
| OKX | `wss://ws.okx.com/ws/v5/public`（443；可用 `QTW_OKX_WS_HOST` 指定官方域名） | `tickers`（现货）、`mark-price`（永续） |
| OKX | `wss://ws.okx.com/ws/v5/business` | `candle4H`（现货 + 永续成交价）、`mark-price-candle4H`（仅永续标记价 K 线，只展示、不参与信号与回测） |
| Gate | `wss://api.gateio.ws/ws/v4/` | `spot.tickers`、`spot.candlesticks` |
| Gate | `wss://fx-ws.gateio.ws/v4/ws/usdt` | `futures.tickers`（mark_price）、`futures.candlesticks` |

* 两个交易所都订阅整个标的池；断线指数退避自动重连；任何价格 20 秒没有 WS 更新就改用官方 REST 拉取（`*_public_rest`）。 REST 填隙**优先当前纸面行情源**（`settings.venue`），同批有限并发，僵尸踢掉后纸面标记价不必排在另一所串行 REST 后面。监控别名 `GET /api/paper/book` 与 `GET /api/paper/snapshot` 与 `/api/paper` 同载荷；`GET /api/market/status` ≡ `/api/stream/status`；`GET /api/config` ≡ `/api/settings`（无密钥）。 纸面快照另附 `book_capital`（= `realized` 账面资本）与 `realized_pnl`（= 账面资本 − 起始资金）。 FastAPI 启停改用 lifespan（替代已弃用的 `on_event`），关闭时会停止 worker / 行情 supervisor，并 **join** mark-persist（含盘中止损轮询）且做一次最终标记价落盘，避免清空纸面账本单例时仍有线程在写。`/api/health` 另暴露 `persist_running`、`stream.ws_conn_max_age_sec`、`stream.early_stall_fill_count` / `last_early_stall_fill_*`。 asyncio 循环真卡死时，watchdog 在**后台线程**走官方 REST 填隙（不依赖已冻结 loop 上的 `run_coroutine_threadsafe`，也不阻塞 watchdog 自己每 2 秒的扫描），带合并与约 15 秒冷却，纸面标记价可在踢僵尸之前恢复。WebSocket / REST 会使用已设置的 `QTW_PROXY` 或 `HTTPS_PROXY`；未设置时关闭代理自动探测并只用 IPv4，避免空探测卡住重连。
* **有纸面持仓时不能切换行情源（OKX ↔ Gate）**：入场价 / 止损 / 标记价必须来自同一交易所公共行情；请先紧急停止平仓或重置账本后再切换。加载账本时会把旧持仓缺失的 `venue` 从开仓成交记录回填。
* 心跳：OKX 文本 `pong`、Gate JSON（`channel` 以 `.pong` 结尾，例如 `spot.pong` / `futures.pong`）都算连接活跃并刷新 `last_msg`，不交给行情处理函数。recv 超时会先再发一次应用层 ping 并多等一轮，避免短暂静默就重连。发出订阅 / ping 也有超时，半开连接导致 send 挂起时会主动重连。 已收盘 K 线写库走线程池，避免 SQLite/WAL 卡住事件循环；`status` 把「已连接但 last_msg 过旧」标为 `stale`（无响应）；supervisor 对僵尸套接字优先 `transport.abort()` 硬中断（并行踢掉、短超时 close 兜底），避免 close 握手挂起导致重连卡住；连接成功即写入 `last_msg`，空 `last_msg` 用 `connected_at` 计龄；踢掉后立刻官方 REST 填一次过期报价，不等 10 秒轮询。 supervisor 读配置经线程池，避免 `S.load()`/SQLite 锁卡住事件循环。REST 填隙走独立 IO 线程池 + 短超时报价，并在填隙期间刷新心跳；`rest_fill_inflight` 时 watchdog 不把心跳迟滞当成 loop stall（仍踢超过 ZOMBIE+宽限的真僵尸），避免填隙误杀重连中的套接字。recv/pong 也刷新 loop heartbeat；真 stall 用更短 `STALL_ZOMBIE_SEC` 踢套接字并在后台线程提前 REST 填隙（`EARLY_FILL_COOLDOWN_SEC` 冷却，避免 watchdog 被 32 路 HTTP 堵住）；`rest_fill_inflight` 卡住超过 `FILLING_STALL_SEC` 会取消护盾。握手在未配置代理时显式 `proxy=None` + IPv4；已配置则走该代理。另有侧线程 watchdog：当 asyncio 心跳过旧或僵尸套接字超过 ZOMBIE+宽限仍未被踢掉时，先 `shutdown` 底层 TCP 套接字（线程安全），再经 `call_soon_threadsafe` 在行情循环上 `transport.abort()`，由 `connection_lost` 关闭 `recv_messages`；不要在 watchdog 线程直接调用 `set_recv_exc` / `recv_messages.close`，否则会与 `SSLProtocol._do_read` 竞态并触发 `Fatal error on SSL protocol`（2026-11-10 07:11 CST+8 踢除后紧接着 07:12 出现 98 秒 loop stall）。abort 仍失败时再 threadsafe 调度 `close()`，同时调度 REST 填隙。`start()` 在行情线程已存活时也会补拉 watchdog。纸面 `mark` 报价回调经单线程队列旁路，不在 asyncio 线程同步拿 `PaperBook` 锁，避免写库拖死 recv/ping/僵尸踢除。`/api/stream/status` 与 `/api/health` 暴露 `watchdog_running` / `loop_heartbeat_age_sec`。顶部行情 pill 只按当前行情源（OKX / Gate）的连接判断「无响应」，不会被另一所的 stale 误伤。WebSocket 握手除库自带 `open_timeout` 外再包一层超时，避免 DNS / 半开 TCP 让单条连接的状态一直停在 `connecting`。
* `stream.mode` 与 `quotes_ws_fresh` / `quotes_rest_fresh` 按当前行情源（`settings.venue`）统计：OKX 标记价全部来自 REST 时，不会因为 Gate 的 WebSocket 仍在线而显示 `mode=ws`。顶部行情 pill 与该口径一致（只按当前所判断无响应 / 实时 / 恢复中 / REST 兜底）。`mode` 仍带迟滞：`ws`（当前所有新鲜 WS 报价）→ `recovering`（该所插座仍在 / 刚重连、REST 短暂填隙）→ `rest`（该所 WS 路径真正不可用、仅 REST）→ `down`。重连风暴时不会立刻误报「REST 兜底」。
* 收盘确认的 K 线（`confirm=1` / `w=true`）写入 SQLite `candles` 表（`data_source=okx_public_ws / gate_public_ws`）；未收盘 K 线只用于图表最后一根的实时跳动。OKX 另订阅永续 `mark-price-candle*`（`market=perp_mark`，`data_source=okx_mark_price_ws`），与成交价永续 K 线分开存放，**不参与信号、止损或回测**，仅在信号详情与实时推送里展示最新一根。
* 纸面持仓按同一交易所、同一市场的实时价格计价（现货多 → 现货最新价，永续空 → 永续标记价），每 15 秒落库；落库后对 SQLite WAL 做 `PASSIVE` checkpoint（不阻塞并发读），约每 5 分钟再尝试 `TRUNCATE` 真正缩小 `-wal` 文件（此前仅 PASSIVE 时曾观察到数 MB 的空 WAL）。约每 10 分钟裁剪 K 线缓存（每序列保留最近 1200 根）与账本快照（保留最近约 7 天），避免 24/7 无限膨胀。`mark()` 与落库共用锁，避免 WS 计价与 `save` 竞态。
* 页面通过 **SSE `/api/stream`** 每 1.5 秒收到更新：顶部状态（实时 / 部分重连 / 恢复中 / REST 兜底）、右栏价格与盈亏、总览权益、信号列表价格、K 线最后一根。
* 冒烟：`GET /api/health` 返回 `ok`、纸面/实盘 `mode`、`venue`、`live_enabled` / `live_gate_open`、`stream.mode`（含 recovering）/ `stream.running`、`quotes_ws_fresh`、`watchdog_running` / `loop_heartbeat_age_sec` / `rest_fill_inflight` / `stall_suspect_count` / `host_freeze_count` / `last_host_freeze_gap_sec`（看门狗线程自身 >15s 未运行＝主机/进程被冻结，如虚拟机暂停；随后的 stall 恢复是冻结后恢复，并非行情代码故障；若自动交易开启，恢复后会立刻补跑一轮信号与止损检查，不等下一个周期） / `last_zombie_kick_age_sec` / `last_zombie_max_age_sec`、`worker.running`、`persist_running`、精简 `paper`（equity / positions / starting_equity）、`btc_perp`（标记价 / age / source）、`time` / `time_sh`；不含密钥或完整设置。`ensure_up.sh` 与 10 分钟打磨例程用它做保活探测；`ensure_up.sh` 还要求 `live_enabled` 与 `live_gate_open` 均为 false 才算 healthy。
* 监控只读别名（复用现有数据，不另造行情或账本计算）：
  * `GET /api/paper` — 纸面账本快照（权益、敞口、持仓、近期成交、账本）
  * `GET /api/positions` — 当前持仓与权益 / 敞口
  * `GET /api/quotes` — 当前行情源的实时报价（`stream.snapshot`，含扁平 `quotes` 列表）
  * `GET /api/risk` — 风控规则与当前单币权重 / 总敞口是否越界
  * `GET /api/worker/status` — 自动交易线程状态（亦接受 `POST /api/worker/status`；避免误打 GET 撞上 `POST /api/worker/{action}` 返回 405）
* 后台 `worker.status` 含 `last_run` / `last_run_la` / `last_run_sh`（上海时间 CST+8）。尚未排出下次执行时间（首轮进行中，或上一轮 deadline 已过、正在跑周期）时，`next_run_in_sec` 为 `null`，不再误报「0 秒后」。

## 自动交易与紧急停止

* 后台线程**随服务 7×24 运行**（默认开启，每 60 秒一次）：读真实行情 → 算信号 → 查止损 → 纸面调仓 → 写 SQLite 并导出 CSV。
* **多空都走 USDT 永续**（`strategy.exec_market = perp`，默认；`split` = 旧版多现货 / 空永续），逐仓 10–100 倍（见下面「永续杠杆」）；纸面按交易所官方已结算资金费率记资金费。
* **永续杠杆**（2026-12-12 按你的要求：最低 10 倍、最高 100 倍；`qtw/leverage.py`，「策略设置 → 风险」可改，`leverage_max = 1` 回到 1 倍规则）：
  * 每笔杠杆 L = clip(⌊1 / (2 × 止损距离% + 0.5%)⌋, 10, min(100, 该合约交易所上限))：止损越近杠杆越高，逐仓强平线至少在止损 2 倍远处；
    止损太宽、10 倍的强平线都放不下时（止损距离 > 7.6%）把止损收紧到强平距离的 1/1.25。
  * 仓位仍按单笔风险定：名义 = 权益 × 5% ÷ 止损距离（亏到止损最多亏 5%，与杠杆倍数无关）；单币保证金 ≤ 20%、保证金合计 ≤ 1 倍权益、
    全部持仓按当前止损算的风险合计 ≤ 20%（`max_total_risk`）。开杠杆时调仓只减不加、不做浮盈加仓（加仓会把强平价拉近）。
  * 逐仓：价格越过强平价按破产价结算（整笔保证金亏光），回测、纸面、风控测试都这样算；实盘开仓前在交易所把该合约设成这笔的杠杆（逐仓）。
  * **实测（1 万 USDT 不复利，OKX 1 分钟逐分钟回放，基线 = 只用原止损；对照 = 同一策略按 1 倍规则；三个机器人都按每笔 5%，短线后来改成 0.5%，见下面「短线 / 长线」）**：

    | 机器人 | 1 倍规则 收益 / 回撤 / 夏普 | 10–100 倍 收益 / 回撤 / 夏普 | 平均杠杆 | 强平 |
    |---|---|---|---|---|
    | 主策略 4h，300 天 | +58.7% / −13.8% / 2.12 | **+389.5% / −36.1% / 2.70**（前半 +129%、后半 +261%） | 16.7 倍 | 0 |
    | 1 小时策略，300 天 | +4.4% / −35.0% / 0.16 | **−29.6% / 回撤超过本金（会爆仓）** | 29.3 倍 | 0 |
    | 主动量 5m，30 天 | −1.6% / −5.3% | **−50.7% / −81.8%** | 34.3 倍 | 0 |

    按 4h K 线的复利回测（300 天）：主策略 +169% / −21% → +214% / −50%；1 小时策略 +20% / −34% → −78% / −89%。
    结论：杠杆把每笔仓位放大到 1 倍规则的约 4–15 倍。主策略这 300 天胜率不高但赚的单很大，放大后收益更高、回撤也大约是原来的 2.5 倍；
    1 小时和主动量策略本身就不怎么赚，放大后亏损按倍数放大，1 小时策略在不复利回放里中途就会亏光本金。止损都在强平之前，回放里没有一笔被强平，
    但这只说明 1 分钟 K 线上没有出现一次跳过止损和强平线的行情，不代表实盘不会。
* **短线 / 长线**（2026-12-12）：机器人分两组，每组一套「杠杆上下限 + 每笔最多亏 + 全部持仓最多亏」，在「策略设置 → 常用设置」改。
  * 长线 = 主策略 4h（顶层 `risk.*`）：10–100 倍、每笔 5%、合计 20%。
  * 短线 = 1 小时策略、主动量 5m（`short_risk.*`；机器人 `horizon` 字段可改归属，没写时 4h / 1d 算长线、其余算短线）：**10–100 倍、每笔 0.5%、合计 20%**。
  * 为什么短线每笔只有 0.5%：短线止损近，自动选出的杠杆更高（平均约 30 倍），同样的每笔风险下仓位是 1 倍规则的 4–20 倍，而这两个短线策略本身不怎么赚钱。
    1 分钟回放（1 万 USDT 不复利；1 小时策略 300 天、主动量 30 天）里，10–100 倍下每笔风险 × 合计上限的网格：

    | 每笔 / 合计 | 1 小时策略 收益 / 回撤 | 主动量 收益 / 回撤 |
    |---|---|---|
    | 1 倍规则（对照） | +4.5% / −35.0% | −1.6% / −5.3% |
    | 5% / 20% | −29.5% / 会爆仓 | −50.7% / −81.8% |
    | 5% / 5% | +48.1% / −84.8% | −31.5% / −61.2% |
    | 2% / 20% | +9.2% / 会爆仓 | −15.6% / −33.9% |
    | 1% / 20% | +12.4% / −80.8% | −7.8% / −18.0% |
    | **0.5% / 20%（默认）** | **+18.9% / −54.5%**（前半 −34.8%、后半 +53.7%） | **−3.9% / −9.3%** |

    每笔 2% 及以上（合计 10–20%）1 小时策略都会中途亏光；5% / 5% 那一格收益高是路径巧合（回撤 −85%，相邻格子都很差），不采用。
    0.5% 是测过的组合里唯一两个策略都不爆仓、主动量亏得最少的；但 1 小时策略回撤仍比 1 倍规则大（−54.5% 对 −35.0%），前半段亏 35%，
    短线策略本身没有验证过能赚钱，所以仍然默认关闭、只做模拟。
* **实时止损**：WS 推送价一越过某持仓的止损 / 止盈线就立刻离场（`qtw-tick-stops` 线程），15 秒轮询兜底；K 线收盘后 5 秒内跑新信号。
* **附加机器人**（`bots`，默认都关闭）：独立纸面资金（`data/bot_<id>.sqlite`）、只做纸面、永不发实盘单，在「自动交易」或「策略设置」页开关。
  * `fast`：1h 双均线，回测明显弱于 4h（见 docs/STRATEGY_FORMULAS.md 2026-12-05）。
  * `flow`：**多周期合约主动买卖量**（`qtw/flow.py`）。1m / 5m / 10m / 15m / 30m / 1h / 4h / 1d 的 USDT 永续主动买 / 卖量不平衡 → 各自 z 分数 → 加权综合分，5m 收盘决策，带滞回的多空信号 + ATR 止损。数据：OKX rubik `taker-volume-contract` / Gate `contract_stats`（5m–1d），10m 由 5m 合成，1m 由永续逐笔成交推送实时汇总（无历史，服务启动约半小时后可用）。最近 30 天 Gate 官方数据回测 12 组参数**全部亏损**（默认参数 −1.3%，见 docs 2026-12-05 主动量一节），只做纸面观察。
* **自动调参**（`qtw/tune.py`，`autotune`，每个机器人单独开关，默认关闭，在「策略设置」页打开）：行情在变，参数不一直固定。
  每 `every_hours`（默认 24）小时在当前参数附近试一小组候选（均线 / ATR 止损距离；主动量为开仓线 / 周期一致度 / 平滑，共 18 组），
  每组用官方历史行情回测，前 70% 时间段按「收益 − 0.5 × 最大回撤」挑最好的一组，**只有它在后 30%（挑选时没看过）也赚钱、并且比当前参数至少好 0.5 个百分点才换**，否则保持不变。
  风控上限（每笔风险、单币上限、总仓位、杠杆上下限）永远不参与调整；实盘开启时主策略只给建议，不自动换。每次结果写在 `data/tune_<bot>.json`，页面上叹号里能看到全部候选的训练 / 检验成绩。
  在本地数据上试跑：主策略 18 组里训练段最好的是 SMA50/200 + 3×ATR，但检验段 +28.4% 不如当前参数的 +37.1%，所以没换——这正是检验段要拦住的情况。
* **极端行情风控**（`qtw/ratr.py`、`qtw/shield.py`，按《高敏合约动态杠杆、实时 ATR 毫米级止损止盈与极端行情风控方案》落地，在「策略设置 → 极端行情风控」逐个机器人开关）：
  * **实时 ATR（R-ATR）**：1m / 5m / 15m / 1h / 1d 每个周期 `max(EWMA_α(TR), 0.65 × TR_live)`，1m / 5m α = 1/7、其余 1/14，TR_live 用正在走的那根 K 线（WS 推送或官方 REST）。
    ρ_micro = R-ATR₁ₘ ÷ (R-ATR₁₅ₘ / √15)，ρ_macro = R-ATR₁ₕ ÷ (R-ATR₁d / √24)。快照缓存 15 秒；方案要求 100 ms 刷新，这里随交易所推送（秒级）。
  * **四级熔断**（`strategy.breakers`，**默认打开**）：只拦开新仓、反手的开仓腿和调仓加仓，**从不拦平仓和止损**。
    L1 永续买一卖一价差 > 1 小时中位数 4 倍且 > 0.05%（OKX 永续 tickers 推送）；
    L2 插针：10 秒内波动 > 1.5%（BTC/ETH）/ 3%（其他）、ρ_micro > 2.8、或 1m 实时振幅 > 3 × R-ATR₁₅ₘ，120 秒后解除（振幅没回落到 1.2 × R-ATR₁₅ₘ 以内就继续）；
    L3 30 分钟内 3 笔亏损止损、或同一币来回两次亏损止损 → 停 30 分钟；当天（UTC）净值回撤 > 2.5% → 停到 UTC 00:00（北京时间 8 点）。只看本地账本，重启后结论不变；停机跨天时前几天的亏损不算进今天；
    L4 推送延迟中位数 > 1 秒（方案是 500 ms，云端经代理正常就有 100–300 ms）、永续报价 12 秒没更新、或 |最新价 − 标记价| > 0.5%（BTC/ETH）/ 1%（其他），恢复 30 秒后解除。
  * **动态仓位**（`strategy.dyn_size`，默认关闭）：M_align（日线 20 EMA 与小时线 24 EMA 都同向 ×1.2、都反向 ×0.5、其他 ×0.9）× M_vol（ρ_macro ≤ 1.5 ×1、≤ 2.5 ×0.65、更高 ×0.35）× M_dd（当天回撤 ≤ 1% ×1、≤ 2.5% ×0.5、更高 ×0）× M_flip（反手 ×0.7）。
    乘在单笔风险上（仍封顶 5%）；系数 < 1 时单币上限也同比缩小，> 1 时**单币 20%、总仓位上限不变**。
  * **四阶梯移动止损**（`strategy.trailing`，默认关闭）：R = 开仓时的止损距离，峰值来自推送价。浮盈 ≥ 0.7R 移到保本 + 双边手续费 + 2bp；1.2R 起 峰值 − 1.1 × R-ATR₅ₘ；2.5R 起（或 L2 插针时已有 0.7R 浮盈）峰值 − 0.85 × R-ATR₁ₘ。止损只朝有利方向移动，状态存 `data/trail_<bot>.json`。
    时间止损（180 秒没到 +0.4R 就平）只在「实时 1m/5m ATR 止损」模式下生效。先用现有止损线判断、再取网络数据更新，取数慢不会拖慢止损。
  * **毫米级止损**（`strategy.stop_mode = micro`，默认 `bar`）：d = clip(k × (0.6 × R-ATR₅ₘ + 0.4 × √5 × R-ATR₁ₘ), max(5 × 价差, 2 × 双边费率 × 价格, 1.4 × R-ATR₁ₘ), 1.6 × R-ATR₁₅ₘ)，顺势 k = 1.15、反手 0.9。方案里四组 BTC 算例全部复现（测试 `tests/test_shield.py`）。止损很近，只适合短周期机器人。
  * **盘口防滑点**（随熔断开关）：订阅 OKX 永续 `books5`（前 5 档，100 ms）。开仓前按盘口模拟成交，开仓名义 ≤ 滑点帽（0.05% / 0.10%）内能吃到的量、≤ 平仓侧前 5 档挂单的 15%；
    反手的开仓腿预估滑点 ≥ 0.06% 时这次不开（旧仓已平，下次检查再试）；前 5 档挂单跌到 1 小时均值 30% 以下触发 L1。
    每笔成交记录滑点（实盘 = 查到的成交均价 vs 参考价，纸面 = 按盘口模拟的预估），最近 10 笔平均超过 0.06%（BTC/ETH）/ 0.15% 时该币单币上限 × 0.7（`data/slippage.json`）。
  * **实盘分波平仓 / 交易所兜底止损**（`live.ioc_close`、`live.native_stops`，默认关闭，**只有离线测试，没在交易所真实下过单**）：
    平仓先用三波限价 IOC（0.12% → 0.25% → 0.50%，间隔 0.5 秒，OKX 查 `accFillSz`、Gate 看返回的 `left`），剩余市价只减仓；
    开仓后挂两张标记价触发的只减仓条件单（1.25 × 止损距离处限价偏 0.25%、1.8 × 处市价；OKX `order-algo`、Gate `price_orders`），全平前自动撤销，调仓不撤（`data/native_stops.json`）。
  * **实盘限价开仓**（`live.ioc_open`，默认关闭）：实盘开新仓用限价 IOC（OKX `ordType=ioc` + `px`，Gate `tif=ioc` + 价格），价格帽 BTC/ETH 0.05%、其他 0.10%，按最小价位往保守方向取整；成交不了就不开。平仓 / 止损仍用市价，保证能出场。
  * **风控测试 / 实验室**（`qtw/lab.py`、`qtw/minutes.py`，页面 `#/lab`，命令行 `python -m qtw.lab main 300`）：
    用原回测跑出交易清单（关闭调仓），每笔按开仓时占权益比例换算到固定本金，在 OKX 永续 1 分钟官方 K 线（`history-candles`，存 `data/minutes/`）上逐分钟重放，
    对比 7 个方案（基线 / 熔断 / 移动止损 / 毫米级止损 / 两者一起 / 动态仓位 / 全部）。实时 ATR 与实盘同一公式（测试逐位比对），只用当时已知的数据。
    严格结论：总收益至少高本金的 0.5%，且前后两半、每边多扣 0.03% 滑点后都不差于基线才算「有帮助」；收益差 < 0.5%、回撤差 < 1 个百分点算「差别不大」。附一致性检查（1m 基线 vs 原回测）。
    主动量策略只能测最近 30 天（交易所只提供约 34 天的 5 分钟主动买卖量）。
    **2026-12-11 实测（当时还是 1 倍规则）**（8 个币，1 万 USDT 不复利；基线与原回测逐笔相关系数 主 0.99999 / 1 小时 0.99999 / 主动量 0.98）：

    | 机器人 | 基线收益 / 回撤 | 移动止损 | 毫米级止损 | 动态仓位 | 熔断 |
    |---|---|---|---|---|---|
    | 主策略 4h，300 天 59 笔 | +59.3% / −13.8% | +4.0% / −6.1% | +2.2% / −3.7% | +56.1% / −13.0% | 与基线相同 |
    | 1 小时策略，300 天 385 笔 | +5.2% / −35.0% | −4.7% / −11.4% | −9.6% | +4.5% / −31.4% | 与基线相同 |
    | 主动量 5m，30 天 103 笔 | −1.5% / −5.3% | −0.2% / −2.3%（不稳定） | −1.6% / −4.0%（降回撤） | −1.8% | −1.4%（差别不大） |

    结论：对 4h / 1h 趋势策略，移动止损和毫米级止损会把趋势单的大部分利润提前截掉（回撤小了但收益差很多），所以默认保持关闭；
    动态仓位略降回撤也略降收益；熔断在策略周期开仓的那一分钟几乎碰不到插针，回放里没有影响。只有主动量（短线）里毫米级止损算「降回撤」。
  * **没有做的**：方案的 8 倍 / 4 倍杠杆公式（改用你指定的 10–100 倍，见「永续杠杆」；页面只把方案算出的杠杆当参考展示）；
    Post-Only 挂单止盈、L4 恢复前的 REST 仓位对账；C_5m / ADS / WRD 等订单流指标（方案引用的前文定义不在本仓库）；100 ms 刷新。
    L1 / L4 熔断、盘口防滑点没有历史数据，风控测试无法回放，只能实盘观察。
* **紧急停止（Kill Switch）**：立即停止线程、关闭实盘开关并切回纸面、按最新公共价平掉全部纸面持仓（拿不到报价时用最后一次标记价，并在成交里注明）。紧急停止**不会**向交易所发单。

## 实盘闸门（全部满足才会真正发单）

1. 页面选择“实盘”模式并打开实盘开关；
2. 输入确认语：`我已了解实盘交易可能亏损全部资金`；
3. 启动进程时设置环境变量 `QTW_ALLOW_LIVE_ORDERS=1`；
4. 当前交易所的 API 密钥完整（OKX 三项 / Gate 两项）；
5. 未设置 `QTW_FORBID_LIVE=1`（测试与冒烟时强制禁止）。

任一不满足，调仓只在纸面执行，并在“成交 → 订单路由日志”中记录 `blocked` 与原因。
实盘代码隔离在 `qtw/live/`：OKX v5 签名（HMAC-SHA256 + base64，`x-simulated-trading: 1` 为模拟盘），Gate APIv4 签名（HMAC-SHA512），永续开仓前先把该合约设成这笔选好的逐仓杠杆（OKX `set-leverage` mgnMode=isolated，Gate `positions/{contract}/leverage`）。

## 密钥存储

* 密文：`data/secrets.enc`（Fernet：AES-128-CBC + HMAC-SHA256），文件权限 600。
* 主密钥二选一：
  * 默认：本地密钥文件 `data/vault.key`（首次自动生成，权限 600）；
  * 或：启动时设置 `QTW_MASTER_PASSPHRASE`，用 scrypt + `data/vault.salt` 派生，主密钥不落盘。
* `data/`、`*.enc`、`*.key`、`.env` 已在 `.gitignore`；密钥不写入 CSV / 日志（日志有脱敏过滤），前端只拿到 `abcd••••••wxyz` 形式的掩码，Secret / Passphrase 永不回显。
* 建议在交易所创建 API 时**不开提现权限**，并绑定 IP 白名单。

## SQLite 数据库

`data/qtw.sqlite`（标准库 sqlite3，WAL 模式，`data/` 已在 .gitignore）。表：

| 表 | 内容 |
|---|---|
| `candles` | 真实公共 K 线缓存（venue / market / symbol / interval / open_time / OHLCV / data_source / source_host / fetched_at） |
| `paper_state` `paper_positions` `paper_blocks` | 纸面账本状态、持仓（含标记价来源）、止损锁 |
| `paper_fills` `paper_ledger` `orders` | 纸面成交（含价格来源与时间）、权益快照、订单路由日志 |
| `backtest_runs` `backtest_equity` `backtest_trades` | 每次回测的参数、指标、数据来源、权益曲线、逐笔交易 |
| `settings` `meta` | 非敏感设置、迁移标记 |

**API 密钥永远不进数据库**（只在加密的 `data/secrets.enc`）。首次启动时，旧版 `data/paper/*.csv` 账本会自动导入 SQLite，原目录改名为 `data/paper.migrated-to-sqlite` 作为备份。

## 输出 CSV（`output/`）

| 文件 | 内容 |
|---|---|
| `signals.csv` | 每币信号、建议市场、参考价、均线、ATR、截至时间、建议仓位、止损、入场 / 离场时机 |
| `paper_trades.csv` | 开平配对的成交记录：进场 / 出场价与时间、单号、手续费、盈亏（未平仓为未实现，无官方价则留空）、原因 |
| `paper_positions.csv` | 当前纸面持仓 |
| `paper_fills.csv` | 纸面成交明细（价格来源、手续费、已实现盈亏、原因） |
| `paper_ledger.csv` | 每个周期的权益 / 现金 / 敞口快照 |
| `paper_orders.csv` | 订单路由日志（纸面 / 实盘被拦截原因） |
| `backtest/backtest_summary.csv` | 回测指标 |
| `backtest/backtest_equity.csv` | 回测权益、回撤、敞口序列 |
| `backtest/backtest_trades.csv` | 回测逐笔交易（入场 / 离场时间与价格、原因） |

CSV 均带 `venue` / `data_source` / `fetched_at` 等来源字段。纸面账本本体在 SQLite 中，**重启不丢失**。

## 你的模拟盘 / 实盘成交对账

把你那边的成交按 `docs/templates/my_fills_template.csv` 的表头导出成 CSV（`venue, mode, symbol, market, side, action, fill_time, fill_price, qty, fee_usdt, order_id, reason`；`side` 填 long / short，`action` 填 open / close，`fill_time` 用带时区的 ISO 时间），然后运行：

```bash
.venv/bin/python -m qtw.reconcile --fills 我的成交.csv --venue okx
```

它会用同一交易所的官方 K 线跑一次当前默认策略的回测，按 symbol + 方向 + 入场时间（±1 根 K 线）逐笔配对，在 `output/` 写出 `reconcile_trades.csv`（逐笔入场 / 离场滑点 bps、入场延迟分钟、价格收益对比）、`reconcile_summary.csv`（汇总）和 `reconcile_missed.csv`（回测有、你那边没成交的信号）。滑点为正表示比回测更差。只读，不下单，不读取密钥。

## 已知局限

* 回测未计资金费率、滑点与强平；历史表现不代表未来。资金费率实测（Gate 官方近 180 天资金费率历史，默认参数）：空单净收到约 +3.6 USDT，约为同期空单盈亏的 2%，方向对空头有利，所以不计入是偏保守的；滑点可用费率参数做压力测试（如现货 20 / 永续 15.1 bps/边）。
* OKX `history-candles` 每次 100 根，首次长回测需要数秒到数十秒（已做 2 分钟缓存与 4 并发）。
* 实盘模式按纸面账本的调仓意图发单，**没有与交易所实际持仓 / 成交对账**，也不处理部分成交；实盘前请先在 OKX 模拟盘或 Gate 合约测试网验证。Gate 现货没有测试网。
* 仅监听 127.0.0.1，没有登录鉴权；不要暴露到公网。
* OKX WebSocket 默认只连官方 443 地址 `ws.okx.com`（`openapi.okx.com` / `www.okx.com` 用于 REST）。国内网络若被重置或 DNS 失败，请按上文「网络 / 代理」配置 `HTTPS_PROXY` 或 `QTW_PROXY`；也可设 `QTW_DISABLE_OKX_WS=1` 仅用 REST / Gate。
* 持仓 ATR 止损除了后台周期检查外，还会在标记价持久化线程里约每 15 秒用最新公共价轮询一次，缩短止损延迟。
* 信号确认（`confirm_bars`，默认 2）：原始 SMA 方向需连续 N 根已收盘 K 线一致才算有效，否则视为空仓。2026-11-10 在 OKX 与 Gate 官方 4h 历史上做 3 段滚动样本外验证，6 个样本外窗口均优于 1（研究脚本输出不入库）。
* 趋势过滤（`trend_ma`，默认 100，0=关闭）：**只作用于新开仓**，做多需上一根收盘价 > 该市场（现货）SMA100，做空需上一根收盘价 < 该市场（永续）SMA100；不会因此平掉已有持仓，离场仍只看信号反转 / 归零与 ATR 止损。2026-11-10 在 OKX 与 Gate 官方 4h 历史上切 6 段不重叠窗口：只用前 3 段从 {关闭, 100, 200, 300} 中选出 100，后 3 段（未参与选择）在两家交易所、单边 4 / 14 bps 成本下累计收益均高于不过滤（OKX 4bps +12.0% vs +10.4%，14bps +8.9% vs +6.8%）；整段 OKX +34.1% vs +24.7%，Sharpe 1.59 vs 1.27，最大回撤 −17.1% vs −19.0%。注意第 3 段更差（−7.2% vs −4.6%），并非每段都胜出。
* 空头熔断（`short_breaker_bars`，默认 60，0=关闭）：用同一套规则跑一本「只做空」的影子账本，若最近 60 根 4h K 线内已平仓的影子空单合计亏损，则暂停新开空单（只用当根之前已平仓的数据，无前视；不平已有仓）。2026-11-10 在 OKX / Gate 官方 4h 历史上切 6 段与 12 段不重叠窗口：前半段从 {60,120,240} 中选出 60，后半段（未参与选择）在两家交易所、单边 4 / 14 bps 下均明显优于不熔断（6 段 OKX 4bps 后 3 段 +34.1% vs +17.2%）。整段 OKX（含 SMA100 趋势过滤）+33.4% vs +22.8%，Sharpe 1.49 vs 1.06，最大回撤 −11.8% vs −17.1%，盈亏比 1.47 vs 1.15。注意：样本期大部分时间空头处于熔断（约 70%），收益主要来自少做逆势空单；历史只覆盖一次明显的多空切换。
* 界面自适应：侧栏与平板同在一个网格里随窗口 / 缩放一起伸缩；≤1180px 右栏变成抽屉（顶部按钮打开），≤760px 底部胶囊导航。
* 若某交易所在你所在地区被限制（HTTP 403 / 451，或 WebSocket 被重置 / DNS 失败），客户端会尝试其他**仍在服务**的官方域名（OKX REST：`openapi.okx.com` 与 `www.okx.com`；Gate：`api.gate.io`），并可用代理。仍失败就报错并在页面提示——**绝不伪造行情**。

## 目录

```
qtw/market/   OKX / Gate 公共 REST 行情、SQLite K 线缓存
qtw/stream.py 官方公共 WebSocket 实时行情 + REST 兜底
qtw/db.py     SQLite 模式与连接
qtw/strategy.py  dual_ma 指标与信号
qtw/risk.py      仓位与风控
qtw/backtest.py  组合回测
qtw/paper.py     持久化纸面账本（SQLite）
qtw/engine.py    信号 → 进出场 → 执行路由、紧急停止
qtw/worker.py    后台自动交易线程
qtw/vault.py     密钥加密存储
qtw/live/        实盘签名与下单（闸门保护）
qtw/app.py       FastAPI 接口
qtw/flow.py      多周期主动买卖量：官方数据、1m 逐笔汇总、信号、回测
static/          单页前端（index.html + app.css + js/ 各页面，原生 JS + lightweight-charts）
tests/           单元测试
```

旧版命令行纸面系统仍在 `/workspace/quant-trading-system/`（Binance 行情，v1）。
