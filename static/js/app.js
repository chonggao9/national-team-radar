/**
 * National Team Radar - 前端状态控制、只读库查询渲染与数据版本心跳控制器 (static/js/app.js)
 */

let G_OVERVIEW = null;
let G_CURRENT_VERSION = 0;
let G_LAST_REPORT = null;
let G_ACTIVE_PERIOD_KEY = "20d";

function showToast(msg, color = "#38bdf8") {
  const box = document.getElementById("toast-box");
  const el = document.createElement("div");
  el.className = "toast";
  el.style.borderLeftColor = color;
  el.innerHTML = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function fmtNum(v, digits = 2, plus = false) {
  const n = Number(v || 0);
  const s = n.toFixed(digits);
  return (plus && n > 0) ? "+" + s : s;
}

function colorCls(v) {
  const n = Number(v || 0);
  if (n > 0.0001) return "up";
  if (n < -0.0001) return "down";
  return "";
}

function switchTab(tabId, el) {
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".nav-tab").forEach(t => t.classList.remove("active"));
  document.getElementById(tabId).classList.add("active");
  if (el) el.classList.add("active");

  if (tabId === "tab-brief") loadVisualBrief(document.getElementById("brief-start-date").value, document.getElementById("brief-end-date").value, false);
  if (tabId === "tab-compare") runComparison();
  if (tabId === "tab-history") loadEtfHistory();
  if (tabId === "tab-quarterly") loadQuarterlyMatrix();
  if (tabId === "tab-audit") loadAuditStatus();
}

