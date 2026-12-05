/* QTW v3 前端核心：工具函数、API、路由、实时推送、外壳。所有数字都来自后端，前端不生成任何价格。 */
(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fin = (x) => x !== null && x !== undefined && x !== "" && isFinite(x);
  const f2 = (x, d = 2) => (fin(x) ? Number(x).toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—");
  const fp = (x, d = 6) => (fin(x) ? Number(Number(x).toPrecision(d)).toLocaleString("zh-CN", { maximumFractionDigits: 10 }) : "—");
  const pct = (x, d = 2) => (fin(x) ? (x * 100).toFixed(d) + "%" : "—");
  const sgn = (x, d = 2) => (fin(x) ? (x > 0 ? "+" : "") + f2(x, d) : "—");
  const spct = (x, d = 2) => (fin(x) ? (x > 0 ? "+" : "") + pct(x, d) : "—");
  const ud = (x) => (fin(x) ? (x > 0 ? "up" : x < 0 ? "down" : "") : "");
  const TZ = "Asia/Shanghai";
  const shT = (iso, opt = "full") => {
    if (!iso) return "—";
    const d = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
    if (isNaN(d)) return esc(iso);
    const o = { timeZone: TZ, hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" };
    if (opt === "full") o.second = "2-digit";
    if (opt === "date") { delete o.hour; delete o.minute; o.year = "numeric"; }
    return d.toLocaleString("zh-CN", o);
  };
  const ago = (iso) => {
    const t = new Date(iso).getTime(); if (!t) return "—";
    const s = Math.max(0, (Date.now() - t) / 1000);
    return s < 60 ? `${Math.round(s)} 秒前` : s < 3600 ? `${Math.round(s / 60)} 分钟前` : s < 86400 ? `${Math.round(s / 3600)} 小时前` : `${Math.round(s / 86400)} 天前`;
  };
  const COIN = { BTC: "#f7931a", ETH: "#627eea", BNB: "#e0a800", SOL: "#7b4dd8", XRP: "#23292f", ADA: "#0033ad", DOGE: "#c2a633", AVAX: "#e84142", LINK: "#2a5ada", LTC: "#345d9d", DOT: "#e6007a", TRX: "#d8222a" };
  const base = (sym) => String(sym || "").replace(/USDT$/, "");
  const coin = (sym, cls = "") => { const b = base(sym); let bg = COIN[b]; if (!bg) { let h = 0; for (const c of b) h = (h * 31 + c.charCodeAt(0)) % 360; bg = `hsl(${h} 45% 42%)`; } return `<span class="coin ${cls}" style="background:${bg}" aria-hidden="true">${esc(b.slice(0, 4))}</span>`; };
  const symCell = (sym) => `<span class="sym">${coin(sym)}${esc(base(sym))}</span>`;
  const SIDE = { long: ["做多", "up"], short: ["做空", "down"], flat: ["空仓", "gray"] };
  const MKT = { perp: "USDT 永续", spot: "现货", "-": "—" };
  const STATE = {
    holding: ["持有中", "up"], exit_pending: ["待离场", "warn"], entry_pending: ["待入场", "up"], flat: ["空仓", "gray"],
    blocked: ["止损锁定", "warn"], trend_wait: ["等趋势", "gray"], regime_wait: ["BTC 熊市过滤", "warn"], chop_wait: ["震荡过滤", "gray"],
    short_paused: ["空头熔断", "warn"], halted: ["已暂停", "warn"], held_outside: ["池外持仓", "warn"],
  };
  const sideTag = (s) => { const [l, c] = SIDE[s] || SIDE.flat; return `<span class="tag ${c}">${l}</span>`; };
  const stateTag = (s) => { const [l, c] = STATE[s] || [s || "—", "gray"]; return `<span class="tag ${c}">${esc(l)}</span>`; };

  const ICON = {
    home: '<rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" width="7" height="7" rx="2"/>',
    auto: '<rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 4v4M9 13h.01M15 13h.01M9.5 16h5"/>',
    market: '<path d="M5 20V10M10 20V4M15 20v-7M20 20V8"/>',
    backtest: '<path d="M4 19l5-6 4 3 7-9"/><path d="M4 4v16h16"/>',
    orders: '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4M16 3v4M4 10h16M8 14h4"/>',
    risk: '<path d="M12 3l7 3v6c0 4.4-3 7.6-7 9-4-1.4-7-4.6-7-9V6z"/><path d="M9 12l2 2 4-4"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17h.01"/>',
  };
  const ic = (n, s = 20) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[n] || ""}</svg>`;

  const NAV = [
    ["home", "首页", ["账户总览、运行状态、关键指标", "行情速览：USDT 永续标记价，官方公共推送实时更新", "持仓与最新动态（成交 + 信号变化）", "顶部可切换机器人：主策略 / 附加机器人各有独立纸面账本"]],
    ["auto", "量化自动交易", ["7×24 全天自动做多 / 做空", "多空都走 USDT 永续，1 倍保证金", "推送价越过止损 / 止盈线立即离场，另有 15 秒兜底轮询", "永续持仓按官方资金费率记资金费"]],
    ["market", "行情与信号", ["实时 K 线，SMA 快 / 慢 / 趋势线与信号标记", "主动买卖量机器人显示 8 个周期的主动量热力条", "点击币种查看方向、状态与进出场时机"]],
    ["backtest", "回测报告", ["交易所官方历史 K 线，信号用已收盘 K 线、下一根开盘成交", "按 taker 手续费计费，不计资金费", "主动买卖量机器人用 Gate 官方 5m K 线 + 主动量统计（最近约 34 天）"]],
    ["orders", "持仓与成交", ["纸面持仓：平仓、暂停 / 恢复、一键清仓", "交易记录：开平配对，含手续费与资金费", "成交流水与下单路由日志"]],
    ["risk", "风控与策略", ["自动交易开关、实时止损、资金费记账", "策略参数、风控上限、手续费、标的池", "附加机器人（1h 双均线、多周期主动买卖量）"]],
    ["settings", "API 与实盘", ["行情源 OKX / Gate", "交易所 API 密钥加密保存在本机", "实盘需 5 道闸门全部通过，默认纸面"]],
    ["help", "帮助", ["交易规则、各页面说明与风险提示"]],
  ];

  const S = { page: "home", bot: localStorage.getItem("qtw.bot") || "main", status: null, at: null, live: null, sig: {}, sigAt: {}, prevPx: {} };

  /* ---------- 叹号收拢说明 ----------
   * Q.tip(title, items)：items 可以是 HTML 字符串，或数组：
   *   "文字" → 要点；["键", "值"] → 键值行；{h:"小标题"}；{p:"段落"}；{warn:"警示"}；{note:"备注"}
   * 返回一个小圆叹号按钮的 HTML，点击 / 悬停弹出格式化的内容。 */
  const TIPS = new Map();
  const fmtTip = (title, items) => {
    if (typeof items === "string") return (title ? `<div class="tp-t">${esc(title)}</div>` : "") + `<div class="tp-p">${items}</div>`;
    const out = title ? [`<div class="tp-t">${esc(title)}</div>`] : [];
    let ul = [], kv = [];
    const flush = () => { if (ul.length) out.push(`<ul>${ul.join("")}</ul>`); if (kv.length) out.push(`<div class="tp-kv">${kv.join("")}</div>`); ul = []; kv = []; };
    for (const it of items || []) {
      if (it == null || it === "") continue;
      if (typeof it === "string") { if (kv.length) flush(); ul.push(`<li>${it}</li>`); }
      else if (Array.isArray(it)) { if (ul.length) flush(); kv.push(`<span>${it[0]}</span><b>${it[1]}</b>`); }
      else { flush(); if (it.h) out.push(`<div class="tp-h">${it.h}</div>`); if (it.p) out.push(`<p class="tp-p">${it.p}</p>`); if (it.warn) out.push(`<div class="tp-w">${it.warn}</div>`); if (it.note) out.push(`<div class="tp-n">${it.note}</div>`); }
    }
    flush();
    return out.join("");
  };
  const tip = (title, items, label = "说明") => {
    const html = fmtTip(title, items);
    let h = 0; for (let i = 0; i < html.length; i++) h = (h * 31 + html.charCodeAt(i)) | 0;  // 同样内容 → 同一个 id，避免重绘抖动
    const id = "t" + (h >>> 0).toString(36);
    if (!TIPS.has(id)) { TIPS.set(id, html); if (TIPS.size > 800) TIPS.delete(TIPS.keys().next().value); }
    return `<button type="button" class="tipi" data-tip="${id}" aria-label="${esc(label)}" aria-expanded="false">!</button>`;
  };
  let tipBtn = null, tipPinned = false, tipHide = 0;
  const placeTip = (btn) => {
    const pop = $("#tipPop"); if (!pop) return;
    const html = TIPS.get(btn.dataset.tip); if (!html) return;
    if (tipBtn && tipBtn !== btn) tipBtn.setAttribute("aria-expanded", "false");
    tipBtn = btn; btn.setAttribute("aria-expanded", "true");
    pop.innerHTML = html; pop.classList.remove("hidden");
    const r = btn.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight, vw = innerWidth, vh = innerHeight;
    let x = Math.min(Math.max(12, r.left + r.width / 2 - 24), vw - w - 12), y = r.bottom + 8;
    if (y + h > vh - 12 && r.top - h - 8 > 12) y = r.top - h - 8;
    pop.style.left = x + "px"; pop.style.top = Math.max(12, y) + "px";
  };
  const closeTip = () => { const pop = $("#tipPop"); if (pop) pop.classList.add("hidden"); if (tipBtn) tipBtn.setAttribute("aria-expanded", "false"); tipBtn = null; tipPinned = false; };
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("[data-tip]");
    if (b) { e.preventDefault(); e.stopPropagation(); if (tipBtn === b && tipPinned) closeTip(); else { placeTip(b); tipPinned = true; } return; }
    if (!(e.target.closest && e.target.closest("#tipPop"))) closeTip();
  }, true);
  document.addEventListener("mouseover", (e) => {
    const b = e.target.closest && e.target.closest("[data-tip]");
    if (b && !tipPinned) { clearTimeout(tipHide); placeTip(b); }
    else if (!tipPinned && tipBtn && !(e.target.closest && e.target.closest("#tipPop"))) { clearTimeout(tipHide); tipHide = setTimeout(() => { if (!tipPinned) closeTip(); }, 160); }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeTip(); });
  addEventListener("scroll", () => { if (tipBtn && !tipPinned) closeTip(); else if (tipBtn) placeTip(tipBtn); }, true);
  addEventListener("resize", closeTip);

  const Q = (window.Q = { tip, $, $$, esc, fin, f2, fp, pct, sgn, spct, ud, shT, ago, coin, symCell, base, sideTag, stateTag, SIDE, MKT, STATE, ic, S, pages: {}, NAV });

  /* ---------- API / 提示 / 弹窗 ---------- */
  Q.api = async (path, opt = {}) => {
    const o = { headers: { "Content-Type": "application/json" }, ...opt };
    if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
    const r = await fetch(path, o);
    let j = null; try { j = await r.json(); } catch (_) { /* 非 JSON */ }
    if (!r.ok) throw new Error((j && (j.detail || j.error || j.message)) || `HTTP ${r.status}`);
    return j;
  };
  Q.toast = (msg, err = false, ms = 3600) => { const t = $("#toast"); t.textContent = msg; t.className = "toast show" + (err ? " err" : ""); clearTimeout(t._h); t._h = setTimeout(() => (t.className = "toast"), ms); };
  Q.confirm = (title, body, ok = "确定", danger = false, extra = "") => new Promise((res) => {
    const m = $("#modal"), c = $("#modalCard");
    c.innerHTML = `<h2 id="modalTitle">${esc(title)}</h2><div class="muted">${body}</div>${extra}<div class="btns" style="justify-content:flex-end"><button class="btn line" data-x>取消</button><button class="btn ${danger ? "danger" : "dark"}" data-ok>${esc(ok)}</button></div>`;
    m.classList.remove("hidden");
    const done = (v) => { m.classList.add("hidden"); document.removeEventListener("keydown", key); res(v); };
    const key = (e) => { if (e.key === "Escape") done(false); };
    document.addEventListener("keydown", key);
    c.querySelector("[data-x]").onclick = () => done(false);
    c.querySelector("[data-ok]").onclick = () => done(extra ? c : true);
    m.onclick = (e) => { if (e.target === m) done(false); };
    c.querySelector("[data-ok]").focus();
  });
  Q.act = async (label, fn, after) => {
    try {
      const r = await fn();
      const ev = r && Array.isArray(r.events) && r.events.length ? " · " + r.events.slice(0, 3).join("；") : "";
      Q.toast(label + "：完成" + ev);
      return r;
    } catch (e) { Q.toast(label + "失败：" + e.message, true, 6000); return null; }
    finally { await Q.refreshCore(); after ? after() : Q.rerender(); }
  };
  Q.botQ = (b = S.bot) => (b && b !== "main" ? `bot=${encodeURIComponent(b)}` : "");
  Q.bot = () => (S.at ? S.at.bots.find((b) => b.id === S.bot) || S.at.bots[0] : null);

  /* ---------- 图表（Lightweight Charts，autoSize 随容器缩放） ---------- */
  const charts = new Set();
  const tsOf = (t) => (typeof t === "number" ? t : Math.floor(new Date(t).getTime() / 1000));
  Q.series = (pts, key = "equity") => {
    const m = new Map();
    for (const p of pts || []) { const t = tsOf(p.time); const v = Number(p[key]); if (t && isFinite(v)) m.set(t, v); }
    return [...m.entries()].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value }));
  };
  Q.chart = (el, opt = {}) => {
    if (!window.LightweightCharts) { el.innerHTML = '<div class="ph">图表库未加载</div>'; return null; }
    const light = opt.onDark;
    const fmt = (t) => shT(typeof t === "object" ? Date.UTC(t.year, t.month - 1, t.day) / 1000 : t, "short");
    const c = LightweightCharts.createChart(el, {
      autoSize: true,
      layout: { attributionLogo: false, background: { type: "solid", color: "transparent" }, textColor: light ? "rgba(255,255,255,.85)" : "#4A514C", fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11 },
      grid: { vertLines: { color: light ? "rgba(255,255,255,.08)" : "#F0EEE9" }, horzLines: { color: light ? "rgba(255,255,255,.12)" : "#F0EEE9" } },
      rightPriceScale: { borderColor: light ? "rgba(255,255,255,.2)" : "#E4E1DA" },
      timeScale: { borderColor: light ? "rgba(255,255,255,.2)" : "#E4E1DA", timeVisible: true, secondsVisible: false,
        tickMarkFormatter: (t, type) => { const d = new Date((typeof t === "object" ? Date.UTC(t.year, t.month - 1, t.day) / 1000 : t) * 1000);
          const o = { timeZone: TZ, hour12: false }; if (type <= 1) { o.year = "numeric"; o.month = "2-digit"; } else if (type === 2) { o.month = "2-digit"; o.day = "2-digit"; } else { o.hour = "2-digit"; o.minute = "2-digit"; }
          return d.toLocaleString("zh-CN", o); } },
      localization: { locale: "zh-CN", timeFormatter: fmt },
      crosshair: { mode: 0 },
      handleScroll: opt.static ? false : true, handleScale: opt.static ? false : true,
      ...(opt.options || {}),
    });
    charts.add(c);
    return c;
  };
  Q.area = (el, data, opt = {}) => {
    el.innerHTML = "";
    if (!data || data.length < 2) { el.innerHTML = `<div class="ph">${esc(opt.empty || "还没有足够的数据点")}</div>`; return null; }
    const c = Q.chart(el, opt); if (!c) return null;
    const s = c.addAreaSeries({ lineColor: opt.onDark ? "#FFFFFF" : "#55725F", topColor: opt.onDark ? "rgba(255,255,255,.35)" : "rgba(143,168,151,.45)", bottomColor: "rgba(143,168,151,0)", lineWidth: 2, priceLineVisible: false });
    s.setData(data); c.timeScale().fitContent();
    return { c, s };
  };
  const dropCharts = () => { for (const c of charts) { try { c.remove(); } catch (_) { /* ignore */ } } charts.clear(); };

  /* ---------- 共享数据 ---------- */
  Q.refreshCore = async () => {
    try { S.at = await Q.api("/api/autotrade"); } catch (e) { S.atErr = e.message; }
    renderPills(); renderBotSeg();
  };
  Q.refreshStatus = async () => { try { S.status = await Q.api("/api/status"); } catch (e) { S.statusErr = e.message; } };
  Q.signals = async (bot = S.bot, force = false) => {
    const now = Date.now();
    if (!force && S.sig[bot] && now - (S.sigAt[bot] || 0) < 60000) return S.sig[bot];
    S.sigAt[bot] = now;
    try { S.sig[bot] = await Q.api(`/api/signals?quotes=false&${Q.botQ(bot)}`); } catch (e) { S.sig[bot] = { error: e.message, rows: [] }; }
    return S.sig[bot];
  };
  /** 实时价：优先 SSE 推送里的官方报价（永续标记价 / 现货最新价）。拿不到返回 null，绝不编造。 */
  Q.px = (sym, mkt = "perp") => { const p = S.live && S.live.prices && S.live.prices[sym] && S.live.prices[sym][mkt]; return p && fin(p.price) ? p : null; };

  /* ---------- 外壳 ---------- */
  function renderRail() {
    $("#rail").innerHTML = NAV.map(([id, label]) => `<a href="#/${id}" aria-label="${label}" ${S.page === id ? 'aria-current="page"' : ""}>${ic(id)}<span class="tip">${label}</span></a>`).join("") + '<span class="sep"></span><span class="me" title="kean">K</span>';
  }
  function renderPills() {
    const d = S.at, lv = S.live;
    if (!d) { $("#pills").innerHTML = `<span class="pill bad"><i></i>${esc(S.atErr ? "后端不可用：" + S.atErr : "连接中…")}</span>`; return; }
    const rt = d.realtime || {}, tw = rt.tick_watcher || {};
    const st = (lv && lv.stream) || {};
    const fresh = st.quotes_ws_fresh ?? rt.quotes_ws_fresh;
    const mode = st.mode || rt.stream_mode;
    const strm = fresh ? ["ok", `${d.venue.toUpperCase()} 实时推送`] : mode ? ["warn", `${d.venue.toUpperCase()} · ${mode === "rest" ? "REST 兜底" : mode}`] : ["bad", "行情未连接"];
    $("#pills").innerHTML = [
      `<a class="pill ${strm[0]}" href="#/settings" title="行情连接状态，点击查看"><i></i>${esc(strm[1])}</a>`,
      `<span class="pill ${tw.running && rt.tick_stops ? "ok" : "warn"}" title="推送价一越过止损 / 止盈线就立即离场，另有 15 秒兜底轮询"><i></i>实时止损${tw.running && rt.tick_stops ? "" : "（关）"}</span>`,
      `<a class="pill ${d.worker.running ? "ok" : "bad"}" href="#/auto"><i></i>自动交易${d.worker.running ? "运行中" : "已停止"}</a>`,
      d.mode === "live" ? `<a class="pill live" href="#/settings"><i></i>实盘</a>` : `<a class="pill ok" href="#/settings" title="纸面模拟：不下真实订单"><i></i>纸面模拟</a>`,
    ].join("");
    $$("#pills a").forEach((a) => (a.style.textDecoration = "none", a.style.color = "inherit"));
  }
  function renderBotSeg() {
    const d = S.at; if (!d) return;
    if (!d.bots.find((b) => b.id === S.bot)) S.bot = "main";
    $("#botSeg").innerHTML = d.bots.map((b) => `<button type="button" data-bot="${esc(b.id)}" aria-pressed="${b.id === S.bot}" title="${esc(b.name)}${b.enabled ? "" : "（停用）"}">${esc(b.id === "main" ? `主策略 ${b.interval}` : `${b.name.replace(/双均线/, "").trim()}`)}${b.enabled ? "" : " · 停"}</button>`).join("");
    $$("#botSeg [data-bot]").forEach((el) => (el.onclick = () => { if (S.bot === el.dataset.bot) return; S.bot = el.dataset.bot; localStorage.setItem("qtw.bot", S.bot); renderBotSeg(); Q.rerender(); }));
  }
  $("#runBtn") && ($("#runBtn").onclick = async (e) => {
    const b = e.currentTarget; b.disabled = true;
    await Q.act("跑一轮", () => Q.api(`/api/cycle?${Q.botQ()}`, { method: "POST" }));
    b.disabled = false; S.sigAt = {};
  });

  /* ---------- 路由 ---------- */
  let cur = null, timers = [];
  Q.every = (ms, fn) => { timers.push(setInterval(fn, ms)); };
  Q.rerender = () => { if (cur && cur.render) { dropCharts(); cur.render($("#page")); } };
  async function route() {
    const id = (location.hash.replace(/^#\/?/, "").split("?")[0]) || "home";
    S.page = Q.pages[id] ? id : "home";
    timers.forEach(clearInterval); timers = [];
    if (cur && cur.destroy) try { cur.destroy(); } catch (_) { /* ignore */ }
    dropCharts();
    cur = Q.pages[S.page];
    const n = NAV.find((x) => x[0] === S.page);
    $("#pageTitle").textContent = S.page === "home" ? greet() : n[1];
    $("#pageTip").innerHTML = tip(n[1], n[2], `${n[1]}说明`);
    closeTip();
    document.title = `QTW · ${n[1]}`;
    renderRail();
    const el = $("#page");
    el.innerHTML = '<div class="card"><div class="empty">加载中…</div></div>';
    try { await cur.render(el); } catch (e) { el.innerHTML = `<div class="card"><div class="empty down">页面加载失败：${esc(e.message)}</div></div>`; console.error(e); }
    if (cur.refresh) Q.every(cur.every || 5000, () => Promise.resolve().then(() => cur.refresh($("#page"))).catch((e) => console.error(e)));
  }
  function greet() {
    const h = Number(new Date().toLocaleString("en-US", { timeZone: TZ, hour: "numeric", hour12: false }));
    return `${h < 5 ? "夜深了" : h < 11 ? "早上好" : h < 13 ? "中午好" : h < 18 ? "下午好" : "晚上好"}，kean`;
  }

  /* ---------- SSE 实时推送 ---------- */
  function connectLive() {
    let es;
    try { es = new EventSource("/api/stream"); } catch (_) { return; }
    es.addEventListener("tick", (ev) => {
      try { S.live = JSON.parse(ev.data); } catch (_) { return; }
      renderPills();
      if (cur && cur.tick) try { cur.tick($("#page"), S.live); } catch (e) { console.error(e); }
    });
  }
  /** 给带 data-px="SYM:mkt" 的元素刷新实时价，涨跌闪一下。 */
  Q.paintPx = (root = document) => {
    $$("[data-px]", root).forEach((el) => {
      const [sym, mkt] = el.dataset.px.split(":"); const q = Q.px(sym, mkt || "perp"); if (!q) return;
      const k = el.dataset.px, prev = S.prevPx[k];
      const txt = fp(q.price, 7); if (el.textContent === txt) return;
      el.textContent = txt;
      if (prev != null && q.price !== prev) { el.classList.remove("flash-up", "flash-down"); void el.offsetWidth; el.classList.add(q.price > prev ? "flash-up" : "flash-down"); }
      S.prevPx[k] = q.price;
    });
  };

  Q.boot = async () => {
    const ft = $("#foot"); if (ft) ft.innerHTML = `纸面 / 研究工具，不构成投资建议 ${tip("风险提示", [{ warn: "实盘交易可能亏损全部本金。" }, "所有价格来自 OKX / Gate.io 官方公共行情，拿不到就显示 —，不会编造", "时间统一为北京时间（UTC+8）", "默认纸面模拟；实盘需 5 道闸门全部通过"])}`;
    window.addEventListener("hashchange", route);
    await Promise.all([Q.refreshCore(), Q.refreshStatus()]);
    route();
    connectLive();
    setInterval(Q.refreshCore, 5000);
    setInterval(Q.refreshStatus, 20000);
  };
})();
