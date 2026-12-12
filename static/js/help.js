/* 帮助：每个页面是干什么的、常见名词是什么意思、风险提示。 */
(() => {
  "use strict";
  const { tip } = Q;

  const PAGES = [
    ["home", "总览", "赚了多少、手里拿着什么、行情怎么样。每天打开看一眼就够。"],
    ["auto", "自动交易", "打开 / 关闭自动交易；打开其他机器人；看每个币下一步打算做什么。"],
    ["market", "行情", "看某个币的 K 线，以及系统为什么做多、做空或观望。"],
    ["backtest", "回测", "用过去的行情试跑策略，看看会赚还是亏。不会下单。"],
    ["orders", "交易记录", "当前持仓（可以手动平仓）、已完成的交易、每笔成交明细。"],
    ["risk", "策略设置", "每笔最多亏多少、每个币最多买多少、交易哪些币；其他参数在「高级设置」里。"],
    ["lab", "风控测试", "把机器人过去的每笔交易放到 1 分钟 K 线上重放，对比打开熔断、移动止损、毫米级止损、动态仓位前后的收益和回撤，严格判断有没有用。"],
    ["settings", "账户与实盘", "选数据来源、填交易所 API 密钥、开关实盘。不开实盘就不用管。"],
  ];

  const WORDS = [
    ["做多", "预计会涨：先买入，涨了卖出赚差价。"],
    ["做空", "预计会跌：先借来卖出，跌了再买回来赚差价。永续合约可以直接做空。"],
    ["观望", "信号不明确，不持仓，等下一次机会。"],
    ["止损", "开仓时就定好的「认错价」。价格碰到它就自动平仓，把亏损限制在事先算好的范围内。"],
    ["止盈", "赚到一定幅度就自动平仓。默认不用，让趋势自己走完。"],
    ["模拟（纸面）交易", "用真实价格、假的钱记账，所有买卖都只在本机记录，不会发到交易所。默认就是模拟。"],
    ["实盘", "用真钱在交易所下单。需要满足 5 项检查才会开启。"],
    ["永续合约", "没有到期日的合约。可以做多也可以做空；这里用逐仓杠杆（默认 10–100 倍，按止损距离自动选），亏到止损最多亏总资金 5%，越过强平价这笔保证金亏光。"],
    ["资金费", "永续合约每 8 小时多空双方互相支付的一笔小费用，按交易所官方费率记账。"],
    ["均线", "最近 N 根 K 线收盘价的平均值。主策略：快均线（50）上穿慢线（150）做多，下穿做空。"],
    ["ATR", "平均每根 K 线波动多大。止损距离 = 几倍 ATR，波动大的币止损放得更远、仓位更小。"],
    ["回撤", "资金从最高点往下跌了多少。比如从 1100 跌到 990，回撤就是 10%。"],
    ["胜率", "赚钱的交易占全部已完成交易的比例。趋势策略胜率通常不高，靠少数大赚的单子盈利。"],
    ["主动买卖量", "主动用市价单买入 / 卖出的成交量。主动量策略看它来判断买方还是卖方更强。"],
    ["回测", "拿过去的行情按策略规则模拟一遍。过去赚钱不代表以后也赚钱。"],
  ];

  Q.pages.help = {
    render(el) {
      el.innerHTML = `<div class="row">
        <section class="card w1">${Q.head("每个页面是干什么的", "点名字可以直接跳过去")}
          <div class="say">${PAGES.map(([id, n, d]) => `<div style="flex-direction:column;align-items:flex-start;gap:2px"><a href="#/${id}"><b>${n}</b></a><span style="font-size:.88rem">${d}</span></div>`).join("")}</div></section>
        <section class="card w2">${Q.head("名词解释", "页面上看到不懂的词，在这里找")}
          <div class="say">${WORDS.map(([w, d]) => `<div style="align-items:flex-start"><b style="flex:0 0 auto;text-align:left;min-width:7em">${w}</b><span style="font-size:.9rem;flex:1 1 auto">${d}</span></div>`).join("")}</div></section></div>
      <div class="row">
        <section class="card w1">${Q.head("这个系统怎么赚钱", "三个机器人，各用各的一份钱")}
          <div class="say">
            <div style="flex-direction:column;align-items:flex-start;gap:2px"><b>主策略（4 小时）</b><span style="font-size:.9rem">均线趋势：涨势形成就做多，跌势形成就做空，碰到止损就离场。长期回测验证过，唯一可以开实盘的策略。 ${tip("主策略规则", [["信号", "均线 50 上穿 150 做多、下穿做空，连续 2 根确认"], ["趋势线", "做多要高于均线 100、做空要低于它（只管开仓）"], ["BTC 走弱", "BTC 4 小时收盘低于均线 1200 时不开新多单"],
              ["止损", "开仓价 ± 2 倍 ATR，固定不动"], ["仓位", "总资金 × 5% ÷ 止损距离（每笔亏到止损最多 5%）；永续逐仓杠杆 10–100 倍按止损距离选，强平线至少在止损 2 倍远处；单币保证金 ≤ 20%、保证金合计 ≤ 1 倍、全部持仓同时止损最多亏 20%"], { note: "参数与研究记录见 docs/STRATEGY_FORMULAS.md" }])}</span></div>
            <div style="flex-direction:column;align-items:flex-start;gap:2px"><b>1 小时策略</b><span style="font-size:.9rem">同样的方法，看 1 小时 K 线。默认关闭，只做模拟。</span></div>
            <div style="flex-direction:column;align-items:flex-start;gap:2px"><b>主动量策略</b><span style="font-size:.9rem">看 1 分钟到 1 天共 8 个周期的主动买卖量，买方明显强就做多、卖方明显强就做空。默认关闭，只做模拟。 ${tip("主动量策略", [
              "每个周期：买方占比 I = (主动买 − 主动卖) / (主动买 + 主动卖)，和它自己过去 48 个桶比较得到 z 分数", "综合分 = 各周期 clip(z/2, −1, 1) 的加权平均；够强且周期方向一致就开仓，回到平仓线就平仓，另有 ATR 止损",
              { warn: "最近 30 天回测 12 组参数全部亏损，主要亏在手续费；研究也显示主动买卖量对下一根涨跌几乎没有预测力。只用来观察。" }])}</span></div></div></section>
        <section class="card w1">${Q.head("常用操作", "")}
          <div class="say">
            <div><span>右上角「查看」</span><b>切换看哪个机器人，所有页面一起切</b></div>
            <div><span>立即检查一次</span><b>不等定时，马上按最新 K 线判断一次</b></div>
            <div><span>平掉全部持仓</span><b>只平当前机器人，自动交易不关</b></div>
            <div><span>紧急停止</span><b class="down">关闭自动交易并平掉所有机器人的仓</b></div>
            <div><span>带 <span class="tipi" aria-hidden="true">!</span> 的地方</span><b>点开有详细说明</b></div></div></section>
        <section class="card w1">${Q.head("风险提示", "")}
          <div class="warnbox">本工具用于研究和模拟交易，不构成投资建议。实盘交易可能亏损全部本金。</div>
          <div class="say"><div><span>价格</span><b>都来自 OKX / Gate.io 官方行情，拿不到就显示 —</b></div><div><span>时间</span><b>统一为北京时间</b></div></div></section></div>`;
    },
  };
})();
