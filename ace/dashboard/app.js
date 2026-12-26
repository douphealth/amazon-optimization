/* Commission Engine dashboard. Data comes from data.json, its parts (data-<section>.<hash>.json,
   loaded when a view needs them), links.json and queries.json (all built by `python -m ace site`)
   plus one live call to GitHub for the engine's run status. No dependencies.
   Every number on screen comes from those sources; every button is a real link or a real action. */
(() => {
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $("#view"), tip = $("#tip"), drawer = $("#drawer"), scrim = $("#scrim"), palette = $("#palette"), toastEl = $("#toasts");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = new Intl.NumberFormat("en-US");
const num = n => (n == null ? "–" : nf.format(n));
const pct = x => (x == null ? "–" : Math.round(x * 100) + "%");
const signed = n => (n > 0 ? "+" : n < 0 ? "−" : "") + num(Math.abs(n));
const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many || one + "s"}`;
const day = (iso, short) => {
  const m = /(\d{4})-(\d\d)-(\d\d)/.exec(iso || "");
  return m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toLocaleDateString("en-GB", { day: "numeric", month: "short", ...(short ? {} : { year: "numeric" }), timeZone: "UTC" }) : esc(iso || "–");
};
const ago = iso => {
  const s = Math.max(0, (Date.now() - new Date(iso)) / 1000);
  return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
};
/* The automated daily box check writes run=refresh-<date>; an editor rewrite such as refresh-content-<date> is not one. */
const dailyRun = run => /^refresh-\d{4}-\d{2}-\d{2}$/.test(run || "");
const sum = (list, f) => list.reduce((a, x) => a + (f(x) || 0), 0);
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};
/* Toasts: a polite live region. Short notes fade out; progress stays until it ends; errors stay until dismissed. */
function note(html, opt = {}) {
  const el = document.createElement("div");
  let timer;
  const h = {
    set(text, kind = "info") {
      el.className = "toast " + kind;
      const ic = kind === "busy" ? '<span class="spin"></span>' : kind === "good" ? `<svg viewBox="0 0 24 24">${ICON.good}</svg>` : kind === "bad" ? `<svg viewBox="0 0 24 24">${ICON.critical}</svg>` : "";
      el.innerHTML = `${ic ? `<span class="t-ic" aria-hidden="true">${ic}</span>` : ""}<div class="t-tx">${text}</div>${kind === "info" ? "" : `<button type="button" class="t-x" aria-label="Dismiss">${icon("close")}</button>`}`;
      if (!el.isConnected && kind !== "busy") toastEl.append(el);
      clearTimeout(timer);
      if (kind === "info" || kind === "good") timer = setTimeout(h.close, kind === "info" ? 2400 : 15000);
    },
    close() { clearTimeout(timer); el.remove(); },
  };
  el.addEventListener("click", e => { if (e.target.closest(".t-x")) h.close(); });
  toastEl.append(el);
  h.set(html, opt.kind || "info");
  return h;
}
const toast = text => note(esc(text));
async function copy(text, done = "Copied") {
  try { await navigator.clipboard.writeText(text); toast(done); } catch { toast("Copying is blocked in this browser"); }
}

const SEVS = ["critical", "serious", "warning", "info", "good"];
const RANK = Object.fromEntries(SEVS.map((s, i) => [s, i]));
const SEV_LABEL = { critical: "Critical", serious: "Serious", warning: "Warning", info: "Note", good: "OK" };
const ICON = {
  critical: '<path d="M8.3 2h7.4L22 8.3v7.4L15.7 22H8.3L2 15.7V8.3z" fill="currentColor"/><path d="M12 7v6m0 3.5v.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>',
  serious: '<path d="M12 2.5 23 21H1z" fill="currentColor"/><path d="M12 9.5v5m0 3v.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>',
  warning: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="M12 7v6m0 3.5v.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>',
  good: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="m7.5 12.5 3 3 6-6.5" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
  info: '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 11v6m0-9.5v.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
};
const LINE = {
  money: '<circle cx="12" cy="12" r="9"/><path d="M12 6v12m3-9H10a2 2 0 0 0 0 4h4a2 2 0 0 1 0 4H9"/>',
  overview: '<path d="M4 13h6V4H4zm10 7h6v-9h-6zM4 20h6v-4H4zM14 4v4h6V4z"/>',
  queue: '<path d="M4 6h16M4 12h10M4 18h6"/><path d="m16 16 2.5 2.5L22 14"/>',
  findings: '<path d="M5 21V4h11l-1.5 4L16 12H5"/>',
  pages: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
  activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  notes: '<path d="M5 4h14v16H5z"/><path d="M9 8h6M9 12h6M9 16h3"/>',
  controls: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  site: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
  ext: '<path d="M14 5h5v5M19 5l-8 8M11 7H6v11h11v-5"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  play: '<path d="M7 5v14l12-7z"/>',
  bolt: '<path d="M13 3 5 14h6l-1 7 8-11h-6z"/>',
  dot: '<circle cx="12" cy="12" r="3.5" fill="currentColor" stroke="none"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  down: '<path d="M12 4v12m0 0-5-5m5 5 5-5M5 20h14"/>',
  theme: '<path d="M12 3a9 9 0 1 0 9 9A7 7 0 0 1 12 3z"/>',
  command: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/>',
  results: '<path d="M4 20V11m6 9V5m6 15v-6m5 6H3"/>',
  today: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  send: '<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
};
const icon = (name, cls = "") => `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${LINE[name] || LINE.dot}</svg>`;
const status = (sev, text) => `<span class="st ${sev}"><svg viewBox="0 0 24 24" aria-hidden="true">${ICON[sev] || ICON.info}</svg>${esc(text ?? SEV_LABEL[sev])}</span>`;
const ext = (href, text, cls = "btn") => `<a class="${cls}" href="${esc(href)}" target="_blank" rel="noopener">${esc(text)}${icon("ext", "ico")}</a>`;
const tipAttr = html => `data-tip="${esc(html)}" tabindex="0"`;

const FIX_LABEL = {
  rel: "Marks Amazon links as sponsored (rel attribute).",
  blocked: "Repoints links that lead to a product marked wrong or gone.",
  box: "Adds a product box near the top of pages that have visitors and a late first link.",
  tags: "Adds or corrects the tracking ID on Amazon links.",
  disclosure: "Adds an affiliate disclosure where one is missing.",
  affiliate_links: "Links the first mention of the owner's other affiliate programs (data/affiliates/programs.yaml), at most 3 programs per post, and adds a general affiliate statement where none is visible.",
  affiliate_rel: "Marks links to other affiliate programs and networks (ClickBank included) as sponsored (rel attribute).",
};
const GROUPS = [["money", "Costs clicks or commission"], ["indexing", "Indexing"], ["search", "Search appearance"]];

let D, P, QUEUE, FIXED, BY, LINKS, QUERIES, REGRESS = new Map(), RUNS = null;
const CHARTS = {};
let DONE = store.get("ace-queue-done", {});

/* ---------- guards ----------
   D is filled in only after data.json has loaded, so nothing outside a function may read it.
   Every section the build may leave out has an empty default here, and every card is drawn
   through part(): a card that fails shows an inline error instead of blanking the whole view. */
const DEFAULTS = {
  generated: "", previous: null, repository: "", repository_public: null, auto_fix: [], box_min_clicks: 1, schedule: "",
  history: [], trend: {}, coverage_advice: {}, last_run: null, pull_status: null, drafts: {}, boxes: {},
  product_boxes: {}, box_plan: {}, box_blocked: {}, sites: [], cols: [], pages: [], issues: {}, attention: [], fixes: [], submissions: [], notes: [],
  alerts: null, health: null, lift: null, edits: [], edits_total: 0, today_summary: null, downloads: [],
  editorial_review: null, guard: null, experiments: null, vault: null, held_fixes: [], monetization_gaps: null,
  removed_boxes: {}, action_packs: [], last_refresh: null, affiliates: null, intelligence: null, revenue_summary: null,
  parts: {},
};
const SITE_DEFAULTS = {
  domain: "", name: "", pages: 0, ok: 0, with_links: 0, links: 0, early: 0, late: 0, to_fix: 0, ga_clicks: 0, issues: {},
  tags_seen: {}, expected_tags: [], history: [], coverage: {}, ga_sources: [], sitemaps: [], trend: {}, prev: null, ga: null,
  ga_health: null, ga_audit: null, revenue: null, revenue_tags: [], onelink: null, wordpress: true, has_gsc: false, has_bing: false, has_ga: false, google_inspected: 0,
  google_indexed: 0, submitted: 0, weeks: null, boxes_live: 0,
};
/* Fill in what is missing, null or of the wrong shape; keep everything else as the build wrote it. */
function withDefaults(obj, defs) {
  const out = obj && typeof obj === "object" && !Array.isArray(obj) ? obj : {};
  for (const [k, v] of Object.entries(defs)) {
    const have = out[k], wrong = v !== null && have != null && (Array.isArray(v) !== Array.isArray(have) || typeof v !== typeof have);
    if (have === undefined || (have === null && v !== null) || wrong) out[k] = v && typeof v === "object" ? JSON.parse(JSON.stringify(v)) : v;
  }
  return out;
}
function safe(fn, fallback = "") {
  try { return fn(); } catch (e) { console.error(e); return typeof fallback === "function" ? fallback(e) : fallback; }
}
const errorCard = (title, e) => `<section class="card error" role="alert"><div class="bd flush">${status("warning", `${title}: could not be shown`)}<p class="muted small" style="margin-top:6px">${esc((e && e.message) || e)}. The rest of the page is unaffected; rebuilding with <code>python -m ace site</code> usually fixes it.</p></div></section>`;
const part = (title, fn) => safe(fn, e => errorCard(title, e));

/* ---------- lazy parts ----------
   data.json holds what the first screen needs. The big sections are separate files named in D.parts
   ({section: file}); a view that needs one fetches it the first time it opens, as the page drawer does
   with links.json and queries.json. A data.json without "parts" (an older build) holds everything. */
const WORK = ["pages", "edits", "fixes", "lift", "product_boxes", "box_plan", "box_blocked", "affiliates"];
const NEEDS = { findings: ["site_detail", "alert_detail"], overview: [...WORK, "site_detail"], site: [...WORK, "site_detail"], pages: WORK, queue: WORK, activity: WORK, money: [...WORK, "intelligence", "leaders"], notes: ["notes"], results: WORK };
const missing = names => (D && D.parts ? names.filter(n => Object.hasOwn(D.parts, n)) : []);
const LOADING = new Map(), FAILED = new Map();
/* A promise for every named part being in D. Each file is fetched once; a failed one may be tried again. */
function need(names) {
  return Promise.all(missing(names).map(n => {
    if (!LOADING.has(n)) {
      const file = D.parts[n];
      LOADING.set(n, fetch(file)
        .then(r => {
          if (r.status === 404) throw new Error("This report has been replaced by a newer one. Reload the page to see it");
          if (!r.ok) throw new Error(`${file}: HTTP ${r.status}`);
          return r.json();
        })
        .then(value => {
          // intelligence and its leaders arrive in either order; site_detail fills in each site's own fields
          if (n === "leaders") { if (!D.intelligence || typeof D.intelligence !== "object") D.intelligence = {}; D.intelligence.leaders = value; }
          else if (n === "intelligence") { const leaders = D.intelligence?.leaders; D.intelligence = value; if (leaders && value && typeof value === "object") value.leaders = leaders; }
          else if (n === "site_detail") { for (const s of D.sites) if (value && value[s.domain]) Object.assign(s, value[s.domain]); }
          else if (n === "alert_detail") { (D.alerts?.alerts || []).forEach((a, i) => { if (value && value[i]) a.body = value[i]; }); }
          else D[n] = value;
          delete D.parts[n];
          FAILED.delete(n);
          need.fresh = true;
        }, e => { LOADING.delete(n); FAILED.set(n, (e && e.message) || String(e)); throw e; }));
    }
    return LOADING.get(n);
  })).then(() => { if (need.fresh) { need.fresh = false; prepare(D); } });
}
/* Redraw once the parts a view waits for have arrived (or failed). */
const soon = () => {
  if (soon.queued) return;
  soon.queued = true;
  setTimeout(() => { soon.queued = false; if (render.busy) render(); else safe(() => nav(parse())); });
};
const want = names => { render.busy = true; need(names).then(soon, soon); };
function waitCard(names, title) {
  const failed = missing(names).find(n => FAILED.has(n));
  return failed
    ? `<section class="card error" role="alert"><div class="bd flush">${status("warning", `${esc(title)}: could not be loaded`)}<p class="muted small" style="margin-top:6px">${esc(FAILED.get(failed))}.</p><p style="margin-top:10px"><button class="btn sm" type="button" data-retry>Try again</button></p></div></section>`
    : `<section class="card" aria-busy="true"><div class="bd"><p class="loading">Loading ${esc(title.toLowerCase())}…</p></div></section>`;
}
/* A card drawn from lazy parts: a loading card first (and the parts are fetched), the card once they are in. */
const later = (names, title, fn) => {
  if (!missing(names).length) return part(title, fn);
  if (!missing(names).some(n => FAILED.has(n))) want(names);
  return waitCard(names, title);
};

/* ---------- data ---------- */
function prepare(data) {
  D = withDefaults(data, DEFAULTS);
  D.sites = D.sites.map(s => withDefaults(s, SITE_DEFAULTS));
  prepare.siteNames = new Map(D.sites.map(s => [s.domain, s.name]));
  prepare.issueTotals = new Map();
  for (const s of D.sites) for (const [code, n] of Object.entries(s.issues)) prepare.issueTotals.set(code, (prepare.issueTotals.get(code) || 0) + (n || 0));
  if (D.alerts) withDefaults(D.alerts, { generated: "", alerts: [] });
  if (D.health) { withDefaults(D.health, { generated: "", run: {}, did_work: true, breaker_tripped: false, stale_sources: [], creators_calls: 0 }); withDefaults(D.health.run, { workflow: "", event: "", steps: {} }); }
  if (D.lift) withDefaults(D.lift, { generated: "", data_through: {}, edits: [], cohorts: [] });
  // Build once per report. Preserve the first match for duplicate URL/date rows and the newest date.
  prepare.liftByPage = new Map();
  for (const e of D.lift?.edits || []) {
    if (!e || !e.url) continue;
    let entry = prepare.liftByPage.get(e.url);
    if (!entry) { entry = { dates: new Map(), latest: null }; prepare.liftByPage.set(e.url, entry); }
    if (!entry.dates.has(e.date)) entry.dates.set(e.date, e);
    if (!entry.latest || String(e.date).localeCompare(String(entry.latest.date)) > 0) entry.latest = e;
  }
  if (D.affiliates) withDefaults(D.affiliates, { generated: "", checked: "", programs: [], networks: [], pages: {}, mentions: {}, removed_at_render: {} });
  Object.entries(D.issues).forEach(([code, i]) => { const l = String(i.label || code.replace(/_/g, " ")); i.label = l.charAt(0).toUpperCase() + l.slice(1); });
  // A regression edit the owner has since undone (a rollback, restore or box removal recorded after it in the
  // ledger: a later day, or later in the ledger on the same day) no longer flags the page, even when another
  // edit followed the undo. load_edits sorts by date and keeps the ledger's order within a day.
  const UNDO = ["rollback", "restored", "box_removed", "seo_copy_rolled_back"], rows = new Map();
  D.edits.forEach((x, i) => { const k = normUrl(x.url); if (!rows.has(k)) rows.set(k, []); rows.get(k).push({ date: String(x.date || ""), change: x.change, i }); });
  const undone = e => {
    if (e && e.undone) return true;
    const list = rows.get(normUrl(e.url)) || [], day = String(e.date || "");
    const own = Math.max(-1, ...list.filter(r => r.date === day && r.change === e.change).map(r => r.i));
    return list.some(r => UNDO.includes(r.change) && (r.date > day || (r.date === day && (own < 0 || r.i > own))));
  };
  REGRESS = new Map((D.lift ? D.lift.edits : []).filter(e => e && e.status === "regression" && !UNDO.includes(e.change) && !undone(e)).sort((a, b) => String(a.date).localeCompare(String(b.date))).map(e => [e.url, e]));
  P = D.pages.map(row => {
    const p = {};
    D.cols.forEach((c, i) => (p[c] = row[i]));
    p.s = D.sites[p.site];
    p.codes = (p.issues ? p.issues.split(" ") : []).sort((a, b) => RANK[issue(a).severity] - RANK[issue(b).severity]);
    try { const u = new URL(p.url); p.path = u.pathname + u.search; } catch { p.path = p.url; }
    p.sev = Math.min(4, ...p.codes.map(c => RANK[issue(c).severity] ?? 3));
    p.fix = p.codes.some(c => issue(c).to_fix);
    p.search = (p.gclicks || 0) + (p.bclicks || 0);
    p.visits = Math.max(p.sessions || 0, p.search);
    p.indexed = p.gverdict === "PASS";
    return p;
  });
  BY = new Map(P.map(p => [p.url, p]));
  // An address that now redirects has no search clicks or links of its own to lose: not a page to repair.
  for (const p of P) if (p.codes.includes("redirects")) REGRESS.delete(p.url);
  // A page whose search clicks fell after an edit goes back on the queue, at the top, even if the engine fixed it.
  QUEUE = P.filter(p => p.score > 0 || REGRESS.has(p.url)).sort((a, b) => REGRESS.has(b.url) - REGRESS.has(a.url) || b.score - a.score);
  FIXED = buildFixed(D.fixes, D.edits);
  D.sites.forEach(s => { s.worst = 4; });
  for (const p of P) if (p.s && p.fix) p.s.worst = Math.min(p.s.worst, p.sev);
}
const issue = code => D.issues[code] || { label: code.replace(/_/g, " "), severity: "info", action: "", group: "search" };
const gh = path => (D.repository ? `https://github.com/${D.repository}${path}` : "");
const slugOf = p => { try { return new URL(p.url).pathname.replace(/^\/|\/$/g, "").replace(/\//g, "__") || "home"; } catch { return "home"; } };
const FIX_CHANGES = new Set(["box_added", "box_updated", "rel_added", "disclosure_added", "blocked_repointed", "affiliate_link_added", "affiliate_rel_added", "affiliate_link_removed"]);
const normUrl = u => { try { const x = new URL(u); return x.host.toLowerCase().replace(/^www\./, "") + x.pathname.replace(/\/+$/, ""); } catch { return u; } };
/* Pages the engine changed: the fix logs, plus the edit ledger (it also records the daily box refresh).
   A page whose newest ledger row (by date, then ledger order) is a rollback made on or after a change
   is no longer fixed: the rollback undid it. */
function buildFixed(fixes, edits) {
  const newest = new Map();
  edits.forEach(e => { const k = normUrl(e.url), n = newest.get(k); if (!n || e.date >= n.date) newest.set(k, e); });
  const rolledBack = (url, date) => { const n = newest.get(normUrl(url)); return !!n && n.change === "rollback" && n.date >= (date || ""); };
  const fixed = new Map(fixes.filter(f => !rolledBack(f.url, f.date)).map(f => [f.url, f]));
  edits.filter(e => FIX_CHANGES.has(e.change) && !fixed.has(e.url) && !rolledBack(e.url, e.date)).forEach(e =>
    fixed.set(e.url, { url: e.url, site: e.site, status: "fixed", changes: e.change + (e.asins ? " | " + e.asins : ""), date: e.date, source: "ledger" }));
  return fixed;
}
// A fix-log row that only took the engine's box down (site.all_fixes: every product gone, or the plan
// withdrew it) is the page's newest change but no fix: its gap is open again.
const TAKEN_DOWN = "box_taken_down";
// The fixer's own status of a fix row, i.e. whether the save showed on the live page (a taken-down box keeps it in saved_status).
const savedStatus = f => f.saved_status || f.status;
// A later crawl showing an actionable issue is stronger evidence than an old successful save.
const engineFixed = p => { const f = FIXED.get(p.url); return Boolean(f && f.status === "fixed" && !REGRESS.has(p.url) && !(f.date && D.generated > f.date && p.codes.some(c => issue(c).to_fix))); };
// A manual completion is evidence for one report and one observed regression, not a permanent exemption.
const regressionStamp = p => {
  const e = REGRESS.get(p.url);
  return e ? [e.date || "", e.change || ""].join("|") : "";
};
const manualDone = p => {
  if (API.controlStore && (!API.taskReady || taskReport !== D.generated)) return false;
  const v = DONE[p.url], stamp = regressionStamp(p);
  return typeof v === "string" ? v === D.generated && !stamp :
    !!v && v.report === D.generated && v.regression === stamp;
};
const handled = p => engineFixed(p) || manualDone(p);

/* How a finding gets resolved on a given site: by the engine, or by hand. */
function handling(code, s) {
  const i = issue(code);
  if (i.severity === "info") return null;
  if (!i.fix) return { cls: "", text: "Manual", why: "The engine does not change this on its own." };
  if (s && !s.wordpress) return { cls: "", text: "Manual", why: "This site is not WordPress, so the engine cannot edit it." };
  if (!i.fix_on) return { cls: "", text: "Automatic fix off", why: `The "${i.fix}" fix exists but is switched off in sites.yaml.` };
  return i.fix === "box"
    ? { cls: "auto", text: "Automatic with visitors", why: `The engine adds a product box once the page has at least ${plural(D.box_min_clicks, "measured visit")}.` }
    : { cls: "auto", text: "Automatic", why: "The engine fixes this on its next run, on sites whose login secret exists." };
}
const handleChip = h => (h ? `<span class="chip ${h.cls}" ${tipAttr(esc(h.why))}>${h.cls ? icon("bolt") : ""}${esc(h.text)}</span>` : "");

/* ---------- routing ---------- */
function parse() {
  const raw = location.hash.replace(/^#\/?/, "") || "command";
  const [path, query = ""] = raw.split("?");
  const [name, ...rest] = path.split("/");
  let arg = "";
  try { arg = decodeURIComponent(rest.join("/")); } catch { /* malformed URL: show the default view */ }
  return { name, arg, q: Object.fromEntries(new URLSearchParams(query)) };
}
const VIEWS = { command, today, money, overview, site, pages, queue, findings, activity, notes, controls, results };
const NAV = [["command", "Command Center"], ["today", "Today"], ["money", "Monetization"], ["overview", "Overview"], ["queue", "Work queue"], ["findings", "Findings"], ["pages", "Pages"], ["activity", "Activity"], ["notes", "Notes"], ["controls", "Controls"], ["results", "Results"]];
/* Four workspaces hold every view as a sub-tab: [key, label, icon, views]. A view's own address (#/today,
   #/queue, #/site/<domain>...) is unchanged; the workspace is only how the views are grouped. */
const WORKSPACES = [
  ["command", "Command Center", "command", ["command", "today", "overview"]],
  ["opportunities", "Opportunities", "queue", ["queue", "money", "findings", "pages"]],
  ["autopilot", "Autopilot", "bolt", ["controls", "activity"]],
  ["results", "Results", "results", ["results", "notes"]],
];
const SUB_LABEL = { command: "Summary" };
const workspaceOf = name => WORKSPACES.find(w => w[3].includes(name)) || WORKSPACES[0];
const viewLabel = name => SUB_LABEL[name] || (NAV.find(n => n[0] === name) || [, name])[1];
/* Replace a tab list only when it changed, and keep keyboard focus on the tab that had it. */
function paintTabs(el, html) {
  if (el._html === html) return;
  const had = el.contains(document.activeElement) ? document.activeElement.id : "";
  el.innerHTML = html;
  el._html = html;
  if (had) (document.getElementById(had) || $('[aria-selected="true"]', el))?.focus();
}
/* [role=tab] links: the selected one is in the Tab order, the others are reached with the arrow keys. */
const tabLink = (id, href, label, ic, n, selected, focusable) =>
  `<a role="tab" id="${id}" href="#/${esc(href)}" aria-controls="view" aria-selected="${selected}" tabindex="${focusable ? 0 : -1}">${ic ? icon(ic) : ""}<span>${esc(label)}</span>${n != null ? `<span class="count">${num(n)}</span>` : ""}</a>`;

function nav(route) {
  const work = !missing(WORK).length;  // until the pages and the change history are in, their counts are unknown
  const count = { queue: work ? QUEUE.filter(p => !handled(p)).length : null, findings: Object.keys(D.issues).filter(c => issue(c).to_fix && total(c)).length, pages: work ? P.length : null, activity: work ? D.edits.length || D.fixes.length : null };
  const name = Object.hasOwn(VIEWS, route.name) ? route.name : "command";  // an unknown address shows the Command Center
  const ws = workspaceOf(name), inSite = name === "site";
  // One website picker replaces competing navigation links, including on mobile.
  paintTabs($("#nav"), `<div class="ws" id="ws-tabs" role="tablist" aria-label="Workspaces" aria-orientation="horizontal">${WORKSPACES.map(([k, l, ic, views]) =>
      tabLink("ws-" + k, views[0], l, ic, k === "opportunities" ? count.queue : null, k === ws[0], k === ws[0])).join("")}</div>` +
    `<div class="site-picker"><label class="sr-only" for="site-select">Open website</label><select id="site-select"><option value="">All websites (${num(D.sites.length)})</option>${D.sites.map(s => `<option value="${esc(s.domain)}"${inSite && route.arg === s.domain ? " selected" : ""}>${esc(s.name)}</option>`).join("")}</select></div>`);
  // The workspace's views as sub-tabs; a site page shows as one more sub-tab of the Command Center.
  const site = inSite ? D.sites.find(s => s.domain === route.arg) : null;
  const subs = ws[3].map(k => [k, viewLabel(k), count[k]]).concat(site ? [["site/" + site.domain, site.name, null]] : []);
  const current = site ? "site/" + site.domain : name;
  const any = subs.some(([k]) => k === current);
  paintTabs($("#subnav"), `<div class="sub-tabs" id="sub-tabs" role="tablist" aria-label="${esc(ws[1])} views">${subs.map(([k, l, n], i) =>
    tabLink("tab-" + k.replace(/[^\w-]/g, "_"), k, l, null, n, k === current, any ? k === current : i === 0)).join("")}</div>`);
  view.setAttribute("aria-labelledby", any ? "tab-" + current.replace(/[^\w-]/g, "_") : "ws-" + ws[0]);
}

function render() {
  const route = parse(), key = route.name + "/" + route.arg;
  render.busy = false;
  safe(() => nav(route));
  const fn = Object.hasOwn(VIEWS, route.name) ? VIEWS[route.name] : command, title = (NAV.find(n => n[0] === route.name) || [, "Command Center"])[1];
  const needs = Object.hasOwn(NEEDS, route.name) ? NEEDS[route.name] : [], wait = missing(needs).length > 0;
  if (wait) {  // this view's data is still to come: its heading and a loading (or retry) card until it is in
    const name = route.name === "site" ? (D.sites.find(s => s.domain === route.arg) || {}).name || "Site" : title;
    if (!missing(needs).some(n => FAILED.has(n))) want(needs);
    view.innerHTML = head(name, "") + waitCard(needs, "This view");
  } else view.innerHTML = safe(() => fn(route) || "", e => head(title, "") + errorCard("This view", e));
  if (!wait) safe(() => tidy(route.name));
  if (fn.after && !wait) safe(() => fn.after(route), e => view.insertAdjacentHTML("beforeend", errorCard("Part of this view", e)));
  if (render.busy) view.setAttribute("aria-busy", "true"); else view.removeAttribute("aria-busy");
  safe(drawCharts);
  if (render.last !== key) { window.scrollTo(0, 0); view.classList.remove("fade"); void view.offsetWidth; view.classList.add("fade"); render.last = key; }
  document.title = ($("h1", view)?.textContent || "Command Center") + " · Commission Engine";
  safe(paintRuns);
  safe(paintApi);
}

/* Long views stay short: a table without its own pages shows its first rows and a button for the rest,
   and a view with many cards gets links to each of them. Nothing is dropped, only folded. */
const ROWS_SHOWN = 10, ROWS_STEP = 50;
/* On a phone a table with explanations in its rows becomes a list of small cards, each figure under its column's
   name, instead of a table to scroll sideways. A sortable table keeps its header row. */
function stackTables() {
  const phone = matchMedia("(max-width:760px)").matches;
  $$("table", view).forEach(t => {
    if (t.matches(".pf,.as-cards") || $("[data-sort]", t) || !$("td .sub", t)) return;
    const box = t.closest(".scroll"), on = phone && (t.classList.contains("as-list") || (box && t.scrollWidth > box.clientWidth + 1));
    if (on && !t.dataset.named) {
      const names = [...(t.tHead?.rows[0]?.cells || [])].map(h => h.textContent.trim());
      [...t.tBodies[0].rows].forEach(r => [...r.cells].forEach((c, i) => { if (i && c.classList.contains("n")) c.dataset.l = names[i] || ""; }));
      t.dataset.named = "1";
    }
    t.classList.toggle("as-list", Boolean(on));
  });
}
function tidy(name) {
  stackTables();
  $$("table", view).forEach(t => {
    if (t.closest(".paged")) return;
    const rows = [...(t.tBodies[0]?.rows || [])];
    if (rows.length <= ROWS_SHOWN + 4) return;
    rows.slice(ROWS_SHOWN).forEach(r => (r.hidden = true));
    t.closest(".scroll")?.insertAdjacentHTML("afterend", `<p class="more-row"><button type="button" class="btn sm" data-more>Show ${num(Math.min(ROWS_STEP, rows.length - ROWS_SHOWN))} more</button><span class="muted small">${num(ROWS_SHOWN)} of ${num(rows.length)} shown</span></p>`);
  });
  if (name === "command" || name === "" || name === "today") return;
  const cards = $$("#view .stack > .card > .hd > h2, #view .stack > .grid > .card > .hd > h2, #view .stack > .grid > .stack > .card > .hd > h2, #view .stack > section > .head h2");
  if (cards.length < 5) return;
  $("header.head", view)?.insertAdjacentHTML("afterend", `<div class="jump" role="navigation" aria-label="On this page">${cards.map((h, i) => { h.id = "sec-" + i; h.tabIndex = -1; return `<button type="button" class="chip" data-jump="sec-${i}">${esc(h.textContent)}</button>`; }).join("")}</div>`);
}
function showMore(btn) {
  const row = btn.closest(".more-row"), t = row.previousElementSibling.querySelector("table"), rows = [...t.tBodies[0].rows], hid = rows.filter(r => r.hidden);
  hid.slice(0, ROWS_STEP).forEach(r => (r.hidden = false));
  const left = hid.length - Math.min(ROWS_STEP, hid.length);
  hid[0]?.querySelector("a,button")?.focus?.({ preventScroll: true });
  if (!left) return row.remove();
  btn.textContent = `Show ${num(Math.min(ROWS_STEP, left))} more`;
  $(".muted", row).textContent = `${num(rows.length - left)} of ${num(rows.length)} shown`;
}

/* ---------- building blocks ---------- */
const head = (title, sub, right = "", crumb = "") =>
  `<header class="head"><div>${crumb ? `<div class="crumb">${crumb}</div>` : ""}<h1>${esc(title)}</h1>${sub ? `<p class="sub">${sub}</p>` : ""}</div><div class="right">${right}</div></header>`;
const card = (title, body, sub = "", right = "") =>
  `<section class="card"><div class="hd"><h2>${esc(title)}</h2>${sub ? `<span class="muted">${sub}</span>` : ""}${right ? `<span class="right">${right}</span>` : ""}</div><div class="bd">${body}</div></section>`;

/* A sparkline needs at least three reports to say anything; before that the tile shows the change. */
function spark(points, label, unit = "reports", W = 92) {
  points = (points || []).filter(pt => pt.v != null);
  if (points.length < 3) return "";
  const v = points.map(pt => pt.v), lo = Math.min(...v), hi = Math.max(...v), H = 30, span = hi - lo || 1;
  const xy = v.map((y, i) => [3 + i * (W - 6) / (v.length - 1), H - 4 - (y - lo) / span * (H - 8)]);
  const first = points[0], last = points[points.length - 1];
  return `<svg class="spark" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)} over ${points.length} ${unit}" ${tipAttr(`<b>${esc(label)}</b><br>${day(first.d, 1)}: ${num(first.v)}<br>${day(last.d, 1)}: ${num(last.v)}`)}>
    <polyline points="${xy.map(pt => pt.map(n => n.toFixed(1)).join(",")).join(" ")}"/><circle cx="${xy[xy.length - 1][0].toFixed(1)}" cy="${xy[xy.length - 1][1].toFixed(1)}" r="3.5"/></svg>`;
}
const series = (history, key) => (history || []).map(h => ({ d: h.date, v: h[key] }));
function change(history, key) {
  if (!history || history.length < 2) return "";
  const d = history[history.length - 1][key] - history[history.length - 2][key];
  return d === 0 ? `No change since ${day(D.previous, 1)}` : `${signed(d)} since ${day(D.previous, 1)}`;
}
const tile = (label, value, note = "", sparkHtml = "") =>
  `<div class="tile"><div class="label">${esc(label)}</div><div class="value">${value}</div>${sparkHtml}${note ? `<div class="delta">${note}</div>` : ""}</div>`;
const trendTile = (label, history, key, note) => tile(label, num(history?.length ? history[history.length - 1][key] : null), note || change(history, key), spark(series(history, key), label));

/* Ranked horizontal bars, one hue, value at the tip, hover detail. rows: [{name, value, href, open, note, tip}] */
function bars(rows, unit) {
  const max = Math.max(1, ...rows.map(r => r.value));
  return `<div class="bars" role="list">${rows.map(r => {
    const name = (r.open ? `<a href="#" data-open="${esc(r.open)}">${esc(r.name)}</a>` : r.href ? `<a href="${esc(r.href)}">${esc(r.name)}</a>` : esc(r.name)) + (r.note ? `<small>${esc(r.note)}</small>` : "");
    return `<div class="name" role="listitem">${name}</div>
      <div class="track${r.value ? "" : " zero"}" ${tipAttr(`<b>${esc(r.name)}</b><br>${num(r.value)} ${esc(unit)}${r.tip ? "<br>" + esc(r.tip) : ""}`)}><span class="fill" style="width:${(r.value / max * 100).toFixed(1)}%"></span></div>
      <div class="val">${num(r.value)}</div>`;
  }).join("")}</div>`;
}
function split(s) {
  const none = s.ok - s.with_links, all = Math.max(1, s.ok);
  const seg = (cls, n, label) => (n ? `<i class="${cls}" style="width:${(n / all * 100).toFixed(2)}%" ${tipAttr(`<b>${esc(s.name)}</b><br>${plural(n, "page")} ${label}`)}></i>` : "");
  return `<div class="seg" role="img" aria-label="${s.early} pages with an early Amazon link, ${s.late} with a late one, ${none} with none">${seg("a", s.early, "with a link near the top")}${seg("b", s.late, "with a late first link")}${seg("c", none, "without Amazon links")}</div>`;
}
const LEGEND = `<div class="legend"><span><i style="background:var(--data-1)"></i>Amazon link near the top</span><span><i style="background:var(--data-2)"></i>First link late</span><span><i style="background:var(--data-0)"></i>No Amazon links</span></div>`;
const siteHealth = s => (s.to_fix ? status(SEVS[s.worst], `${plural(s.to_fix, "page")} to fix`) : status("good", "Nothing to fix"));

/* Portfolio totals for a finding, now and in the previous report (same sites on both sides). */
const total = code => prepare.issueTotals?.get(code) || 0;
function trend(code, sites = D.sites) {
  const both = sites.filter(s => s.prev);
  return both.length ? { now: sum(both, s => s.issues[code]), was: sum(both, s => s.prev.issues[code]) } : null;
}

/* ---------- engine status (live from GitHub; the repository must be public) ---------- */
function loadRuns() {
  if (!D.repository) return;
  if (D.repository_public === false) { RUNS = "private"; paintRuns(); return; }  // the browser could never read it
  fetch(`https://api.github.com/repos/${D.repository}/actions/workflows/weekly-audit.yml/runs?per_page=6`, { headers: { Accept: "application/vnd.github+json" } })
    .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.status === 404 ? "private" : "unavailable"))))
    .then(j => { RUNS = j.workflow_runs || []; })
    .catch(e => { RUNS = e.message === "private" ? "private" : "unavailable"; })
    .finally(() => { safe(paintRuns); safe(() => nav(parse())); });
}
function runState(r) {
  if (r.status !== "completed") return ["info", r.status === "queued" ? "Queued" : "Running now"];
  if (r.conclusion === "partial") return ["warning", `Finished; ${r.failed.join(", ")} failed`];
  return { success: ["good", "Succeeded"], failure: ["critical", "Failed"], cancelled: ["warning", "Cancelled"], timed_out: ["critical", "Timed out"] }[r.conclusion] || ["warning", r.conclusion || "Finished"];
}
function nextRun() {
  const m = /^(\d+) (\d+) \* \* (\d)$/.exec(D.schedule || "");
  if (!m) return null;
  const now = new Date(), d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), +m[2], +m[1]));
  while (d <= now || d.getUTCDay() !== +m[3] % 7) d.setUTCDate(d.getUTCDate() + 1);
  return d;
}
const when = d => d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
/* The run the repository recorded itself (data/last-run.json), shaped like a GitHub run. */
function recordedRun() {
  const r = D.last_run;
  if (!r) return null;
  // Every recorded step counts, not a fixed list: shortlinks, affiliates and plan fail without failing the run.
  const states = r.steps && typeof r.steps === "object" ? r.steps : {};
  const failed = [...new Set([...Object.entries(states).filter(([, v]) => /^failed/.test(String(v))).map(([k]) => k),
                              ...Object.keys(r).filter(k => r[k] === "failure" || r[k] === "cancelled")])];
  return { run_number: r.run_number, html_url: r.url, created_at: r.finished, event: r.event, status: "completed",
           conclusion: failed.length ? "partial" : "success", recorded: true, failed };
}
function paintRuns() {
  const latest = Array.isArray(RUNS) && RUNS.length ? RUNS[0] : recordedRun();
  const st = latest ? runState(latest) : null;
  if (API.state !== "on") $("#run-pill").innerHTML = latest ? `<a class="pill" href="${esc(latest.html_url)}" target="_blank" rel="noopener">${status(st[0], "Last run " + st[1].toLowerCase())}<span class="muted">${ago(latest.created_at)}</span></a>` : "";
  $$("[data-run-latest]").forEach(el => {
    el.innerHTML = RUNS === null ? `<span class="muted">Checking GitHub…</span>`
      : latest ? `${status(st[0], st[1])}<a href="${esc(latest.html_url)}" target="_blank" rel="noopener">${ago(latest.created_at)}</a>`
      : `<span class="muted">${RUNS === "unavailable" ? "GitHub is not answering right now" : RUNS === "private" ? "No run recorded yet" : "No run yet"}</span>`;
    if (RUNS !== null && latest && latest.recorded) el.insertAdjacentHTML("beforeend", `<span class="muted small">as recorded by the run</span>`);
  });
  $$("[data-run-list]").forEach(el => {
    const rec = recordedRun();
    el.innerHTML = RUNS === null ? `<p class="muted">Checking GitHub…</p>`
      : !Array.isArray(RUNS) ? `<p class="muted">${rec ? `Last recorded run: <a href="${esc(rec.html_url)}" target="_blank" rel="noopener">#${esc(rec.run_number)}</a>, ${ago(rec.created_at)} (${esc(runState(rec)[1])}). ` : ""}${RUNS === "private" ? "The full run list is on GitHub; this page cannot read it while the repository is private." : "GitHub is not answering right now (often its hourly limit for anonymous requests); the full run list is on GitHub."} ${ext(gh("/actions"), "Open run history", "")}</p>`
      : !RUNS.length ? `<p class="muted">The engine has not run on GitHub yet.</p>`
      : `<div class="scroll"><table><thead><tr><th>Run</th><th>Started</th><th>Trigger</th><th>Result</th></tr></thead><tbody>${RUNS.map(r => {
          const s = runState(r);
          return `<tr><td><a href="${esc(r.html_url)}" target="_blank" rel="noopener">#${r.run_number}</a></td><td>${esc(when(new Date(r.created_at)))}<span class="sub">${ago(r.created_at)}</span></td><td>${r.event === "schedule" ? "Weekly schedule" : r.event === "catch_up" || (r.event === "workflow_dispatch" && /\(catch-up\)/.test(r.display_title || "")) ? "Weekly schedule (started by the gateway)" : r.event === "workflow_dispatch" ? "Started by hand" : esc(r.event)}</td><td>${status(s[0], s[1])}</td></tr>`;
        }).join("")}</tbody></table></div>`;
  });
}

/* ---------- search clicks per day: Google and Bing ---------- */
const ENGINES = [["google", "Google", "var(--data-1)"], ["bing", "Bing", "var(--data-2)"]];
const COVERAGE_SHORT = {
  "Submitted and indexed": "Indexed", "Indexed, not submitted in sitemap": "Indexed, not in sitemap",
  "Crawled - currently not indexed": "Crawled, not indexed", "Discovered - currently not indexed": "Discovered, not indexed",
  "URL is unknown to Google": "Unknown to Google", "Duplicate, Google chose different canonical than user": "Google chose other canonical",
  "Duplicate without user-selected canonical": "Duplicate, no canonical", "Alternate page with proper canonical tag": "Alternate (canonical)",
};
const coverageShort = c => COVERAGE_SHORT[c] || c || "Not inspected";
const indexChip = p => (!p.gidx ? `<span class="muted small">Not inspected</span>` : p.gverdict === "ERROR" ? status("info", "Check failed")
  : status(p.indexed ? "good" : p.codes.includes("demand_page_not_in_google") ? "serious" : "warning", coverageShort(p.gidx)));
/* Weekly sums ending on the last day every engine with data has reported, so the newest week
   compares like with like. A week with a missing day is left out rather than undercounted. */
function weekly(tr, key) {
  const lastOf = k => tr[k].reduce((last, v, i) => (v == null ? last : i), -1);
  const engines = ENGINES.map(([k]) => k).filter(k => lastOf(k) >= 0);
  const stop = Math.min(...engines.map(lastOf)) + 1;
  const out = [];
  for (let end = stop; end >= 7; end -= 7) {
    const vals = tr[key].slice(end - 7, end);
    if (vals.every(v => v != null)) out.unshift({ d: tr.dates[end - 1], v: vals.reduce((a, b) => a + b, 0) });
  }
  return out;
}
function trendCard(id, tr, title, sub) {
  if (!tr || !tr.dates || !tr.dates.length) return "";
  CHARTS[id] = tr;
  const has = ENGINES.filter(([k]) => tr[k].some(v => v != null));
  const weeks = weekly(tr, "google").map((w, i) => ({ d: w.d, g: w.v, b: weekly(tr, "bing")[i]?.v }));
  const legend = `<div class="legend">${has.map(([, name, color]) => `<span><i style="background:${color}"></i>${name}</span>`).join("")}</div>`;
  const tableHtml = `<details class="numbers"><summary>Show the numbers</summary><div class="scroll" style="margin-top:10px"><table><thead><tr><th>Week ending</th>${has.map(([, n]) => `<th class="n">${n} clicks</th>`).join("")}</tr></thead><tbody>${
    weekly(tr, has[0][0]).map((w, i) => `<tr><td>${day(w.d)}</td>${has.map(([k]) => `<td class="n">${num(weekly(tr, k)[i]?.v)}</td>`).join("")}</tr>`).reverse().join("")}</tbody></table></div></details>`;
  return card(title, `<div class="chart" data-chart="${esc(id)}" tabindex="0" role="img" aria-label="${esc(title)}: daily clicks from ${has.map(e => e[1]).join(" and ")} over ${tr.dates.length} days"></div>${tableHtml}`, sub, legend);
}
function niceMax(v) {
  const raw = Math.max(1, v / 4), p = Math.pow(10, Math.floor(Math.log10(raw))), n = raw / p;
  const step = Math.max(1, (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p);
  return step * 4;
}
function drawCharts() {
  $$(".chart[data-chart]", view).forEach(el => safe(() => drawChart(el), e => (el.innerHTML = `<p class="muted small">The chart could not be drawn (${esc(e.message)}).</p>`)));
}
function drawChart(el) {
  {
    const tr = CHARTS[el.dataset.chart];
    if (!tr) return;
    const W = Math.max(180, el.clientWidth), H = 230, L = 40, R = W < 420 ? 45 : 64, T = 14, B = 26, iw = W - L - R, ih = H - T - B;
    const has = ENGINES.filter(([k]) => tr[k].some(v => v != null));
    const max = niceMax(Math.max(1, ...has.flatMap(([k]) => tr[k].filter(v => v != null))));
    const n = tr.dates.length, x = i => L + (n < 2 ? 0 : i * iw / (n - 1)), y = v => T + ih - v / max * ih;
    const grid = [0, 0.25, 0.5, 0.75, 1].map(f => `<line x1="${L}" x2="${L + iw}" y1="${y(max * f).toFixed(1)}" y2="${y(max * f).toFixed(1)}" class="g${f ? "" : " base"}"/><text x="${L - 8}" y="${(y(max * f) + 4).toFixed(1)}" text-anchor="end">${num(max * f)}</text>`).join("");
    const ticks = tr.dates.map((d, i) => d.endsWith("-01") ? `<text x="${x(i).toFixed(1)}" y="${H - 6}" text-anchor="middle">${new Date(d + "T00:00:00Z").toLocaleDateString("en-GB", { month: "short", timeZone: "UTC" })}</text><line x1="${x(i).toFixed(1)}" x2="${x(i).toFixed(1)}" y1="${T + ih}" y2="${T + ih + 4}" class="g"/>` : "").join("");
    const path = k => {
      let d = "", pen = false;
      tr[k].forEach((v, i) => { if (v == null) { pen = false; return; } d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`; pen = true; });
      return d;
    };
    const ends = has.map(([k, name, color]) => {
      const i = tr[k].map((v, j) => (v == null ? -1 : j)).filter(j => j >= 0).pop();
      return { k, name, color, i, v: tr[k][i], ty: y(tr[k][i]) };
    }).sort((a, b) => a.ty - b.ty);
    for (let j = 1; j < ends.length; j++) if (ends[j].ty - ends[j - 1].ty < 15) ends[j].ty = ends[j - 1].ty + 15;
    el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${grid}${ticks}
      ${has.map(([k, , color]) => `<path d="${path(k)}" stroke="${color}" class="ln"/>`).join("")}
      ${ends.map(e => `<circle cx="${x(e.i).toFixed(1)}" cy="${y(e.v).toFixed(1)}" r="3.5" fill="${e.color}" class="end"/><text x="${(x(e.i) + 8).toFixed(1)}" y="${(e.ty + 4).toFixed(1)}" class="lbl">${e.name} ${num(e.v)}</text>`).join("")}
      <line class="xh" x1="0" x2="0" y1="${T}" y2="${T + ih}" visibility="hidden"/>
      ${has.map(([k, , color]) => `<circle class="hov" data-k="${k}" r="4.5" fill="${color}" visibility="hidden"/>`).join("")}
      <rect x="${L}" y="${T}" width="${iw}" height="${ih}" fill="transparent" class="hit"/></svg>`;
    const svg = $("svg", el), xh = $(".xh", svg);
    const show = i => {
      i = Math.max(0, Math.min(n - 1, i)); el.dataset.at = i;
      xh.setAttribute("x1", x(i)); xh.setAttribute("x2", x(i)); xh.setAttribute("visibility", "visible");
      $$(".hov", svg).forEach(c => { const v = tr[c.dataset.k][i]; c.setAttribute("visibility", v == null ? "hidden" : "visible"); if (v != null) { c.setAttribute("cx", x(i)); c.setAttribute("cy", y(v)); } });
      tip.innerHTML = `<b>${day(tr.dates[i])}</b>` + has.map(([k, name]) => `<br>${name}: ${tr[k][i] == null ? "not reported yet" : plural(tr[k][i], "click")}`).join("");
      tip.hidden = false;
      const r = el.getBoundingClientRect(), tw = tip.getBoundingClientRect().width;
      tip.style.left = Math.min(innerWidth - tw - 8, Math.max(8, r.left + x(i) + 12)) + "px";
      tip.style.top = Math.max(8, r.top + T) + "px";
    };
    const hide = () => { xh.setAttribute("visibility", "hidden"); $$(".hov", svg).forEach(c => c.setAttribute("visibility", "hidden")); tip.hidden = true; };
    const hit = $(".hit", svg);
    hit.addEventListener("mousemove", e => { const r = svg.getBoundingClientRect(); show(Math.round((e.clientX - r.left - L) / iw * (n - 1))); });
    hit.addEventListener("mouseleave", hide);
    const at = () => (el.dataset.at == null ? n - 1 : +el.dataset.at);
    el.onkeydown = e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); show(at() + (e.key === "ArrowRight" ? 1 : -1)); } };
    el.onfocus = () => show(at());
    el.onblur = hide;
  }
}
let resizeT;
addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => { drawCharts(); stackTables(); }, 150); });

/* ---------- optional signals: alerts, run health, lift after edits, OneLink, action packs ----------
   Each reads a section the build only writes when its file exists; with the file absent they draw nothing. */
const alertText = a => tidyTitle(String(a.body || "")).split("\n").filter(l => !((a.urls || []).length && /^- https?:\/\/\S+\s*$/.test(l)) && !/^Pages[^\n]*:$/.test(l)).join("\n").replace(/\n{2,}/g, "\n").trim();
const alertList = list => `<ul class="attn">${list.map(a => `<li>${status(a.severity === "critical" ? "critical" : a.severity === "warning" ? "warning" : "info")}<b>${esc(tidyTitle(a.title))}</b><span class="detail">${esc(alertText(a))}${a.since ? ` <span class="small">Since ${day(a.since)}.</span>` : ""}${(a.urls || []).length ? `<span class="urls">${a.urls.slice(0, 6).map(u => BY.has(u) ? `<a href="#" data-open="${esc(u)}">${esc(BY.get(u).path)}</a>` : `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u.replace(/^https?:\/\//, ""))}</a>`).join("")}${(a.urls_total || a.urls.length) > 6 ? `<span class="muted">and ${num((a.urls_total || a.urls.length) - 6)} more</span>` : ""}</span>` : ""}</span></li>`).join("")}</ul>`;
const openAlerts = () => (D.alerts ? D.alerts.alerts : []);
/* The engine raises one alert per site and kind; the same kind on eight sites is one thing to decide, so the
   dashboard shows one row per kind. title(n, sites, names) uses only what the alerts themselves state. "how" is the
   next step, "own" marks what the engine deals with itself. An unknown kind keeps its own title. */
const andList = names => (names.length < 3 ? names.join(" and ") : `${names.slice(0, 2).join(", ")} and ${num(names.length - 2)} more`);
const siteList = names => (names.length < 3 ? andList(names) : plural(names.length, "site"));  // the row lists them below
const KINDS = {
  "search-drop": { title: (n, s, names) => `Google clicks fell sharply on ${siteList(names)}`, how: "Compare the pages that lost the most with what ranks now, and improve those first.", go: g => (g.sites.length === 1 ? ["#/site/" + g.sites[0], "Open site"] : null) },
  noindex: { title: n => `${plural(n, "page")} with Amazon links went noindex`, how: "If the noindex was not meant, remove it. If it was, list the paths under noindex_ok in sites.yaml." },
  regression: { title: n => `${plural(D.today_summary?.falling || n, "page")} did worse after an edit`, how: n => "Open the live page first. Undo the edit only if the loss is really there." + (D.today_summary?.falling && D.today_summary.falling < n ? ` ${num(n - D.today_summary.falling)} more in these alerts have been undone or redirected since.` : ""), go: () => ["#/queue?reason=regression", "Show pages"] },
  "link-loss": { title: (n, s, names) => `${siteList(names)} lost Amazon links`, how: "Check whether the links were taken out on purpose. If not, restore them." },
  dropped: { title: n => `${plural(n, "page")} with Amazon links left the crawl`, how: "They were set to noindex, redirected or deleted. Check that this was on purpose." },
  "index-suppressed": { title: (n, s, names) => `Google indexes almost none of ${siteList(names)}`, how: "The cause is site-wide: check Manual actions and Security issues in Search Console, then thin or duplicate pages." },
  "sibling-removed": { title: n => `${plural(n, "page")} lost Amazon links, not through the engine`, how: "Another editor, a snippet or a cache took them out. Decide whether that stays." },
  "revenue-data": { title: (n, s, names, a) => (/no Associates reports/.test(a.title) ? "Commission is not measured on any site" : tidyTitle(a.title)), how: "Download the Tracking ID Summary and Earnings reports from Associates Central, then import them with ace associates.", go: () => ["#/controls", "Controls"] },
  "search-demand": { how: "Work on search visibility first. More product boxes cannot earn without visitors.", go: () => ["#/overview", "Compare sites"] },
  "site-guard": { title: (n, s, names) => `New boxes are paused on ${siteList(names)}`, how: "The engine lifts the pause itself once fresh crawl or index evidence shows the affected pages have recovered.", own: true },
  "conflict-lost": { title: n => `${plural(n, "product box", "product boxes")} dropped when another editor rewrote the post`, how: "The engine puts each box back once the post has been quiet for 48 hours.", own: true },
  "conflict-edited": { title: n => `${plural(n, "product box", "product boxes")} edited by someone else`, how: "The engine kept the change. Nothing to do.", own: true },
};
const tidyTitle = t => String(t).replace(/(\d[\d,]*) (\w+)\(s\)/g, (m, n, w) => (n === "1" ? `1 ${w}` : `${n} ${w}s`));
const alertCount = a => { const m = /: (\d[\d,]*) (?:page|box)/.exec(a.title); return m ? +m[1].replace(/,/g, "") : a.urls_total || (a.urls || []).length; };
function alertGroups() {
  const by = new Map();
  for (const a of openAlerts()) {
    const i = String(a.key || "").indexOf(":"), kind = i > 0 ? a.key.slice(0, i) : a.key || a.title;
    if (!by.has(kind)) by.set(kind, { kind, alerts: [], sites: [], sev: a.severity, n: 0 });
    const g = by.get(kind), dom = i > 0 ? a.key.slice(i + 1) : "";
    g.alerts.push(a); g.n += alertCount(a);
    if (RANK[a.severity] < RANK[g.sev]) g.sev = a.severity;
    if (prepare.siteNames.has(dom) && !g.sites.includes(dom)) g.sites.push(dom);
  }
  return [...by.values()].map(g => {
    const k = Object.hasOwn(KINDS, g.kind) ? KINDS[g.kind] : {};
    const title = k.title && (g.sites.length || g.kind === "revenue-data") ? k.title(g.n, g.sites, g.sites.map(siteName), g.alerts[0]) : tidyTitle(g.alerts[0].title) + (g.alerts.length > 1 ? ` and ${num(g.alerts.length - 1)} more` : "");
    return { ...g, title, how: (typeof k.how === "function" ? k.how(g.n) : k.how) || "", own: Boolean(k.own), go: (k.go && k.go(g)) || ["#/findings?kind=" + encodeURIComponent(g.kind), "Show details"] };
  });
}
/* Everything open that a person should look at, worst first, each thing once: the grouped alerts plus the
   report's own attention list. The order inside a severity is what costs money or traffic first. */
const URGENCY = ["issue:earning_page_noindexed", "issue:untagged_link", "issue:foreign_tag", "breaker", "search-drop", "noindex", "issue:demand_page_not_in_google", "issue:not_in_google", "regression", "issue:no_disclosure", "revenue-data", "link-loss"];
function openItems() {
  const items = alertGroups().filter(g => g.sev !== "info").map(g => ({ key: g.kind, sev: g.sev, title: g.title, how: g.how, own: g.own, sites: g.sites, go: g.go,
    act: g.kind === "schedule" ? (g.alerts.some(a => a.key === "schedule:weekly") ? ["run-weekly", "Run engine now"] : ["refresh-boxes", "Check boxes now"]) : null }));
  const has = new Set(D.attention.map(a => a.issue));
  if (D.health?.breaker_tripped) items.push({ key: "breaker", sev: "critical", title: "Amazon paused the engine's product lookups", how: "Too many lookups failed, so the engine stopped asking for now. It tries again on the next run.", own: true, sites: [], go: ["#/activity", "What ran"] });
  D.attention.filter(a => a.severity === "critical" || a.severity === "serious").forEach(a =>
    items.push({ key: "issue:" + a.issue, sev: a.severity, title: a.title, how: a.detail, own: false, sites: [], go: a.issue ? ["#/pages?issue=" + encodeURIComponent(a.issue), "Show pages"] : ["#/findings", "Show details"] }));
  const at = k => { const i = URGENCY.indexOf(k); return i < 0 ? URGENCY.length : i; };
  return items.filter(i => !(i.key === "index-suppressed" && has.has("not_in_google")))
    .sort((a, b) => a.own - b.own || RANK[a.sev] - RANK[b.sev] || at(a.key) - at(b.key));
}
function alertsCard(open = "") {
  const groups = alertGroups().sort((a, b) => RANK[a.sev] - RANK[b.sev] || a.own - b.own || b.n - a.n);
  if (!groups.length) return "";
  return card("Alerts from the engine", `<div class="folds">${groups.map(g => `<details class="fold" data-kind="${esc(g.kind)}"${g.kind === open ? " open" : ""}><summary>${status(g.sev === "info" ? "info" : g.sev)}<span class="fold-t"><b>${esc(g.title)}</b>${g.how ? `<span>${esc(g.how)}</span>` : ""}</span><span class="chip${g.own ? " auto" : ""}">${g.own ? icon("bolt") + "Engine handles it" : g.alerts.length > 1 ? plural(g.alerts.length, "site") : g.sites.length ? esc(siteName(g.sites[0])) : "All sites"}</span></summary>${alertList(g.alerts)}</details>`).join("")}</div>`,
    `${plural(groups.length, "kind")}, ${plural(openAlerts().length, "alert")}${D.alerts.generated ? ` · checked ${esc(ago(D.alerts.generated))}` : ""}`);
}
const STEP_STATE = v => (/^failed/.test(v) ? ["critical", "Failed"] : /^skipped/.test(v) ? ["warning", "Skipped"] : v === "ran" ? ["good", "Ran"] : ["info", v || "Unknown"]);
function healthCard() {
  const h = D.health;
  if (!h) return "";
  const steps = Object.entries(h.run.steps);
  const ran = steps.filter(([, v]) => v === "ran").map(([name]) => name), odd = steps.filter(([, v]) => v !== "ran");
  const rows = odd.map(([name, v]) => { const [sev, text] = STEP_STATE(v); const why = v.replace(/^(skipped|failed):?\s*/, ""); return `<tr><td>${esc(name)}</td><td>${status(sev, text)}</td><td class="muted">${v === "ran" ? "" : esc(why)}</td></tr>`; }).join("");
  const openGuards = h.site_guard_open ? Object.entries(h.site_guard_open) : [];
  const guardNote = openGuards.length ? `<p class="small" style="margin:10px 0">${status("warning", "New boxes paused")} ${openGuards.map(([d, why]) => `<b>${esc(siteName(d))}</b>: ${esc(why)}`).join("; ")}</p>` : "";
  const progErr = h.affiliate_programs_error ? `<p class="small" style="margin:10px 0">${status("critical", "Affiliate programs disabled")} ${esc(h.affiliate_programs_error)}</p>` : "";
  return card("What the last run actually did", `<div class="kv" style="margin-bottom:12px"><span>${h.did_work ? status("good", "Did real work") : status("warning", "Did nothing")}</span>${h.run.workflow ? `<span>Workflow <b>${esc(h.run.workflow)}</b></span>` : ""}${h.run.event ? `<span>Trigger <b>${esc(h.run.event.replace(/_/g, " "))}</b></span>` : ""}<span><b>${num(h.creators_calls)}</b> Creators API calls</span>${h.breaker_tripped ? `<span>${status("critical", "Amazon breaker tripped")} <span class="muted small">the run stopped calling Amazon</span></span>` : ""}${h.stale_sources.length ? `<span>${status("warning", "Stale data: " + h.stale_sources.join(", "))}</span>` : ""}</div>` +
    guardNote + progErr +
    (steps.length ? (odd.length ? `<div class="scroll" style="margin-bottom:12px"><table><thead><tr><th>Step</th><th>Result</th><th>Why</th></tr></thead><tbody>${rows}</tbody></table></div>` : "") +
      (ran.length ? `<p class="ran">${status("good", `${num(ran.length)} of ${plural(steps.length, "step")} ran`)}${ran.map(n => `<span class="chip">${esc(n)}</span>`).join("")}</p>` : "") : `<p class="muted">The run recorded no steps.</p>`),
    h.generated ? `Recorded ${esc(ago(h.generated))}` : "");
}
const SOURCE_NAME = { gsc: "Search Console", bing: "Bing", ga4: "Analytics" };
const changeName = c => EDIT_LABEL[c] || String(c || "").replace(/_/g, " ");
const LIFT_STATE = { pending: ["info", "Waiting for data"], insufficient_data: ["info", "Too little data"], inconclusive: ["warning", "Inconclusive"], no_change: ["info", "No change (equivalent)"], improved: ["good", "Improved"], regression: ["critical", "Fell after the edit"] };
/* The lift record for an edit: same page and date when there is one, else the page's latest. */
function liftFor(url, date) {
  const entry = prepare.liftByPage?.get(url);
  return (date && entry?.dates.get(date)) || entry?.latest || null;
}
function liftChip(e) {
  if (!e) return `<span class="muted small">Not measured</span>`;
  const [sev, text] = LIFT_STATE[e.status] || LIFT_STATE.pending;
  const windows = Object.entries(e.windows || {}).map(([d, w]) => `<br>${esc(d)} days: ${w && typeof w === "object" ? Object.entries(w).map(([k, v]) => `${esc(k.replace(/_/g, " "))} ${esc(v)}`).join(", ") : esc(w)}`).join("");
  const rules = Array.isArray(e.hard_rules) && e.hard_rules.length ? `<br>Hard rule: ${esc(e.hard_rules.join(", "))}` : "";
  return `<span ${tipAttr(`<b>${esc(text)}</b>${e.date ? ` · edit of ${day(e.date)}` : ""}${rules}${windows}`)}>${status(sev, text)}</span>`;
}
function regressionsCard() {
  if (!D.lift) return "";
  const edits = D.lift.edits, cohorts = D.lift.cohorts.filter(c => c.status === "regression");
  const bad = edits.filter(e => e.status === "regression" && !e.undone && REGRESS.has(e.url));
  const undoneCount = edits.filter(e => e.status === "regression" && (e.undone || !REGRESS.has(e.url))).length;
  const rawCounts = D.lift.counts && typeof D.lift.counts === "object" ? D.lift.counts : null;
  const counts = Object.keys(LIFT_STATE).map(k => [k, rawCounts ? (rawCounts[k] || 0) : edits.filter(e => e.status === k).length]).filter(([, n]) => n);
  const through = Object.entries(D.lift.data_through).filter(([, v]) => v).map(([k, v]) => `${esc(SOURCE_NAME[k] || k)} ${day(v, 1)}`).join(", ");
  const body = `<div class="kv" style="margin-bottom:12px">${counts.length ? counts.map(([k, n]) => `<span>${status(LIFT_STATE[k][0], `${LIFT_STATE[k][1]}: ${num(n)}`)}</span>`).join("") : `<span>No edit is old enough to measure yet.</span>`}</div>` +
    (bad.length ? `<div class="scroll"><table><thead><tr><th>Page</th><th>Edit</th><th>After the edit</th></tr></thead><tbody>${bad.map(e => {
      const pg = BY.get(e.url);
      const hard = Array.isArray(e.hard_rules) && e.hard_rules.length ? `<span class="sub">Rule: ${esc(e.hard_rules.join(", ").replace(/_/g, " "))}</span>` : "";
      return `<tr class="row" data-open="${esc(e.url)}" tabindex="0"><td><span class="path">${esc(pg ? pg.path : pathOf(e.url))}</span><span class="sub">${esc(siteName(e.site))}</span></td><td>${esc(changeName(e.change))}<span class="sub">${day(e.date)}</span>${hard}</td><td>${liftChip(e)}</td></tr>`; }).join("")}</tbody></table></div>` : `<p>${status("good", "No active post-edit regressions.")}${undoneCount ? ` <span class="muted small">(${plural(undoneCount, "earlier regression")} already undone)</span>` : ""}</p>`) +
    (bad.length && undoneCount ? `<p class="muted small" style="margin-top:8px">${plural(undoneCount, "earlier regression")} already undone and excluded above.</p>` : "") +
    (cohorts.length ? `<p class="small" style="margin-top:12px">${status("critical", "Whole groups fell")} ${cohorts.map(c => `${esc(siteName(c.site))} · ${esc(changeName(c.change))} (${plural(c.n, "page")}, ${c.control && c.control !== "none" ? `${esc(c.control)} control` : "no control group"})${c.detail ? `: ${esc(c.detail)}` : ""}`).join("; ")}</p>` : "");
  return card("After the edits", body, through ? `Search data through ${through}` : "Search clicks before and after each change");
}
// Why the engine left a page alone (statuses in fix-log.csv).
const HELD = {
  held_edits_paused: "Edits are switched off for the site (edits_paused in sites.yaml)",
  held_site_guard_open: "New boxes are paused on the site",
  held_no_fresh_evidence: "No fresh search or crawl evidence for the page",
  held_daily_refresh_cap: "The day's limit on edits was reached",
  held_tracking_id_unconfirmed: "The site's tracking ID is not confirmed",
  held_keep_modified_unavailable: "WordPress could not keep the page's modified date",
  held_locked: "Another job was editing the page",
  held_locked_by_another_engine: "Another tool was editing the page",
  held_leased_by_another_engine: "Another tool was editing the page",
  held_coordination_unknown: "The engine could not tell whether another tool was editing the page",
  held_no_lock_store: "The engine could not tell whether another tool was editing the page",
  held_write_journal_unresolved: "An earlier save is not confirmed yet",
  aborted_would_lose_affiliate_links: "Saving would have removed affiliate links",
  aborted_would_shrink_post: "Saving would have shortened the article",
};
const heldWhy = st => HELD[st] || plainCodes(st).replace(/^./, c => c.toUpperCase());
function heldList(held) {
  const groups = {};
  held.forEach(h => (groups[heldWhy(h.status)] ||= []).push(h));
  return Object.entries(groups).sort((a, b) => b[1].length - a[1].length).map(([why, rows]) => `<details class="held"><summary><b>${plural(rows.length, "page")}</b> ${esc(why)}</summary>
    <ul class="plain-list">${rows.map(h => `<li><a href="#" data-open="${esc(h.url)}">${esc(shortUrl(h.url))}</a> <span class="muted small">${esc(siteName(h.site))} · ${day(h.date, 1)}</span></li>`).join("")}</ul></details>`).join("");
}
function safetyCard() {
  const g = D.guard, exp = D.experiments, held = Array.isArray(D.held_fixes) ? D.held_fixes : [];
  if (!g && !exp && !held.length) return "";
  const sections = [];
  if (g && g.sites && Object.keys(g.sites).length) {
    const rows = Object.entries(g.sites).map(([dom, s]) => {
      const exps = Object.entries(s.expansion || {}).map(([k, v]) => `${esc(changeName(k))}: ${v.allowed ? "open" : esc(plainCodes(v.reason || "capped"))}`).join(" · ");
      return `<tr><td><a href="#/site/${encodeURIComponent(dom)}">${esc(siteName(dom))}</a></td><td>${s.state === "open" ? status("warning", "New boxes paused") : status("good", "Working")}${s.since && s.state === "open" ? `<span class="sub">since ${day(s.since, 1)}</span>` : ""}</td><td class="small muted">${(s.reasons || []).length ? esc(s.reasons.join("; ")) : exps || "Standard limits"}</td></tr>`;
    }).join("");
    sections.push(`<h3 style="margin:0 0 8px">Which sites may get new changes</h3><div class="scroll"><table><thead><tr><th>Site</th><th>State</th><th>Why, or what is still being measured</th></tr></thead><tbody>${rows}</tbody></table></div>`);
  }
  if (exp && Array.isArray(exp.experiments) && exp.experiments.length) {
    const rows = exp.experiments.map(e => `<tr><td><b>${esc(e.id)}</b><span class="sub">${esc(siteName(e.site))} · ${esc(e.fix)} (${pct(e.share)} holdout)</span></td><td>${status(e.status === "regression" ? "critical" : e.status === "improved" ? "good" : "info", e.status)}</td><td class="small muted">${e.treated || e.holdout ? `${num(e.treated)} treated / ${num(e.holdout)} holdout` : ""}${e.detail ? ` · ${esc(e.detail)}` : ""}</td></tr>`).join("");
    sections.push(`<h3 style="margin:16px 0 8px">Holdout experiments</h3><div class="scroll"><table><thead><tr><th>Experiment</th><th>Outcome</th><th>Detail</th></tr></thead><tbody>${rows}</tbody></table></div>`);
  }
  if (held.length) {
    sections.push(`<h3 style="margin:16px 0 8px">Pages the engine left alone</h3><p class="small muted">${held.length >= 25 ? "The latest 25, from the most recent runs." : "From the most recent runs."}</p>${heldList(held)}`);
  }
  return sections.length ? card("Safety brakes", sections.join(""), g && g.generated ? `Checked ${day(g.generated, 1)}` : "") : "";
}
// The site's OneLink state (ace/onelink.py STATES) and what the owner does about it.
const ONELINK_STATE = {
  broken: ["warning", "Amazon script half set up", "A setting is still a template placeholder or a widget has no tracking ID: remove the snippet, or fill it in from Associates Central."],
  legacy: ["warning", "Legacy Amazon widget", "Native Shopping Ads / link enhancement (deprecated by Amazon, not OneLink): remove it from the render-time snippet."],
  onelink: ["good", "OneLink recorded", "Set up in Associates Central, as recorded in sites.yaml."],
  script_unrecorded: ["info", "Ad-instance script, OneLink not recorded", "Check the ad instance in Associates Central, then record it under onelink: in sites.yaml."],
  none: ["info", "OneLink not confirmed", "OneLink needs no change on the site: set it up in Associates Central > Tools > OneLink and record it under onelink: in sites.yaml."],
};
function onelinkCard(s) {
  const o = s.onelink;
  if (!o || (!o.checked && !o.config)) return "";
  const c = o.config, own = new Set(s.expected_tags), st = ONELINK_STATE[o.state];
  const region = c && Object.keys(c.regional_tags).length ? Object.entries(c.regional_tags).map(([cc, t]) => `${esc(cc.toUpperCase())} <code>${esc(t)}</code>`).join(" · ") : "none set";
  const body = `<ul class="steps" style="padding-left:18px">
      ${st ? `<li><b>State</b> ${status(st[0], st[1])} <span class="muted">${esc(st[2])}</span></li>` : ""}
      <li><b>Ad-instance script</b> ${!o.checked ? `<span class="muted">not checked in this report</span>` : o.pages ? (c && c.ad_instance_id ? status("good", `Loaded on ${plural(o.pages, "page")}`) : `${status("info", `onejs ad instance on ${plural(o.pages, "page")}`)} <span class="muted">record the ad instance in sites.yaml if it is yours.</span>`) : `<span class="muted">not loaded (not needed for OneLink)</span>`}</li>
      <li><b>Settings in sites.yaml</b> ${c ? `${c.global_earning ? "store ID earns globally; " : ""}ad instance <code>${esc(c.ad_instance_id || "–")}</code>; regional tracking IDs: ${region}; ${c.verified ? `verified ${day(c.verified)}` : "not verified yet"}` : `<span class="muted">none (<code>onelink:</code> with global_earning or the regional tracking IDs, and the date verified)</span>`}</li>
      <li><b>Legacy widgets</b> ${!o.checked ? `<span class="muted">not checked in this report</span>` : o.native_ads ? `${plural(o.native_ads, "page")}${(o.legacy_widgets || []).length ? ` (${o.legacy_widgets.map(w => `<code>${esc(w)}</code>`).join(" ")})` : ""}${o.native_ads_tags.length ? `, tracking IDs ${o.native_ads_tags.map(t => `<code>${esc(t)}</code>${own.size && !own.has(t) ? " (not this site's ID)" : ""}`).join(" ")}` : ""}` : "none found"}</li>
      ${o.broken ? `<li><b>Half set up</b> ${plural(o.broken, "page")}: ${(o.script_problems || []).map(x => `<code>${esc(x)}</code>`).join(" ")}</li>` : ""}
    </ul>`;
  return card("OneLink and Amazon widgets", body, "For information");
}
/* The owner's other affiliate programs (data/affiliates/): status from programs.yaml, counts from the inventory. */
const AFF_STATUS = { active: ["good", "Active"], dead: ["critical", "Dead"], paused: ["info", "Paused"], retired: ["info", "Retired"] };
const hostOf = href => { try { return new URL(href).hostname.replace(/^www\./, ""); } catch { return href; } };
function affiliatesCard() {
  const A = D.affiliates;
  if (!A || (!A.programs.length && !A.networks.length)) return "";
  const sites = list => (list || []).length ? (list || []).map(d => esc(siteName(d))).join(", ") : `<span class="muted">none yet</span>`;
  const missing = n => (n ? status("warning", num(n)) : `<span class="muted">0</span>`);
  const programs = A.programs.map(g => {
    const [sev, text] = AFF_STATUS[g.status] || ["info", g.status || "Unknown"];
    const note = g.check === "blocked" ? ` <span class="small muted" ${tipAttr("The last check met a bot wall (HTTP 401, 403 or 429), so the status was left as it was.")}>last check blocked</span>` : "";
    return `<tr><td><b>${esc(g.name)}</b><div class="small muted">${esc(g.domain)}</div></td><td>${status(sev, text)}${note}</td><td class="n">${num(g.links)}</td><td class="n">${num(g.pages)}</td><td>${sites(g.sites)}</td><td class="n">${missing(g.missing_sponsored)}</td><td class="n">${num(g.mention_pages)}</td></tr>`;
  }).join("");
  const networks = A.networks.map(n => `<tr><td><b>${esc(n.name)}</b><div class="small muted">network</div></td><td>${status("info", "Audit only")}</td><td class="n">${num(n.links)}</td><td class="n">${num(n.pages)}</td><td>${sites(n.sites)}</td><td class="n">${missing(n.missing_sponsored)}</td><td class="n">–</td></tr>`).join("");
  // Links to dead programs (each program row counts its links), not the number of dead programs.
  const dead = sum(A.programs.filter(g => g.status === "dead"), g => +g.links || 0), unsponsored = sum([...A.programs, ...A.networks], x => x.missing_sponsored);
  const lead = `<p class="small muted" style="margin-bottom:10px">${plural(A.programs.length, "program")}${Object.keys(A.removed_at_render || {}).length ? `, ${plural(Object.keys(A.removed_at_render).length, "page")} where a plugin removes a link when the page is shown` : ""}${dead ? `, ${plural(dead, "dead link")}` : ""}${unsponsored ? `, ${plural(unsponsored, "link")} without rel=sponsored` : ""}. The engine links the first mention of an active program on the sites each may appear on, and marks program and network links sponsored.</p>`;
  const right = gh("") ? ext(gh("/blob/main/data/affiliates/programs.yaml"), "programs.yaml", "btn sm") : "";
  const sub = A.generated ? `Inventory ${day(A.generated, 1)}${A.checked ? ` · links checked ${day(A.checked, 1)}` : ""}` : "Inventory not built yet";
  return card("Affiliate programs", lead + `<div class="scroll"><table><thead><tr><th>Program</th><th>Status</th><th class="n">Links</th><th class="n">Pages</th><th>On sites</th><th class="n">No sponsored</th><th class="n">To link</th></tr></thead><tbody>${programs}${networks}</tbody></table></div>`, sub, right);
}
function affiliateLinks(p) {
  const A = D.affiliates;
  const rows = A && Array.isArray(A.pages[p.url]) ? A.pages[p.url] : [], named = A && Array.isArray(A.mentions[p.url]) ? A.mentions[p.url] : [];
  const gone = A && A.removed_at_render && Array.isArray(A.removed_at_render[p.url]) ? A.removed_at_render[p.url] : [];
  if (!rows.length && !named.length && !gone.length) return "";
  const list = rows.length ? `<ul class="links">${rows.map(([name, href, ok]) => `<li><a href="${esc(href)}" target="_blank" rel="noopener sponsored">${esc(name)}</a><span class="chip">${esc(hostOf(href))}</span><span class="sub">${ok ? "rel=sponsored" : status("warning", "No rel=sponsored")}</span></li>`).join("")}</ul>` : "";
  return `<section><h3>Other affiliate links</h3>${list}${named.length ? `<p class="small muted" style="margin-top:8px">Named but not linked yet: ${esc(named.join(", "))}</p>` : ""}${gone.length ? `<p class="small" style="margin-top:8px">${status("warning", "Removed when the page is shown")} ${esc(gone.join(", "))}: linked in the post, but a plugin or snippet takes the link out of the page readers get. The engine leaves that layer alone; check the plugin (e.g. Link Whisper keyword links).</p>` : ""}</section>`;
}
const packFor = domain => D.action_packs.find(a => a.domain === domain);
const packLink = (a, text, cls = "btn") => (gh("") ? ext(gh("/blob/main/" + a.path), text, cls) : `<code>${esc(a.path)}</code>`);

/* ---------- live engine controls (the signed-in gateway only) ----------
   The gateway Worker answers GET /api/status and POST /api/action behind Cloudflare Access. The same
   dashboard is also served where /api does not exist (the Pages address): there it stays read-only
   and every action button is replaced by a note pointing at the signed-in address. Buttons are drawn
   as empty slots in the views and filled in by paintApi(), so a view never waits for the API. */
const GATEWAY = "https://commission-engine.papalexios.workers.dev";
const API = { state: "checking", user: "", canAct: false, runs: [], runsError: "", purge: null, catchUp: null, error: "", sig: "", checked: 0, controlStore: false, taskReady: false };
let taskRev = 0, taskReport = "";
const apiStale = () => API.state === "off" && Date.now() - API.checked > 60000;  // an absent API is asked again at most once a minute
const ACTIONS = {
  "run-weekly": { label: "Run engine now", ic: "play", go: "Run the engine", title: "Run the whole engine now?",
    what: "The engine checks every site, adds or updates product boxes where they help, and tells Bing about changed pages. It takes 30 to 60 minutes. Nothing is deleted, and every page it changes is backed up first." },
  "refresh-boxes": { label: "Check boxes now", ic: "bolt", go: "Check the boxes", title: "Check every product box now?",
    what: "The engine checks the products in every live product box and rebuilds the boxes whose products sold out or changed. It usually takes 10 to 20 minutes." },
  "plan-new": { label: "Plan new pages", ic: "queue", go: "Plan new pages", title: "Plan product boxes for new pages?",
    what: "The engine finds pages that have no product plan yet and picks products for them. Your sites do not change until the next engine run places the boxes." },
  "rebuild-box": { label: "Rebuild box", ic: "bolt", go: "Rebuild the box", page: true, title: "Rebuild the product box on this page?",
    what: "The engine picks current products for this page and puts a fresh product box on it. The page is backed up first, so you can undo it." },
  "remove-box": { label: "Remove box", ic: "close", go: "Remove the box", page: true, danger: true, title: "Remove the product box from this page for good?",
    what: "The engine takes the product box off this page and will not put one back. The rest of the page stays as it is." },
  "undo-change": { label: "Undo last change", ic: "undo", go: "Undo the change", page: true, danger: true, title: "Undo the engine's last change to this page?",
    what: "The engine puts back the version of this page it saved just before its latest change." },
  "purge-page": { label: "Clear page cache", ic: "refresh", go: "Clear the cache", page: true, title: "Clear the cached copy of this page?",
    what: "Visitors and search engines get the newest version of this page instead of an older saved copy. The page itself does not change." },
  "resubmit-page": { label: "Resubmit to Bing", ic: "send", go: "Resubmit", page: true, title: "Ask Bing to read this page again?",
    what: "Sends this page to Bing and the other IndexNow search engines so they pick up its latest version sooner. Google does not use IndexNow." },
};
const WORKFLOW_NAME = { weekly: "Full engine run", daily: "Daily box check", control: "Dashboard action", tests: "Tests", dashboard: "Dashboard update" };
let PENDING = (() => { const now = Date.now(), list = store.get("ace-pending", []); return Array.isArray(list) ? list.filter(x => x && ACTIONS[x.action] && now - x.at < 3 * 3600e3) : []; })();
const NOTES = new Map();  // pending id -> its toast
const savePending = () => store.set("ace-pending", PENDING);
const pendingFor = (action, url) => PENDING.find(x => x.action === action && (x.url || "") === (url || ""));
const shortUrl = url => { const pg = BY && BY.get(url); return pg ? pg.path : pathOf(url); };
const runAge = r => Date.parse(r.updated_at || r.created_at || "") || 0;

async function apiFetch(path, init = {}) {
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 15000);
  try {
    const r = await fetch(path, { credentials: "same-origin", cache: "no-store", ...init, signal: ctl.signal });
    let j = null;
    if (/json/.test(r.headers.get("content-type") || "")) { try { j = await r.json(); } catch { j = null; } }
    return { r, j };
  } finally { clearTimeout(timer); }
}
const HTTP_TEXT = {
  400: "The engine did not understand this request. Reload the page and try again.",
  401: "Your sign-in has run out. Reload the page to sign in again.",
  403: "Your sign-in does not allow actions. Reload the page and sign in again with the owner's email.",
  429: "Several actions are already waiting. Give them a few minutes, then try again.",
  502: "GitHub did not accept the request just now. Try again in a minute.",
};
const plainError = (r, j) => (j && typeof j.error === "string" && j.error) || HTTP_TEXT[r.status] || `Something went wrong (error ${r.status}). Try again in a minute.`;

let pollTimer;
async function loadApi() {
  clearTimeout(pollTimer);
  API.checked = Date.now();
  const before = API.state;
  try {
    const { r, j } = await apiFetch("/api/status");
    if (r.ok && j && j.ok === true) {
      // runs_error: the gateway answered but could not list the runs, so an empty list means "unknown", not "none"
      const runsError = typeof j.runs_error === "string" ? j.runs_error.trim() : "";
      Object.assign(API, { state: "on", user: String(j.user || ""), canAct: j.can_act !== false, error: [runsError, j.control_error].filter(Boolean).join(" · "), runsError,
        controlStore: j.control_store === true,
        runs: (Array.isArray(j.runs) ? j.runs : []).filter(x => x && typeof x === "object").sort((a, b) => (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0)),
        purge: j.purge && typeof j.purge === "object" ? j.purge : null,
        catchUp: j.catch_up && typeof j.catch_up === "object" ? j.catch_up : null });
    } else if (API.state === "on") API.error = plainError(r, j);
    else API.state = "off";
  } catch {
    if (API.state === "on") API.error = "The engine's status could not be read just now; it is checked again shortly.";
    else API.state = "off";
  }
  if (API.controlStore) await syncTasks();
  safe(trackPending);
  const sig = API.state + "|" + API.runs.map(r => `${r.url}:${r.status}:${r.conclusion}`).join(",");
  if (sig !== API.sig || before !== API.state) {
    API.sig = sig;
    const name = parse().name;
    if (name === "command" || name === "today" || name === "controls" || !VIEWS[name]) render(); else safe(paintApi);
  } else safe(paintApi);
  if (API.state === "on" && !document.hidden) {
    const busy = PENDING.length || API.runs.some(r => r.status !== "completed");
    pollTimer = setTimeout(loadApi, busy ? 15000 : 120000);
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && (API.state === "on" || apiStale())) loadApi(); });

async function syncTasks() {
  if (!D || !API.controlStore || API.state !== "on") return;
  const rev = taskRev, report = D.generated;
  try {
    const { r, j } = await apiFetch("/api/tasks?report=" + encodeURIComponent(report));
    if (rev !== taskRev || D.generated !== report) return;
    if (!r.ok || j?.ok !== true || !j.tasks || typeof j.tasks !== "object" || Array.isArray(j.tasks)) throw new Error("task ledger");
    const changed = !API.taskReady || JSON.stringify(DONE) !== JSON.stringify(j.tasks);
    DONE = j.tasks; taskReport = report; API.taskReady = true;
    if (changed && ["queue", "pages", "command", "today", "overview"].includes(parse().name)) render();
  } catch {
    if (rev === taskRev) { API.taskReady = false; if (["queue", "pages"].includes(parse().name)) render(); }
  }
}
async function saveSharedTask(page, checked) {
  if (!API.taskReady || taskReport !== D.generated) { toast("Shared tasks are not synchronized. Refresh before marking done."); return render(); }
  const rev = ++taskRev, report = D.generated, regression = regressionStamp(page);
  try {
    const { r, j } = await apiFetch("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json", "X-Ace-Action": "1" },
      body: JSON.stringify({ url: page.url, report, regression, checked }) });
    if (!r.ok || j?.ok !== true) throw new Error("task not confirmed");
  } catch { toast("Task update not confirmed. Reading shared state again."); }
  if (rev === taskRev) await syncTasks();
  render();
}

/* Follows each action this browser started until its control run finishes. For run-weekly and
   refresh-boxes the control run only starts the real run (or skips it when one is already going),
   so those are followed on to the weekly or daily run itself. */
const FOLLOWS = { "run-weekly": "weekly", "refresh-boxes": "daily" };
function trackPending() {
  if (API.state !== "on") return;
  const done = [], blind = Boolean(API.runsError);  // the runs could not be listed: no "has not started" verdicts
  const runLink = (run, item) => run && run.url ? ` <a href="${esc(run.url)}" target="_blank" rel="noopener">See the run</a>` : item.runs_url ? ` <a href="${esc(item.runs_url)}" target="_blank" rel="noopener">See runs</a>` : "";
  PENDING.forEach(item => {
    const spec = ACTIONS[item.action], where = item.url ? ` on ${esc(shortUrl(item.url))}` : "", wf = FOLLOWS[item.action];
    const t = NOTES.get(item.id) || note("", { kind: "busy", sticky: true });
    NOTES.set(item.id, t);
    let run = item.started ? null : API.runs.find(r => r.workflow === "control" && (item.job_id
      ? (r.job_id === item.job_id || (item.run_id != null && String(item.run_id) === String(r.id)))
      : r.action === item.action && (r.target || "") === (item.url || "") && (Date.parse(r.created_at) || 0) >= item.at - 120000));
    if (wf && run && run.status === "completed" && run.conclusion === "success") {
      item.started = Date.parse(run.created_at) || item.at;
      item.finished = runAge(run) || item.started;
      savePending();
    }
    if (item.started) {
      const name = esc(WORKFLOW_NAME[wf].toLowerCase());
      let real = API.runs.find(r => r.workflow === wf && (Date.parse(r.created_at) || 0) >= item.at - 120000), skipped = false;
      if (!real) {  // still going when the control run ended: start() found it busy and did not start another
        real = API.runs.find(r => r.workflow === wf && (r.status !== "completed" || runAge(r) >= item.finished));
        skipped = Boolean(real);
      }
      if (real && real.url && real.url !== item.real) { item.real = real.url; savePending(); }
      const link = runLink(real, item), pre = skipped ? `A ${name} was already running, so no new one was started. ` : "";
      if (!real && item.real && !blind) {  // a long run can drop out of the gateway's 20 latest runs: it did start
        t.set(`<b>${esc(spec.label)}</b>: the ${name} is no longer among the latest runs, so its outcome cannot be shown here. <a href="${esc(item.real)}" target="_blank" rel="noopener">See the run</a>`, "note");
        done.push(item);
      } else if (!real) {
        // timed from the end of the control run, which can wait a long time behind another run that edits posts
        if (!blind && Date.now() - Math.max(item.at, item.finished || 0) > 45 * 60e3) { t.set(`<b>${esc(spec.label)}</b>: the ${name} has not started after 45 minutes.${link}`, "bad"); done.push(item); }
        else t.set(`<b>${esc(spec.label)}</b>: accepted, waiting for GitHub to start the ${name}. This updates every 15 seconds.${link}`, "busy");
      } else if (real.status !== "completed") t.set(`<b>${esc(spec.label)}</b>: ${pre}${real.status === "queued" ? `The ${name} is queued, starting soon` : `The ${name} is running now`}.${link}`, "busy");
      else {
        const ok = real.conclusion === "success";
        t.set(ok ? `<b>Done:</b> ${esc(spec.label.toLowerCase())}. ${pre}The numbers here catch up after the next dashboard update.${link}`
                 : `<b>${esc(spec.label)}</b>: ${pre}The ${name} did not finish (${esc(real.conclusion || "stopped")}).${link}`, ok ? "good" : "bad");
        done.push(item);
      }
      return;
    }
    const link = runLink(run, item);
    if (!run) {
      if (!blind && Date.now() - item.at > 45 * 60e3) { t.set(`<b>${esc(spec.label)}</b>${where} has not started after 45 minutes.${link}`, "bad"); done.push(item); }
      else t.set(`<b>${esc(spec.label)}</b>${where}: waiting for GitHub to start it. This updates every 15 seconds.${link}`, "busy");
    } else if (run.status !== "completed") t.set(`<b>${esc(spec.label)}</b>${where}: ${run.status === "queued" ? "queued, starting soon" : "running now"}.${link}`, "busy");
    else {
      const ok = run.conclusion === "success";
      t.set(ok ? `<b>Done:</b> ${esc(spec.label.toLowerCase())}${where}. The numbers here catch up after the next dashboard update.${link}`
               : `<b>${esc(spec.label)}</b>${where} did not finish (${esc(run.conclusion || "stopped")}). Nothing else was changed.${link}`, ok ? "good" : "bad");
      done.push(item);
    }
  });
  if (done.length) { PENDING = PENDING.filter(x => !done.includes(x)); done.forEach(x => NOTES.delete(x.id)); savePending(); }
}

/* An action button, or an empty slot when actions are not available here. */
const slot = (action, url = "", label = "", cls = "") => `<span class="slot" data-slot="${esc(action)}" data-url="${esc(url)}" data-label="${esc(label)}" data-cls="${esc(cls)}"></span>`;
const roNote = () => `<p class="ro-note" data-ro-note></p>`;
function actButton(action, url, label, cls) {
  const spec = ACTIONS[action], wait = pendingFor(action, url);
  return `<button type="button" class="btn act ${esc(cls)}${spec.danger ? " danger" : ""}" data-act="${esc(action)}" data-url="${esc(url)}"${wait ? " disabled" : ""}>${wait ? `<span class="spin" aria-hidden="true"></span>Working…` : icon(spec.ic) + esc(label || spec.label)}</button>`;
}
function roText() {
  if (API.state === "on" && !API.canAct) return `${icon("lock")}<span>Signed in as ${esc(API.user || "a viewer")}: you can see everything, but this account cannot start actions.</span>`;
  if (API.state !== "off") return "";
  if (location.origin === GATEWAY) return `${icon("lock")}<span>The engine's controls are not answering right now. Reload in a minute to try again.</span>`;
  return `${icon("lock")}<span>This copy is read-only. <a href="${GATEWAY}/${esc(location.hash)}">Open the signed-in dashboard</a> to take actions.</span>`;
}
function liveChip() {
  const running = API.runs.filter(r => r.status !== "completed"), last = API.runs.find(r => r.status === "completed" && !r.skipped_work && r.workflow !== "tests" && r.workflow !== "dashboard");
  if (running.length) {
    const r = running[0], what = r.action && ACTIONS[r.action] ? ACTIONS[r.action].label : WORKFLOW_NAME[r.workflow] || r.name || "A run";
    return `<a class="pill live" href="#/controls" title="See live runs"><span class="spin" aria-hidden="true"></span><span class="pill-t">Working: ${esc(what)}${running.length > 1 ? ` +${running.length - 1}` : ""}</span></a>`;
  }
  if (!last) return `<a class="pill" href="#/controls">${API.runsError ? status("warning", "Runs not available") : status("info", "No runs yet")}</a>`;
  const [sev, text] = runState(last);
  return `<a class="pill" href="#/controls" title="See live runs">${status(sev, `${WORKFLOW_NAME[last.workflow] || "Last run"} ${text.toLowerCase()}`)}<span class="muted">${ago(last.updated_at || last.created_at)}</span></a>`;
}
function paintApi() {
  const on = API.state === "on" && API.canAct;
  $$("[data-live-runs]").forEach(el => { el.innerHTML = safe(liveRunsCard, e => errorCard("Live runs", e)); });
  $$("[data-off-only]").forEach(el => { el.hidden = API.state === "on"; });
  $$("[data-slot]").forEach(el => { el.innerHTML = on ? actButton(el.dataset.slot, el.dataset.url, el.dataset.label, el.dataset.cls) : ""; });
  $$("[data-acts]").forEach(el => { el.hidden = !on; });
  $$("[data-ro-note]").forEach(el => { const t = roText(); el.innerHTML = t; el.hidden = !t; });
  $$("[data-api-error]").forEach(el => { el.innerHTML = API.state === "on" && API.error ? status("warning", API.error) : ""; });
  if (API.state === "on") {
    $("#run-pill").innerHTML = liveChip();
    $("#run-btn").innerHTML = on ? actButton("run-weekly", "", "Run engine", "primary") : "";
  }
}
function liveRunsCard() {
  if (API.state !== "on") return "";
  const rows = API.runs.slice(0, 12).map(r => {
    const [sev, text] = runState(r), spec = r.action && ACTIONS[r.action];
    const what = spec ? spec.label : WORKFLOW_NAME[r.workflow] || esc(r.name || r.workflow);
    return `<tr><td><b>${esc(what)}</b>${r.target ? `<span class="sub"><a href="#" data-open="${esc(r.target)}">${esc(shortUrl(r.target))}</a></span>` : `<span class="sub">${esc(r.name || "")}</span>`}</td>
      <td class="fit">${r.status !== "completed" ? `<span class="st info"><span class="spin" aria-hidden="true"></span>${esc(text)}</span>` : status(sev, text)}</td>
      <td class="fit">${esc(ago(r.created_at))}</td><td class="fit">${r.url ? ext(r.url, "View", "") : ""}</td></tr>`;
  }).join("");
  const pu = API.purge;
  const purge = !pu ? `<p class="muted small">No cache check has been recorded yet.</p>`
    : `<p class="kv">${pu.checked ? `<span>Checked <b>${esc(ago(pu.checked))}</b></span>` : ""}<span><b>${num(pu.purged || 0)}</b> pages cleared${pu.purged_at && pu.purged_at !== pu.checked ? ` <span class="muted small">(last cleared ${esc(ago(pu.purged_at))})</span>` : ""}</span><span><b>${num(pu.fresh || 0)}</b> already up to date</span>${pu.unchecked ? `<span><b>${num(pu.unchecked)}</b> cleared without a check</span>` : ""}${pu.pending ? `<span><b>${num(pu.pending)}</b> waiting for the next run</span>` : ""}<span>${pu.error ? status("serious", `Cache clearing failed: ${pu.error}`) : (pu.stale || []).length ? status("warning", `${plural(pu.stale.length, "page")} still showing an old copy`) : status("good", "No old copies left")}</span></p>` +
      ((pu.stale || []).length ? `<ul class="plain-list">${pu.stale.slice(0, 8).map(u => `<li><a href="#" data-open="${esc(u)}">${esc(shortUrl(u))}</a> ${slot("purge-page", u, "Clear cache", "sm")}</li>`).join("")}</ul>` : "");
  const cu = API.catchUp;
  const catchUpHtml = cu && cu.started ? `<p class="small muted" style="margin-top:10px">Last gateway schedule catch-up: <b>${esc(cu.workflow)}</b> started ${esc(ago(cu.started))}${cu.slot ? ` (slot ${day(cu.slot, 1)})` : ""}.</p>` : "";
  return card("Live runs", (rows ? `<div class="scroll"><table><thead><tr><th>What</th><th>Status</th><th>Started</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : API.runsError ? status("warning", API.runsError) : `<p class="muted">No runs in the last few days.</p>`) +
    catchUpHtml +
    `<h3 style="margin:18px 0 8px">Page cache</h3>${purge}`, `Updated ${API.runs.some(r => r.status !== "completed") ? "every 15 seconds while something runs" : "every 2 minutes"}`,
    D.repository ? ext(gh("/actions"), "All runs on GitHub", "btn sm") : "");
}

/* ---------- confirm, then post the action ---------- */
const confirmEl = $("#confirm");
let confirmDone = null;
function confirmBox(title, body, go, danger) {
  return new Promise(resolve => {
    const back = document.activeElement;
    $("#cf-title").textContent = title;
    $("#cf-body").innerHTML = body;
    const yes = $('[data-cf="yes"]', confirmEl);
    yes.textContent = go;
    yes.classList.toggle("danger", !!danger);
    confirmEl.hidden = false;
    $('[data-cf="no"]', confirmEl).focus();
    confirmDone = ok => { confirmEl.hidden = true; confirmDone = null; back?.focus?.(); resolve(ok); };
  });
}
confirmEl.addEventListener("click", e => {
  const b = e.target.closest("[data-cf]");
  if (b) confirmDone?.(b.dataset.cf === "yes");
  else if (e.target === confirmEl) confirmDone?.(false);
});
confirmEl.addEventListener("keydown", e => {
  if (e.key !== "Tab") return;
  const btns = $$("button", confirmEl), i = btns.indexOf(document.activeElement);
  e.preventDefault();
  btns[(i + (e.shiftKey ? -1 : 1) + btns.length) % btns.length].focus();
});
async function askAction(action, url) {
  const spec = ACTIONS[action];
  if (!spec || API.state !== "on" || !API.canAct || pendingFor(action, url)) return;
  const pg = url && BY.get(url);
  const body = `<p>${esc(spec.what)}</p>` +
    (url ? `<p class="cf-page"><span class="muted small">Page</span><b>${esc(pg ? pg.path : pathOf(url))}</b><span class="muted small">${esc(pg ? pg.s.name : url)}</span></p>` : "") +
    `<p class="muted small">It runs on GitHub${API.user ? ` as ${esc(API.user)}` : ""}. You can follow it here and close this page at any time.</p>`;
  if (!(await confirmBox(spec.title, body, spec.go, spec.danger))) return;
  const where = url ? ` on ${esc(shortUrl(url))}` : "";
  const t = note(`<b>${esc(spec.label)}</b>${where}: sending…`, { kind: "busy", sticky: true });
  try {
    const { r, j } = await apiFetch("/api/action", { method: "POST", headers: { "Content-Type": "application/json", "X-Ace-Action": "1" }, body: JSON.stringify(url ? { action, url } : { action }) });
    if (r.status === 202 && j && j.ok) {
      const item = { id: j.dispatch?.job_id || `${action}|${url}|${Date.now()}`, action, url: url || "", at: Date.now(),
        job_id: j.dispatch?.job_id, run_id: j.dispatch?.run_id, runs_url: j.dispatch?.run_url || (typeof j.runs_url === "string" ? j.runs_url : "") };
      PENDING.push(item); savePending(); NOTES.set(item.id, t);
      t.set(`<b>${esc(spec.label)}</b>${where}: dispatched to GitHub, which usually starts it within a minute (it can still wait, be cancelled or fail); this updates every 15 seconds.`, "busy");
      safe(paintApi);
      clearTimeout(pollTimer); pollTimer = setTimeout(loadApi, 15000);
    } else if (j?.state === "unknown") t.set(`<b>${esc(spec.label)}</b>: execution is unconfirmed. ${esc(plainError(r, j))}`, "note");
    else t.set(`<b>${esc(spec.label)}</b>: ${esc(plainError(r, j))}`, "bad");
  } catch {
    t.set(`<b>${esc(spec.label)}</b>: the request outcome is unknown. Check the engine's runs before retrying.`, "note");
  }
}

/* ---------- Today: the owner's home ----------
   One status line, what needs the owner, what the engine did, where the next gains are, and
   progress. Plain words; every item carries the one action that resolves it, or a link. */
const UNDOABLE = new Set(["box_added", "box_updated", "box_removed", "rel_added", "disclosure_added", "blocked_repointed", "affiliate_link_added", "affiliate_rel_added", "affiliate_link_removed", "claims_rewritten", "content_refreshed", "tags_fixed", "edited"]);
const PLAIN_EDIT = { box_added: "Product box added", box_updated: "Product box refreshed", box_removed: "Product box withdrawn", box_fallback: "Product box reduced to plain links (Amazon could not confirm it)", rel_added: "Amazon links marked sponsored",
  disclosure_added: "Affiliate disclosure added", blocked_repointed: "Unavailable product swapped", restored: "Page restored from backup", rollback: "Change undone", edited: "Page edited",
  claims_rewritten: "Unverified test claims softened", seo_copy: "Search title/description updated", seo_copy_rolled_back: "Search title/description undone", content_refreshed: "Article content refreshed", tags_fixed: "Tracking IDs fixed",
  affiliate_link_added: "Affiliate programs linked", affiliate_rel_added: "Affiliate links marked sponsored", affiliate_link_removed: "Retired program's links removed" };
// "746 product boxes refreshed": a kind of change after its count.
const editCount = (c, n) => { const t = PLAIN_EDIT[c] || c.replace(/_/g, " "), low = t.charAt(0).toLowerCase() + t.slice(1); return n === 1 ? low : low.replace(/^product box\b/, "product boxes").replace(/disclosure /, "disclosures ").replace(/^page /, "pages ").replace(/^change /, "changes ").replace(/^search title\/description /, "search titles/descriptions "); };
const EDIT_TONE = { box_added: "good", box_updated: "info", box_removed: "warning", box_fallback: "warning", rollback: "warning", restored: "warning", seo_copy_rolled_back: "warning", affiliate_link_removed: "info" };
// A run marked skipped_work did no full work (a late scheduled run whose slot a catch-up already did, or a weekly
// preview with fixes or submissions off): never the last run.
const lastWorkflowRun = wf => API.state === "on" ? API.runs.find(r => r.workflow === wf && r.status === "completed" && !r.skipped_work) : null;
const isoDay = (iso, back) => new Date(Date.parse(iso + "T00:00:00Z") - back * 86400e3).toISOString().slice(0, 10);

function engineStatus() {
  const issues = [], alerts = openAlerts(), h = D.health;
  // The engine's own health: alerts about pages and sites have their own list and do not make the engine unwell.
  const OWN = /^(schedule|run-failed|run-idle|push-failed|breaker|stale-data|crawl-coverage|keep-modified|product-deadline)\b/;
  alerts.filter(a => a.severity === "critical" && OWN.test(a.key)).forEach(a => issues.push(["critical", tidyTitle(a.title)]));
  if (h && h.breaker_tripped) issues.push(["critical", "Amazon paused the engine's product lookups"]);
  if (h && h.site_guard_open && Object.keys(h.site_guard_open).length) issues.push(["warning", `New boxes are paused on ${andList(Object.keys(h.site_guard_open).map(siteName))}`]);
  if (h && h.affiliate_programs_error) issues.push(["critical", "Affiliate programs config failed to load"]);
  const weekly = lastWorkflowRun("weekly"), daily = lastWorkflowRun("daily"), rec = recordedRun();
  if (weekly && weekly.conclusion !== "success") issues.push(["critical", "The last full engine run did not finish"]);
  else if (!weekly && rec && rec.conclusion === "partial") issues.push(["warning", `Part of the last run failed (${rec.failed.join(", ")})`]);
  if (daily && daily.conclusion !== "success") issues.push(["warning", "The last daily box check did not finish"]);
  if (h && h.stale_sources.length) issues.push(["warning", "Some search data is out of date"]);
  alerts.filter(a => a.severity === "warning" && OWN.test(a.key)).forEach(a => issues.push(["warning", tidyTitle(a.title)]));
  const sev = issues.some(i => i[0] === "critical") ? "critical" : issues.length ? "warning" : "good";
  return { sev, issues, weekly, daily, rec };
}
function statusCard() {
  const st = engineStatus(), running = API.runs.filter(r => r.status !== "completed");
  const verified = Boolean(st.weekly || st.rec);
  const line = st.sev === "good" ? (verified ? "The engine is running normally" : "Engine status is not verified") : st.sev === "warning" ? "The engine is running, with a limit" : "The engine needs your attention";
  const why = st.issues.length ? `${esc(st.issues[0][1])}${st.issues.length > 1 ? ` and ${plural(st.issues.length - 1, "more thing")}` : ""}.` : (verified ? "The last runs recorded no problem." : "No full run result is available. Review Activity before relying on automation.");
  const full = st.weekly ? `${esc(ago(st.weekly.updated_at || st.weekly.created_at))} · ${esc(runState(st.weekly)[1].toLowerCase())}`
    : D.last_run && D.last_run.finished ? `${esc(ago(D.last_run.finished))}${st.rec ? ` · ${esc(runState(st.rec)[1].toLowerCase())}` : ""}` : "Not recorded yet";
  const lr = D.last_refresh, boxes = st.daily ? `${esc(ago(st.daily.updated_at || st.daily.created_at))} · ${esc(runState(st.daily)[1].toLowerCase())}` : lr ? `${esc(ago(lr.finished))}${lr.result && lr.result !== "success" ? ` · ${esc(lr.result)}` : ""}` : "Not recorded yet";
  const next = nextRun(), live = missing(["product_boxes"]).length ? D.today_summary?.boxes?.live : Object.keys(liveBoxes()).length;
  const fact = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;
  const now = running.length ? `<p class="sc-now"><span class="spin" aria-hidden="true"></span>Working right now: ${running.map(r => esc(r.action && ACTIONS[r.action] ? ACTIONS[r.action].label + (r.target ? " on " + shortUrl(r.target) : "") : WORKFLOW_NAME[r.workflow] || r.name)).join(", ")}</p>` : "";
  return `<section class="card status sev-${st.sev}" aria-label="Engine status">
    <div class="sc-main"><span class="sc-badge" aria-hidden="true"><svg viewBox="0 0 24 24">${ICON[st.sev]}</svg></span>
      <div><h2 class="sc-line">${line}</h2><p class="sc-why">${why}</p>${now}</div></div>
    <dl class="sc-facts">${fact("Last full run", full)}${fact("Product boxes checked", boxes)}${next ? fact("Next full run", esc(when(next))) : ""}${fact("Product boxes live", live == null ? "…" : num(live))}</dl>
    <div class="sc-acts"><div class="acts" data-acts>${slot("run-weekly", "", "", "primary")}${slot("refresh-boxes")}${slot("plan-new")}</div>${roNote()}<p class="small" data-api-error></p></div>
  </section>`;
}

/* The open items as a list. The Command Center shows the first few that need a person; Today shows them all. */
function needsYou(title = "Needs you", limit = 99) {
  const all = openItems(), mine = all.filter(i => !i.own), own = all.filter(i => i.own), shown = mine.slice(0, limit);
  const row = (i, n) => `<li class="sev-${esc(i.sev)}"><span class="rank">${n + 1}</span>
      <div class="td-t"><b>${esc(i.title)}</b>${i.how ? `<span>${esc(i.how)}</span>` : ""}<span class="td-m">${status(i.sev, SEV_LABEL[i.sev])}${i.sites.length && !i.sites.every(d => i.title.includes(siteName(d))) ? `<span class="muted">${esc(andList(i.sites.map(siteName)))}</span>` : ""}</span></div>
      <div class="td-a">${i.act ? slot(i.act[0], "", i.act[1], "sm") : ""}<a class="btn sm" href="${esc(i.go[0])}">${esc(i.go[1])}</a></div></li>`;
  const rest = mine.length - shown.length;
  const engine = own.length ? `<div class="own"><b>${icon("bolt")}The engine is on it</b><ul>${own.map(i => `<li><a href="${esc(i.go[0])}">${esc(i.title)}</a><span class="muted">${esc(i.how)}</span></li>`).join("")}</ul></div>` : "";
  const body = (shown.length ? `<ol class="todo">${shown.map(row).join("")}</ol>` : `<div class="empty">${status("good", "Nothing needs you right now.")}<p class="muted small">The engine keeps working on its own. Check back after the next run.</p></div>`) +
    (rest > 0 ? `<p class="small" style="margin-top:14px"><a href="#/today">${plural(rest, "more item")}</a></p>` : limit < 99 ? "" : engine);
  return card(title, body, mine.length ? plural(mine.length, "open item") : "All clear", limit < 99 ? `<a class="btn sm" href="#/findings">All findings</a>` : "");
}

function didCard() {
  if (D && D.parts && Object.hasOwn(D.parts, "edits") && D.today_summary?.edits) {
    const s = D.today_summary.edits;
    if (!s.total) return card("What the engine did", `<p class="muted">The engine has not changed any page yet.</p>`, "", `<a class="btn sm" href="#/activity">All changes</a>`);
    const summary = Object.entries(s.week_counts || {}).sort((a, b) => b[1] - a[1]).map(([c, n]) => `<span class="chip tone-${EDIT_TONE[c] || "info"}"><b>${num(n)}</b> ${esc(editCount(c, n))}</span>`).join("");
    const rows = (s.recent || []).map(e => {
      const stale = /live_stale_cache/.test(e.detail || "");
      const tone = EDIT_TONE[e.change] || "info";
      return `<li><span class="dot tone-${tone}" aria-hidden="true"></span><div class="dd-t"><b>${esc(PLAIN_EDIT[e.change] || String(e.change).replace(/_/g, " "))}</b>
          <a href="#" data-open="${esc(e.url)}">${esc(shortUrl(e.url))}</a><span class="sub">${esc(siteName(e.site))} · ${day(e.date, 1)}${dailyRun(e.run) ? " · daily check" : ""}${stale ? " · visitors may still see the old copy" : ""}</span></div>
        <div class="td-a">${stale ? slot("purge-page", e.url, "Clear cache", "sm") : ""}${e.undoable ? slot("undo-change", e.url, "Undo", "sm") : ""}</div></li>`;
    }).join("");
    return card("What the engine did", `<p class="did-sum"><b>${plural(s.week_count, "change")}</b> to ${plural(s.week_pages, "page")} in the week to ${day(s.latest, 1)}</p><div class="chips-row">${summary}</div><ul class="did">${rows}</ul>`,
      "", `<a class="btn sm" href="#/activity">All changes</a>`);
  }
  const E = D.edits;
  if (!E.length) {
    const live = D.fixes.filter(f => f.status === "fixed");
    return card("What the engine did", live.length ? fixTable(live.slice(0, 6)) : `<p class="muted">The engine has not changed any page yet.</p>`, "", `<a class="btn sm" href="#/activity">All changes</a>`);
  }
  const latest = E[0].date, since = isoDay(latest, 6), week = E.filter(e => e.date >= since);
  const counts = {};
  week.forEach(e => (counts[e.change] = (counts[e.change] || 0) + 1));
  const pages = new Set(week.map(e => e.url)).size;
  const summary = Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([c, n]) => `<span class="chip tone-${EDIT_TONE[c] || "info"}"><b>${num(n)}</b> ${esc(editCount(c, n))}</span>`).join("");
  const newest = new Map();
  // E is newest day first, ledger order within a day: as in buildFixed, the later row of a day wins
  E.forEach((e, i) => { const n = newest.get(e.url); if (n === undefined || e.date >= E[n].date) newest.set(e.url, i); });
  const rows = E.slice(0, 7).map((e, i) => {
    const stale = /live_stale_cache/.test(e.detail || "");
    const tone = EDIT_TONE[e.change] || "info";
    return `<li><span class="dot tone-${tone}" aria-hidden="true"></span><div class="dd-t"><b>${esc(PLAIN_EDIT[e.change] || String(e.change).replace(/_/g, " "))}</b>
        <a href="#" data-open="${esc(e.url)}">${esc(shortUrl(e.url))}</a><span class="sub">${esc(siteName(e.site))} · ${day(e.date, 1)}${dailyRun(e.run) ? " · daily check" : ""}${stale ? " · visitors may still see the old copy" : ""}</span></div>
      <div class="td-a">${stale ? slot("purge-page", e.url, "Clear cache", "sm") : ""}${UNDOABLE.has(e.change) && newest.get(e.url) === i ? slot("undo-change", e.url, "Undo", "sm") : ""}</div></li>`;
  }).join("");
  return card("What the engine did", `<p class="did-sum"><b>${plural(week.length, "change")}</b> to ${plural(pages, "page")} in the week to ${day(latest, 1)}</p><div class="chips-row">${summary}</div><ul class="did">${rows}</ul>`,
    "", `<a class="btn sm" href="#/activity">All changes</a>`);
}

