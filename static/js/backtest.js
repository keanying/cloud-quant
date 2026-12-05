/* 回测报告：参数表单 → POST /api/backtest（交易所官方历史 K 线，无前视），指标、权益 / 回撤曲线、逐笔交易、CSV。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, symCell, sideTag, MKT, S } = Q;
  let last = null, running = false;

  const FIELDS = [
    ["interval", "K 线周期", "select", ["1h", "4h", "1d"]],
    ["bars", "K 线根数", "number", "300–5000，越长越慢"],
    ["exec_market", "执行市场", "select", [["perp", "多空都走永续"], ["split", "旧版：多=现货 / 空=永续"]]],
    ["fast_ma", "快均线", "number", ""], ["slow_ma", "慢均线", "number", ""],
    ["trend_ma", "趋势过滤 SMA", "number", "0 = 关闭"], ["atr_stop_mult", "ATR 止损倍数", "number", ""],
    ["confirm_bars", "确认根数", "number", ""], ["btc_regime_ma", "BTC 熊市过滤 SMA", "number", "0 = 关闭"],
    ["tp_r", "止盈 R 倍数", "number", "0 = 关闭"], ["rebalance_band", "调仓阈值", "number", "0 = 关闭"],
    ["port_vol_target", "组合波动率目标", "number", "0 = 关闭"], ["name_vol_target", "单币波动率封顶", "number", "0 = 关闭"],
    ["chop_n", "震荡指数周期", "number", "0 = 关闭"],
  ];

  const FLOW_FIELDS = [
    ["days", "回测天数", "number", "3–34（Gate 5m K 线只保留最近约 34 天）"],
    ["flow_entry", "入场阈值", "number", "综合分 ≥ 它做多、≤ 负它做空"], ["flow_exit", "离场线", "number", "多头综合分 ≤ 它离场"],
    ["flow_min_agree", "周期一致度", "number", "0.5–1"], ["flow_smooth", "平滑桶数", "number", "1–12"],
    ["flow_z_lookback", "z 分数回看", "number", "12–90 个桶"], ["atr_stop_mult", "ATR 止损倍数", "number", ""],
  ];

  function form() {
    const b = Q.bot() || {}, st = (S.cfg && S.cfg.strategy) || {};
    if (b.kind === "taker_flow") {
      const fs = ((S.cfg && S.cfg.bots && S.cfg.bots[b.id]) || {}).strategy || {};
      const def = { days: 30, atr_stop_mult: b.atr_stop_mult, ...fs };
      return `<h2>回测参数 · ${esc(b.name)} ${tip("主动买卖量回测", ["数据：Gate 官方 USDT 永续 5m K 线 + contract_stats 主动买 / 卖量（5m/15m/30m/1h/4h/1d，10m 由 5m 合成）",
        "1 分钟没有公开历史，回测不含 1m；纸面运行时用逐笔推送实时汇总", "5m 收盘出信号，下一根开盘按永续 taker 费率成交；ATR 止损按 K 线最高 / 最低价触发", "不计资金费", { warn: "只用最近约 30 天数据，样本很短；在这段数据上调参会严重过拟合。" }])}</h2>
        <form id="btForm" class="form">${FLOW_FIELDS.map(([k, l, , h]) => `<label class="field"><span style="display:flex;gap:6px;align-items:center">${l}${h ? tip(l, esc(h)) : ""}</span><input name="${k}" type="number" step="any" inputmode="decimal" value="${esc(def[k] ?? "")}"></label>`).join("")}</form>
        <div class="btns"><button class="btn dark" id="btRun">${running ? "回测中…" : "运行回测"}</button><button class="btn line" id="btLatest">载入最近一次</button></div>`;
    }
    const def = { ...st, interval: b.interval || st.interval, fast_ma: b.fast_ma ?? st.fast_ma, slow_ma: b.slow_ma ?? st.slow_ma,
      trend_ma: b.trend_ma ?? st.trend_ma, atr_stop_mult: b.atr_stop_mult ?? st.atr_stop_mult, btc_regime_ma: b.btc_regime_ma ?? st.btc_regime_ma,
      exec_market: b.exec_market || st.exec_market || "perp", bars: 1500 };
    const venue = (S.at && S.at.venue) || "okx";
    return `<h2>回测参数 · ${esc(b.name || "主策略")} ${tip("回测", ["默认取当前机器人配置，改动只影响本次回测", "数据：交易所官方公共历史 K 线", "信号用已收盘 K 线，下一根开盘成交，按 taker 手续费", "不计资金费"])}</h2>
      <form id="btForm" class="form">
        <label class="field">交易所<select name="venue">${["okx", "gate"].map((v) => `<option value="${v}" ${v === venue ? "selected" : ""}>${v.toUpperCase()}</option>`).join("")}</select></label>
        ${FIELDS.map(([k, l, t, o]) => t === "select"
          ? `<label class="field">${l}<select name="${k}">${o.map((x) => { const [v, n] = Array.isArray(x) ? x : [x, x]; return `<option value="${v}" ${String(def[k]) === v ? "selected" : ""}>${n}</option>`; }).join("")}</select></label>`
          : `<label class="field"><span style="display:flex;gap:6px;align-items:center">${l}${o ? tip(l, esc(o)) : ""}</span><input name="${k}" type="number" step="any" inputmode="decimal" value="${esc(def[k] ?? "")}"></label>`).join("")}
      </form>
      <div class="btns"><button class="btn dark" id="btRun">${running ? "回测中…" : "运行回测"}</button><button class="btn line" id="btLatest">载入最近一次</button></div>`;
  }

  function metrics(sm) {
    const k = (l, v, cls = "", s = "") => `<div class="kpi"><span style="display:flex;gap:6px;align-items:center">${l}${s ? tip(l, s) : ""}</span><b class="num ${cls}">${v}</b></div>`;
    return [
      k("总收益", spct(sm.total_return), ud(sm.total_return), `${f2(sm.starting_equity_usdt, 0)} → ${f2(sm.ending_equity_usdt)} USDT`),
      k("年化", spct(sm.cagr), ud(sm.cagr)), k("最大回撤", pct(sm.max_drawdown, 1), "down"),
      k("夏普", fin(sm.sharpe) ? f2(sm.sharpe, 2) : "—"), k("胜率", pct(sm.win_rate, 1), "", `已平 ${sm.closed_trades ?? 0} · 持仓中 ${sm.open_trades ?? 0}`),
      k("盈亏比", fin(sm.profit_factor) ? f2(sm.profit_factor, 2) : "—"), k("手续费", f2(sm.fees_usdt), "", "USDT"),
      k("基准", spct(sm.benchmark_return), ud(sm.benchmark_return), esc(sm.benchmark || "")),
    ].join("");
  }

  function info(d) {
    const sm = d.summary || {};
    const it = (a, b) => `<div class="it"><span>${a}</span><b>${b}</b></div>`;
    const flow = sm.kind === "taker_flow";
    return `<h2>本次回测 ${tip(`回测 #${sm.run_id}`, [["生成于", esc(d.generated_at_sh || "")], ["执行市场", esc(sm.exec_market === "split" ? "多=现货 / 空=永续" : "多空都走 USDT 永续")],
        ["手续费", `现货 ${sm.spot_taker_bps} bps · 永续 ${sm.perp_taker_bps} bps`], ["调仓次数", esc(sm.resizes ?? 0)], ["数据来源", esc(sm.data_source || "—")], sm.signal_rule ? { h: "信号规则" } : null, sm.signal_rule ? { p: esc(sm.signal_rule) } : null])}<span class="sub">#${esc(sm.run_id)}</span></h2><div class="list">
      ${it("交易所 / 周期", `${esc((sm.venue || "").toUpperCase())} · ${esc(sm.interval)} · ${esc(sm.bars)} 根`)}
      ${it("区间", `${shT(sm.start_time, "date")} → ${shT(sm.end_time, "date")}`)}
      ${it("策略", flow ? `主动量 ${esc(sm.flow_tfs || "")} · 入场 ±${sm.flow_entry}` : `SMA${sm.fast_ma}/${sm.slow_ma} · 趋势 ${sm.trend_ma || "关"}`)}
      ${it("止损", `${sm.atr_stop_mult}×ATR · 触发 ${sm.stop_exits ?? 0} 次`)}
      ${it("平均敞口", pct(sm.avg_gross_exposure_pct, 0))}</div>
      ${sm.excluded_symbols ? `<div class="warnbox">数据不足被排除：${esc(sm.excluded_symbols)}</div>` : ""}
      ${sm.data_errors ? `<div class="warnbox">${esc(sm.data_errors)}</div>` : ""}
      <div class="btns">${["backtest_summary", "backtest_equity", "backtest_trades"].map((n) => `<a class="btn line sm" href="/api/export/${n}.csv" download>${n.replace("backtest_", "")}.csv</a>`).join("")}</div>`;
  }

  let page = 0;
  function tradesTbl(rows) {
    const per = 50, n = Math.max(1, Math.ceil(rows.length / per)); page = Math.min(page, n - 1);
    const sl = rows.slice().reverse().slice(page * per, page * per + per);
    return `<h2>逐笔交易<span class="sub">${rows.length} 笔</span></h2>${rows.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th>市场</th><th>入场</th><th class="r">入场价</th><th>离场</th><th class="r">离场价</th><th>原因</th><th class="r">盈亏</th><th class="r">收益</th><th class="r">K 线数</th></tr></thead><tbody>
      ${sl.map((t) => `<tr><td>${symCell(t.symbol)}</td><td>${sideTag(t.side)}</td><td class="muted nw">${esc(MKT[t.market] || t.market || "")}</td><td class="nw num">${shT(t.entry_time, "short")}</td><td class="r num">${fp(t.entry_price)}</td>
        <td class="nw num">${t.exit_time ? shT(t.exit_time, "short") : '<span class="tag">持仓中</span>'}</td><td class="r num">${fp(t.exit_price)}</td><td class="nw">${esc(t.exit_reason || "—")}</td>
        <td class="r num ${ud(t.pnl_usdt)}">${sgn(t.pnl_usdt)}</td><td class="r num ${ud(t.return_pct)}">${spct(t.return_pct)}</td><td class="r num">${esc(t.bars_held ?? "")}</td></tr>`).join("")}</tbody></table></div>
      ${n > 1 ? `<div class="pager"><button class="btn line sm" data-pg="-1" ${page ? "" : "disabled"}>上一页</button>${page + 1} / ${n}<button class="btn line sm" data-pg="1" ${page < n - 1 ? "" : "disabled"}>下一页</button></div>` : ""}` : '<div class="empty">没有交易</div>'}`;
  }

  function paintResult(el) {
    const box = $("#btOut", el);
    if (!last || !last.summary) { box.innerHTML = '<div class="card"><div class="empty">还没有回测结果。设置参数后点「运行回测」。</div></div>'; return; }
    const sm0 = last.summary, b0 = Q.bot() || {};
    const mismatch = (sm0.kind === "taker_flow") !== (b0.kind === "taker_flow");
    box.innerHTML = `${mismatch ? `<div class="infobox">下面是最近一次回测（${sm0.kind === "taker_flow" ? "主动买卖量" : "双均线"}策略），与当前选中的机器人不同。</div>` : ""}<div class="kpis">${metrics(last.summary)}</div>
      <div class="row"><section class="card w3"><h2>权益曲线<span class="sub">USDT</span></h2><div class="chart" id="btEq"></div><h3>回撤</h3><div class="chart sm" id="btDd"></div></section>
        <section class="card w1" id="btInfo">${info(last)}</section></div>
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
    running = true; const btn = $("#btRun", el); btn.disabled = true; btn.textContent = "回测中…（拉取官方历史 K 线）";
    try { last = await Q.api("/api/backtest", { method: "POST", body }); page = 0; Q.toast("回测完成"); paintResult(el); }
    catch (e) { Q.toast("回测失败：" + e.message, true, 8000); }
    finally { running = false; btn.disabled = false; btn.textContent = "运行回测"; }
  }

  Q.pages.backtest = {
    async render(el) {
      el.innerHTML = `<section class="card" id="btFormBox"></section><div id="btOut" style="display:flex;flex-direction:column;gap:var(--gap)"><div class="card"><div class="empty">加载最近一次回测…</div></div></div>`;
      if (!S.at) await Q.refreshCore();
      try { S.cfg = await Q.api("/api/settings"); } catch (_) { /* 用机器人摘要 */ }
      $("#btFormBox", el).innerHTML = form();
      $("#btRun", el).onclick = () => run(el);
      $("#btLatest", el).onclick = async () => { try { last = await Q.api("/api/backtest/latest"); page = 0; paintResult(el); } catch (e) { Q.toast(e.message, true); } };
      if (!last) { try { last = await Q.api("/api/backtest/latest"); } catch (_) { last = null; } }
      paintResult(el);
    },
  };
})();