// ============================================================================
// 0. 首屏【一图读懂：国家队流入流出可视化简报】渲染逻辑
// ============================================================================
async function loadVisualBrief(startDate = "20", endDate = "", syncFirst = false, periodKey = "") {
  try {
    if (periodKey) G_ACTIVE_PERIOD_KEY = periodKey;
    const resp = await fetch(`/api/report?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}&sync_first=${syncFirst ? '1' : '0'}`);
    const res = await resp.json();
    if (!res.ok) return;
    G_LAST_REPORT = res;

    document.getElementById("brief-start-date").value = res.start_date;
    document.getElementById("brief-end-date").value = res.end_date;

    const cardsBox = document.getElementById("brief-period-cards");
    cardsBox.innerHTML = (res.multi_periods || []).map(p => {
      const isSelected = (p.start_date === res.start_date && p.end_date === res.end_date);
      const borderStyle = isSelected ? "border:2px solid #38bdf8; background:#19253a;" : "cursor:pointer;";
      const tagText = p.total_flow_yi > 20 ? "🔥 净买入加仓" : (p.total_flow_yi < -20 ? "⚠️ 净赎回撤退" : "💤 锁仓观望");
      const tagClass = p.total_flow_yi > 20 ? "tag-fire" : (p.total_flow_yi < -20 ? "tag-warn" : "tag-calm");
      return `
        <div class="kpi-card" style="${borderStyle}" onclick="loadVisualBrief('${p.start_date}', '${p.end_date}', false, '${p.key}')">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <span style="font-weight:700; color:#fff; font-size:13px;">${p.title}</span>
            <span class="tag ${tagClass}">${tagText}</span>
          </div>
          <div class="kpi-val ${colorCls(p.total_flow_yi)}" style="font-size:21px;">
            ${fmtNum(p.total_flow_yi, 2, true)} <span style="font-size:12px;">亿元</span>
          </div>
          <div class="kpi-sub" style="color:#cbd5e1;">
            折算纯国家队: <b class="${colorCls(p.nt_flow_yi)}">${fmtNum(p.nt_flow_yi, 2, true)}亿</b> | 份额: ${fmtNum(p.share_diff_yi, 1, true)}亿份
          </div>
          <div class="kpi-sub" style="font-family:Consolas,monospace;">${p.sub}</div>
        </div>
      `;
    }).join("");

    const pb = res.plain_brief || {};
    const badge = document.getElementById("brief-dir-badge");
    badge.textContent = pb.direction_tag || "区间定性";
    badge.className = "tag " + (pb.direction_color === "up" ? "tag-fire" : (pb.direction_color === "down" ? "tag-warn" : "tag-calm"));
    document.getElementById("brief-headline").textContent = pb.headline || res.verdict;

    document.getElementById("brief-bullets").innerHTML = `
      <div style="background:rgba(15,23,42,0.65); padding:10px 14px; border-radius:6px; border-left:3px solid #38bdf8;">
        <div style="color:#38bdf8; font-weight:700; font-size:12px;">① 总体真金白银流向（剥离股价涨跌）</div>
        <div>${pb.bullet_1_total || ''}</div>
      </div>
      <div style="background:rgba(15,23,42,0.65); padding:10px 14px; border-radius:6px; border-left:3px solid #fbbf24;">
        <div style="color:#fbbf24; font-weight:700; font-size:12px;">② 板块结构主攻与撤退方向</div>
        <div>${pb.bullet_2_sector || ''}</div>
      </div>
      <div style="background:rgba(15,23,42,0.65); padding:10px 14px; border-radius:6px; border-left:3px solid #ff4d4f;">
        <div style="color:#ff7875; font-weight:700; font-size:12px;">③ 头号加仓吸金王</div>
        <div>${pb.bullet_3_top_buy || ''}</div>
      </div>
      <div style="background:rgba(15,23,42,0.65); padding:10px 14px; border-radius:6px; border-left:3px solid #00e676;">
        <div style="color:#00e676; font-weight:700; font-size:12px;">④ 头号赎回止盈王</div>
        <div>${pb.bullet_4_top_sell || ''}</div>
      </div>
    `;

    drawBriefDailyChart(res.daily_series || []);

    const idxList = res.index_agg || [];
    const maxIdxFlow = Math.max(10, ...idxList.map(i => Math.abs(i.period_est_flow_yi)));
    document.getElementById("brief-sector-bars").innerHTML = idxList.map(ag => {
      const val = ag.period_est_flow_yi;
      const pctW = Math.min(100, Math.round(Math.abs(val) / maxIdxFlow * 100));
      const barColor = val >= 0 ? "linear-gradient(90deg, rgba(255,77,79,0.25), #ff4d4f)" : "linear-gradient(90deg, rgba(0,230,118,0.25), #00e676)";
      return `
        <div style="background:#0f1623; border:1px solid #1e293b; border-radius:6px; padding:8px 12px;">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:5px;">
            <div>
              <strong style="color:#fff; font-size:13px;">${ag.index_group}</strong>
              <span style="color:var(--text-muted); font-size:11.5px; margin-left:6px;">(${ag.count}只ETF | 份额 ${fmtNum(ag.share_diff_yi, 1, true)}亿份 / ${fmtNum(ag.share_diff_pct, 1, true)}%)</span>
            </div>
            <div class="num ${colorCls(val)}" style="font-size:14px; font-weight:700;">
              ${fmtNum(val, 2, true)} 亿元
            </div>
          </div>
          <div style="height:8px; background:#1e293b; border-radius:4px; overflow:hidden;">
            <div style="width:${pctW}%; height:100%; background:${barColor}; border-radius:4px;"></div>
          </div>
        </div>
      `;
    }).join("");

    const topIn = (res.top_inflow || []).slice(0, 8);
    const maxIn = Math.max(1, ...topIn.map(i => Math.abs(i.period_est_flow_yi)));
    document.getElementById("brief-top-inflow").innerHTML = topIn.length ? topIn.map((it, idx) => {
      const wPct = Math.min(100, Math.round(Math.abs(it.period_est_flow_yi) / maxIn * 100));
      return `
        <div style="background:#0f1623; border:1px solid #1e293b; border-radius:6px; padding:8px 12px; cursor:pointer;" onclick="jumpToEtfHistory('${it.code}')">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <div>
              <span class="tag tag-fire" style="margin-right:6px;">TOP ${idx + 1}</span>
              <strong>${it.code} ${it.name}</strong>
              <span style="color:var(--text-muted); font-size:11.5px; margin-left:6px;">[汇金基准占比 ${it.huijin_ratio_pct}%]</span>
            </div>
            <div class="num up" style="font-size:14px;">
              +${fmtNum(it.period_est_flow_yi, 2)} 亿元 <span style="font-size:11.5px; color:#94a3b8;">(+${fmtNum(it.share_diff_yi, 2)}亿份 / +${fmtNum(it.share_diff_pct, 1)}%)</span>
            </div>
          </div>
          <div style="height:6px; background:#1e293b; border-radius:3px; overflow:hidden;">
            <div style="width:${wPct}%; height:100%; background:#ff4d4f;"></div>
          </div>
        </div>
      `;
    }).join("") : `<div style="color:var(--text-muted); padding:20px; text-align:center;">该区间内无净申购流入的 ETF</div>`;

    const topOut = (res.top_outflow || []).slice(0, 8);
    const maxOut = Math.max(1, ...topOut.map(i => Math.abs(i.period_est_flow_yi)));
    document.getElementById("brief-top-outflow").innerHTML = topOut.length ? topOut.map((it, idx) => {
      const wPct = Math.min(100, Math.round(Math.abs(it.period_est_flow_yi) / maxOut * 100));
      return `
        <div style="background:#0f1623; border:1px solid #1e293b; border-radius:6px; padding:8px 12px; cursor:pointer;" onclick="jumpToEtfHistory('${it.code}')">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <div>
              <span class="tag tag-warn" style="margin-right:6px;">TOP ${idx + 1}</span>
              <strong>${it.code} ${it.name}</strong>
              <span style="color:var(--text-muted); font-size:11.5px; margin-left:6px;">[汇金基准占比 ${it.huijin_ratio_pct}%]</span>
            </div>
            <div class="num down" style="font-size:14px;">
              ${fmtNum(it.period_est_flow_yi, 2)} 亿元 <span style="font-size:11.5px; color:#94a3b8;">(${fmtNum(it.share_diff_yi, 2)}亿份 / ${fmtNum(it.share_diff_pct, 1)}%)</span>
            </div>
          </div>
          <div style="height:6px; background:#1e293b; border-radius:3px; overflow:hidden;">
            <div style="width:${wPct}%; height:100%; background:#00e676;"></div>
          </div>
        </div>
      `;
    }).join("") : `<div style="color:var(--text-muted); padding:20px; text-align:center;">该区间内无净赎回流出的 ETF</div>`;

  } catch (e) {
    console.error(e);
  }
}

async function generateAndShowReport(syncFirst = false) {
  const d1 = document.getElementById("cmp-start-date").value;
  const d2 = document.getElementById("cmp-end-date").value;
  showToast(syncFirst ? "⏳ 正在先获取最新数据入库，随后从数据库生成区间资金流向报告..." : "⏳ 正在从本地数据库生成区间资金流入流出深度报告...");
  const resp = await fetch(`/api/report?start_date=${encodeURIComponent(d1)}&end_date=${encodeURIComponent(d2)}&sync_first=${syncFirst ? '1' : '0'}`);
  const res = await resp.json();
  if (!res.ok) {
    showToast("❌ 报告生成失败: " + (res.error || ""), "#ff4d4f");
    return;
  }
  G_LAST_REPORT = res;
  if (syncFirst) {
    await loadOverviewFromDb(true);
    await runComparison();
  }
  document.getElementById("report-preview-box").style.display = "block";
  document.getElementById("report-saved-path").textContent = `已自动保存至: ${res.saved_md_path}`;
  document.getElementById("report-md-textarea").value = res.markdown;
  showToast(`✅ 已生成【${res.start_date} ➔ ${res.end_date}】国家队流入流出报告并保存至 reports/ 目录！`);
}