const whyOf = codes => { const known = codes.filter(c => GAP_TEXT[c]).map(c => GAP_TEXT[c]); const first = known.length ? known.slice(0, 2) : codes.filter(c => issue(c).to_fix).slice(0, 1).map(c => issue(c).short || issue(c).label); return first.join(". ") || "Room to earn more"; };
const GAP_TEXT = { no_amazon_links: "No Amazon links yet", first_link_very_late: "First Amazon link is far down the page", first_link_late: "First Amazon link is halfway down",
  demand_page_not_in_google: "Visitors want it, but Google has not indexed it" };
function opportunities(limit = 5, title = "Room to grow") {
  const early = D && D.parts && Object.hasOwn(D.parts, "pages") && Array.isArray(D.today_summary?.opportunities);  // the pages are not in yet
  const list = early ? D.today_summary.opportunities.slice(0, limit)
    : QUEUE.filter(pg => !REGRESS.has(pg.url) && !handled(pg)).slice(0, limit).map(pg => ({ url: pg.url, path: pg.path, site_name: pg.s.name, codes: pg.codes, search: pg.search, aclicks: pg.aclicks,
        impressions: (pg.gimpr || 0) + (pg.bimpr || 0), wordpress: pg.s.wordpress, live_box: Boolean(liveBoxes()[pg.url]), planned_box: boxPlan()[pg.url] !== undefined, removed_box: Boolean(removedBoxes()[pg.url]) }));
  if (!list.length) return card(title, `<div class="empty">${status("good", "The work queue is clear.")}<p class="muted small">No matching opportunities were found in the available data.</p></div>`);
  const rows = list.map(pg => {
    const act = !pg.wordpress ? "" : pg.live_box ? slot("rebuild-box", pg.url, "Rebuild box", "sm") : pg.planned_box && !pg.removed_box ? slot("rebuild-box", pg.url, "Add box now", "sm") : "";
    return `<li><div class="dd-t"><a href="#" data-open="${esc(pg.url)}"><b>${esc(pg.path)}</b></a><span class="sub">${esc(pg.site_name)}</span><span class="sub">${esc(whyOf(pg.codes || []))}</span></div>
      <div class="opp-n"><b>${num(pg.impressions || 0)}</b><span>seen</span><b>${num(pg.search || 0)}</b><span>${pg.search === 1 ? "click" : "clicks"}</span></div>${act ? `<div class="td-a">${act}</div>` : ""}</li>`;
  }).join("");
  return card(title, `<ul class="did opp">${rows}</ul>`, "Pages people already search for", `<a class="btn sm" href="#/queue">Work queue</a>`);
}

