/* 策略设置：常用设置（每笔风险、单币上限、起始资金、交易哪些币）直接显示；策略参数、手续费等收在「高级设置」；
 * 每个机器人一张卡（开关 + 折叠参数）。改动先暂存，底部保存条一次 PUT /api/settings。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, pct, S } = Q;
  let cfg = null, dirty = {}, syms = null;
  const opened = new Set(); // 记住哪些折叠区是展开的，重绘后保持

  const get = (o, path) => path.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
  const setp = (o, path, v) => { const ks = path.split("."); let x = o; ks.slice(0, -1).forEach((k) => { x[k] = x[k] && typeof x[k] === "object" ? x[k] : {}; x = x[k]; }); x[ks[ks.length - 1]] = v; };

  // [路径, 标签, 类型, 选项 / 单位, 说明, 百分比显示]
  const RISK = [
    ["risk.max_risk_per_trade", "每笔最多亏 %", "number", "", "碰到止损时，这一笔最多亏总资金的百分之几（不超过 5%）", 1],
    ["risk.max_weight_per_name", "每个币最多买 %", "number", "", "单个币的仓位最多占总资金的百分之几（不超过 20%）", 1],
    ["risk.starting_equity_usdt", "起始资金 USDT", "number", "", "模拟账户的本金，重置账户时生效"],
  ];
  const GROSS = [["risk.max_gross_exposure", "总仓位上限（倍）", "number", "", "所有仓位加起来 ÷ 总资金，不超过 1 倍"]];
  const STRAT = [
    ["strategy.interval", "K 线周期", "select", [["15m", "15m"], ["1h", "1h"], ["4h", "4h"], ["1d", "1d"]], "默认 4h，长期回测验证过"],
    ["strategy.exec_market", "下单方式", "select", [["perp", "多空都用永续合约"], ["split", "做多买现货 / 做空用永续"]], "默认多空都用永续合约，1 倍杠杆"],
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
      ${more(`bot-${id}`, "参数", `<div class="form">${(flow ? BOT_FLOW(id) : BOT_MA(id)).map(field).join("")}</div>${tfBox}
      <div class="btns"><button class="btn danger-line sm" data-reset="${esc(id)}">重置这个机器人的账户</button></div>`)}</section>`;
  }

  function render(el) {
    const n = Object.keys(dirty).length + (syms ? 1 : 0);
    const list = syms || cfg.symbols;
    el.innerHTML = `
      <section class="card">${Q.head("常用设置", "控制每笔亏多少、每个币买多少、交易哪些币。改完点底部的「保存」。", "",
          tip("仓位怎么算", ["开仓金额 = min(总资金 × 每笔最多亏 ÷ 止损距离, 总资金 × 每个币最多买)", { warn: "每笔最多亏 ≤ 5%、每个币 ≤ 20%、总仓位 ≤ 1 倍、永续 1 倍杠杆是硬性限制，超过会被拒绝。" }]))}
        <div class="list"><div class="it"><span>自动交易</span><button class="switch" role="switch" aria-checked="${!!(S.at && S.at.worker.running)}" aria-label="自动交易" id="rWorker"><span></span></button></div></div>
        <div class="form">${RISK.map(field).join("")}</div>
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
    const undo = $("#rUndo", el); if (undo) undo.onclick = () => { dirty = {}; syms = null; render(el); };
  }

  Q.pages.risk = {
    async render(el) {
      dirty = {}; syms = null;
      if (!S.at) await Q.refreshCore();
      cfg = await Q.api("/api/settings");
      render(el);
    },
  };
})();
