"""Paper2Lab 商业 API 控制面预览页（与主驾驶舱统一的明亮现代视觉）。

定位说明：
  Paper2Lab 只有一个统一主产品界面（主驾驶舱 `app.py`）；
  本页挂载于后端 API 服务的 `GET /workbench`，面向企业集成方、接口调试与异步队列运维，
  采用与主驾驶舱一致的明亮浅色高可读性视觉与大字号排版，并支持一键试跑内置跨学科示例。
"""
from __future__ import annotations

WORKBENCH_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Paper2Lab · 商用 API 控制面与异步队列预览</title>
<style>
  :root{
    --bg:#f4f7fc; --surface:#ffffff; --subtle:#f8fafd; --border:#e2e8f0;
    --text:#0f172a; --muted:#475569; --light:#64748b;
    --primary:#2563eb; --primary-soft:#eff6ff;
    --ok:#059669; --ok-soft:#ecfdf5;
    --warn:#d97706; --warn-soft:#fffbeb;
    --err:#dc2626; --err-soft:#fef2f2;
    --iso:#7c3aed; --iso-soft:#f5f3ff;
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    font-family:"Microsoft YaHei","PingFang SC",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
    background:var(--bg); color:var(--text); font-size:15px; line-height:1.65;
    min-height:100vh; display:flex; flex-direction:column;
  }
  header{
    background:var(--surface); border-bottom:1px solid var(--border);
    padding:14px 28px; display:flex; align-items:center; justify-content:space-between; gap:16px;
    box-shadow:0 1px 3px rgba(15,23,42,.04); position:sticky; top:0; z-index:20;
  }
  .brand{display:flex;align-items:center;gap:10px;font-size:19px;font-weight:800;color:var(--text)}
  .brand b{color:var(--primary)}
  .badge-top{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;background:var(--primary-soft);color:var(--primary)}
  .nav-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .link-btn{
    text-decoration:none; padding:8px 14px; border-radius:10px; font-size:14px; font-weight:600;
    background:var(--primary-soft); color:var(--primary); border:1px solid #bfdbfe;
  }
  .link-btn:hover{background:#dbeafe}
  .container{max-width:1480px;width:100%;margin:0 auto;padding:22px 28px 36px;display:flex;flex-direction:column;gap:18px}
  .control-card{
    background:var(--surface); border:1px solid var(--border); border-radius:16px;
    padding:20px 24px; box-shadow:0 4px 14px rgba(15,23,42,.04);
  }
  .control-row{display:grid;grid-template-columns:1.3fr 1fr 1fr 1fr auto;gap:14px;align-items:end}
  @media(max-width:1100px){.control-row{grid-template-columns:1fr 1fr}}
  label.fld{display:flex;flex-direction:column;gap:6px;font-size:13.5px;font-weight:700;color:var(--muted)}
  select,input[type=file]{
    font-size:14px; padding:10px 12px; border:1px solid #cbd5e1; border-radius:10px;
    background:var(--subtle); color:var(--text); width:100%;
  }
  .btn-group{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
  button{
    font-family:inherit; font-size:14.5px; font-weight:700; padding:10px 18px;
    border-radius:10px; cursor:pointer; border:1px solid #cbd5e1; background:var(--surface); color:var(--text);
    transition:all .15s ease;
  }
  button:hover{border-color:#94a3b8;background:#f8fafc}
  button.primary{background:var(--primary);border-color:var(--primary);color:#fff;box-shadow:0 2px 8px rgba(37,99,235,.22)}
  button.primary:hover{background:#1d4ed8}
  button.demo{background:var(--ok);border-color:var(--ok);color:#fff}
  button.demo:hover{background:#047857}
  .kpi-row{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
  @media(max-width:900px){.kpi-row{grid-template-columns:repeat(2,1fr)}}
  .kpi{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:16px 20px}
  .kpi-v{font-size:26px;font-weight:800;color:var(--text);line-height:1.2}
  .kpi-l{font-size:13px;color:var(--light);margin-top:4px}
  .grid{display:grid;grid-template-columns:1.15fr 1.45fr 1fr;gap:18px;align-items:start}
  @media(max-width:1180px){.grid{grid-template-columns:1fr}}
  .pane{
    background:var(--surface); border:1px solid var(--border); border-radius:16px;
    overflow:hidden; box-shadow:0 2px 10px rgba(15,23,42,.03);
  }
  .pane-hd{
    padding:15px 18px; border-bottom:1px solid var(--border); background:var(--subtle);
    font-size:15.5px; font-weight:800; display:flex; justify-content:space-between; align-items:center;
  }
  .pane-bd{padding:16px 18px; max-height:680px; overflow:auto}
  .item{
    background:var(--subtle); border:1px solid var(--border); border-radius:12px;
    padding:14px 16px; margin-bottom:12px; cursor:pointer; transition:all .15s;
  }
  .item:hover,.item.active{border-color:var(--primary);background:#f0f6ff;box-shadow:0 2px 8px rgba(37,99,235,.08)}
  .pill{display:inline-flex;align-items:center;padding:3px 11px;border-radius:999px;font-size:12.5px;font-weight:700}
  .pill.ok{background:var(--ok-soft);color:var(--ok);border:1px solid #a7f3d0}
  .pill.warn{background:var(--warn-soft);color:var(--warn);border:1px solid #fde68a}
  .pill.err{background:var(--err-soft);color:var(--err);border:1px solid #fecaca}
  .pill.iso{background:var(--iso-soft);color:var(--iso);border:1px solid #ddd6fe}
  .pdf-box{
    background:#fafcff; border:1px solid var(--border); border-radius:12px;
    padding:16px; white-space:pre-wrap; font-size:14px; line-height:1.75; color:#1e293b;
  }
  .hl{background:#fef08a;color:#0f172a;padding:2px 5px;border-radius:4px;font-weight:700}
  .code-box{
    background:#0f172a; color:#e2e8f0; border-radius:10px; padding:14px;
    font-family:Consolas,ui-monospace,monospace; font-size:13px; line-height:1.65;
    white-space:pre-wrap; overflow:auto; margin-top:10px;
  }
  .log-row{font-size:13px;color:var(--muted);padding:7px 0;border-bottom:1px dashed var(--border)}
  .empty{color:var(--light);font-size:14.5px;padding:18px 4px;line-height:1.75}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>🔬 Paper<b>2</b>Lab</span>
    <span class="badge-top">商用 API 与异步队列控制台</span>
  </div>
  <div class="nav-actions">
    <a class="link-btn" href="http://127.0.0.1:8501" target="_blank">🏠 打开 Paper2Lab 统一主驾驶舱 (8501)</a>
    <a class="link-btn" href="/openapi.json" target="_blank">📑 OpenAPI 3.1 契约</a>
  </div>
</header>

<div class="container">
  <section class="control-card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;flex-wrap:wrap;gap:8px">
      <div>
        <div style="font-size:17px;font-weight:800">异步审计任务与多租户合规测试</div>
        <div style="font-size:13.5px;color:var(--light)">同一套 V3 跨学科审计引擎的商用级 REST / SSE 接口封装 · 内置安全沙箱、零留存物理擦除与 SHA-256 防篡改账本</div>
      </div>
      <span id="statusBadge" class="pill iso">待命</span>
    </div>
    <div class="control-row">
      <label class="fld">租户策略（认证凭证）
        <select id="token">
          <option value="p2l-saas-demo-key">高校/期刊审稿租户（SaaS · 阅后即焚零留存）</option>
          <option value="p2l-private-inst-key">院所/药企私有化租户（strict_local · 物理禁出公网）</option>
        </select>
      </label>
      <label class="fld">论文 PDF（必需）<input type="file" id="pdf" accept=".pdf"/></label>
      <label class="fld">代码 ZIP（可选）<input type="file" id="code" accept=".zip"/></label>
      <label class="fld">实测数据 CSV/XLSX/JSON（可选）<input type="file" id="tab" accept=".csv,.tsv,.xlsx,.json"/></label>
      <button class="primary" onclick="submitJob()">🚀 提交上传文件</button>
    </div>
    <div class="btn-group">
      <button class="demo" onclick="runDemoJob()">⚡ 一键试跑跨学科示例（生物统计 + 化学 + 5轮 CSV）</button>
      <button onclick="exportReview()">📋 导出期刊审稿意见单</button>
      <button onclick="checkLedger()">🔒 校验防篡改电子审计账本</button>
    </div>
  </section>

  <section class="kpi-row">
    <div class="kpi"><div class="kpi-v" id="kPacks">—</div><div class="kpi-l">激活学科规则包</div></div>
    <div class="kpi"><div class="kpi-v" id="kFindings">—</div><div class="kpi-l">提取与比对结论数</div></div>
    <div class="kpi"><div class="kpi-v" id="kChecks">—</div><div class="kpi-l">学科确定性校验（StatCheck/GRIM/化学）</div></div>
    <div class="kpi"><div class="kpi-v" id="kReady">—</div><div class="kpi-l">复现就绪度 / 零留存状态</div></div>
  </section>

  <section class="grid">
    <div class="pane">
      <div class="pane-hd"><span>📄 论文原文与 BBox 锚点</span><span id="pdfMeta" style="font-size:13px;color:var(--light)">待载入</span></div>
      <div class="pane-bd" id="pdfPane">
        <div class="empty">点击上方「⚡ 一键试跑跨学科示例」或上传论文后，点击中间任意结论条目，左侧会自动翻页并高亮论文原文依据。</div>
      </div>
    </div>

    <div class="pane">
      <div class="pane-hd"><span>⚖️ 柔性科学容差矩阵与学科校验</span><span id="midMeta" style="font-size:13px;color:var(--light)">0 项</span></div>
      <div class="pane-bd" id="midPane">
        <div class="empty">支持 7 态柔性科学判定：精确一致 · 合理误差内一致 · 统计兼容 · 趋势一致 · 条件性偏移 · 硬冲突 · 待判定。</div>
      </div>
    </div>

    <div class="pane">
      <div class="pane-hd"><span>🛡️ 代码溯源、协同批注与实时事件</span><span style="font-size:13px;color:var(--light)">SSE / WORM</span></div>
      <div class="pane-bd">
        <div id="codeDetail"></div>
        <div style="font-size:13.5px;font-weight:700;margin:10px 0 6px;color:var(--muted)">实时调度与合规日志</div>
        <div id="sseLog"><div class="empty" style="padding:6px 0">等待提交任务…</div></div>
      </div>
    </div>
  </section>
</div>

<script>
let currentJobId = null, currentResult = null;
const authHeaders = () => ({'X-API-Key': document.getElementById('token').value});

function pillCls(v){
  if(['exact_match','within_tolerance','statistically_compatible','directional_trend_match','consistent'].includes(v)) return 'ok';
  if(['conditional_deviation'].includes(v)) return 'warn';
  if(['hard_conflict','inconsistent'].includes(v)) return 'err';
  return 'iso';
}
function addLog(msg){
  const el = document.getElementById('sseLog');
  if(el.querySelector('.empty')) el.innerHTML = '';
  el.innerHTML = `<div class="log-row"><b>${new Date().toLocaleTimeString()}</b> · ${msg}</div>` + el.innerHTML;
}
async function runDemoJob(){
  document.getElementById('statusBadge').textContent = '提交内置示例中…';
  addLog('发起一键跨学科示例审计（demo/crossdomain_paper.pdf + crossdomain_results.csv）');
  const r = await fetch('/api/v1/demo-job', {method:'POST', headers:authHeaders()});
  const data = await r.json();
  if(!r.ok){ alert(data.detail || JSON.stringify(data)); return; }
  currentJobId = data.job_id;
  addLog(`异步任务入队 ${currentJobId} · 路由=${data.route_tier} · 留存=${data.retention_mode}`);
  pollUntilDone(currentJobId);
}
async function submitJob(){
  const pdf = document.getElementById('pdf').files[0];
  if(!pdf){ alert('请先选择论文 PDF，或直接点击绿色「一键试跑跨学科示例」按钮'); return; }
  const fd = new FormData();
  fd.append('pdf', pdf);
  const code = document.getElementById('code').files[0];
  if(code) fd.append('code', code);
  const tab = document.getElementById('tab').files[0];
  if(tab) fd.append('tabular', tab);
  document.getElementById('statusBadge').textContent = '沙箱体检中…';
  addLog('提交上传文件，正在执行 Level 1 安全沙箱检查…');
  const r = await fetch('/api/v1/jobs', {method:'POST', headers:authHeaders(), body:fd});
  const data = await r.json();
  if(!r.ok){ alert(data.detail || JSON.stringify(data)); return; }
  currentJobId = data.job_id;
  addLog(`任务创建成功 ${currentJobId} · 路由=${data.route_tier} · 留存=${data.retention_mode}`);
  pollUntilDone(currentJobId);
}
async function pollUntilDone(jobId){
  const r = await fetch(`/api/v1/jobs/${jobId}`, {headers:authHeaders()});
  const job = await r.json();
  document.getElementById('statusBadge').textContent = `${job.stage} (${job.progress_pct}%)`;
  if(job.status === 'queued' || job.status === 'running'){
    setTimeout(() => pollUntilDone(jobId), 450);
    return;
  }
  if(job.status === 'completed'){
    currentResult = job.result;
    document.getElementById('statusBadge').className = 'pill ok';
    document.getElementById('statusBadge').textContent = '审计完成 · 100%';
    addLog(`审计完成！学科包=[${(currentResult.domain_packs||[]).join(', ')}]，零留存策略=${job.retention_mode}`);
    renderAll(job);
  } else {
    document.getElementById('statusBadge').className = 'pill err';
    document.getElementById('statusBadge').textContent = job.status;
    addLog(`任务结束: ${job.status} ${job.error || ''}`);
  }
}
function renderAll(job){
  const res = job.result || {};
  document.getElementById('kPacks').textContent = (res.domain_packs||[]).join(' · ') || '通用基线';
  document.getElementById('kFindings').textContent = (res.findings||[]).length;
  document.getElementById('kChecks').textContent = (res.domain_checks||[]).length;
  document.getElementById('kReady').textContent = `${(res.readiness||{}).total ?? '—'} 分 (${job.retention_mode})`;
  document.getElementById('pdfMeta').textContent = `共 ${res.page_count || 0} 页`;
  document.getElementById('midMeta').textContent = `${(res.findings||[]).length} 条发现 · ${(res.domain_checks||[]).length} 项校验`;
  renderPdfPage(1, '');
  let html = '';
  (res.findings||[]).forEach((f, idx) => {
    const v = f.tolerance_verdict || f.status;
    html += `<div class="item" onclick="focusFinding(${idx})">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
        <b style="font-size:15px">${f.display_name}</b><span class="pill ${pillCls(v)}">${v}</span>
      </div>
      <div style="color:var(--muted);margin-top:6px;font-size:13.5px">
        论文：<b>${(f.paper||{}).raw_value || '—'}</b>（${(f.paper||{}).location || '—'}） ↔ 对照：<b>${(f.code||{}).raw_value || '—'}</b>
      </div>
      ${f.tolerance_detail ? `<div style="color:var(--primary);margin-top:6px;font-size:13px">📏 ${f.tolerance_detail}</div>` : ''}
    </div>`;
  });
  if((res.domain_checks||[]).length){
    html += `<div style="font-size:15px;font-weight:800;margin:16px 0 10px">🧪 学科确定性校验（StatCheck / GRIM / 化学与物理边界）</div>`;
    res.domain_checks.forEach(dc => {
      html += `<div class="item" onclick="renderPdfPage(1, ${JSON.stringify(dc.snippet || '')})">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <b>${dc.title}</b><span class="pill ${pillCls(dc.verdict)}">${dc.verdict}</span>
        </div>
        <div style="color:var(--muted);margin-top:6px;font-size:13.5px">${dc.reason}</div>
      </div>`;
    });
  }
  document.getElementById('midPane').innerHTML = html || '<div class="empty">无提取项</div>';
  if((res.findings||[]).length) focusFinding(0);
}
function renderPdfPage(pageNo, snippet){
  const pages = (currentResult && currentResult.pages) || [];
  const p = pages.find(x => x.page === pageNo) || pages[0];
  if(!p) return;
  let txt = (p.text || '').replace(/&/g,'&amp;').replace(/</g,'&lt;');
  if(snippet){
    const key = String(snippet).trim().slice(0, 36).replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
    if(key) txt = txt.replace(new RegExp(key, 'i'), m => `<span class="hl">${m}</span>`);
  }
  document.getElementById('pdfPane').innerHTML =
    `<div style="margin-bottom:8px;font-size:13.5px;color:var(--primary);font-weight:700">第 ${p.page} 页 · 已建 ${(p.blocks||[]).length} 个 BBox 定位块</div>`
    + `<div class="pdf-box">${txt}</div>`;
}
function focusFinding(idx){
  const f = (currentResult.findings || [])[idx];
  if(!f) return;
  const m = ((f.paper && f.paper.location) || '').match(/Page\s*(\d+)/i);
  renderPdfPage(m ? parseInt(m[1], 10) : 1, (f.paper && (f.paper.raw_value || f.paper.snippet)) || '');
  const c = f.code || {};
  document.getElementById('codeDetail').innerHTML = `<div class="item active" style="cursor:default">
    <div style="font-weight:800;font-size:14.5px">${f.display_name} · 对照出处：${c.location || '无'}</div>
    <div class="code-box">${c.snippet || '（无对照代码/数据片段）'}</div>
    <div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap">
      <button onclick="annotate('${f.param_key}','tolerable_variance')">✓ 标为合理误差</button>
      <button onclick="overrideTol('${f.param_key}')">⚖️ 5% 自定义容差重算</button>
    </div></div>`;
}
async function annotate(key, decision){
  if(!currentJobId) return;
  const r = await fetch(`/api/v1/jobs/${currentJobId}/annotations`, {
    method:'POST', headers:{...authHeaders(),'Content-Type':'application/json'},
    body: JSON.stringify({target_key:key, decision, comment:'审稿控制台确认'})
  });
  const d = await r.json();
  addLog(`人工批注已写入账本：${key} → ${decision} (${d.id})`);
}
async function overrideTol(key){
  if(!currentJobId) return;
  const r = await fetch(`/api/v1/jobs/${currentJobId}/tolerance-override`, {
    method:'POST', headers:{...authHeaders(),'Content-Type':'application/json'},
    body: JSON.stringify({param_key:key, rel_tol:0.05, rationale:'按学科常规 5% 容差重算'})
  });
  const d = await r.json();
  addLog(`自定义容差重算：${key} → ${d.recalculated_verdict}（${d.recalculated_reason}）`);
}
async function checkLedger(){
  const r = await fetch('/api/v1/audit-ledger', {headers:authHeaders()});
  const d = await r.json();
  if(!r.ok){ alert(d.detail || '校验失败'); return; }
  addLog(`🔒 电子审计账本全链校验：${d.chain_intact ? '完整通过' : '发现篡改'}（共 ${d.chain_total_entries} 条 SHA-256 哈希链记录）`);
}
async function exportReview(){
  if(!currentJobId){ alert('请先完成一次审计'); return; }
  const r = await fetch(`/api/v1/jobs/${currentJobId}/peer-review`, {headers:authHeaders()});
  const md = await r.text();
  const blob = new Blob([md], {type:'text/markdown'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `paper2lab_review_${currentJobId}.md`;
  a.click();
}
</script>
</body>
</html>
"""