function progressCard() {
  // As boxCounts(): planned pages without a live box are the ones still to place, each page counted once.
  const S = D.sites, useSum = Boolean(D && D.parts && Object.hasOwn(D.parts, "product_boxes") && D.today_summary?.boxes);
  const lb = liveBoxes(), live = useSum ? D.today_summary.boxes.live : Object.keys(lb).length;
  const todo = useSum ? D.today_summary.boxes.todo : Object.keys(boxPlan()).filter(u => !lb[u]).length, planned = live + todo;
  const ins = sum(S, s => s.google_inspected), idx = sum(S, s => s.google_indexed);
  const meter = (label, have, of, noteHtml) => `<div class="pm"><div class="pm-top"><span>${label}</span><b>${num(have)}<span class="of"> of ${num(of)}</span></b></div>
    <div class="progress" role="img" aria-label="${esc(label)}: ${num(have)} of ${num(of)}"><i style="width:${(of ? Math.min(1, have / of) * 100 : 0).toFixed(1)}%"></i></div><p class="small muted">${noteHtml}</p></div>`;
  const clicks = (key, name, now28) => {
    const tr = D.trend, weeks = tr && tr.dates && tr.dates.length ? weekly(tr, key) : [];
    const last = weeks.slice(-4), prev = weeks.slice(-8, -4);
    const a = last.length === 4 ? sum(last, w => w.v) : now28, b = prev.length === 4 ? sum(prev, w => w.v) : null;
    const d = b ? (a - b) / b : null;
    // The weekly sums end on the last day every engine reported, so name that window: it can differ from the
    // engine's own 28-day page window that the Overview and site cards use. A week with a missing day is
    // dropped, so only print the dates when the four weeks are back to back.
    const span = last.length === 4 && Date.parse(last[3].d) - Date.parse(last[0].d) === 21 * 864e5 ? `${day(new Date(Date.parse(last[0].d) - 6 * 864e5).toISOString(), 1)} to ${day(last[3].d, 1)}` : "4 weeks";
    const trendTxt = d == null ? "Too little history to compare yet" : Math.abs(d) < 0.03 ? "About the same as the 4 weeks before" : `${d > 0 ? "Up" : "Down"} ${Math.round(Math.abs(d) * 100)}% on the 4 weeks before`;
    return `<div class="pm"><div class="pm-top"><span>${name} clicks · ${span}</span><b>${num(a)}</b></div>${spark(weeks.slice(-12).map(w => ({ d: w.d, v: w.v })), `${name} clicks per week`, "weeks", 320)}
      <p class="small ${d == null ? "muted" : d >= 0.03 ? "up" : d <= -0.03 ? "down" : "muted"}">${trendTxt}</p></div>`;
  };
  return card("Progress", `<div class="pms">
      ${live || planned ? meter("Product boxes live", live, planned, `${num(todo)} more planned · checked every day`) : ""}
      ${ins ? meter("Pages in Google's index", idx, ins, `<a href="#/pages?gidx=not">See the pages Google left out</a>`) : ""}
      ${safe(() => clicks("bing", "Bing", sum(S, s => s.bing_clicks_28 ?? 0)), "")}
      ${safe(() => clicks("google", "Google", sum(S, s => s.google_clicks_28 ?? 0)), "")}
    </div>`, "", `<a class="btn sm" href="#/overview">Overview</a>`);
}

