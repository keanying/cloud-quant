/* API 与实盘：行情源、行情连接状态、交易所密钥（加密保存在本机）、实盘开关与闸门。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, shT, S } = Q;
  const PHRASE = "我已了解实盘交易可能亏损全部资金";
  let cfg = null, keys = null, stream = null;

  function venueCard() {
    return `<h2>行情源 ${tip("行情源", ["K 线、标记价、资金费率、主动买卖量都来自所选交易所的官方公共接口", "有纸面持仓时不能切换（入场价与止损要用同一交易所价格）", "实盘也在这个交易所下单"])}</h2>
      <div class="seg soft" role="group" aria-label="行情源">${["okx", "gate"].map((v) => `<button type="button" data-venue="${v}" aria-pressed="${cfg.venue === v}">${v === "okx" ? "OKX" : "Gate.io"}</button>`).join("")}</div>`;
  }

  function streamCard() {
    const st = (S.live && S.live.stream) || {}, cs = (S.live && S.live.connections) || (stream && stream.connections) || [];
    const ok = (c) => /open|connected|live/i.test(c.status || "");
    return `<h2>行情连接 ${tip("行情连接", ["优先用官方 WebSocket 推送；断线时自动用 REST 兜底，并按退避重连", "推送内容：现货最新价、永续标记价、K 线、永续逐笔成交（1 分钟主动量）", { note: "长时间连不上通常是网络或代理问题；run.py 会自动探测本机常见代理端口。" }])}<span class="sub">${esc(st.mode || "—")}</span></h2>
      ${cs.length ? `<div class="list">${cs.map((c) => `<div class="it"><span>${esc(c.name)} ${tip(c.name, [["状态", esc(c.status || "—")], ["地址", esc(c.url || "—")], ["上次消息", c.last_msg_age_sec == null ? "—" : `${Math.round(c.last_msg_age_sec)} 秒前`], ["重连次数", esc(c.reconnects ?? 0)], c.last_error ? { warn: esc(c.last_error) } : null])}</span>
        <b class="${ok(c) ? "up" : "down"}">${ok(c) ? "已连接" : esc(c.status || "未连接")}</b></div>`).join("")}</div>` : '<div class="empty">等待连接信息…</div>'}`;
  }

  function keyCard(ex) {
    const k = (keys || {})[ex] || {}, okx = ex === "okx";
    const demo = okx ? cfg.live.okx_demo : cfg.live.gate_testnet;
    return `<section class="card w1"><h2>${okx ? "OKX" : "Gate.io"} API ${tip(`${okx ? "OKX" : "Gate.io"} 密钥`, ["密钥用本机主密钥加密后保存在 data 目录，页面只显示掩码", "只需要「交易」权限，<b>不要</b>开提现权限", "「测试连接」只查余额，不下单",
        okx ? "模拟盘：请求带 x-simulated-trading: 1，需使用 OKX 模拟盘 API" : "测试网：使用 Gate 测试网地址"])}<span class="sub">${k.configured ? '<span class="tag up">已配置</span>' : '<span class="tag gray">未配置</span>'}</span></h2>
      ${k.configured ? `<div class="list"><div class="it"><span>API Key</span><b class="num">${esc(k.api_key_masked || "")}</b></div></div>` : ""}
      <form class="form" data-keys="${ex}" style="grid-template-columns:1fr">
        <label class="field">API Key<input name="api_key" autocomplete="off" placeholder="${k.configured ? "留空则不修改" : ""}"></label>
        <label class="field">Secret<input name="secret" type="password" autocomplete="off"></label>
        ${okx ? '<label class="field">Passphrase<input name="passphrase" type="password" autocomplete="off"></label>' : ""}</form>
      <div class="list"><div class="it"><span>${okx ? "使用模拟盘" : "使用测试网"}</span><button class="switch" role="switch" aria-checked="${!!demo}" aria-label="${okx ? "模拟盘" : "测试网"}" data-demo="${ex}"><span></span></button></div></div>
      <div class="btns"><button class="btn dark sm" data-save="${ex}">保存</button><button class="btn line sm" data-test="${ex}" ${k.configured ? "" : "disabled"}>测试连接</button><button class="btn danger-line sm" data-del="${ex}" ${k.configured ? "" : "disabled"}>删除</button></div></section>`;
  }

  function liveCard() {
    const lv = cfg.live, at = S.at || {}, rs = at.live_block_reasons || [];
    const armed = lv.mode === "live" && lv.live_enabled;
    return `<h2>实盘 ${tip("实盘", [{ warn: "实盘交易可能亏损全部本金。" }, "只有主策略会发实盘单；附加机器人永远只做纸面", "多空都在 USDT 永续，1 倍保证金", { h: "5 道闸门" }, "模式切到实盘", "实盘开关打开", "输入风险确认语", "启动时设置环境变量 QTW_ALLOW_LIVE_ORDERS=1（run.py 默认 0）", "交易所 API 密钥完整配置"])}
        <span class="sub">${at.live_gate_open ? '<span class="tag down">闸门全开</span>' : `<span class="tag gray">${5 - Math.min(5, rs.length)} / 5 通过</span>`}</span></h2>
      <div class="list"><div class="it"><span>实盘开关</span><button class="switch" role="switch" aria-checked="${armed}" aria-label="实盘开关" id="sLive"><span></span></button></div></div>
      <div class="gate">${at.live_gate_open ? '<div class="g ok"><i>✓</i><span>全部通过：主策略会向交易所发真实订单</span></div>' : rs.map((r) => `<div class="g"><i>✕</i><span>${esc(r)}</span></div>`).join("")}</div>`;
  }

  function paint(el) {
    el.innerHTML = `<div class="row"><section class="card w1" id="sVenue">${venueCard()}</section><section class="card w2" id="sStream">${streamCard()}</section></div>
      <div class="row">${keyCard("okx")}${keyCard("gate")}<section class="card w1" id="sLiveBox">${liveCard()}</section></div>`;
    bind(el);
  }

  async function reload() {
    [cfg, keys, stream] = await Promise.all([Q.api("/api/settings"), Q.api("/api/keys").catch(() => ({})), Q.api("/api/stream/status").catch(() => null)]);
  }

  function bind(el) {
    $$("[data-venue]", el).forEach((b) => (b.onclick = async () => {
      if (b.dataset.venue === cfg.venue) return;
      if (!(await Q.confirm(`切换行情源到 ${b.textContent}？`, "K 线、标记价、资金费率与主动买卖量都会改用新交易所的官方数据。有纸面持仓时会被拒绝。", "切换"))) return;
      Q.act("切换行情源", () => Q.api("/api/settings", { method: "PUT", body: { venue: b.dataset.venue } }), async () => { await reload(); paint(el); });
    }));
    $$("[data-save]", el).forEach((b) => (b.onclick = () => {
      const ex = b.dataset.save, f = $(`[data-keys="${ex}"]`, el), body = {};
      for (const [k, v] of new FormData(f).entries()) if (v.trim()) body[k] = v.trim();
      if (!Object.keys(body).length) return Q.toast("没有填写任何字段", true);
      Q.act("保存密钥", () => Q.api(`/api/keys/${ex}`, { method: "PUT", body }), async () => { await reload(); paint(el); });
    }));
    $$("[data-test]", el).forEach((b) => (b.onclick = async () => {
      b.disabled = true;
      try { const r = await Q.api(`/api/keys/${b.dataset.test}/test`, { method: "POST" }); Q.toast(r.message, !r.ok, 7000); } catch (e) { Q.toast(e.message, true); }
      b.disabled = false;
    }));
    $$("[data-del]", el).forEach((b) => (b.onclick = async () => {
      if (await Q.confirm("删除密钥？", "从本机加密存储里删除该交易所的 API 密钥。", "删除", true)) Q.act("删除密钥", () => Q.api(`/api/keys/${b.dataset.del}`, { method: "DELETE" }), async () => { await reload(); paint(el); });
    }));
    $$("[data-demo]", el).forEach((b) => (b.onclick = () => {
      const ex = b.dataset.demo, k = ex === "okx" ? "okx_demo" : "gate_testnet";
      Q.act(ex === "okx" ? "模拟盘开关" : "测试网开关", () => Q.api("/api/live", { method: "PUT", body: { [k]: !cfg.live[k], confirm_phrase: cfg.live.confirm_phrase } }), async () => { await reload(); paint(el); });
    }));
    $("#sLive", el).onclick = async () => {
      const on = cfg.live.mode === "live" && cfg.live.live_enabled;
      if (on) return Q.act("关闭实盘", () => Q.api("/api/live", { method: "PUT", body: { mode: "paper", live_enabled: false } }), async () => { await reload(); paint(el); });
      const c = await Q.confirm("开启实盘", `开启后，若 5 道闸门全部通过，主策略会向 ${cfg.venue.toUpperCase()} 发真实订单（USDT 永续 1 倍）。请输入确认语：`, "开启实盘", true,
        `<input class="inp" id="sPhrase" placeholder="${PHRASE}" autocomplete="off"><div class="muted2" style="font-size:.8rem">${esc(PHRASE)}</div>`);
      if (!c) return;
      const phrase = c.querySelector("#sPhrase").value.trim();
      Q.act("开启实盘", () => Q.api("/api/live", { method: "PUT", body: { mode: "live", live_enabled: true, confirm_phrase: phrase } }), async () => { await reload(); paint(el); });
    };
  }

  Q.pages.settings = {
    every: 10000,
    async render(el) { if (!S.at) await Q.refreshCore(); await reload(); paint(el); },
    async refresh(el) { const box = $("#sStream", el); if (box) { const h = streamCard(); if (box._h !== h) { box.innerHTML = h; box._h = h; } } const lb = $("#sLiveBox", el); if (lb && !document.activeElement.closest?.("form")) { const h = liveCard(); if (lb._h !== h) { lb.innerHTML = h; lb._h = h; bind(el); } } },
  };
})();
