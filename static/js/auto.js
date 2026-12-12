/* 自动交易：总开关 + 操作；机器人列表（一行一个，带开关）；持仓与策略方向（每个币一行，可单独平仓）。 */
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
        <button class="btn ghost" id="aKill" title="关闭自动交易，并平掉所有机器人的全部持仓">紧急停止</button></div>`;
  }

  const HZN = { long: "长线", short: "短线" };
  const hzInfo = (b) => (b.leverage && b.leverage[1] > 1 ? `${b.leverage[0]}–${b.leverage[1]} 倍` : "1 倍") + (fin(b.max_risk_per_trade) ? ` · 每笔最多亏 ${+(b.max_risk_per_trade * 100).toFixed(2)}%` : "");
  function bots(d) {
    const groups = ["long", "short"].map((h) => [h, d.bots.filter((b) => (b.horizon || "long") === h)]).filter(([, l]) => l.length);
    return Q.head("机器人", "按长线 / 短线分组，每组一套杠杆和风险设置（在「策略设置」改）；每个机器人用自己的一份模拟资金，点一行切换下面显示的内容") + groups.map(([h, list]) =>
      `<h3 style="margin:6px 0 8px;display:flex;gap:8px;align-items:baseline">${HZN[h]} <small class="muted2" style="font-weight:400">${esc(hzInfo(list[0]))}</small></h3>` + row(list, d)).join("");
  }
  function row(list, d) {
    return `<div style="display:flex;flex-direction:column;gap:10px;margin-bottom:8px">${list.map((b) => {
      const sw = b.id === "main" ? `<span class="tag ${d.worker.running ? "up" : "gray"}">跟随总开关</span>` : `<button class="switch" role="switch" aria-checked="${b.enabled}" aria-label="启用 ${esc(Q.botShort(b))}" data-bot-sw="${esc(b.id)}"><span></span></button>`;
      return `<div class="botrow ${b.id === S.bot ? "sel" : ""}" data-pick="${esc(b.id)}" role="button" tabindex="0" aria-pressed="${b.id === S.bot}">
        <div class="bn"><b>${esc(Q.botShort(b))}${b.validated ? "" : ' <span class="tag warn">未验证</span>'}</b><span>${esc(Q.botDesc(b))}</span></div>
        <div class="bv"><span>资金 USDT</span><b>${fin(b.equity) ? f2(b.equity) : "—"}</b></div>
        <div class="bv"><span>累计收益</span><b class="${ud(b.total_return)}">${fin(b.total_return) ? spct(b.total_return) : "—"}</b></div>
        <div class="bv"><span>持仓</span><b>${(b.positions || []).length} 个</b></div>
        ${sw}</div>`;
    }).join("")}</div>`;
  }

  const left = (sec) => (sec >= 3600 ? `${Math.floor(sec / 3600)} 小时 ${Math.floor((sec % 3600) / 60)} 分` : sec >= 60 ? `${Math.floor(sec / 60)} 分` : `${sec} 秒`);
  const STAGE = ["", "保本", "跟随", "锁利"];
  /** 风控状态条：熔断是否生效、当天回撤。只拦开新仓，止损照常。 */
  function shieldBar(b) {
    const d = (S.shield || {})[b.id]; if (!d) return "";
    const sw = d.switches || {}, acct = d.account || [];
    const syms = Object.entries(d.symbols || {}).filter(([, v]) => v.length);
    const dd = d.drawdown || {};
    const opts = [sw.dyn_size ? "动态仓位" : "", sw.trailing ? "移动止损" : "", sw.stop_mode === "micro" ? "实时 ATR 止损" : ""].filter(Boolean);
    const t = tip("极端行情风控", [["熔断", sw.breakers ? "打开" : "关闭"], ["今天回撤", fin(dd.now) ? `${(dd.now * 100).toFixed(2)}%（最多 ${(dd.worst * 100).toFixed(2)}%）` : "—"],
      ["其他", opts.length ? opts.join(" · ") : "都没打开"], ...acct.map((x) => [`${x.level} ${x.name}`, `${esc(x.why)}，还剩 ${left(x.left)}`]),
      ...syms.flatMap(([k, v]) => v.map((x) => [`${Q.base(k)} · ${x.level} ${x.name}`, `${esc(x.why)}，还剩 ${left(x.left)}`])),
      { note: "熔断只停止开新仓和加仓，已有仓位的止损、平仓照常执行。开关在「策略设置 → 极端行情风控」。" }]);
    const tags = !sw.breakers ? '<span class="tag gray">熔断已关闭</span>'
      : acct.length || syms.length ? acct.map((x) => `<span class="tag warn">${esc(x.name)} · 还剩 ${left(x.left)}</span>`).join("") + (syms.length ? `<span class="tag warn">${syms.length} 个币暂停开仓</span>` : "")
      : '<span class="tag up">风控正常</span>';
    return `<div class="shield-bar" style="margin:-4px 0 10px">${tags}<span class="muted2" style="font-size:.84rem">今天回撤 ${fin(dd.now) ? (dd.now * 100).toFixed(2) + "%" : "—"}${opts.length ? " · " + opts.join(" · ") : ""}</span>${t}</div>`;
  }

  /** 每个币一行：策略现在怎么看 + 手里的仓位，可以单独平仓。 */
  function plan(b) {
    const sg = S.sig[b.id], ps = b.positions || [];
    const flatBtn = ps.length ? `<button class="btn danger-line sm" id="aFlat">一键全部平仓</button>` : "";
    const head = Q.head(`持仓与策略方向 · ${esc(Q.botShort(b))}`, `现在持仓 ${ps.length} 个。策略方向每根 K 线收盘后重新判断；和持仓方向不一致时，下次检查会自动调整`, flatBtn,
      tip("怎么看这张表", [["策略方向", "策略现在认为该做多、做空还是观望"], ["持仓方向", "手里实际拿着的仓位"], ["止损价", "价格碰到它就自动平仓；下面小字是逐仓强平价（越过它这笔保证金亏光，止损一定在它之前）"], ["5x 之类", "这笔永续的逐仓杠杆：按止损距离在设置的上下限之间自动选"], ["下一步", "准备开仓 / 准备平仓 / 继续持有等"],
        { note: "点一行看这个币的 K 线；「平仓」只平这一个币，之后要等信号变化才会再开同方向的仓。" }]));
    if (!b.enabled && b.id !== "main") return head + `<div class="empty">这个机器人还没打开，打开后才会判断</div>`;
    const shd = (S.shield || {})[b.id] || {}, lv = shd.symbols || {}, tr = shd.trail || {};
    if (!sg && !ps.length) return head + `<div class="empty">正在计算…</div>`;
    const rows = (sg && sg.rows) || [];
    const syms = [...new Set([...ps.map((p) => p.symbol), ...rows.map((r) => r.symbol)])];
    return head + shieldBar(b) + (sg && sg.error ? `<div class="warnbox">策略判断获取失败：${esc(sg.error)}</div>` : "") + `<div class="scroll"><table class="tbl"><thead><tr>
      <th>币种</th><th>策略方向</th><th>持仓方向</th><th class="r">数量</th><th class="r">开仓价</th><th class="r">现价</th><th class="r">盈亏 USDT</th><th class="r">止损价</th><th>下一步</th><th></th></tr></thead><tbody>
      ${syms.map((sym) => {
        const r = rows.find((x) => x.symbol === sym) || {}, p = ps.find((x) => x.symbol === sym);
        const q = Q.px(sym, p ? p.market : "perp"), px = q ? q.price : p ? p.mark_price : r.bar_close;
        const stop = p ? p.stop_price : r.state === "entry_pending" ? r.stop_price : null;
        const lvx = p ? p.leverage : r.state === "entry_pending" ? r.leverage : null, liq = p ? p.liq_price : r.state === "entry_pending" ? r.liq_price : null;
        const why = tip(`${Q.base(sym)} 详情`, [p ? ["开仓时间", Q.shT(p.entry_time, "short")] : null, p ? ["仓位金额", `${f2(p.notional)} USDT`] : null,
          p && p.leverage > 1 ? ["逐仓杠杆 / 保证金", `${p.leverage} 倍 / ${f2(p.margin)} USDT`] : !p && fin(lvx) && lvx > 1 ? ["计划杠杆", `${lvx} 倍逐仓`] : null,
          fin(liq) && liq > 0 ? ["强平价", `${fp(liq)}（越过它这笔保证金亏光；止损在它之前）`] : null,
          !p && fin(r.target_notional_usdt) && r.state !== "flat" ? ["计划金额", `${f2(r.target_notional_usdt)} USDT`] : null,
          { h: "开仓条件" }, { p: esc(r.entry_timing || "—") }, { h: "平仓条件" }, { p: esc(r.exit_timing || "—") }, r.warning ? { warn: esc(r.warning) } : null, r.error ? { warn: esc(r.error) } : null]);
        const brk = (lv[sym] || []).map((x) => `<span class="tag warn" title="${esc(x.why)}">${esc(x.name)}</span>`).join(" ");
        const stg = p && tr[sym] && tr[sym].entry_time === p.entry_time ? STAGE[tr[sym].stage] || "" : "";
        return `<tr class="click" data-goto="${esc(sym)}"><td>${symCell(sym)}${p && p.halted ? ' <span class="tag warn">已暂停</span>' : ""}${brk ? " " + brk : ""}</td>
          <td>${r.side ? sideTag(r.side) : r.error ? '<span class="tag down">出错</span>' : "—"}</td>
          <td class="nw">${p ? sideTag(p.side) : '<span class="muted2">不持仓</span>'}${p && fin(lvx) && lvx > 1 ? ` <small class="muted2 num">${lvx}x</small>` : ""}</td>
          <td class="r num">${p ? fp(p.qty) : "—"}</td><td class="r num">${p ? fp(p.entry_price) : "—"}</td>
          <td class="r num" data-px="${esc(sym)}:${esc(p ? p.market : "perp")}">${fp(px)}</td>
          <td class="r num ${p ? ud(p.upnl) : ""}">${p ? `${sgn(p.upnl)}<br><small>${fin(p.upnl_pct) ? spct(p.upnl_pct) : ""}</small>` : "—"}</td>
          <td class="r num">${fin(stop) && stop > 0 ? fp(stop) : "—"}${stg ? `<br><small class="up">移动止损·${stg}</small>` : ""}${fin(liq) && liq > 0 ? `<br><small class="muted2">强平 ${fp(liq)}</small>` : ""}</td>
          <td>${r.state ? stateTag(r.state) : "—"}</td>
          <td class="nw"><div class="btns" style="gap:6px;flex-wrap:nowrap;justify-content:flex-end;align-items:center">${why}${p ? `<button class="btn danger-line sm" data-close="${esc(sym)}">平仓</button>` : ""}</div></td></tr>`;
      }).join("")}</tbody></table></div>`;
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
    const fl = $("#aFlat", el); if (fl) fl.onclick = async () => { if (await Q.confirm(`平掉${Q.botShort(b)}的全部持仓？`, "按现价全部平仓。自动交易不会关闭，之后如果还有信号会重新开仓。", "全部平仓", true)) Q.act("全部平仓", () => Q.api(`/api/paper/flatten?${Q.botQ(b.id)}`, { method: "POST" }), () => paint(el)); };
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
    $$("[data-close]", el).forEach((x) => (x.onclick = async (e) => {
      e.stopPropagation();
      if (!(await Q.confirm(`平掉 ${Q.base(x.dataset.close)}？`, "按现价平掉这个币的仓位。之后要等信号变化才会再开同方向的仓。", "平仓", true))) return;
      Q.act("平仓", () => Q.api(`/api/positions/${x.dataset.close}/close?${Q.botQ(b.id)}`, { method: "POST" }), () => { Q.refreshCore().then(() => paint(el)); });
    }));
    $$("[data-goto]", el).forEach((x) => (x.onclick = (e) => { if (e.target.closest("[data-tip],[data-close]")) return; S.marketSym = x.dataset.goto; location.hash = "#/market"; }));
  }

  async function loadShield(el) {
    const b = Q.bot(); if (!b) return;
    try { (S.shield = S.shield || {})[b.id] = await Q.api(`/api/shield?${Q.botQ(b.id)}`); paint(el); } catch (e) { /* 风控状态拿不到时不影响页面 */ }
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
      paint(el); loadSig(el, false); loadShield(el);
    },
    refresh(el) { paint(el); loadSig(el, false); loadShield(el); },
    tick(el) { Q.paintPx(el); },
  };
})();