function copyReportMarkdown() {
  if (!G_LAST_REPORT) return;
  navigator.clipboard.writeText(G_LAST_REPORT.markdown);
  showToast("📋 报告全文已复制到剪贴板！");
}

function downloadReportFile(ext) {
  if (!G_LAST_REPORT) return;
  const content = ext === "csv" ? "\uFEFF" + G_LAST_REPORT.csv : G_LAST_REPORT.markdown;
  const mime = ext === "csv" ? "text/csv;charset=utf-8" : "text/markdown;charset=utf-8";
  const fname = `国家队资金流向报告_${G_LAST_REPORT.start_date}_至_${G_LAST_REPORT.end_date}.${ext}`;
  const blob = new Blob([content], {type: mime});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = fname;
  a.click();
}

// ============================================================================
// 顶部第一行状态栏与第二行全市场成交额横条
// ============================================================================
function updateTopStatusBar(meta) {
  if (!meta) return;
  G_CURRENT_VERSION = Number(meta.data_version || 1);
  document.getElementById("last-fetch-time").textContent = meta.last_fetch_success_time || "--";
  document.getElementById("meta-source-ver").textContent =
    `(来源: ${meta.last_fetch_source || 'eastmoney'} | 状态: ${meta.last_fetch_status || 'OK'} | 库版本 #${G_CURRENT_VERSION})`;
  document.getElementById("resonance-badge").textContent =
    meta.resonance_label || "⚖️ 常态平衡";
}

function renderTopMarketTurnoverBar(mb) {
  const wrap = document.getElementById("mkt-turnover-pills");
  if (!mb || !wrap) return;

  function pillHtml(label, amt, diffYi, diffPct, idxPct, isTotal = false) {
    const cls = diffYi >= 0 ? "up" : "down";
    const idxHtml = (idxPct !== null && idxPct !== undefined)
      ? `<span class="${colorCls(idxPct)}" style="font-size:11px;">(${fmtNum(idxPct, 2, true)}%)</span>`
      : "";
    return `
      <div class="mkt-pill ${isTotal ? 'mkt-pill-total' : ''}">
        <span class="mkt-name" style="${isTotal ? 'color:#fbbf24;font-weight:700;' : ''}">${label}</span>
        <span class="${isTotal ? 'mkt-val-gold' : 'mkt-val'}">${fmtNum(amt, 2)}亿</span>
        ${idxHtml}
        <span class="mkt-diff ${cls}" title="较上一交易日 (${mb.prev_trade_date || '--'}) 成交额增减">
          较昨 ${fmtNum(diffYi, 1, true)}亿(${fmtNum(diffPct, 1, true)}%)
        </span>
      </div>
    `;
  }

  wrap.innerHTML = `
    <span style="font-size:12px; color:#fbbf24; font-weight:700;">🔥 全市场成交额 (${mb.trade_date}):</span>
    ${pillHtml("★ 沪深京汇总总额", mb.total_amount_yi, mb.total_diff_yi, mb.total_diff_pct, null, true)}
    ${pillHtml("上证(沪市)", mb.sh_amount_yi, mb.sh_diff_yi, mb.sh_diff_pct, mb.sh_pct)}
    ${pillHtml("深证(深市)", mb.sz_amount_yi, mb.sz_diff_yi, mb.sz_diff_pct, mb.sz_pct)}
    ${pillHtml("创业板", mb.cyb_amount_yi, mb.cyb_diff_yi, mb.cyb_diff_pct, mb.cyb_pct)}
    ${pillHtml("科创50", mb.kc_amount_yi, mb.kc_diff_yi, mb.kc_diff_pct, mb.kc_pct)}
    ${pillHtml("北证50", mb.bj_amount_yi, mb.bj_diff_yi, mb.bj_diff_pct, mb.bj_pct)}
    <span style="font-size:11.5px; color:var(--text-muted); font-family:Consolas,monospace;">
      [5日均: ${fmtNum(mb.avg5_total_yi, 0)}亿 | 20日均: ${fmtNum(mb.avg20_total_yi, 0)}亿]
    </span>
  `;
}

function toggleMarketTurnoverModal() {
  const modal = document.getElementById("market-turnover-modal");
  if (modal.style.display === "none") {
    modal.style.display = "block";
    loadMarketTurnoverHistory();
  } else {
    modal.style.display = "none";
  }
}

