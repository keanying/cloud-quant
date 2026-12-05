/* 风控与策略：自动交易与实时执行开关、风控上限、主策略参数、手续费、标的池、附加机器人（1h 双均线 / 多周期主动买卖量）。
 * 所有说明收拢在叹号里；改动先暂存，底部保存条一次 PUT /api/settings。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, pct, S } = Q;
  let cfg = null, dirty = {}, syms = null;

  const get = (o, path) => path.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
  const setp = (o, path, v) => { const ks = path.split("."); let x = o; ks.slice(0, -1).forEach((k) => { x[k] = x[k] && typeof x[k] === "object" ? x[k] : {}; x = x[k]; }); x[ks[ks.length - 1]] = v; };

  // [路径, 标签, 类型, 选项 / 单位, 说明, 百分比显示]
  const RISK = [
    ["risk.starting_equity_usdt", "起始资金 USDT", "number", "", "只在重置账本时生效"],
    ["risk.max_risk_per_trade", "单笔风险上限 %", "number", "", "每笔止损最多亏权益的百分比（≤ 5%）", 1],
    ["risk.max_weight_per_name", "单币权重上限 %", "number", "", "单个币名义占权益的上限（≤ 20%）", 1],
    ["risk.max_gross_exposure", "总敞口上限 ×", "number", "", "多空名义合计 ÷ 权益（≤ 1）"],
  ];
  const STRAT = [
    ["strategy.interval", "K 线周期", "select", [["15m", "15m"], ["1h", "1h"], ["4h", "4h"], ["1d", "1d"]], "主策略默认 4h，长历史验证过"],
    ["strategy.exec_market", "执行市场", "select", [["perp", "多空都走永续"], ["split", "多=现货 / 空=永续"]], "perp：信号只看永续 K 线、多空都在永续 1 倍"],
    ["strategy.fast_ma", "快均线", "number", "", "默认 50"], ["strategy.slow_ma", "慢均线", "number", "", "默认 150"],
    ["strategy.atr_stop_mult", "ATR 止损倍数", "number", "", "止损 = 入场价 ± 倍数 × ATR(14)"],
    ["strategy.confirm_bars", "确认根数", "number", "", "交叉后连续几根同向才算信号"],
    ["strategy.trend_ma", "趋势过滤 SMA", "number", "", "多需收盘 > 它、空需 < 它，仅入场；0 = 关"],
    ["strategy.btc_regime_ma", "BTC 熊市过滤 SMA", "number", "", "BTC 收盘低于它时不新开多；0 = 关"],
    ["strategy.tp_r", "止盈 R 倍数", "number", "", "0 = 关闭"],
    ["strategy.rebalance_band", "调仓阈值", "number", "", "偏离目标仓位超过它才调；0 = 关"],
    ["strategy.port_vol_target", "组合波动率目标", "number", "", "年化，0 = 关"],
    ["strategy.name_vol_target", "单币波动率封顶", "number", "", "年化，0 = 关"],
    ["strategy.chop_n", "震荡指数周期", "number", "", "0 = 关；开启后 CHOP 高于阈值不新开仓"],
  ];
  const FEES = [
    ["fees.spot_taker_bps", "现货 taker bps", "number", "", "1 bp = 0.01%"], ["fees.spot_maker_bps", "现货 maker bps", "number", "", ""],
    ["fees.perp_taker_bps", "永续 taker bps", "number", "", "策略用市价成交，按 taker 计费"], ["fees.perp_maker_bps", "永续 maker bps", "number", "", ""],
  ];
  const BOT_MA = (id) => [
    [`bots.${id}.strategy.interval`, "K 线周期", "select", [["15m", "15m"], ["1h", "1h"], ["4h", "4h"]], ""],
    [`bots.${id}.strategy.fast_ma`, "快均线", "number", "", ""], [`bots.${id}.strategy.slow_ma`, "慢均线", "number", "", ""],
    [`bots.${id}.strategy.trend_ma`, "趋势过滤 SMA", "number", "", "0 = 关"],
    [`bots.${id}.risk.starting_equity_usdt`, "起始资金 USDT", "number", "", "重置该机器人账本时生效"],
  ];
  const BOT_FLOW = (id) => [
    [`bots.${id}.strategy.flow_entry`, "入场阈值", "number", "", "综合分 ≥ 它做多、≤ 负它做空（0.05–1）"],
    [`bots.${id}.strategy.flow_exit`, "离场线", "number", "", "多头综合分 ≤ 它、空头 ≥ 负它时离场"],
    [`bots.${id}.strategy.flow_min_agree`, "周期一致度", "number", "", "与综合分同向的周期占比下限（0.5–1）"],
    [`bots.${id}.strategy.flow_min_tfs`, "最少可用周期", "number", "", "可用周期少于它时不新开仓"],
    [`bots.${id}.strategy.flow_smooth`, "平滑桶数", "number", "", "每个周期取最近几个桶合计"],
    [`bots.${id}.strategy.flow_z_lookback`, "z 分数回看", "number", "", "OKX 只给最近 100 个桶，最大 90"],
    [`bots.${id}.strategy.atr_stop_mult`, "ATR 止损倍数", "number", "", "5m ATR(14)"],
    [`bots.${id}.risk.starting_equity_usdt`, "起始资金 USDT", "number", "", "重置该机器人账本时生效"],
  ];
  const TFS = ["1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"];

  function val(path, scale) { const v = path in dirty ? dirty[path] : get(cfg, path); return scale && fin(v) ? +(v * 100).toFixed(4) : v; }
  function field([path, label, type, opts, help, scale]) {
    const v = val(path, scale);
    const lab = `<span style="display:flex;gap:6px;align-items:center">${esc(label)}${help ? tip(label, esc(help)) : ""}</span>`;
    if (type === "select") return `<label class="field">${lab}<select data-k="${path}">${opts.map(([o, n]) => `<option value="${o}" ${String(v) === o ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>`;
    return `<label class="field">${lab}<input data-k="${path}" ${scale ? 'data-pct="1"' : ""} type="number" step="any" inputmode="decimal" value="${esc(v ?? "")}"></label>`;
  }
  const sw = (path, label, help) => { const on = !!val(path); return `<div class="it"><span style="display:flex;gap:6px;align-items:center">${esc(label)}${help ? tip(label, help) : ""}</span><button class="switch" role="switch" aria-checked="${on}" aria-label="${esc(label)}" data-sw="${path}"><span></span></button></div>`; };

  function botCard(id, b) {
    const flow = (b.strategy || {}).kind === "taker_flow";
    const w = (b.strategy || {}).flow_weights || {}, tfs = (b.strategy || {}).flow_tfs || TFS;
    const tfBox = flow ? `<h3 style="display:flex;gap:6px;align-items:center">周期与权重 ${tip("周期与权重", ["勾选参与综合分的周期，权重 0–10", "1m 来自逐笔成交推送，服务启动后约半小时才可用", "10m 由两根 5m 合成"])}</h3>
      <div class="form" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr))">${TFS.map((t) => {
        const on = (`bots.${id}.strategy.flow_tfs` in dirty ? dirty[`bots.${id}.strategy.flow_tfs`] : tfs).includes(t);
        const wv = `bots.${id}.strategy.flow_weights.${t}` in dirty ? dirty[`bots.${id}.strategy.flow_weights.${t}`] : (w[t] ?? 1);
        return `<label class="field"><span class="check" style="font-size:.84rem"><input type="checkbox" data-tf="${id}:${t}" ${on ? "checked" : ""}> ${t}</span><input data-k="bots.${id}.strategy.flow_weights.${t}" type="number" step="any" min="0" max="10" value="${esc(wv)}" aria-label="${t} 权重"></label>`; }).join("")}</div>` : "";
    return `<section class="card w2"><h2>${esc(b.name || id)} ${tip(b.name || id, flow
        ? ["5m 收盘决策，1m/5m/10m/15m/30m/1h/4h/1d 永续主动买卖量加权成综合分", "多空都走 USDT 永续 1 倍，独立纸面账本，永不发实盘单", { warn: "最近 30 天 Gate 官方数据回测为亏损，参数未经长历史验证。" }]
        : ["短周期双均线，独立纸面账本，永不发实盘单", "BTC 熊市过滤固定用 4h 口径", { warn: "1h 长历史回测明显弱于 4h 主策略。" }])}
        <span class="sub" style="display:flex;gap:10px;align-items:center">${(`bots.${id}.enabled` in dirty ? dirty[`bots.${id}.enabled`] : b.enabled) ? '<span class="tag up">启用</span>' : '<span class="tag gray">停用</span>'}<button class="switch" role="switch" aria-checked="${!!val(`bots.${id}.enabled`)}" aria-label="启用 ${esc(b.name || id)}" data-sw="bots.${id}.enabled"><span></span></button></span></h2>
      <div class="form">${(flow ? BOT_FLOW(id) : BOT_MA(id)).map(field).join("")}</div>${tfBox}
      <div class="btns"><button class="btn danger-line sm" data-reset="${esc(id)}">重置该机器人账本</button></div></section>`;
  }

  function render(el) {
    const n = Object.keys(dirty).length + (syms ? 1 : 0);
    const list = syms || cfg.symbols;
    el.innerHTML = `
      <div class="row">
        <section class="card w1"><h2>自动交易 ${tip("自动交易", ["总开关控制主策略与所有已启用的附加机器人", "检查间隔：每隔多少秒跑一次（K 线收盘后会提前醒来）", "实时止损：推送价越过止损 / 止盈线立即离场，另有 15 秒兜底轮询", "资金费：永续持仓按交易所官方资金费率历史记账"])}</h2>
          <div class="list">
            <div class="it"><span>自动交易</span><button class="switch" role="switch" aria-checked="${!!(S.at && S.at.worker.running)}" aria-label="自动交易" id="rWorker"><span></span></button></div>
            ${sw("realtime.tick_stops", "实时止损 / 止盈")}${sw("realtime.funding", "资金费记账")}
            <div class="it"><span>检查间隔（秒）</span><input class="inp" style="width:110px" data-k="worker.interval_sec" type="number" min="60" value="${esc(val("worker.interval_sec"))}"></div></div></section>
        <section class="card w2"><h2>风控上限 ${tip("风控上限", ["仓位 = min(权益 × 单笔风险 ÷ 止损距离, 权益 × 单币权重)，再按总敞口等比缩放", { warn: "单笔风险 ≤ 5%、单币 ≤ 20%、总敞口 ≤ 1 倍、永续 1 倍保证金是硬性约定，超过会被拒绝。" }])}</h2>
          <div class="form">${RISK.map(field).join("")}</div></section></div>
      <section class="card"><h2>主策略参数 ${tip("主策略", ["双均线趋势：快线上穿慢线做多、下穿做空，只看已收盘 K 线", "默认参数在 OKX / Gate 官方 4500 根 4h 长历史上做过样本外验证", { note: "改参数前建议先到「回测报告」验证。" }])}</h2>
        <div class="form">${STRAT.map(field).join("")}</div></section>
      <div class="row">
        <section class="card w1"><h2>手续费 ${tip("手续费", "按账户实际费率填写；回测与纸面都按 taker 计费。")}</h2><div class="form">${FEES.map(field).join("")}</div></section>
        <section class="card w2"><h2>标的池 ${tip("标的池", ["1–30 个 USDT 交易对，输入 BTC 或 BTCUSDT 都可以", "移出标的池不会平掉已有持仓，止损仍然生效"])}<span class="sub">${list.length} 个</span></h2>
          <div class="chips">${list.map((s) => `<span class="chip">${Q.coin(s)}${esc(Q.base(s))}<button type="button" data-rm="${esc(s)}" aria-label="移除 ${esc(s)}">×</button></span>`).join("")}</div>
          <form id="rAdd" style="display:flex;gap:8px;flex-wrap:wrap"><input class="inp" style="flex:1 1 160px;max-width:260px" placeholder="添加币种，如 LINK" id="rSym"><button class="btn line">添加</button></form></section></div>
      <div class="row">${Object.entries(cfg.bots || {}).map(([id, b]) => botCard(id, b)).join("")}</div>
      <section class="card"><h2>危险操作 ${tip("危险操作", ["重置主策略账本：清空纸面持仓与成交，资金回到起始资金（需先停止自动交易）", "紧急停止：关闭自动交易与实盘开关，并平掉所有机器人的全部持仓"])}</h2>
        <div class="btns"><button class="btn danger-line" data-reset="main">重置主策略账本</button><button class="btn danger" id="rKill">紧急停止</button></div></section>
      <div class="savebar ${n ? "" : "hidden"}"><span>${n} 项修改未保存 ${tip("保存", ["保存后下一个周期生效", "参数会先经过服务端校验，不合规会提示原因"])}</span><div class="btns"><button class="btn line" style="color:#fff;border-color:rgba(255,255,255,.4)" id="rUndo">撤销</button><button class="btn white" id="rSave">保存</button></div></div>`;
    bind(el);
  }

  function bind(el) {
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
    $("#rWorker", el).onclick = () => { const on = S.at && S.at.worker.running; Q.act(on ? "停止自动交易" : "启动自动交易", () => Q.api(`/api/worker/${on ? "stop" : "start"}`, { method: "POST" }), () => render(el)); };
    $("#rKill", el).onclick = async () => { if (await Q.confirm("紧急停止", "关闭自动交易与实盘开关，并按最新官方价平掉<b>所有机器人</b>的全部持仓。", "紧急停止", true)) Q.act("紧急停止", () => Q.api("/api/kill", { method: "POST" }), () => render(el)); };
    $$("[data-reset]", el).forEach((x) => (x.onclick = async () => {
      const id = x.dataset.reset, name = id === "main" ? "主策略" : (cfg.bots[id] || {}).name || id;
      if (!(await Q.confirm(`重置「${name}」账本？`, "清空该机器人的纸面持仓、成交与权益记录，资金回到起始资金。不可撤销。", "重置", true))) return;
      Q.act("重置账本", () => Q.api(`/api/paper/reset?${Q.botQ(id)}`, { method: "POST" }), () => render(el));
    }));
    const save = $("#rSave", el); if (save) save.onclick = async () => {
      const patch = {}; for (const [k, v] of Object.entries(dirty)) if (v !== null) setp(patch, k, v);
      if (syms) patch.symbols = syms;
      try { cfg = await Q.api("/api/settings", { method: "PUT", body: patch }); dirty = {}; syms = null; Q.toast("已保存，下一个周期生效"); S.sigAt = {}; await Q.refreshCore(); render(el); }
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
