(() => {
  'use strict';

  /* One script for every league page: the page's <html> says which league it shows
     (data-league) and which ESPN feed carries it (data-espn). */
  const DOC = document.documentElement;
  const LEAGUE = DOC.dataset.league || 'mls';
  const EPL = LEAGUE === 'epl';
  const LNAME = EPL ? 'Premier League' : 'MLS';
  const ESPN = `https://site.api.espn.com/apis/site/v2/sports/soccer/${DOC.dataset.espn || 'usa.1'}/`;
  const DATA = DOC.dataset.data || 'data/';            // where this league's forecast files are
  const view = document.getElementById('view');
  const tip = document.getElementById('tip');
  let D = null;                 // forecast.json
  const live = {};              // event id -> live state from the scoreboard feed
  const extra = {};             // event id -> lineups, stats and event feed from the match feed
  let roundTab = null;
  let sort = { key: 'power', desc: false };
  let H = null, hLoading = false, hStale = false;      // history.json, loaded when the tab opens
  const hist = { src: null, team: 'all', month: null };
  let timers = [];
  let lastRender = '';

  /* ------------------------------------------------------------ helpers */
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
  const pct = x => (x == null ? '' : x > 0 && x < 0.005 ? '<1' : x < 1 && x >= 0.995 ? '>99' : String(Math.round(x * 100)));
  /* One side of a two-way split (who advances): whole numbers, unless both sides would read the
     same. Then one decimal, so a 50.3–49.7 lean does not read as a dead heat. */
  const pct2 = (x, other) => (x != null && other != null && pct(x) === pct(other) && Math.abs(x - other) >= 0.0005
    ? (x * 100).toFixed(1) : pct(x));
  const T = abbr => D.teams[abbr] || { abbr, short: abbr, name: abbr };
  const fDay = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
  const fDow = new Intl.DateTimeFormat(undefined, { weekday: 'short' });
  const fTime = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
  const fClock = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
  const fMonthDay = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
  const kick = iso => `${fDow.format(new Date(iso))} ${fTime.format(new Date(iso))}`;
  const kickShort = iso => `${fDow.format(new Date(iso))} ${fClock.format(new Date(iso))}`;
  const FMT = () => D.format || { rounds: [], final: { key: 'Final', name: 'MLS Cup', plural: 'MLS Cup' } };
  const RD = key => { const f = FMT(); return key === f.final.key ? f.final : f.rounds.find(r => r.key === key) || null; };
  /* What a knockout chance is a chance of: going through, or in the final, the Cup itself. */
  const isFinal = v => v.round === FMT().final.key;
  const advTo = v => (isFinal(v) ? `to win ${FMT().final.name}` : 'to advance');
  const isKO = v => (v.knockout != null ? !!v.knockout : v.round !== 'RS');
  const PHASE = () => (D.season && D.season.phase) || 'playoffs';
  const knockoutPhase = () => ['playoffs', 'complete'].includes(PHASE());
  const roundTag = v => {
    if (!isKO(v)) return EPL ? LNAME : 'Regular season';
    const r = RD(v.round);
    if (!r) return 'Playoffs';
    if (v.round === FMT().final.key) return r.name;
    return `${v.conference || ''} ${r.name.replace(/^Conference\s+/i, '')}`.trim();
  };
  const shortDate = ymd => fMonthDay.format(new Date(ymd + 'T12:00:00'));
  /* Dates in Eastern time, which the schedule's match days use. */
  const etParts = (ms = Date.now()) => Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23' })
    .formatToParts(new Date(ms)).map(x => [x.type, x.value]));
  const ymdET = (days = 0) => { const q = etParts(Date.now() + days * 864e5); return `${q.year}-${q.month}-${q.day}`; };
  /* The slate: a day with a match in play; last night's until 4 a.m.; today's; else the next day
     with matches; else the last day that had some. */
  const slateDay = ms => {
    const days = [...new Set(ms.map(v => v.day))].sort();
    const today = ymdET(0), yday = ymdET(-1);
    const live = ms.find(isLive);
    if (live) return live.day;
    if (Number(etParts().hour) < 4 && days.includes(yday)) return yday;
    if (days.includes(today)) return today;
    return days.find(d => d > today) || days[days.length - 1] || null;
  };
  const surname = p => String(p.short || p.name || '').replace(/^[A-ZÀ-Þ]\.\s+/, '');

  const ICON = {
    arrow: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 11.5l7-7M6 4.5h5.5V10" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    back: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9.5 3.5L5 8l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    lock: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="3.5" y="7" width="9" height="6.5" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.75"/><path d="M5.6 7V5.3a2.4 2.4 0 014.8 0V7" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/></svg>',
    goal: '<svg viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="6.5" fill="none" stroke="currentColor" stroke-width="1.75"/><circle cx="9" cy="9" r="2.2" fill="currentColor"/></svg>',
    card: '<svg viewBox="0 0 18 18" aria-hidden="true"><rect x="5.25" y="2.75" width="7.5" height="12.5" rx="1.5" fill="currentColor"/></svg>',
    swap: '<svg viewBox="0 0 18 18" aria-hidden="true"><path d="M4 6.25h9.5M11 3.5l2.75 2.75L11 9M14 11.75H4.5M7 9l-2.75 2.75L7 14.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    time: '<svg viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="6.5" fill="none" stroke="currentColor" stroke-width="1.75"/><path d="M9 5.5V9l2.4 1.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    cup: '<svg viewBox="0 0 44 44" aria-hidden="true"><path d="M14 7h16v9a8 8 0 01-16 0V7zM14 10H8.5v2.5A5.5 5.5 0 0014 18M30 10h5.5v2.5A5.5 5.5 0 0130 18M22 24v7M15.5 36.5h13M17.5 31h9v5.5h-9z" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };

  /* Crests sit on the dark ground, so they use the club's version for dark backgrounds where
     ESPN has one (a navy crest comes in white). A crest that is still dark there (the data marks
     it) gets the usual version on a small cream disc, as do the cream patches and discs. */
  const crest = (abbr, size, onLight) => {
    const t = T(abbr);
    const st = size ? ` style="--s:${size}px"` : '';
    const disc = !onLight && t.crest_disc && t.logo;
    const src = onLight || disc ? t.logo : (t.logo_dark || t.logo);
    const alt = onLight || disc || !t.logo_dark || t.logo === t.logo_dark ? '' : t.logo;
    if (!src && String(abbr || '').length > 4) return `<span class="crest crest--none"${st}></span>`;   // a club no longer in the league
    return src
      ? `<img class="crest${disc ? ' crest--disc' : ''}" src="${esc(src)}"${alt ? ` data-alt="${esc(alt)}"` : ''} alt="" width="96" height="96" loading="lazy" decoding="async" data-abbr="${esc(abbr)}"${st}>`
      : `<span class="crest crest--fallback"${st}>${esc(abbr)}</span>`;
  };
  document.addEventListener('error', e => {
    const el = e.target;
    if (el && el.matches && el.matches('img.crest')) {
      if (el.dataset.alt) { const a = el.dataset.alt; delete el.dataset.alt; el.src = a; return; }   // no dark version: the usual one
      const s = document.createElement('span');
      s.className = 'crest crest--fallback';
      s.setAttribute('style', el.getAttribute('style') || '');
      s.textContent = el.dataset.abbr || '';
      el.replaceWith(s);
    }
  }, true);

  /* ------------------------------------------------------------- colour */
  const rgb = hex => { const h = String(hex || '888888').replace('#', ''); return [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16) / 255); };
  const lin = c => (c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
  const lum = hex => { const [r, g, b] = rgb(hex).map(lin); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const contrast = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const oklab = hex => {
    const [r, g, b] = rgb(hex).map(lin);
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
  };
  const dE = (a, b) => { const x = oklab(a), y = oklab(b); return 100 * Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]); };
  const INK_DARK = '#151417', GROUND = '#1e1c21';
  const onColor = hex => (contrast(hex, '#ffffff') >= contrast(hex, INK_DARK) ? '#ffffff' : INK_DARK);
  const mix = (hex, to, k) => '#' + rgb(hex).map((c, i) => Math.round((c + (rgb(to)[i] - c) * k) * 255).toString(16).padStart(2, '0')).join('');
  /* Nudge a mid-tone field just far enough that small text on it stays readable. */
  const legible = hex => {
    let c = hex;
    for (let i = 0; i < 10 && contrast(c, onColor(c)) < 4.6; i++) c = mix(c, onColor(c) === '#ffffff' ? '#000000' : '#ffffff', 0.06);
    return c;
  };
  const hexes = t => [t.color, t.alt].filter(Boolean).map(c => '#' + c.replace('#', '').toLowerCase());
  /* Two clubs, two colours. Each keeps its main colour unless the pair would sit too close
     together; then the away side, or failing that the home side, takes its second colour. */
  const gap = (x, y) => { const p = oklab(x), q = oklab(y); return 100 * Math.hypot((p[0] - q[0]) * 0.6, p[1] - q[1], p[2] - q[2]); };   // hue counts for more than lightness
  function pickPair(H, A) {
    const far = (x, y) => x && y && gap(x, y) >= 26;
    let hc = H[0] || '#24506b', ac = A[0] || '#b8401c';
    if (!far(hc, ac)) {
      if (far(H[0], A[1])) ac = A[1];
      else if (far(H[1], A[0])) hc = H[1];
      else if (far(H[1], A[1])) { hc = H[1]; ac = A[1]; }
      else {
        let best = -1;
        H.forEach(x => A.forEach(y => { const d = gap(x, y); if (d > best) { best = d; hc = x; ac = y; } }));
      }
    }
    return { hc, ac };
  }
  /* Match plate: a near-white first colour makes a weak field, so those clubs lead with their second. */
  function fieldPair(h, a) {
    const pref = t => { const c = hexes(t); return c.length > 1 && lum(c[0]) > 0.8 ? [c[1], c[0]] : c; };
    const p = pickPair(pref(h), pref(a));
    const hc = legible(p.hc), ac = legible(p.ac);
    return { hc, ac, th: onColor(hc), ta: onColor(ac) };
  }
  /* Shirt badges on the pitch: true colours, with a pale ring when a dark shirt needs an edge. */
  function shirtPair(h, a) {
    const p = pickPair(hexes(h), hexes(a));
    const ring = c => (contrast(c, '#16261d') < 2.6 ? 'rgba(243,239,231,.75)' : 'transparent');
    return { hc: p.hc, ac: p.ac, hr: ring(p.hc), ar: ring(p.ac) };
  }
  /* Yarn for the odds bands: each club's colours, lifted just enough to read on the dark ground. */
  const lift = c => { let x = c; for (let i = 0; i < 14 && contrast(x, GROUND) < 1.8; i++) x = mix(x, '#ffffff', 0.1); return x; };
  const yarn = t => hexes(t).map(x => (contrast(x, GROUND) >= 1.8 ? x : lift(x)));   // keeps the club's own order
  function scarfPair(h, a) {
    const p = pickPair(yarn(h), yarn(a));
    return { hc: p.hc, ac: p.ac, th: onColor(p.hc), ta: onColor(p.ac) };
  }
  /* CSS variables that colour every band inside an element in its two clubs' colours. */
  const tv = (home, away) => { const p = scarfPair(T(home), T(away)); return `--h:${p.hc};--a:${p.ac};--th:${p.th};--ta:${p.ta}`; };
  const teamYarn = abbr => yarn(T(abbr))[0] || '#c2932c';

  /* --------------------------------------------------------- match state */
  function phase(v) {
    const s = v.statusName || '';
    if (v.state === 'pre') return 'pre';
    if (v.state === 'post') return 'post';
    if (/SHOOTOUT|PENALT/.test(s)) return 'pens';
    if (/HALFTIME/.test(s) && !/ET|EXTRA/.test(s)) return 'ht';
    if (v.period >= 3 || /EXTRA|OVERTIME|_ET/.test(s)) return 'et';
    if (/END_OF_REG|END_REG/.test(s)) return 'break';
    return v.period >= 2 ? 'h2' : 'h1';
  }
  function statusLabel(v) {
    const ph = phase(v);
    if (/POSTPONED|CANCEL|ABANDON/.test(v.statusName || '')) return 'Postponed';
    if (ph === 'pre') return kick(v.date);
    if (ph === 'post') return 'Final' + (v.pens[0] != null && v.pens[1] != null ? ' · penalties' : /AET|EXTRA/.test(v.statusName || '') ? ' · extra time' : '');
    if (ph === 'ht') return 'Half-time';
    if (ph === 'pens') return 'Penalty shootout';
    if (ph === 'break') return 'End of regulation';
    return (ph === 'et' ? 'Extra time · ' : 'Live · ') + (v.clock || '');
  }
  const isLive = v => v.state === 'in';

  function vm(m) {
    const L = live[m.id] || {};
    const v = Object.assign({}, m, {
      state: L.state || m.state, statusName: L.statusName || m.status, clock: L.clock || null,
      period: L.period || 0, score: L.score || m.score || [null, null], pens: L.pens || m.pens || [null, null],
      details: L.details || m.details || [], winner: L.winner !== undefined ? L.winner : m.winner,
      preview: !!L.preview,
    });
    v.h = T(m.home); v.a = T(m.away); v.fc = m.forecast;
    return v;
  }
  const matches = () => D.matches.map(vm);

  /* -------------------------------------------------------------- pieces */
  /* The featured game: the best pair of clubs by power rank, weighted by how close the odds are. */
  const powerShare = abbr => {
    const n = Object.values(D.teams).filter(t => t.power).length, t = D.teams[abbr];
    return t && t.power && n > 1 ? 1 - (t.power - 1) / (n - 1) : 0.5;
  };
  function featureScore(v) {
    const f = v.fc || {}, ko = isKO(v);
    const ph = ko ? f.home_advance : f.home_win, pa = ko ? f.away_advance : f.away_win;
    const close = ph != null && pa != null ? 1 - Math.abs(ph - pa) : 0.5;
    return (powerShare(v.home) + powerShare(v.away)) / 2 * close;
  }
  const featuredOf = list => list.slice().sort((a, b) => featureScore(b) - featureScore(a) || new Date(a.date) - new Date(b.date))[0];
  function slateHead(day, slate) {
    const today = ymdET(0);
    const title = !day ? 'Matches' : day === today ? 'Today’s slate' : day === ymdET(1) ? 'Tomorrow’s slate' : day === ymdET(-1) ? 'Yesterday’s slate' : day < today ? 'Latest results' : 'Next slate';
    const rounds = [...new Set(slate.filter(isKO).map(v => { const r = RD(v.round); return r ? r.plural || r.name : ''; }).filter(Boolean))];
    const cap = [day ? fDay.format(new Date(day + 'T12:00:00')) : '', ...rounds].filter(Boolean).join(' · ');
    return `<div class="slate__head"><h2 class="h2" id="slate-h">${title}</h2><span class="cap">${esc(cap)}</span></div>`;
  }
  function plate(v, small, tag) {
    const c = fieldPair(v.h, v.a);
    const ph = phase(v);
    const scored = v.state !== 'pre';
    const ko = isKO(v);
    const side = (t, away) => {
      const adv = v.fc ? (ko ? (away ? v.fc.away_advance : v.fc.home_advance) : (away ? v.fc.away_win : v.fc.home_win)) : null;
      const shown = ko && v.fc ? pct2(adv, away ? v.fc.home_advance : v.fc.away_advance) : pct(adv);
      let line = '';
      if (ph === 'post') {
        if (v.winner === t.abbr) line = !ko ? '<b>Won</b>' : v.round === FMT().final.key ? '<b>Champions</b>' : '<b>Through</b>';
        else if (!ko && !v.winner && v.score[0] != null) line = '<b>Draw</b>';
        else if (adv != null) line = `<b>${shown}%</b> pre-match`;
      } else if (adv != null) line = `<b>${shown}%</b> ${isLive(v) ? 'pre-match' : ko ? advTo(v) : 'to win'}`;
      return `<div class="scarf__end${away ? ' scarf__end--away' : ''}">
        <span class="patch">${crest(t.abbr, 0, true)}</span>
        <strong class="scarf__abbr">${esc(t.abbr)}</strong>
        ${small ? `<span class="scarf__name">${esc(t.name)}</span>` : ''}
        <span class="scarf__pct">${line}</span>
      </div>`;
    };
    const mid = scored
      ? `<div class="scarf__mid scarf__mid--score"><div aria-label="Score">${v.score[0] ?? 0}<span aria-hidden="true">–</span>${v.score[1] ?? 0}</div></div>`
      : `<div class="scarf__mid" aria-hidden="true"><div>VS${!ko && v.fc ? `<small>Draw ${pct(v.fc.draw)}%</small>` : ''}</div></div>`;
    const where = [v.venue, v.city].filter((x, i, all) => x && all.indexOf(x) === i).map(esc).join(' · ');   // never the same name twice
    return `<article class="scarf${small ? ' scarf--sm' : ''}" style="--h:${c.hc};--a:${c.ac};--th:${c.th};--ta:${c.ta}">
      <div class="scarf__top">
        <span class="chip${tag ? ' chip--feature' : ''}">${esc(tag || roundTag(v))}</span>
        <span class="chip${isLive(v) ? ' chip--live' : ''}">${isLive(v) ? '<span class="dot"></span>' : ''}${esc(statusLabel(v))}</span>
      </div>
      <div class="scarf__body"><i class="fringe fringe--h" aria-hidden="true"></i>${side(v.h, false)}${mid}${side(v.a, true)}<i class="fringe fringe--a" aria-hidden="true"></i></div>
      <div class="scarf__foot"><span>${where}</span>${small ? '' : `<a class="link" href="#match/${v.id}">${isLive(v) ? 'Follow live' : 'Full forecast'} ${ICON.arrow}</a>`}</div>
    </article>`;
  }

  function wdlBar(h, d, a, hn, an) {
    const seg = (cls, p) => `<i class="${cls}" style="flex:${Math.max(p, 0.001)} 1 0">${p >= 0.11 ? pct(p) + '%' : ''}</i>`;
    return `<div class="bar" role="img" aria-label="After 90 minutes: ${esc(hn)} ${pct(h)}%, draw ${pct(d)}%, ${esc(an)} ${pct(a)}%">${seg('b-home', h)}${seg('b-draw', d)}${seg('b-away', a)}</div>
      <div class="legend"><span><i style="background:var(--h, var(--home))"></i>${esc(hn)} ${pct(h)}%</span><span><i style="background:var(--draw)"></i>Draw ${pct(d)}%</span><span><i style="background:var(--a, var(--away))"></i>${esc(an)} ${pct(a)}%</span></div>`;
  }
  const twoBar = (p, label, key) => `<div class="bar bar--thin" role="img" aria-label="${esc(label)}"><i class="b-home" data-k="${key}:h" style="flex:${Math.max(p, 0.001).toFixed(4)} 1 0"></i><i class="b-away" data-k="${key}:a" style="flex:${Math.max(1 - p, 0.001).toFixed(4)} 1 0"></i></div>`;

  function lockbox(v) {
    const fc = v.fc;
    if (!fc) return '';
    const ko = isKO(v);
    const hp = ko ? fc.home_advance : fc.home_win, ap = ko ? fc.away_advance : fc.away_win;
    const fav = hp >= ap ? [v.home, hp, ap] : [v.away, ap, hp];
    const s = fc.scores && fc.scores[0];
    const pre = v.state === 'pre';
    return `<div class="lockbox">
      <div class="lockbox__top"><span class="tag tag--accent stamp">${ICON.lock} Pre-match forecast</span><span class="tag tag--muted">${pre ? 'Locks at kickoff' : 'Locked · ' + esc(fClock.format(new Date(v.date)))}</span></div>
      <div class="lockbox__line"><span>${esc(v.home)} <b>${fc.home_xg.toFixed(1)}</b> : <b>${fc.away_xg.toFixed(1)}</b> ${esc(v.away)} <span class="cap">expected goals</span></span><span><b>${esc(fav[0])} ${ko ? pct2(fav[1], fav[2]) : pct(fav[1])}%</b> ${ko ? advTo(v) : `to win · draw ${pct(fc.draw)}%`}</span></div>
      ${pre && s ? `<div class="cap">Most likely score ${s.h}–${s.a} (${pct(s.p)}%)</div>` : ''}
    </div>`;
  }

  function fixture(v) {
    const scored = v.state !== 'pre';
    const row = (t, i) => {
      const lost = v.state === 'post' && v.winner && v.winner !== t.abbr;
      const val = scored
        ? `${v.score[i] ?? 0}${v.pens[i] != null ? `<small>(${v.pens[i]})</small>` : ''}`
        : (v.fc ? `${isKO(v) ? pct2(i ? v.fc.away_advance : v.fc.home_advance, i ? v.fc.home_advance : v.fc.away_advance) : pct(i ? v.fc.away_win : v.fc.home_win)}<small>%</small>` : '');
      return `<div class="fx__row${lost ? ' is-out' : ''}">${crest(t.abbr)}<span class="fx__team">${esc(t.abbr)}${i === 0 ? ' <span class="pill">Home</span>' : ''}</span><span class="fx__val">${val}</span></div>`;
    };
    const pb = v.fc && v.state === 'pre' ? (isKO(v) ? twoBar(v.fc.home_advance, `Chance ${advTo(v)}: ${v.h.short} ${pct2(v.fc.home_advance, v.fc.away_advance)}%, ${v.a.short} ${pct2(v.fc.away_advance, v.fc.home_advance)}%`, v.id + ':fx')
      : `<div class="bar bar--thin" role="img" aria-label="${esc(v.h.short)} ${pct(v.fc.home_win)}%, draw ${pct(v.fc.draw)}%, ${esc(v.a.short)} ${pct(v.fc.away_win)}%"><i class="b-home" style="flex:${v.fc.home_win} 1 0"></i><i class="b-draw" style="flex:${v.fc.draw} 1 0"></i><i class="b-away" style="flex:${v.fc.away_win} 1 0"></i></div>`) : '';
    return `<article class="fx" style="${tv(v.home, v.away)}">
      <div class="fx__meta"><span class="tag ${isLive(v) ? 'tag--live' : 'tag--muted'}">${isLive(v) ? '<span class="dot"></span>' : ''}${esc(statusLabel(v))}</span><span class="tag tag--muted">${scored ? 'Score' : isKO(v) ? advTo(v).replace(/^t/, 'T') : 'To win'}</span></div>
      ${row(v.h, 0)}${row(v.a, 1)}
      ${pb}
      <div class="cap">${esc(v.conference ? v.conference + ' · ' : '')}${esc(v.venue || '')}</div>
      ${lockbox(v)}
      <div class="fx__links"><a class="link" href="#match/${v.id}">${isLive(v) ? 'Follow live' : v.state === 'post' ? 'Match page' : 'Explore full forecast'} ${ICON.arrow}</a>${v.market && v.market.url && v.state !== 'post' ? `<a class="link link--market" href="${esc(v.market.url)}" target="_blank" rel="noopener">${esc(v.market.provider)} market ${ICON.arrow}</a>` : ''}</div>
    </article>`;
  }

  /* One league match as a compact row: time, home, three-way bar or score, away. */
  function fxRow(v) {
    const scored = v.state !== 'pre';
    const fc = v.fc;
    const p = fc ? [fc.home_win, fc.draw, fc.away_win] : null;
    let mid;
    if (scored) {
      mid = `<span class="fr__score">${v.score[0] ?? 0}<span aria-hidden="true">–</span>${v.score[1] ?? 0}</span>`;
    } else if (p) {
      mid = `<span class="fr__odds"><b>${pct(p[0])}</b><span class="bar bar--mini" role="img" aria-label="${esc(v.h.short)} ${pct(p[0])}%, draw ${pct(p[1])}%, ${esc(v.a.short)} ${pct(p[2])}%"><i class="b-home" style="flex:${Math.max(p[0], 0.001).toFixed(4)} 1 0"></i><i class="b-draw" style="flex:${Math.max(p[1], 0.001).toFixed(4)} 1 0"></i><i class="b-away" style="flex:${Math.max(p[2], 0.001).toFixed(4)} 1 0"></i></span><b>${pct(p[2])}</b></span>`;
    } else mid = '<span class="fr__odds"></span>';
    const when = isLive(v) ? `<span class="tag tag--live"><span class="dot"></span>${esc(v.clock || 'Live')}</span>`
      : v.state === 'post' ? '<span class="tag tag--muted">Final</span>' : `<span class="fr__time">${esc(fClock.format(new Date(v.date)))}</span>`;
    const lost = i => v.state === 'post' && v.winner && v.winner !== (i ? v.away : v.home);
    return `<a class="fr${isLive(v) ? ' is-live' : ''}" href="#match/${v.id}" style="${tv(v.home, v.away)}">
      <span class="fr__when">${when}</span>
      <span class="fr__team${lost(0) ? ' is-out' : ''}">${crest(v.home)}<span>${esc(v.home)}</span></span>
      ${mid}
      <span class="fr__team fr__team--away${lost(1) ? ' is-out' : ''}"><span>${esc(v.away)}</span>${crest(v.away)}</span>
    </a>`;
  }
  function slateDays(list) {
    const days = [...new Set(list.map(v => v.day))].sort();
    return days.map(d => `<div class="fday"><div class="fday__head">${esc(fDay.format(new Date(d + 'T12:00:00')))}</div>${list.filter(v => v.day === d).map(fxRow).join('')}</div>`).join('');
  }

  /* ------------------------------------------------------------- bracket */
  /* Where each tie sits: the round with the most ties sets the rows; later
     rounds span their feeders, earlier (play-in) rounds sit beside the tie they feed. */
  function bracketLayout() {
    const rounds = FMT().rounds;
    if (!rounds.length) return { R: 1, span: {} };
    let base = 0;
    rounds.forEach((r, i) => { if (r.pairs.length > rounds[base].pairs.length) base = i; });
    const R = rounds[base].pairs.length, span = {};
    rounds[base].pairs.forEach((_, i) => { span[`${rounds[base].key}.${i + 1}`] = [i, i + 1]; });
    for (let r = base + 1; r < rounds.length; r++) {
      rounds[r].pairs.forEach((pr, i) => {
        const sp = pr.map(ref => span[ref]).filter(Boolean);
        span[`${rounds[r].key}.${i + 1}`] = sp.length ? [Math.min(...sp.map(x => x[0])), Math.max(...sp.map(x => x[1]))] : [0, R];
      });
    }
    for (let r = base - 1; r >= 0; r--) {
      rounds[r].pairs.forEach((_, i) => {
        const ref = `${rounds[r].key}.${i + 1}`;
        const j = rounds[r + 1].pairs.findIndex(pr => pr.map(String).includes(ref));
        const tgt = j >= 0 ? span[`${rounds[r + 1].key}.${j + 1}`] : [i, i + 1];
        span[ref] = [tgt[0], tgt[0] + 1];
      });
    }
    return { R, span };
  }
  const feederOf = (c, ref) => {
    const m = /^(\w+)\.(\d+)$/.exec(String(ref));
    return m && D.bracket[c] && D.bracket[c][m[1]] ? D.bracket[c][m[1]][+m[2] - 1] : null;
  };
  const feedersOf = (c, s) => (s.from || []).map(ref => feederOf(c, ref));
  function slotHTML(s, feeders, style) {
    const g = s.games[s.games.length - 1];
    const L = g && live[g.id];
    const inPlay = L && L.state === 'in';
    const justDone = L && L.state === 'post' && !s.winner && s.best_of === 1 && L.winner;
    const linkId = g && D.matches.some(m => m.id === g.id) ? g.id : null;
    const done = !!s.winner || !!justDone;
    const winner = s.winner || (justDone ? L.winner : null);
    const fin = s.round === FMT().final.key;
    const row = i => {
      const ab = s.teams[i];
      if (!ab) {
        const f = feeders && feeders[i];
        const names = f && f.teams ? (f.winner ? [f.winner] : f.teams.filter(Boolean)) : [];
        const blank = fin ? `${(s.from || [])[i] || ''} champion`.trim() : 'To be decided';
        return `<div class="slot__row"><span></span><span class="slot__abbr">${names.length ? names.map(esc).join(' / ') : esc(blank)}</span><span></span></div>`;
      }
      let val = '';
      if (inPlay || justDone) {
        const k = g.home === ab ? 0 : 1;
        val = `${L.score[k] ?? 0}${justDone && L.pens[k] != null ? ` <small>(${L.pens[k]})</small>` : ''}`;
      } else if (done || (s.best_of > 1 && (s.wins[0] + s.wins[1]) > 0)) {
        if (s.best_of > 1) val = String(s.wins[i]);
        else if (g) val = `${g.score[i] ?? ''}${g.pens[i] != null ? ` <small>(${g.pens[i]})</small>` : ''}`;
      } else if (s.prob) {                     // a decimal, when there is one, takes the place of the % sign
        const [whole, dec] = pct2(s.prob[i], s.prob[1 - i]).split('.');
        val = `${whole}<small>${dec ? '.' + dec : '%'}</small>`;
      }
      const out = done && winner !== ab;
      return `<div class="slot__row${out ? ' is-out' : ''}">${crest(ab)}<span class="slot__abbr">${esc(ab)}<small>${s.seeds[i] ?? ''}</small></span><span class="slot__val${val.includes('<small>.') ? ' is-dec' : ''}">${val}</span></div>`;
    };
    let meta = '';
    if (inPlay) meta = `Live · ${esc(L.clock || '')}`;
    else if (justDone) meta = L.pens[0] != null ? 'On penalties' : 'Final';
    else if (done) meta = s.best_of > 1 ? `Goals ${s.agg[0]}–${s.agg[1]}` : (g && g.pens[0] != null ? 'On penalties' : 'Final');
    else if (g && g.state === 'pre') meta = esc(kickShort(g.date));
    const cls = `slot${done ? ' is-done' : ''}${inPlay ? ' is-live' : ''}${!done && s.prob ? ' is-next' : ''}${fin ? ' slot--final' : ''}${!s.teams[0] && !s.teams[1] ? ' slot--tbd' : ''}`;
    const body = `${row(0)}${row(1)}${meta ? `<div class="slot__meta">${meta}</div>` : ''}`;
    const st = style ? ` style="${style}"` : '';
    return linkId
      ? `<a class="${cls}" data-key="${esc(s.key)}" href="#match/${linkId}"${st}>${body}</a>`
      : `<div class="${cls}" data-key="${esc(s.key)}"${st}>${body}</div>`;
  }
  function bracketHTML() {
    const B = D.bracket;
    if (!B) return '';
    const F = FMT(), rounds = F.rounds, confs = Object.keys(B).filter(k => k !== 'Final');
    const { R, span } = bracketLayout();
    const label = (r, c) => (r === rounds[rounds.length - 1] ? `${c} final` : r.short || r.name);
    const col = (c, r) => {
      const slots = (B[c][r.key] || []).map((s, i) => {
        const sp = span[`${r.key}.${i + 1}`] || [i, i + 1];
        return slotHTML(s, feedersOf(c, s), `grid-row:${sp[0] + 1} / ${sp[1] + 1}`);
      });
      return `<div class="bcol"><div class="bcol__label tag tag--muted">${esc(label(r, c))}</div><div class="bcol__slots" style="grid-template-rows:repeat(${R}, minmax(0, 1fr))">${slots.join('')}</div></div>`;
    };
    const side = (c, mirror) => { const cols = rounds.map(r => col(c, r)); return (mirror ? cols.reverse() : cols).join(''); };
    const finalFeed = confs.map(c => B[c][rounds[rounds.length - 1].key].slice(-1)[0]);
    const fin = B.Final ? `<div class="bcol bcol--final"><div class="bcol__label tag tag--muted">${esc(F.final.name)}</div><div class="bcol__slots"><div class="cup">${ICON.cup}</div>${slotHTML(B.Final, finalFeed)}</div></div>` : '';
    const tabs = [...rounds.map(r => r.key), F.final.key];
    const next = (D.matches.find(m => m.state !== 'post' && isKO(m)) || {}).round;
    const cur = tabs.includes(roundTab) ? roundTab : tabs.includes(next) ? next : F.final.key;
    const list = r => r === F.final.key
      ? (B.Final ? `<div><div class="rlist__grid">${slotHTML(B.Final, finalFeed)}</div></div>` : '')
      : confs.map(c => `<div><span class="tag tag--muted">${esc(c)}</span><div class="rlist__grid">${(B[c][r] || []).map(s => slotHTML(s, feedersOf(c, s))).join('')}</div></div>`).join('');
    const tabName = k => { const r = RD(k); return r ? (r.short || r.name) : k; };
    const n = rounds.length;
    const cols = `repeat(${n}, minmax(0, 1fr)) minmax(0, 1.12fr) repeat(${n}, minmax(0, 1fr))`;
    const [west, east] = confs.length === 2 ? [confs[1], confs[0]] : [confs[0], null];
    return `<div class="rounds" role="group" aria-label="Round">${tabs.map(k => `<button type="button" data-round="${esc(k)}" aria-pressed="${k === cur}">${esc(tabName(k))}</button>`).join('')}</div>
      <div class="rlist">${list(cur)}</div>
      <div class="bracket" id="bracket-tree" style="grid-template-columns:${cols}">${side(west, false)}${fin}${east ? side(east, true) : ''}<svg class="wires" aria-hidden="true"></svg></div>`;
  }
  function drawWires() {
    const root = document.getElementById('bracket-tree');
    if (!root || !root.offsetParent || !D.bracket) return;
    const svg = root.querySelector('svg.wires');
    const box = root.getBoundingClientRect();
    const at = key => { const el = root.querySelector(`[data-key="${CSS.escape(key)}"]`); if (!el) return null; const r = el.getBoundingClientRect(); return { l: r.left - box.left, r: r.right - box.left, x: r.left - box.left + r.width / 2, y: r.top - box.top + r.height / 2 }; };
    const B = D.bracket, paths = [];
    const join = (from, to) => {
      const a = at(from), b = at(to);
      if (!a || !b) return;
      const ltr = a.x < b.x;
      const x1 = ltr ? a.r : a.l, x2 = ltr ? b.l : b.r, mid = (x1 + x2) / 2;
      paths.push(`<path d="M${x1} ${a.y}H${mid}V${b.y}H${x2}"/>`);
    };
    const rounds = FMT().rounds;
    Object.keys(B).filter(k => k !== 'Final').forEach(c => {
      rounds.forEach(r => (B[c][r.key] || []).forEach(s => feedersOf(c, s).forEach(f => { if (f) join(f.key, s.key); })));
      const last = (B[c][rounds[rounds.length - 1].key] || []).slice(-1)[0];
      if (last && B.Final) join(last.key, B.Final.key);
    });
    svg.setAttribute('viewBox', `0 0 ${box.width} ${box.height}`);
    svg.innerHTML = paths.join('');
  }

  /* ---------------------------------------------------------------- home */
  const NUMWORD = { 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine', 10: 'Ten',
    11: 'Eleven', 12: 'Twelve', 13: 'Thirteen', 14: 'Fourteen', 15: 'Fifteen', 16: 'Sixteen', 17: 'Seventeen', 18: 'Eighteen' };
  function titleRace(limit) {
    const F = FMT(), last = F.rounds[F.rounds.length - 1];
    const rows = (D.odds || []).filter(o => (knockoutPhase() ? o.alive : true)).slice(0, limit || 99);
    const top = Math.max(...rows.map(o => o.champion), 0.01);
    const league = !knockoutPhase();
    const head = league
      ? '<th scope="col" class="wrapok">Make playoffs</th><th scope="col" class="wrapok">Win Shield</th>'
      : `<th scope="col" class="wrapok">Reach ${esc((last && last.name || '').replace(/^Conference\s+/i, 'conf. ').toLowerCase())}</th><th scope="col" class="wrapok">Reach ${esc(F.final.name)}</th>`;
    const body = rows.map(o => {
      const t = T(o.team);
      const a = league ? [o.playoffs, o.shield] : [o.reach[last.key], o.reach[F.final.key]];
      return `<tr><td><span class="tteam">${crest(o.team)}<span>${esc(t.short)} <small>${esc(o.conference || '')}${o.seed ? ' ' + o.seed : ''}</small></span></span></td>
        <td>${pct(a[0])}%</td><td>${pct(a[1])}%</td>
        <td><span class="cellbar"><b>${pct(o.champion)}%</b><span class="cellbar__t"><i style="width:${Math.max(2, o.champion / top * 100)}%;--t:${teamYarn(o.team)}"></i></span></span></td></tr>`;
    }).join('');
    return `<div class="card tscroll"><table>
      <thead><tr><th scope="col">Team</th>${head}<th scope="col" class="wrapok">Win ${esc(F.final.name)}</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  }
  function viewHome() {
    const ms = matches();
    const ph = PHASE();
    const mk = D.market || {};
    const label = (D.season && D.season.label) || '';
    if (!knockoutPhase()) {
      const day = slateDay(ms);
      const slate = ms.filter(v => v.day === day);
      const feat = featuredOf(slate) || ms[ms.length - 1];
      const later = ms.filter(v => v.state !== 'post' && day && v.day > day);
      const recent = ms.filter(v => v.state === 'post' && (!day || v.day < day)).slice(-12);
      // "2027" reads "The 2027 season"; a name that already says season ("2027 Sprint Season") keeps its own
      const named = /\bseason$/i.test(label.trim()) ? esc(label.trim()) : `${esc(label)} season`;
      const head = ph === 'offseason' ? 'Between seasons. <em>Back soon.</em>'
        : ph === 'preseason' ? `The ${named}. <em>Every match.</em>` : `${named}. <em>Every match.</em>`;
      const left = D.season ? D.season.league_left : 0;
      return `<div class="home">
        <div class="home__intro">
          <h1 class="h1">${head}</h1>
          <p class="lede">${EPL ? 'Win, draw and loss odds for every match, the table played out to the end of the season, and title, top-four and relegation chances, from a model built on expected goals.' : 'Win, draw and loss odds for every match, projected standings, and playoff and title chances, from a model built on expected goals.'}</p>
        </div>
        ${feat ? plate(feat, false, slate.includes(feat) ? 'Featured game' : '') : ''}
        <section class="card slate" aria-labelledby="slate-h">
          ${slateHead(day, slate)}
          ${slate.length ? `<div class="fday">${slate.map(fxRow).join('')}</div>` : '<p class="empty" style="margin:16px 0">No matches are scheduled right now.</p>'}
          ${later.length ? `<details class="recent"><summary>Coming up</summary>${slateDays(later)}</details>` : ''}
          ${recent.length ? `<details class="recent"><summary>Recent results</summary>${slateDays(recent)}</details>` : ''}
        </section>
        ${EPL ? raceSection() : (D.odds || []).length ? `<section class="home__odds" id="odds" aria-labelledby="odds-h">
          <div class="section__head"><h2 class="h2" id="odds-h">Title race</h2><p class="cap">${D.model.sims.toLocaleString()} simulations of the ${left ? `${left} league matches left and the` : ''} playoffs.</p></div>
          ${titleRace(10)}
          <div class="mkt"><a class="link" href="#standings">Full projected standings ${ICON.arrow}</a>${mk.cup_url ? `<a class="link link--market" href="${esc(mk.cup_url)}" target="_blank" rel="noopener">${esc(mk.provider)} title market ${ICON.arrow}</a>` : ''}</div>
        </section>` : ''}
      </div>
      ${EPL ? '' : D.standings && Object.keys(D.standings).length ? standingsSection(false) : ''}`;
    }
    const day = slateDay(ms);
    const slate = ms.filter(v => v.day === day);
    const feat = featuredOf(slate) || ms[ms.length - 1];
    const later = ms.filter(v => v.state !== 'post' && day && v.day > day);
    const fin = D.bracket && D.bracket.Final;
    const champ = fin && fin.winner;
    const alive = (D.odds || []).filter(o => o.alive).length;
    const head = champ ? `${esc(T(champ).short)} <em>are champions.</em>`
      : alive > 1 ? `${NUMWORD[alive] || alive} teams left. <em>One Cup.</em>` : `${esc(FMT().name || 'The playoffs')}. <em>Every match.</em>`;
    const gone = (D.odds || []).filter(o => !o.alive).map(o => T(o.team).short);
    return `<div class="home">
      <div class="home__intro">
        <h1 class="h1">${head}</h1>
        <p class="lede">Match odds, a simulated bracket and live scores for the ${esc(FMT().name || 'playoffs')}, from a model built on expected goals.</p>
      </div>
      ${feat ? plate(feat, false, slate.includes(feat) ? `Featured game · ${roundTag(feat)}` : '') : ''}
      <section class="card slate" aria-labelledby="slate-h">
        ${slateHead(day, slate)}
        ${slate.length ? slate.map(fixture).join('') : '<p class="empty" style="margin:16px 0">No matches are scheduled right now.</p>'}
        ${later.length ? `<details class="recent"><summary>Coming up</summary>${later.map(fixture).join('')}</details>` : ''}
      </section>
      <section class="home__odds" id="odds" aria-labelledby="odds-h">
        <div class="section__head"><h2 class="h2" id="odds-h">Title race</h2><p class="cap">${D.model.sims.toLocaleString()} simulations of the remaining bracket.</p></div>
        ${titleRace()}
        <div class="mkt">${gone.length ? `<span>Eliminated: ${gone.map(esc).join(', ')}.</span>` : ''}${mk.cup_url ? `<a class="link link--market" href="${esc(mk.cup_url)}" target="_blank" rel="noopener">${esc(mk.provider)} title market ${ICON.arrow}</a>` : ''}</div>
      </section>
    </div>
    <section class="section" id="bracket" aria-labelledby="bracket-h">
      <div class="section__head"><h2 class="h2" id="bracket-h">The bracket</h2><p class="cap">Decided ties show the result. Open ties show each side's chance to advance.${FMT().provisional ? ' Format partly assumed until the league confirms it.' : ''}</p></div>
      <div class="card bracket-card">${bracketHTML()}</div>
    </section>`;
  }

  /* ----------------------------------------------------------- standings */
  function standingsTable(c) {
    const line = FMT().per_conference;
    const league = !knockoutPhase();
    const proj = league && (D.odds || []).length > 0;
    const od = Object.fromEntries((D.odds || []).map(o => [o.team, o]));
    const rows = (D.standings[c] || []).map((ab, i) => {
      const t = T(ab), o = od[ab] || {};
      const model = !league ? `<td>${t.seed ?? ''}</td><td>${o.champion != null && t.alive ? pct(o.champion) + '%' : t.seed ? 'Out' : ''}</td>`
        : !proj ? '' : `<td>${o.proj_pts != null ? Math.round(o.proj_pts) : ''}</td><td>${o.playoffs != null ? pct(o.playoffs) + '%' : ''}</td><td>${o.champion != null ? pct(o.champion) + '%' : ''}</td>`;
      return `<tr class="${i + 1 === line ? 'is-line' : ''}"><td>${i + 1}</td>
        <td style="text-align:left"><span class="tteam">${crest(ab)}<span>${esc(t.short)}</span></span></td>
        <td>${t.played}</td><td>${t.w}-${t.d}-${t.l}</td><td>${t.gd > 0 ? '+' : t.gd < 0 ? '−' : ''}${Math.abs(t.gd)}</td><td><b>${t.points}</b></td>${model}</tr>`;
    }).join('');
    const mh = !league ? '<th scope="col">Seed</th><th scope="col" class="wrapok">Win Cup</th>' : !proj ? '' : '<th scope="col" class="wrapok">Proj. points</th><th scope="col" class="wrapok">Make playoffs</th><th scope="col" class="wrapok">Win Cup</th>';
    return `<div class="card tscroll standings"><table>
      <caption class="sr">${esc(c)} conference standings</caption>
      <thead><tr><th scope="col">#</th><th scope="col" style="text-align:left">${esc(c)}</th><th scope="col">P</th><th scope="col">W-D-L</th><th scope="col">GD</th><th scope="col">Pts</th>${mh}</tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }
  function standingsSection(isPage) {
    const confs = Object.keys(D.standings || {});
    const league = !knockoutPhase();
    const proj = league && (D.odds || []).length > 0;
    const cap = !league ? `Final regular-season table. The top ${FMT().per_conference} in each conference made the playoffs (line).`
      : !proj ? 'Latest table.' : `Projections from ${D.model.sims.toLocaleString()} simulations of the rest of the season. The top ${FMT().per_conference} in each conference make the playoffs (line).`;
    const H = isPage ? 'h1' : 'h2';
    return `<section class="section" id="standings"${isPage ? ' style="margin-top:36px"' : ''} aria-labelledby="st-h">
      <div class="section__head"><${H} class="h2" id="st-h">${proj ? 'Projected standings' : 'Standings'}</${H}><p class="cap">${esc(cap)}</p></div>
      <div class="stand-grid">${confs.map(standingsTable).join('')}</div>
    </section>`;
  }
  const viewStandings = () => (EPL ? tableSection(true) : standingsSection(true));

  /* ------------------------------------------- the league table (no playoffs) */
  const PLACES = () => ((D.rules || {}).places || []);
  const place = key => PLACES().find(x => x.key === key) || null;
  const signed = n => `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n)}`;
  /* A chance in a table cell: a dash for none at all in any simulation, "<1%" for a sliver. */
  const chance = x => (x == null ? '' : x === 0 ? '<span class="nil">–</span>' : `${pct(x)}%`);
  const heatKind = k => (k === 'relegated' ? 'down' : k === 'champion' ? 'gold' : 'up');
  const heat = (x, k) => (x ? ` class="heat heat--${heatKind(k)}" style="--p:${Math.sqrt(Math.min(1, x)).toFixed(3)}"` : '');
  const ordinalN = n => n + (n % 100 >= 11 && n % 100 <= 13 ? 'th' : { 1: 'st', 2: 'nd', 3: 'rd' }[n % 10] || 'th');
  /* Home page: who can still win it, and who can still go down. */
  function raceSection() {
    const odds = D.odds || [];
    if (!odds.length) return '';
    const left = D.season ? D.season.league_left : 0;
    const pick = (key, tie) => odds.slice().sort((a, b) => b[key] - a[key] || tie(a, b)).filter((o, i) => i < 3 || o[key] >= 0.01).slice(0, 6);
    const title = pick('champion', (a, b) => b.proj_pts - a.proj_pts);
    const down = pick('relegated', (a, b) => a.proj_pts - b.proj_pts);
    const topT = Math.max(...title.map(o => o.champion), 0.01), topD = Math.max(...down.map(o => o.relegated), 0.01);
    const row = (o, val, top, mid) => `<tr><td><span class="tteam">${crest(o.team)}<span>${esc(T(o.team).short)}</span></span></td><td>${mid}</td>
      <td><span class="cellbar"><b>${chance(val)}</b><span class="cellbar__t"><i style="width:${Math.max(2, val / top * 100)}%;--t:${teamYarn(o.team)}"></i></span></span></td></tr>`;
    const p4 = place('top4');
    return `<section class="home__odds" id="odds" aria-labelledby="odds-h">
      <div class="section__head"><h2 class="h2" id="odds-h">The final table</h2><p class="cap">${D.model.sims.toLocaleString()} simulations of the ${left} league matches left.</p></div>
      <div class="race">
        <div class="card tscroll"><table><caption class="race__cap">Title</caption>
          <thead><tr><th scope="col">Team</th><th scope="col" class="wrapok">${esc(p4 ? p4.name.replace(/^Finish in the /i, '') : 'Top four')}</th><th scope="col" class="wrapok">Win the league</th></tr></thead>
          <tbody>${title.map(o => row(o, o.champion, topT, chance(o.top4))).join('')}</tbody></table></div>
        <div class="card tscroll"><table><caption class="race__cap">Relegation</caption>
          <thead><tr><th scope="col">Team</th><th scope="col" class="wrapok">Proj. points</th><th scope="col" class="wrapok">Go down</th></tr></thead>
          <tbody>${down.map(o => row(o, o.relegated, topD, Math.round(o.proj_pts))).join('')}</tbody></table></div>
      </div>
      <div class="mkt"><a class="link" href="#standings">Full projected table ${ICON.arrow}</a></div>
    </section>`;
  }
  /* The table as it stands, with each club's projected points and its chance of every place. */
  function tableSection(isPage) {
    const order = (D.standings && (D.standings[''] || Object.values(D.standings)[0])) || [];
    const od = Object.fromEntries((D.odds || []).map(o => [o.team, o]));
    const proj = (D.odds || []).length > 0;
    const places = PLACES();
    const lineAfter = new Set();
    places.forEach(pl => { if (pl.from === 1 && pl.to > 1) lineAfter.add(pl.to); if (pl.to === order.length && pl.from > 1) lineAfter.add(pl.from - 1); });
    const rows = order.map((ab, i) => {
      const t = T(ab), o = od[ab] || {};
      const ded = t.deduction ? ` <small class="ded" data-tip="${t.deduction} points deducted">−${t.deduction}</small>` : '';
      const model = proj ? `<td class="projpts"><b>${Math.round(o.proj_pts)}</b><small>${o.pts_lo}–${o.pts_hi}</small></td>${places.map(pl => `<td${heat(o[pl.key], pl.key)}>${chance(o[pl.key])}</td>`).join('')}` : '';
      return `<tr class="${lineAfter.has(i + 1) ? 'is-line' : ''}"><td>${i + 1}</td>
        <td style="text-align:left"><span class="tteam">${crest(ab)}<span>${esc(t.short)}</span></span></td>
        <td>${t.played}</td><td>${t.w}-${t.d}-${t.l}</td><td>${signed(t.gd)}</td><td><b>${t.points}</b>${ded}</td>${model}</tr>`;
    }).join('');
    const mh = proj ? `<th scope="col" class="wrapok">Proj. points</th>${places.map(pl => `<th scope="col" class="wrapok">${esc(pl.short || pl.name)}</th>`).join('')}` : '';
    const left = D.season ? D.season.league_left : 0;
    const cap = PHASE() === 'complete' ? 'Final table.' : !proj ? 'Latest table.'
      : `${D.model.sims.toLocaleString()} simulations of the ${left} matches left. Projected points: the average, then the middle 80% of simulations. ${places.filter(x => x.note).map(x => x.note).join(' ')}`;
    const Hh = isPage ? 'h1' : 'h2';
    return `<section class="section" id="standings"${isPage ? ' style="margin-top:36px"' : ''} aria-labelledby="st-h">
      <div class="section__head"><${Hh} class="h2" id="st-h">${proj ? 'Projected table' : 'Table'}</${Hh}><p class="cap">${esc(cap)}</p></div>
      <div class="card tscroll standings ltable"><table>
        <caption class="sr">${esc(LNAME)} table</caption>
        <thead><tr><th scope="col">#</th><th scope="col" style="text-align:left">Team</th><th scope="col">P</th><th scope="col">W-D-L</th><th scope="col">GD</th><th scope="col">Pts</th>${mh}</tr></thead>
        <tbody>${rows}</tbody></table></div>
      ${proj ? posGrid() : ''}
    </section>`;
  }
  /* Every club's chance of every final position, as a grid. */
  function posGrid() {
    const odds = (D.odds || []).slice().sort((a, b) => b.proj_pts - a.proj_pts);
    if (!odds.length || !odds[0].pos) return '';
    const n = odds[0].pos.length, places = PLACES();
    const zone = r => { const z = places.find(pl => pl.key !== 'champion' && r >= pl.from && r <= pl.to); return z ? `pg__h--${heatKind(z.key)}` : ''; };
    const head = Array.from({ length: n }, (_, r) => `<th scope="col" class="pg__h ${zone(r + 1)}">${r + 1}</th>`).join('');
    const rows = odds.map(o => `<tr><th scope="row"><span class="tteam">${crest(o.team)}<span>${esc(T(o.team).short)}</span></span></th>${o.pos.map((x, r) => {
      const v = x >= 0.995 ? '>99' : x >= 0.005 ? String(Math.round(x * 100)) : x > 0 ? '·' : '';
      const tipText = `${esc(T(o.team).short)} ${ordinalN(r + 1)}: ${x >= 0.005 ? pct(x) + '%' : x > 0 ? 'under 0.5%' : 'in no simulation'}`;
      return `<td class="pg__c${x >= 0.3 ? ' is-hot' : ''}" style="--p:${Math.sqrt(x).toFixed(3)}" data-tip="${tipText}">${v}</td>`;
    }).join('')}</tr>`).join('');
    return `<div class="section__head pg__head"><h2 class="h3">Where each club finishes</h2><p class="cap">Chance of each final position, in percent. A dot is under half a percent.</p></div>
      <div class="card tscroll"><table class="pg"><caption class="sr">Chance of each final position</caption><thead><tr><th scope="col">Team</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  /* ------------------------------------------------------------- history */
  /* Loaded when the tab opens, and again in the background after each data update. */
  async function loadHistory() {
    if ((H && !hStale) || hLoading) return;
    hLoading = true;
    try {
      const r = await fetch(DATA + 'history.json?t=' + encodeURIComponent(D.updated || Date.now()), { cache: 'no-store' });
      if (r.ok) H = await r.json();
    } catch (err) { /* keep what is shown */ }
    hLoading = false; hStale = false;
    if (!H) H = { published: [], failed: true };
    rerender();
  }
  /* Every record in one shape: p (home, draw, away), result index, goals, expected goals. */
  function histRows(src) {
    if (src === 'published') {
      return (H.published || []).map(r => ({
        date: r.date, home: r.home, away: r.away, p: r.p, xg: r.xg, g: r.score, pens: r.pens, et: r.et,
        res: { H: 0, D: 1, A: 2 }[r.res], ko: r.knockout, adv: r.adv, winner: r.winner, round: r.round, made: r.made,
      }));
    }
    return ((H.replay || {}).rows || []).filter(r => (r[11] ? r[11] === src : r[0].slice(0, 4) === src)).map(r => {
      const et = r[10].includes('e');
      return { date: r[0], home: r[1], away: r[2], p: [r[3], r[4], r[5]], xg: [r[6], r[7]], g: [r[8], r[9]], et,
        res: et ? 1 : r[8] > r[9] ? 0 : r[8] === r[9] ? 1 : 2, ko: r[10].includes('k') };
    });
  }
  /* The outcome the forecast favoured, or null when two outcomes shared the top: a toss-up. */
  const topPick = p => { const mx = Math.max(...p); return p.filter(x => x === mx).length > 1 ? null : p.indexOf(mx); };
  function score(rows, base) {
    const n = rows.length;
    if (!n) return null;
    let brier = 0, ll = 0, rps = 0, top = 0, even = 0, onres = 0, bb = 0, bl = 0, gErr = 0, gN = 0, advN = 0, advOk = 0, advEven = 0;
    const one = (p, r) => {
      const y = [0, 0, 0]; y[r] = 1;
      const b = p.reduce((s, v, k) => s + (v - y[k]) ** 2, 0);
      const c1 = p[0] - y[0], c2 = p[0] + p[1] - y[0] - y[1];
      return [b, -Math.log(Math.max(p[r], 1e-9)), (c1 * c1 + c2 * c2) / 2];
    };
    rows.forEach(r => {
      const [b, l, q] = one(r.p, r.res);
      brier += b; ll += l; rps += q; onres += r.p[r.res];
      const pick = topPick(r.p);
      if (pick == null) even++; else if (pick === r.res) top++;
      if (base) { const [b2, l2] = one(base, r.res); bb += b2; bl += l2; }
      if (!r.et && r.xg) { gErr += Math.abs(r.xg[0] - r.g[0]) + Math.abs(r.xg[1] - r.g[1]); gN += 2; }
      if (r.ko && r.adv && r.winner) {
        if (r.adv[0] === r.adv[1]) advEven++;                       // called exactly 50-50: neither right nor wrong
        else { advN++; if ((r.winner === r.home) === (r.adv[0] > r.adv[1])) advOk++; }
      }
    });
    return { n, top, even, brier: brier / n, ll: ll / n, rps: rps / n, onres: onres / n, bb: base ? bb / n : null, bl: base ? bl / n : null,
      goals: gN ? gErr / gN : null, advN, advOk, advEven };
  }
  function calibRows(rows) {
    const out = [];
    [['home', 0], ['draw', 1], ['away', 2]].forEach(([name, k]) => {
      const edges = k === 1 ? [0, 0.2, 0.225, 0.25, 0.275, 0.3, 1] : [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1];
      for (let i = 0; i < edges.length - 1; i++) {
        const inb = rows.filter(r => r.p[k] >= edges[i] && r.p[k] < edges[i + 1]);
        if (!inb.length) continue;
        out.push({ outcome: name, games: inb.length, predicted: inb.reduce((a, r) => a + r.p[k], 0) / inb.length,
          actual: inb.filter(r => r.res === k).length / inb.length });
      }
    });
    return out;
  }
  function viewHistory() {
    const head = `<div class="section__head"><h1 class="h2" id="hi-h">History</h1><p class="cap">What the model said before each match, against what happened.</p></div>`;
    if (!H) { loadHistory(); return `<section class="section" style="margin-top:36px" aria-labelledby="hi-h">${head}<p class="loading">Loading the record…</p></section>`; }
    if (hStale) loadHistory();
    if (H.failed) return `<section class="section" style="margin-top:36px" aria-labelledby="hi-h">${head}<p class="empty">The record could not be loaded. Reload the page to try again.</p></section>`;
    const seasons = ((H.replay || {}).seasons || []).slice().reverse();
    const srcs = ['published', ...seasons];
    if (!srcs.includes(hist.src)) hist.src = (H.published || []).length ? 'published' : seasons[0] || 'published';
    const pub = hist.src === 'published';
    const confOf = ab => (D.teams[ab] || {}).conference;
    let rows = histRows(hist.src);
    if (hist.team === 'East' || hist.team === 'West') rows = rows.filter(r => confOf(r.home) === hist.team || confOf(r.away) === hist.team);
    else if (hist.team !== 'all') rows = rows.filter(r => r.home === hist.team || r.away === hist.team);
    const sc = score(rows, H.base);
    const teams = Object.values(D.teams).sort((a, b) => a.short.localeCompare(b.short));
    const confs = Object.keys(D.standings || {}).filter(Boolean);
    const controls = `<div class="hist-controls">
      <div class="seg" role="group" aria-label="Record">${srcs.map(x => `<button type="button" data-hsrc="${esc(x)}" aria-pressed="${x === hist.src}">${x === 'published' ? 'Published' : esc(x.replace('-', '–')) + ' replay'}</button>`).join('')}</div>
      <label class="field"><span>Team</span><select data-hteam><option value="all">All teams</option>${confs.map(c => `<option value="${esc(c)}"${hist.team === c ? ' selected' : ''}>${esc(c)}</option>`).join('')}${teams.map(t => `<option value="${esc(t.abbr)}"${hist.team === t.abbr ? ' selected' : ''}>${esc(t.short)}</option>`).join('')}</select></label>
    </div>`;
    const rule = pub
      ? `<p><b>Published.</b> Forecasts this site showed before kickoff, frozen at kickoff and graded when the match was final. Nothing is added after the fact and nothing is edited.</p>`
      : `<p><b>Replay, not published at the time.</b> Every ${esc(hist.src.replace('-', '–'))} match, predicted the way the model would have predicted it then: ratings built only from earlier matches, parameters fit only on ${EPL ? esc((H.replay.train || []).map(x => x.replace('-', '–')).join(' to ')) : esc((H.replay.train || []).join('–'))}. It shows how the method holds up on seasons it was not tuned on.</p>`;
    const tile = (label, value, note) => `<div class="tile"><span class="tile__label">${label}</span><span class="tile__value">${value}</span>${note ? `<span class="tile__note">${note}</span>` : ''}</div>`;
    const f3 = x => (x == null ? '–' : x.toFixed(3));
    const tiles = sc ? `<div class="tiles">
      ${tile('Matches graded', sc.n.toLocaleString(), rows.length ? `${esc(shortDate(rows[0].date))} to ${esc(shortDate(rows[rows.length - 1].date))}` : '')}
      ${tile('Top pick right', sc.n > sc.even ? pct(sc.top / (sc.n - sc.even)) + '%' : '–', `${sc.top} of ${sc.n - sc.even}.${sc.even ? ` ${sc.even} toss-up${sc.even > 1 ? 's' : ''} not counted.` : ''} Draws are rarely the top pick.`)}
      ${tile('Chance on the result', pct(sc.onres) + '%', 'Average probability given to what happened.')}
      ${tile('Brier score', f3(sc.brier), sc.bb != null ? `Base rates alone: ${f3(sc.bb)}` : 'Lower is better.')}
      ${tile('Log loss', f3(sc.ll), sc.bl != null ? `Base rates alone: ${f3(sc.bl)}` : 'Lower is better.')}
      ${tile('Goals error', sc.goals != null ? sc.goals.toFixed(2) : '–', 'Expected goals against goals scored, per team.')}
      ${sc.advN || sc.advEven ? tile('Advance calls', `${sc.advOk} of ${sc.advN}`, `Playoff ties where the side favoured to advance went through.${sc.advEven ? ` ${sc.advEven} called 50–50, not counted.` : ''}`) : ''}
    </div>` : `<p class="empty">${pub ? 'No published forecast has been graded yet. Forecasts are archived from kickoff and graded when each match is final, so the first ones arrive after the next full time.' : 'No matches for this selection.'}</p>`;
    // match list, month by month
    const months = [...new Set(rows.map(r => r.date.slice(0, 7)))];
    if (!months.includes(hist.month)) hist.month = months[months.length - 1] || null;
    const mi = months.indexOf(hist.month);
    const fMonth = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric' });
    const monthName = ym => fMonth.format(new Date(ym + '-15T12:00:00'));
    const list = rows.filter(r => r.date.slice(0, 7) === hist.month).slice().reverse();
    const resName = r => (r.res === 0 ? `${r.home} win` : r.res === 2 ? `${r.away} win` : 'Draw');
    const trs = list.map(r => {
      const pick = topPick(r.p);
      const extra = r.pens ? ` <small>(${r.pens[0]}–${r.pens[1]} pens)</small>` : r.et ? ' <small>(aet)</small>' : '';
      const won = r.winner === r.home ? 0 : 1;
      const adv = r.ko && r.adv && r.winner ? `<small class="hadv">${esc(r.winner)} ${r.round === FMT().final.name ? 'won ' + esc(FMT().final.name) : 'through'} · ${r.adv[0] === r.adv[1] ? 'called 50–50, not counted' : `had ${pct2(r.adv[won], r.adv[1 - won])}%`}</small>` : '';
      return `<tr style="${tv(r.home, r.away)}">
        <td>${esc(shortDate(r.date))}</td>
        <td style="text-align:left"><span class="hmatch">${crest(r.home)}<b>${esc(r.home)}</b><span class="hscore">${r.g[0]}–${r.g[1]}${extra}</span><b>${esc(r.away)}</b>${crest(r.away)}</span>${adv}</td>
        <td><span class="hfc"><span>${pct(r.p[0])}</span><span class="bar bar--mini" role="img" aria-label="Forecast: ${esc(r.home)} ${pct(r.p[0])}%, draw ${pct(r.p[1])}%, ${esc(r.away)} ${pct(r.p[2])}%"><i class="b-home" style="flex:${r.p[0]} 1 0"></i><i class="b-draw" style="flex:${r.p[1]} 1 0"></i><i class="b-away" style="flex:${r.p[2]} 1 0"></i></span><span>${pct(r.p[2])}</span></span><small class="hdraw">draw ${pct(r.p[1])}%</small></td>
        <td style="text-align:left">${esc(resName(r))}${r.ko ? ' <span class="pill">Playoff</span>' : ''}</td>
        <td>${pct(r.p[r.res])}%</td>
        <td><span class="hpick ${pick == null ? 'is-even' : pick === r.res ? 'is-ok' : 'is-miss'}">${pick == null ? 'Toss-up' : pick === r.res ? 'Right' : 'Wrong'}</span></td>
      </tr>`;
    }).join('');
    const nav = months.length ? `<div class="hist-nav">
      <button type="button" class="hbtn" data-hmove="-1"${mi <= 0 ? ' disabled' : ''} aria-label="Earlier month">${ICON.back}</button>
      <select data-hmonth aria-label="Month">${months.map(ym => `<option value="${ym}"${ym === hist.month ? ' selected' : ''}>${esc(monthName(ym))}</option>`).join('')}</select>
      <button type="button" class="hbtn hbtn--next" data-hmove="1"${mi >= months.length - 1 ? ' disabled' : ''} aria-label="Later month">${ICON.back}</button>
    </div>` : '';
    const cal = calibRows(rows);
    const enough = rows.length >= 150;
    return `<section class="section" style="margin-top:36px" aria-labelledby="hi-h">
      ${head}
      ${controls}
      <div class="hist-rule">${rule}</div>
      ${tiles}
    </section>
    ${enough ? `<section class="section" aria-labelledby="hc-h">
      <div class="section__head"><h2 class="h2" id="hc-h">Calibration</h2><p class="cap">This selection only. On the line, things happened as often as forecast.</p></div>
      <div class="charts">${calibChart(cal, 'home', 'Home wins')}${calibChart(cal, 'draw', 'Draws')}${calibChart(cal, 'away', 'Away wins')}</div>
    </section>` : ''}
    ${rows.length ? `<section class="section" aria-labelledby="hm-h">
      <div class="section__head"><h2 class="h2" id="hm-h">Match by match</h2>${nav}</div>
      <div class="card tscroll"><table class="htable">
        <thead><tr><th scope="col">Date</th><th scope="col" style="text-align:left">Match</th><th scope="col">Forecast</th><th scope="col" style="text-align:left">After 90 minutes</th><th scope="col" class="wrapok">Chance on result</th><th scope="col">Top pick</th></tr></thead>
        <tbody>${trs}</tbody></table></div>
    </section>` : ''}
    <section class="section" aria-labelledby="hs-h">
      <h2 class="h3" id="hs-h" style="margin-bottom:10px">How the record is scored</h2>
      <div class="prose">
        <p>${EPL ? 'Every match is graded on its result: home win, draw or away win.' : 'Every match is graded on its result after 90 minutes: home win, draw or away win. A playoff match that went to extra time or penalties was level after 90, so it counts as a draw here; who went through is graded separately in the advance calls: right when the side the model favoured to advance went through, however slight the lean. A tie the model split exactly evenly is a toss-up and is not counted either way.'}</p>
        <ul>
          <li><b>Top pick right:</b> the outcome with the highest probability happened. A model can be well calibrated and still miss often, because the favourite in soccer usually has well under a 60% chance. When two outcomes share the highest probability, the match is a toss-up and is left out of this count.</li>
          ${EPL ? '' : '<li><b>Close calls:</b> a 50.3% favourite that goes through counts as a right call, but the Brier score and log loss give it almost no credit, the same as a coin flip. That is why the record leans on those scores rather than on calls.</li>'}
          <li><b>Chance on the result:</b> the average probability the forecast gave to what actually happened.</li>
          <li><b>Brier score:</b> the squared gap between the three probabilities and what happened (1 for the result, 0 for the others), summed and averaged. 0 is perfect; lower is better.</li>
          <li><b>Log loss:</b> minus the log of the probability given to the result, averaged. It punishes confident misses hardest. Lower is better.</li>
          <li><b>Base rates alone:</b> the same scores for a forecast that ignores the teams and always says ${H.base ? `${pct(H.base[0])}% home, ${pct(H.base[1])}% draw, ${pct(H.base[2])}% away` : 'the long-run home, draw and away rates'}. The model should beat it.</li>
          <li><b>Goals error:</b> the average gap between each team's expected goals and the goals it scored, leaving out matches that went past 90 minutes.</li>
        </ul>
        <p>Calibration needs more than a Brier score: the charts group matches the model gave a similar chance and check that it happened about that often.</p>
      </div>
    </section>`;
  }

  /* ------------------------------------------------------------- ratings */
  function viewRatings() {
    const rows = Object.values(D.teams).slice();
    const get = { power: t => t.power, team: t => t.short, xgf: t => t.xgf, xga: t => t.xga, net: t => t.net, pts: t => t.points || 0 };
    rows.sort((a, b) => { const x = get[sort.key](a), y = get[sort.key](b); return (x < y ? -1 : x > y ? 1 : 0) * (sort.desc ? -1 : 1) || a.power - b.power; });
    const maxNet = Math.max(...rows.map(t => Math.abs(t.net)), 0.01);
    const th = (key, label, left) => `<th scope="col"${left ? ' style="text-align:left"' : ''}${sort.key === key ? ` aria-sort="${sort.desc ? 'descending' : 'ascending'}"` : ''}><button type="button" data-sort="${key}">${label}</button></th>`;
    const body = rows.map(t => {
      const w = Math.abs(t.net) / maxNet * 50;
      const n = (t.form || []).length;
      const form = (t.form || []).slice().reverse().map((f, i) => `<span class="${f.res}${i === n - 1 ? ' is-last' : ''}" title="${esc(f.res === 'W' ? 'Won' : f.res === 'L' ? 'Lost' : 'Drew')} ${f.gf}-${f.ga} ${f.ha === 'H' ? 'v' : 'at'} ${esc(f.opp)}${f.pens ? `, ${f.pens[0] > f.pens[1] ? 'won' : 'lost'} ${Math.max(...f.pens)}-${Math.min(...f.pens)} on penalties` : ''}">${f.res}</span>`).join('');
      return `<tr><td>${t.power}</td>
        <td style="text-align:left"><span class="tteam">${crest(t.abbr)}<span>${esc(t.short)} <small>${esc(t.conference || '')}</small></span></span></td>
        <td>${t.w ?? ''}-${t.d ?? ''}-${t.l ?? ''}</td><td>${t.points ?? ''}</td>
        <td>${t.xgf.toFixed(2)}</td><td>${t.xga.toFixed(2)}</td>
        <td><span class="div"><b>${t.net >= 0 ? '+' : '−'}${Math.abs(t.net).toFixed(2)}</b><span class="div__track"><i class="${t.net < 0 ? 'neg' : ''}" style="width:${w}%"></i></span></span></td>
        <td><span class="formrow" aria-label="Last five, oldest first, newest underlined">${form}</span></td></tr>`;
    }).join('');
    return `<section class="section" style="margin-top:36px" aria-labelledby="rat-h">
      <div class="section__head"><h1 class="h2" id="rat-h">Power ratings</h1><p class="cap">Goals a team would be expected to score and concede against an average ${LNAME} side on neutral ground. Data through ${esc(shortDate(D.data_through))}.</p></div>
      <div class="card tscroll"><table>
        <thead><tr>${th('power', 'Rank')}${th('team', 'Team', true)}<th scope="col">W-D-L</th>${th('pts', 'Points')}${th('xgf', 'Goals for')}${th('xga', 'Goals against')}${th('net', 'Net')}<th scope="col">Last five</th></tr></thead>
        <tbody>${body}</tbody></table></div>
    </section>`;
  }

  /* -------------------------------------------------------------- method */
  function calibChart(rows, outcome, title) {
    const pts = rows.filter(r => r.outcome === outcome && r.games >= 20);
    const lo = outcome === 'draw' ? 0.1 : 0, hi = outcome === 'draw' ? 0.4 : 0.9;
    const W = 320, H = 250, L = 38, R = 12, Tp = 10, Bt = 34;
    const x = v => L + (clamp(v, lo, hi) - lo) / (hi - lo) * (W - L - R);
    const y = v => H - Bt - (clamp(v, lo, hi) - lo) / (hi - lo) * (H - Tp - Bt);
    const ticks = outcome === 'draw' ? [0.1, 0.2, 0.3, 0.4] : [0, 0.3, 0.6, 0.9];
    const maxG = Math.max(...pts.map(p => p.games), 1);
    const rowsHtml = pts.map(p => `<tr><td>${pct(p.predicted)}%</td><td>${pct(p.actual)}%</td><td>${p.games}</td></tr>`).join('');
    return `<figure class="card chart" style="margin:0">
      <figcaption class="h3">${title}</figcaption>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${title}: predicted chance against how often it happened">
        ${ticks.map(t => `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"/><text x="${L - 7}" y="${y(t) + 3.5}" text-anchor="end">${pct(t)}%</text><text x="${x(t)}" y="${H - Bt + 16}" text-anchor="middle">${pct(t)}%</text>`).join('')}
        <line class="ref" x1="${x(lo)}" y1="${y(lo)}" x2="${x(hi)}" y2="${y(hi)}"/>
        ${pts.map(p => `<g class="hit" tabindex="0" role="img" aria-label="${pct(p.predicted)}% predicted, ${pct(p.actual)}% happened, ${p.games} matches" data-tip="<b>${pct(p.actual)}% happened</b><br>${pct(p.predicted)}% predicted · ${p.games} matches"><circle cx="${x(p.predicted)}" cy="${y(p.actual)}" r="14" fill="transparent"/><circle class="pt" cx="${x(p.predicted)}" cy="${y(p.actual)}" r="${(4 + 5 * Math.sqrt(p.games / maxG)).toFixed(1)}"/></g>`).join('')}
        <text x="${(L + W - R) / 2}" y="${H - 4}" text-anchor="middle">Predicted</text>
        <text x="11" y="${(Tp + H - Bt) / 2}" text-anchor="middle" transform="rotate(-90 11 ${(Tp + H - Bt) / 2})">Happened</text>
      </svg>
      <details><summary>Show as a table</summary><div class="tscroll"><table><thead><tr><th scope="col">Predicted</th><th scope="col">Happened</th><th scope="col">Matches</th></tr></thead><tbody>${rowsHtml}</tbody></table></div></details>
    </figure>`;
  }
  /* The playoff rules in words, from the season's format. */
  function formatText() {
    const F = FMT(), rs = F.rounds;
    if (!rs.length) return '';
    const per = `The top ${F.per_conference} in each conference qualify.`;
    const parts = rs.map(r => `${r.plural || r.name}: ${r.best_of > 1 ? `best of ${r.best_of}, every game level after 90 minutes ` : 'one game, level after 90 minutes '}${r.tie === 'penalties' ? 'goes straight to penalties' : 'gets 30 minutes of extra time, then penalties'}.`);
    const fin = `${F.final.name}: one game, ${F.final.tie === 'penalties' ? 'straight to penalties if level' : 'extra time then penalties if level'}, hosted by the finalist with the better regular-season record.`;
    const host = F.host === 'points' ? ' The club with the better regular-season record hosts.' : ' The higher seed hosts.';
    return `${per}${host} ${parts.join(' ')} ${fin}${F.provisional ? ' Parts of this format are assumed until the league confirms them.' : ''}`;
  }
  function viewMethod() {
    if (EPL) return viewMethodEPL();
    const cal = D.calibration || [];
    const abl = D.ablation || [];
    const M = D.model, P = M.params || {}, V = D.validation, F = FMT();
    const name = r => r['Unnamed: 0'] || r.index || '';
    const full = abl.find(r => name(r) === 'full model');
    const n2 = x => (x == null ? '–' : (+x).toFixed(2)), n3 = x => (x == null ? '–' : (+x).toFixed(3));
    const labels = { 'full model': 'Full model', 'refit without pressure': 'Refit without the pressure input', 'no pressure (g+)': 'Pressure input switched off', 'no game-state discount': 'No game-state discount', 'goals only (no xG)': 'Goals only, no expected goals', 'xG only (no goals)': 'Expected goals only, no real goals', 'plain Poisson (rho=0)': 'Without the low-score correction' };
    const ablRows = abl.filter(r => labels[name(r)]).map(r => `<tr><td style="text-align:left">${labels[name(r)]}</td><td>${r.log_loss.toFixed(4)}</td><td>${r.brier.toFixed(4)}</td><td>${r.rps.toFixed(4)}</td><td>${pct(r.pred_draw)}%</td></tr>`).join('');
    const ent = full ? -['act_home', 'act_draw', 'act_away'].reduce((a, k) => a + full[k] * Math.log(full[k]), 0) : null;
    const goals = Math.exp(M.mu), homeX = Math.exp(M.home);
    const tb = ((D.rules || {}).tiebreakers || []).map(t => ({ points: 'points', wins: 'wins', goal_diff: 'goal difference', goals_for: 'goals scored' }[t] || t));
    const sections = [
      ['mn-out', 'What the site forecasts', `
        <p>Two kinds of number, each with its own job:</p>
        <ul>
          <li><b>Win, draw, loss after 90 minutes.</b> The core forecast for every match, from both teams' expected goals.</li>
          <li><b>Chances over many matches.</b> Advancing in a playoff tie, making the playoffs, winning the Supporters' Shield or MLS Cup. These come from simulating what is left, ${M.sims.toLocaleString()} times.</li>
        </ul>
        <p>Every match forecast is made before kickoff and locks there; the model makes no forecasts during a match. From the 30th minute or the first goal, whichever comes first, the live panel shows Polymarket's market odds instead, updated every few seconds. Market odds, injuries and lineups are shown on match pages but are not model inputs.</p>`],
      ['mn-ev', 'The evidence', `
        <div class="card tscroll"><table class="wraptable"><thead><tr><th scope="col" style="text-align:left">Input</th><th scope="col" style="text-align:left">Source</th><th scope="col" style="text-align:left">How it is used</th><th scope="col">Weight</th></tr></thead><tbody>
          <tr><td style="text-align:left">Expected goals while level</td><td style="text-align:left">American Soccer Analysis</td><td style="text-align:left">The base of every performance score</td><td>1</td></tr>
          <tr><td style="text-align:left">Expected goals while ahead or behind</td><td style="text-align:left">American Soccer Analysis</td><td style="text-align:left">Discounted: trailing teams pile on weak shots, leading teams sit back</td><td>${n2(P.beta)}</td></tr>
          <tr><td style="text-align:left">Goals scored</td><td style="text-align:left">American Soccer Analysis</td><td style="text-align:left">Blended with expected goals; finishing and goalkeeping are partly skill</td><td>${n2(P.w_goals)}</td></tr>
          <tr><td style="text-align:left">Buildup goals added (g+)</td><td style="text-align:left">American Soccer Analysis</td><td style="text-align:left">Value created passing, dribbling and receiving, per season standard deviation</td><td>${n2(P.w_press)}</td></tr>
          <tr><td style="text-align:left">Match length</td><td style="text-align:left">American Soccer Analysis</td><td style="text-align:left">Performances in extra time scaled back to 95 minutes</td><td>–</td></tr>
          <tr><td style="text-align:left">Home field</td><td style="text-align:left">Fitted, then tracked</td><td style="text-align:left">Added to the home side's expected goals; drifts with results</td><td>×${homeX.toFixed(2)}</td></tr>
          <tr><td style="text-align:left">Schedule, results, standings</td><td style="text-align:left">ESPN</td><td style="text-align:left">What is left to simulate, and from what table</td><td>–</td></tr>
        </tbody></table></div>
        <p>History: ${M.matches.toLocaleString()} matches over ${M.seasons} seasons, from ${esc(M.first_season)}. Data through ${esc(shortDate(D.data_through))}.</p>`],
      ['mn-perf', 'Rating a performance', `
        <p>After every match each team gets one number in goals: how much it created, as the evidence suggests.</p>
        <div class="eq">xG′ = (xG<sub>level</sub> + β · (xG − xG<sub>level</sub>)) ÷ (0.5 + 0.5β)<br>performance = (1 − w<sub>g</sub>) · xG′ + w<sub>g</sub> · goals + w<sub>p</sub> · z(g+)</div>
        <p>β = ${n3(P.beta)}, w<sub>g</sub> = ${n3(P.w_goals)}, w<sub>p</sub> = ${n3(P.w_press)}. The divisor keeps the game-state discount from shrinking the league's scoring level. z(g+) is the team's buildup goals added, standardised within its season. A performance is never scored below 0.05.</p>`],
      ['mn-rate', 'Ratings and how they move', `
        <p>Every team has an attack rating a and a defence rating d on the log-goals scale. Before a match:</p>
        <div class="eq">λ<sub>home</sub> = exp(μ + h + a<sub>home</sub> − d<sub>away</sub>)<br>λ<sub>away</sub> = exp(μ + a<sub>away</sub> − d<sub>home</sub>)</div>
        <p>After it, both ratings move toward the performance score in proportion to the miss: a<sub>team</sub> += k · (performance − λ) and d<sub>opponent</sub> −= k · (performance − λ), with k = ${n3(P.k)}. That is a gradient step on a Poisson likelihood, so ratings settle where expected goals match what performances say.</p>
        <ul>
          <li><b>League level μ</b> drifts slowly with all misses (rate ${n3(P.mu_rate)}). Today it is ${n3(M.mu)}: about ${goals.toFixed(2)} goals per team per match before home field.</li>
          <li><b>Home edge h</b> started at ${n2(P.home)} and drifts with real goals (rate ${n3(P.home_rate)}), because MLS home sides have won less often than they used to. Today it is ${n3(M.home)}: the home side's expected goals are multiplied by ${homeX.toFixed(2)}.</li>
          <li><b>Between seasons</b> ratings keep ${pct(P.carry)}% of their value and are re-centred. An expansion team starts ${n2(P.exp_pen)} below average in both attack and defence. When a new season's schedule appears before its first result, the carryover is applied straight away.</li>
        </ul>`],
      ['mn-dc', 'From expected goals to a scoreline', `
        <p>The two expected-goal numbers feed a Dixon-Coles scoreline model: independent Poisson goals for each side, with a correction for the four low scores plain Poisson gets wrong.</p>
        <div class="eq">P(x, y) = τ(x, y) · Pois(x; λ<sub>home</sub>) · Pois(y; λ<sub>away</sub>)<br>τ(0,0) = 1 − λ<sub>h</sub>λ<sub>a</sub>ρ · τ(0,1) = 1 + λ<sub>h</sub>ρ · τ(1,0) = 1 + λ<sub>a</sub>ρ · τ(1,1) = 1 − ρ</div>
        <p>ρ = ${n3(P.rho)}. Win, draw and loss are sums over the scoreline grid; the most likely scores on each match page are its largest cells.</p>`],
      ['mn-ko', 'Knockout games', `
        <p>${esc(formatText())}</p>
        <ul>
          <li><b>Extra time</b> is a short match: ${Math.round(M.et_share * 90)} minutes at the 90-minute scoring rates, cut by ${pct(1 - M.et_fatigue)}% for tired legs.</li>
          <li><b>Penalties</b> are treated as even (${pct(M.shootout_home)}% for the home side). Shootout records do not predict well.</li>
          <li><b>Best of three</b> is three such games, the higher seed at home in the first and third. A series under way is priced from its current score.</li>
        </ul>`],
      ['mn-why', 'How a forecast adds up', `
        <p>Every match page splits its pre-match forecast into parts. The expected goals above can be rewritten with three parts on top of the league level μ:</p>
        <div class="eq">log λ<sub>home</sub> = μ + h + s + G<br>log λ<sub>away</sub> = μ + s − G<br>G = ½(a<sub>home</sub> − a<sub>away</sub>) + ½(d<sub>home</sub> − d<sub>away</sub>) · s = ½(a<sub>home</sub> + a<sub>away</sub>) − ½(d<sub>home</sub> + d<sub>away</sub>)</div>
        <p>G is the balance between the sides and s the scoring level of the match-up: how far the two attacks together sit above the two defences together, which raises or lowers both sides' goals by the same factor. The forecast is built up in a fixed order, each step a real state of the model:</p>
        <ul>
          <li><b>Starting point:</b> two average sides on neutral ground. In a one-game tie, or a series that is level, that is an even 50–50, so the page counts from 50 instead of showing it as a row.</li>
          <li><b>Home advantage:</b> h switched on. It depends on nothing about the two clubs, so it is worth the same on every page of the same kind: every league match, every one-game playoff tie, every best of three at the same series score.</li>
          <li><b>Attack and defence:</b> G switched on. A unit of attack gap and a unit of defence gap move the expected goals in exactly the same way, so their effect is split in proportion to the two gaps.</li>
          <li><b>Scoring level:</b> s switched on. More goals mean fewer level games, so the side already ahead gets more from its edge; fewer goals pull the chances together.</li>
        </ul>
        <p>The parts add up exactly to the forecast. League matches are split by win, draw and loss after 90 minutes; knockout games by the chance to advance, extra time and penalties included; a best of three by the chance to win the series from its current score. The split is saved with the forecast and locks with it at kickoff.</p>`],
      ['mn-sim', 'The rest of the season', `
        <p>Each run plays every remaining league match by drawing a scoreline from its Dixon-Coles grid, so goal difference and goals scored move too. The table is ranked by ${tb.join(', then ')}, then a random draw. The top ${F.per_conference} in each conference are seeded into the bracket, which is played out with the knockout rules above. The Supporters' Shield goes to the best overall record.</p>
        <p>Ratings stay at today's values inside a run. Real ratings would move with results, so late-season chances are a little more certain than they should be. ${M.sims.toLocaleString()} runs keep the sampling noise under half a percentage point.</p>`],
      ['mn-fit', 'Fitting and testing', `
        <p>The weights are fit by minimising log loss over walk-forward predictions: each match is predicted from ratings that only know earlier matches. The first season is a burn-in and is not scored.${V ? ` The held-out test fits on ${esc(V.train[0])} to ${esc(V.train[1])} and scores ${esc(V.test[0])} to ${esc(V.test[1])}.` : ''} The parameters used on the site are then refit on every season, and refit again automatically once a new season is complete.</p>
        ${full ? `<div class="card tscroll"><table><thead><tr><th scope="col" style="text-align:left">Held-out matches</th><th scope="col">Log loss</th><th scope="col">Brier</th><th scope="col">RPS</th></tr></thead><tbody>
          <tr><td style="text-align:left">Model, ${full.games.toLocaleString()} matches</td><td>${full.log_loss.toFixed(4)}</td><td>${full.brier.toFixed(4)}</td><td>${full.rps.toFixed(4)}</td></tr>
          ${ent != null ? `<tr><td style="text-align:left">Guessing the long-run home, draw and away rates</td><td>${ent.toFixed(4)}</td><td>–</td><td>–</td></tr>` : ''}
        </tbody></table></div>
        <p>The model predicted ${pct(full.pred_home)}% home wins against ${pct(full.act_home)}% actual, ${pct(full.pred_draw)}% draws against ${pct(full.act_draw)}%, and ${pct(full.pred_away)}% away wins against ${pct(full.act_away)}%. It still leans slightly toward home teams.</p>` : ''}
        <div class="charts">${calibChart(cal, 'home', 'Home wins')}${calibChart(cal, 'draw', 'Draws')}${calibChart(cal, 'away', 'Away wins')}</div>
        ${ablRows ? `<h3 class="h3" style="margin-top:8px">What each input adds</h3>
        <div class="card tscroll"><table><thead><tr><th scope="col" style="text-align:left">Version</th><th scope="col">Log loss</th><th scope="col">Brier</th><th scope="col">RPS</th><th scope="col">Draws predicted</th></tr></thead><tbody>${ablRows}</tbody></table></div>
        <p>Lower is better on the three scores. The pressure input has not clearly improved held-out accuracy, so it carries a small weight and stays under test.</p>` : ''}
        <p>Every graded forecast, published and replayed, is on the <a href="#history">History</a> page.</p>`],
      ['mn-cur', 'Staying current', `
        <ul>
          <li>The schedule, results, standings and lineups are refreshed every 20 minutes; the match history, with expected goals, four times a day.</li>
          <li>A match's forecast keeps updating until kickoff, then locks. The time it was last changed is saved with it.</li>
          <li>During a match the page reads the score and clock straight from the live feed, every 20 seconds, and, from the 30th minute or the first goal, Polymarket's prices every 5 seconds.</li>
          <li>Each refresh is a dated change in the project's public code history, so any number on the site can be traced to the data that made it.</li>
        </ul>`],
      ['mn-unc', 'What remains uncertain', `
        <ul>
          <li>No lineup, injury, travel or fixture-congestion effects in the ratings. A team missing its best players is rated as if it had them.</li>
          <li>Ratings are frozen inside each season simulation, which overstates certainty late in a season.</li>
          <li>Extra time, shootouts and red cards use simple rules, not fitted models.</li>
          <li>The pressure input is still being tested. New playoff formats are entered from league announcements${F.provisional ? ', and parts of the current one are assumed until confirmed' : ''}.</li>
          <li>The held-out test covers a few seasons. The published record on the History page is the real test, and it is young.</li>
        </ul>`],
    ];
    return `<div class="notes-page">
      <div class="section__head" style="margin-top:36px"><h1 class="h2">Model notes</h1><p class="cap">How every number on the site is made, with the values in use today.</p></div>
      <div class="notes-layout">
        <nav class="toc" aria-label="On this page"><ol>${sections.map(([id, t]) => `<li><button type="button" data-jump="${id}">${esc(t)}</button></li>`).join('')}</ol></nav>
        <div class="notes-body">${sections.map(([id, t, body], k) => `<section class="nsec" id="${id}" aria-labelledby="${id}-h"><h2 class="h3" id="${id}-h"><span class="nsec__n">${k + 1}</span>${esc(t)}</h2><div class="prose">${body}</div></section>`).join('')}
          <section class="nsec" aria-labelledby="mn-src-h"><h2 class="h3" id="mn-src-h">Sources</h2><div class="prose"><ul>
            <li>Match history, expected goals and goals added: <a href="https://www.americansocceranalysis.com/">American Soccer Analysis</a>, ${esc(M.first_season || '')} onward.</li>
            <li>Schedule, results, standings, lineups and live match state: ESPN.</li>
            <li>Player availability: the league's official player status report, entered by hand before each round.</li>
          </ul></div></section>
        </div>
      </div>
    </div>`;
  }

  /* Model notes for a league season without playoffs (the Premier League). */
  function viewMethodEPL() {
    const cal = D.calibration || [];
    const abl = D.ablation || [];
    const M = D.model, P = M.params || {}, V = D.validation, B = D.benchmark, XM = M.xg || null;
    const name = r => r['Unnamed: 0'] || r.index || '';
    const full = abl.find(r => name(r) === 'full model');
    const n2 = x => (x == null ? '–' : (+x).toFixed(2)), n3 = x => (x == null ? '–' : (+x).toFixed(3));
    const season = x => esc(String(x || '').replace('-', '–'));
    const labels = { 'full model': 'Full model', 'shot counts instead of our xG': 'Shot counts instead of our expected goals', 'goals only (no xG or shots)': 'Goals only: no expected goals, no shots', 'red cards count fully': 'Red-card matches count fully', 'no early-season boost': 'No early-season boost', 'promoted clubs all alike': 'Promoted clubs all start alike', 'plain Poisson (rho=0)': 'Without the low-score correction' };
    const ablRows = abl.filter(r => labels[name(r)]).map(r => `<tr><td style="text-align:left">${labels[name(r)]}</td><td>${r.log_loss.toFixed(4)}</td><td>${r.brier.toFixed(4)}</td><td>${r.rps.toFixed(4)}</td><td>${pct(r.pred_draw)}%</td></tr>`).join('');
    const ent = full ? -['act_home', 'act_draw', 'act_away'].reduce((a, k) => a + full[k] * Math.log(full[k]), 0) : null;
    const goals = Math.exp(M.mu), homeX = Math.exp(M.home);
    const tb = ((D.rules || {}).tiebreakers || []).map(t => ({ points: 'points', wins: 'wins', goal_diff: 'goal difference', goals_for: 'goals scored' }[t] || t));
    const places = PLACES();
    const xgFrom = XM && XM.seasons ? season(XM.seasons[0]) : '2013–14';
    const ex = (XM && XM.examples) || [];
    const sections = [
      ['mn-out', 'What the site forecasts', `
        <p>Two kinds of number, each with its own job:</p>
        <ul>
          <li><b>Win, draw, loss after 90 minutes.</b> The core forecast for every match, from both teams' expected goals.</li>
          <li><b>Chances over the season.</b> ${places.map(x => esc(x.name.toLowerCase())).join(', ')}, projected points and the chance of every final position. These come from playing out the rest of the season ${M.sims.toLocaleString()} times.</li>
        </ul>
        <p>Every match forecast is made before kickoff and locks there; the model makes no forecasts during a match. From the 30th minute or the first goal, whichever comes first, the live panel shows Polymarket's market odds instead, updated every few seconds. Market odds and lineups are shown on match pages but are not model inputs.</p>`],
      ['mn-ev', 'The evidence', `
        <div class="card tscroll"><table class="wraptable"><thead><tr><th scope="col" style="text-align:left">Input</th><th scope="col" style="text-align:left">Source</th><th scope="col" style="text-align:left">How it is used</th><th scope="col">Weight</th></tr></thead><tbody>
          <tr><td style="text-align:left">Expected goals while level</td><td style="text-align:left">Our model, from ESPN's shot-by-shot commentary</td><td style="text-align:left">The base of every performance score from ${xgFrom} on</td><td>1</td></tr>
          <tr><td style="text-align:left">Expected goals while ahead or behind</td><td style="text-align:left">Our model</td><td style="text-align:left">${P.beta >= 0.99 ? 'Counted in full: the fit found no gain from discounting them' : 'Discounted: trailing teams pile on weak shots, leading teams sit back'}</td><td>${n2(P.beta)}</td></tr>
          <tr><td style="text-align:left">Goals scored</td><td style="text-align:left">football-data.co.uk</td><td style="text-align:left">Blended with expected goals; finishing and goalkeeping are partly skill</td><td>${n2(P.w_goals)}</td></tr>
          <tr><td style="text-align:left">Shots on target, other shots, corners</td><td style="text-align:left">football-data.co.uk</td><td style="text-align:left">Stand in for expected goals in older matches. Weights relative to a shot on target</td><td>${n2(P.r_off)}, ${n2(P.r_corner)}</td></tr>
          <tr><td style="text-align:left">Red cards</td><td style="text-align:left">football-data.co.uk</td><td style="text-align:left">A match with a sending-off moves ratings less: ten men play a different game</td><td>${n2(P.red_w)}</td></tr>
          <tr><td style="text-align:left">Last season's Championship goal difference</td><td style="text-align:left">football-data.co.uk</td><td style="text-align:left">Where a promoted club starts</td><td>${n2(P.prom_slope)}</td></tr>
          <tr><td style="text-align:left">Home field</td><td style="text-align:left">Fitted, then tracked</td><td style="text-align:left">Added to the home side's expected goals; follows about the last two seasons of results</td><td>×${homeX.toFixed(2)}</td></tr>
          <tr><td style="text-align:left">Matches without crowds</td><td style="text-align:left">Fixed dates (2020–21)</td><td style="text-align:left">Home edge cut to a share of its usual size</td><td>${n2(P.nofans)}</td></tr>
          <tr><td style="text-align:left">Schedule, results, table</td><td style="text-align:left">ESPN</td><td style="text-align:left">What is left to simulate, and from what table (points deductions included)</td><td>–</td></tr>
        </tbody></table></div>
        <p>History: ${M.matches.toLocaleString()} matches over ${M.seasons} seasons, from ${season(M.first_season)}. Data through ${esc(shortDate(D.data_through))}.</p>`],
      ['mn-xg', 'Our expected goals', `
        <p>No free source has published expected goals for the Premier League since FBref lost its Opta data in January 2026. So the model makes its own, from ESPN's match commentary, which describes every attempt the same way: <i>"left footed shot from outside the box is saved in the bottom right corner. Assisted by …"</i>.</p>
        <p>Each attempt is reduced to where it was taken from (very close range, the six yard box, the centre or side of the box, a difficult angle, outside the box, long range, the penalty spot), foot or header, and how it came about (a through ball, a cross, a corner, another set piece). Direct free kicks and fast breaks are left out: the commentary words those goals differently from the misses, which would give the result away. A logistic regression on those codes gives each attempt's chance of being scored${XM ? `, fit on ${XM.attempts.toLocaleString()} attempts from ${season(XM.seasons[0])} to ${season(XM.seasons[1])}` : ''}. A side's expected goals are the sum.</p>
        ${ex.length ? `<div class="card tscroll"><table><thead><tr><th scope="col" style="text-align:left">Attempt</th><th scope="col">Expected goals</th></tr></thead><tbody>${ex.map(e => `<tr><td style="text-align:left">${esc(e.label)}</td><td>${e.xg.toFixed(2)}</td></tr>`).join('')}</tbody></table></div>` : ''}
        <p>There are no shot co-ordinates, so this is coarser than a data company's xG, but it is built the same way every season. Be clear about what it buys: on the held-out seasons the ratings score about the same with it as with plain shot counts (see what each input adds, below). It is kept because it measures how good the chances were, not just how many there were, and it gives the match pages expected goals for every side.</p>
        <p>The commentary covers every match in one style from ${xgFrom}; older matches, and the odd match whose commentary misses a goal, use shot counts instead. Because the score before every attempt is known, expected goals are also kept for attempts taken while the score was level.</p>`],
      ['mn-perf', 'Rating a performance', `
        <p>After every match each team gets one number in goals: how much it created, as the evidence suggests.</p>
        <div class="eq">xG′ = xG<sub>level</sub> + β · (xG − xG<sub>level</sub>)<br>performance = (1 − w<sub>g</sub>) · xG′ · c + w<sub>g</sub> · goals</div>
        <p>β = ${n3(P.beta)}${P.beta >= 0.99 ? ' (no discount: the fit found none helped)' : ''}, w<sub>g</sub> = ${n3(P.w_goals)}. c turns xG′ into goals: goals per unit of xG′ over roughly the last season of matches, so a drift in how often chances go in is absorbed. In older matches the shot count stands in: on target + ${n2(P.r_off)} × off target + ${n2(P.r_corner)} × corners, turned into goals the same way and blended with goals at weight ${n2(P.w_goals_old)}.</p>`],
      ['mn-rate', 'Ratings and how they move', `
        <p>Every team has an attack rating a and a defence rating d on the log-goals scale. Before a match:</p>
        <div class="eq">λ<sub>home</sub> = exp(μ + h + a<sub>home</sub> − d<sub>away</sub>)<br>λ<sub>away</sub> = exp(μ + a<sub>away</sub> − d<sub>home</sub>)</div>
        <p>After it, both ratings move toward the performance score in proportion to the miss: a<sub>team</sub> += k · (performance − λ) and d<sub>opponent</sub> −= k · (performance − λ), with k = ${n3(P.k)}. That is a gradient step on a Poisson likelihood, so ratings settle where expected goals match what performances say.</p>
        <ul>
          <li><b>League level μ</b> drifts slowly with all misses. Today it is ${n3(M.mu)}: about ${goals.toFixed(2)} goals per team per match before home field.</li>
          <li><b>Home edge h</b> started at ${n2(P.home)} in ${season(M.first_season)} and drifts with real goals (rate ${(+P.home_rate).toFixed(4)}, about two seasons of memory). Today it is ${n3(M.home)}: the home side's expected goals are multiplied by ${homeX.toFixed(2)}. The drift rate is set rather than fit: the fit could not tell a slow drift from this one, and home advantage has been shrinking since 2020. With no crowds (most of 2020–21) it was cut to ${pct(P.nofans)}% of its size.</li>
          <li><b>Early in a season</b> ratings move up to ${pct(P.k_early)}% faster, fading over the first ten matches, because summer transfers make them least certain then.</li>
          <li><b>Between seasons</b> ratings keep ${pct(P.carry)}% of their value and are re-centred. A promoted club starts ${n2(P.prom_pen)} below average in attack and defence, moved by ${n2(P.prom_slope)} for every goal a game its Championship goal difference was above or below a typical promoted side's. When a new season's schedule appears before its first result, this is applied straight away.</li>
        </ul>`],
      ['mn-dc', 'From expected goals to a scoreline', `
        <p>The two expected-goal numbers feed a Dixon-Coles scoreline model: independent Poisson goals for each side, with a correction for the four low scores plain Poisson gets wrong.</p>
        <div class="eq">P(x, y) = τ(x, y) · Pois(x; λ<sub>home</sub>) · Pois(y; λ<sub>away</sub>)<br>τ(0,0) = 1 − λ<sub>h</sub>λ<sub>a</sub>ρ · τ(0,1) = 1 + λ<sub>h</sub>ρ · τ(1,0) = 1 + λ<sub>a</sub>ρ · τ(1,1) = 1 − ρ</div>
        <p>ρ = ${n3(P.rho)}. Win, draw and loss are sums over the scoreline grid; the most likely scores on each match page are its largest cells.</p>`],
      ['mn-why', 'How a forecast adds up', `
        <p>Every match page splits its pre-match forecast into parts. The expected goals above can be rewritten with three parts on top of the league level μ:</p>
        <div class="eq">log λ<sub>home</sub> = μ + h + s + G<br>log λ<sub>away</sub> = μ + s − G<br>G = ½(a<sub>home</sub> − a<sub>away</sub>) + ½(d<sub>home</sub> − d<sub>away</sub>) · s = ½(a<sub>home</sub> + a<sub>away</sub>) − ½(d<sub>home</sub> + d<sub>away</sub>)</div>
        <p>G is the balance between the sides and s the scoring level of the match-up, which raises or lowers both sides' goals by the same factor. The forecast is built up in a fixed order, each step a real state of the model: two average sides on neutral ground, then home advantage, then attack and defence (split in proportion to the two gaps), then the scoring level. The parts add up exactly to the forecast, and the split locks with it at kickoff.</p>`],
      ['mn-sim', 'The rest of the season', `
        <p>Each run plays every remaining league match by drawing a scoreline from its Dixon-Coles grid, so goal difference and goals scored move too. It starts from the league's own table, points deductions included. The final table is ranked by ${tb.join(', then ')}; the rare tie beyond that (head-to-head, then a play-off) is settled at random.</p>
        <p>Ratings are estimates, and clubs change over a season: injuries, the January window, a new manager. So each run first gives every club a random shift in strength (a standard deviation of ${n3(M.sigma)} on the log-goals scale), the spread that made past seasons' projections as uncertain as they turned out to be. ${M.sims.toLocaleString()} runs keep the sampling noise under half a percentage point.</p>
        <ul>${places.map(x => `<li><b>${esc(x.name)}:</b> ${x.from === x.to ? `finish ${ordinalN(x.from)}` : `finish ${ordinalN(x.from)} to ${ordinalN(x.to)}`}.${x.note ? ' ' + esc(x.note) : ''}</li>`).join('')}</ul>`],
      ['mn-fit', 'Fitting and testing', `
        <p>The weights are fit by minimising log loss over walk-forward predictions: each match is predicted from ratings that only know earlier matches. The first season is a burn-in and is not scored.${V ? ` The held-out test fits on ${season(V.train[0])} to ${season(V.train[1])}, with the expected-goals model also fit only on those seasons, and scores ${season(V.test[0])} to ${season(V.test[1])}.` : ''} The parameters used on the site are then refit on every season, and refit again automatically once a new season is complete.</p>
        ${full ? `<div class="card tscroll"><table><thead><tr><th scope="col" style="text-align:left">Held-out matches</th><th scope="col">Log loss</th><th scope="col">Brier</th><th scope="col">RPS</th></tr></thead><tbody>
          <tr><td style="text-align:left">Model, ${full.games.toLocaleString()} matches</td><td>${full.log_loss.toFixed(4)}</td><td>${full.brier.toFixed(4)}</td><td>${full.rps.toFixed(4)}</td></tr>
          ${B ? `<tr><td style="text-align:left">Bookmakers' closing odds, same matches</td><td>${B.market.log_loss.toFixed(4)}</td><td>${B.market.brier.toFixed(4)}</td><td>${B.market.rps.toFixed(4)}</td></tr>` : ''}
          ${ent != null ? `<tr><td style="text-align:left">Guessing the long-run home, draw and away rates</td><td>${ent.toFixed(4)}</td><td>–</td><td>–</td></tr>` : ''}
        </tbody></table></div>
        <p>The closing odds are the hardest benchmark there is: they carry team news, lineups and a lot of money. They are only a yardstick here, never an input. The model predicted ${pct(full.pred_home)}% home wins against ${pct(full.act_home)}% actual, ${pct(full.pred_draw)}% draws against ${pct(full.act_draw)}%, and ${pct(full.pred_away)}% away wins against ${pct(full.act_away)}%.</p>` : ''}
        <div class="charts">${calibChart(cal, 'home', 'Home wins')}${calibChart(cal, 'draw', 'Draws')}${calibChart(cal, 'away', 'Away wins')}</div>
        ${ablRows ? `<h3 class="h3" style="margin-top:8px">What each input adds</h3>
        <div class="card tscroll"><table><thead><tr><th scope="col" style="text-align:left">Version</th><th scope="col">Log loss</th><th scope="col">Brier</th><th scope="col">RPS</th><th scope="col">Draws predicted</th></tr></thead><tbody>${ablRows}</tbody></table></div>
        <p>Lower is better on the three scores. Each row is the fitted model with one piece switched off, scored on the same held-out matches.</p>` : ''}
        <p>Every graded forecast, published and replayed, is on the <a href="#history">History</a> page.</p>`],
      ['mn-cur', 'Staying current', `
        <ul>
          <li>The schedule, results, table and lineups are refreshed every 20 minutes, and every 10 while a match is on; shot-by-shot data for each finished match and the match history four times a day.</li>
          <li>A match's forecast keeps updating until kickoff, then locks. The time it was last changed is saved with it.</li>
          <li>During a match the page reads the score and clock straight from the live feed, every 20 seconds, and, from the 30th minute or the first goal, Polymarket's prices every 5 seconds.</li>
          <li>Each refresh is a dated change in the project's public code history, so any number on the site can be traced to the data that made it.</li>
        </ul>`],
      ['mn-unc', 'What remains uncertain', `
        <ul>
          <li>No lineup, injury or fixture-congestion effects in the ratings. A team missing its best players is rated as if it had them, and European midweeks are not counted.</li>
          <li>Our expected goals know where a shot was taken from only roughly, by zone, not exactly.</li>
          <li>Promoted clubs are the hardest to rate before they play: recent ones have struggled more than their Championship records suggested.</li>
          <li>The held-out test covers a few seasons. The published record on the History page is the real test, and it is young.</li>
        </ul>`],
    ];
    return `<div class="notes-page">
      <div class="section__head" style="margin-top:36px"><h1 class="h2">Model notes</h1><p class="cap">How every number on the Premier League page is made, with the values in use today.</p></div>
      <div class="notes-layout">
        <nav class="toc" aria-label="On this page"><ol>${sections.map(([id, t]) => `<li><button type="button" data-jump="${id}">${esc(t)}</button></li>`).join('')}</ol></nav>
        <div class="notes-body">${sections.map(([id, t, body], k) => `<section class="nsec" id="${id}" aria-labelledby="${id}-h"><h2 class="h3" id="${id}-h"><span class="nsec__n">${k + 1}</span>${esc(t)}</h2><div class="prose">${body}</div></section>`).join('')}
          <section class="nsec" aria-labelledby="mn-src-h"><h2 class="h3" id="mn-src-h">Sources</h2><div class="prose"><ul>
            <li>Results, shots, corners, cards and bookmakers' odds: <a href="https://www.football-data.co.uk/">football-data.co.uk</a>, ${season(M.first_season)} onward.</li>
            <li>Shot-by-shot commentary, schedule, results, the table, lineups and live match state: ESPN.</li>
            <li>Market odds during matches: Polymarket.</li>
          </ul></div></section>
        </div>
      </div>
    </div>`;
  }

  /* ---------------------------------------------------------- match page */
  const DEPTH = p => { p = String(p || '').toUpperCase(); if (p === 'G' || p === 'GK') return 0; if (/^(LB|RB|CD|SW)/.test(p)) return 1; if (/^(LWB|RWB)/.test(p)) return 1.5; if (/^DM/.test(p)) return 2; if (/^CM/.test(p)) return 3; if (/^(LM|RM)/.test(p)) return 3.2; if (/^AM/.test(p)) return 4; if (/^(LF|RF)/.test(p)) return 5; if (/^CF-/.test(p)) return 5.3; if (/^(F|CF|ST|S)/.test(p)) return 5.5; return 3; };
  const LAT = p => { p = String(p || '').toUpperCase(); if (/-L$/.test(p)) return 1; if (/-R$/.test(p)) return 3; if (/^L/.test(p)) return 0; if (/^R/.test(p)) return 4; return 2; };
  function lines(lu) {
    const xi = lu.players.filter(p => p.starter);
    const gk = xi.find(p => DEPTH(p.pos) === 0) || xi[0];
    const out = xi.filter(p => p !== gk).sort((a, b) => DEPTH(a.pos) - DEPTH(b.pos) || a.place - b.place);
    let sizes = String(lu.formation || '').split('-').map(Number).filter(n => n > 0);
    if (sizes.reduce((s, n) => s + n, 0) !== out.length) {
      const groups = {};
      out.forEach(p => { const k = Math.round(DEPTH(p.pos) / 2); (groups[k] = groups[k] || []).push(p); });
      sizes = Object.keys(groups).sort().map(k => groups[k].length);
    }
    const rows = [];
    let i = 0;
    sizes.forEach(n => { rows.push(out.slice(i, i + n).sort((a, b) => LAT(a.pos) - LAT(b.pos) || a.place - b.place)); i += n; });
    return { gk, rows };
  }
  function pitch(v, lus) {
    const sh = shirtPair(v.h, v.a);
    const dots = [];
    const put = (p, u, vv, away) => {
      const c = away ? sh.ac : sh.hc;
      dots.push(`<div class="pl" style="--u:${u.toFixed(3)};--v:${vv.toFixed(3)};--shirt:${c};--shirt-ink:${onColor(c)};--shirt-ring:${away ? sh.ar : sh.hr}"><span class="pl__n">${esc(p.n ?? '')}</span><span class="pl__name">${esc(surname(p))}</span></div>`);
    };
    [['home', false], ['away', true]].forEach(([side, away]) => {
      const lu = lus[side];
      if (!lu) return;
      const { gk, rows } = lines(lu);
      const flipU = u => (away ? 1 - u : u), flipV = x => (away ? 1 - x : x);
      if (gk) put(gk, flipU(0.055), 0.5, away);
      rows.forEach((r, li) => {
        const u = rows.length > 1 ? 0.16 + li * (0.415 - 0.16) / (rows.length - 1) : 0.3;
        r.forEach((p, k) => put(p, flipU(u), flipV(0.1 + 0.8 * (k + 0.5) / r.length), away));
      });
    });
    return `<div class="pitch" role="img" aria-label="Starting lineups on a pitch">
      <svg class="lines lines--h" viewBox="0 0 105 68" preserveAspectRatio="none" aria-hidden="true"><rect x="1" y="1" width="103" height="66"/><line x1="52.5" y1="1" x2="52.5" y2="67"/><ellipse cx="52.5" cy="34" rx="9.15" ry="9.6"/><rect x="1" y="13.85" width="16.5" height="40.3"/><rect x="87.5" y="13.85" width="16.5" height="40.3"/><rect x="1" y="24.85" width="5.5" height="18.3"/><rect x="98.5" y="24.85" width="5.5" height="18.3"/></svg>
      <svg class="lines lines--v" viewBox="0 0 68 105" preserveAspectRatio="none" aria-hidden="true"><rect x="1" y="1" width="66" height="103"/><line x1="1" y1="52.5" x2="67" y2="52.5"/><ellipse cx="34" cy="52.5" rx="9.6" ry="9.15"/><rect x="13.85" y="1" width="40.3" height="16.5"/><rect x="13.85" y="87.5" width="40.3" height="16.5"/><rect x="24.85" y="1" width="18.3" height="5.5"/><rect x="24.85" y="98.5" width="18.3" height="5.5"/></svg>
      ${dots.join('')}
    </div>`;
  }
  function lineupBlock(v) {
    const ex = extra[v.id] || {};
    const lus = { home: (ex.lineups && ex.lineups.home) || v.lineups.home, away: (ex.lineups && ex.lineups.away) || v.lineups.away };
    if (!lus.home && !lus.away) return '';
    const head = (side, t) => `<div><span class="xi-team">${side === 'home' ? crest(t.abbr) : ''}${esc(t.short)}${side === 'away' ? crest(t.abbr) : ''}</span>
        ${t.coach ? `<span class="cap">Head coach: ${esc(t.coach)}</span>` : ''}${lus[side] ? '' : '<span class="cap">Lineup not available yet</span>'}</div>`;
    const bench = side => {
      const lu = lus[side];
      if (!lu) return '<div></div>';
      const b = lu.players.filter(p => !p.starter);
      return `<div><span class="tag tag--muted">${esc(T(v[side]).short)} bench</span><ul>${b.map(p => `<li><b>${esc(p.n ?? '')}</b><span>${esc(p.name)}</span></li>`).join('')}</ul></div>`;
    };
    const both = lus.home && lus.away && lus.home.source !== 'last' && lus.away.source !== 'last';
    return `<section class="card block" aria-labelledby="xi-h">
      <div class="block__head"><h2 class="h3" id="xi-h">${both ? 'Lineups' : 'Projected lineups'}</h2><span class="cap">${both ? 'As announced.' : 'Official lineups replace these about an hour before kickoff.'}</span></div>
      <div class="xi-head">${head('home', v.h)}<span class="xi-mid tag tag--muted">${both ? 'Starting XI' : 'Last starting XI'}</span>${head('away', v.a)}</div>
      ${pitch(v, lus)}
      <details><summary>Benches</summary><div class="bench" style="margin-top:10px">${bench('home')}${bench('away')}</div></details>
    </section>`;
  }

  function feedHTML(v) {
    const ex = extra[v.id];
    const items = ex && ex.feed && ex.feed.length ? ex.feed : v.details.map(d => ({ min: d.min, kind: d.kind, team: d.team, who: d.player }));
    if (!items.length) return '<p class="empty">No goals or cards yet.</p>';
    const label = { goal: 'Goal', pen_goal: 'Penalty scored', own_goal: 'Own goal', yellow: 'Yellow card', red: 'Red card', sub: 'Substitution', mark: '' };
    const ic = { goal: ICON.goal, pen_goal: ICON.goal, own_goal: ICON.goal, yellow: `<span class="card-y">${ICON.card}</span>`, red: `<span class="card-r">${ICON.card}</span>`, sub: ICON.swap, mark: ICON.time };
    return `<ol class="feed">${items.slice().reverse().map(e => `<li><time>${esc(e.min || '')}</time>${ic[e.kind] || ICON.time}<span><b>${esc(e.kind === 'mark' ? e.who : label[e.kind] || '')}</b>${e.kind !== 'mark' && e.who ? ' ' + esc(e.who) : ''}${e.note ? ` <span class="who">${esc(e.note)}</span>` : ''}${e.team ? ` <span class="who">· ${esc(e.team)}</span>` : ''}</span></li>`).join('')}</ol>`;
  }
  /* Match stats: each club's bar grows out from the middle of its own half. Counts are measured
     against the larger of the two, shares (possession) against the whole; a zero draws no bar. */
  function statsHTML(v) {
    const ex = extra[v.id];
    if (!ex || !ex.stats) return '';
    const rows = [['possessionPct', 'Possession', '%'], ['totalShots', 'Shots', ''], ['shotsOnTarget', 'Shots on target', ''], ['wonCorners', 'Corners', ''], ['foulsCommitted', 'Fouls', '']];
    const num = x => { const n = Number(x); return Number.isFinite(n) && n > 0 ? n : 0; };
    const body = rows.filter(r => ex.stats.home[r[0]] != null && ex.stats.away[r[0]] != null).map(([k, lab, unit]) => {
      const h = num(ex.stats.home[k]), a = num(ex.stats.away[k]);
      const scale = unit === '%' ? 100 : Math.max(h, a);
      const w = x => (scale ? Math.min(x / scale, 1) : 0).toFixed(4);
      const lead = h > a ? 'h' : a > h ? 'a' : '';
      const behind = side => (lead && lead !== side ? ' is-behind' : '');
      const val = (x, side) => `<span class="stat__val stat__val--${side}${behind(side)}">${Math.round(x)}${unit}</span>`;
      return `<div class="stat${h || a ? '' : ' is-zero'}" role="group" aria-label="${esc(lab)}: ${esc(v.h.short)} ${Math.round(h)}${unit}, ${esc(v.a.short)} ${Math.round(a)}${unit}">
        ${val(h, 'h')}<span class="stat__lab" aria-hidden="true">${lab}</span>${val(a, 'a')}
        <span class="stat__bars" aria-hidden="true"><span class="stat__track"><i style="--w:${w(h)}"></i></span><span class="stat__track stat__track--away"><i style="--w:${w(a)}"></i></span></span>
      </div>`;
    }).join('');
    return body ? `<div class="stats">${body}</div>` : '';
  }
  /* ------------------------------------------------------- market odds */
  /* The model makes no live forecast. From the 30th minute or the first goal, whichever comes
     first, the live panel shows Polymarket's prices instead, read every few seconds. */
  function marketTime(v) {
    if (['h2', 'ht', 'break', 'et', 'pens'].includes(phase(v))) return true;
    const goals = (v.score[0] || 0) + (v.score[1] || 0);
    return goals > 0 || (parseInt(String(v.clock || ''), 10) || 0) >= 30;
  }
  const MARKET_SOON = 'Market odds powered by Polymarket will be available at the 30th minute or when the first goal is scored.';
  const quotes = {};   // match id -> { kind, p: { home, draw, away }, at } or { err: true }
  /* The prices to read: who advances in a knockout game, otherwise win, draw and loss. */
  function marketTokens(v) {
    const t = (v.market && v.market.tokens) || {};
    if (isKO(v) && t.advance && t.advance.home && t.advance.away) return { kind: 'advance', ids: t.advance };
    if (t.result && t.result.home && t.result.draw && t.result.away) return { kind: 'result', ids: t.result };
    return null;
  }
  /* Whole percentages that add up to 100: the leftover points go to the largest remainders. */
  function wholeShares(ps) {
    const t = ps.reduce((a, b) => a + b, 0) || 1;
    const raw = ps.map(x => x / t * 100), out = raw.map(Math.floor);
    let left = 100 - out.reduce((a, b) => a + b, 0);
    raw.map((x, i) => i).sort((i, j) => (raw[j] - out[j]) - (raw[i] - out[i]) || raw[j] - raw[i])
      .forEach(i => { if (left > 0) { out[i]++; left--; } });
    return out;
  }
  const shareLabel = (w, x) => (w === 0 && x > 0 ? '<1' : w === 100 && x < 1 ? '>99' : String(w));
  const threeBar = (h, d, a, label, key) => {
    const t = h + d + a || 1, f = x => Math.max(x / t, 0.001).toFixed(4);
    return `<div class="bar bar--thin" role="img" aria-label="${esc(label)}"><i class="b-home" data-k="${key}:h" style="flex:${f(h)} 1 0"></i><i class="b-draw" data-k="${key}:d" style="flex:${f(d)} 1 0"></i><i class="b-away" data-k="${key}:a" style="flex:${f(a)} 1 0"></i></div>`;
  };
  function marketOdds(v) {
    const mk = v.market, mt = marketTokens(v), q = quotes[v.id];
    const side = (w, x, lab, cls) => `<div class="advance__side${cls || ''}"><span class="advance__pct">${shareLabel(w, x)}%</span><span class="advance__lab">${esc(lab)}</span></div>`;
    let body = '', note = '';
    if (!mt || !(D.market && D.market.prices)) note = `Prices for this ${isKO(v) ? 'tie' : 'match'} are on Polymarket.`;
    else if (!q || q.err || q.kind !== mt.kind) body = `<p class="pm__wait">${q && q.err ? 'Prices are not available right now. Trying again.' : 'Loading the latest prices…'}</p>`;
    else {
      note = Date.now() - q.at > 60e3 ? `Prices paused. Last read at ${esc(fClock.format(new Date(q.at)))}.` : 'Prices update every few seconds.';
      if (q.kind === 'advance') {
        const t = q.p.home + q.p.away;
        let [h, a] = wholeShares([q.p.home, q.p.away]);
        if (h === a && Math.abs(q.p.home - q.p.away) / t >= 0.001) [h, a] = [(q.p.home / t * 100).toFixed(1), (q.p.away / t * 100).toFixed(1)];
        body = `<div class="advance">${side(h, q.p.home / t, `${v.h.short} ${advTo(v)}`)}<span></span>${side(a, q.p.away / t, `${v.a.short} ${advTo(v)}`)}</div>
          ${twoBar(q.p.home / t, `Market odds ${advTo(v)}: ${v.h.short} ${h}%, ${v.a.short} ${a}%`, v.id + ':pm')}`;
      } else {
        const t = q.p.home + q.p.draw + q.p.away, [h, d, a] = wholeShares([q.p.home, q.p.draw, q.p.away]);
        body = `<div class="advance advance--three">${side(h, q.p.home / t, `${v.h.short} win`)}${side(d, q.p.draw / t, 'Draw', ' advance__side--mid')}${side(a, q.p.away / t, `${v.a.short} win`)}</div>
          ${threeBar(q.p.home, q.p.draw, q.p.away, `Market odds${isKO(v) ? ' after 90 minutes' : ''}: ${v.h.short} ${h}%, draw ${d}%, ${v.a.short} ${a}%`, v.id + ':pm')}`;
        if (isKO(v)) note = 'Result after 90 minutes. ' + note;
      }
    }
    return `<div class="pm" aria-live="off">
        <div class="pm__head"><span class="tag tag--market">Market odds</span><span class="cap">Powered by Polymarket</span></div>
        ${body}
        <div class="pm__foot"><span class="cap">${note}</span><a class="link link--market" href="${esc(mk.url)}" target="_blank" rel="noopener">Open on Polymarket ${ICON.arrow}</a></div>
      </div>`;
  }
  /* Reads the prices for the match on screen while the live panel shows them. A plain-text body
     keeps each read a simple request, with no preflight before it. */
  let mqToken = 0, mqTimer = null;
  async function pollMarket(id, token) {
    if (token === undefined) { token = ++mqToken; clearTimeout(mqTimer); }
    if (token !== mqToken || location.hash.indexOf('match/' + id) < 0) return;
    const m = D.matches.find(x => x.id === id);
    if (!m) return;
    const v = vm(m);
    if (v.state === 'post') return;
    const mt = marketTokens(v), url = D.market && D.market.prices;
    const on = !!(url && mt && v.market.url && isLive(v) && marketTime(v));
    if (on && !document.hidden) {
      let p = null;
      try {
        const keys = Object.keys(mt.ids);
        const r = await fetch(url, { method: 'POST', body: JSON.stringify(keys.map(k => ({ token_id: String(mt.ids[k]) }))), cache: 'no-store' });
        const js = r.ok ? await r.json() : {};
        const got = {};
        keys.forEach(k => { const x = parseFloat(js[mt.ids[k]]); if (Number.isFinite(x) && x >= 0 && x <= 1) got[k] = x; });
        if (Object.keys(got).length === keys.length && Object.values(got).some(x => x > 0)) p = got;
      } catch (err) { /* keep the last prices */ }
      if (token !== mqToken) return;
      if (p) quotes[id] = { kind: mt.kind, p, at: Date.now() };
      else if (!quotes[id] || quotes[id].err) quotes[id] = { err: true };
      rerender();
    }
    mqTimer = setTimeout(() => pollMarket(id, token), on ? 5e3 : 10e3);
  }
  function livePanel(v) {
    const ph = phase(v);
    const mk = v.market && v.market.url ? v.market : null;
    if (ph === 'pre') {
      return `<section class="card block livepanel on-panel" aria-labelledby="live-h">
        <div class="block__head"><h2 class="h3" id="live-h">Live</h2><span class="tag" style="color:var(--on-panel-muted)">Opens at kickoff · ${esc(kick(v.date))}</span></div>
        <p class="empty">From kickoff this panel shows the clock, the score, goals and cards as they happen, and match stats.${mk ? ' ' + MARKET_SOON : ''} The pre-match forecast stays locked above it.</p>
      </section>`;
    }
    const odds = ph === 'post' || !mk ? '' : marketTime(v) ? marketOdds(v) : `<p class="empty">${MARKET_SOON}</p>`;
    return `<section class="card block livepanel on-panel" aria-labelledby="live-h" aria-live="polite" style="${tv(v.home, v.away)}">
      <div class="block__head"><h2 class="h3" id="live-h">${ph === 'post' ? 'Full time' : 'Live'}</h2><span class="tag ${ph === 'post' ? '' : 'tag--live'}" style="${ph === 'post' ? 'color:var(--on-panel-muted)' : 'color:#ff8a93'}">${ph === 'post' ? '' : '<span class="dot"></span>'}${esc(statusLabel(v))}</span></div>
      ${v.preview ? `<p class="empty">Preview with made-up events, to show how this panel works during a match. Not a real match state. <a href="#match/${v.id}" style="color:#ffb596">Exit the preview</a></p>` : ''}
      <div class="scoreline"><span class="scoreline__team"><span class="disc">${crest(v.home, 0, true)}</span>${esc(v.home)}</span>
        <span class="scoreline__score">${v.score[0] ?? 0}<span aria-hidden="true"> – </span>${v.score[1] ?? 0}${v.pens[0] != null ? ` <span class="cap">(${v.pens[0]}–${v.pens[1]} pens)</span>` : ''}</span>
        <span class="scoreline__team">${esc(v.away)}<span class="disc">${crest(v.away, 0, true)}</span></span></div>
      ${odds}
      ${statsHTML(v)}
      ${feedHTML(v)}
    </section>`;
  }
  function marketCard(v) {
    const mk = v.market || {};
    if (!mk.url || v.state === 'post') return '';
    return `<section class="card block market" aria-labelledby="mk-h">
      <div class="block__head"><h2 class="h3" id="mk-h">Market odds</h2><span class="tag tag--market">${esc(mk.provider)}</span></div>
      <p>See what traders are paying on ${isKO(v) ? 'this tie' : 'this match'}. During the match, the live panel shows Polymarket's prices from the 30th minute or the first goal, updated every few seconds.</p>
      <a class="link link--market" href="${esc(mk.url)}" target="_blank" rel="noopener">Open the Polymarket market ${ICON.arrow}</a>
      <p class="cap">Market odds are not an input to the model.</p>
    </section>`;
  }
  function forecastCard(v) {
    const fc = v.fc;
    if (!fc) return `<section class="card block"><h2 class="h3">Forecast</h2><p class="empty">This match was played before the site started publishing forecasts.</p></section>`;
    const pre = v.state === 'pre';
    if (!isKO(v)) {
      return `<section class="card block" aria-labelledby="fc-h" style="${tv(v.home, v.away)}">
      <div class="block__head"><h2 class="h3" id="fc-h">Pre-match forecast</h2><span class="tag ${pre ? 'tag--muted' : 'tag--accent'} stamp">${ICON.lock} ${pre ? 'Locks at kickoff' : 'Locked at kickoff · ' + esc(fClock.format(new Date(v.date)))}</span></div>
      <div class="advance advance--three"><div class="advance__side"><span class="advance__pct">${pct(fc.home_win)}%</span><span class="advance__lab">${esc(v.h.short)} win</span></div><div class="advance__side advance__side--mid"><span class="advance__pct">${pct(fc.draw)}%</span><span class="advance__lab">Draw</span></div><div class="advance__side"><span class="advance__pct">${pct(fc.away_win)}%</span><span class="advance__lab">${esc(v.a.short)} win</span></div></div>
      ${wdlBar(fc.home_win, fc.draw, fc.away_win, v.home, v.away)}
      <dl class="kv" style="margin:0">
        <div><dt>Expected goals</dt><dd>${fc.home_xg.toFixed(2)} – ${fc.away_xg.toFixed(2)}</dd></div>
        <div><dt>Power rank</dt><dd>${v.h.power} v ${v.a.power}</dd></div>
        <div><dt>Data through</dt><dd>${esc(shortDate(fc.data_through))}</dd></div>
      </dl>
      <div><p class="cap" style="margin-bottom:8px">Most likely scores</p><div class="scores">${fc.scores.map(s => `<span><b>${s.h}–${s.a}</b>${pct(s.p)}%</span>`).join('')}</div></div>
    </section>`;
    }
    return `<section class="card block" aria-labelledby="fc-h" style="${tv(v.home, v.away)}">
      <div class="block__head"><h2 class="h3" id="fc-h">Pre-match forecast</h2><span class="tag ${pre ? 'tag--muted' : 'tag--accent'} stamp">${ICON.lock} ${pre ? 'Locks at kickoff' : 'Locked at kickoff · ' + esc(fClock.format(new Date(v.date)))}</span></div>
      <div class="advance"><div class="advance__side"><span class="advance__pct">${pct2(fc.home_advance, fc.away_advance)}%</span><span class="advance__lab">${esc(v.h.short)} ${esc(advTo(v))}</span></div><span></span><div class="advance__side"><span class="advance__pct">${pct2(fc.away_advance, fc.home_advance)}%</span><span class="advance__lab">${esc(v.a.short)} ${esc(advTo(v))}</span></div></div>
      ${twoBar(fc.home_advance, `Chance ${advTo(v)}: ${v.h.short} ${pct2(fc.home_advance, fc.away_advance)}%, ${v.a.short} ${pct2(fc.away_advance, fc.home_advance)}%`, v.id + ':pre')}
      <div><p class="cap" style="margin-bottom:8px">After 90 minutes${fc.extra_time ? ', before extra time and penalties' : ', before penalties'}</p>${wdlBar(fc.home_win, fc.draw, fc.away_win, v.home, v.away)}</div>
      <dl class="kv" style="margin:0">
        <div><dt>Expected goals</dt><dd>${fc.home_xg.toFixed(2)} – ${fc.away_xg.toFixed(2)}</dd></div>
        <div><dt>Power rank</dt><dd>${v.h.power} v ${v.a.power}</dd></div>
        <div><dt>Data through</dt><dd>${esc(shortDate(fc.data_through))}</dd></div>
      </dl>
      <div><p class="cap" style="margin-bottom:8px">Most likely scores after 90 minutes</p><div class="scores">${fc.scores.map(s => `<span><b>${s.h}–${s.a}</b>${pct(s.p)}%</span>`).join('')}</div></div>
    </section>`;
  }
  /* ------------------------------------------- how the forecast adds up */
  /* Rounded shares that land on the rounded totals, so every column adds up on screen. `unit`
     is 100 for whole percentage points, 1000 for tenths. */
  function ledger(base, shares, total, unit = 100) {
    const b = Math.round(base * unit), t = Math.round(total * unit);
    const raw = shares.map(x => x * unit), out = raw.map(x => Math.round(x));
    let diff = t - b - out.reduce((s, x) => s + x, 0);
    for (let guard = 0; diff !== 0 && guard < 20; guard++) {
      const step = Math.sign(diff);
      let k = 0;
      raw.forEach((x, i) => { if ((x - out[i]) * step > (raw[k] - out[k]) * step) k = i; });
      out[k] += step; diff -= step;
    }
    return { b, out, t };
  }
  const WHY_PARTS = [['home', 'Home advantage'], ['attack', 'Attack'], ['defence', 'Defence'], ['scoring', 'Scoring level']];
  function whyCard(v) {
    const w = v.fc && v.fc.why;
    if (!w) return '';
    const fc = v.fc, ko = isKO(v), ser = w.series;
    const totals = ko ? [fc.home_advance, fc.away_advance] : [fc.home_win, fc.draw, fc.away_win];
    const parts = WHY_PARTS.filter(([k]) => w.parts[k]);
    // a tie that would read 50–50 in whole numbers is counted in tenths, like the forecast above it
    const fine = ko && pct2(totals[0], totals[1]).includes('.');
    const unit = fine ? 1000 : 100, num = n => (fine ? (n / 10).toFixed(1) : String(n));
    const step = n => (n > 0 ? `+${num(n)}` : n < 0 ? `−${num(-n)}` : '0');
    const cols = totals.map((t, c) => ledger(w.base[c], parts.map(([k]) => w.parts[k][c]), t, unit));
    const heads = ko ? [v.h.abbr, v.a.abbr] : [v.h.abbr, 'Draw', v.a.abbr];
    const hx = Math.round((w.home_x - 1) * 100);
    const host = ser && ser.first === 'away' ? v.a : v.h;
    let start = `Two average sides on neutral ground, ${w.avg.toFixed(2)} goals each`;
    if (ser) {
      const [a, b] = ser.wins;
      start = a === b ? `Two average sides, series level${a ? ` at ${a}–${b}` : ''}` : `Two average sides, ${esc((a > b ? v.h : v.a).short)} lead the series ${Math.max(a, b)}–${Math.min(a, b)}`;
    }
    const detail = {
      home: `${esc(host.short)} ${ser ? 'host games one and three' : 'at home'}. Home sides score about ${hx}% more.`,
      attack: `Goals a match against an average defence: ${esc(v.h.abbr)} ${w.attack[0].toFixed(2)}, ${esc(v.a.abbr)} ${w.attack[1].toFixed(2)}.`,
      defence: `Goals allowed a match against an average attack: ${esc(v.h.abbr)} ${w.defence[0].toFixed(2)}, ${esc(v.a.abbr)} ${w.defence[1].toFixed(2)}.`,
    };
    if (w.level_x != null) {
      const lx = Math.round((w.level_x - 1) * 100), open = lx > 0;
      const so = !lx ? '' : ko
        ? (Math.abs(w.parts.scoring[0]) < 0.005 ? ' With the sides this even, that changes little.'
          : open ? ' Fewer games end level, which helps the favourite.'
          : ` More games go to ${fc.extra_time && !ser ? 'extra time and penalties' : 'penalties'}, which helps the underdog.`)
        : (open ? ' Draws are less likely.' : ' Draws are more likely.');
      detail.scoring = `${lx ? `These sides make ${Math.abs(lx)}% ${open ? 'more' : 'fewer'} goals than average between them` : 'These sides make an average number of goals between them'}, ${w.goals.toFixed(1)} expected.${so}`;
    }
    // how far a row leans toward the home side (+) or the away side (−); `even` is no lean
    const lean = (d, even) => (ko ? d[0] - even : (d[0] - d[2]) / 2);
    // An even 50–50 start (a one-game tie, or a series that is level) goes without saying: the
    // caption counts from it. A league game's average match and a series lead get a row.
    const evenStart = ko && Math.abs(w.base[0] - w.base[1]) < 0.001;
    const rows = [
      ...(evenStart ? [] : [{ label: 'Starting point', text: start, p: lean(w.base, 0.5), nums: cols.map(c => `${num(c.b)}<small>%</small>`) }]),
      ...parts.map(([k, label], i) => ({ label, text: detail[k], p: lean(w.parts[k], 0), nums: cols.map(c => step(c.out[i])) })),
      { label: 'Forecast', p: lean(totals, 0.5), nums: totals.map((t, c) => `${fine ? num(cols[c].t) : pct(t)}<small>%</small>`), total: true },
    ];
    const scale = Math.max(0.2, ...rows.map(r => Math.abs(r.p)));
    const arrow = p => (Math.abs(p) < 0.005 ? ''
      : `<i class="why__arrow why__arrow--${p > 0 ? 'h' : 'a'}" style="--len:${Math.min(1, Math.abs(p) / scale).toFixed(3)}"></i>`);
    const said = ko ? [v.h.short, v.a.short] : [`${v.h.short} win`, 'draw', `${v.a.short} win`];
    const row = r => `<li class="why__row${r.total ? ' why__row--total' : ''}">
        <b class="why__label">${r.label}</b>
        <span class="why__lane" aria-hidden="true">${arrow(r.p)}</span>
        ${r.nums.map((n, c) => `<span class="why__n"><span class="sr">${esc(said[c])} </span>${n}</span>`).join('')}
        ${r.text ? `<small class="why__text">${r.text}</small>` : ''}
      </li>`;
    const what = (ser ? 'chance to win the series' : ko ? `chance ${advTo(v)}` : 'result after 90 minutes');
    const cap = v.state === 'pre' ? what[0].toUpperCase() + what.slice(1) : `Pre-match ${what}`;
    return `<section class="card block why" aria-labelledby="why-h" style="${tv(v.home, v.away)}">
      <div class="block__head"><h2 class="h3" id="why-h">How the forecast adds up</h2><span class="cap">${cap}, in percentage points${evenStart ? ' from an even <span class="nowrap">50–50</span>' : ''}</span></div>
      <p class="cap why__note">Read down each column. ${evenStart ? 'Start from an even 50–50' : 'Start from two average sides'}, then each row adds or takes away percentage points (+${num(Math.max(...cols[0].out.map(Math.abs), 1))} is ${num(Math.max(...cols[0].out.map(Math.abs), 1))} points more likely) until you reach the forecast at the bottom.</p>
      <div class="why__grid${fine ? ' is-fine' : ''}" style="--cols:${heads.length}">
        <div class="why__row why__row--head" aria-hidden="true">
          <span class="why__label"></span>
          <span class="why__lane why__ends">${crest(v.home)}${crest(v.away)}</span>
          ${heads.map(h => `<span class="why__n">${esc(h)}</span>`).join('')}
        </div>
        <ol class="why__rows">${rows.map(row).join('')}</ol>
      </div>
      <p class="cap why__note">${evenStart ? `The count starts from two average sides on neutral ground, ${w.avg.toFixed(2)} goals each. ` : ''}${EPL ? `Attack and defence ratings come from every ${LNAME} match since ${esc(String(D.model.first_season || '').replace('-', '–'))}: ${D.model.params && D.model.params.w_xg ? 'expected goals, ' : ''}shots, corners and actual goals, with recent matches counting most.` : `Attack and defence ratings come from every MLS match since ${esc(D.model.first_season || '')}: expected goals, actual goals and buildup play, with recent matches counting most.`} Injuries, suspensions and lineups are not in the model.</p>
      <a class="link" href="#method">How the model works ${ICON.arrow}</a>
    </section>`;
  }
  function notesCard(v) {
    const side = s => v.insights.filter(i => i.side === s);
    if (!v.insights.length) return '';
    const col = (s, t) => `<div><div class="side-head">${crest(t.abbr)}${esc(t.short)}</div><ul class="notes">${side(s).map(i => `<li>${esc(i.text)}</li>`).join('')}</ul></div>`;
    return `<section class="card block" aria-labelledby="in-h">
      <div class="block__head"><h2 class="h3" id="in-h">Match notes</h2><span class="cap">${EPL ? `From ${LNAME} matches since ${esc(String(D.model.first_season || '').replace('-', '–'))}.` : `From MLS regular-season and playoff matches since ${esc(D.model.first_season || '')}.`}</span></div>
      <div class="two">${col('home', v.h)}${col('away', v.a)}</div>
    </section>`;
  }
  function availCard(v) {
    if (EPL) return '';                  // no official availability report to read from
    const av = v.availability || {};
    const list = (rows, t) => `<div><div class="side-head">${crest(t.abbr)}${esc(t.short)}</div>${rows.length ? `<ul class="avail">${rows.map(r => `<li><span>${esc(r.player)} <small>${esc(r.reason)}</small></span><b>${esc(r.status)}</b></li>`).join('')}</ul>` : '<p class="cap">No players listed.</p>'}</div>`;
    return `<section class="card block" aria-labelledby="av-h">
      <div class="block__head"><h2 class="h3" id="av-h">Availability</h2><span class="cap">${av.published ? `Official report, updated ${esc(shortDate(av.updated))}.` : ''}</span></div>
      ${av.published ? `<div class="two">${list(av.home, v.h)}${list(av.away, v.a)}</div>` : '<p class="empty">The league’s player status report for this match has not been published yet. It usually arrives the day before.</p>'}
      ${av.url ? `<a class="link" href="${esc(av.url)}" target="_blank" rel="noopener">${esc(av.source || 'Official report')} ${ICON.arrow}</a>` : ''}
    </section>`;
  }
  const RES = { W: 'Win', D: 'Draw', L: 'Loss' };
  /* One past result from a team's side: "Home [score] Away", coloured by how it went for that team. */
  function formLine(t, f, last) {
    const home = f.ha === 'H';
    const names = home ? [t.short, f.opp] : [f.opp, t.short];
    const sc = home ? [f.gf, f.ga] : [f.ga, f.gf];
    const pk = f.pens ? (home ? f.pens : [f.pens[1], f.pens[0]]) : null;
    const so = f.pens ? `, ${f.pens[0] > f.pens[1] ? 'won' : 'lost'} ${Math.max(...f.pens)}–${Math.min(...f.pens)} on penalties` : '';
    const tipText = `${shortDate(f.date)} · ${RES[f.res]}${so}`;
    return `<li class="fm" data-tip="${esc(tipText)}" tabindex="0">
      <span class="fm__t${home ? ' is-me' : ''}">${esc(names[0])}</span>
      <span class="fm__mid"><span class="fm__s ${f.res}${pk ? ' has-pens' : ''}${last ? ' is-last' : ''}">${sc[0]} - ${sc[1]}${pk ? `<small>${pk[0]}–${pk[1]} pens</small>` : ''}</span></span>
      <span class="fm__t${home ? '' : ' is-me'}">${esc(names[1])}</span>
      <span class="sr">${esc(tipText)}${last ? ', most recent' : ''}</span>
    </li>`;
  }
  function formCard(v) {
    const col = t => `<div><div class="side-head">${crest(t.abbr)}${esc(t.short)}</div>
      <ul class="fm-list" aria-label="${esc(t.short)}, last five matches, most recent first">${(t.form || []).map((f, i) => formLine(t, f, i === 0)).join('')}</ul></div>`;
    return `<section class="card block" aria-labelledby="fm-h">
      <div class="block__head"><h2 class="h3" id="fm-h">Team form</h2></div>
      <div class="two">${col(v.h)}${col(v.a)}</div>
    </section>`;
  }
  function viewMatch(id) {
    const m = D.matches.find(x => x.id === id);
    if (!m) return `<section class="section"><h1 class="h2">Match not found</h1><p class="lede" style="margin-top:10px">It may have dropped off the schedule. <a href="#home">Back to all matches</a>.</p></section>`;
    const v = vm(m);
    const pre = v.state === 'pre';
    // two columns on wide screens; one column on narrow ones, in the `order` given here
    const slot = (html, n) => (html ? `<div class="match__slot" style="order:${n}">${html}</div>` : '');
    return `<div class="match">
      <a class="link link--back" href="#home">${ICON.back} All matches</a>
      <h1 class="sr">${esc(v.h.name)} v ${esc(v.a.name)}, ${esc(v.round_name)}</h1>
      ${plate(v, true)}
      <div class="match__grid">
        <div class="match__col">${pre ? slot(forecastCard(v), 1) + slot(livePanel(v), 3) : slot(livePanel(v), 1) + slot(forecastCard(v), 2)}${slot(lineupBlock(v), 4)}</div>
        <div class="match__col">${slot(whyCard(v), pre ? 2 : 3)}${slot(marketCard(v), 5)}${slot(notesCard(v), 6)}${slot(availCard(v), 7)}</div>
      </div>
      ${formCard(v)}
    </div>`;
  }

  /* ------------------------------------------------------------- routing */
  /* Patch `el` to match `html`, keeping nodes that did not change (so bars ease from their old
     values instead of redrawing) and any <details> the reader opened. */
  function morph(a, b) {
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) { a.replaceWith(b); return; }
    if (a.nodeType !== 1) { if (a.nodeValue !== b.nodeValue) a.nodeValue = b.nodeValue; return; }
    if (a.isEqualNode(b)) return;
    for (const { name } of [...a.attributes]) if (!b.hasAttribute(name) && !(name === 'open' && a.nodeName === 'DETAILS')) a.removeAttribute(name);
    for (const { name, value } of [...b.attributes]) if (a.getAttribute(name) !== value) a.setAttribute(name, value);
    morphChildren(a, b);
  }
  function morphChildren(a, b) {
    const ac = [...a.childNodes], bc = [...b.childNodes];
    for (let i = 0; i < Math.max(ac.length, bc.length); i++) {
      if (!ac[i]) a.appendChild(bc[i]);
      else if (!bc[i]) ac[i].remove();
      else morph(ac[i], bc[i]);
    }
  }
  function route() {
    const h = location.hash.replace(/^#/, '') || 'home';
    const [name, arg, flag] = h.split('/');
    let html, nav = 'home', anchor = null;
    if (name === 'match') {
      if (flag === 'preview') startPreview(arg); else stopPreview();
      html = viewMatch(arg);
    } else {
      stopPreview();
      if (name === 'ratings') { html = viewRatings(); nav = 'ratings'; }
      else if (name === 'method') { html = viewMethod(); nav = 'method'; }
      else if (name === 'history') { html = viewHistory(); nav = 'history'; }
      else if (name === 'standings' && (EPL || knockoutPhase())) { html = viewStandings(); nav = 'standings'; }
      else {
        html = viewHome();
        if (['bracket', 'odds', 'standings'].includes(name)) { anchor = name; nav = name; }
      }
    }
    const key = h + '|' + html;
    const changedRoute = !lastRender.startsWith(h + '|');
    if (key !== lastRender) {
      const before = {};
      view.querySelectorAll('[data-k]').forEach(el => { before[el.dataset.k] = el.style.flexGrow; });
      if (!changedRoute && name === 'match') { const t = document.createElement(view.nodeName); t.innerHTML = html; morphChildren(view, t); }
      else view.innerHTML = html;
      lastRender = key; drawWires();
      if (changedRoute) view.querySelectorAll('.scarf').forEach(el => el.classList.add('is-arriving'));
      // bars that carried over ease from their previous value to the new one
      view.querySelectorAll('[data-k]').forEach(el => {
        const was = before[el.dataset.k], now = el.style.flexGrow;
        if (was === undefined || was === now) return;
        el.style.transition = 'none'; el.style.flexGrow = was; void el.offsetWidth;
        el.style.transition = ''; el.style.flexGrow = now;
      });
    }
    document.querySelectorAll('.nav a').forEach(a => { if (a.getAttribute('href') === '#' + nav) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
    if (changedRoute) {
      if (anchor) { const el = document.getElementById(anchor); if (el) el.scrollIntoView(); }
      else window.scrollTo(0, 0);
      if (name === 'match') { loadSummary(arg); pollMarket(arg); }
    }
  }
  const rerender = () => route();

  document.addEventListener('click', e => {
    const s = e.target.closest('[data-sort]');
    if (s) { const k = s.dataset.sort; sort = { key: k, desc: sort.key === k ? !sort.desc : ['xgf', 'net', 'pts'].includes(k) }; rerender(); return; }
    const r = e.target.closest('[data-round]');
    if (r) { roundTab = r.dataset.round; rerender(); return; }
    const hs = e.target.closest('[data-hsrc]');
    if (hs) { hist.src = hs.dataset.hsrc; hist.month = null; rerender(); return; }
    const hm = e.target.closest('[data-hmove]');
    if (hm && !hm.disabled) {
      const opts = [...document.querySelectorAll('[data-hmonth] option')].map(o => o.value);
      const i = opts.indexOf(hist.month) + +hm.dataset.hmove;
      if (i >= 0 && i < opts.length) { hist.month = opts[i]; rerender(); }
      return;
    }
    const j = e.target.closest('[data-jump]');
    if (j) { const el = document.getElementById(j.dataset.jump); if (el) el.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); }
  });
  document.addEventListener('change', e => {
    if (e.target.matches('[data-hteam]')) { hist.team = e.target.value; hist.month = null; rerender(); }
    else if (e.target.matches('[data-hmonth]')) { hist.month = e.target.value; rerender(); }
  });
  const showTip = e => {
    const g = e.target.closest && e.target.closest('[data-tip]');
    if (!g) { tip.classList.remove('on'); return; }
    tip.innerHTML = g.dataset.tip;
    const r = g.getBoundingClientRect();
    tip.style.left = clamp(r.left + r.width / 2 - 100, 8, window.innerWidth - 248) + 'px';
    tip.style.top = Math.max(8, r.top - 58) + 'px';
    tip.classList.add('on');
  };
  document.addEventListener('pointerover', showTip);
  document.addEventListener('focusin', showTip);
  document.addEventListener('focusout', () => tip.classList.remove('on'));
  window.addEventListener('hashchange', route);
  let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(drawWires, 120); });

  /* ---------------------------------------------------------- live feeds */
  const dayKey = ymd => ymd.replace(/-/g, '');
  function absorbScoreboard(json) {
    let changed = false;
    (json.events || []).forEach(e => {
      const m = D.matches.find(x => x.id === e.id);
      if (!m || (live[e.id] && live[e.id].preview)) return;
      const c = e.competitions[0], st = e.status || {}, ty = st.type || {};
      const side = ha => c.competitors.find(t => t.homeAway === ha) || {};
      const H = side('home'), A = side('away');
      const abbrOf = id => (String(id) === String(H.team && H.team.id) ? m.home : m.away);
      const num = t => (ty.state === 'pre' ? null : parseInt(t.score, 10) || 0);
      const next = {
        state: ty.state, statusName: ty.name, clock: st.displayClock, period: st.period,
        score: [num(H), num(A)], pens: [H.shootoutScore ?? null, A.shootoutScore ?? null],
        winner: H.winner ? m.home : A.winner ? m.away : null,
        details: (c.details || []).filter(d => !d.shootout && (d.scoringPlay || d.redCard || d.yellowCard)).map(d => ({
          min: d.clock && d.clock.displayValue, team: abbrOf(d.team && d.team.id),
          kind: d.ownGoal ? 'own_goal' : d.penaltyKick && d.scoringPlay ? 'pen_goal' : d.scoringPlay ? 'goal' : d.redCard ? 'red' : 'yellow',
          player: ((d.athletesInvolved || [])[0] || {}).shortName,
        })),
      };
      if (JSON.stringify(next) !== JSON.stringify(live[e.id])) { live[e.id] = next; changed = true; }
    });
    return changed;
  }
  async function pollScoreboard() {
    const now = Date.now();
    const near = D.matches.filter(m => Math.abs(new Date(m.date) - now) < 30 * 3600e3);
    const days = [...new Set(near.map(m => dayKey(m.day)))];
    let changed = false;
    await Promise.all(days.map(async d => {
      try {
        const r = await fetch(`${ESPN}scoreboard?dates=${d}`, { cache: 'no-store' });
        if (r.ok) changed = absorbScoreboard(await r.json()) || changed;
      } catch (err) { /* feed unavailable: keep the last known state */ }
    }));
    if (changed) rerender();
    const vs = matches();
    const soon = vs.some(v => isLive(v) || (v.state === 'pre' && new Date(v.date) - Date.now() < 20 * 60e3 && new Date(v.date) - Date.now() > -3 * 3600e3));
    const today = vs.some(v => Math.abs(new Date(v.date) - Date.now()) < 6 * 3600e3);
    timers.push(setTimeout(pollScoreboard, document.hidden ? 120e3 : soon ? 20e3 : today ? 90e3 : 600e3));
  }
  function absorbSummary(id, sm) {
    const m = D.matches.find(x => x.id === id);
    if (!m) return;
    const ex = { lineups: {}, stats: null, feed: [] };
    (sm.rosters || []).forEach(r => {
      if (!r.roster || !r.roster.length) return;
      ex.lineups[r.homeAway] = {
        formation: r.formation, source: 'confirmed',
        players: r.roster.map(p => ({
          n: p.jersey, name: (p.athlete || {}).displayName, short: (p.athlete || {}).shortName, pos: (p.position || {}).abbreviation,
          place: +p.formationPlace || 0, starter: !!p.starter, on: !!p.subbedIn && (p.subbedIn.didSub !== false), off: !!p.subbedOut && (p.subbedOut.didSub !== false),
        })),
      };
    });
    const teams = ((sm.boxscore || {}).teams || []);
    if (teams.length === 2 && teams.every(t => (t.statistics || []).length)) {
      const comp = (((sm.header || {}).competitions || [])[0] || {}).competitors || [];
      const homeId = (comp.find(c => c.homeAway === 'home') || {}).id;
      const pick = t => Object.fromEntries(t.statistics.map(s => [s.name, s.displayValue]));
      const hT = teams.find(t => String(t.team.id) === String(homeId)) || teams[0];
      const aT = teams.find(t => t !== hT);
      ex.stats = { home: pick(hT), away: pick(aT) };
    }
    const nameAb = n => (n === T(m.home).name ? m.home : n === T(m.away).name ? m.away : '');
    (sm.keyEvents || []).forEach(k => {
      const ty = (k.type || {}).type || '';
      const who = (k.participants || []).map(p => (p.athlete || {}).displayName).filter(Boolean);
      const base = { min: (k.clock || {}).displayValue, team: nameAb((k.team || {}).displayName) };
      if (k.shootout) return;
      if (k.scoringPlay || /^goal|penalty---scored|own-goal/.test(ty)) ex.feed.push({ ...base, kind: /own/.test(ty) ? 'own_goal' : /penalty/.test(ty) ? 'pen_goal' : 'goal', who: who[0], note: who[1] && !/own|penalty/.test(ty) ? `assist ${who[1]}` : '' });
      else if (/red-card|second-yellow/.test(ty)) ex.feed.push({ ...base, kind: 'red', who: who[0] });
      else if (/yellow-card/.test(ty)) ex.feed.push({ ...base, kind: 'yellow', who: who[0] });
      else if (/substitution/.test(ty)) ex.feed.push({ ...base, kind: 'sub', who: who[0], note: who[1] ? `for ${who[1]}` : '' });
      else if (/kickoff/.test(ty)) ex.feed.push({ min: '', kind: 'mark', who: 'Kick-off' });
      else if (/halftime/.test(ty)) ex.feed.push({ min: base.min, kind: 'mark', who: 'Half-time' });
      else if (/start-2nd-half/.test(ty)) ex.feed.push({ min: '', kind: 'mark', who: 'Second half' });
      else if (/end-regular-time/.test(ty)) ex.feed.push({ min: base.min, kind: 'mark', who: 'End of regulation' });
      else if (/extra-time/.test(ty)) ex.feed.push({ min: base.min, kind: 'mark', who: 'Extra time' });
    });
    if (!Object.keys(ex.lineups).length) delete ex.lineups;
    extra[id] = ex;
  }
  let sumToken = 0;
  async function loadSummary(id, token) {
    if (token === undefined) token = ++sumToken;
    if (token !== sumToken) return;
    const m = D.matches.find(x => x.id === id);
    if (!m || (live[id] && live[id].preview)) return;
    const v = vm(m);
    const until = new Date(m.date) - Date.now();
    const wanted = isLive(v) || (v.state === 'pre' && until < 100 * 60e3) || (v.state === 'post' && !extra[id]);
    if (wanted) {
      try {
        const r = await fetch(`${ESPN}summary?event=${id}`, { cache: 'no-store' });
        if (r.ok) { absorbSummary(id, await r.json()); rerender(); }
      } catch (err) { /* keep what we have */ }
    }
    if (location.hash.indexOf('match/' + id) > -1 && v.state !== 'post') {
      timers.push(setTimeout(() => loadSummary(id, token), isLive(v) ? 30e3 : until < 100 * 60e3 ? 120e3 : 600e3));
    }
  }

  /* Preview of the live view with made-up events, reachable at #match/<id>/preview. */
  let previewId = null;
  function startPreview(id) {
    if (previewId === id) return;
    const m = D.matches.find(x => x.id === id);
    if (!m || m.state !== 'pre') return;
    previewId = id;
    const xi = side => ((m.lineups[side] || {}).players || []).filter(p => p.starter);
    const pick = (side, i) => { const p = xi(side); return p.length ? surname(p[Math.min(p.length - 1, i)]) : 'Player'; };
    live[id] = {
      preview: true, state: 'in', statusName: 'STATUS_SECOND_HALF', clock: "63'", period: 2, score: [1, 0], pens: [null, null], winner: null,
      details: [{ min: "22'", team: m.home, kind: 'goal', player: pick('home', 10) }, { min: "37'", team: m.away, kind: 'yellow', player: pick('away', 5) }],
    };
    extra[id] = {
      stats: { home: { possessionPct: 54, totalShots: 9, shotsOnTarget: 4, wonCorners: 3, foulsCommitted: 8 }, away: { possessionPct: 46, totalShots: 7, shotsOnTarget: 2, wonCorners: 4, foulsCommitted: 11 } },
      feed: [{ min: '', kind: 'mark', who: 'Kick-off' }, { min: "22'", kind: 'goal', team: m.home, who: pick('home', 10), note: `assist ${pick('home', 7)}` },
        { min: "37'", kind: 'yellow', team: m.away, who: pick('away', 5) }, { min: "45'+2'", kind: 'mark', who: 'Half-time' }, { min: '', kind: 'mark', who: 'Second half' },
        { min: "58'", kind: 'sub', team: m.away, who: pick('away', 9), note: `for ${pick('away', 8)}` }],
    };
  }
  function stopPreview() {
    if (!previewId) return;
    delete live[previewId]; delete extra[previewId]; previewId = null;
  }

  /* ---------------------------------------------------------------- boot */
  async function loadData() {
    const r = await fetch(DATA + 'forecast.json?t=' + Math.floor(Date.now() / 60000), { cache: 'no-store' });
    if (!r.ok) throw new Error('forecast ' + r.status);
    return r.json();
  }
  async function refreshData() {
    try {
      const next = await loadData();
      if (next.updated !== D.updated) { D = next; hStale = !!H && !H.failed; if (H && H.failed) H = null; setStamp(); setNav(); rerender(); }
    } catch (err) { /* keep the current data */ }
    timers.push(setTimeout(refreshData, matches().some(isLive) ? 180e3 : 900e3));
  }
  /* Menu items follow the phase of the season. */
  function setNav() {
    const show = { bracket: !!D.bracket, odds: !!(D.odds || []).length, standings: !!Object.keys(D.standings || {}).length };
    document.querySelectorAll('.nav a[data-needs]').forEach(a => { a.hidden = !show[a.dataset.needs]; });
  }
  function setStamp() {
    const el = document.getElementById('stamp');
    if (el) el.textContent = `Updated ${fDay.format(new Date(D.updated))}, ${fClock.format(new Date(D.updated))}`;
  }
  window.MLSForecast = window.OddsEnds = { lines, fieldPair, shirtPair, phase, wholeShares, pct2, topPick };   // for tests
  loadData().then(d => {
    D = d; setStamp(); setNav(); route(); pollScoreboard();
    timers.push(setTimeout(refreshData, 180e3));
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) return;
      timers.forEach(clearTimeout); timers = [];
      pollScoreboard(); refreshData();
      const open = /^#match\/(\d+)/.exec(location.hash);
      if (open) { loadSummary(open[1]); pollMarket(open[1]); }
    });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(drawWires);
  }).catch(() => {
    view.innerHTML = '<section class="section"><h1 class="h2">The forecast could not be loaded</h1><p class="lede" style="margin-top:10px">Check your connection and reload the page.</p></section>';
  });
})();
