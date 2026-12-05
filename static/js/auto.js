/* 量化自动交易：总开关、机器人、多空敞口、权益、持仓、信号、成交与资金费、实盘闸门。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, symCell, sideTag, stateTag, MKT, S } = Q;
  let eqChart = null;

  function hero(d, b) {
    const w = d.worker, on = !!w.running;
    const next = w.next_run_in_sec == null ? (on ? "周期进行中" : "—") : `${Math.floor(w.next_run_in_sec / 60)} 分 ${w.next_run_in_sec % 60} 秒`;
    const n = d.bots.filter((x) => x.enabled).length;
    return `<div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start">
        <div class="kv"><strong style="font-size:1.3rem;display:flex;align-items:center;gap:10px">全天自动多空 · ${n} 个机器人运行 ${tip("自动交易", [
          ["标的", `${d.symbols.length} 个币`], ["执行市场", "USDT 永续 · 1 倍"], ["总敞口上限", `${f2(d.risk.max_gross_exposure, 1)} × 权益`], ["模式", d.mode === "live" ? "实盘（仅主策略）" : "纸面模拟"],
          { h: "说明" }, "纸面成交价全部来自交易所官方公共行情，不下真实订单", "实盘需 5 道闸门全部通过（见「实盘闸门」）", "附加机器人永远只跑纸面"])}</strong></div>
        <button class="switch" role="switch" aria-checked="${on}" aria-label="自动交易总开关" id="swMain"><span></span></button></div>
      <div class="kvs">
        <div class="kv"><span>状态</span><strong>${on ? "运行中" : "已停止"}</strong></div>
        <div class="kv"><span>下次周期</span><strong class="num">${esc(next)}</strong></div>
        <div class="kv"><span>上次周期（北京时间）</span><strong class="num" style="font-size:1.05rem">${esc(w.last_run_sh || "—")}</strong></div>
        <div class="kv"><span>模式</span><strong>${d.mode === "live" ? "实盘（主策略）" : "纸面模拟"}</strong></div></div>
      ${w.last_error ? `<div class="note">上一轮出错：${esc(w.last_error)}</div>` : ""}
      <div class="btns">
        <button class="btn white" id="aRun"><svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4l13 8-13 8z"/></svg>立即跑一轮 · ${esc(b.name)}</button>
        <button class="btn ghost" id="aFlat">一键清仓 · ${esc(b.name)}</button>
        <button class="btn ghost" id="aKill">紧急停止（全部平仓并关闭）</button></div>`;
  }

  function realtime(d) {
    const rt = d.realtime || {}, tw = rt.tick_watcher || {};
    const ev = (tw.last_events || []).slice(-4).reverse();
    return `<h2>实时执行 ${tip("实时执行", [["止损 / 止盈", rt.tick_stops ? "推送价越线即触发" : "仅轮询"], ["兜底轮询", "每 15 秒"], ["信号检查", "每 60 秒 + K 线收盘后 5 秒"], ["资金费", rt.funding ? "按官方资金费率记账" : "未记"],
        { note: "在「风控与策略」里可以开关实时止损和资金费记账。" }])}</h2><div class="list">
      <div class="it"><span>止损 / 止盈</span><b>${rt.tick_stops ? "实时触发" : "15 秒轮询"}</b></div>
      <div class="it"><span>资金费</span><b>${rt.funding ? "记账中" : "未记"}</b></div>
      <div class="it"><span>实时触发次数</span><b class="num">${esc(tw.triggers ?? 0)}</b></div>
      <div class="it"><span>上次触发</span><b class="num">${shT(tw.last_trigger)}</b></div></div>
      ${ev.length ? `<div class="feed">${ev.map((e) => `<div class="ev">${esc(e)}</div>`).join("")}</div>` : ""}`;
  }

  function bots(d) {
    return `<h2>机器人 ${tip("机器人", ["每个机器人有独立的纸面账本，资金互不共用", "点卡片切换下方视图（右上角也能切换）", "附加机器人只做纸面，开关在卡片右上角"])}</h2><div class="bots">${d.bots.map((b) => {
      const st = b.worker || {};
      const sw = b.id === "main" ? "" : `<button class="switch" role="switch" aria-checked="${b.enabled}" aria-label="启用 ${esc(b.name)}" data-bot-sw="${esc(b.id)}"><span></span></button>`;
      return `<div class="bot ${b.id === S.bot ? "sel" : ""}" data-pick="${esc(b.id)}" role="button" tabindex="0" aria-pressed="${b.id === S.bot}">
        <div class="top"><strong>${esc(b.name)}</strong><span class="tag ${b.enabled ? "up" : "gray"}">${b.enabled ? "启用" : "停用"}</span><span style="margin-left:auto">${sw}</span></div>
        <div class="tags"><span class="tag">${b.kind === "taker_flow" ? "5m 决策 · 8 周期主动量" : `${esc(b.interval)} · SMA${b.fast_ma}/${b.slow_ma}`}</span>
          ${b.validated ? `<span class="tag up">已验证</span>` : `<span class="tag warn">未验证</span>`}${b.paper_only ? `<span class="tag gray">仅纸面</span>` : ""}
          ${tip(b.name, [["决策周期", b.kind === "taker_flow" ? "5m 收盘" : b.interval], ["信号", b.kind === "taker_flow" ? "1m/5m/10m/15m/30m/1h/4h/1d 主动买卖量" : `SMA${b.fast_ma}/${b.slow_ma} 双均线${b.trend_ma ? ` · 趋势 SMA${b.trend_ma}` : ""}`],
            ["执行", b.exec_market === "perp" ? "多空都走 USDT 永续 1 倍" : "多现货 / 空永续"], ["止损", `${b.atr_stop_mult}×ATR`], ["起始资金", `${f2(b.starting_equity, 0)} USDT`],
            b.validated ? { note: "参数经过官方长历史 K 线回测与样本外验证。" } : { warn: "参数没有经过长历史样本外验证，只跑纸面。" }])}</div>
        <div class="stats">
          <div><span>权益 USDT</span><b class="num">${fin(b.equity) ? f2(b.equity) : "—"}</b></div>
          <div><span>累计收益</span><b class="num ${ud(b.total_return)}">${fin(b.total_return) ? spct(b.total_return) : "—"}</b></div>
          <div><span>持仓</span><b class="num">${(b.positions || []).length}</b></div>
          <div><span>多头名义</span><b class="num up">${f2(b.long_notional)}</b></div>
          <div><span>空头名义</span><b class="num down">${f2(b.short_notional)}</b></div>
          <div><span>资金费</span><b class="num ${ud(b.funding_total)}">${fin(b.funding_total) ? sgn(b.funding_total) : "—"}</b></div></div>
        <div class="muted2" style="font-size:.8rem">${st.last_run ? `上次运行 ${shT(st.last_run)}` : b.enabled ? "等待第一个周期" : "未运行"}${st.last_error ? ` · <span class="down">${esc(st.last_error)}</span>` : ""}</div></div>`;
    }).join("")}</div>`;
  }

  function exposure(b, d) {
    const eq = b.equity || 0, L = b.long_notional || 0, Sh = b.short_notional || 0, g = L + Sh, cap = (d.risk.max_gross_exposure || 1) * eq;
    const w = (x) => (cap > 0 ? Math.min(100, (x / cap) * 100) : 0);
    return `<h2>多空敞口</h2>
      <div class="bar" aria-hidden="true"><div class="l" style="width:${w(L)}%"></div><div class="s" style="width:${w(Sh)}%"></div></div>
      <div class="legend"><span class="up">多 ${f2(L)} USDT</span><span class="down">空 ${f2(Sh)} USDT</span></div>
      <div class="list">
        <div class="it"><span>总敞口 / 上限</span><b class="num">${eq ? pct(g / eq, 1) : "—"} / ${pct(d.risk.max_gross_exposure, 0)}</b></div>
        <div class="it"><span>净敞口</span><b class="num ${ud(L - Sh)}">${sgn(L - Sh)} USDT</b></div>
        <div class="it"><span>风控上限 ${tip("风控上限", [["单笔风险", pct(d.risk.max_risk_per_trade, 0) + " 权益"], ["单币权重", pct(d.risk.max_weight_per_name, 0)], ["总敞口", pct(d.risk.max_gross_exposure, 0)], ["杠杆", "1 倍（不放大）"]])}</span><b class="num">风险 ${pct(d.risk.max_risk_per_trade, 0)} · 单币 ${pct(d.risk.max_weight_per_name, 0)}</b></div></div>`;
  }

  function eqHead(b) {
    return `<h2>权益曲线<span class="sub">起始 ${f2(b.starting_book ?? b.starting_equity, 0)} USDT</span></h2>
      <div class="stats"><div><span>权益</span><b class="num">${f2(b.equity)}</b></div>
        <div><span>已实现</span><b class="num ${ud(b.realized_pnl)}">${sgn(b.realized_pnl)}</b></div>
        <div><span>浮动盈亏</span><b class="num ${ud(b.unrealized)}">${sgn(b.unrealized)}</b></div></div>`;
  }

  function positions(b) {
    const ps = b.positions || [];
    const t = tip("持仓", ["标记价来自官方公共推送，断线时用 REST 兜底", "出现做多 / 做空信号且通过闸门后，下一个周期自动入场", "止损按入场价 ± 倍数×ATR 固定，不随价格移动"]);
    if (!ps.length) return `<h2>当前持仓 ${t}</h2><div class="empty">当前空仓</div>`;
    return `<h2>当前持仓 ${t}</h2><div class="scroll"><table class="tbl"><thead><tr>
      <th>币种</th><th>方向</th><th>市场</th><th class="r">数量</th><th class="r">入场价</th><th class="r">标记价</th><th class="r">止损</th><th class="r">止盈</th><th class="r">名义 USDT</th><th class="r">浮盈</th><th></th></tr></thead><tbody>
      ${ps.map((p) => {
        const dist = fin(p.mark_price) && p.mark_price > 0 ? (p.side === "long" ? (p.mark_price - p.stop_price) / p.mark_price : (p.stop_price - p.mark_price) / p.mark_price) : null;
        return `<tr><td>${symCell(p.symbol)}</td><td>${sideTag(p.side)}${p.halted ? ' <span class="tag warn">已暂停</span>' : ""}</td><td class="nw">${esc(MKT[p.market] || p.market)}</td>
          <td class="r num">${fp(p.qty)}</td><td class="r num">${fp(p.entry_price)}</td><td class="r num" data-px="${esc(p.symbol)}:${esc(p.market)}">${fp(p.mark_price)}</td>
          <td class="r num">${fp(p.stop_price)}<div class="muted2" style="font-size:.74rem">${dist == null ? "" : "距 " + pct(dist)}</div></td>
          <td class="r num">${p.tp_price == null ? "—" : fp(p.tp_price)}</td><td class="r num">${f2(p.notional)}</td>
          <td class="r num ${ud(p.upnl)}">${sgn(p.upnl)}<div style="font-size:.74rem">${fin(p.upnl_pct) ? spct(p.upnl_pct) : ""}</div></td>
          <td class="r"><button class="btn line sm" data-close="${esc(p.symbol)}">平仓</button></td></tr>`;
      }).join("")}</tbody></table></div>`;
  }

  function signals(b) {
    const sg = S.sig[b.id];
    const head = `<h2>信号与下一步 ${tip("信号", [["周期", (sg && sg.interval) || b.interval], ["计算于", (sg && sg.generated_at_sh) || "—"], ["组合波动率系数 k", sg && fin(sg.port_vol_k) ? f2(sg.port_vol_k, 2) : "—"],
      { h: "规则" }, "只用已收盘 K 线，下一个执行周期按最新标记价入场", "点一行打开该币的 K 线与信号详情", "「进出场」一列的叹号里是完整的入场 / 离场说明"])}</h2>`;
    if (!b.enabled && b.id !== "main") return head + `<div class="empty">机器人未启用：启用后才会计算信号</div>`;
    if (!sg) return head + `<div class="empty">正在计算信号…</div>`;
    if (sg.error) return head + `<div class="empty down">信号获取失败：${esc(sg.error)}</div>`;
    const rg = sg.btc_regime || {};
    return head + `${rg.n && rg.blocked ? `<div class="tags"><span class="tag warn">BTC 熊市过滤生效中：暂停新开多</span></div>` : ""}
      <div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>信号</th><th>状态</th><th class="r">收盘价</th><th class="r">止损</th><th class="r">目标名义</th><th>进出场</th></tr></thead><tbody>
      ${(sg.rows || []).map((r) => r.error && r.signal == null ? `<tr><td>${symCell(r.symbol)}</td><td colspan="6" class="down">${esc(r.error)}</td></tr>` :
        `<tr class="click" data-goto="${esc(r.symbol)}"><td>${symCell(r.symbol)}</td><td>${sideTag(r.side)}</td><td>${stateTag(r.state)}</td><td class="r num">${fp(r.bar_close)}</td><td class="r num">${fp(r.stop_price)}</td>
          <td class="r num">${fin(r.target_notional_usdt) ? f2(r.target_notional_usdt) : "—"}</td><td class="nw">${r.flow && fin(r.flow.score) ? `<span class="num ${ud(r.flow.score)}">主动量 ${sgn(r.flow.score, 2)}</span> ` : ""}${tip(`${Q.base(r.symbol)} 进出场`, [
            ["入场", esc(r.entry_timing || "—")], ["离场", esc(r.exit_timing || "—")], ["下次检查", esc(r.next_check_sh || "—")], r.warning ? { warn: esc(r.warning) } : null])}${r.warning ? ' <span class="tag warn">注意</span>' : ""}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function fills(b) {
    const fs = b.recent_fills || [];
    const L = { open: "开仓", close: "平仓", add: "加仓", reduce: "减仓", funding: "资金费" };
    if (!fs.length) return `<h2>最近成交与资金费</h2><div class="empty">还没有成交</div>`;
    return `<h2>最近成交与资金费<span class="sub"><a href="#/orders">全部 →</a></span></h2><div class="scroll"><table class="tbl"><thead><tr><th>时间</th><th>币种</th><th>动作</th><th class="r">价格</th><th class="r">名义</th><th class="r">手续费</th><th class="r">入账</th><th>原因</th></tr></thead><tbody>
      ${fs.map((f) => `<tr><td class="num nw">${shT(f.time, "short")}</td><td>${esc(Q.base(f.symbol))}</td>
        <td><span class="tag ${f.action === "funding" ? (f.realized_pnl_usdt >= 0 ? "up" : "down") : f.action === "open" || f.action === "add" ? "" : "gray"}">${esc(L[f.action] || f.action)}</span></td>
        <td class="r num">${fp(f.price)}</td><td class="r num">${f2(f.notional_usdt)}</td><td class="r num">${f2(f.fee_usdt, 4)}</td>
        <td class="r num ${ud(f.realized_pnl_usdt)}">${sgn(f.realized_pnl_usdt, 4)}</td><td class="muted ellip" title="${esc(f.reason)}">${esc(f.reason)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function gates(d) {
    const rs = d.live_block_reasons || [];
    return `<h2>实盘闸门 ${tip("实盘闸门", ["实盘只允许主策略；附加机器人永远只做纸面（同一账户里两套策略的仓位会互相抵消）", { h: "5 道闸门" }, "模式切到实盘", "实盘开关打开", "输入风险确认语", "启动时设置 QTW_ALLOW_LIVE_ORDERS=1", "交易所 API 密钥完整配置", { note: '切换实盘请到 <a href="#/settings">API 与实盘</a>' }])}<span class="sub">${d.live_gate_open ? "全部通过" : `${rs.length} 项未通过`}</span></h2>
      <div class="gate">${d.live_gate_open ? `<div class="g ok"><i>✓</i><span>5 道闸门全部通过：主策略会向交易所发真实订单（多空都在永续，1 倍）。</span></div>`
        : rs.map((r) => `<div class="g"><i>✕</i><span>${esc(r)}</span></div>`).join("")}</div>
`;
  }

  function paint(el) {
    const d = S.at, b = Q.bot(); if (!d || !b) return;
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#aHero", hero(d, b)); set("#aRt", realtime(d)); set("#aBots", bots(d)); set("#aExp", exposure(b, d));
    set("#aEqHead", eqHead(b)); set("#aPos", positions(b)); set("#aSig", signals(b)); set("#aFills", fills(b)); set("#aGates", gates(d));
    const data = Q.series(b.ledger);
    if (!eqChart || eqChart.bot !== b.id) { eqChart = Q.area($("#aEq", el), data, { empty: "账本还没有权益快照（第一个周期后出现）" }); if (eqChart) eqChart.bot = b.id; }
    else if (data.length > 1) eqChart.s.setData(data);
    bind(el, d, b); Q.paintPx(el);
  }

  function bind(el, d, b) {
    const on = !!d.worker.running;
    $("#swMain", el).onclick = () => Q.act(on ? "停止自动交易" : "启动自动交易", () => Q.api(`/api/worker/${on ? "stop" : "start"}`, { method: "POST" }), () => paint(el));
    $("#aRun", el).onclick = async (e) => { e.currentTarget.disabled = true; await Q.act("跑一轮", () => Q.api(`/api/cycle?${Q.botQ(b.id)}`, { method: "POST" }), () => { S.sigAt = {}; loadSig(el, true); }); };
    $("#aFlat", el).onclick = async () => { if (await Q.confirm("一键清仓", `按最新官方价平掉「${esc(b.name)}」的全部纸面持仓？自动交易不会关闭。`, "确认清仓", true)) Q.act("一键清仓", () => Q.api(`/api/paper/flatten?${Q.botQ(b.id)}`, { method: "POST" }), () => paint(el)); };
    $("#aKill", el).onclick = async () => { if (await Q.confirm("紧急停止", "关闭自动交易与实盘开关，并按最新官方价平掉<b>所有机器人</b>的全部持仓。", "紧急停止", true)) Q.act("紧急停止", () => Q.api("/api/kill", { method: "POST" }), () => paint(el)); };
    $$("[data-pick]", el).forEach((x) => {
      const pick = () => { if (S.bot === x.dataset.pick) return; S.bot = x.dataset.pick; localStorage.setItem("qtw.bot", S.bot); Q.refreshCore(); eqChart = null; Q.rerender(); };
      x.onclick = (e) => { if (!e.target.closest("[data-bot-sw]")) pick(); };
      x.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
    });
    $$("[data-bot-sw]", el).forEach((x) => (x.onclick = async (e) => {
      e.stopPropagation();
      const id = x.dataset.botSw, isOn = x.getAttribute("aria-checked") === "true";
      const bb = d.bots.find((x) => x.id === id) || {};
      if (!isOn && !(await Q.confirm(`启用「${bb.name || id}」`, bb.kind === "taker_flow"
        ? "多周期主动买卖量机器人：独立纸面资金、只做纸面，5 分钟决策一次。参数<b>没有经过长历史验证</b>，最近 30 天 Gate 官方数据回测为亏损（见「回测报告」）。确定启用？"
        : "它有独立的纸面资金，只做纸面，参数<b>没有经过长历史回测验证</b>（回测明显弱于 4h 主策略）。确定启用？", "启用"))) return;
      Q.act(isOn ? "停用机器人" : "启用机器人", () => Q.api(`/api/bots/${encodeURIComponent(id)}/${isOn ? "disable" : "enable"}`, { method: "POST" }), () => paint(el));
    }));
    $$("[data-close]", el).forEach((x) => (x.onclick = async () => {
      const s = x.dataset.close;
      if (await Q.confirm(`平仓 ${s}`, "按最新官方价市价平仓（按永续 taker 费率记账）。", "平仓", true)) Q.act(`平仓 ${s}`, () => Q.api(`/api/positions/${encodeURIComponent(s)}/close?${Q.botQ(b.id)}`, { method: "POST" }), () => paint(el));
    }));
    $$("[data-goto]", el).forEach((x) => (x.onclick = () => { S.marketSym = x.dataset.goto; location.hash = "#/market"; }));
  }

  async function loadSig(el, force) {
    const b = Q.bot(); if (!b || (!b.enabled && b.id !== "main")) return;
    await Q.signals(b.id, force);
    const x = $("#aSig", el); if (x && Q.bot() && Q.bot().id === b.id) { x.innerHTML = signals(b); bind(el, S.at, b); }
  }

  Q.pages.auto = {
    every: 5000,
    async render(el) {
      eqChart = null;
      el.innerHTML = `
        <div class="row"><section class="card hero w2" id="aHero" aria-label="自动交易总开关"></section><section class="card w1" id="aRt" aria-label="实时执行"></section></div>
        <div class="row"><section class="card wf" id="aBots" aria-label="机器人"></section></div>
        <div class="row"><section class="card w1" id="aExp" aria-label="多空敞口"></section>
          <section class="card w2" aria-label="权益曲线"><div id="aEqHead"></div><div class="chart sm" id="aEq"></div></section></div>
        <div class="row"><section class="card wf" id="aPos" aria-label="当前持仓"></section></div>
        <div class="row"><section class="card wf" id="aSig" aria-label="信号与下一步"></section></div>
        <div class="row"><section class="card w2" id="aFills" aria-label="最近成交"></section><section class="card w1" id="aGates" aria-label="实盘闸门"></section></div>`;
      if (!S.at) await Q.refreshCore();
      paint(el); loadSig(el, false);
    },
    async refresh(el) { paint(el); loadSig(el, false); },
    tick(el) { Q.paintPx(el); },
    destroy() { eqChart = null; },
  };
})();
