"""The /monitor page: the daily report, readable without curl.

A string for the same reason as the other pages: no static-file path to get wrong
on Railway. All figures come from GET /monitor/report; nothing is worked out here.
"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Daily solar report</title>
<style>
  :root{--bg:#0e1116;--card:#161b22;--line:#272e38;--fg:#e6edf3;--dim:#8b949e;
        --bad:#f85149;--accent:#388bfd;--sel:rgba(56,139,253,.16)}
  @media (prefers-color-scheme: light){
    :root{--bg:#f6f8fa;--card:#fff;--line:#d0d7de;--fg:#1f2328;--dim:#59636e;
          --accent:#0969da}}
  *{box-sizing:border-box}
  body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);
       font:15px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
  .wrap{max-width:980px;margin:0 auto}
  h1{font-size:22px;margin:0 0 4px}
  h2{font-size:16px;margin:0 0 4px}
  .dim{color:var(--dim);font-size:13px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:16px;margin-top:16px}
  .scroll{overflow-x:auto}
  table{width:100%;border-collapse:collapse;font-size:14px;margin-top:10px}
  th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;
        font-variant-numeric:tabular-nums;white-space:nowrap}
  th{font-weight:600;color:var(--dim);font-size:13px;vertical-align:bottom}
  th:first-child,td:first-child{text-align:left;white-space:normal}
  tr.total td{font-weight:700;border-bottom-width:2px}
  .big{font-size:22px;font-weight:700}
  button.n{font:inherit;font-weight:600;color:var(--accent);background:none;border:0;
           padding:4px 8px;margin:-4px -8px;border-radius:6px;cursor:pointer}
  button.n:hover,button.n[aria-pressed=true]{background:var(--sel)}
  button:focus-visible,input:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  input{padding:9px 11px;border-radius:7px;border:1px solid var(--line);
        background:var(--bg);color:var(--fg);font-size:14px;width:260px;max-width:100%}
  #matrix th{white-space:normal}
  @media (max-width:600px){
    body{padding:16px 8px} .card{padding:12px}
    #matrix{font-size:13px} #matrix th,#matrix td{padding:8px 4px} .big{font-size:18px}}
  #msg,.bad{color:var(--bad);font-size:14px;margin-top:10px}
  .row{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
  button.go{font:inherit;font-weight:600;padding:8px 16px;border:0;border-radius:7px;
            background:#1f6feb;color:#fff;cursor:pointer}
</style>
</head>
<body>
<div class="wrap">
  <h1>Daily solar report</h1>
  <div class="dim" id="period">Loading&hellip;</div>
  <div id="msg" role="status"></div>
  <div class="card" id="reportcard" hidden>
    <h2>Did the inverter reach its full rating?</h2>
    <div class="dim">Each plant's best moment in the period, compared with its inverter's
      rated kW. Click a number to see the plants.</div>
    <div class="scroll"><table id="matrix"></table></div>
    <div class="dim" id="rest" style="margin-top:10px"></div>
  </div>

  <div class="card" id="listcard" hidden>
    <h2 id="listtitle" tabindex="-1"></h2>
    <form id="login" hidden>
      <label for="token">Customer names need the trigger token (the same one as Fast Sync).
        This browser remembers it.</label>
      <div class="row"><input id="token" type="password" autocomplete="off">
        <button class="go">Show names</button></div>
      <div class="bad" id="tokmsg" role="alert"></div>
    </form>
    <div class="scroll"><table id="list"></table></div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const num = (v, d, unit) => v == null ? '-' : Number(v).toFixed(d) + (unit || '');
const nf = n => (n ?? 0).toLocaleString();
const date = s => s ? new Date(s + 'T00:00:00').toLocaleDateString('en-GB',
  {day:'numeric', month:'short', year:'numeric'}) : '-';
// Same storage key as the other pages: one token for all of them.
const KEY = 'saj_bf_token';
let data = null, picked = null;

async function load(){
  $('msg').textContent = '';
  try{
    const r = await fetch('/monitor/report',
      {headers: {'X-Trigger-Token': localStorage.getItem(KEY) || ''}});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    data = j; render();
  }catch(e){ $('period').textContent = ''; $('msg').textContent = 'Could not load the report: ' + e.message; }
}

function render(){
  $('period').textContent = date(data.period_start) + ' to ' + date(data.period_end) +
    '. Today is never included.';
  const gs = data.groups || [];
  let h = '<tr><th scope="col"></th>' + gs.map(g => '<th scope="col">' + esc(g.label) +
    '</th><th scope="col">Share</th>').join('') + '</tr>';
  h += '<tr class="total"><td>Total plants</td>' + gs.map(g => '<td><span class="big">' +
    nf(g.plants) + '</span></td><td>100%</td>').join('') + '</tr>';
  h += '<tr><td>Linked customers</td>' + gs.map(g => '<td>' + nf(g.customers) +
    '</td><td></td>').join('') + '</tr>';
  (data.bands || []).forEach(b => {
    h += '<tr><td>' + esc(b.label) + '</td>' + gs.map(g => {
      const n = (g.bands || {})[b.key] || 0;
      return '<td>' + (n ? '<button class="n" aria-pressed="false" data-g="' + esc(g.key) +
        '" data-b="' + esc(b.key) + '">' + nf(n) + '</button>' : '0') + '</td><td>' +
        (g.plants ? (n / g.plants * 100).toFixed(1) + '%' : '-') + '</td>';
    }).join('') + '</tr>';
  });
  $('matrix').innerHTML = h;
  $('rest').textContent = nf(data.under_7_days) + ' more plants have fewer than 7 days ' +
    'of data, so they are not analysed yet.';
  $('reportcard').hidden = false;
  document.querySelectorAll('button.n').forEach(b => {
    b.onclick = () => show(b);
    if (picked && b.dataset.g === picked.g && b.dataset.b === picked.b) show(b);
  });
}

function show(btn){
  document.querySelectorAll('button.n').forEach(b =>
    b.setAttribute('aria-pressed', String(b === btn)));
  const {g, b} = btn.dataset;
  picked = {g, b};
  const rows = (data.plants || []).filter(p => p.group === g && p.band === b);
  const label = (list, key) => ((list || []).find(x => x.key === key) || {}).label || key;
  $('listtitle').textContent = label(data.bands, b) + ', ' + label(data.groups, g) +
    ': ' + btn.textContent;
  $('login').hidden = !data.names_locked;
  $('list').hidden = !!data.names_locked;
  $('list').innerHTML = '<tr><th scope="col">Customer</th><th scope="col">% of rating</th>' +
    '<th scope="col">Best kW</th><th scope="col">Inverter kW</th>' +
    '<th scope="col">Best moment</th><th scope="col">System kWp</th>' +
    '<th scope="col">Days of data</th><th scope="col">Status</th></tr>' +
    rows.map(p => '<tr><td>' + esc(p.customer_name || p.plant_name || p.plant_uid) +
      (p.customer_name ? '' : ' <span class="dim">(not linked)</span>') + '</td><td>' +
      num(p.inverter_pct, 0, '%') + '</td><td>' + num(p.best_moment_kw, 2) + '</td><td>' +
      num(p.inverter_kw, 1) + '</td><td>' + esc(p.best_moment_myt || '-') + '</td><td>' +
      num(p.kwp, 2) + '</td><td>' + nf(p.days_with_data) + '</td><td>' +
      esc(String(p.status || '-').replace(/_/g, ' ').toLowerCase()) + '</td></tr>').join('');
  $('listcard').hidden = false;
  $('listtitle').focus({preventScroll: true});
  $('listcard').scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches
    ? 'auto' : 'smooth', block: 'start'});
}

$('token').value = localStorage.getItem(KEY) || '';
$('login').addEventListener('submit', async e => {
  e.preventDefault();
  localStorage.setItem(KEY, $('token').value.trim());
  $('tokmsg').textContent = '';
  await load();
  if (data && data.names_locked) $('tokmsg').textContent = 'That token is not correct.';
});
load();
</script>
</body>
</html>"""
