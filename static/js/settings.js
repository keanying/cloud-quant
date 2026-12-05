/* 账户与实盘：数据来源（含一行连接状态）、实盘开关与检查项、两个交易所的 API 密钥。 */
(() => {
  "use strict";
  const { tip, $, $$, esc, shT, S } = Q;
  const PHRASE = "我已了解实盘交易可能亏损全部资金";
  let cfg = null, keys = null, stream = null;

  function venueCard() {
    return Q.head("数据来源", "价格和 K 线从哪个交易所拿；开实盘时也在这个交易所下单", "",
        tip("数据来源", ["K 线、价格、资金费率、主动买卖量都来自所选交易所的官方公开接口", "有模拟持仓时不能切换（开仓价和止损要用同一个交易所的价格）"])) +
      `<div class="seg soft" role="group" aria-label="数据来源" style="align-self:flex-start">${["okx", "gate"].map((v) => `<button type="button" data-venue="${v}" aria-pressed="${cfg.venue === v}">${v === "okx" ? "OKX" : "Gate.io"}</button>`).join("")}</div>
      <div id="sStream">${streamLine()}</div>`;
  }

  /** 一行连接状态，细节收进叹号。 */
  function streamLine() {
    const cs = (S.live && S.live.connections) || (stream && stream.connections) || [];
    const ok = (c) => /open|connected|live/i.test(c.status || "");
    if (!cs.length) return '<p class="muted2" style="margin:0">正在检查行情连接…</p>';
    const bad = cs.filter((c) => !ok(c)).length;
    const t = tip("行情连接", [...cs.map((c) => [esc(c.name), `${ok(c) ? "已连接" : esc(c.status || "未连接")}${c.last_msg_age_sec == null ? "" : ` · ${Math.round(c.last_msg_age_sec)} 秒前有消息`}${c.reconnects ? ` · 重连 ${c.reconnects} 次` : ""}`]),
      ...cs.filter((c) => c.last_error).map((c) => ({ warn: `${esc(c.name)}：${esc(c.last_error)}` })),
      { note: "断线时会自动用 REST 接口补数据并重连。长时间连不上通常是网络或代理问题。" }]);
    return `<p style="margin:0;display:flex;gap:8px;align-items:center" class="${bad ? "down" : "up"}">${bad ? `有 ${bad} 个行情连接断开，正在重连` : "行情连接正常"} ${t}</p>`;
  }

  function keyCard(ex) {
    const k = (keys || {})[ex] || {}, okx = ex === "okx";
    const demo = okx ? cfg.live.okx_demo : cfg.live.gate_testnet;
    return `<section class="card w1">${Q.head(`${okx ? "OKX" : "Gate.io"} API 密钥 ${k.configured ? '<span class="tag up">已填写</span>' : '<span class="tag gray">未填写</span>'}`, "只有开实盘才需要。只开「交易」权限，不要开提现权限", "",
        tip(`${okx ? "OKX" : "Gate.io"} 密钥`, ["密钥加密后只保存在这台电脑的 data 目录，页面只显示掩码", "「测试连接」只查余额，不下单", okx ? "模拟盘：用 OKX 模拟盘的 API 密钥" : "测试网：用 Gate 测试网的 API 密钥"]))}
      ${k.configured ? `<div class="list"><div class="it"><span>API Key</span><b class="num">${esc(k.api_key_masked || "")}</b></div></div>` : ""}
      <form class="form" data-keys="${ex}" style="grid-template-columns:1fr">
        <label class="field">API Key<input name="api_key" autocomplete="off" placeholder="${k.configured ? "不改就留空" : ""}"></label>
        <label class="field">Secret<input name="secret" type="password" autocomplete="off"></label>
        ${okx ? '<label class="field">Passphrase<input name="passphrase" type="password" autocomplete="off"></label>' : ""}</form>
      <div class="list"><div class="it"><span>${okx ? "用 OKX 模拟盘（不花真钱）" : "用 Gate 测试网（不花真钱）"}</span><button class="switch" role="switch" aria-checked="${!!demo}" aria-label="${okx ? "模拟盘" : "测试网"}" data-demo="${ex}"><span></span></button></div></div>
      <div class="btns"><button class="btn dark sm" data-save="${ex}">保存</button><button class="btn line sm" data-test="${ex}" ${k.configured ? "" : "disabled"}>测试连接</button><button class="btn danger-line sm" data-del="${ex}" ${k.configured ? "" : "disabled"}>删除</button></div></section>`;
  }

  function liveCard() {
    const lv = cfg.live, at = S.at || {}, rs = at.live_block_reasons || [];
    const armed = lv.mode === "live" && lv.live_enabled;
    return Q.head(`实盘交易 ${at.live_gate_open ? '<span class="tag down">真钱下单中</span>' : '<span class="tag gray">未开启</span>'}`,
        at.live_gate_open ? "主策略正在向交易所发真实订单" : `现在是模拟交易，不花真钱。要开实盘，下面 5 项都要满足（已满足 ${5 - Math.min(5, rs.length)} 项）`,
        `<button class="switch" role="switch" aria-checked="${armed}" aria-label="实盘开关" id="sLive"><span></span></button>`,
        tip("实盘", [{ warn: "实盘交易可能亏损全部本金。" }, "只有主策略会下真实订单；其他机器人永远只做模拟", "多空都用 USDT 永续合约，1 倍杠杆",
          { h: "5 项检查" }, "模式切到实盘", "实盘开关打开", "输入风险确认语", "启动时设置环境变量 QTW_ALLOW_LIVE_ORDERS=1（run.py 默认不设）", "交易所 API 密钥填写完整"])) +
      `<div class="gate">${at.live_gate_open ? '<div class="g ok"><i>✓</i><span>全部满足：主策略会向交易所发真实订单</span></div>' : rs.map((r) => `<div class="g"><i>✕</i><span>${esc(r)}</span></div>`).join("")}</div>`;
  }

  function paint(el) {
    el.innerHTML = `<div class="row"><section class="card w1" id="sVenue">${venueCard()}</section><section class="card w2" id="sLiveBox">${liveCard()}</section></div>
      <div class="row">${keyCard("okx")}${keyCard("gate")}</div>`;
    bind(el);
  }

  async function reload() {
    [cfg, keys, stream] = await Promise.all([Q.api("/api/settings"), Q.api("/api/keys").catch(() => ({})), Q.api("/api/stream/status").catch(() => null)]);
  }

  function bind(el) {
    $$("[data-venue]", el).forEach((b) => (b.onclick = async () => {
      if (b.dataset.venue === cfg.venue) return;
      if (!(await Q.confirm(`改用 ${b.textContent} 的数据？`, "价格、K 线、资金费率和主动买卖量都会改用这个交易所的官方数据。有模拟持仓时不能切换。", "切换"))) return;
      Q.act("切换数据来源", () => Q.api("/api/settings", { method: "PUT", body: { venue: b.dataset.venue } }), async () => { await reload(); paint(el); });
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
      if (await Q.confirm("删除密钥？", "从这台电脑上删除这个交易所的 API 密钥。", "删除", true)) Q.act("删除密钥", () => Q.api(`/api/keys/${b.dataset.del}`, { method: "DELETE" }), async () => { await reload(); paint(el); });
    }));
    $$("[data-demo]", el).forEach((b) => (b.onclick = () => {
      const ex = b.dataset.demo, k = ex === "okx" ? "okx_demo" : "gate_testnet";
      Q.act(ex === "okx" ? "模拟盘开关" : "测试网开关", () => Q.api("/api/live", { method: "PUT", body: { [k]: !cfg.live[k], confirm_phrase: cfg.live.confirm_phrase } }), async () => { await reload(); paint(el); });
    }));
    $("#sLive", el).onclick = async () => {
      const on = cfg.live.mode === "live" && cfg.live.live_enabled;
      if (on) return Q.act("关闭实盘", () => Q.api("/api/live", { method: "PUT", body: { mode: "paper", live_enabled: false } }), async () => { await reload(); paint(el); });
      const c = await Q.confirm("开启实盘？", `开启后，如果 5 项检查全部满足，主策略会用真钱在 ${cfg.venue.toUpperCase()} 下单（USDT 永续，1 倍杠杆）。请输入下面这句话确认：`, "开启实盘", true,
        `<input class="inp" id="sPhrase" placeholder="${PHRASE}" autocomplete="off"><div class="muted2" style="font-size:.8rem">${esc(PHRASE)}</div>`);
      if (!c) return;
      const phrase = c.querySelector("#sPhrase").value.trim();
      Q.act("开启实盘", () => Q.api("/api/live", { method: "PUT", body: { mode: "live", live_enabled: true, confirm_phrase: phrase } }), async () => { await reload(); paint(el); });
    };
  }

  Q.pages.settings = {
    every: 10000,
    async render(el) { if (!S.at) await Q.refreshCore(); await reload(); paint(el); },
    async refresh(el) { const box = $("#sStream", el); if (box) { const h = streamLine(); if (box._h !== h) { box.innerHTML = h; box._h = h; } } const lb = $("#sLiveBox", el); if (lb && !document.activeElement.closest?.("form")) { const h = liveCard(); if (lb._h !== h) { lb.innerHTML = h; lb._h = h; bind(el); } } },
  };
})();