async function loadMarketTurnoverHistory() {
  const days = document.getElementById("mkt-his-days").value || "60";
  const d1 = document.getElementById("mkt-cmp-d1").value || "";
  const d2 = document.getElementById("mkt-cmp-d2").value || "";
  const resp = await fetch(`/api/market_turnover?days=${days}&d1=${encodeURIComponent(d1)}&d2=${encodeURIComponent(d2)}`);
  const data = await resp.json();
  if (!data.ok) return;

  const cmp = data.comparison;
  if (cmp) {
    document.getElementById("mkt-cmp-d1").value = cmp.date1;
    document.getElementById("mkt-cmp-d2").value = cmp.date2;
    const items = [
      {title: "★ 沪深京汇总总额对比", k: "total_amount_yi"},
      {title: "上证(沪市)成交额对比", k: "sh_amount_yi"},
      {title: "深证(深市)成交额对比", k: "sz_amount_yi"},
      {title: "创业板成交额对比", k: "cyb_amount_yi"},
      {title: "科创50成交额对比", k: "kc_amount_yi"},
      {title: "沪深300成交额对比", k: "hs300_amount_yi"},
    ];
    document.getElementById("mkt-cmp-cards").innerHTML = items.map(it => {
      const v1 = cmp[it.k + "_d1"];
      const v2 = cmp[it.k + "_d2"];
      const df = cmp[it.k + "_diff"];
      const pc = cmp[it.k + "_pct"];
      return `
        <div class="kpi-card" style="padding:10px 13px;">
          <div class="kpi-label">${it.title} (${cmp.date1} ➔ ${cmp.date2})</div>
          <div class="kpi-val ${colorCls(df)}" style="font-size:17px;">
            ${fmtNum(df, 2, true)} 亿 (${fmtNum(pc, 1, true)}%)
          </div>
          <div class="kpi-sub">${cmp.date1}: <b>${fmtNum(v1)}亿</b> ➔ ${cmp.date2}: <b>${fmtNum(v2)}亿</b></div>
        </div>
      `;
    }).join("");
  }

  const his = data.history || [];
  drawMarketTurnoverChart([...his].reverse());

  document.querySelector("#tbl-mkt-turnover-his tbody").innerHTML = his.map((r, idx) => {
    const prev = his[idx + 1];
    const diffTot = prev ? (r.total_amount_yi - prev.total_amount_yi) : 0;
    return `
      <tr>
        <td><strong>${r.trade_date}</strong></td>
        <td class="num"><strong style="color:#fbbf24; font-size:13.5px;">${fmtNum(r.total_amount_yi)}</strong></td>
        <td class="num ${colorCls(diffTot)}">${fmtNum(diffTot, 2, true)}</td>
        <td class="num">${fmtNum(r.sh_amount_yi)}</td>
        <td class="num ${colorCls(r.sh_pct)}">${fmtNum(r.sh_pct, 2, true)}%</td>
        <td class="num">${fmtNum(r.sz_amount_yi)}</td>
        <td class="num ${colorCls(r.sz_pct)}">${fmtNum(r.sz_pct, 2, true)}%</td>
        <td class="num"><strong>${fmtNum(r.cyb_amount_yi)}</strong></td>
        <td class="num ${colorCls(r.cyb_pct)}">${fmtNum(r.cyb_pct, 2, true)}%</td>
        <td class="num">${fmtNum(r.kc_amount_yi)}</td>
        <td class="num">${fmtNum(r.bj_amount_yi)}</td>
        <td class="num">${fmtNum(r.hs300_amount_yi)}</td>
        <td class="num" style="color:#38bdf8;"><strong>${fmtNum(r.nt_etf_amount_yi)}</strong></td>
        <td class="num" style="color:#38bdf8;">${fmtNum(r.nt_etf_ratio_pct, 2)}%</td>
        <td class="num ${colorCls(r.nt_est_flow_yi)}"><strong>${fmtNum(r.nt_est_flow_yi, 2, true)}</strong></td>
      </tr>
    `;
  }).join("");
}

