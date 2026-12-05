/* 回测：上面选参数（常用的直接显示，其余收在「更多参数」），下面看结果：4 个数字 + 资金曲线 + 每笔交易。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, symCell, sideTag, S } = Q;
  let last = null, running = false;

  // [字段, 名称, 类型, 说明或选项]；MAIN 直接显示，其余收在「更多参数」里
  const MAIN = [
    ["interval", "K 线周期", "select", ["1h", "4h", "1d"]],
    ["bars", "测试多长", "number", "K 线根数，300–5000；4h × 1500 ≈ 250 天"],
  ];
  const MORE = [
    ["exec_market", "下单方式", "select", [["perp", "多空都用永续合约"], ["split", "旧版：做多买现货 / 做空用永续"]]],
    ["fast_ma", "快均线", "number", "几根 K 线的平均价"], ["slow_ma", "慢均线", "number", "快线上穿慢线做多，下穿做空"],
    ["trend_ma", "趋势线", "number", "只顺着它的方向开仓；0 = 不用"], ["atr_stop_mult", "止损距离", "number", "几倍平均波动（ATR）"],
    ["confirm_bars", "确认根数", "number", "信号持续几根才动手"], ["btc_regime_ma", "BTC 走弱不做多", "number", "BTC 在这条均线下方时不开多；0 = 不用"],
    ["tp_r", "止盈", "number", "赚到几倍止损距离就平仓；0 = 不用"], ["rebalance_band", "调仓阈值", "number", "0 = 不调仓"],
    ["port_vol_target", "组合波动率目标", "number", "0 = 不用"], ["name_vol_target", "单币波动率封顶", "number", "0 = 不用"],
    ["chop_n", "震荡过滤", "number", "震荡市不开仓；0 = 不用"],
  ];
  const FLOW_MAIN = [["days", "测试多少天", "number", "3–34 天（交易所只保留最近约 34 天的 5 分钟数据）"]];
  const FLOW_MORE = [
    ["flow_entry", "开仓线", "number", "综合分 ≥ 它做多、≤ 负它做空"], ["flow_exit", "平仓线", "number", "多单综合分 ≤ 它就平仓"],
    ["flow_min_agree", "周期一致度", "number", "0.5–1，多少比例的周期方向一致才开仓"], ["flow_smooth", "平滑", "number", "1–12 个桶"],
    ["flow_z_lookback", "对比过去多少桶", "number", "12–90"], ["atr_stop_mult", "止损距离", "number", "几倍平均波动（ATR）"],
  ];

  function field([k, l, t, o], def) {
    if (t === "select") return `<label class="field">${l}<select name="${k}">${o.map((x) => { const [v, n] = Array.isArray(x) ? x : [x, x]; return `<option value="${v}" ${String(def[k]) === v ? "selected" : ""}>${n}</option>`; }).join("")}</select></label>`;
    return `<label class="field"><span style="display:flex;gap:6px;align-items:center">${l}${o ? tip(l, esc(o)) : ""}</span><input name="${k}" type="number" step="any" inputmode="decimal" value="${esc(def[k] ?? "")}"></label>`;
  }

  function form() {
    const b = Q.bot() || {}, st = (S.cfg && S.cfg.strategy) || {};
    const btns = `<div class="btns"><button class="btn dark" id="btRun">${running ? "回测中…" : "开始回测"}</button><button class="btn line" id="btLatest">看上一次结果</button></div>`;
    if (b.kind === "taker_flow") {
      const fs = ((S.cfg && S.cfg.bots && S.cfg.bots[b.id]) || {}).strategy || {};
      const def = { days: 30, atr_stop_mult: b.atr_stop_mult, ...fs };
      return Q.head(`回测 · ${esc(Q.botShort(b))}`, "用最近几十天的真实行情试跑，看看这个策略会赚还是亏。不会下单，不影响账户。", "",
        tip("怎么算的", ["数据：Gate 永续 5 分钟 K 线 + 主动买 / 卖量（5m/15m/30m/1h/4h/1d，10m 由 5m 合成）", "1 分钟没有历史数据，回测不含 1m", "收盘出信号，下一根开盘成交，扣手续费；不计资金费",
          { warn: "只有约 30 天数据，样本很短；在这段数据上反复调参会自欺欺人。" }])) +
        `<form id="btForm" class="btf"><div class="form">${FLOW_MAIN.map((f) => field(f, def)).join("")}</div>
        <details class="more"><summary>更多参数</summary><div class="in"><div class="form">${FLOW_MORE.map((f) => field(f, def)).join("")}</div></div></details></form>${btns}`;
    }
    const def = { ...st, interval: b.interval || st.interval, fast_ma: b.fast_ma ?? st.fast_ma, slow_ma: b.slow_ma ?? st.slow_ma,
      trend_ma: b.trend_ma ?? st.trend_ma, atr_stop_mult: b.atr_stop_mult ?? st.atr_stop_mult, btc_regime_ma: b.btc_regime_ma ?? st.btc_regime_ma,
      exec_market: b.exec_market || st.exec_market || "perp", bars: 1500, venue: (S.at && S.at.venue) || "okx" };
    return Q.head(`回测 · ${esc(Q.botShort(b))}`, "用过去的真实行情试跑策略，看看会赚还是亏。不会下单，不影响账户。", "",
      tip("怎么算的", ["参数默认和当前机器人一样，这里改了只影响这次回测", "数据：交易所官方历史 K 线", "收盘出信号，下一根开盘成交，扣手续费；不计资金费"])) +
      `<form id="btForm" class="btf"><div class="form">${field(["venue", "交易所", "select", [["okx", "OKX"], ["gate", "GATE"]]], def)}${MAIN.map((f) => field(f, def)).join("")}</div>
      <details class="more"><summary>更多参数</summary><div class="in"><div class="form">${MORE.map((f) => field(f, def)).join("")}</div></div></details></form>${btns}`;
  }

  function metrics(sm) {
    const k = (l, v, cls = "", s = "") => `<div class="kpi"><span style="display:flex;gap:6px;align-items:center">${l}${s ? tip(l, s) : ""}</span><b class="num ${cls}">${v}</b></div>`;
    return [
      k("总收益", spct(sm.total_return), ud(sm.total_return), [["资金", `${f2(sm.starting_equity_usdt, 0)} → ${f2(sm.ending_equity_usdt)} USDT`], ["年化", spct(sm.cagr)], ["同期一直拿着", `${spct(sm.benchmark_return)} ${esc(sm.benchmark || "")}`]]),
      k("最大回撤", pct(sm.max_drawdown, 1), "down", "期间资金从最高点最多跌了多少"),
      k("胜率", pct(sm.win_rate, 1), "", [["盈亏比", fin(sm.profit_factor) ? f2(sm.profit_factor, 2) : "—"], ["夏普", fin(sm.sharpe) ? f2(sm.sharpe, 2) : "—"]]),
      k("交易笔数", `${sm.closed_trades ?? 0}`, "", [["还没平的", `${sm.open_trades ?? 0} 笔`], ["手续费合计", `${f2(sm.fees_usdt)} USDT`], ["止损触发", `${sm.stop_exits ?? 0} 次`]]),
    ].join("");
  }

  /** 一行说明这次回测测的是什么，细节收进叹号。 */
  function info(d) {
    const sm = d.summary || {}, flow = sm.kind === "taker_flow";
    const t = tip(`回测 #${sm.run_id}`, [["生成于", esc(d.generated_at_sh || "")], ["策略", flow ? `主动量 ${esc(sm.flow_tfs || "")} · 开仓线 ±${sm.flow_entry}` : `均线 ${sm.fast_ma}/${sm.slow_ma} · 趋势线 ${sm.trend_ma || "不用"}`],
      ["止损", `${sm.atr_stop_mult} 倍 ATR`], ["平均仓位", pct(sm.avg_gross_exposure_pct, 0)], ["下单方式", esc(sm.exec_market === "split" ? "做多买现货 / 做空用永续" : "多空都用永续")],
      ["手续费", `现货 ${sm.spot_taker_bps} bps · 永续 ${sm.perp_taker_bps} bps`], ["数据来源", esc(sm.data_source || "—")], sm.signal_rule ? { h: "信号规则" } : null, sm.signal_rule ? { p: esc(sm.signal_rule) } : null]);
    const csv = ["backtest_summary", "backtest_equity", "backtest_trades"].map((n) => `<a href="/api/export/${n}.csv" download>${n.replace("backtest_", "")}.csv</a>`).join(" · ");
    return `<p class="muted" style="margin:0;font-size:.9rem;display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center">
      <span>${esc((sm.venue || "").toUpperCase())} · ${esc(sm.interval)} · ${shT(sm.start_time, "date")} → ${shT(sm.end_time, "date")}</span>${t}<span class="muted2">下载 ${csv}</span></p>
      ${sm.excluded_symbols ? `<div class="warnbox">数据不足没有测：${esc(sm.excluded_symbols)}</div>` : ""}
      ${sm.data_errors ? `<div class="warnbox">${esc(sm.data_errors)}</div>` : ""}`;
  }

  let page = 0;
  function tradesTbl(rows) {
    const per = 50, n = Math.max(1, Math.ceil(rows.length / per)); page = Math.min(page, n - 1);
    const sl = rows.slice().reverse().slice(page * per, page * per + per);
    return `${Q.head("每一笔交易", `共 ${rows.length} 笔，最新的在上面`)}${rows.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th>开仓时间</th><th class="r">开仓价</th><th>平仓时间</th><th class="r">平仓价</th><th>为什么平</th><th class="r">盈亏 USDT</th><th class="r">收益</th></tr></thead><tbody>
      ${sl.map((t) => `<tr><td>${symCell(t.symbol)}</td><td>${sideTag(t.side)}</td><td class="nw num">${shT(t.entry_time, "short")}</td><td class="r num">${fp(t.entry_price)}</td>
        <td class="nw num">${t.exit_time ? shT(t.exit_time, "short") : '<span class="tag">还没平</span>'}</td><td class="r num">${fp(t.exit_price)}</td><td class="nw">${esc(t.exit_reason || "—")}</td>
        <td class="r num ${ud(t.pnl_usdt)}">${sgn(t.pnl_usdt)}</td><td class="r num ${ud(t.return_pct)}">${spct(t.return_pct)}</td></tr>`).join("")}</tbody></table></div>
      ${n > 1 ? `<div class="pager"><button class="btn line sm" data-pg="-1" ${page ? "" : "disabled"}>上一页</button>${page + 1} / ${n}<button class="btn line sm" data-pg="1" ${page < n - 1 ? "" : "disabled"}>下一页</button></div>` : ""}` : '<div class="empty">没有交易</div>'}`;
  }

  function paintResult(el) {
    const box = $("#btOut", el);
    if (!last || !last.summary) { box.innerHTML = '<div class="card"><div class="empty">还没有回测结果。选好参数后点「开始回测」。</div></div>'; return; }
    const sm0 = last.summary, b0 = Q.bot() || {};
    const mismatch = (sm0.kind === "taker_flow") !== (b0.kind === "taker_flow");
    box.innerHTML = `${mismatch ? `<div class="infobox">下面是上一次的回测结果（${sm0.kind === "taker_flow" ? "主动量策略" : "均线策略"}），和现在选中的机器人不是同一个策略。</div>` : ""}
      <section class="card">${Q.head("回测结果", "如果过去按这个策略自动交易，结果会是这样")}${info(last)}<div class="kpis">${metrics(last.summary)}</div>
        <h3 style="margin:4px 0 0">资金变化 <span class="muted2" style="font-weight:400;font-size:.82rem">USDT</span></h3><div class="chart" id="btEq"></div>
        <h3 style="margin:4px 0 0">回撤 <span class="muted2" style="font-weight:400;font-size:.82rem">离最高点跌了多少</span></h3><div class="chart sm" id="btDd"></div></section>
      <section class="card" id="btTrades">${tradesTbl(last.trades || [])}</section>`;
    Q.area($("#btEq", el), Q.series(last.equity, "equity"));
    const dd = Q.chart($("#btDd", el));
    if (dd) { const s = dd.addAreaSeries({ lineColor: "#B4474F", topColor: "rgba(180,71,79,0)", bottomColor: "rgba(180,71,79,.35)", lineWidth: 1, priceLineVisible: false, priceFormat: { type: "percent" } });
      s.setData(Q.series(last.equity, "drawdown").map((p) => ({ time: p.time, value: p.value * 100 }))); dd.timeScale().fitContent(); }
    bindPager(el);
  }
  function bindPager(el) {
    $$("[data-pg]", el).forEach((b) => (b.onclick = () => { page += Number(b.dataset.pg); $("#btTrades", el).innerHTML = tradesTbl(last.trades || []); bindPager(el); }));
  }

  async function run(el) {
    if (running) return;
    const fd = new FormData($("#btForm", el)), body = { bot: S.bot };
    for (const [k, v] of fd.entries()) { if (v === "") continue; body[k] = ["venue", "interval", "exec_market"].includes(k) ? v : Number(v); }
    running = true; const btn = $("#btRun", el); btn.disabled = true; btn.textContent = "回测中…（正在下载历史行情）";
    try { last = await Q.api("/api/backtest", { method: "POST", body }); page = 0; Q.toast("回测完成"); paintResult(el); }
    catch (e) { Q.toast("回测失败：" + e.message, true, 8000); }
    finally { running = false; btn.disabled = false; btn.textContent = "开始回测"; }
  }

  Q.pages.backtest = {
    async render(el) {
      el.innerHTML = `<section class="card" id="btFormBox"></section><div id="btOut" style="display:flex;flex-direction:column;gap:var(--gap)"><div class="card"><div class="empty">加载最近一次回测…</div></div></div>`;
      if (!S.at) await Q.refreshCore();
      try { S.cfg = await Q.api("/api/settings"); } catch (_) { /* 用机器人摘要 */ }
      $("#btFormBox", el).innerHTML = form();
      $("#btRun", el).onclick = () => run(el);
      $("#btForm", el).onsubmit = (e) => { e.preventDefault(); run(el); };
      $("#btLatest", el).onclick = async () => { try { last = await Q.api("/api/backtest/latest"); page = 0; paintResult(el); } catch (e) { Q.toast(e.message, true); } };
      if (!last) { try { last = await Q.api("/api/backtest/latest"); } catch (_) { last = null; } }
      paintResult(el);
    },
  };
})();
