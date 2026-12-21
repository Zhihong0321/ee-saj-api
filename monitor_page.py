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
  #date{margin:12px 0 16px;padding:14px 18px;border-radius:10px;background:var(--sel);
        border-left:5px solid var(--accent)}
  #day{display:block;font-size:36px;line-height:1.2;font-weight:750}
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
  .matrix th{white-space:normal}
  p,ol{margin:8px 0;max-width:72ch} ol{padding-left:22px} li{margin:3px 0}
  .eg{border-left:3px solid var(--accent);padding-left:10px}
  @media (max-width:600px){
    body{padding:16px 8px} .card{padding:12px}
    .matrix{font-size:13px} .matrix th,.matrix td{padding:8px 4px} .big{font-size:18px}}
  #msg,.bad{color:var(--bad);font-size:14px;margin-top:10px}
  .row{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
  button.go{font:inherit;font-weight:600;padding:8px 16px;border:0;border-radius:7px;
            background:#1f6feb;color:#fff;cursor:pointer}
</style>
</head>
<body>
<div class="wrap">
  <h1>Daily solar report</h1>
  <div id="date"><div>Report date</div><strong id="day">Loading&hellip;</strong>
    <div id="period"></div></div>
  <div id="msg" role="status"></div>
  <div id="report" hidden>
    <p id="intro"></p>

    <div class="card">
      <h2>1. Best day: is the plant generating enough?</h2>
      <p>For each plant we look at every day in the period and pick its <b>best day</b>, the
        one with the most kWh. We use the best day, not the average, so rainy days do not
        count against the plant. If even its best day is low, the plant or its recorded
        size is likely wrong.</p>
      <ol>
        <li><b>Sun peak hours</b> = best day's kWh &divide; system size in kWp.</li>
        <li><b>Score</b> = sun peak hours &divide; 3.3, our standard.</li>
        <li>A score <b>below 95%</b> is low. That means the best day was under 3.135 sun peak
          hours.</li>
      </ol>
      <p class="eg"><b>Example:</b> a 7.44 kWp system made 20 kWh on its best day.
        20 &divide; 7.44 = 2.69 sun peak hours. 2.69 &divide; 3.3 = 81%, so it is low.</p>
      <div class="scroll"><table class="matrix" id="scores"></table></div>
    </div>

    <div class="card">
      <h2>2. Best moment: did the inverter reach its full rating?</h2>
      <p>Inverters send a power reading about every 5 minutes. For each plant we pick its
        <b>best moment</b>, the highest reading in the whole period, which can fall on a
        different day from the best day.</p>
      <ol>
        <li><b>% of full rating</b> = best moment in kW &divide; the inverter's rated kW.</li>
        <li><b>100% or more</b> means the inverter reached full power at least once. Going
          slightly above 100% is normal.</li>
        <li>A low % can mean a fault, shade or dirt. It can also mean the inverter is simply
          larger than the panels need.</li>
      </ol>
      <p class="eg"><b>Example:</b> a 12 kW inverter's highest reading was 5.44 kW.
        5.44 &divide; 12 = 45%, so it is counted in &ldquo;Below 70%&rdquo;.</p>
      <div class="scroll"><table class="matrix" id="bands"></table></div>
    </div>

    <div class="card">
      <h2>3. Newer plants: not analysed yet</h2>
      <p>These plants have <b>fewer than 7 days of data</b>. That is too little for a fair
        best day or best moment, so they get no result yet. Each one moves into the tables
        above by itself once it has 7 days.</p>
      <p>A plant that stays under &ldquo;No generation data yet&rdquo; for more than a few
        days may have an inverter that is not switched on or not connected to SAJ.</p>
      <div class="scroll"><table class="matrix" id="new"></table></div>
    </div>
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
const date = (s, month) => s ? new Date(s + 'T00:00:00').toLocaleDateString('en-GB',
  {day:'numeric', month: month || 'short', year:'numeric'}) : '-';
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
  }catch(e){ $('day').textContent = 'Not available'; $('msg').textContent = 'Could not load the report: ' + e.message; }
}