// ============================================================================
// 1. 从本地 SQLite 数据库加载全景数据 (100%只读本地库)
// ============================================================================
async function loadOverviewFromDb(silent = false) {
  try {
    const resp = await fetch("/api/overview");
    const data = await resp.json();
    if (!data.ok) return;
    G_OVERVIEW = data;
    updateTopStatusBar(data.meta);
    renderTopMarketTurnoverBar(data.market_bar);

    const k = data.kpi;
    document.getElementById("radar-kpi-grid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">监控国家队御用 ETF 总数</div>
        <div class="kpi-val">${k.etf_count} <span style="font-size:13px;font-weight:400;">只</span></div>
        <div class="kpi-sub">汇金24宽基 + 10专项行业 + 9国新诚通</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">43只 ETF 当前场内总规模</div>
        <div class="kpi-val">${fmtNum(k.total_mkt_cap_yi)} <span style="font-size:13px;">亿元</span></div>
        <div class="kpi-sub">最新交易日: ${data.meta.latest_trade_date || '--'}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当日合计成交额</div>
        <div class="kpi-val">${fmtNum(k.total_amount_yi)} <span style="font-size:13px;">亿元</span></div>
        <div class="kpi-sub">反映场内交投活跃度与承接力</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当日场内份额估算净申赎 (Δ份额×均价)</div>
        <div class="kpi-val ${colorCls(k.total_est_flow_yi)}">${fmtNum(k.total_est_flow_yi, 2, true)} <span style="font-size:13px;">亿元</span></div>
        <div class="kpi-sub">一级市场真实申购(+) / 赎回(-)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当日盘中超大单/大单主力净流入</div>
        <div class="kpi-val ${colorCls(k.total_main_inflow_yi)}">${fmtNum(k.total_main_inflow_yi, 2, true)} <span style="font-size:13px;">亿元</span></div>
        <div class="kpi-sub">二级市场盘中主动买盘脉冲</div>
      </div>
    `;

    const idxBody = document.querySelector("#tbl-index-summary tbody");
    idxBody.innerHTML = data.index_summary.map(row => {
      const diff26q2 = row.shares_now_yi - row.shares_2026q2_yi;
      const pct26q2 = row.shares_2026q2_yi > 0 ? (diff26q2 / row.shares_2026q2_yi * 100) : 0;
      return `
        <tr>
          <td><strong>${row.index_group}</strong></td>
          <td class="num">${row.count} 只</td>
          <td class="num"><strong>${fmtNum(row.total_mkt_cap_yi)}</strong></td>
          <td class="num">${fmtNum(row.amount_yi)}</td>
          <td class="num ${colorCls(row.est_flow_yi)}">${fmtNum(row.est_flow_yi, 2, true)}</td>
          <td class="num ${colorCls(row.main_inflow_yi)}">${fmtNum(row.main_inflow_yi, 2, true)}</td>
          <td class="num">${fmtNum(row.shares_2025q4_yi)}</td>
          <td class="num">${fmtNum(row.shares_2026q2_yi)}</td>
          <td class="num"><strong>${fmtNum(row.shares_now_yi)}</strong></td>
          <td class="num ${colorCls(diff26q2)}">${fmtNum(diff26q2, 2, true)}亿份 (${fmtNum(pct26q2, 1, true)}%)</td>
        </tr>
      `;
    }).join("");

    const selCode = document.getElementById("sel-history-code");
    if (selCode.options.length === 0) {
      selCode.innerHTML = data.etfs.map(e =>
        `<option value="${e.code}">${e.code} - ${e.name} (${e.holder_type})</option>`
      ).join("");
    }

    renderEtfTable();
    if (!silent) {
      showToast(`✅ 已从本地数据库加载最新数据 (获取时间: ${data.meta.last_fetch_success_time})`);
    }
  } catch (err) {
    showToast("❌ 读取本地库异常: " + err, "#ff4d4f");
  }
}

function renderEtfTable() {
  if (!G_OVERVIEW) return;
  const grp = document.getElementById("filter-group").value;
  const kw = (document.getElementById("filter-kw").value || "").trim().toLowerCase();

  const filtered = G_OVERVIEW.etfs.filter(item => {
    if (grp === "CORE9" && item.is_core_9 !== 1) return false;
    if (grp !== "ALL" && grp !== "CORE9" && item.group_name !== grp) return false;
    if (kw && !(item.code.toLowerCase().includes(kw) || item.name.toLowerCase().includes(kw) || (item.holder_type || "").toLowerCase().includes(kw))) {
      return false;
    }
    return true;
  });

  const tbody = document.querySelector("#tbl-etf-list tbody");
  tbody.innerHTML = filtered.map(e => {
    const score = Number(e.signal_score || 50);
    let tagCls = "tag-calm";
    if (score >= 62) tagCls = "tag-fire";
    else if (score <= 38) tagCls = "tag-warn";

    const coreBadge = e.is_core_9 === 1 ? `<span class="tag tag-core">核心9</span>` : "";
    return `
      <tr>
        <td><strong>${e.code}</strong></td>
        <td><strong>${e.name}</strong>${coreBadge}</td>
        <td style="color:var(--text-muted);">${e.group_name}</td>
        <td class="num">${fmtNum(e.close, 3)}</td>
        <td class="num ${colorCls(e.pct_chg)}">${fmtNum(e.pct_chg, 2, true)}%</td>
        <td class="num">${fmtNum(e.amount_yi)}</td>
        <td class="num ${e.vol_ratio >= 1.8 ? 'up' : ''}">${fmtNum(e.vol_ratio)}</td>
        <td class="num"><strong>${fmtNum(e.total_shares_yi)}</strong></td>
        <td class="num"><strong>${fmtNum(e.total_mkt_cap_yi)}</strong></td>
        <td class="num ${colorCls(e.share_change_yi)}">${fmtNum(e.share_change_yi, 2, true)}</td>
        <td class="num ${colorCls(e.est_flow_yi)}">${fmtNum(e.est_flow_yi, 2, true)}</td>
        <td class="num ${colorCls(e.main_inflow_yi)}">${fmtNum(e.main_inflow_yi, 2, true)}</td>
        <td class="num"><strong>${fmtNum(score, 1)}</strong></td>
        <td><span class="tag ${tagCls}">${e.signal_label || '💤常态'}</span></td>
        <td class="num">${fmtNum(e.huijin_ratio_pct, 1)}%</td>
        <td class="num ${colorCls(e.vs_2025q4_pct)}">${fmtNum(e.vs_2025q4_diff_yi, 1, true)}亿份 (${fmtNum(e.vs_2025q4_pct, 1, true)}%)</td>
        <td class="num ${colorCls(e.vs_2026q2_pct)}">${fmtNum(e.vs_2026q2_diff_yi, 1, true)}亿份 (${fmtNum(e.vs_2026q2_pct, 1, true)}%)</td>
        <td style="font-size:11.5px; color:var(--text-muted); font-family:Consolas,monospace;">
          ${e.fetched_at || '--'} [${e.data_source || 'em'}]
        </td>
        <td>
          <button class="btn btn-outline" style="padding:2px 8px; font-size:11px;" onclick="jumpToEtfHistory('${e.code}')">K线/份额</button>
        </td>
      </tr>
    `;
  }).join("");
}

function jumpToEtfHistory(code) {
  document.getElementById("sel-history-code").value = code;
  const tabs = document.querySelectorAll(".nav-tab");
  switchTab("tab-history", tabs[3]);
}

function copyWatchlistCodes() {
  if (!G_OVERVIEW) return;
  const grp = document.getElementById("filter-group").value;
  const list = G_OVERVIEW.etfs.filter(item => {
    if (grp === "CORE9") return item.is_core_9 === 1;
    if (grp !== "ALL") return item.group_name === grp;
    return true;
  }).map(i => i.code).join(",");
  navigator.clipboard.writeText(list);
  showToast(`📋 已复制 ${list.split(',').length} 只 ETF 代码到剪贴板，可直接粘贴导入同花顺/东方财富自选股！`);
}

async function triggerRealtimeSync(source = "auto") {
  const btn = document.getElementById("btn-sync-now");
  btn.disabled = true;
  btn.textContent = "⏳ 正在获取新数据并校验存库...";
  try {
    const resp = await fetch("/api/sync", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({preferred_source: source})
    });
    const res = await resp.json();
    if (res.ok) {
      await loadOverviewFromDb(true);
      await loadVisualBrief(document.getElementById("brief-start-date").value, document.getElementById("brief-end-date").value, false);
      showToast(`✅ 新数据已存入本地库并完成页面刷新！<br/>获取时间: <b>${res.last_fetch_success_time}</b> | 数据源: ${res.source_used} | 耗时: ${res.duration_ms}ms`);
    } else {
      showToast(`⚠️ 外部接口获取异常 (${res.error})，页面继续安全展示本地库最新完好数据`, "#f59e0b");
    }
  } catch (e) {
    showToast(`⚠️ 同步请求异常: ${e}`, "#ff4d4f");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 立即获取新数据并刷新";
  }
}

// ============================================================================
// 2. 跨期数据对比中心 (Diff Engine)
// ============================================================================
function setQuickCompare(d1, d2) {
  document.getElementById("cmp-start-date").value = d1;
  if (d2) {
    document.getElementById("cmp-end-date").value = d2;
  } else if (G_OVERVIEW && G_OVERVIEW.available_dates && G_OVERVIEW.available_dates.length > 0) {
    document.getElementById("cmp-end-date").value = G_OVERVIEW.available_dates[0];
  }
  runComparison();
}

function setQuickCompareOffset(offsetDays) {
  if (!G_OVERVIEW || !G_OVERVIEW.available_dates || G_OVERVIEW.available_dates.length === 0) return;
  const dates = G_OVERVIEW.available_dates;
  const endD = dates[0];
  const startD = dates[Math.min(offsetDays, dates.length - 1)];
  setQuickCompare(startD, endD);
}

async function runComparison() {
  const d1 = document.getElementById("cmp-start-date").value;
  const d2 = document.getElementById("cmp-end-date").value;
  const resp = await fetch(`/api/compare?start_date=${encodeURIComponent(d1)}&end_date=${encodeURIComponent(d2)}`);
  const data = await resp.json();
  if (!data.ok) return;

  document.getElementById("cmp-start-date").value = data.start_date;
  document.getElementById("cmp-end-date").value = data.end_date;

  const s = data.summary;
  document.getElementById("cmp-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">对比时间区间 (本地数据库精确对齐)</div>
      <div class="kpi-val" style="font-size:16px; color:#38bdf8;">${data.start_date} ➔ ${data.end_date}</div>
      <div class="kpi-sub">剥离价格涨跌，纯看场内份额增减</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">43只国家队ETF 区间份额净增减</div>
      <div class="kpi-val ${colorCls(s.total_share_diff_yi)}">${fmtNum(s.total_share_diff_yi, 2, true)} <span style="font-size:13px;">亿份</span></div>
      <div class="kpi-sub">正数=净申购加仓 | 负数=净赎回减仓</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">43只国家队ETF 区间估算净申赎资金</div>
      <div class="kpi-val ${colorCls(s.total_est_flow_yi)}">${fmtNum(s.total_est_flow_yi, 2, true)} <span style="font-size:13px;">亿元</span></div>
      <div class="kpi-sub">按 Σ(区间份额增减 × 区间均价) 核算</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">43只国家队ETF 区间场内总规模变动</div>
      <div class="kpi-val ${colorCls(s.total_cap_diff_yi)}">${fmtNum(s.total_cap_diff_yi, 2, true)} <span style="font-size:13px;">亿元</span></div>
      <div class="kpi-sub">含份额申赎 + 净值价格波动综合效应</div>
    </div>
  `;

  drawCompareBarChart(data.index_agg);

  document.querySelector("#tbl-cmp-index tbody").innerHTML = data.index_agg.map(ag => `
    <tr>
      <td><strong>${ag.index_group}</strong></td>
      <td class="num">${ag.count} 只</td>
      <td class="num">${fmtNum(ag.start_shares_yi)}</td>
      <td class="num">${fmtNum(ag.end_shares_yi)}</td>
      <td class="num ${colorCls(ag.share_diff_yi)}"><strong>${fmtNum(ag.share_diff_yi, 2, true)}</strong></td>
      <td class="num ${colorCls(ag.share_diff_pct)}">${fmtNum(ag.share_diff_pct, 2, true)}%</td>
      <td class="num">${fmtNum(ag.start_cap_yi)}</td>
      <td class="num">${fmtNum(ag.end_cap_yi)}</td>
      <td class="num ${colorCls(ag.cap_diff_yi)}">${fmtNum(ag.cap_diff_yi, 2, true)}</td>
      <td class="num ${colorCls(ag.period_est_flow_yi)}"><strong>${fmtNum(ag.period_est_flow_yi, 2, true)}</strong></td>
      <td class="num">${fmtNum(ag.period_amount_yi)}</td>
    </tr>
  `).join("");

  document.querySelector("#tbl-cmp-items tbody").innerHTML = data.items.map(it => `
    <tr>
      <td><strong>${it.code}</strong></td>
      <td><strong>${it.name}</strong></td>
      <td>${it.index_group}</td>
      <td>${it.start_date}</td>
      <td>${it.end_date}</td>
      <td class="num">${fmtNum(it.start_price, 3)}</td>
      <td class="num">${fmtNum(it.end_price, 3)}</td>
      <td class="num ${colorCls(it.price_chg_pct)}">${fmtNum(it.price_chg_pct, 2, true)}%</td>
      <td class="num">${fmtNum(it.start_shares_yi)}</td>
      <td class="num">${fmtNum(it.end_shares_yi)}</td>
      <td class="num ${colorCls(it.share_diff_yi)}"><strong>${fmtNum(it.share_diff_yi, 2, true)}</strong></td>
      <td class="num ${colorCls(it.share_diff_pct)}"><strong>${fmtNum(it.share_diff_pct, 2, true)}%</strong></td>
      <td class="num ${colorCls(it.period_est_flow_yi)}"><strong>${fmtNum(it.period_est_flow_yi, 2, true)}</strong></td>
      <td class="num">${fmtNum(it.huijin_ratio_pct, 1)}%</td>
    </tr>
  `).join("");
}

// ============================================================================
// 3. 单只 ETF 历史回溯 & K线与份额申赎双轴对齐图
// ============================================================================
async function loadEtfHistory() {
  const code = document.getElementById("sel-history-code").value || "510300";
  const limit = document.getElementById("sel-history-limit").value || "260";
  const resp = await fetch(`/api/etf_history?code=${encodeURIComponent(code)}&limit=${limit}`);
  const data = await resp.json();
  if (!data.ok) return;

  const info = data.info;
  const his = data.history;
  document.getElementById("history-etf-banner").innerHTML = `
    <strong>${info.code} - ${info.name}</strong> | 归属梯队: <span style="color:#38bdf8;">${info.group_name}</span> |
    持仓主体: <span style="color:#fbbf24;">${info.holder_type}</span> |
    2025年末总份额: <b>${info.shares_2025q4}亿份</b> (其中汇金持有 <b>${info.huijin_2025q4}亿份 / ${info.huijin_ratio_pct}%</b>) |
    2026.6末总份额: <b>${info.shares_2026q2}亿份</b> |
    备注: <span style="color:#94a3b8;">${info.note}</span>
  `;

  drawHistoryDualChart(his);

  const reversed = [...his].reverse();
  document.querySelector("#tbl-etf-history tbody").innerHTML = reversed.map(r => `
    <tr>
      <td><strong>${r.trade_date}</strong></td>
      <td class="num">${fmtNum(r.open, 3)}</td>
      <td class="num"><strong>${fmtNum(r.close, 3)}</strong></td>
      <td class="num">${fmtNum(r.high, 3)}</td>
      <td class="num">${fmtNum(r.low, 3)}</td>
      <td class="num ${colorCls(r.pct_chg)}">${fmtNum(r.pct_chg, 2, true)}%</td>
      <td class="num">${fmtNum(r.amount_yi)}</td>
      <td class="num">${fmtNum(r.vol_ratio)}</td>
      <td class="num"><strong>${fmtNum(r.total_shares_yi)}</strong></td>
      <td class="num">${fmtNum(r.total_mkt_cap_yi)}</td>
      <td class="num ${colorCls(r.share_change_yi)}">${fmtNum(r.share_change_yi, 2, true)}</td>
      <td class="num ${colorCls(r.est_flow_yi)}"><strong>${fmtNum(r.est_flow_yi, 2, true)}</strong></td>
      <td class="num">${fmtNum(r.signal_score, 1)}</td>
      <td>${r.signal_label}</td>
      <td style="font-size:11px; color:var(--text-muted);">${r.data_source} (${r.quality_status})</td>
      <td style="font-size:11px; color:var(--text-muted); font-family:Consolas,monospace;">${r.fetched_at}</td>
    </tr>
  `).join("");
}

// ============================================================================
// 4. 全梯队季度底牌与股东检索词典
// ============================================================================
async function loadQuarterlyMatrix() {
  const resp = await fetch("/api/quarterly_matrix");
  const data = await resp.json();
  if (!data.ok) return;

  document.querySelector("#tbl-quarterly-matrix tbody").innerHTML = data.rows.map(r => `
    <tr>
      <td><strong style="color:#38bdf8;">${r.tier}</strong></td>
      <td><strong>${r.institution}</strong></td>
      <td class="wrap-text">${r.scale_2025q4}</td>
      <td class="wrap-text">${r.scale_2026q2}</td>
      <td class="wrap-text"><strong style="color:#fbbf24;">${r.scale_2026q3}</strong></td>
      <td class="wrap-text"><strong style="color:#ff7875;">${r.q3_net_flow}</strong></td>
      <td class="wrap-text">${r.core_targets}</td>
      <td class="wrap-text" style="color:var(--text-muted);">${r.strategy_style}</td>
      <td class="wrap-text">
        <button class="btn btn-outline" style="font-size:11px; padding:3px 8px;" onclick="navigator.clipboard.writeText('${r.search_keywords}');showToast('已复制标准股东检索词！')">
          📋 复制股东检索名
        </button>
        <div style="font-size:11px; color:var(--text-muted); margin-top:4px;">${r.search_keywords}</div>
      </td>
    </tr>
  `).join("");
}

// ============================================================================
// 5. 数据质量审计与异常重抓中心
// ============================================================================
async function loadAuditStatus() {
  const resp = await fetch("/api/audit/status");
  const data = await resp.json();
  if (!data.ok) return;

  const st = data.db_stats;
  document.getElementById("audit-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">本地 SQLite 数据库总记录数</div>
      <div class="kpi-val">${st.total_rows || 0} <span style="font-size:13px;">条</span></div>
      <div class="kpi-sub">数据库体积: ${st.db_size_kb} KB (WAL高可用模式)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">历史时间序列覆盖跨度</div>
      <div class="kpi-val" style="font-size:15px; color:#38bdf8;">${st.min_date || '--'} ➔ ${st.max_date || '--'}</div>
      <div class="kpi-sub">覆盖 ${st.etf_cnt || 0} 只国家队核心 ETF</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">三重校验通过记录 (VALID)</div>
      <div class="kpi-val down">${st.valid_rows || 0} <span style="font-size:13px;">条</span></div>
      <div class="kpi-sub">人工校准锁定记录: ${st.locked_rows || 0} 条</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">可用每日自动快照备份数</div>
      <div class="kpi-val">${(data.backups || []).length} <span style="font-size:13px;">份</span></div>
      <div class="kpi-sub">支持1秒回滚恢复</div>
    </div>
  `;

  const selBak = document.getElementById("sel-backup-file");
  selBak.innerHTML = (data.backups || []).map(b =>
    `<option value="${b.filename}">${b.filename} (${b.size_kb}KB | ${b.created_at})</option>`
  ).join("");

  document.querySelector("#tbl-sync-logs tbody").innerHTML = (data.sync_logs || []).map(l => `
    <tr>
      <td>#${l.id}</td>
      <td style="font-family:Consolas,monospace;">${l.finished_at}</td>
      <td>${l.sync_type}</td>
      <td>${l.source_used}</td>
      <td><span class="tag ${l.status === 'SUCCESS' ? 'tag-warn' : 'tag-fire'}">${l.status}</span></td>
      <td class="num">${l.success_count} / ${l.warn_count} / ${l.error_count}</td>
      <td class="num">${l.duration_ms}</td>
      <td>${l.message}</td>
    </tr>
  `).join("");

  document.querySelector("#tbl-audit-logs tbody").innerHTML = (data.audit_logs || []).map(a => `
    <tr>
      <td style="font-family:Consolas,monospace;">${a.audit_time}</td>
      <td><strong>${a.code}</strong></td>
      <td>${a.trade_date || '--'}</td>
      <td>${a.audit_type}</td>
      <td><span class="tag ${a.severity === 'ERROR' ? 'tag-fire' : 'tag-calm'}">${a.severity}</span></td>
      <td>${a.primary_val || ''} ${a.backup_val ? (' vs ' + a.backup_val) : ''}</td>
      <td class="wrap-text">${a.detail}</td>
    </tr>
  `).join("");

  if (data.last_cross_check) {
    renderCrossCheckTable(data.last_cross_check);
  }
}

function renderCrossCheckTable(res) {
  document.getElementById("cross-check-summary").innerHTML =
    `对账完成时间: <b>${res.checked_at}</b> (耗时 ${res.duration_ms}ms) | 东财状态: ${res.em_status} | 腾讯状态: ${res.tx_status} | 偏差告警: <b>${res.warn_count}</b> 只`;

  document.getElementById("box-cross-check-result").style.display = "block";
  document.querySelector("#tbl-cross-check tbody").innerHTML = (res.comparisons || []).map(c => {
    const f10Url = `https://fundf10.eastmoney.com/gmbd_${c.code}.html`;
    return `
      <tr>
        <td><strong>${c.code}</strong></td>
        <td>${c.name}</td>
        <td class="num">${fmtNum(c.em_price, 3)}</td>
        <td class="num">${fmtNum(c.tx_price, 3)}</td>
        <td class="num ${c.price_diff_pct > 0.2 ? 'up' : ''}">${fmtNum(c.price_diff_pct, 3)}%</td>
        <td class="num">${fmtNum(c.em_shares_yi)}</td>
        <td class="num">${fmtNum(c.tx_shares_yi)}</td>
        <td class="num ${c.share_diff_pct > 1.5 ? 'up' : ''}">${fmtNum(c.share_diff_pct, 2)}%</td>
        <td class="num">${fmtNum(c.em_amount_yi)}</td>
        <td class="num">${fmtNum(c.tx_amount_yi)}</td>
        <td><span class="tag ${c.status === 'MATCH' ? 'tag-warn' : 'tag-fire'}">${c.note}</span></td>
        <td>
          <a href="${f10Url}" target="_blank" style="color:#38bdf8; margin-right:8px;">官方规模F10</a>
          <a href="https://quote.eastmoney.com/${c.code.startsWith('5')?'sh':'sz'}${c.code}.html" target="_blank" style="color:#fbbf24;">行情页</a>
        </td>
      </tr>
    `;
  }).join("");
}

async function executeRefetch() {
  const codes = document.getElementById("refetch-codes").value.trim();
  const scope = document.getElementById("refetch-scope").value;
  const source = document.getElementById("refetch-source").value;
  const overwrite = document.getElementById("refetch-overwrite").checked;

  showToast("⏳ 正在按指定条件重新从接口获取数据并校验写入本地数据库...");
  const resp = await fetch("/api/audit/refetch", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({codes, scope, preferred_source: source, overwrite_manual: overwrite})
  });
  const res = await resp.json();
  if (res.ok) {
    await loadOverviewFromDb(true);
    await loadAuditStatus();
    showToast(`✅ 重新获取并存库完成！最新数据获取时间已更新为: <b>${res.last_fetch_success_time}</b>`);
  } else {
    showToast(`❌ 重新获取失败: ${res.error || '请查看同步日志'}`, "#ff4d4f");
  }
}

