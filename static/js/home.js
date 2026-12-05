/* 首页：账户总览、运行状态、关键指标、行情速览、持仓、最新动态。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, ago, coin, symCell, sideTag, stateTag, S } = Q;
  let dash = null, eq = null;

  function hero(b) {
    const d = dash || {};
    return `<div style="display:flex;flex-wrap:wrap;gap:16px 28px;align-items:flex-end;justify-content:space-between">
        <div class="kv"><span style="display:flex;align-items:center;gap:8px">${esc(b.name)} · 纸面权益 USDT ${tip("账户", [["起始资金", `${f2(b.starting_book ?? b.starting_equity, 0)} USDT`], ["累计盈亏", `${sgn((b.equity || 0) - (b.starting_book || 0))} USDT`], ["已实现", `${sgn(b.realized_pnl)} USDT`], { note: "权益 = 已实现 + 持仓浮动盈亏，标记价来自官方行情。" }])}</span><strong class="big num">${f2(b.equity)}</strong>
          <span class="num">${spct(b.total_return)}</span></div>
        <div class="kvs">
          <div class="kv"><span>本周盈亏</span><strong class="num">${sgn(d.week && d.week.pnl)}</strong></div>
          <div class="kv"><span>浮动盈亏</span><strong class="num">${sgn(b.unrealized)}</strong></div>
          <div class="kv"><span>持仓</span><strong class="num">${(b.positions || []).length}</strong></div></div></div>`;
  }

  function status(at) {
    const w = at.worker, rs = at.live_block_reasons || [], rt = at.realtime || {}, lv = S.live || {}, st = lv.stream || {};
    return `<h2>运行状态 ${tip("运行状态", [["执行市场", "多空都走 USDT 永续 · 1 倍"], ["上次周期", esc(w.last_run_sh || "—")], ["行情", `${esc(at.venue.toUpperCase())} · ${st.quotes_ws_fresh ?? rt.quotes_ws_fresh ?? 0} 路实时`],
        ["实时止损", rt.tick_stops && rt.tick_watcher && rt.tick_watcher.running ? "开启" : "关闭"], ["实盘闸门", at.live_gate_open ? "全部通过" : `${5 - Math.min(5, rs.length)} / 5 通过`]])}</h2><div class="list">
      <div class="it"><span>自动交易</span><b class="${w.running ? "up" : "down"}">${w.running ? "运行中" : "已停止"}</b></div>
      <div class="it"><span>交易模式</span><b>${at.mode === "live" ? '<span class="down">实盘</span>' : "纸面模拟"}</b></div>
      <div class="it"><span>下次周期</span><b class="num">${w.next_run_in_sec == null ? "—" : `${w.next_run_in_sec} 秒后`}</b></div>
      <div class="it"><span>机器人</span><b>${at.bots.filter((x) => x.enabled).length} / ${at.bots.length} 启用</b></div></div>
      ${w.last_error ? `<div class="warnbox">上一轮出错：${esc(w.last_error)}</div>` : ""}`;
  }

  function kpis(b) {
    const d = dash || {};
    const eqv = b.equity || 0, g = (b.long_notional || 0) + (b.short_notional || 0);
    const k = (label, val, cls = "", small = "") => `<div class="kpi"><span style="display:flex;align-items:center;gap:6px">${label}${small ? tip(label, small) : ""}</span><b class="num ${cls}">${val}</b></div>`;
    return [
      k("可用资金", f2(d.cash_free), ud(d.cash_free), "权益 − 持仓占用"),
      k("总敞口", eqv ? pct(g / eqv, 1) : "—", "", `上限 ${pct(S.at.risk.max_gross_exposure, 0)}`),
      k("多头名义", f2(b.long_notional), "up", "USDT"),
      k("空头名义", f2(b.short_notional), "down", "USDT"),
      k("已实现盈亏", sgn(b.realized_pnl), ud(b.realized_pnl), "含手续费与资金费"),
      k("最大回撤", pct(d.max_drawdown, 1), "down", "纸面账本"),
      k("胜率", d.win_rate == null ? "—" : pct(d.win_rate, 0), "", `已平仓 ${d.closed_trades ?? 0} 笔`),
      k("资金费合计", sgn(b.funding_total, 4), ud(b.funding_total), "收为正、付为负"),
    ].join("");
  }

  function tiles() {
    const sg = S.sig[S.bot], rows = (sg && sg.rows) || [];
    const syms = rows.length ? rows.map((r) => r.symbol) : S.at.symbols;
    return syms.map((sym) => {
      const r = rows.find((x) => x.symbol === sym) || {};
      const q = Q.px(sym, "perp");
      const ch = q && fin(r.bar_close) && r.bar_close > 0 ? q.price / r.bar_close - 1 : null;
      return `<button class="tile" data-sym="${esc(sym)}" title="打开 ${esc(sym)} K 线与信号">
        <div style="display:flex;align-items:center;gap:8px">${coin(sym)}<b>${esc(Q.base(sym))}</b><span style="margin-left:auto">${r.side ? sideTag(r.side) : ""}</span></div>
        <div class="px num" data-px="${esc(sym)}:perp">${q ? fp(q.price, 7) : "—"}</div>
        <div style="display:flex;justify-content:space-between;gap:6px;font-size:.78rem"><span class="num ${ud(ch)}">${ch == null ? "—" : spct(ch)}</span>${r.state ? stateTag(r.state) : ""}</div></button>`;
    }).join("");
  }

  function posList(b) {
    const ps = b.positions || [];
    if (!ps.length) return `<h2>持仓</h2><div class="empty">当前空仓</div>`;
    return `<h2>持仓<span class="sub"><a href="#/orders">管理 →</a></span></h2><div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th class="r">入场价</th><th class="r">标记价</th><th class="r">止损</th><th class="r">名义</th><th class="r">浮盈</th></tr></thead><tbody>
      ${ps.map((p) => `<tr><td>${symCell(p.symbol)}</td><td>${sideTag(p.side)}</td><td class="r num">${fp(p.entry_price)}</td><td class="r num" data-px="${esc(p.symbol)}:${esc(p.market)}">${fp(p.mark_price)}</td>
        <td class="r num">${fp(p.stop_price)}</td><td class="r num">${f2(p.notional)}</td><td class="r num ${ud(p.upnl)}">${sgn(p.upnl)} <span style="font-size:.76rem">${fin(p.upnl_pct) ? spct(p.upnl_pct) : ""}</span></td></tr>`).join("")}</tbody></table></div>`;
  }

  function feed(b) {
    const sg = S.sig[S.bot] || {}, log = (sg.signal_log || []).slice(0, 8);
    const fl = (b.recent_fills || []).slice(0, 10);
    const L = { open: "开仓", close: "平仓", add: "加仓", reduce: "减仓", funding: "资金费" };
    const items = [
      ...fl.map((f) => ({ t: f.time, h: `<b>${esc(Q.base(f.symbol))}</b> ${esc(L[f.action] || f.action)} · ${esc(f.reason)} <span class="num ${ud(f.realized_pnl_usdt)}">${sgn(f.realized_pnl_usdt, 2)}</span>` })),
      ...log.map((r) => ({ t: r.time, h: `<b>${esc(Q.base(r.symbol))}</b> 信号 ${esc(r.old_cn)} → ${esc(r.new_cn)}${r.action ? ` · ${esc(r.action)}` : ""}` })),
    ].sort((a, b2) => String(b2.t).localeCompare(String(a.t))).slice(0, 12);
    return `<h2>最新动态</h2>${items.length ? `<div class="feed" style="max-height:420px">${items.map((x) => `<div class="ev"><time>${shT(x.t, "short")}</time><span>${x.h}</span></div>`).join("")}</div>` : '<div class="empty">还没有成交或信号变化</div>'}`;
  }

  function paint(el) {
    const b = Q.bot(); if (!b) return;
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#hHeroTxt", hero(b));
    set("#hStatus", status(S.at)); set("#hKpis", kpis(b)); set("#hTiles", tiles()); set("#hPos", posList(b)); set("#hFeed", feed(b));
    const data = Q.series((dash && dash.ledger) || b.ledger);
    if (!eq) eq = Q.area($("#hEq", el), data, { onDark: true, static: true, empty: "第一个周期后出现权益曲线" });
    else if (data.length > 1) eq.s.setData(data);
    $$("[data-sym]", el).forEach((x) => (x.onclick = () => { S.marketSym = x.dataset.sym; location.hash = "#/market"; }));
    Q.paintPx(el);
  }

  async function load(el, force) {
    try { dash = await Q.api(`/api/dashboard?${Q.botQ()}`); } catch (_) { /* 下次再试 */ }
    const b = Q.bot();
    if (b && (b.enabled || b.id === "main")) await Q.signals(b.id, force);
    paint(el);
  }

  Q.pages.home = {
    every: 6000,
    async render(el) {
      eq = null; dash = null;
      el.innerHTML = `
        <div class="row"><section class="card hero w2" aria-label="账户总览"><div id="hHeroTxt"></div><div class="chart sm" id="hEq"></div>
          <div class="btns"><a class="btn white" href="#/auto" style="text-decoration:none">进入量化自动交易</a><a class="btn ghost" href="#/market" style="text-decoration:none">看行情与信号</a></div></section><section class="card w1" id="hStatus" aria-label="运行状态"></section></div>
        <div class="kpis" id="hKpis" aria-label="关键指标"></div>
        <div class="row"><section class="card wf" aria-label="行情速览"><h2>行情速览 ${tip("行情速览", ["USDT 永续标记价，官方公共推送实时更新", "涨跌幅对比上一根已收盘 K 线", "点击卡片查看 K 线与信号"])}</h2><div class="tiles" id="hTiles"></div></section></div>
        <div class="row"><section class="card w2" id="hPos" aria-label="持仓"></section><section class="card w1" id="hFeed" aria-label="最新动态"></section></div>`;
      if (!S.at) await Q.refreshCore();
      if (S.at) paint(el);
      await load(el, false);
    },
    refresh(el) { return load(el, false); },
    tick(el) { Q.paintPx(el); const s = $("#hStatus", el); if (s && S.at) { const h = status(S.at); if (s._h !== h) { s.innerHTML = h; s._h = h; } } },
    destroy() { eq = null; },
  };
})();
