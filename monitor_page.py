"""The /monitor page: the daily report, readable without curl.

A string for the same reason as the other pages: no static-file path to get wrong
on Railway. All figures come from GET /monitor/report; nothing is worked out here.

Phone first. Results are on the page; every explanation sits behind a [?] button,
in the <template> blocks near the end of the body.
"""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Daily solar report</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Archivo:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root{color-scheme:light dark;
    --bg:light-dark(#fff,#101820);--ink:light-dark(#10263f,#e9eff5);
    --dim:light-dark(#51647a,#a3b3c4);--line:light-dark(#d8e0e8,#2b3947);
    --fill:light-dark(#eef2f6,#1a2530);--link:light-dark(#0b57b7,#83b7ff);
    --sun:#ffd02b;--on-sun:#10263f;
    --stopped:light-dark(#c4231a,#ff7b6e);--dropped:light-dark(#c2510a,#ff9d57);
    --string:light-dark(#8a3a9b,#d79be4);--possible:light-dark(#8f6d00,#e8c04a);
    --gaps:light-dark(#4a6b8a,#8fb0cf);--good:light-dark(#1c7a54,#5cc797)}
  *{box-sizing:border-box;min-width:0}
  body{margin:0;background:var(--bg);color:var(--ink);
       font:16px/1.5 Archivo,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
       font-variant-numeric:tabular-nums}
  [hidden]{display:none!important}
  .in{max-width:1000px;margin:0 auto;padding-inline:max(16px,env(safe-area-inset-left))}
  button,input{font:inherit;color:inherit}
  button{cursor:pointer}
  :focus-visible{outline:3px solid var(--link);outline-offset:2px}

  header{background:var(--sun);color:var(--on-sun);padding:18px 0 16px}
  header h1{font-size:16px;font-weight:500;margin:0}
  header .q{color:var(--on-sun);margin:-10px 0}
  header .q::before{border-color:currentColor;color:inherit}
  header .q:hover::before{background:var(--on-sun);color:var(--sun)}
  #day{font-size:clamp(30px,8.6vw,46px);line-height:1.1;font-weight:700;margin:2px 0 4px}
  #period{font-size:15px;margin:0}

  nav{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line)}
  nav .in{display:grid;grid-template-columns:repeat(4,1fr);padding-inline:8px}
  nav button{background:none;border:0;border-bottom:3px solid transparent;min-height:58px;
             padding:7px 2px 5px;font-size:14px;line-height:1.2;color:var(--dim)}
  nav button b{display:block;font-size:19px;font-weight:700;color:var(--ink)}
  nav button[aria-selected=true]{border-color:var(--ink);color:var(--ink);font-weight:600}

  main{padding:18px 0 48px}
  .head{display:flex;align-items:center;gap:4px}
  h2{font-size:22px;line-height:1.2;font-weight:700;margin:0}
  h3{font-size:17px;line-height:1.3;font-weight:600;margin:0}
  .q{flex:none;width:44px;height:44px;margin:-6px 0;border:0;background:none;padding:0;
     display:grid;place-items:center}
  .q::before{content:"?";width:26px;height:26px;border-radius:50%;border:2px solid var(--link);
     color:var(--link);font-size:15px;line-height:22px;font-weight:700;text-align:center}
  .q:hover::before{background:var(--link);color:var(--bg)}
  .dim{color:var(--dim)}
  .s{font-size:15px}
  p{margin:0}

  .find{display:flex;align-items:center;gap:12px;width:100%;min-height:50px;padding:8px 14px;margin-bottom:14px;
        border:1px solid var(--dim);border-radius:8px;background:var(--bg);color:var(--dim);text-align:left}
  .find svg{flex:none;width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round}
  .seg{display:grid;grid-template-columns:repeat(3,1fr);background:var(--fill);border-radius:8px;
       padding:3px;margin-bottom:22px}
  .seg button{border:0;background:none;border-radius:6px;min-height:46px;font-size:14px;
              line-height:1.2;padding:4px 2px;color:var(--dim)}
  .seg b{display:block;font-size:15px;color:var(--ink);font-weight:600}
  .seg [aria-pressed=true]{background:var(--bg);color:var(--ink);box-shadow:0 0 0 1px var(--line)}

  .strip{display:flex;gap:2px;height:22px;margin:14px 0 4px;border-radius:4px;overflow:hidden}
  .strip i{background:var(--c);min-width:5px}

  .rows{list-style:none;margin:0;padding:0}
  .rows li{border-bottom:1px solid var(--line)}
  .rows button{display:grid;grid-template-columns:3.3em minmax(0,1fr) 12px;gap:12px;align-items:center;
     width:100%;min-height:62px;padding:10px 0;border:0;background:none;text-align:left}
  .rows .n{font-size:25px;line-height:1;font-weight:700;color:var(--c,var(--ink))}
  .rows .t{display:block;font-weight:600;line-height:1.3}
  .rows .d{display:block;font-size:15px;line-height:1.35;color:var(--dim)}
  .rows button::after{content:"";width:9px;height:9px;border:solid var(--dim);border-width:2px 2px 0 0;
     transform:rotate(45deg)}
  .rows button:hover .t{text-decoration:underline;text-underline-offset:3px}
  .rows button:disabled{cursor:default;color:var(--dim)}
  .rows button:disabled .n{color:var(--dim);font-weight:500}
  .rows button:disabled::after{visibility:hidden}
  .rows button:disabled .t{text-decoration:none;font-weight:500}
  .meter{display:block;height:6px;background:var(--fill);border-radius:3px;margin-top:7px;overflow:hidden}
  .meter i{display:block;height:100%;background:var(--c,var(--gaps))}
  .rest{margin-top:28px}

  .wx{display:grid;grid-template-columns:repeat(14,1fr);gap:3px;align-items:end;height:112px;margin-top:10px}
  .wx div{font-size:12px;line-height:1.3;text-align:center;color:var(--dim)}
  .wx i{display:block;background:var(--sun);border-radius:2px 2px 0 0}
  .wx .low i{background:var(--gaps)}
  .wx b{display:block;font-weight:600;color:var(--ink)}

  @media(min-width:820px){
    .cols{display:grid;grid-template-columns:minmax(0,7fr) minmax(0,5fr);gap:56px}
    nav .in{grid-template-columns:repeat(4,150px);padding-inline:16px}
    .seg,.find{max-width:460px}
    .side{margin-top:0}
  }

  dialog{border:0;padding:0;background:var(--bg);color:var(--ink);max-width:none;max-height:none;margin:0;
         overscroll-behavior:contain}
  dialog::backdrop{background:rgba(8,18,30,.55)}
  #list,#plant{width:100%;height:100vh;height:100dvh}
  #help{width:100%;max-height:86vh;margin-top:auto;border-radius:16px 16px 0 0;
        padding-bottom:env(safe-area-inset-bottom)}
  .bar{position:sticky;top:0;z-index:1;background:var(--bg);border-bottom:1px solid var(--line);
       display:flex;align-items:center;gap:4px;padding:10px 8px 10px 16px}
  .bar h2{flex:1;font-size:19px}
  .bar button.x{flex:none;border:0;background:none;min-width:64px;min-height:44px;font-weight:600;color:var(--link)}
  .pad{padding:14px 16px 32px}
  @media(min-width:700px){
    #list,#plant{width:600px;margin-left:auto}
    #help{width:600px;margin:auto;border-radius:12px}
  }
  @media(prefers-reduced-motion:no-preference){
    dialog[open]{animation:up .2s ease-out}
    @keyframes up{from{transform:translateY(28px)}}
  }
  #help p,#help li{font-size:16px;line-height:1.55}
  #help p,#help ul,#help ol{margin:0 0 14px}
  #help ul,#help ol{padding-left:22px}
  #help li{margin-bottom:7px}
  #help h3{margin:20px 0 6px}
  .eg{background:var(--fill);border-radius:8px;padding:12px 14px}

  input{width:100%;min-height:48px;font-size:16px;padding:8px 12px;border:1px solid var(--dim);
        border-radius:8px;background:var(--bg)}
  form label{display:block;margin-bottom:8px}
  .go,.more{min-height:48px;padding:0 20px;border:0;border-radius:8px;font-weight:600;
            background:var(--ink);color:var(--bg);margin-top:10px;width:100%}
  .bad{color:var(--stopped);margin-top:8px}
  .plants{list-style:none;margin:6px 0 0;padding:0}
  .plants li{position:relative;padding:16px 0;border-bottom:1px solid var(--line)}
  .plants h3 button{border:0;background:none;padding:0;font-weight:600;text-align:left;color:var(--link);
                    text-decoration:underline;text-underline-offset:3px;text-decoration-thickness:1px}
  .plants h3 button::after{content:"";position:absolute;inset:0}
  .tag{font-weight:600;color:var(--c,var(--dim))}

  .verdict{font-size:26px;line-height:1.15;font-weight:700;color:var(--c,var(--ink));margin-bottom:6px}
  .facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 20px;margin:20px 0 0}
  .facts div{padding:10px 0;border-top:1px solid var(--line)}
  .facts dt{font-size:14px;color:var(--dim)}
  .facts dd{margin:0;font-weight:600;font-size:18px;line-height:1.3}
  .facts dd small{display:block;font-size:14px;font-weight:400;color:var(--dim)}
  #plant h3{margin-top:28px}
  #chart{display:block;width:100%;height:170px;margin-top:10px;touch-action:pan-y;cursor:pointer}
  #chart text,.axis{font-size:13px;fill:var(--dim);color:var(--dim)}
  .axis{display:flex;justify-content:space-between}
  #picked{min-height:24px;margin-top:6px;font-weight:600}
  .inv{padding:14px 0;border-bottom:1px solid var(--line)}
  .inv svg{display:block;width:100%;max-width:340px;height:44px;margin-top:12px}
  .str{display:grid;grid-template-columns:3em minmax(0,1fr) 3.4em;gap:10px;align-items:center;margin-top:8px;font-size:15px}
  .str svg{height:26px;max-width:none;margin:0}
  .str b{text-align:right}
  .top{display:flex;gap:12px;justify-content:space-between;align-items:baseline}
  .top h3{overflow-wrap:anywhere}
  .top b{flex:none;font-size:20px}
  .plants p{margin-top:4px}
  .plants svg{display:block;width:100%;max-width:340px;height:44px;margin-top:12px}
  .cap{font-size:14px;color:var(--dim)}
  #msg{padding:16px 0}
  a{color:var(--link);text-underline-offset:3px}
  .guide{margin-top:32px;font-weight:600}
  .guide a{display:inline-block;padding:10px 0}
</style>
</head>
<body>
<header><div class="in">
  <div class="head"><h1>Daily solar report</h1><button class="q" data-help="about" aria-label="What this report checks"></button></div>
  <div id="day">Loading&hellip;</div>
  <p id="period">&nbsp;</p>
</div></header>

<nav aria-label="Checks"><div class="in" role="tablist" id="tabs"></div></nav>

<main><div class="in">
  <p id="msg" class="bad" role="alert" hidden></p>
  <div id="view" hidden>
    <button class="find" id="find"><svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="8.5" cy="8.5" r="6"/><path d="M13 13l5 5"/></svg>Search customer name</button>
    <div class="seg" id="groups" role="group" aria-label="Filter by days of data"></div>

    <section id="tab-health" role="tabpanel" aria-labelledby="t-health">
      <div class="cols"><div>
        <div class="head"><h2 id="need"></h2><button class="q" data-help="health" aria-label="Explain the health check"></button></div>
        <div class="strip" id="strip" aria-hidden="true"></div>
        <ul class="rows" id="r-health"></ul>
      </div><div class="rest side">
        <div class="head"><h3>Fleet output, last 14 days</h3><button class="q" data-help="weather" aria-label="Explain fleet output"></button></div>
        <p class="dim s">% of a normal day. Blue days were cloudy for everyone.</p>
        <div class="wx" id="wx"></div>
        <h3 class="rest">No action needed</h3>
        <ul class="rows" id="r-quiet"></ul>
      </div></div>
    </section>

    <section id="tab-scores" role="tabpanel" aria-labelledby="t-scores" hidden>
      <div class="head"><h2>Best day against system size</h2><button class="q" data-help="scores" aria-label="Explain the best day check"></button></div>
      <p class="dim">Finds systems that never delivered, or a wrong recorded size.</p>
      <ul class="rows" id="r-scores"></ul>
    </section>

    <section id="tab-bands" role="tabpanel" aria-labelledby="t-bands" hidden>
      <div class="head"><h2>Best moment against inverter rating</h2><button class="q" data-help="bands" aria-label="Explain the best moment check"></button></div>
      <p class="dim">For reference. This mostly shows system design, not health.</p>
      <ul class="rows" id="r-bands"></ul>
    </section>

    <section id="tab-new" role="tabpanel" aria-labelledby="t-new" hidden>
      <div class="head"><h2>Fewer than 7 days of data</h2><button class="q" data-help="new" aria-label="Explain new plants"></button></div>
      <p class="dim">Not analysed yet. They join the other checks at 7 days.</p>
      <ul class="rows" id="r-new"></ul>
    </section>
    <p class="guide"><a href="/monitor/guide">How the monitoring works, with pictures</a><br><a href="/monitor/guide#zh" lang="zh-Hans">监控说明（中文）</a></p>
  </div>
</div></main>

<dialog id="list" aria-labelledby="listtitle">
  <div class="bar"><h2 id="listtitle"></h2><button class="q" id="listhelp" aria-label="Explain this list"></button><button class="x" data-close>Close</button></div>
  <div class="pad">
    <form id="login" hidden>
      <label for="token">Enter the trigger token to see customer names. It is the same one as Fast Sync, and this browser remembers it.</label>
      <input id="token" type="password" autocomplete="off">
      <button class="go">Show names</button>
      <p class="bad" id="tokmsg" role="alert"></p>
    </form>
    <div id="found">
      <input id="search" type="search" placeholder="Customer or plant name" aria-label="Search by customer or plant name" autocomplete="off">
      <ul class="plants" id="plants"></ul>
      <button class="more" id="more" hidden>Show more</button>
    </div>
  </div>
</dialog>

<dialog id="plant" aria-labelledby="planttitle">
  <div class="bar"><h2 id="planttitle"></h2><button class="x" data-close>Close</button></div>
  <div class="pad" id="plantbody"></div>
</dialog>

<dialog id="help" aria-labelledby="helptitle">
  <div class="bar"><h2 id="helptitle"></h2><button class="x" data-close>Close</button></div>
  <div class="pad" id="helpbody"></div>
</dialog>

<template id="h-about" data-title="What this report checks">
  <h3>Problems it can detect</h3>
  <ul>
    <li><b>Stopped inverter:</b> off, tripped, faulty or offline</li>
    <li><b>One dead inverter</b> in a plant that has several</li>
    <li><b>Output drop</b> below its own normal: from 20% with nearby plants to compare, 30% without</li>
    <li><b>Failed string:</b> which string, and from which day</li>
    <li><b>Early drop</b> in the last 7 days, before it is confirmed</li>
    <li><b>Unstable inverter:</b> trips on and off, or loses connection</li>
    <li><b>System that never delivered</b> what its size should give</li>
    <li><b>Wrong record:</b> system size on the invoice, or an inverter missing from SAJ</li>
    <li><b>New plant</b> that has not started sending data</li>
  </ul>
  <h3>Data it checks</h3>
  <ul>
    <li><b>Daily kWh</b> of every inverter (SAJ)</li>
    <li><b>Power reading</b> about every 5 minutes, in kW (SAJ)</li>
    <li><b>Power of each string</b>, in W (SAJ)</li>
    <li><b>Inverter model and rated kW</b> (SAJ)</li>
    <li><b>System size</b>: panel quantity &times; panel wattage (paid invoice)</li>
    <li><b>Postcode</b> of each plant, to find its neighbours (customer and SEDA records)</li>
  </ul>
  <h3>What it measures</h3>
  <ul>
    <li><b>Its own normal:</b> typical kWh a day, from 90 days of history</li>
    <li><b>Nearby output:</b> how plants around it did that day, which shows the local weather</li>
    <li><b>Gap from normal, in %,</b> after removing the weather</li>
    <li><b>Each string's share</b> of its inverter's power, in %</li>
    <li><b>Days with no output</b> in the last 3 and 7 days</li>
    <li><b>Best day,</b> in sun peak hours, against our 3.3 standard</li>
    <li><b>Best moment:</b> highest kW against the inverter's rating</li>
  </ul>
  <p>The [?] beside each section explains how that check works. For the full story, read the <a href="/monitor/guide">guide with pictures</a> or the <a href="/monitor/guide#zh" lang="zh-Hans">中文版</a>.</p>
</template>
<template id="h-health" data-title="How a health problem is found">
  <p>Output depends on the weather, so there is no fixed target. The check asks one question: <b>did this inverter fall behind while the plants around it did not?</b></p>
  <ol>
    <li><b>Its own normal.</b> The inverter's typical daily kWh over the 90 days before the last two weeks.</li>
    <li><b>The local weather.</b> We look at plants nearby: the same postcode first, then the district, then the region. If they made 60% of normal, it was a cloudy day there and nobody is blamed.</li>
    <li><b>The comparison.</b> The inverter's day is divided by the nearby plants' day. A healthy one stays near 100% of its own normal, rain or shine.</li>
    <li><b>The strings.</b> Each string's share of the inverter's power is compared with its usual share. Clouds dim all strings together, so a share only moves when one string changes.</li>
  </ol>
  <p class="eg"><b>Example:</b> normal is 40 kWh. Nearby plants made 60% of normal, so we expect 24 kWh. It makes 12 kWh, which is 50% of its normal after removing the weather. If it stays like that, it is flagged.</p>
  <h3>What each result means</h3>
  <ul>
    <li><b>Stopped:</b> no output for the last 3 days. The inverter is off, faulty or offline. The data cannot tell these apart, so call the customer first.</li>
    <li><b>Dropped:</b> its typical day in the last 14 is well below its own normal: 20% or more when compared with nearby plants, 30% or more when compared with the whole fleet. Often a failed string, a fault or new shading.</li>
    <li><b>String down:</b> one string fell to half its usual share or less. Check its panels, cable, connector and fuse.</li>
    <li><b>Possible drop:</b> the same drop, but only over the last 7 days. It confirms or clears by itself.</li>
    <li><b>Intermittent:</b> no output on 2 or more of the last 7 days, normal on the others. Often an inverter that trips, or an unstable connection.</li>
  </ul>
  <h3>Nearby or whole fleet?</h3>
  <p>An area needs at least 6 plants to be used. Plants without a postcode, or with too few neighbours, are compared with the whole fleet, which is less exact, so their limit is higher. Each customer's page shows which was used.</p>
  <h3>How sure is it?</h3>
  <p>A flag is a reason to look, not proof. Some flags clear by themselves within a few weeks, because rain can still differ between nearby streets. It has not been tested against faults confirmed on site yet.</p>
  <p>Every inverter is checked on its own, and the plant shows its worst one.</p>
</template>
<template id="h-weather" data-title="Fleet output">
  <p>Each bar is one day: how much all inverters together made, compared with their normal. 100% is a normal day.</p>
  <p>It shows the general weather. The health check itself uses the plants nearest to each inverter where there are enough of them.</p>
</template>
<template id="h-scores" data-title="How the best day check works">
  <p>For each plant we take its <b>best day</b> in the last 30, the one with the most kWh. Using the best day means rainy days do not count against the plant.</p>
  <ol>
    <li><b>Sun peak hours</b> = best day's kWh &divide; system size in kWp.</li>
    <li><b>Score</b> = sun peak hours &divide; 3.3, our standard.</li>
    <li>A score <b>below 95%</b> is low, which means under 3.135 sun peak hours.</li>
  </ol>
  <p class="eg"><b>Example:</b> a 7.44 kWp system made 20 kWh on its best day. 20 &divide; 7.44 = 2.69 sun peak hours. 2.69 &divide; 3.3 = 81%, so it is low.</p>
  <p>A low score can mean the system never delivered, an inverter is missing from SAJ, or the size on the invoice is wrong. The size comes from the paid invoice: panel quantity &times; panel wattage.</p>
</template>
<template id="h-bands" data-title="How the best moment check works">
  <p>Inverters send a reading about every 5 minutes. We take the highest one in the last 30 days and divide it by the inverter's rated kW.</p>
  <p class="eg"><b>Example:</b> a 12 kW inverter's highest reading was 5.44 kW. 5.44 &divide; 12 = 45%.</p>
  <p>Slightly above 100% is normal. A low figure can mean a fault, shade or dirt, but often the inverter is simply larger than the panels need. Use the Health tab to decide who to visit.</p>
</template>
<template id="h-new" data-title="Plants without enough data">
  <p>With fewer than 7 days of data there is no fair result yet. Each plant joins the other checks by itself once it has 7 days.</p>
  <p>The health check also needs 30 days of history, because it compares an inverter with its own past.</p>
  <p>If a plant still shows &ldquo;No generation yet&rdquo; after a few days, its inverter may be switched off or not connected to SAJ.</p>
</template>
<template id="h-bars" data-title="How to read this list">
  <p>Each bar is one of the last 14 days, shown as % of the inverter's own normal with the weather removed. The dashed line marks 100%.</p>
  <p>Red bars are past the limit for that plant: under 80% when compared with nearby plants, under 70% when compared with the whole fleet. A missing bar is a day the fleet has no data for.</p>
  <p>For a plant with several inverters, the bars show the worst one.</p>
</template>

<template id="h-daily" data-title="Daily kWh against expected">
  <p>Each bar is what the plant made that day. The line is what we expect: its own normal day, adjusted for how nearby plants (or the whole fleet) did that day.</p>
  <p>Bars close to the line are healthy, even on a cloudy day. Bars that stay well under the line while the line stays up point to a problem at this plant.</p>
  <p>The line is missing if an inverter has under 30 days of history. Tap a bar to see its numbers.</p>
</template>
<template id="h-strings" data-title="String shares">
  <p>An inverter has several PV inputs, each fed by its own string of panels. Each row shows what share of the inverter's power came from that string, day by day.</p>
  <p>Clouds dim all strings together, so the shares stay steady in any weather. A row that falls to zero is a string that stopped.</p>
  <p>A row that was always at zero may be an input with nothing connected.</p>
</template>

<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const nf = n => (n ?? 0).toLocaleString('en');
const num = (v, d) => v == null ? '-' : Number(v).toFixed(d);
const pct = v => Math.round(v * 100) + '%';
const date = (s, o) => s ? new Date(String(s).slice(0, 10) + 'T00:00:00').toLocaleDateString('en-GB',
  o || {day:'numeric', month:'short'}) : '-';
const KEY = 'saj_bf_token';        // same storage key as the other pages
const store = (k, v) => { try { return v === undefined ? localStorage.getItem(k) || ''
  : localStorage.setItem(k, v); } catch (e) { return ''; } };
let data = null, group = 'all', tab = 'health', picked = null, shown = 0;
const STEP = 60;

// Wording for each result: [name, one line under it, colour]. A result the server
// adds later still shows, with the server's own label.
const TEXT = {
  health: {
    STOPPED: ['Stopped', 'No output for 3 days or more', 'stopped'],
    DROPPED: ['Dropped', 'Well below its own normal', 'dropped'],
    STRING_DOWN: ['String down', 'One string lost its share of power', 'string'],
    POSSIBLE_DROP: ['Possible drop', 'Low this week, not confirmed yet', 'possible'],
    INTERMITTENT: ['Intermittent', 'No output on some days this week', 'gaps'],
    HEALTHY: ['Healthy', 'Within its own normal range', 'good'],
    NO_HISTORY: ['Not judged yet', 'Fewer than 30 days of history'],
    NO_DATA: ['No generation', 'Nothing in the last 104 days']},
  scores: {
    LOW: ['Low', 'Best day below 95% of standard', 'dropped'],
    OK: ['Good', 'Best day at 95% of standard or more', 'good'],
    PROBLEM: ['No output', 'Nothing for 3 days. See Health'],
    NO_SYSTEM_SIZE: ['Size not known', 'No paid invoice with panel details'],
    NOT_LINKED: ['Not linked', 'No customer linked, so no size'],
    NOT_ENOUGH_DATA: ['Too early', '14 days of data or fewer']},
  bands: {
    full: ['Full rating', '100% or more', 'good'], 90: ['90 to 99%', '', 'good'],
    80: ['80 to 89%', '', 'possible'], 70: ['70 to 79%', '', 'dropped'],
    below_70: ['Below 70%', '', 'stopped'],
    not_recorded: ['Rating not recorded', 'Inverter size missing in our data'],
    no_readings: ['No readings', 'Nothing in the last 30 days']},
  new: {none: ['No generation yet', 'No day with output so far'],
        some: ['1 to 6 days', 'Data has started coming in']}};
const ALERT = ['STOPPED', 'DROPPED', 'STRING_DOWN', 'POSSIBLE_DROP', 'INTERMITTENT'];
const ORDER = {health: Object.keys(TEXT.health), scores: Object.keys(TEXT.scores),
               bands: ['full', '90', '80', '70', 'below_70', 'not_recorded', 'no_readings']};
const TABS = [['health', 'Health'], ['scores', 'Best day'], ['bands', 'Best moment'], ['new', 'New']];
const FIELD = {health: 'health_status', scores: 'status', bands: 'band', new: 'new'};

const groups = () => (data.groups || []).filter(g => group === 'all' || g.key === group);
const count = (kind, key) => kind === 'new' ? ((data.new_plants || {}).new || {})[key] || 0
  : groups().reduce((n, g) => n + ((g[kind] || {})[key] || 0), 0);
const words = (kind, key) => TEXT[kind][key] ||
  [((data[kind] || []).find(x => x.key === key) || {}).label || key, ''];
const known = kind => ORDER[kind].concat((data[kind] || []).map(x => x.key)
  .filter(k => !ORDER[kind].includes(k)));

function rows(id, kind, keys, meter){
  const all = Math.max(groups().reduce((n, g) => n + (g.plants || 0), 0), 1);
  $(id).innerHTML = keys.map(k => {
    const [name, line, colour] = words(kind, k), n = count(kind, k);
    return '<li><button data-kind="' + kind + '" data-key="' + esc(k) + '"' + (n ? '' : ' disabled') +
      (colour ? ' style="--c:var(--' + colour + ')"' : '') + '><span class="n">' + nf(n) +
      '</span><span><span class="t">' + esc(name) + '</span>' +
      (line ? '<span class="d">' + esc(line) + '</span>' : '') +
      (meter ? '<span class="meter"><i style="width:' + n / all * 100 + '%"></i></span>' : '') +
      '</span></button></li>';
  }).join('');
}

function render(){
  $('day').textContent = date(data.period_end, {day:'numeric', month:'long', year:'numeric'});
  $('period').textContent = date(data.period_start) + ' to ' + date(data.period_end) +
    ', 30 days. Today is not included.';
  const alerts = ALERT.reduce((n, k) => n + count('health', k), 0);
  const badge = {health: alerts, scores: count('scores', 'LOW'), bands: count('bands', 'below_70'),
                 new: data.under_7_days};
  $('tabs').innerHTML = TABS.map(([k, name]) => '<button role="tab" id="t-' + k + '" data-tab="' + k +
    '" aria-controls="tab-' + k + '" aria-selected="' + (k === tab) + '"><b>' + nf(badge[k]) + '</b>' +
    name + '</button>').join('');
  const gs = data.groups || [], every = gs.reduce((n, g) => n + (g.plants || 0), 0);
  $('groups').innerHTML = [{key:'all', name:'All plants', plants:every}].concat(gs.map(g =>
    ({key:g.key, plants:g.plants, name:{'30_plus':'30+ days', '7_to_29':'7 to 29 days'}[g.key] || g.label})))
    .map(g => '<button data-group="' + esc(g.key) + '" aria-pressed="' + (g.key === group) + '"><b>' +
      nf(g.plants) + '</b>' + esc(g.name) + '</button>').join('');
  $('groups').hidden = tab === 'new';
  $('need').textContent = alerts ? nf(alerts) + (alerts === 1 ? ' plant needs' : ' plants need') +
    ' attention' : 'No plants need attention';
  $('strip').hidden = !alerts;
  $('strip').innerHTML = ALERT.filter(k => count('health', k)).map(k => '<i style="--c:var(--' +
    TEXT.health[k][2] + ');flex:' + count('health', k) + '"></i>').join('');
  rows('r-health', 'health', known('health').filter(k => ALERT.includes(k) || !TEXT.health[k]));
  rows('r-quiet', 'health', ['HEALTHY', 'NO_HISTORY', 'NO_DATA']);
  rows('r-scores', 'scores', known('scores'), true);
  rows('r-bands', 'bands', known('bands'), true);
  rows('r-new', 'new', ['none', 'some']);
  $('wx').innerHTML = (data.weather || []).map(w => {
    const v = Math.round((w.weather || 0) * 100);
    return '<div' + (v < 70 ? ' class="low"' : '') + '><b>' + v + '</b><i style="height:' +
      Math.max(Math.min(v, 130) * .55, 2) + 'px"></i>' + Number(String(w.day).slice(8)) + '</div>';
  }).join('');
  TABS.forEach(([k]) => { $('tab-' + k).hidden = k !== tab; });
  $('view').hidden = false;
}

// ---- plant list ----
const bars = (t, limit) => {
  if (!t) return '';
  const y = v => 44 - Math.min(v, 130) / 130 * 44;
  return '<svg viewBox="0 0 280 44" preserveAspectRatio="none" role="img" aria-label="Last 14 days, % of normal: ' +
    esc(t) + '">' + String(t).split(',').map((v, i) => v === '' ? '' : '<rect x="' + i * 20 + '" width="17" y="' +
    Math.min(y(+v), 42) + '" height="' + Math.max(44 - y(+v), 2) + '" style="fill:var(--' +
    (+v < 100 - (limit || 30) ? 'stopped' : 'gaps') + ')"/>').join('') +
    '<line x1="0" x2="280" y1="' + y(100) + '" y2="' + y(100) +
    '" style="stroke:var(--ink)" stroke-dasharray="3 4" vector-effect="non-scaling-stroke"/></svg>';
};
const cap = s => '<p class="cap">' + esc(s) + '</p>';
const ITEM = {      // -> [figure, sentence, extra]
  health: p => [p.health_change_pct == null || p.health_status === 'STOPPED' ? '' :
      (p.health_change_pct > 0 ? '+' : '') + num(p.health_change_pct, 0) + '%',
    esc(p.health_note || 'No details saved yet.'),
    bars(p.health_trend, p.health_limit_pct) + cap('Last output ' + date(p.last_generation_day))],
  scores: p => [p.score == null ? '' : pct(p.score), p.best_day ? 'Best day ' + esc(date(p.best_day)) + ': ' +
      num(p.best_day_kwh, 1) + ' kWh' + (p.kwp ? ' from ' + num(p.kwp, 2) + ' kWp, which is ' +
      num(p.best_sunpeak, 2) + ' sun peak hours.' : '.') : 'No output in the last 30 days.',
    p.note ? cap(p.note.charAt(0).toUpperCase() + p.note.slice(1)) : ''],
  bands: p => [p.inverter_pct == null ? '' : num(p.inverter_pct, 0) + '%', p.best_moment_kw
      ? 'Best ' + num(p.best_moment_kw, 2) + ' kW' + (p.inverter_kw ? ' on a ' + Number(p.inverter_kw) +
        ' kW inverter' : '') + ', ' + esc(date(p.best_moment_myt)) + ' at ' +
        esc(String(p.best_moment_myt || '').slice(11)) + '.'
      : 'No readings in the last 30 days.', p.kwp ? cap('System size ' + num(p.kwp, 2) + ' kWp') : ''],
  new: p => ['', p.days_with_data ? nf(p.days_with_data) + (p.days_with_data === 1 ? ' day' : ' days') +
      ' of data. Last output ' + esc(date(p.last_generation_day)) + '.' : 'No output recorded yet.',
    p.inverter_kw ? cap(Number(p.inverter_kw) + ' kW inverter') : '']};
const SORT = {health: p => p.health_change_pct ?? 0, scores: p => p.score ?? 99,
              bands: p => p.inverter_pct ?? 999, new: p => -(p.days_with_data || 0)};
const named = p => String(p.customer_name || p.plant_name || p.plant_uid || '').trim();

// Any words in any order; punctuation ignored. Names that start with it come first.
const plain = s => String(s || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
const hit = (p, words) => { const t = plain((p.customer_name || '') + ' ' + (p.plant_name || '')); return words.every(w => t.includes(w)); };
function search(q){
  const words = q.split(' ').filter(Boolean);
  if (!words.length) return [];
  const first = p => plain(named(p)).startsWith(q) ? 0 : 1;
  return (data.plants || []).filter(p => hit(p, words))
    .sort((a, b) => first(a) - first(b) || named(a).localeCompare(named(b)));
}
const status = p => p.group === 'under_7' ? ['Too new to judge', ''] : words('health', p.health_status);
const colour = c => c ? ' style="--c:var(--' + c + ')"' : '';

function matches(){
  const {kind, key} = picked, q = plain($('search').value);
  if (kind === 'find') return search(q);
  return (data.plants || []).filter(p => String(p[FIELD[kind]]) === key &&
      (kind === 'new' ? p.group === 'under_7'
        : p.group !== 'under_7' && (group === 'all' || p.group === group)) &&
      (!q || hit(p, q.split(' '))))
    .sort((a, b) => kind === 'health' && key === 'STOPPED'    // newest stop first
      ? String(b.last_generation_day || '').localeCompare(String(a.last_generation_day || ''))
      : SORT[kind](a) - SORT[kind](b));
}
function fill(more){
  const locked = !!data.names_locked, {kind, key} = picked;
  const finding = kind === 'find';
  $('listtitle').textContent = finding ? 'Find a customer' : words(kind, key)[0] + ': ' + nf(count(kind, key));
  $('login').hidden = !locked; $('found').hidden = locked;
  $('listhelp').hidden = finding;
  $('listhelp').dataset.help = kind === 'health' ? 'bars' : kind;
  if (locked) return;
  const found = matches(), tint = finding ? '' : words(kind, key)[2];
  shown = more ? shown + STEP : STEP;
  const title = p => '<h3><button data-uid="' + esc(p.plant_uid) + '">' + esc(named(p)) + '</button></h3>';
  if (finding){
    $('plants').innerHTML = found.slice(0, shown).map(p => {
      const s = status(p), alias = p.customer_name && p.plant_name && plain(p.customer_name) !== plain(p.plant_name);
      return '<li>' + title(p) + '<p><span class="tag"' + colour(s[2]) + '>' + esc(s[0]) + '</span>' +
        (p.kwp ? ', ' + num(p.kwp, 2) + ' kWp' : '') + '</p>' + (alias ? cap('Plant: ' + p.plant_name) : '') +
        (p.customer_name ? '' : cap('Not linked to a customer')) + '</li>';
    }).join('') || '<li class="dim">' + (plain($('search').value) ? 'No customer or plant matches that name. Try fewer letters.'
      : 'Type part of a customer or plant name.') + '</li>';
    $('more').hidden = found.length <= shown;
    return;
  }
  $('plants').innerHTML = found.slice(0, shown).map(p => {
    const [figure, line, extra] = ITEM[kind](p);
    return '<li><div class="top">' + title(p) + (figure ? '<b' + (tint ?
      ' style="color:var(--' + tint + ')"' : '') + '>' + figure + '</b>' : '') + '</div><p>' + line +
      '</p>' + extra + (p.customer_name ? '' : cap('Not linked to a customer')) + '</li>';
  }).join('') || '<li>No customer matches that search.</li>';
  $('more').hidden = found.length <= shown;
}

// ---- one customer's data ----
let detail = null;
const label = (key, value, small) => '<div><dt>' + key + '</dt><dd>' + value +
  (small ? '<small>' + small + '</small>' : '') + '</dd></div>';
const q = (key, text) => '<button class="q" data-help="' + key + '" aria-label="' + text + '"></button>';

function openPlant(uid){
  const p = (data.plants || []).find(x => x.plant_uid === uid);
  if (!p) return;
  const s = status(p), change = p.health_change_pct;
  $('planttitle').textContent = named(p);
  $('plantbody').innerHTML =
    '<p class="verdict"' + colour(s[2]) + '>' + esc(s[0]) + (change != null && p.health_status !== 'STOPPED' &&
      p.group !== 'under_7' ? ' (' + (change > 0 ? '+' : '') + num(change, 0) + '%)' : '') + '</p>' +
    '<p>' + esc(p.group === 'under_7' ? 'It has ' + nf(p.days_with_data) + ' days of data. Results start at 7 days.'
      : p.health_note || 'No details saved yet.') + '</p>' +
    (p.health_compared_with ? cap('Compared with ' + p.health_compared_with + '. Limit: ' + p.health_limit_pct + '%') : '') +
    (p.customer_name ? '' : cap('Not linked to a customer')) +
    (p.customer_name && plain(p.plant_name) !== plain(p.customer_name) ? cap('Plant: ' + p.plant_name) : '') +
    '<div class="head"><h3>Daily kWh, last 30 days</h3><span class="rest">' + q('daily', 'Explain daily kWh') + '</span></div>' +
    '<div id="days"><p class="dim">Loading&hellip;</p></div>' +
    '<dl class="facts">' +
      label('System size', p.kwp ? num(p.kwp, 2) + ' kWp' : 'Not known', p.kwp && p.panel_qty
        ? nf(p.panel_qty) + ' panels of ' + nf(p.panel_watt) + ' W' : esc(p.status === 'NOT_LINKED' ? 'no customer linked' : '')) +
      label('Inverter', p.inverter_kw ? Number(p.inverter_kw) + ' kW' : 'Not recorded',
        p.inverters ? nf(p.inverters) + (p.inverters === 1 ? ' unit' : ' units') : '') +
      label('Best day', p.best_day ? num(p.best_day_kwh, 1) + ' kWh' : '-', p.best_day ? esc(date(p.best_day)) +
        (p.score == null ? '' : ', ' + pct(p.score) + ' of standard') : '') +
      label('Best moment', p.best_moment_kw ? num(p.best_moment_kw, 2) + ' kW' : '-', p.best_moment_kw
        ? esc(date(p.best_moment_myt)) + (p.best_moment_kw && p.inverter_kw ? ', ' +
          num(p.best_moment_kw / p.inverter_kw * 100, 0) + '% of rating' : '') : '') +
      label('Last output', esc(date(p.last_generation_day)), '') +
      label('Days of data', nf(p.days_with_data), '') + '</dl><div id="units"></div>';
  show($('plant'));
  loadPlant(uid);
}

async function loadPlant(uid){
  detail = null;
  try{
    const r = await fetch('/monitor/plant/' + encodeURIComponent(uid), {headers: {'X-Trigger-Token': store(KEY)}});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    detail = j; drawDays(); drawUnits();
  }catch(e){
    if ($('days')) $('days').innerHTML = '<p class="bad">The daily data could not be loaded. Close and open it again. (' + esc(e.message) + ')</p>';
  }
}

function drawDays(on){
  const d = detail.daily || [], have = d.filter(x => x.kwh != null);
  if (!have.length){ $('days').innerHTML = '<p class="dim">No daily data in these 30 days.</p>'; return; }
  const sum = have.reduce((n, x) => n + x.kwh, 0), top = Math.max(1, ...d.map(x => Math.max(x.kwh || 0, x.expected || 0)));
  const both = d.filter(x => x.kwh != null && x.expected), exp = both.reduce((n, x) => n + x.expected, 0),
        got = both.reduce((n, x) => n + x.kwh, 0), W = 600, H = 170, w = W / d.length, y = v => H - v / top * (H - 6);
  let line = '', pen = false;
  d.forEach((x, i) => { if (!x.expected){ pen = false; return; } line += (pen ? 'L' : 'M') + (i + .5) * w + ' ' + y(x.expected); pen = true; });
  $('days').innerHTML = '<p>' + nf(Math.round(sum)) + ' kWh in total, ' + num(sum / have.length, 1) + ' a day' +
      (exp ? '. That is ' + pct(got / exp) + ' of expected' : '') + '.</p>' +
    '<svg id="chart" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" role="img" aria-label="Daily kWh for 30 days: ' +
      esc(d.map(x => date(x.day) + ' ' + (x.kwh == null ? 'no data' : x.kwh)).join(', ')) + '">' +
    d.map((x, i) => x.kwh == null ? '' : '<rect x="' + (i * w + 2) + '" width="' + (w - 4) + '" y="' + Math.min(y(x.kwh), H - 1.5) +
      '" height="' + Math.max(H - y(x.kwh), 1.5) + '" style="fill:var(--' + (x.expected && x.kwh < x.expected * .7 ? 'stopped' : 'gaps') +
      ')' + (on != null && on !== i ? ';opacity:.45' : '') + '"/>').join('') +
    '<path d="' + line + '" fill="none" style="stroke:var(--ink)" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>' +
    '<div class="axis"><span>' + esc(date(d[0].day)) + '</span><span>' + esc(date(d[Math.floor(d.length / 2)].day)) + '</span><span>' +
      esc(date(d[d.length - 1].day)) + '</span></div><p id="picked" aria-live="polite">' + (on == null ? '<span class="cap">' +
      (exp ? 'Line: expected. Red: under 70% of expected. ' : '') + 'Tap a bar for its numbers.</span>' :
      esc(date(d[on].day)) + ': ' + (d[on].kwh == null ? 'no data' : num(d[on].kwh, 1) + ' kWh') +
      (d[on].expected ? ', expected ' + num(d[on].expected, 1) : '')) + '</p>';
  $('chart').addEventListener('click', e => {
    const b = $('chart').getBoundingClientRect();
    drawDays(Math.max(0, Math.min(d.length - 1, Math.floor((e.clientX - b.left) / b.width * d.length))));
  });
}

function drawUnits(){
  const units = detail.inverters || [];
  const share = s => {
    const v = s.share_pct, last = v.filter(x => x != null).pop();
    return '<div class="str"><span>' + esc(s.name) + '</span><svg viewBox="0 0 ' + v.length * 10 + ' 26" preserveAspectRatio="none" role="img" aria-label="' +
      esc(s.name) + ' share by day: ' + v.map(x => x == null ? 'none' : x + '%').join(', ') + '">' + v.map((x, i) => x == null ? '' :
      '<rect x="' + i * 10 + '" width="8" y="' + (26 - Math.max(x / 100 * 26, 1)) + '" height="' + Math.max(x / 100 * 26, 1) +
      '" style="fill:var(--string)"/>').join('') + '</svg><b>' + (last == null ? '-' : last + '%') + '</b></div>';
  };
  $('units').innerHTML = (units.length ? '<h3>' + (units.length === 1 ? 'Inverter' : 'Inverters') + '</h3>' : '') + units.map(u => {
    const s = u.status ? words('health', u.status) : ['Not checked yet', ''];
    return '<div class="inv"><div class="top"><b style="font-size:16px;overflow-wrap:anywhere;flex:1">' + esc(u.device_sn) + '</b><span class="tag"' +
      colour(s[2]) + '>' + esc(s[0]) + '</span></div>' + cap([u.model, u.rated_kw ? Number(u.rated_kw) + ' kW' : '',
      u.normal_kwh ? 'normal day ' + num(u.normal_kwh, 1) + ' kWh' : ''].filter(Boolean).join(', ') || 'No model recorded') +
      (units.length > 1 && u.note && u.status !== 'HEALTHY' ? '<p>' + esc(u.note) + '</p>' : '') +
      (units.length > 1 ? bars(u.trend, u.limit_pct) : '') +
      ((u.strings || []).length > 1 ? '<div class="head" style="margin-top:10px"><span class="cap">Share of power by string, 30 days</span>' +
        q('strings', 'Explain string shares') + '</div>' + u.strings.map(share).join('') : '') + '</div>';
  }).join('') + ((detail.missing || []).length ? '<p class="bad">Could not be read just now: ' + esc(detail.missing.join(', ')) + '.</p>' : '');
}

// ---- dialogs: the phone's Back button closes the top one ----
const open = [];
function show(d){
  d.showModal(); d.scrollTop = 0; open.push(d);
  history.pushState({depth: open.length}, '');
}
addEventListener('popstate', () => { const d = open.pop(); if (d) d.close(); });
['list', 'plant', 'help'].forEach(id => {
  $(id).addEventListener('cancel', e => { e.preventDefault(); history.back(); });
  $(id).addEventListener('click', e => {
    if (e.target === $(id) || e.target.closest('[data-close]')) history.back();
  });
});

document.addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.help){
    const t = $('h-' + b.dataset.help);
    $('helptitle').textContent = t.dataset.title;
    $('helpbody').replaceChildren(t.content.cloneNode(true));
    show($('help'));
  } else if (b.id === 'find'){
    if (!data) return;
    picked = {kind: 'find', key: ''};
    $('search').value = ''; $('tokmsg').textContent = ''; fill(); show($('list'));
    $(data.names_locked ? 'token' : 'search').focus();
  } else if (b.dataset.uid){
    openPlant(b.dataset.uid);
  } else if (b.dataset.tab){
    tab = b.dataset.tab; render(); $('t-' + tab).focus({preventScroll: true});
    const top = document.querySelector('header').offsetHeight;
    if (scrollY > top) scrollTo(0, top);
  } else if (b.dataset.group){
    group = b.dataset.group; render();
    document.querySelector('[data-group="' + group + '"]').focus({preventScroll: true});
  } else if (b.dataset.key){
    picked = {kind: b.dataset.kind, key: b.dataset.key};
    $('search').value = ''; $('tokmsg').textContent = ''; fill(); show($('list'));
  }
});
$('tabs').addEventListener('keydown', e => {
  const step = {ArrowRight: 1, ArrowLeft: -1}[e.key];
  if (!step) return;
  const i = TABS.findIndex(t => t[0] === tab);
  $('t-' + TABS[(i + step + TABS.length) % TABS.length][0]).click();
});
$('search').addEventListener('input', () => fill());
$('more').addEventListener('click', () => fill(true));
$('login').addEventListener('submit', async e => {
  e.preventDefault();
  store(KEY, $('token').value.trim()); $('tokmsg').textContent = '';
  await load();
  if (data) fill();
  if (data && !data.names_locked && picked.kind === 'find') $('search').focus();
  if (data && data.names_locked) $('tokmsg').textContent = 'That token is not correct. Check it and try again.';
});

async function load(){
  $('msg').hidden = true;
  try{
    const r = await fetch('/monitor/report', {headers: {'X-Trigger-Token': store(KEY)}});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    data = j; render();
  }catch(e){
    if (!data) $('day').textContent = 'Not available';
    $('msg').textContent = 'The report could not be loaded. Refresh the page to try again. (' + e.message + ')';
    $('msg').hidden = false;
  }
}
$('token').value = store(KEY);
load();
</script>
</body>
</html>"""