async function executeCrossCheck() {
  const btn = document.getElementById("btn-cross-check");
  btn.disabled = true;
  btn.textContent = "⏳ 正在并发拉取东方财富与腾讯财经进行双源对账...";
  try {
    const resp = await fetch("/api/audit/cross_check", {method: "POST"});
    const res = await resp.json();
    if (!res.ok) return;
    renderCrossCheckTable(res);
    await loadAuditStatus();
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ 立即运行 43 只 ETF 双源实时逐项对账";
  }
}

async function executeManualFix() {
  const code = document.getElementById("fix-code").value.trim();
  const trade_date = document.getElementById("fix-date").value;
  const total_shares_yi = Number(document.getElementById("fix-shares").value || 0);
  const close = Number(document.getElementById("fix-price").value || 0);
  const resp = await fetch("/api/audit/manual_fix", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({code, trade_date, total_shares_yi, close})
  });
  const res = await resp.json();
  if (res.ok) {
    showToast("🔒 " + res.message);
    await loadOverviewFromDb(true);
    await loadAuditStatus();
  } else {
    showToast("❌ " + res.error, "#ff4d4f");
  }
}

async function createSnapshotNow() {
  const resp = await fetch("/api/audit/backup", {method: "POST"});
  const res = await resp.json();
  if (res.ok) {
    showToast("📦 已创建数据库备份快照: " + res.filename);
    await loadAuditStatus();
  }
}

