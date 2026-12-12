/* 风控测试（风控实验室）：用 OKX 1 分钟官方 K 线逐分钟回放当前机器人的历史交易，
 * 对比「只用原止损」和打开熔断 / 移动止损 / 毫米级止损 / 动态仓位后的收益、回撤、前后两半与加滑点后的结果。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, pct, S } = Q;
  let st = null, days = 180, chartEl = null;
  const COLORS = ["#1F2421", "#B4474F", "#3E7A55", "#C89B3C", "#5B7DB1", "#8A6BB0", "#2F9C95"];
  const sp = (v, d = 1) => (fin(v) ? `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%` : "—");
  const pp = (v) => (fin(v) ? `${v >= 0 ? "+" : ""}${(v * 100).toFixed(Math.abs(v) < 0.01 ? 2 : 1)} 个百分点` : "—");
  const tagOf = (v) => (v.startsWith("有帮助") ? "up" : v.startsWith("降回撤") ? "up" : v.startsWith("取舍") || v.startsWith("不稳定") ? "warn" : v === "基线" || v.startsWith("差别不大") ? "gray" : "down");

  function head() {
    const b = Q.bot() || {}, run = st && st.running, busy = st && st.busy && !run;
    const opts = (st && st.day_options && st.day_options.length) ? st.day_options : [90, 180, 300];
    if (!opts.includes(days)) days = opts.includes(180) ? 180 : opts[opts.length - 1];
    const hint = opts.length === 1 ? `只能测最近 ${opts[0]} 天：交易所只提供约 34 天的 5 分钟主动买卖量` : "第一次要下载 1 分钟 K 线（另加 60 天预热）：300 天 × 8 个币约 30 分钟，之后只补新数据";
    return Q.head(`风控测试 · ${esc(Q.botShort(b))}`, "拿这个机器人过去的每一笔交易，在 1 分钟 K 线上逐分钟重放，分别打开各项风控，看结果比只用原止损好还是差", "",
      tip("怎么测的", [
        "1. 先用原回测在策略周期 K 线上跑出交易清单（关闭调仓，仓位开仓后固定）",
        "2. 每一笔都换算到同一份本金（1 万 USDT，不复利），在 OKX 永续 1 分钟官方 K 线上从开仓那一分钟走到原来的离场时刻",
        "3. 实时 ATR、插针判断、移动止损都用和实盘完全相同的公式，只用到当时已经知道的数据",
        "4. 各项风控只会让仓位更早离场、推迟或不开仓、或改变仓位大小，交易顺序和原回测一致",
        { h: "怎么判断有没有用（严格）" },
        "总收益更高，并且前一半时间、后一半时间、每边多扣 0.03% 滑点后都不差于基线，才算「有帮助」",
        "只有总收益更高但某一半更差 → 「不稳定」，可能只是碰巧",
        { warn: "盘口、推送延迟没有历史数据，L1 / L4 熔断无法回放；10 秒涨跌用 1 分钟振幅代替。" }])) +
      `<div class="btns" style="align-items:center">
        <div class="seg" role="group" aria-label="测试多长时间">${opts.map((d) => `<button data-days="${d}" aria-pressed="${d === days}">${d} 天</button>`).join("")}</div>
        <button class="btn dark" id="lbRun" ${run || busy ? "disabled" : ""}>${run ? "测试中…" : "开始测试"}</button>
        <span class="muted2" style="font-size:.86rem">${run ? esc(st.msg || "") : busy ? "另一个机器人的测试正在运行" : st && st.error ? `<span class="down">上次失败：${esc(st.error)}</span>` : hint}</span></div>`;
  }

  function result() {
    const r = st && st.report;
    if (!r || r.bot !== (Q.bot() || {}).id) return `<div class="empty">还没有测试结果，点上面的「开始测试」</div>`;
    const par = r.parity || {}, q = (r.data || {}).quality || {};
    const miss = Object.values(q).reduce((a, x) => a + (x.missing || 0), 0);
    const info = tip("数据与一致性", [["回放区间", `${Q.shT(r.replay_start, "short")} → ${Q.shT(r.replay_end, "short")}`],
      ["原回测", `${esc(r.source.venue.toUpperCase())} ${esc(r.source.interval)} K 线，回放区间内 ${r.source.trades} 笔`],
      ["1 分钟数据", `${esc(r.data.minutes)}，缺 ${miss} 分钟`],
      ["手续费", `每边 ${r.fee_bps} bp（永续吃单）`],
      { h: "一致性检查（基线 vs 原回测，同一组交易）" },
      ["原回测合计", sp(par.bar_sum, 2)], ["1 分钟回放合计", sp(par.minute_sum, 2)], ["逐笔相关系数", fin(par.per_trade_corr) ? par.per_trade_corr.toFixed(3) : "—"],
      ["1 分钟路径没碰到原止损", `${par.fallback_exits ?? 0} 笔（按原离场价处理）`],
      { h: "近似" }, ...(r.notes || []).map((x) => esc(x.replace(/^\*\s*/, "")))]);
    const rows = r.variants.map((v, i) => {
      const reasons = Object.entries(v.reasons || {}).map(([k, n]) => [esc(k), `${n} 笔`]);
      const sk = Object.entries(v.skipped || {}).map(([k, n]) => [`没开：${esc(k)}`, `${n} 笔`]);
      const t = tip(v.name, [["平均持仓", fin(v.avg_held_min) ? `${(v.avg_held_min / 60).toFixed(1)} 小时` : "—"], ["平均仓位", fin(v.avg_weight) ? pct(v.avg_weight, 1) : "—"],
        ["盈亏比", fin(v.profit_factor) ? v.profit_factor.toFixed(2) : "—"], ["手续费", `${f2(v.fees)} USDT`], { h: "离场原因" }, ...reasons, ...(sk.length ? [{ h: "被拦下的开仓" }, ...sk] : []),
        { h: "各币贡献" }, ...Object.entries(v.by_symbol || {}).map(([s, x]) => [Q.base(s), sp(x, 2)])]);
      const s3 = (v.stress || {})["3bp"] || {};
      return `<tr><td class="nw"><span style="display:inline-block;width:10px;height:10px;border-radius:3px;background:${COLORS[i % COLORS.length]};margin-right:6px"></span>${esc(v.name)}</td>
        <td class="r num ${v.return >= 0 ? "up" : "down"}">${sp(v.return)}</td><td class="r num">${v.blown ? '<span class="tag down" title="固定本金回放里权益跌到 0 以下：真实账户中途就会爆仓">会爆仓</span>' : sp(v.max_drawdown)}</td>
        <td class="r num">${fin(v.sharpe) ? v.sharpe.toFixed(2) : "—"}</td><td class="r num">${v.trades}</td><td class="r num">${fin(v.win_rate) ? pct(v.win_rate, 0) : "—"}</td>
        <td class="r num">${fin(v.avg_R) ? v.avg_R.toFixed(2) : "—"}</td><td class="r num">${sp(v.half1)} / ${sp(v.half2)}</td><td class="r num">${sp(s3.return)}</td>
        <td><span class="tag ${tagOf(v.verdict)}" title="${esc(v.verdict)}">${esc(v.verdict.split("：")[0])}</span></td><td class="nw">${t}</td></tr>`;
    }).join("");
    const best = r.variants.filter((v) => v.verdict.startsWith("有帮助") || v.verdict.startsWith("降回撤"));
    const say = best.length ? `在这段时间里，${best.map((v) => `「${esc(v.name)}」${esc(v.verdict.split("：")[0])}（收益 ${pp(v.vs_base.return)}，回撤 ${pp(v.vs_base.max_drawdown)}）`).join("；")}。`
      : "在这段时间里，没有哪一项风控在严格标准下比只用原止损更好。";
    return `<p style="margin:0 0 6px;display:flex;gap:6px;align-items:center;flex-wrap:wrap"><b>${say}</b>${info}</p>
      <p class="muted2" style="margin:0 0 10px;font-size:.84rem">${Q.shT(r.time, "short")} 测试 · ${r.days} 天 · ${r.source.trades} 笔交易 · 本金 ${f2(r.E0)} USDT（不复利）· 用时 ${Math.round(r.elapsed_sec)} 秒</p>
      ${r.leverage && r.unlevered ? `<div class="${r.leverage.liquidations || r.variants[0].max_drawdown < -0.3 ? "warnbox" : "muted2"}" style="margin:0 0 10px;font-size:.86rem">
        逐仓杠杆 ${r.leverage.min}–${r.leverage.max} 倍（平均 ${fin(r.leverage.avg) ? r.leverage.avg.toFixed(1) : "—"} 倍），基线强平 ${r.leverage.liquidations} 笔：收益 ${sp(r.variants[0].return)}、最大回撤 ${sp(r.variants[0].max_drawdown)}。
        同一策略按 1 倍规则：收益 ${sp(r.unlevered.return)}、最大回撤 ${sp(r.unlevered.max_drawdown)}、夏普 ${fin(r.unlevered.sharpe) ? r.unlevered.sharpe.toFixed(2) : "—"}（图上灰色虚线）</div>` : ""}
      <div class="scroll"><table class="tbl" style="white-space:nowrap"><thead><tr><th>方案</th><th class="r">收益</th><th class="r">最大回撤</th><th class="r">夏普</th><th class="r">笔数</th><th class="r">胜率</th><th class="r">平均每笔 R</th><th class="r">前半 / 后半</th><th class="r">每边 +0.03% 滑点</th><th>结论</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function drawChart(el) {
    const r = st && st.report, box = $("#lbChart", el);
    if (!box) return;
    const cap = $("#lbCap", el);
    if (!r || r.bot !== (Q.bot() || {}).id) { box.innerHTML = ""; box.style.display = "none"; if (cap) cap.style.display = "none"; return; }
    box.style.display = ""; if (cap) cap.style.display = "";
    const key = `${r.bot}:${r.time}`;
    if (chartEl === key && box.querySelector("canvas")) return;
    chartEl = key; box.innerHTML = "";
    const c = Q.chart(box); if (!c) return;
    r.variants.forEach((v, i) => {
      const s = c.addLineSeries({ color: COLORS[i % COLORS.length], lineWidth: i === 0 ? 3 : 2, priceLineVisible: false, lastValueVisible: false, title: "" });
      s.setData((v.curve || []).map(([t, e]) => ({ time: Math.floor(t / 1000), value: e })));
    });
    if (r.unlevered && r.unlevered.curve) {  // 对照：同一策略按 1 倍规则（灰色虚线）
      const s = c.addLineSeries({ color: "#9AA39C", lineWidth: 2, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, title: "" });
      s.setData(r.unlevered.curve.map(([t, e]) => ({ time: Math.floor(t / 1000), value: e })));
    }
    c.timeScale().fitContent();
  }

  function paint(el) {
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#lbHead", head()); set("#lbRes", result()); drawChart(el);
    $$("[data-days]", el).forEach((x) => (x.onclick = () => { days = +x.dataset.days; paint(el); }));
    const b = $("#lbRun", el);
    if (b) b.onclick = async () => {
      b.disabled = true;
      try { await Q.api(`/api/lab?days=${days}&${Q.botQ()}`, { method: "POST" }); Q.toast("开始测试"); } catch (e) { Q.toast(e.message, true); }
      await load(el);
    };
  }

  async function load(el) {
    try { st = await Q.api(`/api/lab?${Q.botQ()}`); } catch (e) { st = { error: e.message }; }
    if (el.isConnected) paint(el);
  }

  Q.pages.lab = {
    every: 3000,
    async render(el) {
      chartEl = null;
      el.innerHTML = `<section class="card" id="lbHead"></section><section class="card"><div id="lbRes"><div class="empty">加载中…</div></div>
        <div class="chart" id="lbChart" style="margin-top:12px"></div><p class="muted2" id="lbCap" style="font-size:.78rem;margin:6px 0 0;display:none">资金曲线：每条线是一个方案（颜色和表格左边的小方块对应），粗黑线是只用原止损的基线；灰色虚线是同一策略按 1 倍规则</p></section>`;
      await load(el);
    },
    refresh(el) { if (!st || st.running || st.busy) load(el); },
  };
})();
