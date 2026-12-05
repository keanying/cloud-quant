/* 持仓与成交：持仓（平仓 / 暂停 / 恢复 / 一键清仓）、开平配对的交易、成交流水（含资金费）、下单路由日志。 */
(() => {
  "use strict";
  const { $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, symCell, sideTag, MKT, S } = Q;
  const TABS = [["pos", "持仓"], ["trades", "交易记录"], ["fills", "成交与资金费"], ["orders", "路由日志"]];
  const ACT = { open: "开仓", close: "平仓", add: "加仓", reduce: "减仓", funding: "资金费" };
  let tab = "pos", data = {}, filt = "";

  function posTbl(b) {
    const ps = b.positions || [];
    if (!ps.length) return '<div class="empty">当前空仓。自动交易会在信号出现后、下一根 K 线开盘时入场。</div>';
    return `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th>市场</th><th class="r">数量</th><th class="r">入场价</th><th>入场时间</th><th class="r">标记价</th><th class="r">止损</th><th class="r">止盈</th><th class="r">名义</th><th class="r">浮盈</th><th></th></tr></thead><tbody>
      ${ps.map((p) => `<tr><td>${symCell(p.symbol)}${p.halted ? ' <span class="tag warn">已暂停</span>' : ""}</td><td>${sideTag(p.side)}</td><td class="muted nw">${esc(MKT[p.market] || p.market)}</td>
        <td class="r num">${fp(p.qty)}</td><td class="r num">${fp(p.entry_price)}</td><td class="nw num">${shT(p.entry_time, "short")}</td>
        <td class="r num" data-px="${esc(p.symbol)}:${esc(p.market)}">${fp(p.mark_price)}</td><td class="r num down">${fp(p.stop_price)}</td><td class="r num up">${fp(p.tp_price)}</td>
        <td class="r num">${f2(p.notional)}</td><td class="r num ${ud(p.upnl)}">${sgn(p.upnl)}<br><small>${fin(p.upnl_pct) ? spct(p.upnl_pct) : ""}</small></td>
        <td class="nw"><div class="btns" style="gap:6px;flex-wrap:nowrap"><button class="btn danger-line sm" data-close="${esc(p.symbol)}">平仓</button>
          <button class="btn line sm" data-halt="${esc(p.symbol)}" data-on="${p.halted ? 0 : 1}" title="暂停后自动交易不再对该币开新仓 / 调仓，止损仍生效">${p.halted ? "恢复" : "暂停"}</button></div></td></tr>`).join("")}</tbody></table></div>`;
  }

  function tradesTbl(rows) {
    if (!rows.length) return '<div class="empty">还没有交易</div>';
    return `<div class="scroll"><table class="tbl"><thead><tr><th>#</th><th>币种</th><th>方向</th><th>入场</th><th class="r">入场价</th><th>离场</th><th class="r">离场价</th><th>离场原因</th><th class="r">手续费</th><th class="r">资金费</th><th class="r">净盈亏</th><th class="r">收益</th></tr></thead><tbody>
      ${rows.map((t) => `<tr><td class="muted2 num">${esc(t.trade_id)}</td><td>${symCell(t.symbol)}</td><td>${sideTag(t.side)}</td><td class="nw num">${shT(t.entry_time, "short")}</td><td class="r num">${fp(t.entry_price)}</td>
        <td class="nw num">${t.status === "open" ? '<span class="tag">持仓中</span>' : shT(t.exit_time, "short")}</td><td class="r num">${t.status === "open" ? `<span class="muted2">${fp(t.mark_price)}</span>` : fp(t.exit_price)}</td>
        <td class="ellip" title="${esc(t.exit_reason)}">${esc(t.exit_reason || (t.status === "open" ? "浮动" : "—"))}${t.resizes ? ` <span class="tag gray">调仓 ${t.resizes}</span>` : ""}</td>
        <td class="r num">${f2(t.fee_usdt, 4)}</td><td class="r num ${ud(t.funding_usdt)}">${t.funding_usdt ? sgn(t.funding_usdt, 4) : "—"}</td>
        <td class="r num ${ud(t.pnl_usdt)}">${sgn(t.pnl_usdt)}</td><td class="r num ${ud(t.pnl_pct)}">${spct(t.pnl_pct)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function fillsTbl(rows) {
    if (filt) rows = rows.filter((f) => (filt === "funding" ? f.action === "funding" : f.action !== "funding"));
    if (!rows.length) return '<div class="empty">没有记录</div>';
    return `<div class="scroll"><table class="tbl"><thead><tr><th>时间</th><th>币种</th><th>动作</th><th>方向</th><th class="r">数量</th><th class="r">价格</th><th class="r">名义</th><th class="r">手续费</th><th class="r">已实现</th><th>原因</th><th>价格来源</th></tr></thead><tbody>
      ${rows.slice(0, 500).map((f) => `<tr><td class="nw num">${shT(f.time, "short")}</td><td>${symCell(f.symbol)}</td><td><span class="tag ${f.action === "funding" ? "warn" : f.action === "open" || f.action === "add" ? "" : "gray"}">${esc(ACT[f.action] || f.action)}</span></td>
        <td class="nw">${f.side === "buy" ? '<span class="up">买</span>' : f.side === "sell" ? '<span class="down">卖</span>' : esc(f.side || "")}</td>
        <td class="r num">${f.action === "funding" ? "—" : fp(f.qty)}</td><td class="r num">${f.action === "funding" ? `<small>${pct(f.price, 4)}</small>` : fp(f.price)}</td><td class="r num">${f2(f.notional_usdt)}</td><td class="r num">${f2(f.fee_usdt, 4)}</td>
        <td class="r num ${ud(f.realized_pnl_usdt)}">${sgn(f.realized_pnl_usdt, 4)}</td><td class="ellip" title="${esc(f.reason)}">${esc(f.reason)}</td><td class="muted2 nw" style="font-size:.78rem">${esc(f.price_kind || "")} ${esc(f.venue || "")}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function ordersTbl(rows) {
    if (!rows.length) return '<div class="empty">没有路由记录</div>';
    return `<div class="scroll"><table class="tbl"><thead><tr><th>时间</th><th>模式</th><th>交易所</th><th>币种</th><th>市场</th><th>动作</th><th class="r">数量</th><th class="r">参考价</th><th>状态</th><th>详情</th></tr></thead><tbody>
      ${rows.map((o) => `<tr><td class="nw num">${shT(o.time, "short")}</td><td>${o.mode === "live" ? '<span class="tag down">实盘</span>' : '<span class="tag gray">纸面</span>'}</td><td>${esc((o.venue || "").toUpperCase())}</td>
        <td>${esc(Q.base(o.symbol))}</td><td class="muted nw">${esc(MKT[o.market] || o.market || "")}</td><td class="nw">${esc(o.action)}</td><td class="r num">${fp(o.qty)}</td><td class="r num">${fp(o.ref_price)}</td>
        <td><span class="tag ${/fail|error|reject/i.test(o.status) ? "down" : /ok|filled|paper/i.test(o.status) ? "up" : "gray"}">${esc(o.status)}</span></td><td class="ellip" title="${esc(o.detail)}">${esc(o.detail || "")}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function body() {
    const b = Q.bot(); if (!b) return "";
    if (tab === "pos") return posTbl(b);
    if (!data[tab]) return '<div class="empty">加载中…</div>';
    if (tab === "trades") return tradesTbl(data.trades);
    if (tab === "fills") return `<div class="seg soft" role="group" aria-label="筛选" style="align-self:flex-start">${[["", "全部"], ["trade", "成交"], ["funding", "资金费"]].map(([v, l]) => `<button type="button" data-f="${v}" aria-pressed="${filt === v}">${l}</button>`).join("")}</div>${fillsTbl(data.fills)}`;
    return ordersTbl(data.orders);
  }

  function summary(b) {
    const tr = data.trades || [], cl = tr.filter((t) => t.status === "closed"), w = cl.filter((t) => t.pnl_usdt > 0);
    const k = (l, v, c = "") => `<div class="kpi"><span>${l}</span><b class="num ${c}">${v}</b></div>`;
    return [k("权益", f2(b.equity)), k("持仓数", (b.positions || []).length), k("已实现盈亏", sgn(b.realized_pnl), ud(b.realized_pnl)), k("浮动盈亏", sgn(b.unrealized), ud(b.unrealized)),
      k("已平仓", cl.length), k("胜率", cl.length ? pct(w.length / cl.length, 0) : "—"), k("资金费合计", sgn(b.funding_total, 4), ud(b.funding_total))].join("");
  }

  async function load() {
    const q = Q.botQ();
    if (tab === "trades" || !data.trades) try { data.trades = await Q.api(`/api/trades?${q}`); } catch (e) { data.trades = []; }
    if (tab === "fills") try { data.fills = await Q.api(`/api/fills?${q}`); } catch (e) { data.fills = []; }
    if (tab === "orders") try { data.orders = await Q.api(`/api/orders?${q}`); } catch (e) { data.orders = []; }
  }

  function paint(el) {
    const b = Q.bot(); if (!b) return;
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#oKpis", summary(b)); set("#oBody", body());
    $$("#oTabs [data-tab]", el).forEach((t) => t.setAttribute("aria-selected", t.dataset.tab === tab));
    $$("[data-f]", el).forEach((x) => (x.onclick = () => { filt = x.dataset.f; paint(el); }));
    $$("[data-close]", el).forEach((x) => (x.onclick = async () => {
      if (!(await Q.confirm(`平掉 ${Q.base(x.dataset.close)}？`, "按交易所官方最新价以纸面市价平仓（实盘仅在 5 道闸门全开时发减仓单）。平仓后该币在信号改变前不会再开同向仓。", "平仓", true))) return;
      Q.act("平仓", () => Q.api(`/api/positions/${x.dataset.close}/close?${Q.botQ()}`, { method: "POST" }), () => { data = {}; Q.rerender(); });
    }));
    $$("[data-halt]", el).forEach((x) => (x.onclick = () => Q.act(x.dataset.on === "1" ? "暂停" : "恢复", () => Q.api(`/api/positions/${x.dataset.halt}/${x.dataset.on === "1" ? "halt" : "resume"}?${Q.botQ()}`, { method: "POST" }))));
    Q.paintPx(el);
  }

  Q.pages.orders = {
    every: 8000,
    async render(el) {
      data = {};
      const b = Q.bot();
      el.innerHTML = `<div class="kpis" id="oKpis"></div>
        <section class="card"><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between">
          <div class="tabs" id="oTabs" role="tablist">${TABS.map(([id, l]) => `<button role="tab" data-tab="${id}" aria-selected="${id === tab}">${l}</button>`).join("")}</div>
          <div class="btns">${S.bot === "main" ? ["paper_trades", "paper_fills", "paper_orders", "paper_ledger"].map((n) => `<a class="btn line sm" href="/api/export/${n}.csv" download>${n.replace("paper_", "")}.csv</a>`).join("") : ""}
            <button class="btn danger-line sm" id="oFlat">一键清仓</button></div></div>
          <div id="oBody" style="display:flex;flex-direction:column;gap:10px"></div></section>`;
      if (!S.at) await Q.refreshCore();
      $$("#oTabs [data-tab]", el).forEach((t) => (t.onclick = async () => { tab = t.dataset.tab; paint(el); await load(); paint(el); }));
      $("#oFlat", el).onclick = async () => {
        if (!(await Q.confirm("一键清仓？", `按官方最新价平掉「${esc((Q.bot() || {}).name || "")}」全部持仓。自动交易不会关闭，下一根 K 线若信号仍在会重新入场。`, "全部平仓", true))) return;
        Q.act("一键清仓", () => Q.api(`/api/paper/flatten?${Q.botQ()}`, { method: "POST" }), () => { data = {}; Q.rerender(); });
      };
      paint(el); await load(); paint(el);
    },
    async refresh(el) { await load(); paint(el); },
    tick(el) { Q.paintPx(el); },
  };
})();
