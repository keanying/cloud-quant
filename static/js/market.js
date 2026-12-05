/* 行情与信号：币种列表（实时价 + 信号状态）、K 线（SMA 快 / 慢 / 趋势线 + 交叉标记，实时更新）、信号详情、信号变化日志。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, coin, symCell, sideTag, stateTag, MKT, S } = Q;
  let chart = null, cs = null, lastBar = 0, loadedKey = "";

  const sel = () => S.marketSym || (S.at && S.at.symbols[0]) || "BTCUSDT";
  const mkt = () => S.marketMkt || "perp";

  function list() {
    const sg = S.sig[S.bot] || {}, rows = sg.rows || [];
    const syms = rows.length ? rows.map((r) => r.symbol) : (S.at ? S.at.symbols : []);
    return `<h2>币种 ${tip("币种列表", [["信号周期", esc(sg.interval || (Q.bot() || {}).interval || "—")], "永续价为官方推送的标记价", "点一行切换右侧 K 线与下方详情"])}</h2>
      <div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th class="r">永续价</th><th>信号</th><th>状态</th></tr></thead><tbody>
      ${syms.map((s) => { const r = rows.find((x) => x.symbol === s) || {}; const q = Q.px(s, "perp");
        return `<tr class="click ${s === sel() ? "sel" : ""}" data-sym="${esc(s)}" tabindex="0"><td>${symCell(s)}</td><td class="r num" data-px="${esc(s)}:perp">${q ? fp(q.price, 7) : fp(r.perp_close)}</td>
          <td>${r.side ? sideTag(r.side) : "—"}</td><td>${r.state ? stateTag(r.state) : r.error ? '<span class="tag down">错误</span>' : "—"}</td></tr>`; }).join("")}</tbody></table></div>`;
  }

  function detail() {
    const sg = S.sig[S.bot] || {}, r = (sg.rows || []).find((x) => x.symbol === sel());
    if (!r) return `<h2>信号详情</h2><div class="empty">${sg.error ? esc(sg.error) : "正在计算信号…"}</div>`;
    if (r.error && r.signal == null) return `<h2>信号详情 · ${esc(Q.base(r.symbol))}</h2><div class="warnbox">${esc(r.error)}</div>`;
    const it = (k, v) => `<div class="it"><span>${k}</span><b class="num">${v}</b></div>`;
    const more = tip(`${Q.base(r.symbol)} 信号明细`, [
      ["K 线收盘", esc(r.as_of_sh || "—")], ["信号起始", shT(r.signal_since, "short")], ["下次检查", esc(r.next_check_sh || "—")],
      ...(r.flow ? [] : [["SMA 快 / 慢", `${fp(r.sma_fast)} / ${fp(r.sma_slow)}`], r.trend_ma != null ? ["趋势线", fp(r.trend_ma)] : null]),
      ["ATR", fp(r.atr)], ["风险金额", `${f2(r.risk_usdt)} USDT`],
      r.capped_by ? ["仓位约束", esc({ risk: "单笔风险", weight: "单币权重", gross: "总敞口", none: "—" }[r.capped_by] || r.capped_by)] : null,
      ["单币波动率系数", fin(r.name_vol_mult) ? f2(r.name_vol_mult, 2) : "—"], ["数据来源", esc(r.data_source || "—")],
      { h: "入场" }, { p: esc(r.entry_timing || "—") }, { h: "离场" }, { p: esc(r.exit_timing || "—") }]);
    return `<h2>${coin(r.symbol)} ${esc(Q.base(r.symbol))} 信号 ${more}</h2>
      <div class="tags">${r.state === "flat" ? "" : sideTag(r.side)}${stateTag(r.state)}${r.trend_ok === false && !r.flow ? '<span class="tag gray">逆趋势</span>' : ""}${r.btc_regime_block_long ? '<span class="tag warn">BTC 熊市过滤</span>' : ""}</div>
      ${r.flow ? flowBox(r.flow) : ""}
      <div class="list">
        ${it("已收盘价", fp(r.bar_close))}
        ${it(r.stop_source === "position" ? "持仓止损" : "建议止损", fp(r.stop_price))}
        ${it("目标名义", `${f2(r.target_notional_usdt)} USDT · ${pct(r.target_weight, 1)}`)}</div>
      ${r.warning ? `<div class="warnbox">${esc(r.warning)}</div>` : ""}`;
  }

  /** 多周期主动买卖量：综合分刻度 + 8 个周期的热力格。 */
  function flowBox(f) {
    const pos = (v) => `${Math.max(0, Math.min(100, (v + 1) * 50))}%`;
    const col = (c) => c == null ? "#F3F2EE" : c >= 0 ? `rgba(62,122,85,${0.12 + 0.6 * Math.min(1, c)})` : `rgba(180,71,79,${0.12 + 0.6 * Math.min(1, -c)})`;
    const ink = (c) => c != null && Math.abs(c) > 0.55 ? "#fff" : "var(--ink)";
    return `<div class="list"><div class="it"><span>主动量综合分 ${tip("多周期主动买卖量", [
        ["综合分", fin(f.score) ? sgn(f.score, 3) : "—"], ["入场线", `±${f.entry}`], ["离场线", `${f.exit}`], ["周期一致度", `${pct(f.agree, 0)}（需 ≥ ${pct(f.min_agree, 0)}）`], ["可用周期", `${f.n_tfs} / ${f.tfs.length}（需 ≥ ${f.min_tfs}）`],
        { h: "公式" }, "每个周期：I = (主动买 − 主动卖) / (主动买 + 主动卖)，取最近若干个已收盘桶", "z = I 相对它自己过去 48 个桶的标准分，得分 c = clip(z/2, −1, 1)", "综合分 = 各周期 c 的加权平均",
        { h: "数据" }, esc(f.source), "10 分钟由两根 5 分钟合成；1 分钟由逐笔成交推送实时汇总", { warn: "研究显示主动买卖不平衡对下一根收益几乎没有预测力，这个机器人只做纸面。" }])}</span><b class="num ${ud(f.score)}">${fin(f.score) ? sgn(f.score, 2) : "—"}</b></div></div>
      <div class="gauge" aria-hidden="true"><s style="left:${pos(-f.entry)}"></s><s style="left:${pos(f.entry)}"></s>${fin(f.score) ? `<i style="left:${pos(f.score)}"></i>` : ""}</div>
      <div class="legend muted2"><span>主动卖</span><span>一致度 ${pct(f.agree, 0)} · ${f.n_tfs}/${f.tfs.length} 周期</span><span>主动买</span></div>
      <div class="flowgrid">${f.tfs.map((t) => `<div class="flowcell" style="background:${col(t.c)};color:${ink(t.c)}" title="${esc(t.error || "")}"><span>${esc(t.tf)}</span><b>${t.c == null ? "—" : sgn(t.c, 2)}</b>
        <span style="font-size:.7rem;opacity:.85">${t.imb == null ? esc(t.error ? "缺" : "") : `买占 ${pct((1 + t.imb) / 2, 0)}`}</span></div>`).join("")}</div>`;
  }

  function logBox() {
    const sg = S.sig[S.bot] || {}, rows = sg.signal_log || [];
    return `<h2>信号变化日志<span class="sub">最近 ${rows.length} 条</span></h2>${rows.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>时间</th><th>币种</th><th>K 线</th><th>变化</th><th>本周期动作</th></tr></thead><tbody>
      ${rows.map((r) => `<tr><td class="nw num">${esc(r.time_sh || "")}</td><td>${esc(Q.base(r.symbol))}</td><td class="nw num">${esc(r.bar_time_sh || "")}</td><td class="nw">${esc(r.old_cn)} → <b>${esc(r.new_cn)}</b></td><td class="muted">${esc(r.action || "—")}</td></tr>`).join("")}</tbody></table></div>` : '<div class="empty">还没有信号变化</div>'}`;
  }

  async function loadChart(el, force = false) {
    const key = `${S.bot}|${sel()}|${mkt()}`;
    if (!force && key === loadedKey && chart) return;
    loadedKey = key;
    const box = $("#mChart", el);
    $("#mHead", el).innerHTML = head();
    bindHead(el);
    let d;
    try { d = await Q.api(`/api/candles?symbol=${encodeURIComponent(sel())}&market=${mkt()}&bars=400&${Q.botQ()}`); }
    catch (e) { box.innerHTML = `<div class="ph">K 线获取失败：${esc(e.message)}</div>`; chart = null; return; }
    if (loadedKey !== key) return;
    box.innerHTML = "";
    chart = Q.chart(box); if (!chart) return;
    cs = chart.addCandlestickSeries({ upColor: "#3E7A55", downColor: "#B4474F", borderVisible: false, wickUpColor: "#3E7A55", wickDownColor: "#B4474F" });
    cs.setData(d.candles);
    lastBar = d.candles.length ? d.candles[d.candles.length - 1].time : 0;
    if (d.fast.length) chart.addLineSeries({ color: "#8FA897", lineWidth: 2, title: `SMA${d.fast_ma}`, priceLineVisible: false, lastValueVisible: false }).setData(d.fast);
    if (d.slow.length) chart.addLineSeries({ color: "#1F2421", lineWidth: 2, title: `SMA${d.slow_ma}`, priceLineVisible: false, lastValueVisible: false }).setData(d.slow);
    if (d.trend && d.trend.length) chart.addLineSeries({ color: "#C89B3C", lineWidth: 1, lineStyle: 2, title: `趋势 SMA${d.trend_ma}`, priceLineVisible: false, lastValueVisible: false }).setData(d.trend);
    cs.setMarkers((d.markers || []).map((m) => ({ time: m.time, position: m.signal > 0 ? "belowBar" : m.signal < 0 ? "aboveBar" : "inBar", color: m.signal > 0 ? "#3E7A55" : m.signal < 0 ? "#B4474F" : "#6A716C", shape: m.signal > 0 ? "arrowUp" : m.signal < 0 ? "arrowDown" : "circle", text: m.signal > 0 ? "多" : m.signal < 0 ? "空" : "平" })));
    const p = Q.bot() && Q.bot().positions.find((x) => x.symbol === sel());
    if (p) {
      cs.createPriceLine({ price: p.entry_price, color: "#55725F", lineWidth: 1, lineStyle: 2, title: "入场" });
      cs.createPriceLine({ price: p.stop_price, color: "#B4474F", lineWidth: 1, lineStyle: 0, title: "止损" });
      if (p.tp_price != null) cs.createPriceLine({ price: p.tp_price, color: "#3E7A55", lineWidth: 1, lineStyle: 0, title: "止盈" });
    }
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, d.candles.length - 160), to: d.candles.length + 3 });
    $("#mSrc", el).innerHTML = `${esc((d.venue || "").toUpperCase())} · ${esc(MKT[d.market])} · ${esc(d.interval)} ${tip("K 线", [["数据来源", esc(d.data_source || "—")], ["拉取于", shT(d.fetched_at, "short")],
      d.kind === "taker_flow" ? "箭头 = 主动量信号变化（多 / 空 / 平）" : `线：SMA${d.fast_ma} 快线（浅绿）、SMA${d.slow_ma} 慢线（黑）${d.trend_ma ? `、SMA${d.trend_ma} 趋势线（金色虚线）` : ""}`,
      "最后一根随官方推送实时更新", "虚线 = 入场价，红线 = 止损，绿线 = 止盈"])}`;
  }

  function head() {
    const q = Q.px(sel(), mkt());
    return `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px">
      <span class="sym" style="font-size:1.25rem">${coin(sel(), "lg")}${esc(Q.base(sel()))}<span class="muted2" style="font-weight:400;font-size:.9rem">/USDT</span></span>
      <span class="num" style="font-size:1.5rem;font-weight:600" data-px="${esc(sel())}:${mkt()}">${q ? fp(q.price, 7) : "—"}</span>

      <div class="seg soft" role="group" aria-label="市场" style="margin-left:auto">${["perp", "spot"].map((m) => `<button type="button" data-mkt="${m}" aria-pressed="${m === mkt()}">${MKT[m]}</button>`).join("")}</div>
      <button class="btn line sm" id="mReload">刷新 K 线</button></div>`;
  }
  function bindHead(el) {
    $$("[data-mkt]", el).forEach((b) => (b.onclick = () => { S.marketMkt = b.dataset.mkt; loadChart(el, true); }));
    const r = $("#mReload", el); if (r) r.onclick = () => loadChart(el, true);
  }

  function paint(el) {
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#mList", list()); set("#mDetail", detail()); set("#mLog", logBox());
    $$("#mList [data-sym]", el).forEach((tr) => {
      const go = () => { S.marketSym = tr.dataset.sym; paint(el); loadChart(el); };
      tr.onclick = go; tr.onkeydown = (e) => { if (e.key === "Enter") go(); };
    });
    Q.paintPx(el);
  }

  Q.pages.market = {
    every: 15000,
    async render(el) {
      chart = null; loadedKey = "";
      el.innerHTML = `<div class="row">
          <section class="card w-side" id="mList" aria-label="币种列表"></section>
          <section class="card w3" aria-label="K 线"><div id="mHead"></div><div class="chart lg" id="mChart"><div class="ph">加载 K 线…</div></div><div class="muted2" id="mSrc" style="font-size:.78rem"></div></section></div>
        <div class="row"><section class="card w1" id="mDetail" aria-label="信号详情"></section><section class="card w2" id="mLog" aria-label="信号变化日志"></section></div>`;
      if (!S.at) await Q.refreshCore();
      paint(el);
      loadChart(el);
      const b = Q.bot();
      if (b && (b.enabled || b.id === "main")) { await Q.signals(b.id); paint(el); }
      else { $("#mDetail", el).innerHTML = '<h2>信号详情</h2><div class="empty">该机器人未启用，不计算信号</div>'; }
    },
    async refresh(el) { const b = Q.bot(); if (b && (b.enabled || b.id === "main")) await Q.signals(b.id); paint(el); },
    tick(el, live) {
      Q.paintPx(el);
      if (!cs || mkt() !== "perp" && mkt() !== "spot") return;
      const b = Q.bot(); const f = live && live.forming && live.forming[`${b ? b.interval : ""}:${sel()}:${mkt()}`];
      if (f && f.time >= lastBar && [f.open, f.high, f.low, f.close].every(fin)) { try { cs.update({ time: f.time, open: f.open, high: f.high, low: f.low, close: f.close }); lastBar = f.time; } catch (_) { /* 时间回退时忽略 */ } }
    },
    destroy() { chart = null; cs = null; },
  };
})();
