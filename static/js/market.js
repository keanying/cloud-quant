/* 行情：左边币种列表 + 系统判断，右边 K 线（实时更新）。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, coin, symCell, sideTag, stateTag, MKT, S } = Q;
  let chart = null, cs = null, lastBar = 0, loadedKey = "", liveAt = 0;
  const qvMap = new Map(); // K 线时间 → 成交额（USDT）
  let lastClosed = 0, formBusy = false, formAt = 0, resyncT = null, formBar = null, rolled = 0, tries = 0;
  const bar = (c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close });

  /** 把最后一根（还没收盘的）K 线更新成交易所的最新数据；进入新的一根时，稍后整段重对一次已收盘的 K 线。 */
  function applyForming(c, el) {
    if (!cs || !c || c.time < lastBar || ![c.open, c.high, c.low, c.close].every(fin)) return;
    if (c.time > lastBar && lastBar > lastClosed) { rolled = lastBar; tries = 0; clearTimeout(resyncT); resyncT = setTimeout(() => resync(el), 8000); }
    try { cs.update(bar(c)); formBar = bar(c); lastBar = c.time; if (c.qv != null) qvMap.set(c.time, c.qv); } catch (_) { /* 时间回退时忽略 */ }
  }

  /** 没有 WebSocket K 线推送的周期：每 3 秒向交易所要一次当前这根 K 线。 */
  async function pollForming(el) {
    if (!cs || formBusy || Date.now() - formAt < 2800 || Date.now() - liveAt < 10000) return;
    formBusy = true; formAt = Date.now();
    const key = loadedKey;
    try {
      const d = await Q.api(`/api/candles/forming?symbol=${encodeURIComponent(sel())}&interval=${iv()}&market=${mkt()}`);
      if (key === loadedKey) applyForming(d.candle, el);
    } catch (_) { /* 下次再试 */ } finally { formBusy = false; }
  }

  /** 新的一根开始后，用已收盘数据替换上一根（实时拼出来的可能差最后几秒）。 */
  async function resync(el) {
    const key = loadedKey;
    try {
      const d = await Q.api(`/api/candles?symbol=${encodeURIComponent(sel())}&market=${mkt()}&bars=400&interval=${iv()}&${Q.botQ()}`);
      if (key !== loadedKey || !cs || !d.candles.length) return;
      const closed = d.candles, last = closed[closed.length - 1].time;
      // 交易所刚收盘的那根还没发布：过一会儿再对，先保留实时拼出来的那根
      if (last < rolled) { if (++tries < 6) resyncT = setTimeout(() => resync(el), 15000); return; }
      closed.forEach((c) => qvMap.set(c.time, c.qv));
      const data = closed.map(bar);
      cs.setData(formBar && formBar.time > last ? [...data, formBar] : data);
      lastClosed = last; lastBar = Math.max(last, formBar && formBar.time > last ? formBar.time : 0);
    } catch (_) { /* 下次再试 */ }
  }
  const IVS = ["1m", "5m", "15m", "30m", "1h", "4h", "1d"];

  /** 当前机器人的币种：信号行 → 机器人自己的列表 → 全局列表，再加上手里还拿着的币。 */
  function symbols() {
    const sg = S.sig[S.bot] || {}, b = Q.bot() || {};
    const base = (sg.rows && sg.rows.length) ? sg.rows.map((r) => r.symbol) : (b.symbols && b.symbols.length ? b.symbols : (S.at ? S.at.symbols : []));
    return [...new Set([...base, ...(b.positions || []).map((p) => p.symbol)])];
  }
  const sel = () => { const l = symbols(); return l.includes(S.marketSym) ? S.marketSym : l[0] || "BTCUSDT"; };
  const mkt = () => S.marketMkt || "perp";
  const stratIv = () => (Q.bot() || {}).interval || "4h";
  const iv = () => (S.marketIv && S.marketIv[S.bot]) || stratIv();

  function list() {
    const sg = S.sig[S.bot] || {}, rows = sg.rows || [];
    const syms = symbols();
    return Q.head("币种", "点一个币，右边显示它的 K 线") + `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th class="r">价格</th><th>判断</th></tr></thead><tbody>
      ${syms.map((s) => { const r = rows.find((x) => x.symbol === s) || {}; const q = Q.px(s, "perp");
        return `<tr class="click ${s === sel() ? "sel" : ""}" data-sym="${esc(s)}" tabindex="0"><td>${symCell(s)}</td><td class="r num" data-px="${esc(s)}:perp">${q ? fp(q.price, 7) : fp(r.perp_close)}</td>
          <td>${r.side ? sideTag(r.side) : r.error ? '<span class="tag down">出错</span>' : "—"}</td></tr>`; }).join("")}</tbody></table></div>`;
  }

  function detail() {
    const sg = S.sig[S.bot] || {}, r = (sg.rows || []).find((x) => x.symbol === sel());
    const title = `系统怎么看 ${esc(Q.base(sel()))}`, cap = "每根 K 线收盘后重新判断一次";
    if (!r) return Q.head(title, cap) + `<div class="empty">${sg.error ? esc(sg.error) : "正在计算…"}</div>`;
    if (r.error && r.signal == null) return Q.head(title, cap) + `<div class="warnbox">${esc(r.error)}</div>`;
    const more = tip("技术细节", [
      ["K 线收盘", esc(r.as_of_sh || "—")], ["这个判断从", shT(r.signal_since, "short")],
      ...(r.flow ? [] : [["均线 快 / 慢", `${fp(r.sma_fast)} / ${fp(r.sma_slow)}`], r.trend_ma != null ? ["趋势线", fp(r.trend_ma)] : null]),
      ["ATR（平均波动）", fp(r.atr)], ["这笔最多亏", `${f2(r.risk_usdt)} USDT`],
      r.capped_by ? ["金额被什么限制", esc({ risk: "每笔风险", weight: "单币上限", gross: "总仓位上限", none: "—" }[r.capped_by] || r.capped_by)] : null,
      ["数据来源", esc(r.data_source || "—")]]);
    const why = [r.state === "flat" || r.state === "entry_pending" ? r.entry_timing : r.exit_timing].filter(Boolean)[0];
    return Q.head(title, cap, "", more) + `<div class="say">
        <div><span>判断</span><b>${sideTag(r.side)}</b></div>
        <div><span>现在</span><b>${stateTag(r.state)}</b></div>
        <div><span>${r.stop_source === "position" ? "止损价（碰到就平仓）" : "如果开仓，止损价"}</span><b class="num">${r.state === "flat" || !(r.stop_price > 0) ? "—" : fp(r.stop_price)}</b></div>
        <div><span>计划金额</span><b class="num">${r.state === "flat" || !fin(r.target_notional_usdt) ? "—" : `${f2(r.target_notional_usdt)} USDT`}</b></div>
        <div><span>下次检查</span><b class="num">${esc(r.next_check_sh || "—")}</b></div></div>
      ${why ? `<p class="muted" style="margin:0;font-size:.9rem">${esc(why)}</p>` : ""}
      ${r.warning ? `<div class="warnbox">${esc(r.warning)}</div>` : ""}
      ${r.flow ? `<details class="more"><summary>买卖力量（主动量策略的依据）</summary><div class="in">${flowBox(r.flow)}</div></details>` : ""}
      ${ratrBox()}`;
  }

  /** 实时波动（R-ATR）与风控：熔断状态、各周期实时 ATR、ρ、毫米级止损宽度、方案杠杆（仅参考）。 */
  let rt = { key: "", d: null, err: "" };
  function ratrBox() {
    const d = rt.key === `${S.bot}:${sel()}` ? rt.d : null;
    if (!d) return rt.err && rt.key === `${S.bot}:${sel()}` ? `<p class="muted2" style="font-size:.84rem;margin:0">实时波动暂时拿不到：${esc(rt.err)}</p>` : "";
    const x = d.ratr || {}, r = x.r || {}, px = x.price, lv = x.levels || [];
    const pc = (v) => (fin(v) && fin(px) && px > 0 ? `${((v / px) * 100).toFixed(3)}%` : "");
    const dir = (v) => (v > 0 ? '<span class="up">向上</span>' : v < 0 ? '<span class="down">向下</span>' : "—");
    const ms = x.mm_stop, lev = x.spec_leverage || {}, md = x.macro_dir || {};
    const status = !d.switches.breakers ? '<span class="tag gray">熔断已关闭</span>' : lv.length ? lv.map((y) => `<span class="tag warn" title="${esc(y.why)}">${esc(y.name)}</span>`).join(" ") : '<span class="tag up">正常，可以开仓</span>';
    const t = tip("实时波动怎么算", ["R-ATR = max(平滑后的真实波幅, 0.65 × 正在走的这根 K 线的波幅)：插针时不用等 K 线收盘就能反应",
      ["ρ_micro", "1 分钟实时波动 ÷ 15 分钟常态（换算到 1 分钟）。≈1 正常，> 2.8 视为插针，暂停开仓"],
      ["ρ_macro", "1 小时实时波动 ÷ 日线常态（换算到 1 小时）。> 1.5 波动放大，> 2.5 宏观冲击；打开动态仓位时按它缩小仓位"],
      ["毫米级止损", "0.6 × 5m R-ATR + 0.4 × √5 × 1m R-ATR，再乘 1.15；不小于 1.4 × 1m R-ATR 和双边手续费的 2 倍，不大于 1.6 × 15m R-ATR"],
      { warn: "「方案杠杆」是方案公式算出来的数（每笔风险 0.5%、BTC/ETH 上限 8 倍、其他 4 倍），仅供参考；本系统实际按策略止损距离在设置的上下限（默认 10–100 倍）之间选，见自动交易页持仓表。" }]);
    return `<details class="more" data-d="ratr" ${opened.has("ratr") ? "open" : ""}><summary>实时波动与风控</summary><div class="in">
      <div class="shield-bar">${status}${t}</div>
      <div class="list">${["1m", "5m", "15m", "1h", "1d"].map((k) => `<div class="it"><span>${k} 实时 ATR</span><b class="num">${fin(r[k]) ? fp(r[k]) : "—"} <small class="muted2">${pc(r[k])}</small></b></div>`).join("")}
        <div class="it"><span>ρ_micro（插针）</span><b class="num ${x.rho_micro > 2.8 ? "down" : ""}">${fin(x.rho_micro) ? x.rho_micro.toFixed(2) : "—"}</b></div>
        <div class="it"><span>ρ_macro（大周期波动）</span><b class="num ${x.rho_macro > 1.5 ? "down" : ""}">${fin(x.rho_macro) ? x.rho_macro.toFixed(2) : "—"}</b></div>
        <div class="it"><span>大周期方向（日线 / 小时线）</span><b>${dir(md["1d"])} / ${dir(md["1h"])}</b></div>
        <div class="it"><span>毫米级止损宽度</span><b class="num">${ms ? `${fp(ms.d_stop)} <small class="muted2">${pc(ms.d_stop)}</small>` : "—"}</b></div>
        <div class="it"><span>方案杠杆（按${x.side === "short" ? "做空" : "做多"}算，仅参考）</span><b class="num">${fin(lev.l_eff) ? `${lev.l_eff.toFixed(2)}× <small class="muted2">仅参考</small>` : "—"}</b></div></div></div></details>`;
  }
  const opened = new Set();
  async function loadRatr(el) {
    const key = `${S.bot}:${sel()}`;
    const row = ((S.sig[S.bot] || {}).rows || []).find((x) => x.symbol === sel()) || {};
    try { const d = await Q.api(`/api/shield?symbol=${encodeURIComponent(sel())}&ratr=1&side=${row.side === "short" ? "short" : "long"}&${Q.botQ()}`); if (key === `${S.bot}:${sel()}`) rt = { key, d, err: "" }; }
    catch (e) { rt = { key, d: null, err: e.message }; }
    if (key === `${S.bot}:${sel()}` && el.isConnected) paint(el);
  }

  /** 多周期主动买卖量：综合分刻度 + 8 个周期的热力格。 */
  function flowBox(f) {
    const pos = (v) => `${Math.max(0, Math.min(100, (v + 1) * 50))}%`;
    const col = (c) => c == null ? "#F3F2EE" : c >= 0 ? `rgba(62,122,85,${0.12 + 0.6 * Math.min(1, c)})` : `rgba(180,71,79,${0.12 + 0.6 * Math.min(1, -c)})`;
    const ink = (c) => c != null && Math.abs(c) > 0.55 ? "#fff" : "var(--ink)";
    return `<div class="list"><div class="it"><span>综合分（正 = 买方强，负 = 卖方强） ${tip("多周期主动买卖量", [
        ["综合分", fin(f.score) ? sgn(f.score, 3) : "—"], ["入场线", `±${f.entry}`], ["离场线", `${f.exit}`], ["周期一致度", `${pct(f.agree, 0)}（需 ≥ ${pct(f.min_agree, 0)}）`], ["可用周期", `${f.n_tfs} / ${f.tfs.length}（需 ≥ ${f.min_tfs}）`],
        { h: "公式" }, "每个周期：I = (主动买 − 主动卖) / (主动买 + 主动卖)，取最近若干个已收盘桶", "z = I 相对它自己过去 48 个桶的标准分，得分 c = clip(z/2, −1, 1)", "综合分 = 各周期 c 的加权平均",
        { h: "数据" }, esc(f.source), "10 分钟由两根 5 分钟合成；1 分钟由逐笔成交推送实时汇总", { warn: "研究显示主动买卖不平衡对下一根收益几乎没有预测力，这个机器人只做纸面。" }])}</span><b class="num ${ud(f.score)}">${fin(f.score) ? sgn(f.score, 2) : "—"}</b></div></div>
      <div class="gauge" aria-hidden="true"><s style="left:${pos(-f.entry)}"></s><s style="left:${pos(f.entry)}"></s>${fin(f.score) ? `<i style="left:${pos(f.score)}"></i>` : ""}</div>
      <div class="legend muted2"><span>主动卖</span><span>一致度 ${pct(f.agree, 0)} · ${f.n_tfs}/${f.tfs.length} 周期</span><span>主动买</span></div>
      <div class="flowgrid">${f.tfs.map((t) => `<div class="flowcell" style="background:${col(t.c)};color:${ink(t.c)}" title="${esc(t.error || "")}"><span>${esc(t.tf)}</span><b>${t.c == null ? "—" : sgn(t.c, 2)}</b>
        <span style="font-size:.7rem;opacity:.85">${t.imb == null ? esc(t.error ? "缺" : "") : `买占 ${pct((1 + t.imb) / 2, 0)}`}</span></div>`).join("")}</div>`;
  }

  async function loadChart(el, force = false) {
    const key = `${S.bot}|${sel()}|${mkt()}|${iv()}`;
    if (!force && key === loadedKey && chart) return;
    loadedKey = key;
    const box = $("#mChart", el);
    $("#mHead", el).innerHTML = head();
    bindHead(el);
    let d;
    try { d = await Q.api(`/api/candles?symbol=${encodeURIComponent(sel())}&market=${mkt()}&bars=400&interval=${iv()}&${Q.botQ()}`); }
    catch (e) { box.innerHTML = `<div class="ph">K 线获取失败：${esc(e.message)}</div>`; chart = null; return; }
    if (loadedKey !== key) return;
    box.innerHTML = "";
    chart = Q.chart(box); if (!chart) return;
    cs = chart.addCandlestickSeries({ upColor: "#3E7A55", downColor: "#B4474F", borderVisible: false, wickUpColor: "#3E7A55", wickDownColor: "#B4474F" });
    cs.setData(d.candles.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));
    lastBar = d.candles.length ? d.candles[d.candles.length - 1].time : 0;
    qvMap.clear(); d.candles.forEach((c) => qvMap.set(c.time, c.qv));
    lastClosed = lastBar; formBar = null; formAt = 0; pollForming(el);
    hoverBox(box, d.symbol, d.interval);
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
      d.interval !== d.strategy_interval ? `这个周期只看 K 线；均线和信号只画在策略周期 ${esc(d.strategy_interval)} 上（★）` : d.kind === "taker_flow" ? "箭头 = 主动量信号变化（多 / 空 / 平）" : `线：SMA${d.fast_ma} 快线（浅绿）、SMA${d.slow_ma} 慢线（黑）${d.trend_ma ? `、SMA${d.trend_ma} 趋势线（金色虚线）` : ""}`,
      "最后一根随官方推送实时更新", "虚线 = 入场价，红线 = 止损，绿线 = 止盈"])}`;
  }

  /** 成交额：$91.7万 / $3.25亿 */
  const money = (v) => (!fin(v) ? "—" : v >= 1e8 ? `$${(v / 1e8).toFixed(2)}亿` : v >= 1e4 ? `$${(v / 1e4).toFixed(1)}万` : `$${v.toFixed(0)}`);

  /** 鼠标移到 K 线上：显示这根的开高低收、涨跌额 / 幅、振幅、成交额。 */
  function hoverBox(box, symbol, interval) {
    const tipEl = document.createElement("div");
    tipEl.className = "ktip"; tipEl.setAttribute("aria-hidden", "true");
    box.appendChild(tipEl);
    chart.subscribeCrosshairMove((p) => {
      const c = p && p.time != null && p.point && p.seriesData ? p.seriesData.get(cs) : null;
      if (!c || !fin(c.open)) { tipEl.style.display = "none"; return; }
      const chg = c.close - c.open, pc = c.open ? chg / c.open : NaN, amp = c.open ? (c.high - c.low) / c.open : NaN;
      const cls = chg > 0 ? "up" : chg < 0 ? "down" : "";
      const row = (k, v, k2 = "") => `<div><span>${k}</span><b class="${k2}">${v}</b></div>`;
      tipEl.innerHTML = `<div class="kh">${esc(Q.base(symbol))} · ${esc(interval)} · ${shT(c.time, "short")}</div>
        ${row("开盘", fp(c.open))}${row("最高", fp(c.high))}${row("最低", fp(c.low))}${row("收盘", fp(c.close), cls)}
        ${row("涨跌额", `${chg > 0 ? "+" : ""}${fp(chg)}`, cls)}${row("涨跌幅", spct(pc), cls)}${row("振幅", fin(amp) ? `${(amp * 100).toFixed(2)}%` : "—")}
        ${row("成交额", money(qvMap.get(c.time)))}`;
      tipEl.style.display = "block";
      const w = tipEl.offsetWidth, h = tipEl.offsetHeight, W = box.clientWidth, H = box.clientHeight;
      let x = p.point.x + 16, y = p.point.y + 16;
      if (x + w > W - 60) x = p.point.x - w - 16;
      if (y + h > H - 24) y = Math.max(4, H - h - 24);
      tipEl.style.left = `${Math.max(4, x)}px`; tipEl.style.top = `${Math.max(4, y)}px`;
    });
  }

  function head() {
    const q = Q.px(sel(), mkt());
    return `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px">
      <span class="sym" style="font-size:1.25rem">${coin(sel(), "lg")}${esc(Q.base(sel()))}<span class="muted2" style="font-weight:400;font-size:.9rem">/USDT</span></span>
      <span class="num" style="font-size:1.5rem;font-weight:600" data-px="${esc(sel())}:${mkt()}">${q ? fp(q.price, 7) : "—"}</span>

      <div class="seg soft" role="group" aria-label="K 线周期" style="margin-left:auto">${IVS.map((v) => `<button type="button" data-iv="${v}" aria-pressed="${v === iv()}" title="${v === stratIv() ? "策略用的周期（显示均线和信号）" : "只看 K 线"}">${v}${v === stratIv() ? "<small> ★</small>" : ""}</button>`).join("")}</div>
      <div class="seg soft" role="group" aria-label="市场">${["perp", "spot"].map((m) => `<button type="button" data-mkt="${m}" aria-pressed="${m === mkt()}">${MKT[m]}</button>`).join("")}</div>
      <button class="btn line sm" id="mReload">刷新</button></div>`;
  }
  function bindHead(el) {
    $$("[data-mkt]", el).forEach((b) => (b.onclick = () => { S.marketMkt = b.dataset.mkt; loadChart(el, true); }));
    $$("[data-iv]", el).forEach((b) => (b.onclick = () => { S.marketIv = { ...(S.marketIv || {}), [S.bot]: b.dataset.iv }; loadChart(el, true); }));
    const r = $("#mReload", el); if (r) r.onclick = () => loadChart(el, true);
  }

  function paint(el) {
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#mList", list()); set("#mDetail", detail());
    $$("#mDetail details[data-d]", el).forEach((d) => (d.ontoggle = () => { d.open ? opened.add(d.dataset.d) : opened.delete(d.dataset.d); }));
    $$("#mList [data-sym]", el).forEach((tr) => {
      const go = () => { S.marketSym = tr.dataset.sym; paint(el); loadChart(el); loadRatr(el); };
      tr.onclick = go; tr.onkeydown = (e) => { if (e.key === "Enter") go(); };
    });
    Q.paintPx(el);
  }

  Q.pages.market = {
    every: 15000,
    async render(el) {
      chart = null; loadedKey = "";
      el.innerHTML = `<div class="row">
          <div class="w-side" style="display:flex;flex-direction:column;gap:var(--gap);min-width:0"><section class="card" id="mList" aria-label="币种"></section><section class="card" id="mDetail" aria-label="系统判断"></section></div>
          <section class="card w3" style="flex-basis:560px" aria-label="K 线"><div id="mHead"></div><div class="chart lg" id="mChart"><div class="ph">加载 K 线…</div></div><div class="muted2" id="mSrc" style="font-size:.78rem"></div></section></div>`;
      if (!S.at) await Q.refreshCore();
      paint(el);
      loadChart(el);
      Q.every(3000, () => pollForming(el));
      const b = Q.bot();
      loadRatr(el);
      if (b && (b.enabled || b.id === "main")) { await Q.signals(b.id); paint(el); }
      else { $("#mDetail", el).innerHTML = Q.head("系统判断") + '<div class="empty">这个机器人还没打开，打开后才会判断</div>'; }
    },
    async refresh(el) {
      const b = Q.bot(); if (b && (b.enabled || b.id === "main")) await Q.signals(b.id); paint(el); loadRatr(el);
      // 这个周期没有实时推送时，定时补上刚收盘的 K 线（不重建图表，缩放位置不变）
      if (cs && Date.now() - liveAt > 20000) {
        const key = loadedKey;
        try {
          const d = await Q.api(`/api/candles?symbol=${encodeURIComponent(sel())}&market=${mkt()}&bars=60&interval=${iv()}&${Q.botQ()}`);
          if (key !== loadedKey || !cs) return;
          d.candles.filter((c) => c.time >= lastBar).forEach((c) => { try { cs.update({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }); lastBar = c.time; qvMap.set(c.time, c.qv); } catch (_) { /* 忽略 */ } });
        } catch (_) { /* 下次再试 */ }
      }
    },
    tick(el, live) {
      Q.paintPx(el);
      if (!cs || mkt() !== "perp" && mkt() !== "spot") return;
      const f = live && live.forming && live.forming[`${iv()}:${sel()}:${mkt()}`];
      if (f && f.time >= lastBar && [f.open, f.high, f.low, f.close].every(fin)) { try { applyForming(f, el); liveAt = Date.now(); } catch (_) { /* 时间回退时忽略 */ } }
    },
    destroy() { chart = null; cs = null; clearTimeout(resyncT); },
  };
})();