function render(){
  $('day').textContent = date(data.period_end, 'long');
  $('period').textContent = 'Uses the 30 days from ' + date(data.period_start) + ' to ' +
    date(data.period_end) + '. Today is never included.';
  $('intro').textContent = 'This report covers the last 30 finished days. Plants are split ' +
    'into two groups by how many days of data we hold for them in total: 30 days or more, and ' +
    '7 to 29 days. ' + nf(data.under_7_days) + ' newer plants have fewer than 7 days, so they ' +
    'are listed separately in section 3. Click any blue number to see the plants behind it.';
  table('scores', data.scores, data.groups);
  table('bands', data.bands, data.groups);
  table('new', data.new, data.new_plants ? [data.new_plants] : []);
  $('report').hidden = false;
  document.querySelectorAll('button.n').forEach(b => {
    b.onclick = () => show(b);
    if (picked && b.dataset.g === picked.g && b.dataset.t === picked.t &&
        b.dataset.k === picked.k) show(b);
  });
}

// One table: a row per result, a column per group. `kind` is scores, bands or new.
function table(kind, rows, gs){
  gs = gs || [];
  let h = '<tr><th scope="col"></th>' + gs.map(g => '<th scope="col">' + esc(g.label) +
    '</th><th scope="col">Share</th>').join('') + '</tr>';
  h += '<tr class="total"><td>Total plants</td>' + gs.map(g => '<td><span class="big">' +
    nf(g.plants) + '</span></td><td>100%</td>').join('') + '</tr>';
  h += '<tr><td>Linked customers</td>' + gs.map(g => '<td>' + nf(g.customers) +
    '</td><td></td>').join('') + '</tr>';
  (rows || []).forEach(b => {
    h += '<tr><td>' + esc(b.label) + '</td>' + gs.map(g => {
      const n = (g[kind] || {})[b.key] || 0;
      return '<td>' + (n ? '<button class="n" aria-pressed="false" data-g="' + esc(g.key) +
        '" data-t="' + kind + '" data-k="' + esc(b.key) + '">' + nf(n) + '</button>' : '0') + '</td><td>' +
        (g.plants ? (n / g.plants * 100).toFixed(1) + '%' : '-') + '</td>';
    }).join('') + '</tr>';
  });
  $(kind).innerHTML = h;
}

const COLS = {
  scores: [['Score', p => p.score == null ? '-' : num(p.score * 100, 0, '%')],
           ['Sun peak hours', p => num(p.best_sunpeak, 2)],
           ['Best day', p => esc(date(p.best_day))],
           ['Best day kWh', p => num(p.best_day_kwh, 2)],
           ['System kWp', p => num(p.kwp, 2)],
           ['Last day with generation', p => esc(date(p.last_generation_day))]],
  bands: [['% of full rating', p => num(p.inverter_pct, 0, '%')],
          ['Best moment kW', p => num(p.best_moment_kw, 2)],
          ['Inverter kW', p => num(p.inverter_kw, 1)],
          ['When', p => esc(p.best_moment_myt || '-')],
          ['System kWp', p => num(p.kwp, 2)],
          ['Best-day score', p => p.score == null ? '-' : num(p.score * 100, 0, '%')]],
  new: [['Last day with generation', p => esc(date(p.last_generation_day))],
        ['Best day kWh', p => num(p.best_day_kwh, 2)],
        ['Inverter kW', p => num(p.inverter_kw, 1)],
        ['System kWp', p => num(p.kwp, 2)]],
};

function show(btn){
  document.querySelectorAll('button.n').forEach(b =>
    b.setAttribute('aria-pressed', String(b === btn)));
  const {g, t, k} = btn.dataset;
  picked = {g, t, k};
  const rows = (data.plants || []).filter(p =>
    p.group === g && ({scores: p.status, bands: p.band, new: p.new})[t] === k);
  if (t === 'scores') rows.sort((x, y) => (x.score ?? 99) - (y.score ?? 99));
  const cols = COLS[t];
  const label = (list, key) => ((list || []).find(x => x.key === key) || {}).label || key;
  $('listtitle').textContent = label(data[t], k) + ' (' + label([...data.groups, data.new_plants], g) +
    '): ' + btn.textContent;
  $('login').hidden = !data.names_locked;
  $('list').hidden = !!data.names_locked;
  $('list').innerHTML = '<tr><th scope="col">Customer</th>' +
    cols.map(c => '<th scope="col">' + c[0] + '</th>').join('') +
    '<th scope="col">Days of data</th></tr>' +
    rows.map(p => '<tr><td>' + esc(p.customer_name || p.plant_name || p.plant_uid) +
      (p.customer_name ? '' : ' <span class="dim">(not linked)</span>') + '</td>' +
      cols.map(c => '<td>' + c[1](p) + '</td>').join('') +
      '<td>' + nf(p.days_with_data) + '</td></tr>').join('');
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
