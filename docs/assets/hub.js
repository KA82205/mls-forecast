/* Odds & Ends: the front page for every league.

   Reads each league's forecast file and shows the basics side by side: what is coming
   up next across the leagues, the latest results and whether the model called them,
   the Premier League table, and where MLS stands (its tables in the regular season,
   the bracket and MLS Cup in the playoffs, the champion once it is over). Every match
   links to its page in that league's own site, which the tabs at the top right open
   in full. Nothing here names a season, a club or a date: it all comes from the data.

   During a match the score and clock are read from ESPN's public feed every 30 seconds. */
(() => {
  'use strict';

  const LEAGUES = [
    { key: 'epl', name: 'Premier League', tag: 'PL', site: 'premier-league/', data: 'premier-league/data/', espn: 'eng.1' },
    { key: 'mls', name: 'MLS', tag: 'MLS', site: 'mls/', data: 'data/', espn: 'usa.1' },
  ];
  const ESPN = 'https://site.api.espn.com/apis/site/v2/sports/soccer/';
  const NEXT_MAX = 8, RESULTS_MAX = 6;
  const view = document.getElementById('view');
  let state = {};               // league key -> forecast data (or { error })
  let lastHtml = '';

  /* ------------------------------------------------------------ helpers */
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const pct = x => (x == null ? '' : x > 0 && x < 0.005 ? '<1' : x < 1 && x >= 0.995 ? '>99' : String(Math.round(x * 100)));
  const chance = x => (x == null ? '' : x === 0 ? '<span class="nil">–</span>' : `${pct(x)}%`);
  const fDay = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
  const fClock = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
  const fWkd = new Intl.DateTimeFormat(undefined, { weekday: 'short' });
  const fMD = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
  const when = iso => { const d = new Date(iso); return Date.now() - d < 6 * 864e5 ? fWkd.format(d) : fMD.format(d); };
  const fTime = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
  const fStamp = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const localDay = iso => { const d = new Date(iso); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
  const T = (L, ab) => ((state[L.key] || {}).teams || {})[ab] || { abbr: ab, short: ab, name: ab };
  const ARROW = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 11.5l7-7M6 4.5h5.5V10" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const season = s => String(s || '').replace('-', '–');
  // "2027" reads "2027 season"; a name that already says season ("2027 Sprint Season") keeps its own
  const seasonName = s => (/\bseason$/i.test(String(s || '').trim()) ? season(s).trim() : `${season(s)} season`);

  /* Every crest here sits on the dark ground: the club's version for dark backgrounds where ESPN
     has one, the usual one if not (or if that version fails to load). A crest that is still dark
     there (the data marks it) gets the usual version on a small cream disc. */
  const crest = (L, ab, size) => {
    const t = T(L, ab);
    const st = size ? ` style="--s:${size}px"` : '';
    const disc = t.crest_disc && t.logo;
    const src = disc ? t.logo : (t.logo_dark || t.logo);
    const alt = !disc && t.logo_dark && t.logo && t.logo !== t.logo_dark ? t.logo : '';
    if (!src && String(ab || '').length > 4) return `<span class="crest crest--none"${st}></span>`;
    return src
      ? `<img class="crest${disc ? ' crest--disc' : ''}" src="${esc(src)}"${alt ? ` data-alt="${esc(alt)}"` : ''} alt="" width="96" height="96" loading="lazy" decoding="async" data-abbr="${esc(ab)}"${st}>`
      : `<span class="crest crest--fallback"${st}>${esc(ab)}</span>`;
  };
  document.addEventListener('error', e => {
    const el = e.target;
    if (el && el.matches && el.matches('img.crest')) {
      if (el.dataset.alt) { const a = el.dataset.alt; delete el.dataset.alt; el.src = a; return; }
      const s = document.createElement('span');
      s.className = 'crest crest--fallback';
      s.setAttribute('style', el.getAttribute('style') || '');
      s.textContent = el.dataset.abbr || '';
      el.replaceWith(s);
    }
  }, true);

  /* Club colours for the odds bars, chosen the same way as on the league pages. */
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
  const INK_DARK = '#151417', GROUND = '#1e1c21';
  const onColor = hex => (contrast(hex, '#ffffff') >= contrast(hex, INK_DARK) ? '#ffffff' : INK_DARK);
  const mix = (hex, to, k) => '#' + rgb(hex).map((c, i) => Math.round((c + (rgb(to)[i] - c) * k) * 255).toString(16).padStart(2, '0')).join('');
  const hexes = t => [t.color, t.alt].filter(Boolean).map(c => '#' + c.replace('#', '').toLowerCase());
  const gap = (x, y) => { const p = oklab(x), q = oklab(y); return 100 * Math.hypot((p[0] - q[0]) * 0.6, p[1] - q[1], p[2] - q[2]); };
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
  const lift = c => { let x = c; for (let i = 0; i < 14 && contrast(x, GROUND) < 1.8; i++) x = mix(x, '#ffffff', 0.1); return x; };
  const yarn = t => hexes(t).map(x => (contrast(x, GROUND) >= 1.8 ? x : lift(x)));
  const tv = (L, home, away) => {
    const p = pickPair(yarn(T(L, home)), yarn(T(L, away)));
    return `--h:${p.hc};--a:${p.ac};--th:${onColor(p.hc)};--ta:${onColor(p.ac)}`;
  };
  const teamYarn = (L, ab) => yarn(T(L, ab))[0] || '#c2932c';

  /* -------------------------------------------------------------- matches */
  const isLive = v => v.state === 'in';
  const ko = v => !!(v.knockout || (v.forecast && v.forecast.knockout));
  const lgTag = L => `<span class="lgtag lgtag--${L.key}">${esc(L.tag)}</span>`;
  const href = (L, v) => `${L.site}#match/${v.id}`;

  function allMatches() {
    const out = [];
    LEAGUES.forEach(L => ((state[L.key] || {}).matches || []).forEach(v => out.push({ L, v })));
    return out;
  }

  /* One upcoming or live match: league and time, home, three-way bar, away. */
  function nextRow({ L, v }) {
    const fc = v.forecast;
    const p = fc ? [fc.home_win, fc.draw, fc.away_win] : null;
    const live = isLive(v);
    const mid = live
      ? `<span class="fr__score">${v.score[0] ?? 0}<span aria-hidden="true">–</span>${v.score[1] ?? 0}</span>`
      : p ? `<span class="fr__odds"><b>${pct(p[0])}</b><span class="bar bar--mini" role="img" aria-label="${esc(T(L, v.home).short)} ${pct(p[0])}%, draw ${pct(p[1])}%, ${esc(T(L, v.away).short)} ${pct(p[2])}%"><i class="b-home" style="flex:${Math.max(p[0], 0.001).toFixed(4)} 1 0"></i><i class="b-draw" style="flex:${Math.max(p[1], 0.001).toFixed(4)} 1 0"></i><i class="b-away" style="flex:${Math.max(p[2], 0.001).toFixed(4)} 1 0"></i></span><b>${pct(p[2])}</b></span>`
        : '<span class="fr__odds"></span>';
    const when = live ? `<span class="tag tag--live"><span class="dot"></span>${esc(v.clock || 'Live')}</span>`
      : `<span class="fr__time">${esc(fClock.format(new Date(v.date)))}</span>`;
    const note = ko(v) && v.round_name ? `<span class="hub__round">${esc(v.round_name)}</span>` : '';
    return `<a class="fr hub__fr${live ? ' is-live' : ''}" href="${href(L, v)}" style="${tv(L, v.home, v.away)}">
      <span class="fr__when">${lgTag(L)}${when}</span>
      <span class="fr__team">${crest(L, v.home)}<span>${esc(v.home)}</span></span>
      ${mid}
      <span class="fr__team fr__team--away"><span>${esc(v.away)}</span>${crest(L, v.away)}</span>
      ${note}
    </a>`;
  }

  function nextCard() {
    const list = allMatches().filter(({ v }) => v.state === 'in' || (v.state === 'pre' && new Date(v.date) > Date.now() - 4 * 3600e3))
      .sort((a, b) => (isLive(b.v) - isLive(a.v)) || a.v.date.localeCompare(b.v.date)).slice(0, NEXT_MAX);
    const days = [...new Set(list.map(({ v }) => (isLive(v) ? 'live' : localDay(v.date))))];
    const body = list.length ? days.map(d => {
      const rows = list.filter(({ v }) => (isLive(v) ? 'live' : localDay(v.date)) === d);
      const head = d === 'live' ? 'Live now' : fDay.format(new Date(d + 'T12:00:00'));
      return `<div class="fday"><div class="fday__head">${esc(head)}</div>${rows.map(nextRow).join('')}</div>`;
    }).join('') : '<p class="cap hub__empty">No matches scheduled in either league right now.</p>';
    const more = LEAGUES.filter(L => state[L.key] && !state[L.key].error)
      .map(L => `<a class="link" href="${L.site}#home">${esc(L.name)} matches ${ARROW}</a>`).join('');
    return `<section class="card slate hub__next" aria-labelledby="next-h">
      <div class="slate__head"><h2 class="h2" id="next-h">Coming up</h2><span class="cap">Both leagues · your time</span></div>
      ${body}
      <div class="hub__more">${more}</div>
    </section>`;
  }

  /* The model's pick before kickoff, and whether it came in. A league match is graded on the
     result; a knockout tie on who went through. */
  function pick(L, v) {
    const fc = v.forecast;
    if (!fc || v.state !== 'post') return null;
    if (ko(v) && fc.home_advance != null) {
      const home = fc.home_advance >= fc.away_advance;
      const side = home ? v.home : v.away, p = home ? fc.home_advance : fc.away_advance;
      if (Math.abs(fc.home_advance - fc.away_advance) < 0.0005) return { label: 'Toss-up', p: 0.5, right: null };
      return { label: `${side} to go through`, short: side, p, right: v.winner ? v.winner === side : null };
    }
    const P = [fc.home_win, fc.draw, fc.away_win];
    const k = P.indexOf(Math.max(...P));
    const [hg, ag] = v.score || [];
    if (hg == null || ag == null) return null;
    const res = hg > ag ? 0 : hg === ag ? 1 : 2;
    return { short: [v.home, 'Draw', v.away][k], p: P[k], right: k === res };
  }

  function resultRow({ L, v }) {
    const pk = pick(L, v);
    const lost = i => v.winner && v.winner !== (i ? v.away : v.home);
    const pens = v.pens && v.pens[0] != null ? `<small class="rr__pens">${v.pens[0]}–${v.pens[1]} pens</small>` : '';
    const chip = !pk ? '' : `<span class="pick${pk.right === true ? ' is-right' : pk.right === false ? ' is-wrong' : ''}" data-tip="The model's pick before kickoff">${pk.right === true ? '✓' : pk.right === false ? '✗' : ''} ${esc(pk.short || pk.label)} ${pct(pk.p)}%</span>`;
    return `<a class="rr" href="${href(L, v)}">
      <span class="fr__when">${lgTag(L)}<span class="fr__time">${esc(when(v.date))}</span></span>
      <span class="fr__team${lost(0) ? ' is-out' : ''}">${crest(L, v.home)}<span>${esc(v.home)}</span></span>
      <span class="rr__score">${v.score[0] ?? 0}<span aria-hidden="true">–</span>${v.score[1] ?? 0}${pens}</span>
      <span class="fr__team fr__team--away${lost(1) ? ' is-out' : ''}"><span>${esc(v.away)}</span>${crest(L, v.away)}</span>
      ${chip}
    </a>`;
  }

  function resultsCard() {
    const list = allMatches().filter(({ v }) => v.state === 'post' && v.score && v.score[0] != null)
      .sort((a, b) => b.v.date.localeCompare(a.v.date)).slice(0, RESULTS_MAX);
    if (!list.length) return '';
    const graded = list.some(({ L, v }) => { const p = pick(L, v); return p && p.right != null; });
    const picks = list.some(({ L, v }) => pick(L, v));
    return `<section class="card hub__res${picks ? '' : ' hub__res--nopick'}" aria-labelledby="res-h">
      <div class="slate__head"><h2 class="h3" id="res-h">Latest results</h2>${graded ? `<span class="cap"><span class="pick is-right">✓</span> the model's pick came in <span class="pick is-wrong">✗</span> it didn't</span>` : ''}</div>
      ${list.map(resultRow).join('')}
    </section>`;
  }

  /* --------------------------------------------------------- league panels */
  function panelHead(L, sub) {
    return `<div class="lp__head">
      <div><h2 class="h2">${esc(L.name)}</h2><p class="cap">${sub}</p></div>
      <a class="link lp__open" href="${L.site}">Open ${esc(L.name)} ${ARROW}</a>
    </div>`;
  }
  const errorPanel = L => `<section class="card lp lp--${L.key}">${panelHead(L, 'Could not load the forecast just now.')}<p class="cap lp__note">Try again in a minute, or open the league's own page.</p></section>`;

  /* The Premier League (or any league without playoffs): the table, with the season's chances. */
  function tablePanel(L) {
    const D = state[L.key];
    if (!D || D.error) return errorPanel(L);
    const ph = (D.season || {}).phase;
    const order = (D.standings && (D.standings[''] || Object.values(D.standings)[0])) || [];
    if (ph === 'offseason' || !order.length) {
      return `<section class="card lp lp--${L.key}">${panelHead(L, 'Between seasons')}<p class="cap lp__note">The new season's forecast appears once its schedule is out.</p></section>`;
    }
    const od = Object.fromEntries((D.odds || []).map(o => [o.team, o]));
    const proj = (D.odds || []).length > 0;
    const places = ((D.rules || {}).places || []);
    const kind = k => (k === 'relegated' ? 'down' : k === 'champion' ? 'gold' : 'up');
    const heat = (x, k) => (x ? ` class="heat heat--${kind(k)}" style="--p:${Math.sqrt(Math.min(1, x)).toFixed(3)}"` : '');
    const lineAfter = new Set();
    places.forEach(p => { if (p.from === 1 && p.to > 1) lineAfter.add(p.to); if (p.to === order.length && p.from > 1) lineAfter.add(p.from - 1); });
    const rows = order.map((ab, i) => {
      const t = T(L, ab), o = od[ab] || {};
      const champ = ph === 'complete' && i === 0;
      const cells = proj ? `<td class="gtable__proj">${o.proj_pts != null ? Math.round(o.proj_pts) : ''}</td>${places.map(p => `<td${heat(o[p.key], p.key)}>${chance(o[p.key])}</td>`).join('')}` : '';
      return `<tr class="${lineAfter.has(i + 1) ? 'is-line' : ''}${champ ? ' is-champ' : ''}"><td>${i + 1}</td>
        <td class="gtable__club"><span class="tteam">${crest(L, ab)}<span>${esc(t.short)}</span></span></td>
        <td>${t.played}</td><td><b>${t.points}</b></td>${cells}</tr>`;
    }).join('');
    const left = (D.season || {}).league_left;
    const sub = `${esc(seasonName((D.season || {}).label))} · ${ph === 'complete' ? 'final table' : ph === 'preseason' ? 'before a ball is kicked' : `${left} matches left`}`;
    const head = `<th scope="col">#</th><th scope="col" class="gtable__club">Club</th><th scope="col">P</th><th scope="col">Pts</th>${proj ? `<th scope="col" class="gtable__proj">Proj.</th>${places.map(p => `<th scope="col">${esc(p.short || p.name)}</th>`).join('')}` : ''}`;
    return `<section class="card lp lp--${L.key}" aria-label="${esc(L.name)}">
      ${panelHead(L, sub)}
      <div class="tscroll"><table class="gtable"><caption class="sr">${esc(L.name)} table${proj ? ', with each club\'s projected points and chances' : ''}</caption>
        <thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>
      ${proj ? `<p class="cap lp__note">Projected points and chances from ${D.model.sims.toLocaleString()} simulations of the rest of the season.</p>` : ''}
    </section>`;
  }

  /* MLS: conference tables in the regular season, the bracket's end in the playoffs, the champion after. */
  function mlsPanel(L) {
    const D = state[L.key];
    if (!D || D.error) return errorPanel(L);
    const ph = (D.season || {}).phase;
    const lbl = esc(season((D.season || {}).label));
    const fmt = D.format || {};
    const finalKey = (fmt.final || {}).key || 'Final';
    const finalName = (fmt.final || {}).name || 'MLS Cup';
    const F0 = (D.bracket || {})[finalKey];
    const fin = Array.isArray(F0) ? F0[0] : F0;            // the final is one tie
    const od = Object.fromEntries((D.odds || []).map(o => [o.team, o]));
    const confs = Object.keys(D.standings || {}).filter(Boolean);

    if (ph === 'complete' || ((ph === 'offseason') && fin && fin.winner)) {
      if (!fin || !fin.winner) return `<section class="card lp lp--${L.key}">${panelHead(L, `${lbl} · season over`)}</section>`;
      const g = (fin.games || [])[fin.games.length - 1] || {};
      const t = T(L, fin.winner);
      const other = fin.teams.find(x => x !== fin.winner);
      const sc = g.score && g.score[0] != null ? (g.home === fin.winner ? g.score : [g.score[1], g.score[0]]) : null;
      const pens = g.pens && g.pens[0] != null ? (g.home === fin.winner ? g.pens : [g.pens[1], g.pens[0]]) : null;
      return `<section class="card lp lp--${L.key}" aria-label="${esc(L.name)}">
        ${panelHead(L, `${lbl} · season over`)}
        <div class="champ" style="--t:${teamYarn(L, fin.winner)}">
          ${crest(L, fin.winner, 72)}
          <div><span class="tag tag--accent">${lbl} ${esc(finalName)} champions</span><b class="champ__name">${esc(t.name || t.short)}</b>
          ${sc ? `<span class="cap">Beat ${esc(T(L, other).short)} ${sc[0]}–${sc[1]}${pens ? `, ${pens[0]}–${pens[1]} on penalties` : ''} in the final.</span>` : ''}</div>
        </div>
        <a class="link lp__open2" href="${L.site}#bracket">The whole bracket ${ARROW}</a>
      </section>`;
    }

    if (ph === 'playoffs') {
      const ready = fin && fin.teams && fin.teams.every(Boolean);
      const v = ready ? (D.matches || []).find(m => m.round === finalKey && !m.winner) || (D.matches || []).find(m => m.round === finalKey) : null;
      let top = '';
      if (ready) {
        const [a, b] = fin.teams;
        const pa = od[a] ? od[a].champion : (fin.prob || [])[0], pb = od[b] ? od[b].champion : (fin.prob || [])[1];
        const fc = v && v.forecast;
        const when = v ? `${fDay.format(new Date(v.date))} · ${fTime.format(new Date(v.date))}${v.venue ? ' · ' + esc(v.venue) : ''}` : '';
        top = `<div class="hcup" style="${tv(L, a, b)}">
          <div class="hcup__top"><span class="tag tag--accent">${esc(finalName)}</span><span class="cap">${when}</span></div>
          ${[[a, pa], [b, pb]].map(([x, px]) => `<div class="hcup__team">${crest(L, x, 40)}<b>${esc(T(L, x).short)}</b><span class="hcup__pct">${pct(px)}%</span></div>`).join('')}
          <span class="bar bar--thin" role="img" aria-label="${esc(T(L, a).short)} ${pct(pa)}%, ${esc(T(L, b).short)} ${pct(pb)}% to win the final"><i class="b-home" style="flex:${(pa || 0.001).toFixed(4)} 1 0"></i><i class="b-away" style="flex:${(pb || 0.001).toFixed(4)} 1 0"></i></span>
          <p class="cap">Chance to lift the trophy${fc ? `. After 90 minutes: ${esc(T(L, v.home).short)} ${pct(fc.home_win)}%, draw ${pct(fc.draw)}%, ${esc(T(L, v.away).short)} ${pct(fc.away_win)}%` : ''}.</p>
          ${v ? `<a class="link" href="${href(L, v)}">${isLive(v) ? 'Follow live' : v.state === 'post' ? 'Match page' : 'Full forecast'} ${ARROW}</a>` : ''}
        </div>`;
      } else {
        const alive = (D.odds || []).filter(o => o.alive).sort((x, y) => y.champion - x.champion).slice(0, 8);
        const best = Math.max(...alive.map(o => o.champion), 0.01);
        top = `<div class="lp__sub"><h3 class="h3">Still alive</h3>
          <table class="gtable gtable--plain"><thead><tr><th scope="col" class="gtable__club">Club</th><th scope="col">Win the Cup</th></tr></thead><tbody>
          ${alive.map(o => `<tr><td class="gtable__club"><span class="tteam">${crest(L, o.team)}<span>${esc(T(L, o.team).short)} <small>${esc(o.conference || '')}</small></span></span></td>
            <td><span class="cellbar"><b>${chance(o.champion)}</b><span class="cellbar__t"><i style="width:${Math.max(2, o.champion / best * 100)}%;--t:${teamYarn(L, o.team)}"></i></span></span></td></tr>`).join('')}
          </tbody></table></div>`;
      }
      // the latest finished round: each tie's result
      const rounds = (fmt.rounds || []).map(r => r.key);
      let done = null;
      for (const key of rounds.slice().reverse()) {
        const ties = confs.flatMap(c => ((D.bracket || {})[c] || {})[key] || []).filter(t => t.winner);
        if (ties.length) { done = { key, ties }; break; }
      }
      const rname = done ? ((fmt.rounds || []).find(r => r.key === done.key) || {}).plural || done.key : '';
      const tieRow = t => {
        const g = (t.games || [])[t.games.length - 1] || {};
        const agg = t.best_of > 1 ? `${t.wins[0]}–${t.wins[1]} in games` : `${t.agg[0]}–${t.agg[1]}`;
        const conf = confs.find(c => (((D.bracket || {})[c] || {})[done.key] || []).includes(t)) || '';
        return `<div class="tie"><span class="tie__conf">${esc(conf)}</span>
          ${t.teams.map((x, i) => `<span class="tteam${t.winner === x ? '' : ' is-out'}">${crest(L, x)}<span>${esc(T(L, x).short)}</span></span>${i === 0 ? `<span class="tie__score">${esc(agg)}${g.pens && g.pens[0] != null ? '<small> pens</small>' : ''}</span>` : ''}`).join('')}
        </div>`;
      };
      return `<section class="card lp lp--${L.key}" aria-label="${esc(L.name)}">
        ${panelHead(L, `${lbl} · ${esc(fmt.name || 'Playoffs')}`)}
        ${top}
        ${done ? `<div class="lp__sub"><h3 class="h3">${esc(rname)}</h3>${done.ties.map(tieRow).join('')}</div>` : ''}
        <a class="link lp__open2" href="${L.site}#bracket">The whole bracket ${ARROW}</a>
      </section>`;
    }

    if ((ph === 'regular' || ph === 'preseason') && confs.length) {
      const per = fmt.per_conference || 0;
      const proj = (D.odds || []).some(o => o.proj_pts != null);
      const table = c => {
        const order = D.standings[c] || [];
        const rows = order.map((ab, i) => {
          const t = T(L, ab), o = od[ab] || {};
          return `<tr class="${per && i + 1 === per ? 'is-line' : ''}"><td>${i + 1}</td>
            <td class="gtable__club"><span class="tteam">${crest(L, ab)}<span>${esc(t.short)}</span></span></td>
            <td>${t.played}</td><td><b>${t.points}</b></td>
            ${proj ? `<td class="gtable__proj">${o.proj_pts != null ? Math.round(o.proj_pts) : ''}</td>` : ''}
            <td${o.playoffs ? ` class="heat heat--up" style="--p:${Math.sqrt(o.playoffs).toFixed(3)}"` : ''}>${chance(o.playoffs)}</td>
            <td${o.champion ? ` class="heat heat--gold" style="--p:${Math.sqrt(o.champion).toFixed(3)}"` : ''}>${chance(o.champion)}</td></tr>`;
        }).join('');
        return `<div class="tscroll"><table class="gtable"><caption class="gtable__cap">${esc(c)}</caption>
          <thead><tr><th scope="col">#</th><th scope="col" class="gtable__club">Club</th><th scope="col">P</th><th scope="col">Pts</th>${proj ? '<th scope="col" class="gtable__proj">Proj.</th>' : ''}<th scope="col">Playoffs</th><th scope="col">${esc(finalName)}</th></tr></thead>
          <tbody>${rows}</tbody></table></div>`;
      };
      const left = (D.season || {}).league_left;
      return `<section class="card lp lp--${L.key}" aria-label="${esc(L.name)}">
        ${panelHead(L, `${lbl} season · ${ph === 'preseason' ? 'before a ball is kicked' : `${left} matches left`}`)}
        ${confs.map(table).join('')}
        ${per ? `<p class="cap lp__note">The top ${per} in each conference make the playoffs.</p>` : ''}
      </section>`;
    }
    return `<section class="card lp lp--${L.key}">${panelHead(L, 'Between seasons')}<p class="cap lp__note">The new season's forecast appears once its schedule is out.</p></section>`;
  }

  /* --------------------------------------------------------------- render */
  function render() {
    const ready = LEAGUES.some(L => state[L.key] && !state[L.key].error);
    if (!ready) {
      view.innerHTML = '<p class="loading">Could not load the forecasts. Try again in a minute.</p>';
      return;
    }
    const html = `<div class="hub">
      <div class="hub__intro">
        <h1 class="h1">Two leagues.<em>Every match.</em></h1>
        <p class="lede">Win, draw and loss odds for every MLS and Premier League match, and each season played out to the end. Open a league at the top right for everything: match pages, full tables, power ratings and how the model works.</p>
      </div>
      ${nextCard()}
      ${resultsCard()}
      <div class="hub__leagues">${tablePanel(LEAGUES[0])}${mlsPanel(LEAGUES[1])}</div>
    </div>`;
    if (html !== lastHtml) {
      view.innerHTML = html;
      lastHtml = html;
    }
    const stamps = LEAGUES.map(L => (state[L.key] || {}).updated).filter(Boolean).sort();
    const el = document.getElementById('stamp');
    if (el && stamps.length) el.textContent = `Updated ${fStamp.format(new Date(stamps[stamps.length - 1]))}`;
  }

  /* ----------------------------------------------------------------- data */
  async function load() {
    await Promise.all(LEAGUES.map(async L => {
      try {
        const r = await fetch(`${L.data}forecast.json?t=${Math.floor(Date.now() / 60000)}`, { cache: 'no-store' });
        if (!r.ok) throw new Error(r.status);
        const d = await r.json();
        const old = state[L.key];
        // keep live scores read since the last file, until the file catches up
        if (old && old.matches) {
          const live = Object.fromEntries(old.matches.filter(v => v._live).map(v => [v.id, v]));
          (d.matches || []).forEach(v => { const o = live[v.id]; if (o && v.state !== 'post' && o.state !== 'pre') Object.assign(v, { state: o.state, score: o.score, clock: o.clock, _live: true }); });
        }
        state[L.key] = d;
      } catch (e) {
        if (!state[L.key]) state[L.key] = { error: true };
      }
    }));
    render();
  }

  /* While a match is on (or should be), read its score and clock straight from ESPN. */
  async function pollLive() {
    const now = Date.now();
    for (const L of LEAGUES) {
      const D = state[L.key];
      if (!D || !D.matches) continue;
      const due = D.matches.filter(v => v.state === 'in' || (v.state === 'pre' && new Date(v.date).getTime() <= now && now - new Date(v.date).getTime() < 4 * 3600e3));
      if (!due.length) continue;
      const days = [...new Set(due.map(v => v.date.slice(0, 10).replace(/-/g, '')))];
      for (const day of days) {
        try {
          const r = await fetch(`${ESPN}${L.espn}/scoreboard?dates=${day}`, { cache: 'no-store' });
          if (!r.ok) continue;
          const sb = await r.json();
          (sb.events || []).forEach(e => {
            const v = D.matches.find(m => m.id === e.id);
            if (!v) return;
            const comp = (e.competitions || [])[0] || {};
            const side = h => (comp.competitors || []).find(c => c.homeAway === h) || {};
            const st = ((e.status || {}).type || {});
            v.state = st.state || v.state;
            v.score = [Number(side('home').score ?? 0), Number(side('away').score ?? 0)];
            v.clock = st.state === 'in' ? (st.shortDetail || (e.status || {}).displayClock || 'Live') : v.clock;
            if (st.state === 'post') {
              const hw = side('home').winner, aw = side('away').winner;
              v.winner = hw ? v.home : aw ? v.away : null;
            }
            v._live = true;
          });
        } catch (e) { /* the next poll tries again */ }
      }
    }
    render();
  }

  load();
  setInterval(load, 120e3);
  setInterval(pollLive, 30e3);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { load(); pollLive(); } });

  /* Hover notes: the same small tooltip as the league pages. */
  const tip = document.getElementById('tip');
  const showTip = e => {
    const g = e.target.closest && e.target.closest('[data-tip]');
    if (!tip) return;
    if (!g) { tip.classList.remove('on'); return; }
    tip.textContent = g.dataset.tip;
    const r = g.getBoundingClientRect();
    tip.style.left = Math.min(Math.max(8, r.left + r.width / 2 - 100), window.innerWidth - 248) + 'px';
    tip.style.top = Math.max(8, r.top - 58) + 'px';
    tip.classList.add('on');
  };
  document.addEventListener('pointerover', showTip);
  document.addEventListener('focusin', showTip);
  document.addEventListener('focusout', () => tip && tip.classList.remove('on'));
})();