// Why commercial pages earn nothing (data/monetization-gaps.json via `ace gaps`): one reason per page,
// the first that holds, and who acts on it. Counts come from the whole file; the list is the top by demand.
function gapsCard() {
  const G = D.monetization_gaps;
  if (!G || !G.total) return "";
  const T = G.text || {}, cap = t => t.charAt(0).toUpperCase() + t.slice(1), why = k => cap(String(T[k] || k.replace(/_/g, " ")));
  const reasons = Object.entries(G.by_reason || {}).sort((a, b) => b[1] - a[1]), max = Math.max(1, ...reasons.map(r => r[1]));
  const chips = reasons.map(([k, n]) => `<div class="meter"><span class="lbl">${esc(why(k))}</span><span class="num">${plural(n, "page")}</span><span class="bar"><i style="width:${(n / max * 100).toFixed(1)}%"></i></span></div>`).join("");
  const rows = (G.pages || []).slice(0, 8).map(g => `<tr class="row" data-open="${esc(g.url)}" tabindex="0"><td class="page"><span class="path">${esc(pathOf(g.url))}</span><span class="sub">${esc(siteName(g.site))}</span></td>
      <td>${esc(why(g.reason))}${g.detail ? `<span class="sub">${esc(String(g.detail).replace(/_/g, " "))}</span>` : ""}</td><td class="n">${num(g.impressions)}</td><td class="fit">${g.owner === "owner" ? "You" : `<span class="chip auto">${icon("bolt")}Engine</span>`}</td></tr>`).join("");
  return card("Commercial pages without Amazon links", `<p class="muted" style="margin-bottom:16px">${plural(G.total, "live commercial page")} carry no Amazon link. ${num(G.owner_actions)} wait on a decision of yours.</p>
    <div class="gaps"><div class="meters">${chips}</div><div class="scroll"><table><thead><tr><th class="page">Most search demand first</th><th>Why there is no link</th><th class="n">Impressions</th><th class="fit">Next move</th></tr></thead><tbody>${rows}</tbody></table></div></div>`, `Crawl of ${esc(day(G.report))}`);
}

function today() {
  const date = new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  const fast = Boolean(D.today_summary);
  const cardFor = (title, fn) => (fast ? part(title, fn) : later(WORK, title, fn));
  return head("Today", `${esc(date)} · ${plural(D.sites.length, "site")} · data from ${day(D.generated)}`) +
    `<div class="stack">
      <div class="grid today"><div class="stack">${part("Needs you", needsYou)}</div>
        <div class="stack">${cardFor("What the engine did", didCard)}${cardFor("Progress", progressCard)}</div></div>
      ${part("Commercial pages without Amazon links", gapsCard)}
    </div>`;
}

/* ---------- Command Center ----------
   The first screen: commission, measurement coverage, search, index and affiliate clicks, blockers,
   the top missions and the owner's decisions, all from data.json (no part is fetched for it). Every
   figure says where it comes from; one without a current measurement says unknown, never 0 or OK. */
