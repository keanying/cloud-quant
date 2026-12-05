/* QTW v2 · 量化自动交易页。所有数字来自后端 API（/api/autotrade、/api/signals），不在前端生成任何价格。 */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fin = (x) => x != null && isFinite(x);
  const f2 = (x, d = 2) => (fin(x) ? Number(x).toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—");
  const fp = (x, d = 6) => (fin(x) ? Number(Number(x).toPrecision(d)).toString() : "—");
  const pct = (x, d = 2) => (fin(x) ? (x * 100).toFixed(d) + "%" : "—");
  const sgn = (x, d = 2) => (fin(x) ? (x > 0 ? "+" : "") + f2(x, d) : "—");
  const ud = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
  const shT = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d)) return esc(iso);
    return d.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  };
  const COIN = { BTC: "#f7931a", ETH: "#627eea", BNB: "#e0a800", SOL: "#7b4dd8", XRP: "#23292f", ADA: "#0033ad", DOGE: "#c2a633", AVAX: "#e84142" };
  const coin = (sym) => { const b = String(sym).replace(/USDT$/, ""); let bg = COIN[b]; if (!bg) { let h = 0; for (const c of b) h = (h * 31 + c.charCodeAt(0)) % 360; bg = `hsl(${h} 45% 42%)`; } return `<span class="coin" style="background:${bg}">${esc(b.slice(0, 4))}</span>`; };
  const SIDE = { long: ["做多", "up"], short: ["做空", "down"], flat: ["空仓", "gray"] };
  const MKT = { perp: "USDT 永续", spot: "现货", "-": "—" };
  const STATE = {
    holding: ["持有中", "up"], exit_pending: ["待离场", "warn"], entry_pending: ["待入场", "up"], flat: ["空仓", "gray"],
    blocked: ["止损锁定", "warn"], trend_wait: ["等趋势", "gray"], regime_wait: ["BTC 熊市过滤", "warn"], chop_wait: ["震荡过滤", "gray"],
    short_paused: ["空头熔断", "warn"], halted: ["已暂停", "warn"], held_outside: ["池外持仓", "warn"],
  };

  const S = { sel: localStorage.getItem("qtw.at.bot") || "main", data: null, sig: {}, sigAt: {}, busy: false };

  function toast(msg, ms = 3200) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), ms); }
  async function api(path, opt = {}) {
    const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opt });
    let j = null; try { j = await r.json(); } catch (_) { /* 非 JSON */ }
    if (!r.ok) throw new Error((j && (j.detail || j.error)) || `HTTP ${r.status}`);
    return j;
  }
  async function act(label, fn) {
    if (S.busy) return; S.busy = true;
    try { const r = await fn(); toast(label + "：完成" + (r && r.events && r.events.length ? " · " + r.events.slice(0, 3).join("；") : "")); }
    catch (e) { toast(label + "失败：" + e.message, 5000); }
    finally { S.busy = false; await load(); }
  }
  const bot = () => (S.data ? S.data.bots.find((b) => b.id === S.sel) || S.data.bots[0] : null);
  const q = (b) => (b && b.id !== "main" ? `bot=${encodeURIComponent(b.id)}` : "");

  /* ---------- 渲染 ---------- */
  function pills(d) {
    const rt = d.realtime || {}, tw = rt.tick_watcher || {};
    const live = d.mode === "live";
    const stream = rt.quotes_ws_fresh ? ["ok", `${d.venue.toUpperCase()} 实时推送`] : rt.stream_mode ? ["warn", `${d.venue.toUpperCase()} 行情 · ${rt.stream_mode}`] : ["bad", "行情未连接"];
    $("#pills").innerHTML = [
      `<span class="pill ${stream[0]}"><i></i>${esc(stream[1])}</span>`,
      `<span class="pill ${tw.running && rt.tick_stops ? "ok" : "warn"}" title="推送价一越过止损/止盈线就立即离场；另有 15 秒兜底轮询"><i></i>实时止损 ${tw.running && rt.tick_stops ? "开" : "关"}</span>`,
      `<span class="pill ${d.worker.running ? "ok" : "bad"}"><i></i>自动交易 ${d.worker.running ? "运行中" : "已停止"}</span>`,
      live ? `<span class="pill live"><i></i>实盘</span>` : `<span class="pill ok"><i></i>纸面模拟</span>`,
    ].join("");
  }

  function hero(d) {
    const w = d.worker, on = !!w.running, b = bot();
    const next = w.next_run_in_sec == null ? (on ? "周期进行中" : "—") : `${Math.floor(w.next_run_in_sec / 60)} 分 ${w.next_run_in_sec % 60} 秒`;
    const n = d.bots.filter((x) => x.enabled).length;
    $("#hero").innerHTML = `
      <div class="head">
        <div class="who"><span class="ava"><svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.7" aria-hidden="true"><rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 4v4M9 13h.01M15 13h.01M9.5 16h5"/></svg></span>
          <div class="kv"><strong style="font-size:19px">全天自动多空 · ${n} 个机器人运行</strong><span>${esc(d.symbols.length)} 个币 · 多空都走 USDT 永续 1 倍 · 总敞口 ≤ ${f2(d.risk.max_gross_exposure, 1)}× 权益</span></div></div>
        <button class="switch" role="switch" aria-checked="${on}" aria-label="自动交易总开关" id="swMain"><span></span></button>
      </div>
      <div class="row">
        <div class="kv"><span>状态</span><strong>${on ? "运行中" : "已停止"}</strong></div>
        <div class="kv"><span>下次周期</span><strong class="num">${esc(next)}</strong></div>
        <div class="kv"><span>上次周期（北京时间）</span><strong class="num" style="font-size:16px">${esc(w.last_run_sh || "—")}</strong></div>
        <div class="kv"><span>模式</span><strong>${d.mode === "live" ? "实盘（主策略）" : "纸面模拟"}</strong></div>
      </div>
      ${w.last_error ? `<div class="note">上一轮出错：${esc(w.last_error)}</div>` : ""}
      ${d.mode !== "live" ? `<div class="note">当前为纸面模拟：成交价全部来自交易所官方公共行情，不会下真实订单。实盘需 5 道闸门全部通过（见「实盘闸门」卡片）。</div>` : ""}
      <div class="btns">
        <button class="btn white" id="runNow"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4l13 8-13 8z"/></svg>立即跑一轮 · ${esc(b ? b.name : "")}</button>
        <button class="btn ghost" id="flatSel">一键清仓 · ${esc(b ? b.name : "")}</button>
        <button class="btn ghost" id="kill" style="border-color:#F7E3E4">紧急停止（全部平仓并关闭）</button>
      </div>`;
    $("#swMain").onclick = () => act(on ? "停止自动交易" : "启动自动交易", () => api(`/api/worker/${on ? "stop" : "start"}`, { method: "POST" }));
    $("#runNow").onclick = () => act("跑一轮", () => api(`/api/cycle?${q(b)}`, { method: "POST" }));
    $("#flatSel").onclick = () => { if (confirm(`按最新官方价平掉「${b.name}」的全部纸面持仓？自动交易不会关闭。`)) act("一键清仓", () => api(`/api/paper/flatten?${q(b)}`, { method: "POST" })); };
    $("#kill").onclick = () => { if (confirm("紧急停止：关闭自动交易与实盘开关，并按最新官方价平掉所有机器人的全部持仓。确定？")) act("紧急停止", () => api("/api/kill", { method: "POST" })); };
  }

  function realtime(d) {
    const rt = d.realtime || {}, tw = rt.tick_watcher || {};
    const ev = (tw.last_events || []).slice(-4).reverse();
    $("#realtime").innerHTML = `
      <h2>实时执行</h2>
      <div class="list">
        <div class="it"><span class="muted">止损 / 止盈</span><b>${rt.tick_stops ? "推送价越线即触发" : "仅 15 秒轮询"}</b></div>
        <div class="it"><span class="muted">兜底轮询</span><b>每 15 秒</b></div>
        <div class="it"><span class="muted">信号检查</span><b>每 60 秒 + K 线收盘后 5 秒</b></div>
        <div class="it"><span class="muted">资金费</span><b>${rt.funding ? "按官方费率记账" : "未记"}</b></div>
        <div class="it"><span class="muted">实时触发次数</span><b class="num">${esc(tw.triggers ?? 0)}</b></div>
        <div class="it"><span class="muted">上次触发</span><b class="num">${shT(tw.last_trigger)}</b></div>
      </div>
      ${ev.length ? `<div class="feed">${ev.map((e) => `<div class="ev">${esc(e)}</div>`).join("")}</div>` : ""}`;
  }

  function bots(d) {
    $("#bots").innerHTML = `<h2>机器人<span class="sub">点卡片切换下方的持仓 / 信号 / 成交视图</span></h2><div class="bots">${d.bots.map((b) => {
      const st = b.worker || {};
      const tags = [
        `<span class="tag">${esc(b.interval)} · SMA${b.fast_ma}/${b.slow_ma}</span>`,
        `<span class="tag">${b.exec_market === "perp" ? "多空都走永续" : "多现货 / 空永续"}</span>`,
        b.validated ? `<span class="tag up">长历史回测验证</span>` : `<span class="tag warn">未经长历史验证</span>`,
        b.paper_only ? `<span class="tag gray">仅纸面</span>` : "",
      ].join("");
      const sw = b.id === "main" ? "" : `<button class="switch" role="switch" aria-checked="${b.enabled}" aria-label="启用 ${esc(b.name)}" data-bot-sw="${esc(b.id)}"><span></span></button>`;
      const eq = b.equity;
      return `<div class="bot ${b.id === S.sel ? "sel" : ""}" data-bot="${esc(b.id)}" role="button" tabindex="0" aria-pressed="${b.id === S.sel}">
        <div class="top"><strong>${esc(b.name)}</strong><span class="tag ${b.enabled ? "up" : "gray"}">${b.enabled ? "启用" : "停用"}</span><span style="margin-left:auto">${sw}</span></div>
        <div style="display:flex;flex-wrap:wrap;gap:6px">${tags}</div>
        <div class="stats">
          <div><span>权益 USDT</span><b class="num">${fin(eq) ? f2(eq) : "—"}</b></div>
          <div><span>累计收益</span><b class="num ${ud(b.total_return)}">${fin(b.total_return) ? pct(b.total_return) : "—"}</b></div>
          <div><span>持仓</span><b class="num">${(b.positions || []).length}</b></div>
          <div><span>多头名义</span><b class="num up">${f2(b.long_notional)}</b></div>
          <div><span>空头名义</span><b class="num down">${f2(b.short_notional)}</b></div>
          <div><span>资金费</span><b class="num ${ud(b.funding_total)}">${fin(b.funding_total) ? sgn(b.funding_total) : "—"}</b></div>
        </div>
        <div class="muted2" style="font-size:12px">${st.last_run ? `上次运行 ${shT(st.last_run)}` : b.enabled ? "等待第一个周期" : "未运行"}${st.last_error ? ` · <span class="down">${esc(st.last_error)}</span>` : ""}</div>
      </div>`;
    }).join("")}</div>`;
    document.querySelectorAll("[data-bot]").forEach((el) => {
      const pick = () => { S.sel = el.dataset.bot; localStorage.setItem("qtw.at.bot", S.sel); renderAll(); loadSignals(true); };
      el.onclick = (e) => { if (!e.target.closest("[data-bot-sw]")) pick(); };
      el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
    });
    document.querySelectorAll("[data-bot-sw]").forEach((el) => {
      el.onclick = (e) => {
        e.stopPropagation();
        const id = el.dataset.botSw, on = el.getAttribute("aria-checked") === "true";
        if (!on && !confirm("启用短周期机器人：它有独立的纸面资金，只做纸面，参数没有经过长历史回测验证。确定启用？")) return;
        act(on ? "停用机器人" : "启用机器人", () => api(`/api/bots/${encodeURIComponent(id)}/${on ? "disable" : "enable"}`, { method: "POST" }));
      };
    });
  }

  function exposure(b, d) {
    const eq = b.equity || 0, L = b.long_notional || 0, Sh = b.short_notional || 0, g = L + Sh;
    const cap = (d.risk.max_gross_exposure || 1) * eq;
    const w = (x) => (cap > 0 ? Math.min(100, (x / cap) * 100) : 0);
    $("#exposure").innerHTML = `
      <h2>多空敞口<span class="sub">${esc(b.name)}</span></h2>
      <div class="lsbar" aria-hidden="true"><div class="l" style="width:${w(L)}%"></div><div class="s" style="width:${w(Sh)}%"></div></div>
      <div class="legend"><span class="up">多 ${f2(L)} USDT</span><span class="down">空 ${f2(Sh)} USDT</span></div>
      <div class="list">
        <div class="it"><span class="muted">总敞口 / 上限</span><b class="num">${eq ? pct(g / eq, 1) : "—"} / ${pct(d.risk.max_gross_exposure, 0)}</b></div>
        <div class="it"><span class="muted">净敞口</span><b class="num ${ud(L - Sh)}">${sgn(L - Sh)} USDT</b></div>
        <div class="it"><span class="muted">单笔风险上限</span><b class="num">${pct(d.risk.max_risk_per_trade, 0)}（2×ATR 止损）</b></div>
        <div class="it"><span class="muted">单币权重上限</span><b class="num">${pct(d.risk.max_weight_per_name, 0)}</b></div>
        <div class="it"><span class="muted">杠杆</span><b>1 倍（不放大）</b></div>
      </div>`;
  }

  function equity(b) {
    const pts = (b.ledger || []).filter((p) => fin(p.equity));
    let svg = `<div class="empty">账本还没有权益快照（第一个周期后出现）</div>`;
    if (pts.length > 1) {
      const W = 600, H = 120, ys = pts.map((p) => p.equity), lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
      const xy = pts.map((p, i) => [(i / (pts.length - 1)) * W, H - 8 - ((p.equity - lo) / span) * (H - 16)]);
      const line = xy.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");
      svg = `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="权益曲线：最低 ${f2(lo)}，最高 ${f2(hi)}">
        <defs><linearGradient id="eg" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#8FA897" stop-opacity=".45"/><stop offset="1" stop-color="#8FA897" stop-opacity="0"/></linearGradient></defs>
        <path d="${line}L${W} ${H}L0 ${H}Z" fill="url(#eg)"/><path d="${line}" fill="none" stroke="#55725F" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>
        <div class="legend muted2"><span>${shT(pts[0].time)}</span><span>最低 ${f2(lo)} · 最高 ${f2(hi)}</span><span>${shT(pts[pts.length - 1].time)}</span></div>`;
    }
    $("#equity").innerHTML = `<h2>权益曲线<span class="sub">${esc(b.name)} · 起始 ${f2(b.starting_book ?? b.starting_equity)} USDT</span></h2>
      <div class="stats">
        <div><span>权益</span><b class="num">${f2(b.equity)}</b></div>
        <div><span>已实现（含手续费 / 资金费）</span><b class="num ${ud(b.realized_pnl)}">${sgn(b.realized_pnl)}</b></div>
        <div><span>浮动盈亏</span><b class="num ${ud(b.unrealized)}">${sgn(b.unrealized)}</b></div>
      </div>${svg}`;
  }

  function positions(b) {
    const ps = b.positions || [];
    const rows = ps.map((p) => {
      const [sl, sc] = SIDE[p.side] || SIDE.flat;
      const dist = fin(p.mark_price) && p.mark_price > 0 ? (p.side === "long" ? (p.mark_price - p.stop_price) / p.mark_price : (p.stop_price - p.mark_price) / p.mark_price) : null;
      return `<tr>
        <td><span class="sym">${coin(p.symbol)}${esc(p.symbol.replace(/USDT$/, ""))}</span></td>
        <td><span class="tag ${sc}">${sl}</span></td><td>${esc(MKT[p.market] || p.market)}</td>
        <td class="r num">${fp(p.qty)}</td><td class="r num">${fp(p.entry_price)}</td><td class="r num">${fp(p.mark_price)}</td>
        <td class="r num">${fp(p.stop_price)}<div class="muted2" style="font-size:11px">${dist == null ? "" : "距 " + pct(dist)}</div></td>
        <td class="r num">${p.tp_price == null ? "—" : fp(p.tp_price)}</td>
        <td class="r num">${f2(p.notional)}</td>
        <td class="r num ${ud(p.upnl)}">${sgn(p.upnl)}<div style="font-size:11px">${fin(p.upnl_pct) ? pct(p.upnl_pct) : ""}</div></td>
        <td class="r"><button class="btn line sm" data-close="${esc(p.symbol)}">平仓</button></td></tr>`;
    }).join("");
    $("#positions").innerHTML = `<h2>当前持仓<span class="sub">${esc(b.name)} · 标记价来自官方公共推送 / REST</span></h2>
      ${ps.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>方向</th><th>市场</th><th class="r">数量</th><th class="r">入场价</th><th class="r">标记价</th><th class="r">止损</th><th class="r">止盈</th><th class="r">名义 USDT</th><th class="r">浮盈</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
      : `<div class="empty">当前空仓。出现做多 / 做空信号且通过闸门后，下一个周期自动入场。</div>`}`;
    document.querySelectorAll("[data-close]").forEach((el) => (el.onclick = () => {
      const s = el.dataset.close;
      if (confirm(`按最新官方价平掉 ${s}？`)) act(`平仓 ${s}`, () => api(`/api/positions/${encodeURIComponent(s)}/close?${q(b)}`, { method: "POST" }));
    }));
  }

  function signals(b) {
    const sg = S.sig[b.id];
    if (!sg) { $("#signals").innerHTML = `<h2>信号与下一步<span class="sub">${esc(b.name)}</span></h2><div class="empty">${b.enabled || b.id === "main" ? "正在计算信号…" : "机器人未启用：启用后才会计算信号"}</div>`; return; }
    if (sg.error) { $("#signals").innerHTML = `<h2>信号与下一步</h2><div class="empty down">信号获取失败：${esc(sg.error)}</div>`; return; }
    const rows = (sg.rows || []).map((r) => {
      if (r.error && r.signal == null) return `<tr><td><span class="sym">${coin(r.symbol)}${esc(r.symbol.replace(/USDT$/, ""))}</span></td><td colspan="6" class="down">${esc(r.error)}</td></tr>`;
      const [sl, sc] = SIDE[r.side] || SIDE.flat, [stl, stc] = STATE[r.state] || [r.state || "—", "gray"];
      return `<tr>
        <td><span class="sym">${coin(r.symbol)}${esc(r.symbol.replace(/USDT$/, ""))}</span></td>
        <td><span class="tag ${sc}">${sl}</span></td>
        <td><span class="tag ${stc}">${esc(stl)}</span></td>
        <td class="r num">${fp(r.bar_close)}</td>
        <td class="r num">${fp(r.stop_price)}</td>
        <td class="r num">${fin(r.target_notional_usdt) ? f2(r.target_notional_usdt) : "—"}</td>
        <td style="min-width:280px">${esc(r.entry_timing || "")}${r.warning ? `<div class="muted2" style="font-size:11.5px">${esc(r.warning)}</div>` : ""}</td></tr>`;
    }).join("");
    const rg = sg.btc_regime || {};
    $("#signals").innerHTML = `<h2>信号与下一步<span class="sub">${esc(b.name)} · ${esc(sg.interval || b.interval)} 已收盘 K 线 · 计算于 ${esc(sg.generated_at_sh || "")}</span></h2>
      <div style="display:flex;flex-wrap:wrap;gap:6px">
        ${rg.n ? `<span class="tag ${rg.blocked ? "warn" : "up"}">BTC 熊市过滤 SMA${rg.n}：${rg.blocked ? "生效中（暂停新开多）" : "未触发"}</span>` : ""}
        <span class="tag">组合波动率系数 k = ${fin(sg.port_vol_k) ? f2(sg.port_vol_k, 2) : "—"}</span>
      </div>
      <div class="scroll"><table class="tbl"><thead><tr><th>币种</th><th>信号</th><th>状态</th><th class="r">收盘价</th><th class="r">止损</th><th class="r">目标名义</th><th>进出场</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function fills(b) {
    const fs = b.recent_fills || [];
    const label = (f) => ({ open: "开仓", close: "平仓", add: "加仓", reduce: "减仓", funding: "资金费" }[f.action] || f.action);
    $("#fills").innerHTML = `<h2>最近成交与资金费<span class="sub">${esc(b.name)}</span></h2>
      ${fs.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>时间（北京）</th><th>币种</th><th>动作</th><th class="r">价格</th><th class="r">名义</th><th class="r">手续费</th><th class="r">入账</th><th>原因</th></tr></thead><tbody>${fs.map((f) => `<tr>
        <td class="num" style="white-space:nowrap">${shT(f.time).slice(0, 11)}</td><td>${esc(String(f.symbol).replace(/USDT$/, ""))}</td>
        <td><span class="tag ${f.action === "funding" ? (f.realized_pnl_usdt >= 0 ? "up" : "down") : f.action === "open" || f.action === "add" ? "" : "gray"}">${esc(label(f))}</span></td>
        <td class="r num">${fp(f.price)}</td><td class="r num">${f2(f.notional_usdt)}</td>
        <td class="r num">${f2(f.fee_usdt, 4)}</td><td class="r num ${ud(f.realized_pnl_usdt)}">${sgn(f.realized_pnl_usdt, 4)}</td><td class="muted ellip" title="${esc(f.reason)}">${esc(f.reason)}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="empty">还没有成交</div>`}`;
  }

  function gates(d) {
    const rs = d.live_block_reasons || [];
    $("#gates").innerHTML = `<h2>实盘闸门<span class="sub">${d.live_gate_open ? "全部通过" : `${rs.length} 项未通过`}</span></h2>
      <div class="gate">${d.live_gate_open ? `<div class="g ok"><i>✓</i><span>5 道闸门全部通过：主策略会向交易所发真实订单（多空都在永续，1 倍）。</span></div>`
        : rs.map((r) => `<div class="g"><i>✕</i><span>${esc(r)}</span></div>`).join("")}</div>
      <div class="muted2" style="font-size:12px">实盘只允许主策略；附加机器人永远只做纸面（同一账户里两套策略的仓位会互相抵消）。切换实盘请到 <a href="/#/settings">设置</a>。</div>`;
  }

  function renderAll() {
    const d = S.data; if (!d) return;
    const b = bot(); if (b && b.id !== S.sel) S.sel = b.id;
    pills(d); hero(d); realtime(d); bots(d);
    if (b) { exposure(b, d); equity(b); positions(b); signals(b); fills(b); }
    gates(d);
  }

  async function load() {
    try { S.data = await api("/api/autotrade"); renderAll(); }
    catch (e) { $("#pills").innerHTML = `<span class="pill bad"><i></i>后端不可用：${esc(e.message)}</span>`; }
  }
  async function loadSignals(force = false) {
    const b = bot(); if (!b || (!b.enabled && b.id !== "main")) { if (b) signals(b); return; }
    const now = Date.now();
    if (!force && S.sigAt[b.id] && now - S.sigAt[b.id] < 60000) return;
    S.sigAt[b.id] = now;
    try { S.sig[b.id] = await api(`/api/signals?quotes=false&${q(b)}`); }
    catch (e) { S.sig[b.id] = { error: e.message }; }
    if (bot() && bot().id === b.id) signals(b);
  }

  load().then(() => loadSignals(true));
  setInterval(load, 5000);
  setInterval(() => loadSignals(false), 15000);
})();
