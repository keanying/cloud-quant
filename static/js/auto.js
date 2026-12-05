/* 自动交易：总开关 + 三个操作；机器人列表（一行一个，带开关）；每个币的下一步打算。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, fin, f2, fp, sgn, spct, ud, symCell, sideTag, stateTag, S } = Q;

  function control(d, b) {
    const w = d.worker, on = !!w.running;
    const next = w.next_run_in_sec == null ? "" : `，${Math.floor(w.next_run_in_sec / 60)} 分 ${w.next_run_in_sec % 60} 秒后再检查`;
    return `<div class="ch"><div class="ch-t"><h2>自动交易 ${on ? "已开启" : "已关闭"}</h2>
        <p class="cap">${on ? `全天自动做多 / 做空${next}` : "打开后，机器人会按策略自动开仓、平仓"} · ${d.mode === "live" ? "实盘（真钱）" : "模拟（不花真钱）"}</p></div>
        <button class="switch" role="switch" aria-checked="${on}" aria-label="自动交易开关" id="swMain"><span></span></button></div>
      ${w.last_error ? `<div class="note">上一次出错：${esc(w.last_error)}</div>` : ""}
      <div class="btns">
        <button class="btn white" id="aRun" title="不等定时，马上按最新 K 线检查一次">立即检查一次</button>
        <button class="btn ghost" id="aFlat" title="按现价平掉「${esc(Q.botShort(b))}」的全部持仓">平掉${esc(Q.botShort(b))}全部持仓</button>
        <button class="btn ghost" id="aKill" title="关闭自动交易，并平掉所有机器人的全部持仓">紧急停止</button></div>`;
  }

  function bots(d) {
    return Q.head("机器人", "每个机器人用自己的一份模拟资金；点一行切换下面显示的内容") + `<div style="display:flex;flex-direction:column;gap:10px">${d.bots.map((b) => {
      const sw = b.id === "main" ? `<span class="tag ${d.worker.running ? "up" : "gray"}">跟随总开关</span>` : `<button class="switch" role="switch" aria-checked="${b.enabled}" aria-label="启用 ${esc(Q.botShort(b))}" data-bot-sw="${esc(b.id)}"><span></span></button>`;
      return `<div class="botrow ${b.id === S.bot ? "sel" : ""}" data-pick="${esc(b.id)}" role="button" tabindex="0" aria-pressed="${b.id === S.bot}">
        <div class="bn"><b>${esc(Q.botShort(b))}${b.validated ? "" : ' <span class="tag warn">未验证</span>'}</b><span>${esc(Q.botDesc(b))}</span></div>
        <div class="bv"><span>资金 USDT</span><b>${fin(b.equity) ? f2(b.equity) : "—"}</b></div>
        <div class="bv"><span>累计收益</span><b class="${ud(b.total_return)}">${fin(b.total_return) ? spct(b.total_return) : "—"}</b></div>
        <div class="bv"><span>持仓</span><b>${(b.positions || []).length} 个</b></div>
        ${sw}</div>`;
    }).join("")}</div>`;
  }

  function plan(b) {
    const sg = S.sig[b.id];
    const head = Q.head(`下一步打算 · ${esc(Q.botShort(b))}`, "每根 K 线收盘后重新判断：做多、做空，或者观望", "",
      tip("怎么看这张表", [["判断", "策略认为该做多、做空还是观望"], ["状态", "已持仓 / 准备开仓 / 准备平仓 / 不持仓等"], ["止损价", "价格碰到它就自动平仓，限制亏损"], ["计划金额", "开仓时打算用多少 USDT"], { note: "点一行可以看这个币的 K 线和详细原因。" }]));
    if (!b.enabled && b.id !== "main") return head + `<div class="empty">这个机器人还没打开，打开后才会判断</div>`;
    if (!sg) return head + `<div class="empty">正在计算…</div>`;
    if (sg.error) return head + `<div class="empty down">获取失败：${esc(sg.error)}</div>`;
    return head + `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>判断</th><th>状态</th><th class="r">现价</th><th class="r">止损价</th><th class="r">计划金额</th><th></th></tr></thead><tbody>
      ${(sg.rows || []).map((r) => r.error && r.signal == null ? `<tr><td>${symCell(r.symbol)}</td><td colspan="6" class="down">${esc(r.error)}</td></tr>` :
        `<tr class="click" data-goto="${esc(r.symbol)}"><td>${symCell(r.symbol)}</td><td>${sideTag(r.side)}</td><td>${stateTag(r.state)}</td>
          <td class="r num" data-px="${esc(r.symbol)}:perp">${fp(Q.px(r.symbol, "perp") ? Q.px(r.symbol, "perp").price : r.bar_close)}</td><td class="r num">${r.state === "flat" ? "—" : fp(r.stop_price)}</td>
          <td class="r num">${r.state === "flat" || !fin(r.target_notional_usdt) ? "—" : f2(r.target_notional_usdt)}</td>
          <td class="r">${tip(`${Q.base(r.symbol)} 为什么`, [{ h: "开仓" }, { p: esc(r.entry_timing || "—") }, { h: "平仓" }, { p: esc(r.exit_timing || "—") }, r.warning ? { warn: esc(r.warning) } : null])}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function paint(el) {
    const d = S.at, b = Q.bot(); if (!d || !b) return;
    const set = (id, h) => { const x = $(id, el); if (x && x._h !== h) { x.innerHTML = h; x._h = h; } };
    set("#aCtl", control(d, b)); set("#aBots", bots(d)); set("#aPlan", plan(b));
    bind(el, d, b); Q.paintPx(el);
  }

  function bind(el, d, b) {
    const on = !!d.worker.running;
    $("#swMain", el).onclick = () => Q.act(on ? "关闭自动交易" : "打开自动交易", () => Q.api(`/api/worker/${on ? "stop" : "start"}`, { method: "POST" }), () => paint(el));
    $("#aRun", el).onclick = async (e) => { e.currentTarget.disabled = true; await Q.act("检查一次", () => Q.api(`/api/cycle?${Q.botQ(b.id)}`, { method: "POST" }), () => { S.sigAt = {}; loadSig(el, true); }); };
    $("#aFlat", el).onclick = async () => { if (await Q.confirm(`平掉${Q.botShort(b)}的全部持仓？`, "按现价全部平仓。自动交易不会关闭，之后如果还有信号会重新开仓。", "全部平仓", true)) Q.act("全部平仓", () => Q.api(`/api/paper/flatten?${Q.botQ(b.id)}`, { method: "POST" }), () => paint(el)); };
    $("#aKill", el).onclick = async () => { if (await Q.confirm("紧急停止？", "关闭自动交易和实盘开关，并按现价平掉<b>所有机器人</b>的全部持仓。", "紧急停止", true)) Q.act("紧急停止", () => Q.api("/api/kill", { method: "POST" }), () => paint(el)); };
    $$("[data-pick]", el).forEach((x) => {
      const pick = () => { if (S.bot === x.dataset.pick) return; S.bot = x.dataset.pick; localStorage.setItem("qtw.bot", S.bot); Q.refreshCore(); Q.rerender(); };
      x.onclick = (e) => { if (!e.target.closest("[data-bot-sw]")) pick(); };
      x.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
    });
    $$("[data-bot-sw]", el).forEach((x) => (x.onclick = async (e) => {
      e.stopPropagation();
      const id = x.dataset.botSw, isOn = x.getAttribute("aria-checked") === "true", bb = d.bots.find((y) => y.id === id) || {};
      if (!isOn && !(await Q.confirm(`打开「${Q.botShort(bb)}」？`, `${esc(Q.botDesc(bb))}。<br>它用自己的一份模拟资金，<b>不会下真实订单</b>；参数没有经过长期验证，${bb.kind === "taker_flow" ? "最近 30 天回测是亏损的" : "回测明显不如主策略"}。`, "打开"))) return;
      Q.act(isOn ? "关闭机器人" : "打开机器人", () => Q.api(`/api/bots/${encodeURIComponent(id)}/${isOn ? "disable" : "enable"}`, { method: "POST" }), () => paint(el));
    }));
    $$("[data-goto]", el).forEach((x) => (x.onclick = (e) => { if (e.target.closest("[data-tip]")) return; S.marketSym = x.dataset.goto; location.hash = "#/market"; }));
  }

  async function loadSig(el, force) {
    const b = Q.bot(); if (!b || (!b.enabled && b.id !== "main")) return;
    await Q.signals(b.id, force);
    paint(el);
  }

  Q.pages.auto = {
    every: 5000,
    async render(el) {
      el.innerHTML = `<section class="card hero" id="aCtl"></section><section class="card" id="aBots"></section><section class="card" id="aPlan"></section>`;
      if (!S.at) await Q.refreshCore();
      paint(el); loadSig(el, false);
    },
    refresh(el) { paint(el); loadSig(el, false); },
    tick(el) { Q.paintPx(el); },
  };
})();