const CURRENT_REVENUE = ["measured", "measured_zero"];
const basis = (kind, text) => `<span class="basis basis-${kind}">${esc(text)}</span> `;
function commissionTile() {
  const R = D.revenue_summary, expected = [...new Set(D.sites.flatMap(s => s.revenue_tags || []))];
  const states = expected.map(t => [t, (R && R.tags && R.tags[t]) || { state: "missing" }]);
  const current = states.filter(([, v]) => CURRENT_REVENUE.includes(v.state)), stale = states.filter(([, v]) => v.state === "stale");
  if (!R) return kpi("Net commission", "Unknown", "No commission state in this build", "Rebuild the dashboard to see it.");
  if (!expected.length) return kpi("Net commission", "Unknown", "No tracking ID is set", "Set tags or default_tag in sites.yaml.");
  if (!current.length) return kpi("Net commission", "Unknown", stale.length ? "The imported reports are out of date" : "No Associates report imported", stale.length
    ? `Associates data is stale for ${plural(stale.length, "tracking ID")} of ${num(expected.length)} (older than ${plural(R.stale_days, "day")}). Import a newer export (ace associates).`
    : `No Associates export covers any of the ${plural(expected.length, "tracking ID")}. Import one (ace associates); until then commission is unknown, not $0.`);
  const amount = sum(current, ([, v]) => Number.isFinite(v.earnings_recent) ? v.earnings_recent : v.earnings);
  const newest = current.map(([, v]) => v.newest_day).filter(Boolean).sort().at(-1);
  const partial = current.length < expected.length;
  return kpi(partial ? "Net commission (partial)" : "Net commission", moneyUsd(amount), basis("measured", "Measured") + `${num(current.length)} of ${plural(expected.length, "tracking ID")}`,
    `Associates exports for ${num(current.length)} of ${plural(expected.length, "tracking ID")}${newest ? `, through ${day(newest, 1)}` : ""}, as the reports state it (net of returns where Amazon nets them).${partial ? " Other IDs are unknown; refunds or earnings may move the final total in either direction." : ""}`);
}
const kpi = (label, value, note, about = "") => `<div class="tile"><div class="label">${esc(label)}${about ? `<button type="button" class="why" aria-label="${esc(`${label}: ${about}`)}" data-tip="${esc(esc(about))}">?</button>` : ""}</div><div class="value">${value}</div>${note ? `<div class="delta">${note}</div>` : ""}</div>`;
function indexationTile() {
  const S = D.sites, ins = sum(S, s => s.google_inspected), idx = sum(S, s => s.google_indexed);
  if (!ins) return kpi("In Google's index", "–", "Not inspected yet", "No page has been through Google's URL Inspection yet.");
  return kpi("In Google's index", pct(idx / ins), `${num(idx)} of ${num(ins)} pages. <a href="#/pages?gidx=not">See the rest</a>`, "Google's own verdict for each page, from Search Console's URL Inspection.");
}
function affiliateTile() {
  const S = D.sites, withGa = S.filter(s => s.has_ga), warn = S.filter(s => s.ga_health).length;
  if (!withGa.length) return kpi("Amazon clicks", "–", "Not measured", "No Analytics data yet, so clicks to Amazon are not measured.");
  return kpi("Amazon clicks", num(sum(withGa, s => s.ga_clicks)), `${num(withGa.length)} of ${plural(S.length, "site")} measured${warn ? `, ${num(warn)} with a tracking warning` : ""}`, "Visitors who clicked through to Amazon in the last four weeks, as recorded by Google Analytics.");
}
function blockersTile() {
  const items = openItems().filter(i => !i.own), crit = items.filter(i => i.sev === "critical").length;
  return kpi("Critical issues", num(crit), items.length ? `${plural(items.length, "open item")} in all. <a href="#/today">See them</a>` : "Nothing open in this report", "Each kind of problem counts once, however many sites it affects.");
}
function boxesTile() {
  const B = D.today_summary?.boxes || boxCounts(), todo = B.todo || 0;
  return kpi("Product boxes live", num(B.live), todo ? `${num(todo)} more planned` : "Every planned box is live", "Boxes the engine placed and checks against Amazon every day.");
}
function toFixTile() {
  const n = sum(D.sites, s => s.to_fix), h = D.history, d = h.length > 1 ? h.at(-1).to_fix - h.at(-2).to_fix : null;
  return kpi("Pages to fix", num(n), d == null ? "" : d ? `${signed(d)} since ${day(D.previous, 1)}` : `No change since ${day(D.previous, 1)}`, "Pages with a finding that costs clicks or commission.");
}
/* The last four full weeks against the four before them, Google and Bing, ending on the last day both reported. */
function searchChange() {
  const tr = D.trend;
  if (!Array.isArray(tr?.dates) || !tr.dates.length || !["google", "bing"].every(k => Array.isArray(tr[k]) && tr[k].length === tr.dates.length)) return null;
  const by = new Map(), has = ENGINES.filter(([k]) => tr[k].some(v => v != null)).map(e => e[0]);
  for (const k of has) for (const w of weekly(tr, k)) by.set(w.d, { ...(by.get(w.d) || { d: w.d }), [k]: w.v });
  const weeks = [...by.values()].filter(w => has.every(k => w[k] != null)).sort((a, b) => a.d.localeCompare(b.d)).slice(-12);
  if (!weeks.length) return null;
  weeks.forEach(w => (w.v = sum(has, k => w[k])));
  const last = weeks.slice(-4), prev = weeks.slice(-8, -4), whole = weeks.length >= 8 && Date.parse(last[3].d) - Date.parse(prev[0].d) === 49 * 864e5;
  const pair = f => { const now = sum(last, f), was = sum(prev, f); return { now, was, d: whole && was ? (now - was) / was : null }; };
  return { weeks, has, whole, all: pair(w => w.v), google: pair(w => w.google), bing: pair(w => w.bing), from: isoDay(last[0].d, 6), to: last.at(-1).d };
}
const siteChange = s => {
  const v = s.weeks?.v || [], last = v.slice(-4), prev = v.slice(-8, -4);
  if (last.length < 4 || last.some(x => x == null)) return null;
  const now = sum(last, x => x);
  return { now, was: prev.length === 4 && prev.every(x => x != null) ? sum(prev, x => x) : null };
};
/* A percentage of a handful of clicks says nothing, so a small base shows the difference in clicks. */
const delta = (now, was) => {
  if (now == null || was == null) return `<span class="dl flat">–</span>`;
  const d = now - was, big = was >= 40, flat = big ? Math.abs(d / was) < 0.03 : d === 0;
  return `<span class="dl ${flat ? "flat" : d > 0 ? "up" : "down"}">${flat ? "Steady" : `<svg viewBox="0 0 12 12" aria-hidden="true"><path d="${d > 0 ? "M6 2.5 10.5 9h-9z" : "M6 9.5 1.5 3h9z"}" fill="currentColor"/></svg>${big ? Math.round(Math.abs(d / was) * 100) + "%" : `${num(Math.abs(d))} ${Math.abs(d) === 1 ? "click" : "clicks"}`}<span class="sr-only"> ${d > 0 ? "up" : "down"}</span>`}</span>`;
};
function weekBars(c) {
  const max = Math.max(1, ...c.weeks.map(w => w.v)), n = c.weeks.length;
  const cols = c.weeks.map((w, i) => {
    const group = i >= n - 4 ? "now" : i >= n - 8 ? "was" : "old", split = c.has.map(k => `${ENGINES.find(e => e[0] === k)[1]} ${num(w[k])}`).join("<br>");
    return `<div class="wk ${group}" data-tip="${esc(`<b>${day(isoDay(w.d, 6), 1)} to ${day(w.d, 1)}</b><br>${plural(w.v, "click")}<br>${split}`)}"><span class="wk-p"><span class="wk-v">${num(w.v)}</span><span class="wk-b" style="--h:${(w.v / max).toFixed(3)}">${c.has.includes("bing") ? `<i class="bing" style="flex-grow:${w.bing}"></i>` : ""}${c.has.includes("google") ? `<i class="google" style="flex-grow:${w.google}"></i>` : ""}</span></span><span class="wk-d">${day(w.d, 1)}</span></div>`;
  }).join("");
  const label = `Search clicks per week: ${c.weeks.map(w => `${day(w.d, 1)} ${num(w.v)}`).join(", ")}`;
  return `<div class="wk-top"><h2>Search clicks per week</h2><div class="legend">${ENGINES.filter(e => c.has.includes(e[0])).map(([, name, color]) => `<span><i style="background:${color}"></i>${name}</span>`).join("")}</div></div>
    <div class="wks" role="img" aria-label="${esc(label)}" style="--n:${n}">${cols}</div>${c.whole ? `<div class="wk-k" style="--n:${n}" aria-hidden="true"><span class="was">Four weeks before</span><span class="now">Last four weeks</span></div>` : ""}`;
}
/* The first thing on the first screen: is search traffic growing or falling, by how much, and where. */
function verdictCard() {
  const c = searchChange(), empty = `<section class="card verdict"><div class="vd-t"><h2 class="vd-h">No search history yet</h2><p class="vd-s">No complete daily search series is available, so no trend is shown. Connect Search Console and Bing in <a href="#/controls">Controls</a>.</p></div></section>`;
  if (!c) return empty;
  const { now, was, d } = c.all, dir = d == null ? "flat" : d <= -0.03 ? "down" : d >= 0.03 ? "up" : "flat";
  const line = d == null ? `${num(now)} search clicks in the last four weeks` : dir === "flat" ? "Search clicks are holding steady" : `Search clicks are ${dir} ${Math.round(Math.abs(d) * 100)}% in four weeks`;
  const text = d == null ? `Up to ${day(c.to, 1)}. There is too little history for a fair comparison yet.` : `${num(now)} clicks from ${day(c.from, 1)} to ${day(c.to, 1)}, against ${num(was)} in the four weeks before.`;
  const engines = ENGINES.filter(e => c.has.includes(e[0])).map(([k, name, color]) => `<div><dt><i style="background:${color}"></i>${name}</dt><dd><b>${num(c[k].now)}</b>${delta(c[k].now, c.whole ? c[k].was : null)}</dd></div>`).join("");
  const moves = D.sites.map(s => ({ s, c: siteChange(s) })).filter(x => x.c && x.c.was != null).map(x => ({ s: x.s, d: x.c.now - x.c.was }));
  const side = moves.filter(m => (dir === "up" ? m.d > 0 : m.d < 0)).sort((a, b) => Math.abs(b.d) - Math.abs(a.d)).slice(0, 3);
  const other = moves.filter(m => (dir === "up" ? m.d < 0 : m.d > 0)).sort((a, b) => Math.abs(b.d) - Math.abs(a.d)).slice(0, 1);
  const chip = m => `<a class="mv ${m.d > 0 ? "up" : "down"}" href="#/site/${encodeURIComponent(m.s.domain)}">${esc(m.s.name)} <b>${signed(m.d)}</b></a>`;
  return `<section class="card verdict ${dir}" aria-label="Search traffic"><div class="vd-t"><h2 class="vd-h">${line}</h2><p class="vd-s">${text}</p><dl class="vd-e">${engines}</dl>
      ${side.length ? `<div class="vd-m"><span class="muted small">${dir === "up" ? "Most of the gain" : dir === "down" ? "Most of the loss" : "Biggest moves"}, in clicks</span><div>${side.map(chip).join("")}${other.map(chip).join("")}</div></div>` : ""}</div>
    <div class="vd-c">${weekBars(c)}</div></section>`;
}
/* Every site on one line, so the nine can be compared at a glance. */
function portfolioCard() {
  const rows = [...D.sites].map(s => ({ s, c: siteChange(s) })).sort((a, b) => (b.c?.now ?? -1) - (a.c?.now ?? -1));
  const max = Math.max(1, ...rows.map(r => r.c?.now || 0));
  const guard = s => {
    if (!s.wordpress) return status("info", "Report only");
    const g = D.guard?.sites?.[s.domain];
    return g?.state === "open" ? status("warning", "New boxes paused") : status("good", "Working");
  };
  const body = rows.map(({ s, c }) => {
    const share = s.google_inspected ? s.google_indexed / s.google_inspected : null;
    const pts = (s.weeks?.v || []).map((v, i, all) => ({ d: isoDay(s.weeks.end, 7 * (all.length - 1 - i)), v }));
    return `<tr class="row" data-href="#/site/${encodeURIComponent(s.domain)}" tabindex="0"><td class="pf-s"><a href="#/site/${encodeURIComponent(s.domain)}"><b>${esc(s.name)}</b></a><span class="sub">${esc(s.domain)}</span></td>
      <td class="pf-x">${spark(pts, `${s.name}: search clicks per week`, "weeks", 104)}</td>
      <td class="n pf-c"><b>${c ? num(c.now) : "–"}</b><span class="inbar"><i style="width:${((c?.now || 0) / max * 100).toFixed(1)}%"></i></span></td><td class="pf-d">${delta(c?.now, c?.was)}</td>
      <td class="n" data-l="In Google">${share == null ? "–" : `<span class="${share < 0.25 ? "lo" : ""}">${pct(share)}</span>`}<span class="sub">${share == null ? "" : `${num(s.google_indexed)} of ${num(s.google_inspected)}`}</span></td>
      <td class="n" data-l="Amazon">${s.has_ga ? num(s.ga_clicks) : "–"}</td><td class="n" data-l="Boxes">${num(s.boxes_live)}</td><td class="n" data-l="To fix">${num(s.to_fix)}</td><td class="fit pf-g" data-l="Engine">${guard(s)}</td></tr>`;
  }).join("");
  return card("Your sites", `<div class="scroll paged"><table class="pf"><thead><tr><th>Site</th><th>12 weeks</th><th class="n">Search clicks</th><th>Change</th><th class="n">In Google</th><th class="n">Amazon clicks</th><th class="n">Boxes live</th><th class="n">Pages to fix</th><th>Engine</th></tr></thead><tbody>${body}</tbody></table></div>`,
    "Last four weeks against the four before", `<a class="btn sm" href="#/overview">Overview</a>`);
}
function editorialCard() {
  const review = D.editorial_review;
  if (!review) return "";
  const number = n => Number.isFinite(n) ? num(n) : "unknown";
  const fact = (label, v) => `<div><dt>${label}</dt><dd>${v}</dd></div>`;
  const rows = review.proposals.map(r => `<li><div class="ed-t"><a href="#" data-open="${esc(r.url)}"><b>${esc(pathOf(r.url))}</b></a><span class="sub">${esc(siteName(r.site))}</span><p>${esc(r.task)}</p><span class="sub">How to judge it: ${esc(r.metric.charAt(0).toLowerCase() + r.metric.slice(1))}</span></div>
      <dl class="stats">${fact("Impressions", number(r.impressions))}${fact("Google clicks", number(r.gsc_clicks))}${fact("Click rate", r.ctr_pct == null ? "unknown" : number(r.ctr_pct) + "%")}${fact("Position", number(r.position))}</dl></li>`).join("");
  const holds = Object.entries(review.holds || {}).sort((a,b) => b[1] - a[1]).map(([why,n]) => `<li><b>${num(n)}</b> ${esc(why)}</li>`).join("");
  return card("Editorial review", `${rows ? `<ul class="ed">${rows}</ul>` : '<p class="muted">No page passes every check for an edit in this report.</p>'}
    ${holds ? `<details class="numbers"><summary>Why other pages were left out</summary><ul class="holds">${holds}</ul></details>` : ""}`,
    "One careful edit at a time. Nothing here publishes anything.");
}

function command() {
  const date = new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  const fast = Boolean(D.today_summary);
  const cardFor = (title, fn) => (fast ? part(title, fn) : later(WORK, title, fn));
  return head("Command Center", `${esc(date)} · ${plural(D.sites.length, "site")} · data from ${day(D.generated)}`) +
    `<div class="stack command-home">
      ${part("Search traffic", verdictCard)}
      <div class="tiles command-kpis">
        ${part("Net commission", commissionTile)}
        ${part("Amazon clicks", affiliateTile)}
        ${part("Google index", indexationTile)}
        ${part("Product boxes", boxesTile)}
        ${part("Pages to fix", toFixTile)}
        ${part("Critical issues", blockersTile)}
      </div>
      <div class="command-bento">
        <div class="command-decisions">${part("Do this next", () => needsYou("Do this next", 6))}</div>
        <div class="command-side"><div class="command-status">${part("Engine status", statusCard)}</div>
        <div class="command-missions">${cardFor("Room to grow", () => opportunities(4))}</div></div>
      </div>
      ${part("Your sites", portfolioCard)}
      ${part("Editorial review", editorialCard)}
    </div>`;
}

/* ---------- Overview ---------- */
const g28 = s => s.google_clicks_28 ?? null, b28 = s => s.bing_clicks_28 ?? null;
function sinceLast() {
  if (!D.previous) return `<p class="muted">This is the first report, so there is nothing to compare with yet.</p>`;
  const moved = Object.keys(D.issues).map(c => ({ c, t: trend(c) })).filter(x => x.t && x.t.now !== x.t.was);
  const rows = moved.filter(x => issue(x.c).to_fix)
    .sort((a, b) => RANK[issue(a.c).severity] - RANK[issue(b.c).severity] || Math.abs(b.t.now - b.t.was) - Math.abs(a.t.now - a.t.was));
  const added = sum(D.sites, s => s.new_pages), gone = sum(D.sites, s => s.gone_pages);
  return `<div class="kv" style="margin-bottom:12px"><span><b>${num(added)}</b> new pages</span><span><b>${num(gone)}</b> pages no longer listed</span></div>` +
    (rows.length ? `<div class="scroll"><table><thead><tr><th>Finding</th><th class="n">Before</th><th class="n">Now</th><th class="n">Change</th></tr></thead><tbody>${rows.map(({ c, t }) =>
      `<tr class="row" data-href="#/pages?issue=${c}" tabindex="0"><td><span class="sev-row" ${tipAttr(esc(issue(c).label))}>${status(issue(c).severity)}<span>${esc(issue(c).short || issue(c).label)}</span></span></td><td class="n">${num(t.was)}</td><td class="n">${num(t.now)}</td><td class="n"><b>${signed(t.now - t.was)}</b></td></tr>`).join("")}</tbody></table></div>
      <p class="small muted" style="margin-top:10px">A count also moves when a check is refined, not only when pages change.${moved.length > rows.length ? ` ${plural(moved.length - rows.length, "note-level count")} also changed: <a href="#/findings">all findings</a>.` : ""}</p>` : `<p class="muted">No count changed for findings that cost clicks or commission. <a href="#/findings">All findings</a></p>`);
}
function searchTile(label, S, key, clicks, impr) {
  const have = S.filter(s => clicks(s) != null);
  if (!have.length) return tile(label, "–", "No data yet");
  const tr = S.length > 1 ? D.trend : S[0].trend;
  const pts = tr && tr.dates ? weekly(tr, key).slice(-12).map(w => ({ d: w.d, v: w.v })) : [];
  const meta = key === "google" ? have[0].gsc_window : have[0].bing_window;
  return tile(`${label} · 4 weeks`, num(sum(have, clicks)), `${num(sum(have, impr))} impressions${meta?.start ? ` · ${day(meta.start, 1)} to ${day(meta.end, 1)}` : ""}`, spark(pts, `${label} per week`, "weeks"));
}
function indexTile(S) {
  const ins = sum(S, s => s.google_inspected), idx = sum(S, s => s.google_indexed);
  if (!ins) return tile("In Google's index", "–", "Not inspected yet");
  return tile("In Google's index", `${num(idx)}<span class="of"> of ${num(ins)}</span>`, `${pct(idx / ins)} of pages inspected`);
}
function indexHealth(s) {
  if (!s.google_inspected) return "";
  const share = s.google_indexed / s.google_inspected;
  return status(share < 0.25 ? "critical" : share < 0.75 ? "warning" : "good", `Google: ${num(s.google_indexed)} of ${num(s.google_inspected)} indexed`);
}
function overview() {
  const S = D.sites, withGa = S.filter(s => s.has_ga), noGa = S.filter(s => !s.has_ga);
  const earning = () => {
    const earners = P.filter(p => p.aclicks > 0).sort((a, b) => b.aclicks - a.aclicks).slice(0, 8);
    return earners.length
      ? bars(earners.map(p => ({ name: p.path, value: p.aclicks, open: p.url, tip: p.s.name })), "recorded Amazon clicks") +
        (noGa.length ? `<p class="small muted" style="margin-top:14px">No Analytics data for ${esc(noGa.map(s => s.name).join(", "))}.</p>` : "")
      : `<p class="muted">No Analytics data yet. The weekly run pulls it once the service account can read the Analytics properties (see <a href="#/controls">Controls</a>).</p>`;
  };
  const fix = () => bars(S.map(s => ({ name: s.name, value: s.to_fix, href: `#/site/${s.domain}`, tip: `of ${num(s.pages)} pages audited` })).sort((a, b) => b.value - a.value), "pages with a finding that costs clicks or commission");
  const siteCard = s => part(s.name || "A site", () => `<a class="card site" href="#/site/${esc(s.domain)}">
      <div class="top"><h3>${esc(s.name)}</h3><span class="dom">${esc(s.domain)}</span></div>
      <dl><div><dt>Google clicks</dt><dd>${num(g28(s))}</dd></div><div><dt>Bing clicks</dt><dd>${num(b28(s))}</dd></div><div><dt>Amazon clicks</dt><dd>${s.has_ga ? num(s.ga_clicks) : "–"}</dd></div></dl>
      ${split(s)}
      <p class="small muted" style="margin-top:8px">${num(s.early)} near top · ${num(s.late)} late · ${num(s.ok - s.with_links)} none</p>
      <div class="chips">${siteHealth(s)}${indexHealth(s)}${s.ga_health ? status("warning", s.ga_health.title) : ""}${s.with_links ? revenueChip(s.revenue) : ""}${s.has_gsc ? "" : status("info", "No Search Console data")}${s.onelink && s.onelink.checked && s.with_links && ONELINK_STATE[s.onelink.state] ? status(ONELINK_STATE[s.onelink.state][0], ONELINK_STATE[s.onelink.state][1]) : ""}</div>
    </a>`);
  return head("Overview", `${plural(S.length, "site")} · ${plural(P.length, "page")} audited${D.previous ? ` · compared with ${day(D.previous)}` : ""}`,
      `<a class="btn" href="downloads/pages.csv" download>${icon("down")}Download CSV</a>`) +
    `<div class="stack">
      <div class="tiles n6">
        ${part("Google clicks", () => searchTile("Google clicks", S, "google", g28, s => s.google_impr_28))}
        ${part("Bing clicks", () => searchTile("Bing clicks", S, "bing", b28, s => s.bing_impr_28))}
        ${part("Amazon clicks", () => tile("Amazon clicks", withGa.length ? num(sum(withGa, s => s.ga_clicks)) : "–", withGa.length ? `Recorded by Analytics on ${plural(withGa.filter(s => s.ga_clicks).length, "site")}` : "No Analytics data yet"))}
        ${part("Google index", () => indexTile(S))}
        ${part("Pages to fix", () => trendTile("Pages to fix", D.history, "to_fix"))}
        ${part("Product boxes", boxTile)}
      </div>
      ${part("Search clicks per day", () => trendCard("all", D.trend, "Search clicks per day", "All sites · Google and Bing"))}
      <section><div class="head" style="margin:8px 0 12px"><h2>Sites</h2><div class="right">${LEGEND}</div></div><div class="sites">${S.map(siteCard).join("")}</div></section>
      ${part("Since the last report", () => card("Since the last report", sinceLast(), D.previous ? `${day(D.previous, 1)} to ${day(D.generated, 1)}` : ""))}
      ${part("Affiliate programs", affiliatesCard)}
      <div class="grid cols-2">
        ${part("Pages sending the most people to Amazon", () => card("Pages sending the most people to Amazon", earning(), "Select a page for its detail"))}
        ${part("Pages to fix by site", () => card("Pages to fix by site", fix(), "Findings that cost clicks or commission"))}
      </div>
    </div>`;
}

/* ---------- Site ---------- */
function site(route) {
  const s = D.sites.find(x => x.domain === route.arg);
  if (!s) return head("Site not found", `No site called ${esc(route.arg)} is in the report.`);
  const i = D.sites.indexOf(s), own = P.filter(p => p.site === i), pack = packFor(s.domain);
  const codes = Object.entries(s.issues).sort((a, b) => RANK[issue(a[0]).severity] - RANK[issue(b[0]).severity] || b[1] - a[1]);
  const findingsHtml = () => codes.length ? `<div class="meters">${codes.map(([c, n]) => {
      const was = s.prev ? s.prev.issues[c] || 0 : null, d = was == null ? 0 : n - was;
      return `<a class="meter" href="#/pages?site=${esc(s.domain)}&issue=${c}">
      <span>${status(issue(c).severity)}<span class="lbl">${esc(issue(c).label)}</span></span><span class="num">${plural(n, "page")}${d ? ` (${signed(d)})` : ""}</span>
      <span class="bar"><i style="width:${Math.max(1, n / Math.max(1, s.pages) * 100).toFixed(1)}%"></i></span></a>`; }).join("")}</div>` : `<p>${status("good", "No findings on this site.")}</p>`;
  const tagBody = () => { const expected = new Set(s.expected_tags), tags = Object.entries(s.tags_seen).sort((a, b) => b[1] - a[1]); return (tags.length ? bars(tags.map(([t, n]) => ({ name: t, value: n, note: !expected.size ? "" : expected.has(t) ? "this site's ID" : "not this site's ID" })), "pages") : `<p class="muted">No tracking IDs found on this site's pages.</p>`) +
    `<p class="small muted" style="margin-top:14px">${s.expected_tags.length ? `Expected: ${s.expected_tags.map(t => `<code>${esc(t)}</code>`).join(" ")}` : "No tracking ID is configured for this site in <code>sites.yaml</code>."}</p>`; };
  const topBody = () => { const top = own.filter(p => p.score > 0).sort((a, b) => b.score - a.score).slice(0, 8); return top.length ? table(top, queueCols(false).filter(c => c.key !== "done"), {}) : `<p class="muted">No page on this site has measured demand and a gap to close. Add Search Console or analytics data to rank its pages.</p>`; };
  const gw = s.gsc_window, bw = s.bing_window;
  const search = () => `<ul class="steps" style="padding-left:18px">
      <li><b>Google</b> ${s.has_gsc ? `${plural(g28(s) ?? 0, "click")}, ${plural(s.google_impr_28 ?? 0, "impression")}, ${day(gw?.start, 1)} to ${day(gw?.end)}. ${plural(s.gsc_pages, "page")} had impressions. Property <code>${esc(gw?.property || s.gsc_property)}</code>.` : "No Search Console data for this site yet."}${sitemapLine(s)}</li>
      <li><b>Bing</b> ${s.has_bing ? `${plural(b28(s) ?? 0, "click")}, ${plural(s.bing_impr_28 ?? 0, "impression")}, ${day(bw.start, 1)} to ${day(bw.end)}. Bing names the page for ${bw.page_share_of_clicks == null ? "–" : pct(Math.min(1, bw.page_share_of_clicks))} of those clicks; ${plural(s.bing_pages, "page")} listed.${s.bing_crawl_errors ? ` ${plural(s.bing_crawl_errors, "URL")} with crawl errors.` : ""}` : "No Bing Webmaster data for this site yet."}</li>
      <li><b>IndexNow</b> ${num(s.submitted)} pages submitted, last on ${day(s.last_submission)}${s.submission_status ? ` (${esc(s.submission_status)})` : ""}.</li>
    </ul>`;
  const cov = Object.entries(s.coverage || {}).sort((a, b) => b[1] - a[1]);
  const fixes = D.fixes.filter(f => f.site === s.domain);
  const indexBody = () => cov.length
    ? bars(cov.map(([c, n]) => ({ name: coverageShort(c), value: n, href: `#/pages?site=${encodeURIComponent(s.domain)}&gidx=${encodeURIComponent(c)}`, tip: D.coverage_advice[c] || c })), "pages") +
      `<p class="small muted" style="margin-top:14px">Google's own verdict for ${plural(s.google_inspected, "page")} (URL Inspection), checked ${day(s.inspected_at)}. Select a state for its pages; hover for what it means.</p>`
    : `<p class="muted">No page on this site has been inspected yet. The next run checks every page with Google's URL Inspection.</p>`;
  const ga = s.ga;
  const gaBody = () => !ga ? `<p class="muted">No Analytics property is configured for this site (<code>ga4_properties</code> in sites.yaml).</p>` :
    (s.ga_health ? `<p style="margin-bottom:12px">${status("warning", s.ga_health.title)} <span class="muted small">${esc(s.ga_health.detail)}</span></p>` : "") +
    gaAuditBody(s.ga_audit) +
    `<div class="kv" style="margin-bottom:12px"><span>Property <b>${esc(ga.property || "none")}</b></span><span><b>${num(ga.sessions)}</b> sessions</span><span><b>${num(ga.organic_sessions)}</b> organic</span><span><b>${num(ga.amazon_clicks)}</b> Amazon clicks</span><span>${day(ga.start, 1)} to ${day(ga.end)}</span></div>` +
    (s.ga_sources.length ? `<div class="scroll"><table><thead><tr><th>Source / medium</th><th class="n">Sessions</th><th class="n">Engaged</th></tr></thead><tbody>${s.ga_sources.slice(0, 8).map(r => `<tr><td>${esc(r.source)} / ${esc(r.medium)}</td><td class="n">${num(+r.sessions)}</td><td class="n">${pct(+r.sessions ? +r.engaged_sessions / +r.sessions : null)}</td></tr>`).join("")}</tbody></table></div>` : "");
  const moved = s.new_pages == null ? "" : ` · ${num(s.new_pages)} new since ${day(D.previous, 1)}`;
  return head(s.name, `${esc(s.domain)} · ${plural(s.pages, "page")} audited${moved}${s.wordpress ? "" : " · not WordPress, so the engine cannot edit it"}`,
      ext("https://" + s.domain + "/", "Open site") + (pack ? packLink(pack, "Action pack") : "") + `<a class="btn" href="#/pages?site=${esc(s.domain)}">All pages</a>`, `<a href="#/overview">Overview</a> / Sites`) +
    `<div class="stack">
      <div class="tiles n6">
        ${part("Google clicks", () => searchTile("Google clicks", [s], "google", g28, x => x.google_impr_28))}
        ${part("Bing clicks", () => searchTile("Bing clicks", [s], "bing", b28, x => x.bing_impr_28))}
        ${part("Google index", () => indexTile([s]))}
        ${part("Amazon clicks", () => tile("Amazon clicks", s.has_ga ? num(s.ga_clicks) : "–", s.has_ga ? "Recorded by Analytics" : "No Analytics data"))}
        ${part("Pages with Amazon links", () => trendTile("Pages with Amazon links", s.history, "with_links", s.history.length < 2 ? `${pct(s.with_links / Math.max(1, s.ok))} of pages` : ""))}
        ${part("Pages to fix", () => trendTile("Pages to fix", s.history, "to_fix"))}
      </div>
      ${part("Search clicks per day", () => trendCard("site:" + s.domain, s.trend, "Search clicks per day", `${esc(s.domain)} · Google and Bing`))}
      <div class="grid cols-2">
        <div class="stack">${part("Google index status", () => card("Google index status", indexBody(), "URL Inspection"))}
          ${part("Where the first Amazon link sits", () => card("Where the first Amazon link sits", split(s) + `<p class="small muted" style="margin:10px 0 12px">${num(s.early)} near top · ${num(s.late)} late · ${num(s.ok - s.with_links)} without Amazon links</p>` + LEGEND))}
          ${part("Tracking IDs in use", () => card("Tracking IDs in use", tagBody(), "Pages using each ID"))}</div>
        ${part("Analytics", () => card("Analytics", gaBody(), "Google Analytics 4"))}
      </div>
      <div class="grid cols-2">
        ${part("Findings", () => card("Findings", findingsHtml(), "Select one to see its pages"))}
        <div class="stack">${part("Search engines", () => card("Search engines", search()))}${part("OneLink and Amazon widgets", () => onelinkCard(s))}</div>
      </div>
      ${part("Pages to work on first", () => card("Pages to work on first", topBody(), "Ranked by measured demand times the gap to close"))}
      ${part("Changes the engine made here", () => (fixes.length ? card("Changes the engine made here", fixTable(fixes, false)) : ""))}
    </div>`;
}

function sitemapLine(s) {
  const sm = (s.sitemaps || []).filter(m => !/\/feed\/?$/.test(m.path));
  if (!sm.length) return s.has_gsc ? ` ${status("warning", "No sitemap submitted to Google")}` : "";
  const bad = sm.filter(m => +m.errors), newest = sm.map(m => m.last_downloaded).filter(Boolean).sort().pop();
  return `<br><span class="small muted">Sitemaps Google holds: ${sm.map(m => `<code>${esc(m.path.replace(/^https?:\/\/[^/]+/, ""))}</code> (${num(+m.web_urls)} URLs)`).join(", ")}; last read ${day(newest)}${bad.length ? `; ${plural(bad.length, "sitemap")} with errors` : ", no errors"}.</span>`;
}