async function executeRollback() {
  const filename = document.getElementById("sel-backup-file").value;
  if (!filename) return;
  const resp = await fetch("/api/audit/rollback", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({filename})
  });
  const res = await resp.json();
  if (res.ok) {
    showToast("⏪ " + res.message);
    await loadOverviewFromDb(true);
    await loadAuditStatus();
  }
}

// ============================================================================
// 数据库版本心跳监听：当后台有新数据落库时，自动从库内拉取最新数据刷新页面
// ============================================================================
setInterval(async () => {
  if (!document.getElementById("chk-auto-refresh").checked) return;
  try {
    const resp = await fetch("/api/heartbeat");
    const data = await resp.json();
    if (data.ok && data.meta) {
      const newVer = Number(data.meta.data_version || 1);
      if (G_CURRENT_VERSION > 0 && newVer > G_CURRENT_VERSION) {
        await loadOverviewFromDb(true);
        showToast(`⚡ 检测到数据库有新数据入库 (版本 #${newVer})，页面已自动刷新！<br/>最新获取时间: ${data.meta.last_fetch_success_time}`);
      }
    }
  } catch (e) {}
}, 8000);

window.addEventListener("DOMContentLoaded", () => {
  loadOverviewFromDb(false);
  loadVisualBrief("20", "", false, "20d");
});
