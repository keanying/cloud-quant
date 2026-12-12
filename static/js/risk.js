/* 策略设置：常用设置（每笔风险、单币上限、起始资金、交易哪些币）直接显示；策略参数、手续费等收在「高级设置」；
 * 每个机器人一张卡（开关 + 折叠参数）。改动先暂存，底部保存条一次 PUT /api/settings。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, pct, S } = Q;
  let cfg = null, dirty = {}, syms = null, tunes = {}, poll = null;
  const opened = new Set(); // 记住哪些折叠区是展开的，重绘后保持

  const get = (o, path) => path.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
  const setp = (o, path, v) => { const ks = path.split("."); let x = o; ks.slice(0, -1).forEach((k) => { x[k] = x[k] && typeof x[k] === "object" ? x[k] : {}; x = x[k]; }); x[ks[ks.length - 1]] = v; };

  // [路径, 标签, 类型, 选项 / 单位, 说明, 百分比显示]
  const RISK = [
    ["risk.max_weight_per_name", "每个币最多买 %", "number", "", "单个币的仓位最多占总资金的百分之几（不超过 20%；开杠杆时按保证金算）", 1],
    ["risk.starting_equity_usdt", "起始资金 USDT", "number", "", "模拟账户的本金，重置账户时生效"],
  ];
  // 长线（顶层 risk.*，主策略）/ 短线（short_risk.*，1 小时、主动量等短周期机器人）各一组
  const HZ = (p) => [
    [`${p}.max_risk_per_trade`, "每笔最多亏 %", "number", "", "碰到止损时，这一笔最多亏总资金的百分之几（不超过 5%）。杠杆再高，亏到止损也只亏这么多", 1],
    [`${p}.leverage_min`, "最低杠杆（倍）", "number", "", "永续逐仓杠杆下限。每笔按止损距离在上下限之间自动选：止损越近杠杆越高，强平线至少在止损 2 倍远处"],
    [`${p}.leverage_max`, "最高杠杆（倍）", "number", "", "上限（不超过该合约交易所允许的最大杠杆）；设成 1 = 不开杠杆，回到 1 倍规则"],
    [`${p}.max_total_risk`, "全部持仓最多亏 %", "number", "", "开杠杆时：所有持仓同时打到止损，合计最多亏总资金的百分之几（5%–40%）", 1],
  ];
  const GROSS = [["risk.max_gross_exposure", "总仓位上限（倍）", "number", "", "所有仓位加起来 ÷ 总资金，不超过 1 倍；开杠杆时按保证金算（保证金合计 ÷ 总资金）"]];
  const STRAT = [
    ["strategy.interval", "K 线周期", "select", [["15m", "15m"], ["1h", "1h"], ["4h", "4h"], ["1d", "1d"]], "默认 4h，长期回测验证过"],
    ["strategy.exec_market", "下单方式", "select", [["perp", "多空都用永续合约"], ["split", "做多买现货 / 做空用永续"]], "默认多空都用永续合约（逐仓杠杆见上面的风险设置）"],
    ["strategy.fast_ma", "快均线", "number", "", "几根 K 线的平均价，默认 50"], ["strategy.slow_ma", "慢均线", "number", "", "快线上穿慢线做多、下穿做空，默认 150"],
    ["strategy.atr_stop_mult", "止损距离", "number", "", "几倍平均波动（ATR）：止损价 = 开仓价 ± 倍数 × ATR"],
    ["strategy.confirm_bars", "确认根数", "number", "", "交叉后连续几根同向才算信号"],
    ["strategy.trend_ma", "趋势线", "number", "", "只在价格高于它时做多、低于它时做空；0 = 不用"],
    ["strategy.btc_regime_ma", "BTC 走弱不做多", "number", "", "BTC 低于这条均线时不开新多单；0 = 不用"],
    ["strategy.tp_r", "止盈", "number", "", "赚到几倍止损距离就平仓；0 = 不用"],
    ["strategy.rebalance_band", "调仓阈值", "number", "", "仓位偏离目标超过它才调整；0 = 不调"],
    ["strategy.port_vol_target", "组合波动率目标", "number", "", "年化；0 = 不用"],
    ["strategy.name_vol_target", "单币波动率封顶", "number", "", "年化；0 = 不用"],
    ["strategy.chop_n", "震荡过滤", "number", "", "震荡市不开新仓；0 = 不用"],
  ];
  const FEES = [
    ["fees.perp_taker_bps", "永续手续费（吃单）bps", "number", "", "1 bp = 0.01%。策略用市价单，按吃单费率算"], ["fees.perp_maker_bps", "永续手续费（挂单）bps", "number", "", ""],
    ["fees.spot_taker_bps", "现货手续费（吃单）bps", "number", "", ""], ["fees.spot_maker_bps", "现货手续费（挂单）bps", "number", "", ""],
  ];
  const BOT_MA = (id) => [
    [`bots.${id}.strategy.interval`, "K 线周期", "select", [["15m", "15m"], ["1h", "1h"], ["4h", "4h"]], ""],
    [`bots.${id}.strategy.fast_ma`, "快均线", "number", "", ""], [`bots.${id}.strategy.slow_ma`, "慢均线", "number", "", ""],
    [`bots.${id}.strategy.trend_ma`, "趋势线", "number", "", "0 = 不用"],
    [`bots.${id}.risk.starting_equity_usdt`, "起始资金 USDT", "number", "", "重置这个机器人的账户时生效"],
  ];
  const BOT_FLOW = (id) => [
    [`bots.${id}.strategy.flow_entry`, "开仓线", "number", "", "综合分 ≥ 它做多、≤ 负它做空（0.05–1）"],
    [`bots.${id}.strategy.flow_exit`, "平仓线", "number", "", "多单综合分 ≤ 它、空单 ≥ 负它时平仓"],
    [`bots.${id}.strategy.flow_min_agree`, "周期一致度", "number", "", "多少比例的周期方向一致才开仓（0.5–1）"],
    [`bots.${id}.strategy.flow_min_tfs`, "最少可用周期", "number", "", "有数据的周期少于它时不开新仓"],
    [`bots.${id}.strategy.flow_smooth`, "平滑", "number", "", "每个周期取最近几个桶合计"],
    [`bots.${id}.strategy.flow_z_lookback`, "对比过去多少桶", "number", "", "最大 90"],
    [`bots.${id}.strategy.atr_stop_mult`, "止损距离", "number", "", "几倍 5 分钟平均波动（ATR）"],
    [`bots.${id}.risk.starting_equity_usdt`, "起始资金 USDT", "number", "", "重置这个机器人的账户时生效"],
  ];
  const TFS = ["1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"];

  function val(path, scale) { const v = path in dirty ? dirty[path] : get(cfg, path); return scale && fin(v) ? +(v * 100).toFixed(4) : v; }
  function field([path, label, type, opts, help, scale]) {
    const v = val(path, scale);
    const lab = `<span style="display:flex;gap:6px;align-items:center">${esc(label)}${help ? tip(label, esc(help)) : ""}</span>`;
    if (type === "select") return `<label class="field">${lab}<select data-k="${path}">${opts.map(([o, n]) => `<option value="${o}" ${String(v) === o ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>`;
    return `<label class="field">${lab}<input data-k="${path}" ${scale ? 'data-pct="1"' : ""} type="number" step="any" inputmode="decimal" value="${esc(v ?? "")}"></label>`;
  }
  const more = (key, label, inner) => `<details class="more" data-d="${key}" ${opened.has(key) ? "open" : ""}><summary>${label}</summary><div class="in">${inner}</div></details>`;
  const sw = (path, label, help) => { const on = !!val(path); return `<div class="it"><span style="display:flex;gap:6px;align-items:center">${esc(label)}${help ? tip(label, help) : ""}</span><button class="switch" role="switch" aria-checked="${on}" aria-label="${esc(label)}" data-sw="${path}"><span></span></button></div>`; };

  function botCard(id, b) {
    const flow = (b.strategy || {}).kind === "taker_flow";
    const w = (b.strategy || {}).flow_weights || {}, tfs = (b.strategy || {}).flow_tfs || TFS;
    const tfBox = flow ? `<h3 style="display:flex;gap:6px;align-items:center;margin:0">看哪些周期 ${tip("周期与权重", ["勾选参与计算的周期，右边是权重（0–10）", "1m 来自逐笔成交推送，服务启动后约半小时才可用", "10m 由两根 5m 合成"])}</h3>
      <div class="form" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr))">${TFS.map((t) => {
        const on = (`bots.${id}.strategy.flow_tfs` in dirty ? dirty[`bots.${id}.strategy.flow_tfs`] : tfs).includes(t);
        const wv = `bots.${id}.strategy.flow_weights.${t}` in dirty ? dirty[`bots.${id}.strategy.flow_weights.${t}`] : (w[t] ?? 1);
        return `<label class="field"><span class="check" style="font-size:.84rem"><input type="checkbox" data-tf="${id}:${t}" ${on ? "checked" : ""}> ${t}</span><input data-k="bots.${id}.strategy.flow_weights.${t}" type="number" step="any" min="0" max="10" value="${esc(wv)}" aria-label="${t} 权重"></label>`; }).join("")}</div>` : "";
    const bb = { id, kind: (b.strategy || {}).kind, interval: (b.strategy || {}).interval || "", name: b.name };
    const t = tip(Q.botShort(bb), flow
        ? ["每 5 分钟看一次 1m 到 1d 共 8 个周期的主动买卖量，买方明显强就做多、卖方明显强就做空", "用自己的一份模拟资金，永远不下真实订单", { warn: "最近 30 天回测是亏损的，参数没有经过长期验证。" }]
        : ["和主策略一样的均线方法，只是看 1 小时 K 线", "用自己的一份模拟资金，永远不下真实订单", { warn: "长期回测明显不如 4 小时的主策略。" }]);
    const on = !!val(`bots.${id}.enabled`);
    return `<section class="card w2">${Q.head(`${esc(Q.botShort(bb))} ${on ? '<span class="tag up">已打开</span>' : '<span class="tag gray">已关闭</span>'}`, esc(Q.botDesc(bb)),
        `<button class="switch" role="switch" aria-checked="${on}" aria-label="打开 ${esc(Q.botShort(bb))}" data-sw="bots.${id}.enabled"><span></span></button>`, t)}
      ${more(`bot-${id}`, "参数", `<div class="form">${field([`bots.${id}.horizon`, "归属", "select", [["short", "短线"], ["long", "长线"]], "决定用「常用设置」里哪一组杠杆和风险"])}${(flow ? BOT_FLOW(id) : BOT_MA(id)).map(field).join("")}</div>${tfBox}
      <div class="btns"><button class="btn danger-line sm" data-reset="${esc(id)}">重置这个机器人的账户</button></div>`)}</section>`;
  }

  const pctS = (v) => (fin(v) ? `${v >= 0 ? "+" : ""}${(v * 100).toFixed(1)}%` : "—");
  const ptxt = (r, labels) => Object.entries(r.params || {}).map(([k, v]) => `${labels[k] || k} ${v}`).join(" · ");

  /** 自动调参：每个机器人一行（开关 + 上次结果 + 现在调一次）。 */
  function tuneCard() {
    const ids = ["main", ...Object.keys(cfg.bots || {})];
    const row = (id) => {
      const st = tunes[id] || {}, r = st.report, bb = (cfg.bots || {})[id] || {};
      const name = id === "main" ? "主策略" : Q.botShort({ id, kind: (bb.strategy || {}).kind, name: bb.name });
      const last = st.running ? '<span class="tag warn">正在调参…</span>' : !r ? '<span class="muted2">还没调过</span>'
        : r.error && !r.reason ? `<span class="down">上次失败</span>` : r.applied ? `<span class="tag up">${esc(r.time_sh || "")} 已换参数</span>` : `<span class="muted2">${esc(r.time_sh || "")} 检查过，参数保持不变</span>`;
      const t = r && r.rows ? tip(`${name} · 上次调参`, [["时间", esc(r.time_sh || "")], ["结论", esc(r.reason || "")], ["数据", esc(r.data || "")],
        { h: `当前参数（${ptxt(r.current, r.labels)}）` }, ["训练段 / 检验段", `${pctS(r.current.train_return)} / ${pctS(r.current.test_return)}`],
        { h: "候选参数（按训练段成绩排序，前 6 组）" }, ...r.rows.slice(0, 6).map((x) => [ptxt(x, r.labels), `训练 ${pctS(x.train_return)} · 检验 ${pctS(x.test_return)}`]),
        r.error ? { warn: `最近一次失败：${esc(r.error)}` } : null,
        { note: `前 ${Math.round(r.train_frac * 100)}% 是训练段（用来挑参数），后 ${Math.round((1 - r.train_frac) * 100)}% 是检验段（挑的时候没看过）。` }]) : "";
      const on = !!val(`autotune.bots.${id}`);
      return `<div class="it" style="flex-wrap:wrap;gap:8px 16px"><span style="display:flex;flex-direction:column;gap:2px"><b style="color:var(--ink)">${esc(name)}</b><small>${last}</small></span>
        <div style="display:flex;gap:10px;align-items:center">${t}<button class="btn line sm" data-tune="${esc(id)}" ${st.running ? "disabled" : ""}>现在调一次</button>
          <button class="switch" role="switch" aria-checked="${on}" aria-label="${esc(name)} 自动调参" data-sw="autotune.bots.${id}"><span></span></button></div></div>`;
    };
    return `<section class="card">${Q.head("自动调参", "行情在变，参数不该一直固定：定时用最近的行情试一组候选参数，确认在没参与挑选的那段行情上也更好，才自动换上", "",
        tip("自动调参怎么做", ["1. 在当前参数附近列出一小组候选（均线 / 止损距离，或主动量的开仓线 / 一致度 / 平滑）",
          "2. 每组都用交易所官方历史行情回测一遍", "3. 前 70% 的时间段用来挑最好的一组，后 30% 用来检验",
          "4. 检验段也赚钱、并且比当前参数好 0.5 个百分点以上才换，否则不动",
          { warn: "每笔最多亏、每个币最多买、总仓位、杠杆上下限这些风控上限永远固定，不会被调。实盘开启时主策略只给建议不自动换。" },
          { note: "反复用最近的数据挑参数很容易挑到「碰巧赚钱」的组合，所以检验段这一步不能省。" }]))}
      <div class="list">${ids.map(row).join("")}
        <div class="it"><span>多久调一次（小时）</span><input class="inp" style="width:110px" data-k="autotune.every_hours" type="number" min="6" max="168" value="${esc(val("autotune.every_hours") ?? 24)}"></div></div></section>`;
  }

  /** 极端行情风控：每个机器人四个开关（熔断 / 动态仓位 / 移动止损 / 止损方式），附加机器人没单独设时跟主策略一样。 */
  const SH_DEF = { breakers: true, dyn_size: false, trailing: false, stop_mode: "bar" };
  const shPath = (id, k) => (id === "main" ? `strategy.${k}` : `bots.${id}.strategy.${k}`);
  const shVal = (id, k) => { const v = val(shPath(id, k)); return v ?? (id === "main" ? SH_DEF[k] : shVal("main", k)); };
  function shieldCard() {
    const ids = ["main", ...Object.keys(cfg.bots || {})];
    const one = (id, k, label) => { const on = !!shVal(id, k);
      return `<span class="shsw">${label}<button class="switch" role="switch" aria-checked="${on}" aria-label="${label}" data-shsw="${id}:${k}"><span></span></button></span>`; };
    const row = (id) => {
      const bb = (cfg.bots || {})[id] || {};
      const name = id === "main" ? "主策略" : Q.botShort({ id, kind: (bb.strategy || {}).kind, name: bb.name });
      const mode = shVal(id, "stop_mode");
      return `<div class="it" style="flex-wrap:wrap;gap:8px 16px"><b style="color:var(--ink)">${esc(name)}</b>
        <div class="shrow">${one(id, "breakers", "熔断")}${one(id, "dyn_size", "动态仓位")}${one(id, "trailing", "移动止损")}
          <select class="inp sm" data-shsel="${id}" aria-label="${esc(name)} 止损方式"><option value="bar" ${mode === "bar" ? "selected" : ""}>止损按本周期 ATR</option><option value="micro" ${mode === "micro" ? "selected" : ""}>止损按实时 1m/5m ATR</option></select></div></div>`;
    };
    return `<section class="card">${Q.head("极端行情风控", "插针、暴涨暴跌、数据卡顿、连续止损时自动停止开新仓；止损和平仓永远照常执行", "",
        tip("极端行情风控", [{ h: "熔断（默认打开）" },
          ["L1 盘口变差", "永续买一卖一价差超过最近 1 小时中位数的 4 倍（且超过 0.05%）"],
          ["L2 插针保护", "10 秒内涨跌超过 1.5%（BTC/ETH）/ 3%（其他），或 1 分钟波动远超 15 分钟常态（ρ_micro > 2.8）；120 秒后解除"],
          ["L3 连亏 / 回撤", "30 分钟内 3 笔亏损止损、或同一个币来回被止损 → 停 30 分钟；当天亏超过 2.5% → 停到北京时间早上 8 点"],
          ["L4 数据异常", "行情推送延迟超过 1 秒、报价 12 秒没更新、或最新价偏离标记价 0.5% 以上"],
          { h: "可选（没有长期回测，默认关闭）" },
          ["动态仓位", "顺着日线和小时线方向 ×1.2、逆着 ×0.5；大周期波动放大 ×0.65 / ×0.35；当天亏 1% 以上 ×0.5；反手 ×0.7。只放大单笔风险，每个币 20% 上限不变"],
          ["移动止损", "赚到 0.7 倍止损距离时止损移到保本（含手续费）；1.2 倍起按 5 分钟实时波动跟随；2.5 倍起按 1 分钟实时波动锁利。止损只会往有利方向移动"],
          ["实时 1m/5m ATR 止损", "止损贴近到 1–5 分钟的正常波动之外，适合短周期；4 小时策略用它会被频繁扫掉"],
          { warn: "杠杆按「风险设置」里的上下限（默认 10–100 倍）逐笔自动选，不用方案里的 8 倍 / 4 倍公式；风控测试页有同一策略 1 倍规则的对照。" },
          { h: "盘口防滑点（随熔断开关）" },
          ["开仓前预演", "按 OKX 永续前 5 档挂单模拟成交：开仓金额不超过滑点 0.05%（BTC/ETH）/ 0.10%（其他）以内能吃到的量，也不超过平仓那一侧前 5 档的 15%"],
          ["反手", "旧仓先平；新方向预估滑点 ≥ 0.06% 时这次不开，留在空仓等下次检查"],
          ["滑点记录", "最近 10 笔平均滑点超过 0.06%（BTC/ETH）/ 0.15%（其他）时，这个币的仓位上限再打 7 折"],
          { note: "前后效果可以在「风控测试」页用 1 分钟历史行情回放对比。" }]))}
      <div class="list">${ids.map(row).join("")}
        ${sw("live.ioc_close", "实盘平仓分三波限价（防滑点）", "实盘平仓 / 止损先用限价 IOC：价格帽 0.12% → 0.25% → 0.50%，每波间隔 0.5 秒，还没平完的部分最后用市价。只在离线测试里验证过，还没在交易所真实下过单")}
        ${sw("live.native_stops", "实盘在交易所挂兜底止损", "实盘开仓后，在交易所挂两张按标记价触发的只减仓止损：比本地止损远 25% 处限价、远 80% 处市价，本机断网或程序停掉时由交易所平仓。平仓时自动撤掉。只在离线测试里验证过")}
        ${sw("live.ioc_open", "实盘开仓用限价单（防滑点）", "实盘开新仓时用限价 IOC 代替市价：最多比参考价差 0.05%（BTC/ETH）/ 0.10%（其他），成交不了就不开。平仓和止损仍用市价，保证能出场。纸面模拟不受影响")}</div></section>`;
  }

  async function loadTunes(el) {
    const ids = ["main", ...Object.keys(cfg.bots || {})];
    const res = await Promise.all(ids.map((id) => Q.api(`/api/tune?bot=${encodeURIComponent(id)}`).catch(() => ({}))));
    const justApplied = ids.some((id, i) => tunes[id] && tunes[id].running && !res[i].running && res[i].report && res[i].report.applied);
    ids.forEach((id, i) => (tunes[id] = res[i]));
    if (justApplied && !Object.keys(dirty).length && !syms) { cfg = await Q.api("/api/settings"); Q.toast("自动调参换了新参数，已刷新"); render(el); }
    const box = $("#rTune", el); if (box) { box.innerHTML = tuneCard(); bind(el); }
    clearTimeout(poll);
    if (ids.some((id) => tunes[id] && tunes[id].running) && document.body.contains(el)) poll = setTimeout(() => loadTunes(el), 3000);
  }

  function render(el) {
    const n = Object.keys(dirty).length + (syms ? 1 : 0);
    const list = syms || cfg.symbols;
    el.innerHTML = `
      <section class="card">${Q.head("常用设置", "控制每笔亏多少、每个币买多少、交易哪些币。改完点底部的「保存」。", "",
          tip("仓位怎么算", ["开仓金额 = 总资金 × 每笔最多亏 ÷ 止损距离", "永续逐仓杠杆按止损距离在上下限之间自动选；单币保证金 ≤ 每个币最多买、保证金合计 ≤ 1 倍", { warn: "每笔最多亏 ≤ 5%、每个币 ≤ 20%、保证金合计 ≤ 1 倍、杠杆 ≤ 125 倍是硬性限制，超过会被拒绝。" }]))}
        <div class="list"><div class="it"><span>自动交易</span><button class="switch" role="switch" aria-checked="${!!(S.at && S.at.worker.running)}" aria-label="自动交易" id="rWorker"><span></span></button></div></div>
        <div class="form">${RISK.map(field).join("")}</div>
        <h3 style="margin:4px 0 0;display:flex;gap:6px;align-items:center">长线 <span class="muted2" style="font-weight:400;font-size:.84rem">主策略 4h</span> ${tip("长线", ["4 小时、日线周期的机器人用这一组", "按 1 分钟回放：主策略 300 天 1 倍规则 +58.7% / 回撤 −13.8%，10–100 倍 +389.5% / 回撤 −36.1%（不复利）"])}</h3>
        <div class="form">${HZ("risk").map(field).join("")}</div>
        <h3 style="margin:4px 0 0;display:flex;gap:6px;align-items:center">短线 <span class="muted2" style="font-weight:400;font-size:.84rem">1 小时、主动量 5m</span> ${tip("短线", ["1 小时及更短周期的机器人用这一组（机器人卡片里可以改归属）", "短线止损近、杠杆自动更高（平均约 30 倍），每笔风险要比长线小得多", { warn: "按 1 分钟回放：每笔 5% 时 1 小时策略中途会爆仓。默认值的回放结果见 README「短线 / 长线」。" }])}</h3>
        <div class="form">${HZ("short_risk").map(field).join("")}</div>
        <h3 style="margin:4px 0 0;display:flex;gap:6px;align-items:center">交易哪些币 <span class="muted2" style="font-weight:400;font-size:.84rem">${list.length} 个</span> ${tip("交易哪些币", ["1–30 个 USDT 交易对，输入 BTC 或 BTCUSDT 都可以", "移除一个币不会平掉它已有的仓位，止损照常"])}</h3>
        <div class="chips">${list.map((s) => `<span class="chip">${Q.coin(s)}${esc(Q.base(s))}<button type="button" data-rm="${esc(s)}" aria-label="移除 ${esc(s)}">×</button></span>`).join("")}</div>
        <form id="rAdd" style="display:flex;gap:8px;flex-wrap:wrap"><input class="inp" style="flex:1 1 160px;max-width:260px" placeholder="添加币种，如 LINK" id="rSym"><button class="btn line">添加</button></form>
        ${more("adv", "高级设置（策略参数、手续费、检查频率）", `
          <h3 style="margin:0">主策略参数 ${tip("主策略", ["均线趋势：快线上穿慢线做多、下穿做空，只看已收盘的 K 线", "默认参数在 OKX / Gate 4500 根 4 小时 K 线上做过样本外验证", { note: "改参数前建议先去「回测」试一下。" }])}</h3>
          <div class="form">${STRAT.map(field).join("")}${GROSS.map(field).join("")}</div>
          <h3 style="margin:0">手续费</h3><div class="form">${FEES.map(field).join("")}</div>
          <h3 style="margin:0">运行方式</h3>
          <div class="list">${sw("realtime.tick_stops", "实时止损 / 止盈", "价格一碰到止损 / 止盈线就立刻平仓，不等 K 线收盘")}${sw("realtime.funding", "记录资金费", "永续合约每 8 小时收付一次资金费，按交易所官方费率记账")}
            <div class="it"><span>多久检查一次（秒）</span><input class="inp" style="width:110px" data-k="worker.interval_sec" type="number" min="60" value="${esc(val("worker.interval_sec"))}"></div></div>`)}</section>
      <div id="rTune">${tuneCard()}</div>
      ${shieldCard()}
      <div class="row">${Object.entries(cfg.bots || {}).map(([id, b]) => botCard(id, b)).join("")}</div>
      <section class="card">${Q.head("危险操作", "这两个操作都不能撤销", "", tip("危险操作", ["重置主策略账户：清空模拟持仓和成交记录，资金回到起始资金（需先关闭自动交易）", "紧急停止：关闭自动交易和实盘开关，并平掉所有机器人的全部持仓"]))}
        <div class="btns"><button class="btn danger-line" data-reset="main">重置主策略账户</button><button class="btn danger" id="rKill">紧急停止</button></div></section>
      <div class="savebar ${n ? "" : "hidden"}"><span>${n} 项修改还没保存 ${tip("保存", ["保存后下一次检查时生效", "保存前会检查参数，不合规会提示原因"])}</span><div class="btns"><button class="btn line" style="color:#fff;border-color:rgba(255,255,255,.4)" id="rUndo">撤销</button><button class="btn white" id="rSave">保存</button></div></div>`;
    bind(el);
  }

  function bind(el) {
    $$("details[data-d]", el).forEach((d) => (d.ontoggle = () => { d.open ? opened.add(d.dataset.d) : opened.delete(d.dataset.d); }));
    $$("[data-k]", el).forEach((x) => (x.onchange = () => {
      let v = x.value; if (x.type === "number") v = v === "" ? null : Number(v); if (x.dataset.pct && fin(v)) v = v / 100;
      dirty[x.dataset.k] = v; render(el);
    }));
    $$("[data-sw]", el).forEach((x) => (x.onclick = () => { const k = x.dataset.sw; dirty[k] = !val(k); render(el); }));
    $$("[data-shsw]", el).forEach((x) => (x.onclick = () => { const [id, k] = x.dataset.shsw.split(":"); dirty[shPath(id, k)] = !shVal(id, k); render(el); }));
    $$("[data-shsel]", el).forEach((x) => (x.onchange = () => { dirty[shPath(x.dataset.shsel, "stop_mode")] = x.value; render(el); }));
    $$("[data-tf]", el).forEach((x) => (x.onchange = () => {
      const [id, t] = x.dataset.tf.split(":"), k = `bots.${id}.strategy.flow_tfs`;
      const cur = new Set(k in dirty ? dirty[k] : get(cfg, k) || TFS); x.checked ? cur.add(t) : cur.delete(t);
      dirty[k] = TFS.filter((y) => cur.has(y)); render(el);
    }));
    $$("[data-rm]", el).forEach((x) => (x.onclick = () => { syms = (syms || cfg.symbols).filter((s) => s !== x.dataset.rm); render(el); }));
    $("#rAdd", el).onsubmit = (e) => { e.preventDefault(); let s = $("#rSym", el).value.trim().toUpperCase().replace(/[-/_]/g, ""); if (!s) return; if (!s.endsWith("USDT")) s += "USDT"; const l = syms || cfg.symbols; if (!l.includes(s)) syms = [...l, s]; render(el); };
    $("#rWorker", el).onclick = () => { const on = S.at && S.at.worker.running; Q.act(on ? "关闭自动交易" : "打开自动交易", () => Q.api(`/api/worker/${on ? "stop" : "start"}`, { method: "POST" }), () => render(el)); };
    $("#rKill", el).onclick = async () => { if (await Q.confirm("紧急停止", "关闭自动交易和实盘开关，并按现价平掉<b>所有机器人</b>的全部持仓。", "紧急停止", true)) Q.act("紧急停止", () => Q.api("/api/kill", { method: "POST" }), () => render(el)); };
    $$("[data-reset]", el).forEach((x) => (x.onclick = async () => {
      const id = x.dataset.reset, bb = (cfg.bots || {})[id] || {}, name = id === "main" ? "主策略" : Q.botShort({ id, kind: (bb.strategy || {}).kind, name: bb.name });
      if (!(await Q.confirm(`重置「${name}」的账户？`, "清空它的模拟持仓、成交和资金记录，资金回到起始资金。不能撤销。", "重置", true))) return;
      Q.act("重置账户", () => Q.api(`/api/paper/reset?${Q.botQ(id)}`, { method: "POST" }), () => render(el));
    }));
    const save = $("#rSave", el); if (save) save.onclick = async () => {
      const patch = {}; for (const [k, v] of Object.entries(dirty)) if (v !== null) setp(patch, k, v);
      if (syms) patch.symbols = syms;
      try { cfg = await Q.api("/api/settings", { method: "PUT", body: patch }); dirty = {}; syms = null; Q.toast("已保存，下一次检查时生效"); S.sigAt = {}; await Q.refreshCore(); render(el); }
      catch (e) { Q.toast("保存失败：" + e.message, true, 8000); }
    };
    $$("[data-tune]", el).forEach((x) => (x.onclick = async () => {
      x.disabled = true;
      try { await Q.api(`/api/tune?bot=${encodeURIComponent(x.dataset.tune)}`, { method: "POST" }); Q.toast("开始调参，大约需要半分钟到几分钟"); }
      catch (e) { Q.toast(e.message, true); }
      loadTunes(el);
    }));
    const undo = $("#rUndo", el); if (undo) undo.onclick = () => { dirty = {}; syms = null; render(el); };
  }

  Q.pages.risk = {
    async render(el) {
      dirty = {}; syms = null;
      if (!S.at) await Q.refreshCore();
      cfg = await Q.api("/api/settings");
      render(el);
      loadTunes(el);
    },
    destroy() { clearTimeout(poll); },
  };
})();
