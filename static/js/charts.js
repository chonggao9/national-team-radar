/**
 * National Team Radar - Canvas 可视化渲染引擎模块 (static/js/charts.js)
 * 职责：纯图形绘制函数，与业务网络请求和状态管理解耦。
 * 包含：
 * 1. drawBriefDailyChart: 首屏区间逐日国家队资金进出红绿柱 + 累计净流入金色曲线
 * 2. drawMarketTurnoverChart: 全市场沪深成交额堆叠柱 + 创业板成交额趋势线
 * 3. drawCompareBarChart: 跨期对比各挂钩指数净申赎金额柱状图
 * 4. drawHistoryDualChart: 单只ETF收盘价走势 + 场内总份额曲线 + 每日申赎资金柱状图
 */

function drawBriefDailyChart(series) {
  const canvas = document.getElementById("canvas-brief-daily");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 720;
  const h = 270;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  if (!series || series.length < 2) return;
  const padL = 58, padR = 62, padT = 28, padB = 28;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const midY = padT + plotH / 2;

  const maxDaily = Math.max(5, ...series.map(s => Math.abs(s.daily_flow_yi)));
  const cumVals = series.map(s => s.cum_flow_yi);
  const minCum = Math.min(0, ...cumVals);
  const maxCum = Math.max(10, ...cumVals);
  const cumSpan = Math.max(10, maxCum - minCum);

  ctx.strokeStyle = "#1e293b";
  ctx.strokeRect(padL, padT, plotW, plotH);
  ctx.strokeStyle = "#334155";
  ctx.beginPath();
  ctx.moveTo(padL, midY);
  ctx.lineTo(padL + plotW, midY);
  ctx.stroke();

  ctx.font = "bold 11.5px Microsoft YaHei";
  ctx.fillStyle = "#ff4d4f";
  ctx.fillText("■ 单日净申购(买)", padL + 8, 18);
  ctx.fillStyle = "#00e676";
  ctx.fillText("■ 单日净赎回(卖)", padL + 115, 18);
  ctx.fillStyle = "#fbbf24";
  ctx.fillText("━ 区间累计净流入曲线(右轴)", padL + 225, 18);

  const bw = Math.max(2.5, plotW / series.length * 0.62);
  series.forEach((s, i) => {
    const x = padL + (i / (series.length - 1)) * plotW - bw / 2;
    const bh = (Math.abs(s.daily_flow_yi) / maxDaily) * (plotH / 2 - 10);
    ctx.fillStyle = s.daily_flow_yi >= 0 ? "rgba(255, 77, 79, 0.85)" : "rgba(0, 230, 118, 0.85)";
    ctx.fillRect(x, s.daily_flow_yi >= 0 ? (midY - bh) : midY, bw, Math.max(1.5, bh));
  });

  ctx.strokeStyle = "#fbbf24";
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  series.forEach((s, i) => {
    const x = padL + (i / (series.length - 1)) * plotW;
    const y = padT + plotH - ((s.cum_flow_yi - minCum) / cumSpan) * (plotH - 16) - 8;
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  ctx.font = "11px Consolas";
  ctx.fillStyle = "#94a3b8";
  ctx.textAlign = "right";
  ctx.fillText("+" + maxDaily.toFixed(0) + "亿", padL - 5, padT + 12);
  ctx.fillText("0", padL - 5, midY + 4);
  ctx.fillText("-" + maxDaily.toFixed(0) + "亿", padL - 5, padT + plotH);

  ctx.textAlign = "left";
  ctx.fillStyle = "#fbbf24";
  ctx.fillText((maxCum > 0 ? "+" : "") + maxCum.toFixed(0) + "亿", padL + plotW + 5, padT + 12);
  ctx.fillText((minCum > 0 ? "+" : "") + minCum.toFixed(0) + "亿", padL + plotW + 5, padT + plotH);

  ctx.fillStyle = "#94a3b8";
  ctx.textAlign = "center";
  const step = Math.max(1, Math.floor(series.length / 5));
  for (let i = 0; i < series.length; i += step) {
    const x = padL + (i / (series.length - 1)) * plotW;
    ctx.fillText(series[i].trade_date.slice(5), x, h - 8);
  }
  ctx.fillText(series[series.length - 1].trade_date.slice(5), padL + plotW, h - 8);
}

function drawMarketTurnoverChart(series) {
  const canvas = document.getElementById("canvas-mkt-turnover");
  if (!canvas || !series || series.length < 2) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 1100;
  const h = 210;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const padL = 62, padR = 62, padT = 28, padB = 26;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxTot = Math.max(1000, ...series.map(s => s.total_amount_yi)) * 1.05;

  ctx.strokeStyle = "#1e293b";
  ctx.strokeRect(padL, padT, plotW, plotH);

  ctx.font = "bold 11.5px Microsoft YaHei";
  ctx.fillStyle = "#3b82f6";
  ctx.fillText("■ 上证(沪市)成交额", padL + 10, 18);
  ctx.fillStyle = "#10b981";
  ctx.fillText("■ 深证(含创业板)成交额", padL + 135, 18);
  ctx.fillStyle = "#fbbf24";
  ctx.fillText("━ 创业板成交额曲线", padL + 285, 18);

  const bw = Math.max(3, plotW / series.length * 0.66);
  series.forEach((s, i) => {
    const x = padL + (i / (series.length - 1)) * plotW - bw / 2;
    const shH = (s.sh_amount_yi / maxTot) * plotH;
    const szH = (s.sz_amount_yi / maxTot) * plotH;
    const ySz = padT + plotH - szH;
    const ySh = ySz - shH;

    ctx.fillStyle = "rgba(16, 185, 129, 0.78)";
    ctx.fillRect(x, ySz, bw, szH);
    ctx.fillStyle = "rgba(59, 130, 246, 0.85)";
    ctx.fillRect(x, ySh, bw, shH);
  });

  ctx.strokeStyle = "#fbbf24";
  ctx.lineWidth = 2;
  ctx.beginPath();
  series.forEach((s, i) => {
    const x = padL + (i / (series.length - 1)) * plotW;
    const y = padT + plotH - (s.cyb_amount_yi / maxTot) * plotH;
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  ctx.font = "11px Consolas";
  ctx.fillStyle = "#94a3b8";
  ctx.textAlign = "right";
  ctx.fillText(maxTot.toFixed(0) + "亿", padL - 6, padT + 10);
  ctx.fillText((maxTot / 2).toFixed(0) + "亿", padL - 6, padT + plotH / 2);
  ctx.fillText("0", padL - 6, padT + plotH);

  ctx.textAlign = "center";
  const step = Math.max(1, Math.floor(series.length / 6));
  for (let i = 0; i < series.length; i += step) {
    const x = padL + (i / (series.length - 1)) * plotW;
    ctx.fillText(series[i].trade_date.slice(5), x, h - 7);
  }
}

function drawCompareBarChart(indexAgg) {
  const canvas = document.getElementById("canvas-compare-bar");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 1100;
  const h = 220;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  if (!indexAgg || indexAgg.length === 0) return;
  const maxVal = Math.max(10, ...indexAgg.map(i => Math.abs(i.period_est_flow_yi)));
  const midY = h / 2;
  const barAreaW = (w - 80) / indexAgg.length;

  ctx.strokeStyle = "#334155";
  ctx.beginPath();
  ctx.moveTo(40, midY);
  ctx.lineTo(w - 20, midY);
  ctx.stroke();

  indexAgg.forEach((item, idx) => {
    const val = item.period_est_flow_yi;
    const barH = (Math.abs(val) / maxVal) * (midY - 38);
    const x = 50 + idx * barAreaW + barAreaW * 0.18;
    const bw = barAreaW * 0.64;
    const y = val >= 0 ? (midY - barH) : midY;

    ctx.fillStyle = val >= 0 ? "#ff4d4f" : "#00e676";
    ctx.fillRect(x, y, bw, Math.max(2, barH));

    ctx.fillStyle = "#e2e8f0";
    ctx.font = "bold 11.5px Consolas, Microsoft YaHei";
    ctx.textAlign = "center";
    const valText = (val > 0 ? "+" : "") + val.toFixed(1) + "亿";
    ctx.fillText(valText, x + bw / 2, val >= 0 ? (y - 6) : (y + barH + 14));

    ctx.fillStyle = "#94a3b8";
    ctx.font = "12px Microsoft YaHei";
    ctx.fillText(item.index_group, x + bw / 2, h - 8);
  });
}

function drawHistoryDualChart(his) {
  const canvas = document.getElementById("canvas-history-chart");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 1100;
  const h = 340;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  if (!his || his.length < 2) return;
  const padL = 60, padR = 65, topH = 200, botTop = 225, botH = 90;
  const plotW = w - padL - padR;

  const prices = his.map(r => r.close);
  const shares = his.map(r => r.total_shares_yi);
  const flows = his.map(r => r.est_flow_yi);

  const minP = Math.min(...prices) * 0.99;
  const maxP = Math.max(...prices) * 1.01;
  const minS = Math.min(...shares) * 0.95;
  const maxS = Math.max(...shares) * 1.05;
  const maxF = Math.max(1, ...flows.map(v => Math.abs(v)));

  ctx.strokeStyle = "#1e293b";
  ctx.strokeRect(padL, 15, plotW, topH);
  ctx.strokeRect(padL, botTop, plotW, botH);

  ctx.fillStyle = "#38bdf8";
  ctx.font = "bold 12px Microsoft YaHei";
  ctx.fillText("━ 收盘价走势 (左轴)", padL + 10, 32);
  ctx.fillStyle = "#fbbf24";
  ctx.fillText("━ 场内总份额(亿份, 右轴)", padL + 150, 32);
  ctx.fillStyle = "#94a3b8";
  ctx.fillText("▼ 每日估算申赎净流入 (亿元，红买绿赎)", padL + 10, botTop + 16);

  ctx.strokeStyle = "#fbbf24";
  ctx.lineWidth = 2;
  ctx.beginPath();
  his.forEach((r, i) => {
    const x = padL + (i / (his.length - 1)) * plotW;
    const y = 15 + topH - ((r.total_shares_yi - minS) / Math.max(0.01, maxS - minS)) * (topH - 25);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  ctx.strokeStyle = "#38bdf8";
  ctx.lineWidth = 2;
  ctx.beginPath();
  his.forEach((r, i) => {
    const x = padL + (i / (his.length - 1)) * plotW;
    const y = 15 + topH - ((r.close - minP) / Math.max(0.001, maxP - minP)) * (topH - 25);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  const midBotY = botTop + botH / 2;
  ctx.strokeStyle = "#334155";
  ctx.beginPath();
  ctx.moveTo(padL, midBotY);
  ctx.lineTo(padL + plotW, midBotY);
  ctx.stroke();

  const bw = Math.max(2, plotW / his.length * 0.65);
  his.forEach((r, i) => {
    const x = padL + (i / (his.length - 1)) * plotW - bw / 2;
    const bh = (Math.abs(r.est_flow_yi) / maxF) * (botH / 2 - 8);
    ctx.fillStyle = r.est_flow_yi >= 0 ? "#ff4d4f" : "#00e676";
    ctx.fillRect(x, r.est_flow_yi >= 0 ? (midBotY - bh) : midBotY, bw, Math.max(1.5, bh));
  });

  ctx.fillStyle = "#94a3b8";
  ctx.font = "11px Consolas";
  ctx.textAlign = "right";
  ctx.fillText(maxP.toFixed(2), padL - 6, 26);
  ctx.fillText(minP.toFixed(2), padL - 6, 15 + topH);
  ctx.textAlign = "left";
  ctx.fillStyle = "#fbbf24";
  ctx.fillText(maxS.toFixed(0) + "亿份", padL + plotW + 6, 26);
  ctx.fillText(minS.toFixed(0) + "亿份", padL + plotW + 6, 15 + topH);

  ctx.fillStyle = "#94a3b8";
  ctx.textAlign = "center";
  const step = Math.max(1, Math.floor(his.length / 6));
  for (let i = 0; i < his.length; i += step) {
    const x = padL + (i / (his.length - 1)) * plotW;
    ctx.fillText(his[i].trade_date, x, h - 6);
  }
}