/* ---------- tables ---------- */
const pageCell = p => `<span class="path">${esc(p.path)}</span>`;
const withSite = p => `<span class="path">${esc(p.path)}</span><span class="sub">${esc(p.s.name)}</span>`;
const worstChip = p => (p.codes.length ? status(SEVS[p.sev], p.codes.length === 1 ? issue(p.codes[0]).short || issue(p.codes[0]).label : `${p.codes.length} findings`) : status("good", "Clean"));
const PAGE_COLS = [
  { key: "url", label: "Page", cls: "page", cell: withSite, sort: p => p.url },
  { key: "sev", label: "Findings", cls: "fit", cell: worstChip, sort: p => (4 - p.sev) * 100 + p.codes.length },
  { key: "gidx", label: "Google index", cls: "fit", cell: indexChip, sort: p => (p.gidx ? (p.indexed ? 0 : 2) : 1) },
  { key: "links", label: "Links", n: 1, cell: p => num(p.links), sort: p => p.links },
  { key: "depth", label: "First link", n: 1, cell: p => pct(p.depth), sort: p => p.depth ?? -1 },
  { key: "aclicks", label: "Amazon clicks", n: 1, cell: p => num(p.aclicks), sort: p => p.aclicks ?? -1 },
  { key: "sessions", label: "Sessions", n: 1, cell: p => num(p.sessions), sort: p => p.sessions ?? -1 },
  { key: "gclicks", label: "Google clicks", n: 1, cell: p => num(p.gclicks), sort: p => p.gclicks ?? -1 },
  { key: "bclicks", label: "Bing clicks", n: 1, cell: p => num(p.bclicks), sort: p => p.bclicks ?? -1 },
  { key: "score", label: "Priority", n: 1, cell: p => (p.score ? p.score.toFixed(1) : "–"), sort: p => p.score },
];
// Read lazily: D is filled in only after data.json has loaded.
const liveBoxes = () => (D && D.product_boxes) || {}, boxPlan = () => (D && D.box_plan) || {}, removedBoxes = () => (D && D.removed_boxes) || {};
// Live boxes and planned pages without one, each page counted once: a live box can sit on a page the
// plan no longer lists, so planned - live is not the number still to place.
const boxCounts = () => {
  const live = liveBoxes(), todo = Object.keys(boxPlan()).filter(u => !live[u]).length, n = Object.keys(live).length;
  return { live: n, todo, total: n + todo };
};
function boxTile() {
  const { live, total } = boxCounts(), removed = Object.keys(removedBoxes()).length;
  if (!total) return tile("Product boxes", "–", "No product plan yet");
  const fromSearch = Object.values(liveBoxes()).filter(b => (b.sources || []).includes("search")).length;
  return tile("Product boxes live", `${num(live)}<span class="of"> of ${num(total)}</span>`,
    `${num(fromSearch)} with products found by the engine · checked daily${removed ? ` · ${num(removed)} removed by editors` : ""}`);
}
const boxLine = p => {
  const gone = removedBoxes()[p.url];
  if (gone) return status("info", "Removed by an editor - not re-added") + `<span class="sub">The engine noticed the box was taken out${gone.removed ? ` (${esc(day(gone.removed))})` : ""} and leaves this page alone.</span>`;
  const b = liveBoxes()[p.url];
  if (b) return status("good", "Product box live") + `<span class="sub">${(b.asins || []).map((a, i) => `<a href="https://www.amazon.com/dp/${esc(a)}" target="_blank" rel="noopener">${esc(a)}</a>${b.sources?.[i] === "search" ? " (found)" : ""}`).join(" · ")} · placed ${esc(day(b.run))}</span>`;
  const blocked = (D && D.box_blocked || {})[p.url];
  if (boxPlan()[p.url] !== undefined && blocked === "box_no_product") return status("warning", "Product box planned - engine found no product") + `<span class="sub">The last run left the post as it was: no product it may show matched the plan${boxPlan()[p.url] ? ` for ${esc(boxPlan()[p.url])}` : ""}. Pick products by hand or change the plan.</span>`;
  if (boxPlan()[p.url] !== undefined && blocked === "not_in_wordpress") return status("warning", "Product box planned - not in WordPress") + `<span class="sub">The last run could not find this post in WordPress, so no box can be placed.</span>`;
  if (boxPlan()[p.url] !== undefined && blocked) return status("warning", "Product box planned - cannot be placed automatically") + `<span class="sub">${blocked === "box_not_placed_hand_box_present" ? "The post already has a hand-written product box; the engine leaves it alone" : "The intro has no safe spot for the box (e.g. it opens with a list, table or embed); place it by hand"}.</span>`;
  if (boxPlan()[p.url] !== undefined) return status("info", "Product box planned") + `<span class="sub">Placed automatically on the next run${boxPlan()[p.url] ? `: picks for ${esc(boxPlan()[p.url])}` : ""}</span>`;
  return "";
};
const nextStep = p => {
  const fell = REGRESS.get(p.url);
  if (fell) return status("critical", "Search clicks fell after the edit") + `<span class="sub">${esc(String(fell.change || "edit").replace(/_/g, " "))} on ${day(fell.date)}. Check the change on the live page; roll it back if it is the cause.</span>`;
  const live = boxLine(p);
  if (live && (liveBoxes()[p.url] || removedBoxes()[p.url])) return live;
  const done = FIXED.get(p.url);
  if (done && done.status !== TAKEN_DOWN && (done.status !== "fixed" || engineFixed(p))) return done.status === "fixed" ? status("good", "Fixed by the engine") : status("warning", "Saved, not visible on the live page") + (hiddenCause(done.status) ? `<span class="sub">${hiddenCause(done.status)} when the save was checked.</span>` : "");
  const gap = ["no_amazon_links", "first_link_very_late", "first_link_late"].find(c => p.codes.includes(c));
  if (!gap && p.codes.includes("demand_page_not_in_google")) return esc(issue("demand_page_not_in_google").action);
  const seen = (p.gimpr || 0) + (p.bimpr || 0), unseen = p.codes.includes("demand_page_not_in_google") ? `<span class="sub">Google has not indexed this page yet.</span>` : "";
  if (gap === "no_amazon_links" && !D.boxes[p.url] && !D.drafts[p.url]) return `No Amazon link yet${seen ? `, though the page was seen ${plural(seen, "time")} in search` : ""}. If readers would buy something here, add one product near the top. If not, mark it done.${unseen}`;
  if (!gap) return `<span class="muted">First Amazon link is already near the top. Nothing to change.</span>`;
  const ready = D.boxes[p.url] ? "A hand-written box is ready for this page." : D.drafts[p.url] ? "The engine has drafted a box for this page." : "";
  return esc(issue(gap).action) + (ready ? `<span class="sub">${ready}</span>` : "");
};
/* The queue's one-line instruction: the next thing to do, then why. A page Google has not indexed is still open
   when its box is live, so it says what is left instead of "Product box live". */
const queueStep = p => {
  if (REGRESS.has(p.url) || engineFixed(p) || removedBoxes()[p.url]) return nextStep(p);
  const step = (what, why) => `<span class="step">${esc(what)}</span>${why ? `<span class="sub">${esc(why)}</span>` : ""}`;
  const live = Boolean(liveBoxes()[p.url]), unseen = p.codes.includes("demand_page_not_in_google"), tail = unseen ? "Google has not indexed this page yet" : "";
  if (p.codes.includes("no_amazon_links") && !live && !D.boxes[p.url] && !D.drafts[p.url]) return step("Add a product near the top, or mark it done", ["No Amazon link yet", tail].filter(Boolean).join(". "));
  if (unseen && (live || !["first_link_very_late", "first_link_late"].some(c => p.codes.includes(c)))) return step("Get it into Google's index", `${live ? "Its product box is live. " : ""}Improve it, link to it from indexed pages, then request indexing`);
  const gap = ["no_amazon_links", "first_link_very_late", "first_link_late"].find(c => p.codes.includes(c));
  if (gap && !live) return step(String(issue(gap).action).split(/\.\s/)[0].replace(/\.$/, ""), D.boxes[p.url] ? "A hand-written box is ready for this page" : D.drafts[p.url] ? "The engine has drafted a box for this page" : tail);
  const left = live && p.codes.find(c => issue(c).severity !== "info");
  if (left) return step(String(issue(left).action).split(/\.\s/)[0].replace(/\.$/, "") || issue(left).label, `${issue(left).short || issue(left).label}. Its product box is live`);
  const save = live && FIXED.get(p.url);
  if (live) return save && save.status !== "fixed" ? step("Check that the box shows on the live page", hiddenCause(save.status) ? hiddenCause(save.status) + " when it was saved" : "") : step("Nothing to change now", "Its product box is live");
  return nextStep(p);
};
const QUEUE_COLS = [
  { key: "done", label: "Done", cls: "chk", cell: p => (engineFixed(p) ? `<input type="checkbox" checked disabled aria-label="Fixed by the engine">` : `<input type="checkbox" data-done="${esc(p.url)}"${manualDone(p) ? " checked" : ""} aria-label="Mark ${esc(p.path)} as done">`) },
  { key: "url", label: "Page", cls: "page", cell: pageCell },
  { key: "site", label: "Site", cls: "fit", cell: p => esc(p.s.name) },
  { key: "search", label: "Search clicks", n: 1, cell: p => num(p.search || null) },
  { key: "aclicks", label: "Amazon clicks", n: 1, cell: p => num(p.aclicks) },
  { key: "score", label: "Priority", n: 1, cell: p => p.score.toFixed(1) },
  { key: "do", label: "What to do", cls: "do", cell: nextStep },
];
// The queue's own columns: one page cell with its site, and the priority as a bar. (Site pages use QUEUE_COLS.)
const queueCols = (sites = true) => { const top = Math.max(1, ...QUEUE.map(p => p.score)); return QUEUE_COLS.filter(c => c.key !== "site").map(c => (c.key === "url" ? { ...c, cell: sites ? withSite : pageCell }
  : c.key === "do" ? { ...c, cell: queueStep }
  : c.key === "search" ? { ...c, label: "Search", cell: p => `<b>${num(p.search || 0)}</b><span class="sub">${plural((p.gimpr || 0) + (p.bimpr || 0), "view")}</span>` }
  : c.key === "score" ? { ...c, cell: p => `${p.score.toFixed(1)}<span class="inbar"><i style="width:${Math.max(2, p.score / top * 100).toFixed(1)}%"></i></span>` } : c)); };
/* rows: page objects. opt: {sort, dir, sortable}. Selecting a row opens the page's detail panel. */
function table(rows, cols, opt) {
  const th = c => {
    const active = opt.sort === c.key;
    const inner = opt.sortable && c.sort ? `<button type="button" data-sort="${c.key}">${esc(c.label)}${active ? (opt.dir === "asc" ? " ▲" : " ▼") : ""}</button>` : esc(c.label);
    return `<th class="${c.n ? "n" : c.cls || ""}"${active ? ` aria-sort="${opt.dir === "asc" ? "ascending" : "descending"}"` : ""}>${inner}</th>`;
  };
  const body = rows.map(p => `<tr class="row${handled(p) && cols[0].key === "done" ? " done" : ""}" data-open="${esc(p.url)}" tabindex="0">${cols.map(c => `<td class="${c.n ? "n" : c.cls || ""}">${c.cell(p)}</td>`).join("")}</tr>`).join("");
  return `<div class="scroll"><table${opt.cls ? ` class="${opt.cls}"` : ""}><thead><tr>${cols.map(th).join("")}</tr></thead><tbody>${body || `<tr><td colspan="${cols.length}" class="muted">No pages match.</td></tr>`}</tbody></table></div>`;
}

/* ---------- page detail panel ---------- */
function indexDetail(p) {
  if (!p.gidx) return `<p class="muted small">Not inspected yet. The next run asks Google about every indexable page.</p>`;
  if (p.gverdict === "ERROR") return `<p class="muted small">Google's inspection failed for this page (${esc(p.gidx)}). It is retried on the next run.</p>`;
  const advice = p.codes.includes("google_verdict_outdated")
    ? `Out of date: that was the page when Google last crawled it${p.gcrawl ? ` (${day(p.gcrawl)})` : ""}. It loads and is indexable now, so request indexing in Search Console.`
    : D.coverage_advice[p.gidx] || "";
  return `<p>${indexChip(p)} <span class="muted small">${esc(p.gidx)}${p.gcrawl ? ` · last crawled ${day(p.gcrawl)}` : " · no crawl recorded"}</span></p>${advice ? `<p class="muted small" style="margin-top:6px">${esc(advice)}</p>` : ""}`;
}
let lastFocus = null;
function openPage(url) {
  if (missing(WORK).length) {  // the page list is still to come: the drawer opens now and fills in when it is in
    const failed = missing(WORK).some(n => FAILED.has(n));
    drawer.innerHTML = `<div class="dr-head"><div><h2>${esc(pathOf(url))}</h2></div><button class="x" type="button" data-close aria-label="Close">${icon("close")}</button></div><div class="dr-body">${waitCard(WORK, "This page's detail")}</div>`;
    drawer.dataset.waiting = url;
    if (drawer.hidden) lastFocus = document.activeElement;
    scrim.hidden = drawer.hidden = false;
    const done = () => { if (!drawer.hidden && drawer.dataset.waiting === url) openPage(url); };
    if (!failed) need(WORK).then(done, done);
    return;
  }
  if (drawer.dataset.waiting) {
    delete drawer.dataset.waiting;
    if (!BY.has(url)) return closeDrawer();
  }
  safe(() => openPageNow(url), e => {
    drawer.innerHTML = `<div class="dr-head"><div><h2>${esc(url)}</h2></div><button class="x" type="button" data-close aria-label="Close">${icon("close")}</button></div><div class="dr-body">${errorCard("This page's detail", e)}</div>`;
    scrim.hidden = drawer.hidden = false;
  });
}
function openPageNow(url) {
  const p = BY.get(url);
  if (!p) return;
  closePalette();
  lastFocus = document.activeElement;
  const s = p.s, done = FIXED.get(p.url);
  const findings = p.codes.length
    ? `<ul class="find">${p.codes.map(c => `<li><div class="t">${status(issue(c).severity)}<b>${esc(issue(c).label)}</b>${handleChip(handling(c, s))}</div>${issue(c).action ? `<p>${esc(issue(c).action)}</p>` : ""}</li>`).join("")}</ul>`
    : `<p>${status("good", "No findings on this page.")}</p>`;
  const stat = (l, v) => `<div><dt>${l}</dt><dd>${v}</dd></div>`;
  const newBox = gh(`/new/main?filename=boxes/${s.domain}/${slugOf(p)}.html`);
  const box = !D.repository ? "" : D.boxes[p.url]
    ? `<p class="muted small" style="margin-bottom:10px">A hand-written box exists for this page. The engine uses it instead of a generated one.</p><p style="display:flex;gap:8px;flex-wrap:wrap">${ext(gh("/blob/main/" + D.boxes[p.url]), "View box")}${ext(gh("/edit/main/" + D.boxes[p.url]), "Edit box")}</p>`
    : D.drafts[p.url]
    ? `<p class="muted small" style="margin-bottom:10px">The engine drafted a box for this page from the products it already links to. Review it, then save your own version to make it permanent.</p><p style="display:flex;gap:8px;flex-wrap:wrap">${ext(gh("/blob/main/" + D.drafts[p.url]), "View draft")}${ext(newBox, "Write your own")}</p>`
    : s.wordpress ? `<p class="muted small" style="margin-bottom:10px">No box has been written or drafted for this page.</p><p>${ext(newBox, "Write a box")}</p>` : `<p class="muted small">This site is not WordPress, so the engine cannot add a box here.</p>`;
  const inspect = s.gsc_property ? ext(`https://search.google.com/search-console/inspect?resource_id=${encodeURIComponent(s.gsc_property)}&id=${encodeURIComponent(p.url)}`, "Inspect in Search Console") : "";
  drawer.innerHTML = `<div class="dr-head"><div><div class="eyebrow">${esc(s.name)}</div><h2>${esc(p.path)}</h2></div>
      <button class="x" type="button" data-close aria-label="Close">${icon("close")}</button>
      <div class="row">${ext(p.url, "Open page", "btn primary")}${inspect}<button class="btn" type="button" data-copy="${esc(p.url)}">${icon("copy")}Copy URL</button></div></div>
    <div class="dr-body">
      <section class="dr-acts" aria-labelledby="dr-acts-h"><h3 id="dr-acts-h">Fix this page</h3><div class="acts" data-acts>${!s.wordpress ? "" : liveBoxes()[p.url] ? slot("rebuild-box", p.url) : boxPlan()[p.url] !== undefined && !removedBoxes()[p.url] ? slot("rebuild-box", p.url, "Add product box now") : ""}${liveBoxes()[p.url] ? slot("remove-box", p.url) : ""}${done || D.edits.some(e => e.url === p.url && UNDOABLE.has(e.change)) ? slot("undo-change", p.url) : ""}${slot("purge-page", p.url)}${slot("resubmit-page", p.url)}</div>${roNote()}</section>
      ${done ? `<p>${done.status === TAKEN_DOWN ? status("warning", "The engine took this page's product box down") : status(done.status === "fixed" ? "good" : "warning", done.status === "fixed" ? "The engine changed this page" : "The engine saved a change that does not show on the live page")} <span class="muted">${esc(done.changes.replace(/_/g, " ").replace(/=/g, ": "))}</span></p>` : ""}
      <dl class="stats">${stat("Amazon clicks", num(p.aclicks))}${stat("Organic sessions", num(p.sessions))}${stat("Priority", p.score ? p.score.toFixed(1) : "–")}
        ${stat("Google clicks", num(p.gclicks))}${stat("Google impressions", num(p.gimpr))}${stat("Google position", p.gpos ?? "–")}
        ${stat("Bing clicks", num(p.bclicks))}${stat("Bing impressions", num(p.bimpr))}${stat("Bing position", p.bpos ?? "–")}
        ${stat("Amazon links", num(p.links))}${stat("First link at", pct(p.depth))}${stat("Words", num(p.words))}</dl>
      ${safe(() => pageDiagnosis(p))}
      <section><h3>Google index</h3>${indexDetail(p)}</section>
      <section><h3>Findings</h3>${findings}</section>
      <section><h3>Search queries</h3><div id="dr-queries"><p class="muted small">Loading…</p></div></section>
      ${D.lift && liftFor(p.url) ? `<section><h3>After the last edit</h3><p>${liftChip(liftFor(p.url))}</p></section>` : ""}
      ${box || boxLine(p) ? `<section><h3>Product box</h3>${boxLine(p) ? `<p>${boxLine(p)}</p>` : ""}${box}</section>` : ""}
      <section><h3>Amazon links on this page</h3><div id="dr-links"><p class="muted small">${p.links ? "Loading…" : "This page has no Amazon links in its article."}</p></div></section>
      ${safe(() => affiliateLinks(p))}
    </div>`;
  scrim.hidden = drawer.hidden = false;
  safe(paintApi);
  $("[data-close]", drawer).focus();
  (QUERIES ||= fetch("queries.json").then(r => (r.ok ? r.json() : {})).catch(() => ({}))).then(all => {
    const box = $("#dr-queries");
    if (!box || !drawer.innerHTML.includes(esc(p.url))) return;
    const q = all[p.url] || {};
    const list = (rows, name) => !rows || !rows.length ? `<p class="muted small">${name}: no queries reported for this page.</p>` :
      `<div class="scroll" style="margin-bottom:10px"><table class="q"><thead><tr><th>${name} query</th><th class="n">Clicks</th><th class="n">Impr.</th><th class="n">Pos.</th></tr></thead><tbody>${
        rows.map(([query, c, i, pos]) => `<tr><td>${esc(query)}</td><td class="n">${num(c)}</td><td class="n">${num(i)}</td><td class="n">${pos ?? "–"}</td></tr>`).join("")}</tbody></table></div>`;
    box.innerHTML = list(q.g, "Google") + list(q.b, "Bing") + `<p class="small muted">Top queries over the last 4 weeks. Both engines withhold rare queries.</p>`;
  });
  if (p.links) (LINKS ||= fetch("links.json").then(r => (r.ok ? r.json() : {})).catch(() => ({}))).then(all => {
    const box = $("#dr-links");
    if (!box || !drawer.innerHTML.includes(esc(p.url))) return;
    const rows = all[p.url] || [], own = new Set(s.expected_tags);
    box.innerHTML = rows.length ? `<ul class="links">${rows.slice(0, 60).map(([href, kind, tag, asin, name]) => {
      let label = name || asin;
      if (!label) { try { label = kind === "search" ? "Search: " + (new URL(href).searchParams.get("k") || "Amazon") : new URL(href).hostname; } catch { label = href; } }
      const tagNote = !tag ? (kind === "short" ? `<span>Short link, tracking ID not visible</span>` : status("critical", "No tracking ID"))
        : own.size && !own.has(tag) ? `${status("warning", "Not this site's ID")}<code>${esc(tag)}</code>` : `<code>${esc(tag)}</code>`;
      return `<li><a href="${esc(href)}" target="_blank" rel="noopener sponsored">${esc(label)}</a><span class="chip">${esc(kind || "link")}</span><span class="sub">${asin && name ? `<span>${esc(asin)}</span>` : ""}${tagNote}</span></li>`;
    }).join("")}</ul>${rows.length > 60 ? `<p class="small muted" style="margin-top:8px">Showing 60 of ${rows.length}. The rest are in <a href="downloads/links.csv" download>links.csv</a>.</p>` : ""}` : `<p class="muted small">No article links were recorded for this page.</p>`;
  });
}
function closeDrawer() {
  if (drawer.hidden) return;
  drawer.hidden = true; scrim.hidden = !palette.hidden ? false : true;
  lastFocus?.focus?.();
}

/* ---------- Pages explorer ---------- */
const PER = 50;
function pages(route) {
  const q = route.q;
  const opts = (list, cur, f) => list.map(x => { const [v, l] = f(x); return `<option value="${esc(v)}"${v === cur ? " selected" : ""}>${esc(l)}</option>`; }).join("");
  const codes = Object.keys(D.issues).filter(total).sort((a, b) => RANK[issue(a).severity] - RANK[issue(b).severity] || issue(a).label.localeCompare(issue(b).label));
  return head("Pages", "Every page the engine audited. Select a row for its findings, links and next step.") +
    `<section class="card"><div class="bd flush paged">
      <form class="filters" id="filters">
        <input type="search" name="q" placeholder="Search URLs" aria-label="Search URLs" value="${esc(q.q || "")}">
        <select name="site" aria-label="Site"><option value="">All sites</option>${opts(D.sites, q.site || "", s => [s.domain, s.name])}</select>
        <select name="issue" aria-label="Finding"><option value="">Any finding</option>${opts(codes, q.issue || "", c => [c, issue(c).label])}</select>
        <select name="gidx" aria-label="Google index"><option value="">Any index status</option><option value="not"${q.gidx === "not" ? " selected" : ""}>Not in Google's index</option><option value="yes"${q.gidx === "yes" ? " selected" : ""}>In Google's index</option>${opts([...new Set(P.map(p => p.gidx).filter(Boolean))].sort(), q.gidx || "", c => [c, coverageShort(c)])}</select>
        <label class="tog"><input type="checkbox" name="links"${q.links ? " checked" : ""}> Has Amazon links</label>
        <label class="tog"><input type="checkbox" name="visits"${q.visits ? " checked" : ""}> Has measured visitors</label>
      </form>
      <div id="results"></div>
    </div></section>`;
}
pages.after = route => {
  const state = { q: "", site: "", issue: "", gidx: "", links: "", visits: "", sort: "score", dir: "desc", p: "1", ...route.q };
  const idxMatch = p => !state.gidx || (state.gidx === "not" ? p.gidx && p.gverdict !== "ERROR" && !p.indexed : state.gidx === "yes" ? p.indexed : p.gidx === state.gidx);
  const form = $("#filters"), box = $("#results");
  form.addEventListener("submit", e => e.preventDefault());  // filters apply as you type; Enter must not reload
  let rows = [], pending = 0;
  const draw = () => {
    const needle = state.q.trim().toLowerCase(), si = state.site ? D.sites.findIndex(s => s.domain === state.site) : -1;
    const scope = P.filter(p => (si < 0 || p.site === si) && (!state.links || p.links > 0) && (!state.visits || p.visits > 0 || p.aclicks > 0) && idxMatch(p) && (!needle || p.url.toLowerCase().includes(needle)));
    rows = scope.filter(p => !state.issue || p.codes.includes(state.issue));
    const col = PAGE_COLS.find(c => c.key === state.sort) || PAGE_COLS[PAGE_COLS.length - 1], sign = state.dir === "asc" ? 1 : -1;
    rows.sort((a, b) => { const x = col.sort(a), y = col.sort(b); return (x < y ? -1 : x > y ? 1 : 0) * sign || b.score - a.score; });
    const last = Math.max(1, Math.ceil(rows.length / PER)), page = Math.min(last, Math.max(1, +state.p || 1));
    const counts = {};
    scope.forEach(p => p.codes.forEach(c => { if (issue(c).to_fix) counts[c] = (counts[c] || 0) + 1; }));
    const chips = Object.keys(counts).sort((a, b) => RANK[issue(a).severity] - RANK[issue(b).severity] || counts[b] - counts[a])
      .map(c => `<button type="button" class="chip" data-issue="${c}" aria-pressed="${state.issue === c}" ${tipAttr(esc(issue(c).label))}>${esc(issue(c).short || issue(c).label)} <b>${num(counts[c])}</b></button>`).join("");
    const hint = state.issue && issue(state.issue).action ? `<p class="small" style="margin:0 0 12px">${status(issue(state.issue).severity)} &nbsp;<span class="muted">${esc(issue(state.issue).action)}</span></p>` : "";
    box.innerHTML = (chips ? `<div class="chips-row" aria-label="Quick filters">${chips}</div>` : "") + hint +
      table(rows.slice((page - 1) * PER, page * PER), PAGE_COLS, { sort: col.key, dir: state.dir, sortable: true }) +
      `<div class="pager"><span><b style="color:var(--ink)">${plural(rows.length, "page")}</b>${rows.length !== P.length ? ` of ${num(P.length)}` : ""}</span>
        <button class="btn sm" type="button" data-export${rows.length ? "" : " disabled"}>${icon("down")}Export these</button><button class="btn sm" type="button" data-urls${rows.length ? "" : " disabled"}>${icon("copy")}Copy URLs</button><span class="grow"></span>
        <button class="btn sm" type="button" data-go="${page - 1}"${page <= 1 ? " disabled" : ""}>Previous</button><span>Page ${page} of ${last}</span><button class="btn sm" type="button" data-go="${page + 1}"${page >= last ? " disabled" : ""}>Next</button></div>`;
    const keep = Object.entries(state).filter(([k, v]) => v && !(k === "sort" && v === "score") && !(k === "dir" && v === "desc") && !(k === "p" && v === "1"));
    history.replaceState(null, "", "#/pages" + (keep.length ? "?" + new URLSearchParams(keep) : ""));
  };
  const flush = () => {
    if (pending) { clearTimeout(pending); pending = 0; }
    if (form.isConnected) draw();
  };
  form.addEventListener("input", e => {
    const f = new FormData(form);
    Object.assign(state, { q: f.get("q") || "", site: f.get("site") || "", issue: f.get("issue") || "", gidx: f.get("gidx") || "", links: f.get("links") ? "1" : "", visits: f.get("visits") ? "1" : "", p: "1" });
    if (pending) clearTimeout(pending);
    if (e.target.name === "q") pending = setTimeout(flush, 120);
    else flush();
  });
  box.addEventListener("click", e => {
    // Export and other controls must see the latest typed query, even before debounce ends.
    if (pending) flush();
    const sort = e.target.closest("[data-sort]"), go = e.target.closest("[data-go]"), chip = e.target.closest("[data-issue]");
    if (sort) { const k = sort.dataset.sort; state.dir = state.sort === k && state.dir === "desc" ? "asc" : "desc"; state.sort = k; state.p = "1"; draw(); }
    if (go && !go.disabled) { state.p = go.dataset.go; draw(); box.scrollIntoView({ block: "start" }); }
    if (chip) { state.issue = state.issue === chip.dataset.issue ? "" : chip.dataset.issue; form.elements.issue.value = state.issue; state.p = "1"; draw(); }
    if (e.target.closest("[data-export]")) exportCsv(rows);
    if (e.target.closest("[data-urls]")) copy(rows.map(p => p.url).join("\n"), `${plural(rows.length, "URL")} copied`);
  });
  draw();
};
// Spreadsheet formulas must never be evaluated from externally sourced strings.
const csvCell = value => {
  let s = String(value ?? "");
  if (typeof value === "string" && (/^[\s]*[=+\-@]/.test(s) || /^[\t\r\n]/.test(s))) s = "'" + s;
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
};
function exportCsv(rows) {
  const q = csvCell;
  const lines = [["site", "url", "findings", "google_index", "google_last_crawl", "amazon_links", "first_link_depth", "tracking_ids", "amazon_clicks", "organic_sessions",
                  "google_clicks", "google_impressions", "google_position", "bing_clicks", "bing_impressions", "bing_position", "priority"]]
    .concat(rows.map(p => [p.s.domain, p.url, p.codes.join(" "), p.gidx, p.gcrawl, p.links, p.depth, p.tags, p.aclicks, p.sessions, p.gclicks, p.gimpr, p.gpos, p.bclicks, p.bimpr, p.bpos, p.score]));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lines.map(l => l.map(q).join(",")).join("\n") + "\n"], { type: "text/csv" }));
  a.download = `pages-${D.generated}-filtered.csv`;
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  toast(`${plural(rows.length, "page")} exported`);
}

