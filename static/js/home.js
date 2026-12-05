/* 总览：只回答三件事——赚了多少、手里拿着什么、行情怎么样。 */
(() => {
  "use strict";
  const { $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, symCell, sideTag, S } = Q;
  let dash = null, eq = null;

  function account(b) {
    const d = dash || {};
    return Q.head("账户", `${esc(Q.botShort(b))} · 模拟资金，起始 ${f2(b.starting_book ?? b.starting_equity, 0)} USDT`) + `
      <div style="display:flex;flex-wrap:wrap;gap:14px 36px;align-items:flex-end">
        <div class="kv"><span>现在总资金 USDT</span><strong class="big num">${f2(b.equity)}</strong></div>
        <div class="kv"><span>累计收益</span><strong class="num">${spct(b.total_return)}</strong></div>
        <div class="kv"><span>本周盈亏</span><strong class="num">${sgn(d.week && d.week.pnl)}</strong></div></div>`;
  }

  function now(at, b) {
    const w = at.worker, ps = b.positions || [];
    const L = ps.filter((p) => p.side === "long").length, Sh = ps.length - L;
    return Q.head("现在在做什么", "机器人当前的状态") + `<div class="say">
      <div><span>自动交易</span><b class="${w.running ? "up" : "down"}">${w.running ? `运行中${w.next_run_in_sec != null ? `，${w.next_run_in_sec} 秒后再检查` : ""}` : "已停止"}</b></div>
      <div><span>交易方式</span><b>${at.mode === "live" ? '<span class="down">实盘（真钱）</span>' : "模拟（不花真钱）"}</b></div>
      <div><span>持仓</span><b>${ps.length ? `${ps.length} 个（做多 ${L} · 做空 ${Sh}）` : "没有持仓"}</b></div>
      <div><span>持仓浮动盈亏</span><b class="num ${ud(b.unrealized)}">${sgn(b.unrealized)} USDT</b></div></div>
      <a class="btn line" href="#/auto" style="text-decoration:none;align-self:flex-start">去自动交易 →</a>`;
  }

  function positions(b) {
    const ps = b.positions || [];
    const head = Q.head("持仓", "现在手里的仓位，盈亏随行情实时变化", ps.length ? '<a href="#/orders">管理 →</a>' : "");
    if (!ps.length) return head + '<div class="empty">现在没有持仓</div>';
    return head + `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th class="r">现价</th><th class="r">盈亏 USDT</th><th class="r">盈亏 %</th></tr></thead><tbody>
      ${ps.map((p) => `<tr><td>${symCell(p.symbol)}</td><td>${sideTag(p.side)}</td><td class="r num" data-px="${esc(p.symbol)}:${esc(p.market)}">${fp(p.mark_price)}</td>
        <td class="r num ${ud(p.upnl)}">${sgn(p.upnl)}</td><td class="r num ${ud(p.upnl_pct)}">${fin(p.upnl_pct) ? spct(p.upnl_pct) : "—"}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function market() {
    const sg = S.sig[S.bot], rows = (sg && sg.rows) || [];
    const syms = rows.length ? rows.map((r) => r.symbol) : S.at.symbols;
    return Q.head("行情", "合约实时价格和系统的判断，点一行看 K 线") + `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th class="r">价格</th><th>判断</th></tr></thead><tbody>
      ${syms.map((sym) => { const r = rows.find((x) => x.symbol === sym) || {}; const q = Q.px(sym, "perp");
        return `<tr class="click" data-sym="${esc(sym)}"><td>${symCell(sym)}</td><td class="r num" data-px="${esc(sym)}:perp">${q ? fp(q.price, 7) : "—"}</td><td>${r.side ? sideTag(r.side) : "—"}</td></tr>`; }).join("")}</tbody></table></div>`;
  }

  function kpis(b) {
    const d = dash || {};
    const k = (label, val, cls = "") => `<div class="kpi"><span>${label}</span><b class="num ${cls}">${val}</b></div>`;
    return [k("已实现盈亏", sgn(b.realized_pnl), ud(b.realized_pnl)), k("最大回撤", pct(d.max_drawdown, 1), "down"),
      k("胜率", d.win_rate == null ? "—" : pct(d.win_rate, 0)), k("已完成交易", `${d.closed_trades ?? 0} 笔`)].join("");
  }

  function paint(el) {
    const b = Q.bot(); if (!b || !S.at) return;
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#hAcc", account(b)); set("#hNow", now(S.at, b)); set("#hKpis", kpis(b)); set("#hPos", positions(b)); set("#hMkt", market());
    const data = Q.series((dash && dash.ledger) || b.ledger);
    if (!eq) eq = Q.area($("#hEq", el), data, { onDark: true, static: true, empty: "运行一段时间后这里会出现资金曲线" });
    else if (data.length > 1) eq.s.setData(data);
    $$("[data-sym]", el).forEach((x) => (x.onclick = () => { S.marketSym = x.dataset.sym; location.hash = "#/market"; }));
    Q.paintPx(el);
  }

  async function load(el) {
    try { dash = await Q.api(`/api/dashboard?${Q.botQ()}`); } catch (_) { /* 下次再试 */ }
    const b = Q.bot();
    if (b && (b.enabled || b.id === "main")) await Q.signals(b.id);
    paint(el);
  }

  Q.pages.home = {
    every: 6000,
    async render(el) {
      eq = null; dash = null;
      el.innerHTML = `
        <div class="row"><section class="card hero w2"><div id="hAcc"></div><div class="chart sm" id="hEq"></div></section><section class="card w1" id="hNow"></section></div>
        <div class="kpis" id="hKpis"></div>
        <div class="row"><section class="card w2" id="hPos"></section><section class="card w1" id="hMkt"></section></div>`;
      if (!S.at) await Q.refreshCore();
      paint(el);
      await load(el);
    },
    refresh(el) { return load(el); },
    tick(el) { Q.paintPx(el); },
    destroy() { eq = null; },
  };
})();