/* ---------- Monetization intelligence ---------- */
const MONEY_PILLARS = [["tracking","Tracking integrity"],["placement","Early link placement"],["ctr","Search CTR attainment"],["indexation","Google index capture"],["commercial","Commercial link coverage"]];
// [key, title, unit, value column, affiliate-click column]
const MONEY_LEVERS = [["tracking","Tracking integrity","pages","Recorded demand","Amazon clicks at stake (loss findings)"],["ctr","SERP CTR recovery","pages","Modeled extra search clicks","Expected affiliate clicks"],["indexation","Indexation recovery","pages","Observed Bing clicks","Affiliate clicks"],["outbound","Outbound tracking and CTA review","pages","Organic landing sessions","Affiliate clicks"],["commercial","Commercial link review","pages","Recorded demand","Affiliate clicks if linked"]];
/* What `ace ga4-audit` found for a site (data/ga4/audit.json): one line per finding, with the owner's fix. */
function gaAuditBody(audit) {
  const findings = audit && Array.isArray(audit.findings) ? audit.findings : [];
  if (!findings.length) return "";
  const level = f => f.severity === "warning" ? "warning" : f.severity === "good" ? "good" : "info";
  const warn = findings.filter(f => level(f) === "warning").length;
  return `<details class="numbers" style="margin:0 0 14px"><summary>Tracking audit: ${warn ? `${num(warn)} to fix, ` : ""}${plural(findings.length, "check")} in all</summary><ul class="small" style="margin:10px 0 12px;padding-left:18px">${findings.map(f => `<li>${status(level(f), { warning: "To fix", good: "Working", info: "Note" }[level(f)])} ${esc(f.fact)}${f.fix ? ` <span class="muted">Fix: ${esc(f.fix)}</span>` : ""}</li>`).join("")}</ul><p class="muted small" style="margin-bottom:12px">GA4 attribution audit ${day(audit.generated)} (${esc(audit.window || "")}).</p></details>`;
}
const REVENUE_STATE = {measured: ["good", "Earnings measured"], measured_zero: ["info", "Measured $0"], stale: ["warning", "Associates data stale"], missing: ["info", "Earnings not imported"]};
function revenueChip(rev) {
  const [kind, label] = REVENUE_STATE[rev && rev.state] || REVENUE_STATE.missing;
  return `<span ${tipAttr(esc((rev && rev.reason) || "No Associates export imported (ace associates)"))}>${status(kind, label)}</span>`;
}
const MONEY_SOURCES = [["gsc","Google Search Console"],["bing","Bing Webmaster Tools"],["ga4","Google Analytics 4"],["inspect","URL inspection"],["audit","Site audit"],["associates","Amazon Associates"]];
const MONEY_GA = {measured: ["good","Measured"], events_not_measured: ["warning","Event tracking not measured"], affiliate_events_only: ["info","Affiliate events only"], unreliable: ["warning","GA unknown"], no_sessions: ["warning","No sessions"], not_configured: ["info","Not configured"]};
const MONEY_NO_ASSOCIATES = "No Associates earnings imported";
const moneyValue = (v, suffix = "") => Number.isFinite(v) ? num(Math.round(v * 100) / 100) + suffix : "Not measured";
const moneyUsd = v => v.toLocaleString("en-US", {style: "currency", currency: "USD"});
const moneyRate = v => Number.isFinite(v) ? (Math.round(v * 10000) / 100).toLocaleString("en-US") + "%" : "Not measured";
const moneyCoverage = cov => cov && Number.isFinite(cov.total) ? (cov.total ? `${num(cov.measured)} of ${num(cov.total)} pages measured` : "No pages in scope") : "Coverage not reported";
function moneyRevenue(value, reason) {
  if (Number.isFinite(value)) return moneyUsd(value) + " (modeled)";
  return !reason || reason === MONEY_NO_ASSOCIATES ? "Not measured - import Associates reports" : "Not measured: " + esc(reason);
}
function moneyConfidence(level, reasons) {
  if (!level) return `<span class="chip">Not rated</span>`;
  const why = (reasons || []).length ? reasons.join("; ") : "Large sample, fresh data, inputs measured";
  return `<span class="chip money-conf money-conf-${esc(level)}" ${tipAttr(esc(why))}>${esc(level.charAt(0).toUpperCase() + level.slice(1))} confidence</span>`;
}
function moneyFreshness(fresh) {
  const sources = fresh?.sources;
  if (!sources) return "";
  const rows = MONEY_SOURCES.filter(([key]) => sources[key]).map(([key, label]) => {
    const src = sources[key];
    const state = src.stale === true ? status("warning", "Stale") : src.degraded ? status("warning", "Pull problem") : src.stale === false ? status("good", "Fresh") : status("info", "Not available");
    const short = src.pull ? src.pull.replace(/:\s*\w*(Error|Pool|Exception|Timeout)\b.*$/, "").slice(0, 120) : "";
    const note = src.degraded && src.pull ? `<span class="sub" ${tipAttr(esc(src.pull))}>${esc(short)}${short.length < src.pull.length ? " …" : ""}</span>` : "";
    return `<tr><td>${label}${note}</td><td>${src.last_date ? day(src.last_date) : "Not available"}</td><td class="n">${Number.isFinite(src.age_days) ? plural(src.age_days, "day") : "–"}</td><td>${state}</td></tr>`;
  }).join("");
  return card("Source freshness", `<div class="scroll"><table class="money-table"><thead><tr><th>Source</th><th>Latest data</th><th class="n">Age</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table></div><p class="muted small">Age on ${day(fresh.as_of)}; stale after ${num(fresh.stale_days)} days. Audit report ${day(fresh.report_date)}.</p>`);
}
function moneyGa(list) {
  if (!Array.isArray(list) || !list.length) return "";
  const rows = list.map(ga => {
    const [sev, text] = MONEY_GA[ga.status] || ["info", "Unknown"];
    return `<tr><td><a href="#/site/${encodeURIComponent(ga.domain)}">${esc(siteName(ga.domain))}</a><span class="sub">${ga.property ? "Property " + esc(ga.property) : "No property"}</span></td><td>${status(sev, text)}<span class="sub">${esc(ga.reason)}</span></td><td class="n">${num(ga.pages_with_sessions)} / ${num(ga.loaded_pages)}</td><td class="n">${ga.status === "measured" && Number.isFinite(ga.amazon_events) ? num(ga.amazon_events) : "Not measured"}</td><td class="n">${moneyRate(ga.rate)}</td></tr>`;
  }).join("");
  return card("Measurement coverage", `<div class="scroll"><table class="money-table"><thead><tr><th>Site</th><th>GA4 status</th><th class="n">Pages with sessions</th><th class="n">Amazon events</th><th class="n">Clicks per session</th></tr></thead><tbody>${rows}</tbody></table></div><p class="muted small">A site with sessions but no Amazon click event is untracked, not failing to convert. Affiliate clicks are modeled only where the rate is measured.</p>`);
}
function moneyCalibration(cal) {
  if (!cal || !Array.isArray(cal.table)) return "";
  const rows = cal.table.filter(c => c.impressions > 0).map(c => `<tr><td>${esc(c.source)}</td><td>${esc(c.bucket)}</td><td class="n">${num(c.impressions)}</td><td class="n">${num(c.clicks)}</td><td class="n">${moneyRate(c.observed)}</td><td class="n">${moneyRate(c.prior)}</td><td class="n"><b>${c.used == null ? "No target" : moneyRate(c.used)}</b>${c.thin ? ` <span class="chip">thin</span>` : ""}</td></tr>`).join("");
  return card("CTR calibration", `<div class="scroll"><table class="money-table"><thead><tr><th>Source</th><th>Position</th><th class="n">Impr.</th><th class="n">Clicks</th><th class="n">Observed</th><th class="n">Default</th><th class="n">Target used</th></tr></thead><tbody>${rows || '<tr><td colspan="7">No search data in this report.</td></tr>'}</tbody></table></div><p class="muted small">${esc(cal.method || "")} Buckets under ${num(cal.min_bucket_impressions)} impressions or ${num(cal.min_bucket_clicks)} clicks are thin. Pages need ${num(cal.min_page_impressions)} impressions for a target.</p>`, "From this portfolio's own clicks");
}
function moneyLeader(entry) {
  const sources = entry.sources ? `<span class="sub">${entry.sources.map(src => esc(src.source) + ": " + num(src.impressions) + " impr. · pos " + num(src.position) + " · target " + moneyRate(src.target_ctr) + " · +" + num(src.missed) + " modeled clicks").join(" | ")}</span>` : "";
  const clicks = Number.isFinite(entry.affiliate_clicks) ? `<b>${moneyValue(entry.affiliate_clicks)}</b><span class="sub">${esc(entry.affiliate_clicks_basis || "")}</span>` : `${entry.attribution_only ? "No loss" : "Not measured"}<span class="sub">${esc(entry.affiliate_clicks_reason || "")}</span>`;
  const w = entry.lift && entry.lift.window;
  const lift = entry.lift ? liftChip({status: entry.lift.status, date: entry.lift.date, windows: w ? {[w.days]: Object.fromEntries(Object.entries(w).filter(([k, v]) => k !== "days" && v != null))} : {}}) + `<span class="sub">${plural(entry.lift.edits, "engine edit")}</span>` : `<span class="muted small">No engine edit yet</span>`;
  const meta = [entry.effort && "Effort " + entry.effort, entry.risk && "risk " + entry.risk].filter(Boolean).join(", ");
  return `<tr class="row" data-open="${esc(entry.url)}" tabindex="0"><td><a href="#" data-open="${esc(entry.url)}">${esc(BY.get(entry.url)?.path || entry.url)}</a><span class="sub">${esc(siteName(entry.site))}</span></td><td class="n">${moneyValue(entry.value)}</td><td class="n">${clicks}</td><td>${moneyConfidence(entry.confidence, entry.confidence_reasons)}<span class="sub">Revenue: ${moneyRevenue(entry.revenue, entry.revenue_reason)}</span></td><td>${esc(entry.detail)}${entry.codes && !entry.attribution ? `<span class="sub">${esc(entry.codes.map(plainCodes).join(", "))}</span>` : ""}${sources}${entry.attribution ? `<span class="sub">${esc(plainCodes(entry.attribution.note))}</span>` : ""}${meta ? `<span class="sub">${esc(meta)}</span>` : ""}<span class="sub">Lift: ${lift}</span></td></tr>`;
}
function money(route) {
  const i = D.intelligence;
  if (!i || !i.portfolio || !i.leaders) return head("Monetization", "Evidence-based opportunities from the current audit.") + card("Not available", "<p>Rebuild the dashboard from the latest audit to compute monetization intelligence.</p>");
  const portfolio = i.portfolio, kind = MONEY_LEVERS.some(l => l[0] === route.q.kind) ? route.q.kind : "tracking";
  const lever = MONEY_LEVERS.find(l => l[0] === kind), leverMeta = (i.levers || {})[kind] || {};
  const bars = MONEY_PILLARS.map(([key,label]) => {
    const v = portfolio.pillars[key] || {}, known = Number.isFinite(v.score);
    return `<div class="money-pillar"><div><span>${label}</span><b>${known ? num(v.score)+"%" : "Not measured"}</b></div><div class="money-bar" role="img" aria-label="${label}: ${known ? v.score+" percent" : "not measured"}"><i style="width:${known ? Math.max(0,Math.min(100,v.score)) : 0}%"></i></div><small class="muted">Basis: ${num(v.basis)} ${key === "ctr" ? "target clicks" : "pages"} · ${moneyCoverage(v.coverage)}</small></div>`;
  }).join("");
  const levers = MONEY_LEVERS.map(([key,label,unit]) => {
    const meta = (i.levers || {})[key] || {};
    return `<a class="money-lever${key === kind ? " selected" : ""}" href="#/money?kind=${key}"${key === kind ? ' aria-current="true"' : ""}><span>${label}</span><strong>${num(portfolio.counts[key])}</strong><small>${unit}${key === "tracking" ? " · verify ownership" : key === "ctr" ? " · estimate only" : ""}</small><small>${moneyCoverage((portfolio.coverage || {})[key])}</small>${meta.effort ? `<small>Effort ${esc(meta.effort)} · risk ${esc(meta.risk)}</small>` : ""}</a>`;
  }).join("");
  const sites = [...i.sites].sort((a,b) => (a.score ?? 101) - (b.score ?? 101));
  const siteRows = sites.map(s => `<tr><td><a href="#/site/${encodeURIComponent(s.domain)}">${esc(siteName(s.domain))}</a></td><td class="n">${num(s.score)}</td><td class="n">${s.measured_pillars}/5</td><td class="n">${num(s.counts.tracking)}</td><td class="n">${moneyValue(s.ctr_clicks)}</td><td class="n">${num(s.counts.indexation)}</td><td class="n">${num(s.counts.commercial)}</td></tr>`).join("");
  const leaders = (i.leaders[kind] || []).map(moneyLeader).join("");
  const measurement = leverMeta.measurement;
  const leverNote = leverMeta.effort ? `<p class="muted small">Effort ${esc(leverMeta.effort)}, risk ${esc(leverMeta.risk)}: ${esc(leverMeta.risk_note)} ${moneyCoverage(leverMeta.coverage)}. ${lever[4]}: ${moneyValue(leverMeta.affiliate_clicks)} across ${plural(leverMeta.affiliate_clicks_measured || 0, "measured page")} of ${num(leverMeta.candidates)}. Revenue: ${moneyRevenue(leverMeta.revenue, i.revenue?.reason)}.${measurement ? ` Measure with ${esc(measurement.engine)} on ${esc(measurement.metric.replace(/_/g, " "))}, ${measurement.windows.join("/")}-day windows before and after each logged edit; ${plural(measurement.edited_pages, "candidate page")} already edited by the engine.` : ""}</p>` : "";
  const ref = (i.ga || []).filter(ga => Number.isFinite(ga.rate));
  const refLine = ref.length ? "Measured Amazon clicks per session: " + ref.map(ga => esc(siteName(ga.domain)) + " " + moneyRate(ga.rate)).join(", ") + "." : "No site has a measured Amazon click rate.";
  const stateLine = Object.entries(i.revenue?.epc_by_site || {}).filter(([, v]) => v.state).map(([d, v]) => esc(siteName(d)) + ": " + esc((REVENUE_STATE[v.state] || REVENUE_STATE.missing)[1])).join(", ");
  const revenueLine = (i.revenue?.measured ? "Measured EPC: " + Object.entries(i.revenue.epc_by_site || {}).filter(([, v]) => Number.isFinite(v.epc)).map(([d, v]) => esc(siteName(d)) + " " + moneyUsd(v.epc)).join(", ") + "." : "Revenue: Not measured - import Associates reports (ace associates).") + (stateLine ? " Revenue state: " + stateLine + "." : "");
  const form = `<form class="money-inputs" id="money-scenario"><label>Amazon click rate (%, assumption)<input name="amazonRate" type="number" min="0" max="100" step="0.1" required></label><label>Amazon EPC (USD, assumption)<input name="amazonEpc" type="number" min="0" max="1000" step="0.01" required></label><label>Other affiliate click rate (%, assumption)<input name="otherRate" type="number" min="0" max="100" step="0.1" required></label><label>Other affiliate EPC (USD, assumption)<input name="otherEpc" type="number" min="0" max="1000" step="0.01" required></label></form><output id="money-estimate" aria-live="polite" class="money-estimate">Enter assumptions</output><p class="muted small">Modeled scenario, not a forecast and not measured revenue: modeled extra search clicks times your assumed rates and EPC, assuming each extra click becomes a visit. Rates are mutually exclusive. No indexation or CTA uplift added, to avoid double counting. ${refLine} ${revenueLine}</p>`;
  return head("Monetization", "Find commercial opportunities, prioritize evidence and verify outcomes.") +
    `<div class="stack"><div class="money-hero">${card("Portfolio readiness", `<div class="money-score"><strong>${num(portfolio.score)}</strong><span>/100</span></div><p class="muted">${portfolio.measured_pillars} of 5 pillars measured · ${num(portfolio.loaded)} loaded pages</p><p class="muted small">${esc(i.method)}</p>`)}${card("Measured pillars", bars)}</div>
    ${card("Revenue levers", `<div class="money-levers">${levers}</div><p class="muted small">${num(portfolio.widget_pages)} native widget-tag findings${Number.isFinite(portfolio.widget_foreign_pages) ? ` (${num(portfolio.widget_foreign_pages)} with no ID or another account's ID, possible lost commission; ${num(portfolio.widget_other_site_pages)} with another of the owner's IDs, attribution only)` : ""}; investigate shared source once per site. ${num(i.programs.active)} active listed affiliate programs; recurring terms and earnings not inferred. ${i.revenue ? (i.revenue.measured ? "Revenue uses measured Associates EPC." : "Revenue: Not measured - import Associates reports.") : ""}</p>`)}
    ${card(lever[1], `<div class="scroll"><table class="money-table"><thead><tr><th>Page</th><th class="n">${lever[3]}</th><th class="n">${lever[4]}</th><th>Confidence</th><th>Next action</th></tr></thead><tbody>${leaders || '<tr><td colspan="5">No eligible candidates in this report.</td></tr>'}</tbody></table></div>${leverNote}`, "Top 25 by expected affiliate clicks, current report")}
    ${card("Site scorecard", `<div class="scroll"><table><thead><tr><th>Site</th><th class="n">Score</th><th class="n">Pillars</th><th class="n">Tracking</th><th class="n">CTR upside*</th><th class="n">Indexation</th><th class="n">Commercial</th></tr></thead><tbody>${siteRows}</tbody></table></div><p class="small muted">* Modeled clicks from the calibrated CTR, not guaranteed traffic. Compare scores only when measurement coverage is comparable.</p>`)}
    ${moneyGa(i.ga)}${moneyFreshness(i.freshness)}${moneyCalibration(i.calibration)}
    ${card("Scenario calculator", `<p>Modeled CTR opportunity: <b>${moneyValue(portfolio.ctr_clicks)}</b> extra search clicks in 28 days.</p>${form}`, "Modeled scenario")}</div>`;
}
money.after = () => {
  const f = $("#money-scenario");
  if (!f) return;
  const defaults = {amazonRate: 8, amazonEpc: 0.15, otherRate: 2, otherEpc: 0.5};
  const saved = store.get("ace-money-scenario", defaults);
  for (const k of Object.keys(defaults)) f.elements[k].value = saved[k] ?? defaults[k];
  const update = () => {
    const v = Object.fromEntries(Object.keys(defaults).map(k => [k, f.elements[k].valueAsNumber]));
    const out = $("#money-estimate");
    if (!f.checkValidity() || Object.values(v).some(x => !Number.isFinite(x)) || v.amazonRate + v.otherRate > 100) {
      out.textContent = "Enter valid assumptions with combined click rates at most 100%.";
      return;
    }
    store.set("ace-money-scenario", v);
    const extra = D.intelligence.portfolio.ctr_clicks;
    if (!Number.isFinite(extra)) {
      out.textContent = "Modeled scenario: illustrative upside not available, because search CTR is not measured in this report.";
      return;
    }
    const amazon = extra * v.amazonRate/100 * v.amazonEpc, other = extra * v.otherRate/100 * v.otherEpc;
    out.textContent = "Modeled scenario: " + moneyUsd(amazon + other) + " illustrative upside / 28 days · Amazon " + moneyUsd(amazon) + " · Other " + moneyUsd(other) + " (your assumptions, not measured revenue)";
  };
  f.addEventListener("input", update);
  update();
};
function pageDiagnosis(p) {
  const stats = [["Google impressions",p.gimpr],["Google clicks",p.gclicks],["Bing impressions",p.bimpr],["Bing clicks",p.bclicks],["Organic landing sessions",p.sessions],["Amazon click events",p.aclicks]];
  const lines = [p.url, "Audit report: "+D.generated, ...stats.map(([label,value]) => label+": "+(value == null ? "Not measured or not reported" : num(value))), "Findings:", ...p.codes.map(c => "- "+issue(c).label+": "+issue(c).action), "Verify live page, query intent and event tracking; back up, make a targeted change, then measure comparable windows."];
  const rate = (c,i) => c != null && i > 0 ? pct(c/i) : "Not measured";
  return `<section><h3>Commercial diagnosis</h3><div class="money-diagnosis">${stats.map(([label,v]) => `<div><small>${label}</small><b>${num(v)}</b></div>`).join("")}</div><p class="muted small">Google CTR: ${rate(p.gclicks,p.gimpr)} · Bing CTR: ${rate(p.bclicks,p.bimpr)}. Organic landing sessions and Amazon click events have different attribution scopes, so they are not a conversion funnel.</p><button class="btn" type="button" data-copy="${esc(lines.join("\n"))}">${icon("copy")}Copy action brief</button></section>`;
}

/* ---------- Work queue ---------- */
const QUEUE_REASONS = [["regression", "Post-edit regression"], ["indexing", "Indexation / crawl"], ["tracking", "Tracking / compliance"], ["placement", "Affiliate placement"], ["other", "Other opportunities"]];
function queueReason(p) {
  if (REGRESS.has(p.url)) return "regression";
  if (p.codes.some(c => issue(c).group === "indexing" || /^http_/.test(c))) return "indexing";
  if (p.codes.some(c => /tag|sponsored|disclosure|foreign_id|blocked_product/.test(c))) return "tracking";
  if (p.codes.some(c => /amazon_links|first_link|affiliate_mention/.test(c))) return "placement";
  return "other";
}
function queueHref(q) {
  const params = new URLSearchParams(Object.entries(q).filter(([k,v]) => v && !(k === "show" && v === "open") && !(k === "p" && String(v) === "1")));
  return "#/queue" + (params.size ? "?" + params.toString() : "");
}
const queueShow = q => ["open", "done", "all"].includes(q.show) ? q.show : "open";
function queueScope(q) {
  const show = queueShow(q), needle = String(q.q || "").trim().toLowerCase();
  return QUEUE.filter(p => (show === "all" || (show === "done") === handled(p)) &&
    (!q.site || p.s.domain === q.site) && (!q.reason || queueReason(p) === q.reason) &&
    (!needle || p.url.toLowerCase().includes(needle)));
}
function queue(route) {
  const q = route.q, show = queueShow(q);
  const engine = QUEUE.filter(engineFixed).length, done = QUEUE.filter(handled).length;
  const scope = queueScope(q);
  const pages = Math.max(1, Math.ceil(scope.length / PER));
  const current = Math.min(pages, Math.max(1, Math.floor(Number(q.p) || 1)));
  const shown = scope.slice((current - 1) * PER, current * PER);
  const tab = (k,l,n) => `<a class="btn" href="${esc(queueHref({...q,show:k,p:1}))}" aria-pressed="${show === k}">${l} <span class="muted">${num(n)}</span></a>`;
  const options = (values, selected) => values.map(([v,l]) => `<option value="${esc(v)}"${v===selected?" selected":""}>${esc(l)}</option>`).join("");
  const reasonBase = queueScope({ ...q, reason: "" });
  const reasons = `<div class="chips-row" role="group" aria-label="Why the page is here">${[["", "Everything", reasonBase.length], ...QUEUE_REASONS.map(([v, l]) => [v, l, reasonBase.filter(p => queueReason(p) === v).length])].filter(r => !r[0] || r[2] || r[0] === q.reason).map(([v, l, n]) => `<a class="chip pick" href="${esc(queueHref({ ...q, show, reason: v, p: 1 }))}"${(q.reason || "") === v ? ' aria-current="true"' : ""}>${esc(l)} <b>${num(n)}</b></a>`).join("")}</div>`;
  const fell = QUEUE.filter(p => REGRESS.has(p.url) && !handled(p)).length;
  const measured = scope.filter(p => p.gclicks != null || p.bclicks != null);
  const search = measured.length ? num(sum(measured,p=>p.search)) : "Not measured";
  const body = table(shown, queueCols(), { cls: "as-cards" });
  return head("Work queue", "Pages with visitors and something to gain, most promising first.", `<div class="seg-ctl" role="group" aria-label="Show">${tab("open","Open",QUEUE.length-done)}${tab("done","Done",done)}${tab("all","All",QUEUE.length)}</div>`) +
    `<div class="stack"><section class="card"><div class="bd flush">
      <div id="queue-summary" style="display:flex;flex-wrap:wrap;gap:6px 16px;align-items:baseline;margin-bottom:10px"><b>${num(done)} of ${num(QUEUE.length)} handled</b><span class="muted small">${num(engine)} by the engine · ${num(done-engine)} ${API.controlStore ? (API.taskReady ? "marked in the shared task log for this report" : "shared task state unavailable") : "marked in this browser for this report (local only)"}${fell ? ` · ${plural(fell,"unresolved regression")}` : ""}</span></div>
      <div class="progress" role="img" aria-label="${done} of ${QUEUE.length} pages handled"><i style="width:${QUEUE.length ? done/QUEUE.length*100 : 0}%"></i></div>
      </div></section><section class="card"><div class="bd flush paged">
      ${reasons}
      <form class="filters queue-filters" id="queue-filters" data-render-site="${esc(q.site || "")}"><input type="search" name="q" placeholder="Search URLs" aria-label="Search queue URLs" value="${esc(q.q||"")}"><select name="site" aria-label="Filter queue by site"><option value="">All sites</option>${options(D.sites.map(s=>[s.domain,s.name]),q.site)}</select><select name="reason" aria-label="Filter queue by reason"><option value="">All reasons</option>${options(QUEUE_REASONS,q.reason)}</select><button class="btn" type="submit">Apply filters</button><a class="btn" href="${esc(queueHref({show}))}">Reset</a></form>
      ${body}<div class="pager" aria-label="Queue pagination"><span>${num(scope.length ? (current-1)*PER+1 : 0)}–${num(Math.min(current*PER,scope.length))} of ${num(scope.length)}</span><button class="btn sm" type="button" id="queue-export"${scope.length?"":" disabled"}>${icon("down")}Export matching</button><span class="grow"></span><a class="btn sm" href="${esc(queueHref({...q,show,p:Math.max(1,current-1)}))}"${current<=1?` aria-disabled="true" tabindex="-1"`:""}>Previous</a><span>Page ${current} of ${pages}</span><a class="btn sm" href="${esc(queueHref({...q,show,p:Math.min(pages,current+1)}))}"${current>=pages?` aria-disabled="true" tabindex="-1"`:""}>Next</a></div>
      <p class="small muted" style="margin-top:12px">${plural(scope.length, "page")} here with ${search === "Not measured" ? "no measured search clicks" : `${search} search clicks`} (${num(measured.length)} measured). Priority weighs demand against the gap to close; it is not projected earnings. A tick lasts until the next report, or until the page falls again.</p></div></section></div>`;
}
queue.after = route => {
  $("#queue-filters").addEventListener("submit", e => { e.preventDefault(); const f = new FormData(e.currentTarget); location.hash = queueHref({show:route.q.show, q:String(f.get("q")||"").trim(), site:f.get("site"), reason:f.get("reason")}); });
  $$("#queue-filters select").forEach(el => el.addEventListener("change", () => $("#queue-filters").requestSubmit()));
  $("#queue-export").addEventListener("click", () => exportCsv(queueScope(route.q)));
};

/* ---------- Findings ---------- */
function findings() {
  const section = ([group, title]) => {
    const codes = Object.keys(D.issues).filter(c => issue(c).group === group && total(c)).sort((a, b) => RANK[issue(a).severity] - RANK[issue(b).severity] || total(b) - total(a));
    if (!codes.length) return "";
    const max = Math.max(...codes.map(total));
    return card(title, `<div class="scroll"><table><thead><tr><th class="page">Finding</th><th class="n">Pages</th><th class="n">Change</th><th class="n">Sites</th><th class="fit hb">Handled by</th></tr></thead><tbody>${codes.map(c => {
      const i = issue(c), n = total(c), t = trend(c), d = t ? t.now - t.was : 0, h = handling(c);
      return `<tr class="row" data-href="#/pages?issue=${c}" tabindex="0"><td class="page">${status(i.severity)}<span class="sub" style="color:var(--ink);font-size:13.5px;font-weight:560">${esc(i.label)}</span>${i.action ? `<span class="sub">${esc(i.action)}</span>` : ""}</td>
        <td class="n"><b>${num(n)}</b><span class="inbar"><i style="width:${(n / max * 100).toFixed(1)}%"></i></span></td>
        <td class="n">${t ? (d ? signed(d) : "0") : "–"}</td><td class="n">${D.sites.filter(s => s.issues[c]).length}</td><td class="fit">${h ? handleChip(h) : `<span class="muted">Note only</span>`}</td></tr>`;
    }).join("")}</tbody></table></div>`, group === "money" ? "Select a finding to see its pages" : "");
  };
  const toFix = sum(D.sites, s => s.to_fix), auto = Object.keys(D.issues).filter(c => handling(c)?.cls === "auto" && total(c)).length, off = Object.keys(D.issues).filter(c => issue(c).fix && !issue(c).fix_on && total(c)).length;
  const alerts = () => alertsCard(parse().q.kind);
  return head("Findings", `Every check the engine runs, across all sites${D.previous ? `, with the change since ${day(D.previous)}` : ""}.`, `<a class="btn" href="#/controls">Change what is automatic</a>`) +
    `<div class="stack">
      ${openAlerts().some(a => (a.urls || []).length) ? later(["pages"], "Alerts from the engine", alerts) : part("Alerts from the engine", alerts)}
      <div class="tiles">
        ${tile("Pages to fix", num(toFix), "With a finding that costs clicks or commission")}
        ${tile("Finding types handled automatically", num(auto), "On sites whose login secret exists")}
        ${tile("Automatic fixes switched off", num(off), off ? "Present on pages, fix disabled in sites.yaml" : "")}
      </div>
      ${GROUPS.map(g => part(g[1], () => section(g))).join("")}
    </div>`;
}

findings.after = route => { if (route.q.kind) $(`.fold[data-kind="${CSS.escape(route.q.kind)}"]`)?.scrollIntoView({ block: "start" }); };

/* ---------- Activity ---------- */
const pathOf = url => { try { return new URL(url).pathname; } catch { return url; } };
const siteName = domain => prepare.siteNames?.get(domain) || domain;
const LIFT_HEAD = () => (D.lift ? `<th>After the edit</th>` : "");
/* "box_updated=1 | B0ABC (search); B0DEF (page) | lock token 5" as what was done and to which products. */
function fixText(f) {
  const [what, ...more] = String(f.changes || f.fixes || "").split("|").map(x => x.trim());
  const done = what.split(/[;,]\s*/).filter(Boolean).map(x => { const [k, n] = x.split("="); return (EDIT_LABEL[k] || PLAIN_EDIT[k] || k.replace(/_/g, " ")) + (+n > 1 ? ` (${num(+n)})` : ""); });
  const products = more.filter(x => x && !/^lock token/.test(x)).map(x => x.replace(/ \((?:search|page|plan)\)/g, "").replace(/;\s*/g, " · "));
  return esc(done.join(", ")) + (products.length ? `<span class="sub">${esc(products.join(" · "))}</span>` : "");
}
function fixTable(rows, showSite = true) {
  return `<div class="scroll"><table><thead><tr><th>Page</th><th>Change</th><th>Result</th>${LIFT_HEAD()}</tr></thead><tbody>${rows.map(f => {
    const when = f.date || f.report;
    return `<tr class="row" data-open="${esc(f.url)}" tabindex="0"><td><span class="path">${esc(pathOf(f.url))}</span>${showSite ? `<span class="sub">${esc(siteName(f.site))}</span>` : ""}</td>
      <td>${fixText(f)}${when ? `<span class="sub">${day(when)}${f.source === "daily refresh" ? " · daily box refresh" : ""}</span>` : ""}</td>
      <td>${f.status === "fixed" ? status("good", "Live") : f.status === TAKEN_DOWN ? status("warning", "Product box taken down") + (savedStatus(f) !== "fixed" ? `<span class="sub">Not visible on the live page when checked${hiddenCause(savedStatus(f)) ? ": " + esc(hiddenCause(savedStatus(f)).toLowerCase()) : ""}</span>` : "") : status("warning", savedStatus(f) === "live_stale_cache" ? "Saved, cache showed the old copy" : "Saved, not visible on the live page")}${f.still_failing_on_live_page && savedStatus(f) !== "live_stale_cache" ? `<span class="sub">Still found: ${esc(f.still_failing_on_live_page.split(" ").map(c => issue(c).label).join(", "))}</span>` : ""}</td>${D.lift ? `<td>${liftChip(liftFor(f.url, f.date))}</td>` : ""}</tr>`;
  }).join("")}</tbody></table></div>`;
}
/* The edit ledger (data/edits.csv): every live save, weekly fixes and daily box refreshes alike. */
const EDIT_LABEL = { box_added: "Product box added", box_updated: "Product box rebuilt", box_removed: "Product box removed", box_fallback: "Product box as plain links", rel_added: "Links marked sponsored",
  disclosure_added: "Disclosure added", blocked_repointed: "Blocked product repointed", restored: "Restored from backup", rollback: "Rolled back",
  claims_rewritten: "Unverified test claims softened", seo_copy: "Search title/description updated", seo_copy_rolled_back: "Search title/description undone", content_refreshed: "Article content refreshed", tags_fixed: "Tracking IDs fixed",
  affiliate_link_added: "Affiliate programs linked", affiliate_rel_added: "Affiliate links marked sponsored", affiliate_link_removed: "Retired program's links removed" };
const LEDGER_MAX = 300;
function editTable(rows) {
  const shown = rows.slice(0, LEDGER_MAX), totalEdits = Math.max(D.edits_total || 0, rows.length);
  const dl = Array.isArray(D.downloads) && D.downloads.includes("edits.csv") ? `<a href="downloads/edits.csv" download>Download full ledger CSV</a>` : (gh("") ? ext(gh("/blob/main/data/edits.csv"), "Full ledger", "") : "The full ledger is data/edits.csv.");
  return `<div class="scroll"><table><thead><tr><th>Date</th><th style="width:36%">Page</th><th>Change</th>${LIFT_HEAD()}</tr></thead><tbody>${shown.map(e =>
    `<tr class="row" data-open="${esc(e.url)}" tabindex="0"><td class="fit">${day(e.date)}${dailyRun(e.run) ? `<span class="sub">daily refresh</span>` : ""}</td><td><span class="path">${esc(pathOf(e.url))}</span><span class="sub">${esc(siteName(e.site))}</span></td>
      <td>${esc(EDIT_LABEL[e.change] || String(e.change || "").replace(/_/g, " "))}${e.asins ? `<span class="sub">${esc(e.asins)}</span>` : ""}${editDetail(e) ? `<span class="sub">${esc(editDetail(e))}</span>` : ""}</td>${D.lift ? `<td>${liftChip(liftFor(e.url, e.date))}</td>` : ""}</tr>`).join("")}</tbody></table></div>` +
    (totalEdits > shown.length ? `<p class="small muted" style="margin-top:10px">Showing the newest ${num(shown.length)} of ${num(totalEdits)} edits. ${dl}</p>` : "");
}
function removedCard() {
  const rows = Object.entries(removedBoxes());
  if (!rows.length) return "";
  return card("Boxes removed by editors", `<div class="scroll"><table><thead><tr><th>Page</th><th>Products it had</th><th>Status</th></tr></thead><tbody>${rows.map(([url, b]) => {
    const pg = BY.get(url);
    return `<tr class="row" data-open="${esc(url)}" tabindex="0"><td><span class="path">${esc(pg ? pg.path : pathOf(url))}</span><span class="sub">${esc(pg ? pg.s.name : "")}</span></td><td>${esc((b.asins || []).join(" · "))}</td><td>${status("info", "Removed by an editor - not re-added")}${b.removed ? `<span class="sub">noticed ${day(b.removed)}</span>` : ""}</td></tr>`;
  }).join("")}</tbody></table></div>`, "The engine never puts these back");
}
// Why saved changes were not seen on the live page when the save was checked, by cause: a CDN cache
// still served the old copy (live_stale_cache; a purge usually clears it), another plugin rewrote the
// page at display time (saved_but_live_page_unchanged), or the page did not load (live_unverified).
/* Text the engine stored for itself ("live_stale_cache; box_updated=1; still failing: box_not_live"), in words. A
   finding's code becomes its short name; what the row already says (the change, the save lock) is left out. */
const plainCodes = t => String(t || "").replace(/\b[a-z]+(?:_[a-z0-9]+)+\b/g, c => (D.issues[c] ? D.issues[c].short || D.issues[c].label : c.replace(/_/g, " ")));
function editDetail(e) {
  const parts = String(e.detail || "").split(/;\s*/).filter(Boolean), state = parts.find(x => hiddenCause(x));
  const rest = parts.filter(x => x !== state && !["fixed", "saved_live_pending"].includes(x) && !/^\w+=\d+$/.test(x) && !/^still failing:/.test(x) && !/^backup /.test(x));
  const why = state === "live_stale_cache" ? "Saved. A cache still served the old copy when checked" : state === "live_unverified" ? "Saved. The live page could not be checked" : state ? "Saved, but another plugin rewrites the page at display time" : "";
  return [why, ...rest.map(plainCodes).map(x => x.charAt(0).toUpperCase() + x.slice(1))].filter(Boolean).join(". ");
}
const HIDDEN_CAUSE = [["live_stale_cache", "A cache still served the old copy"], ["saved_but_live_page_unchanged", "Another plugin rewrites the page at display time"], ["live_unverified", "Could not be checked (the page did not load, or a same-product rebuild looks identical)"]];
const hiddenCause = st => (HIDDEN_CAUSE.find(c => c[0] === st) || [])[1] || "";
const hiddenNote = fixes => {
  const parts = HIDDEN_CAUSE.map(([st, why]) => [fixes.filter(f => (f.saved_status || f.status) === st).length, why]).filter(([n]) => n);
  return parts.length ? parts.map(([n, why]) => `${why}: ${num(n)}`).join(" · ") + " (checked when saved)" : "";
};
function activity() {
  const subs = () => D.submissions.length ? `<div class="scroll"><table><thead><tr><th>Site</th><th class="n">New or changed</th><th class="n">Unchanged</th><th class="n">Total submitted</th><th>Result</th></tr></thead><tbody>${D.submissions.map(r => {
    const s = D.sites.find(x => x.domain === r.site), okay = r.status === "submitted" || r.status === "nothing_new";
    return `<tr><td><a href="#/site/${esc(r.site)}">${esc(s?.name || r.site)}</a></td><td class="n">${num(+r.urls_new_or_changed || 0)}</td><td class="n">${num(+r.urls_unchanged || 0)}</td><td class="n">${num(r.total)}</td><td>${status(okay ? "good" : "warning", r.detail || r.status.replace(/_/g, " "))}</td></tr>`;
  }).join("")}</tbody></table></div>` : `<p class="muted">No submission was recorded in this report.</p>`;
  // a taken-down box is a page change too: live or not as its save was (saved_status)
  const live = D.fixes.filter(f => (f.saved_status || f.status) === "fixed").length, ledger = D.edits.length > 0;
  const changes = () => ledger
    ? card("Changes made to pages", editTable(D.edits), "Every live save, newest first, including the daily box refresh", `<a class="btn sm" href="#/results">What the edits did</a>`)
    : card("Changes made to pages", D.fixes.length ? fixTable(D.fixes) : `<p class="muted">No page was changed in this report.</p>`, "WordPress keeps the previous version of each page as a revision");
  return head("Activity", `What the engine ran, changed and sent. Page changes cover every report and daily box refresh; submissions are from the report of ${day(D.generated)}.`) +
    `<div class="stack">
      <div class="tiles">
        ${part("Page changes", () => (ledger ? tile("Edits recorded", num(Math.max(D.edits_total || 0, D.edits.length)), D.edits[0] ? `Latest ${day(D.edits[0].date)}` : "") : tile("Page changes live", num(live))))}
        ${part("Saved but not visible", () => tile("Saved but not visible", num(D.fixes.length - live), hiddenNote(D.fixes)))}
        ${part("Pages sent this run", () => tile("Pages sent this run", num(sum(D.submissions, r => +r.urls_new_or_changed)), "New or changed since the last submission"))}
        ${part("Pages submitted in total", () => tile("Pages submitted in total", num(sum(D.sites, s => s.submitted))))}
      </div>
      ${part("What the last run did", healthCard)}
      ${part("Safety brakes", safetyCard)}
      ${D.repository ? card("Engine runs", `<div data-run-list></div>`, "Live from GitHub", ext(gh("/actions"), "All runs", "btn sm")) : ""}
      ${part("Changes made to pages", changes)}
      ${part("Boxes removed by editors", removedCard)}
      ${part("Submissions to search engines", () => card("Submissions to search engines", subs(), "IndexNow: Bing, Yandex, Seznam, Naver and others. Google does not use it."))}
    </div>`;
}

/* ---------- Results ----------
   What the engine's edits did: measured lift (search data before and after each edit, against matched
   control pages where the lift engine found them), the holdout experiments, and the modeled upside kept
   apart from it. Waiting or thin data is shown as unknown. */
const liftConfidence = c => ["pending", "insufficient_data", "inconclusive"].includes(c.status) ? ["unknown", "Unknown"]
  : c.control && c.control !== "none" ? ["measured", `Higher: against ${c.control} control pages`] : ["estimated", "Lower: before/after only, no control"];
function results() {
  const L = D.lift, exp = D.experiments && Array.isArray(D.experiments.experiments) ? D.experiments.experiments : [];
  const counts = L ? Object.keys(LIFT_STATE).map(k => [k, L.counts && typeof L.counts === "object" ? (L.counts[k] || 0) : L.edits.filter(e => e && e.status === k).length]) : [];
  const n = k => (counts.find(c => c[0] === k) || [, 0])[1];
  const through = L ? Object.entries(L.data_through || {}).filter(([, v]) => v).map(([k, v]) => `${esc(SOURCE_NAME[k] || k)} ${day(v, 1)}`).join(", ") : "";
  const tiles = L ? `<div class="tiles">
      ${tile("Improved after an edit", num(n("improved")), basis("measured", "Measured") + "Search clicks or impressions rose beyond the noise")}
      ${tile("Fell after an edit", num(n("regression")), basis("measured", "Measured") + "Search clicks or impressions fell; the ones not yet undone are listed below")}
      ${tile("No change (equivalent)", num(n("no_change")), basis("measured", "Measured") + "Shown to be within a small margin of the before window")}
      ${tile("Not decided yet", num(n("pending") + n("insufficient_data") + n("inconclusive")), basis("unknown", "Unknown") + `Too recent or too little data (${num(n("pending") + n("insufficient_data"))}), or measured but inconclusive (${num(n("inconclusive"))})`)}
    </div>` : "";
  const cohorts = () => {
    const rows = (L.cohorts || []).filter(Boolean).sort((a, b) => RANK[(LIFT_STATE[a.status] || LIFT_STATE.pending)[0]] - RANK[(LIFT_STATE[b.status] || LIFT_STATE.pending)[0]] || (b.n || 0) - (a.n || 0));
    if (!rows.length) return card("Lift by change type", `<p class="muted">No edit is old enough to measure yet.</p>`);
    const known = rows.filter(c => !["pending", "insufficient_data"].includes(c.status)), waiting = rows.filter(c => !known.includes(c));
    const list = some => `<div class="scroll"><table><thead><tr><th>Site</th><th>Change</th><th class="n">Pages</th><th>Outcome</th><th>Confidence</th></tr></thead><tbody>${some.map(c => {
      const [sev, text] = LIFT_STATE[c.status] || LIFT_STATE.pending, [kind, conf] = liftConfidence(c);
      return `<tr><td><a href="#/site/${encodeURIComponent(c.site)}">${esc(siteName(c.site))}</a></td><td>${esc(changeName(c.change))}<span class="sub">${esc(String(c.metric || "").replace(/_/g, " "))}</span></td><td class="n">${num(c.n)}</td><td>${status(sev, text)}${c.detail ? `<span class="sub">${esc(c.detail)}</span>` : ""}</td><td>${basis(kind, conf)}</td></tr>`;
    }).join("")}</tbody></table></div>`;
    return card("Lift by change type", `${known.length ? list(known) : `<p class="muted">No group of edits has a verdict yet.</p>`}${waiting.length ? `<details class="numbers"><summary>${plural(waiting.length, "group")} still waiting for enough search data</summary><div style="margin-top:10px">${list(waiting)}</div></details>` : ""}<p class="muted small" style="margin-top:10px">Confidence follows the method: a matched control group separates the edit from a site-wide swing; before/after alone cannot.</p>`, through ? `Search data through ${through}` : "");
  };
  const experiments = () => card("Holdout experiments", exp.length
    ? `<div class="scroll"><table><thead><tr><th>Experiment</th><th>Outcome</th><th>Detail</th></tr></thead><tbody>${exp.map(e => `<tr><td><b>${esc(e.id)}</b><span class="sub">${esc(siteName(e.site))} · ${esc(e.fix)} (${pct(e.share)} holdout)</span></td><td>${e.status === "regression" ? status("critical", "Fell") : e.status === "improved" ? status("good", "Improved") : basis("unknown", String(e.status || "pending").replace(/_/g, " "))}</td><td class="small muted">${e.treated || e.holdout ? `${num(e.treated)} treated / ${num(e.holdout)} holdout` : ""}${e.detail ? ` · ${esc(e.detail)}` : ""}</td></tr>`).join("")}</tbody></table></div>`
    : `<p>${basis("unknown", "None running")}No holdout experiment is recorded, so no fix has a randomized comparison yet.</p>`);
  const estimated = () => {
    const i = D.intelligence, pf = i && i.portfolio;
    if (!pf) return card("Estimated upside", `<p class="muted">Not computed in this build.</p>`);
    const cov = (pf.coverage || {}).ctr;
    return card("Estimated upside", `<p>${basis("estimated", "Estimated")}<b>${moneyValue(pf.ctr_clicks)}</b> extra search clicks in 28 days if pages reached the portfolio's own calibrated click-through rate. ${moneyCoverage(cov)}.</p>
      <p class="small muted" style="margin-top:8px">A model, not a result: it is not added to any measured figure above. Revenue: ${moneyRevenue(null, i.revenue && i.revenue.reason)}.</p>`, "Modeled", `<a class="btn sm" href="#/money?kind=ctr">Monetization</a>`);
  };
  return head("Results", "What the engine's edits changed. Measured: seen in search data before and after each edit. Estimated: modeled. Unknown: not measurable yet.") +
    `<div class="stack">
      ${L ? tiles : card("Measured lift", `<p>${basis("unknown", "Unknown")}No lift record yet: the engine measures each edit once enough search data exists after it.</p>`)}
      ${L ? part("Lift by change type", cohorts) : ""}
      ${L ? part("After the edits", regressionsCard) : ""}
      ${part("Holdout experiments", experiments)}
      ${later(["intelligence"], "Estimated upside", estimated)}
    </div>`;
}

/* ---------- Notes ---------- */
function notes(route) {
  const packs = D.action_packs.length ? `<div class="nav-h">Action packs</div>${D.action_packs.map(a => (gh("") ? `<a href="${esc(gh("/blob/main/" + a.path))}" target="_blank" rel="noopener">${esc(siteName(a.domain))}${icon("ext", "ico")}</a>` : `<span class="muted small" style="padding:7px 10px">${esc(a.path)}</span>`)).join("")}` : "";
  if (!D.notes.length) return head("Notes", "No notes are in the repository yet.") + (packs ? `<nav class="card list" aria-label="Action packs" style="padding:8px">${packs}</nav>` : "");
  const cur = D.notes.find(n => n.slug === route.arg) || D.notes[0];
  return head("Notes", "The full report and the written findings behind the numbers") +
    `<div class="split"><nav class="card list" aria-label="Notes" style="padding:8px">${D.notes.map(n => `<a href="#/notes/${esc(n.slug)}"${n === cur ? ' aria-current="page"' : ""}>${esc(n.title)}</a>`).join("")}${packs}</nav>
      <article class="card"><div class="bd prose flush">${cur.html}</div></article></div>`;
}

/* ---------- Controls ---------- */
function pullStatus() {
  const ps = D.pull_status;
  if (!ps) return "";
  const names = { gsc: "Search Console", inspect: "URL Inspection", bing: "Bing", ga4: "Analytics" };
  return `<p class="kv" style="margin-bottom:12px"><span>Last pull <b>${day(ps.pulled)}</b></span>${Object.entries(ps.sources || {}).map(([k, v]) =>
    `<span ${tipAttr(esc(v))}>${status(v === "ok" ? "good" : v.startsWith("skipped") ? "info" : "warning", `${names[k] || k}: ${v === "ok" ? "ok" : v.startsWith("skipped") ? "skipped" : "problems"}`)}</span>`).join("")}</p>`;
}
function sourcesTable() {
  const cell = (ok, text) => (ok ? `<td>${text}</td>` : `<td class="muted">${text}</td>`);
  return `<div class="scroll"><table><thead><tr><th>Site</th><th>Search Console</th><th>Bing</th><th>Analytics</th><th>Google index check</th></tr></thead><tbody>${D.sites.map(s => {
    const gw = s.gsc_window, bw = s.bing_window, ga = s.ga;
    return `<tr><td><a href="#/site/${esc(s.domain)}">${esc(s.name)}</a></td>
      ${cell(s.has_gsc, s.has_gsc ? `${day(gw.start, 1)} to ${day(gw.end, 1)}<span class="sub">${esc(gw.property || "")}</span>` : "No data")}
      ${cell(s.has_bing, s.has_bing ? `${day(bw.start, 1)} to ${day(bw.end, 1)}<span class="sub">pulled ${day(bw.pulled, 1)}</span>` : "No data")}
      ${cell(ga && ga.sessions, ga ? `${ga.property ? `Property ${esc(ga.property)}` : "No readable property"}<span class="sub">${ga.sessions ? `${day(ga.start, 1)} to ${day(ga.end, 1)}` : esc((ga.notes || [])[0] || "no visits recorded")}</span>` : "Not configured")}
      ${cell(s.google_inspected, s.google_inspected ? `${num(s.google_inspected)} pages<span class="sub">latest ${day(s.inspected_at, 1)}</span>` : "Not yet")}</tr>`;
  }).join("")}</tbody></table></div>`;
}
function controls() {
  const repo = D.repository;
  if (!repo) return head("Controls", "The repository address is not known, so the action links cannot be built. Add <code>repository: owner/name</code> to <code>sites.yaml</code>.");
  const action = (title, text, link) => `<div class="card action"><h3>${esc(title)}</h3><p>${text}</p><div>${link}</div></div>`;
  const cmd = text => `<div class="cmd"><span>${esc(text)}</span><button type="button" data-copy="${esc(text)}">Copy</button></div>`;
  const pick = (id, base, label, tail = "") => `<div class="filters" style="margin:0"><select id="${id}" aria-label="Site">${D.sites.map(s => `<option value="${esc(s.domain)}">${esc(s.name)}</option>`).join("")}</select><a class="btn" data-base="${esc(base)}" data-tail="${esc(tail)}" data-pick="${id}" href="${esc(base + D.sites[0].domain + tail)}" target="_blank" rel="noopener">${esc(label)}${icon("ext")}</a></div>`;
  const auto = Object.keys(FIX_LABEL).map(f => `<li><b>${esc(f)}</b> ${D.auto_fix.includes(f) ? `<span class="chip auto">${icon("bolt")}On</span>` : `<span class="chip">Off</span>`}<br>${esc(FIX_LABEL[f])}</li>`).join("");
  const next = nextRun();
  return head("Controls", `Start the engine and follow its runs here when you are signed in. Everything else opens the real control in GitHub, in <a href="${gh("")}" target="_blank" rel="noopener">${esc(repo)}</a>.`) +
    `<div class="stack">
      ${card("Take action", `<div class="acts" data-acts>${slot("run-weekly", "", "", "primary")}${slot("refresh-boxes")}${slot("plan-new")}</div>${roNote()}<p class="small" data-api-error></p>
        <p class="small muted" style="margin-top:10px">Actions for one page (rebuild or remove its product box, undo the last change, clear its cache, resubmit it to Bing) are in each page's detail panel.</p>`, "Each one asks before it starts")}
      <div data-live-runs></div>
      <div data-off-only>${card("Engine runs", `<div data-run-list></div>${next ? `<p class="small muted" style="margin-top:12px">Next scheduled run: ${esc(when(next))} (your time).</p>` : ""}`, "Live from GitHub",
        ext(gh("/actions/workflows/weekly-audit.yml"), "Run the engine", "btn primary sm") + ext(gh("/actions"), "All runs", "btn sm"))}</div>
      <div class="actions">
        ${action("Run the engine now", "Crawls every site, scores pages, applies the switched-on fixes and submits changed pages. On the page that opens, choose <b>Run workflow</b>. Untick fixes or submissions for a report-only run.", ext(gh("/actions/workflows/weekly-audit.yml"), "Open the workflow", "btn primary")).replace('class="card action"', 'class="card action" data-off-only')}
        ${action("Change sites and rules", "Sites, tracking IDs, blocked products and which fixes the engine may apply on its own all live in one file.", ext(gh("/edit/main/sites.yaml"), "Edit sites.yaml"))}
        ${action("Write a product box for a page", "A hand-written box always wins over a generated one. Each page's detail panel has a link with the right file name already filled in.", pick("box-site", gh("/new/main?filename=boxes/"), "New box", "/page-slug.html"))}
        ${action("Give the engine access to a new site", "Add the service account's email as a Full user in Search Console and as a Viewer in Analytics, verify the site in Bing Webmaster Tools, then add the site to sites.yaml. The next run pulls everything.", ext(gh("/edit/main/sites.yaml"), "Edit sites.yaml"))}
        ${action("Add Amazon Associates reports", "Upload the tracking ID summary so earnings can be set beside clicks.", ext(gh("/upload/main/data/associates"), "Upload"))}
        ${action("Logins the engine uses", "Stored as encrypted GitHub secrets, never in the repository. This dashboard cannot see which ones exist.", ext(gh("/settings/secrets/actions"), "Open secrets"))}
        ${action("Past reports", "Every report the engine has written, one folder per run, with the full audit and its fix drafts.", ext(gh("/tree/main/reports"), "Browse reports"))}
      </div>
      <div class="grid cols-2">
        ${card("What the engine fixes on its own", `<ul class="steps">${auto}</ul><p class="small muted" style="margin-top:12px">Set by <code>auto_fix</code> in sites.yaml. Fixes are only applied on sites whose login secret exists.</p>`, "", ext(gh("/edit/main/sites.yaml"), "Change", "btn sm"))}
        ${card("Secrets it looks for", `<ul class="steps">
            <li><b>WP_AUTH_&lt;DOMAIN&gt;</b> one per WordPress site, as <code>username:application password</code>. Without it the site is audited but never edited.</li>
            <li><b>AMAZON_CREATORS_CREDENTIAL_ID</b> &amp; <b>AMAZON_CREATORS_CREDENTIAL_SECRET</b> (optional <code>_VERSION</code>) Amazon Creators API credentials for product boxes and daily availability refreshes.</li>
            <li><b>INDEXNOW_KEY</b> lets the weekly run submit new and changed pages to search engines.</li>
            <li><b>GSC_SERVICE_ACCOUNT_JSON</b> the Google service account key. Pulls Search Console (every page and query, the daily trend and Google's index verdict per page) and Google Analytics.</li>
            <li><b>BING_API_KEY</b> the Bing Webmaster Tools API key. Pulls Bing clicks, impressions, queries and crawl errors.</li>
            <li><b>ACE_LOCKS_URL</b> &amp; <b>ACE_LOCKS_TOKEN</b> optional distributed write-lock store for multi-engine coordination; <b>ACE_VAULT_URL</b> &amp; <b>ACE_VAULT_SA_JSON</b> optional access-controlled backup vault; <b>ALERT_WEBHOOK_URL</b> optional alert webhook.</li>
          </ul>` + (D.vault ? `<p class="small muted" style="margin-top:12px">Backup vault: <b>${num(D.vault.verified)}</b> of ${num(D.vault.files)} private files verified (${(D.vault.bytes / 1e6).toFixed(1)} MB)${D.vault.latest_verified ? ` · latest ${day(D.vault.latest_verified, 1)}` : ""}.</p>` : ""))}
      </div>
      ${part("Data sources", () => card("Data sources", pullStatus() + sourcesTable(), "What each site's numbers are based on"))}
      ${part("Action packs", () => (D.action_packs.length ? card("Action packs", `<p class="muted small" style="margin-bottom:12px">Copy-paste changes for sites the engine cannot edit itself, and search titles and descriptions to paste into the SEO plugin.</p><div class="actions">${D.action_packs.map(a => `<div class="card action"><h3>${esc(siteName(a.domain))}</h3><p>${esc(a.domain)}${a.generated ? ` · ${day(a.generated)}` : ""}</p><div>${packLink(a, "Open the pack")}</div></div>`).join("")}</div>`, "data/actionpacks/") : ""))}
      ${card("Downloads from this report", `<p style="display:flex;flex-wrap:wrap;gap:8px">${[["pages.csv", "All pages"], ["links.csv", "All Amazon links"], ["fix-log.csv", "Changes made"], ["indexnow-log.csv", "Submissions"], ["edits.csv", "Full edit ledger"], ["summary.md", "Full report"]].filter(([f]) => !Array.isArray(D.downloads) || !D.downloads.length || D.downloads.includes(f)).map(([f, l]) => `<a class="btn" href="downloads/${f}" download>${icon("down")}${l}</a>`).join("")}</p>`)}
      ${card("Run it on your own computer", `<div class="stack" style="gap:8px">${cmd("python -m ace run")}${cmd("python -m ace fix")}${cmd("python -m ace fix --apply")}${cmd("python -m ace submit --apply")}${cmd("python -m ace site --site-out dist")}</div>
        <p class="small muted" style="margin-top:12px"><code>fix</code> and <code>submit</code> only show what they would do until <code>--apply</code> is added.</p>`)}
    </div>`;
}
controls.after = () => $$("[data-pick]", view).forEach(a => {
  const sel = $("#" + a.dataset.pick);
  sel.addEventListener("change", () => (a.href = a.dataset.base + sel.value + a.dataset.tail));
});

/* ---------- command palette ---------- */
let palItems = [], palAt = 0;
function palSource(q) {
  const go = (group, label, hint, ic, run) => ({ group, label, hint, ic, run });
  const to = hash => () => (location.hash = hash);
  const out = url => () => window.open(url, "_blank", "noopener");
  const items = [
    ...NAV.map(([k, l]) => go("Go to", l, "", k, to("#/" + k))),
    ...D.sites.map(s => go("Sites", s.name, s.to_fix ? `${num(s.to_fix)} to fix` : s.domain, "site", to("#/site/" + s.domain))),
    ...(D.repository ? [
      go("Actions", "Run the engine", "GitHub", "play", out(gh("/actions/workflows/weekly-audit.yml"))),
      go("Actions", "See past runs", "GitHub", "activity", out(gh("/actions"))),
      go("Actions", "Edit sites and rules (sites.yaml)", "GitHub", "controls", out(gh("/edit/main/sites.yaml"))),
      go("Actions", "Open secrets", "GitHub", "controls", out(gh("/settings/secrets/actions"))),
    ] : []),
    ...(API.state === "on" && API.canAct ? ["run-weekly", "refresh-boxes", "plan-new"].map(a => go("Actions", ACTIONS[a].label, "Asks first", ACTIONS[a].ic, () => askAction(a, ""))) : []),
    go("Actions", "Switch theme", "", "theme", toggleTheme),
    ...Object.keys(D.issues).filter(total).map(c => go("Findings", issue(c).label, plural(total(c), "page"), "findings", to("#/pages?issue=" + c))),
  ];
  const needle = q.trim().toLowerCase();
  if (!needle) return items.filter(i => i.group !== "Findings");
  const words = needle.split(/\s+/), hit = text => words.every(w => text.includes(w));
  const found = items.filter(i => hit((i.label + " " + i.group).toLowerCase()));
  const pagesFound = P.filter(p => hit(p.url.toLowerCase())).sort((a, b) => (b.aclicks || 0) - (a.aclicks || 0) || b.score - a.score).slice(0, 8)
    .map(p => go("Pages", p.path, p.s.name, "pages", () => openPage(p.url)));
  return [...found.slice(0, 12), ...pagesFound];
}
function palDraw() {
  palItems = palSource($("#pal-q").value);
  palAt = Math.min(palAt, Math.max(0, palItems.length - 1));
  let group = "";
  $("#pal-list").innerHTML = palItems.length ? palItems.map((it, i) => {
    const h = it.group !== group ? `<div class="pal-g">${esc(it.group)}</div>` : "";
    group = it.group;
    return `${h}<div class="pal-i" role="option" data-i="${i}" aria-selected="${i === palAt}">${icon(it.ic)}<span>${esc(it.label)}</span>${it.hint ? `<small>${esc(it.hint)}</small>` : ""}</div>`;
  }).join("") : `<div class="pal-empty">Nothing matches. Try part of a URL, a site name or a finding.</div>`;
  $(`[data-i="${palAt}"]`, palette)?.scrollIntoView({ block: "nearest" });
}
function openPalette() {
  if (!D) return;
  lastFocus = drawer.hidden ? document.activeElement : lastFocus;
  palette.hidden = scrim.hidden = false;
  const q = $("#pal-q"); q.value = ""; palAt = 0; palDraw(); q.focus();
  if (missing(WORK).length && !missing(WORK).some(n => FAILED.has(n))) need(WORK).then(() => { soon(); if (!palette.hidden) palDraw(); }, () => {});
}
function closePalette() {
  if (palette.hidden) return;
  palette.hidden = true; scrim.hidden = drawer.hidden;
}
function palRun(i) { const it = palItems[i]; if (!it) return; closePalette(); it.run(); }
$("#pal-q").addEventListener("input", () => { palAt = 0; palDraw(); });
$("#pal-q").addEventListener("keydown", e => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); palAt = (palAt + (e.key === "ArrowDown" ? 1 : -1) + palItems.length) % Math.max(1, palItems.length); palDraw(); }
  if (e.key === "Enter") { e.preventDefault(); palRun(palAt); }
});
$("#pal-list").addEventListener("click", e => { const it = e.target.closest("[data-i]"); if (it) palRun(+it.dataset.i); });
$("#search-open").addEventListener("click", openPalette);
$("#search-key").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K";

/* ---------- global interactions ---------- */
document.addEventListener("keydown", e => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName);
  if ((e.key === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing)) { e.preventDefault(); palette.hidden ? openPalette() : closePalette(); return; }
  if (!confirmEl.hidden) { if (e.key === "Escape") { e.preventDefault(); confirmDone?.(false); } return; }
  if (e.key === "Escape") { if (!palette.hidden) { closePalette(); if (drawer.hidden) lastFocus?.focus?.(); } else closeDrawer(); return; }
  const tab = e.target.closest?.('[role="tab"]');
  if (tab && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) {
    const tabs = $$('[role="tab"]', tab.closest('[role="tablist"]')), i = tabs.indexOf(tab);
    const to = tabs[e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : (i + (/Right|Down/.test(e.key) ? 1 : -1) + tabs.length) % tabs.length];
    e.preventDefault();
    to.focus();  // the redraw keeps focus on this tab (paintTabs)
    if (to.getAttribute("href") !== location.hash) location.hash = to.getAttribute("href");
    return;
  }
  if (e.key === " " && tab) { e.preventDefault(); tab.click(); return; }
  if ((e.key === "Enter" || e.key === " ") && e.target.matches?.("tr.row")) { e.preventDefault(); e.target.click(); }
});
scrim.addEventListener("click", () => { closePalette(); closeDrawer(); });
document.addEventListener("click", e => {
  const t = e.target;
  if (t.closest("[data-close]")) return closeDrawer();
  const cp = t.closest("[data-copy]");
  if (cp) return copy(cp.dataset.copy);
  if (t.closest("[data-retry]")) {
    FAILED.clear();
    if (!drawer.hidden && drawer.dataset.waiting) openPage(drawer.dataset.waiting);
    return render();
  }
  const more = t.closest("[data-more]");
  if (more) return showMore(more);
  const jump = t.closest("[data-jump]");
  if (jump) { const to = document.getElementById(jump.dataset.jump); to?.focus({ preventScroll: true }); return to?.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" }); }
  const act = t.closest("[data-act]");
  if (act) return act.disabled || askAction(act.dataset.act, act.dataset.url || "");
  const done = t.closest("[data-done]");
  if (done) {
    const page = BY.get(done.dataset.done);
    if (!page) return;
    if (API.controlStore) { done.disabled = true; return saveSharedTask(page, done.checked); }
    done.checked ? (DONE[page.url] = { report: D.generated, regression: regressionStamp(page) }) : delete DONE[page.url];
    store.set("ace-queue-done", DONE);
    return render();
  }
  if (t.closest("a,button,input,select,label") && !t.closest("a[data-open]")) return;
  const open = t.closest("[data-open]");
  if (open) { e.preventDefault(); return openPage(open.dataset.open); }
  const row = t.closest("tr[data-href]");
  if (row) location.hash = row.dataset.href;
});

function showTip(el, x, y) {
  tip.innerHTML = el.dataset.tip;
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 12, innerWidth - r.width - 8)) + "px";
  tip.style.top = (y + 16 + r.height > innerHeight ? y - r.height - 10 : y + 16) + "px";
}
document.addEventListener("mousemove", e => {
  if (e.target.closest?.(".chart")) return;  // the chart runs its own tooltip
  const el = e.target.closest?.("[data-tip]");
  el ? showTip(el, e.clientX, e.clientY) : (tip.hidden = true);
});
document.addEventListener("focusin", e => { const el = e.target.closest?.("[data-tip]"); if (el) { const r = el.getBoundingClientRect(); showTip(el, r.left, r.bottom - 8); } });
document.addEventListener("focusout", () => (tip.hidden = true));
document.addEventListener("scroll", () => (tip.hidden = true), { passive: true, capture: true });

function toggleTheme() {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  $('meta[name="theme-color"]')?.setAttribute("content", dark ? "#f6f5fa" : "#0a0a0e");
  try { localStorage.setItem("ace-theme", root.dataset.theme); } catch {}
}
$("#theme").addEventListener("click", toggleTheme);
$("#nav").addEventListener("change", e => {
  if (e.target.id !== "site-select") return;
  location.hash = e.target.value ? "#/site/" + encodeURIComponent(e.target.value) : "#/overview";
});

/* ---------- start ---------- */
fetch("data.json", { cache: "no-cache" })
  .then(r => { if (!r.ok) throw new Error("data.json: HTTP " + r.status); return r.json(); })
  .then(data => {
    prepare(data);
    $("#brand-date").textContent = "Report of " + day(D.generated);
    if (D.repository) $("#run-btn").innerHTML = ext(gh("/actions/workflows/weekly-audit.yml"), "Run the engine", "btn primary");
    addEventListener("hashchange", () => { closeDrawer(); render(); if (apiStale()) loadApi(); });
    loadApi();  // asked first: the first view may start fetching its data parts, and the controls should not wait behind them
    render();
    loadRuns();
  })
  .catch(err => { view.innerHTML = `<div class="card"><div class="bd flush"><h2>The report could not be loaded</h2><p class="muted" style="margin-top:6px">${esc(err.message)}. Rebuild with <code>python -m ace site</code>.</p></div></div>`; });
})();
