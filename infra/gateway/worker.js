// Email-code front door for the dashboard, and its remote control (a Cloudflare Worker, deployed
// by infra/deploy_gateway.py).
//
// Cloudflare Access sits in front of this Worker's address and asks for an email address, then
// emails a one-time code. This Worker checks Access's signed sign-in token itself as well (the same
// check the dashboard uses, functions/_middleware.js, uploaded alongside as _middleware.mjs), and
// only then answers:
//
//   GET  /api/status   the latest GitHub Actions runs and the last cache purge, for the dashboard
//   POST /api/action   start one of the engine's actions: dispatches .github/workflows/control.yml
//   anything else      fetched from the dashboard (GET and HEAD only), signed in with the dashboard
//                      password kept as a Worker secret
//
// Every 10 minutes (cron trigger) it also purges, from Cloudflare's cache, the pages the engine
// saved that visitors may not see yet (data/purge-queue.json in the repository, see
// ace/purgequeue.py) and checks each live page for the change, and starts the daily refresh or the
// weekly audit when GitHub has not started its scheduled run within an hour (SCHEDULES).
//
// Settings (Worker variables): ACCESS_TEAM_DOMAIN, ACCESS_AUD, ORIGIN (the dashboard's address),
// GITHUB_REPO (owner/name), SITE_DOMAINS (comma list of the sites in sites.yaml), optional
// GITHUB_BRANCH (main); secrets DASHBOARD_PASSWORD, GITHUB_TOKEN (Actions read and write on the
// repository, Contents read), CF_PURGE_TOKEN (Zone > Cache Purge and Zone > Zone Read); the KV
// namespace ACE_KV (rate limits, the purge state; without it both are kept in memory, best effort).
// Missing sign-in settings lock the door rather than open it; a missing GitHub setting only turns
// the buttons off. No secret is ever put into a response.

import { accessIdentity, cacheControl, CSP } from "./_middleware.mjs";

const DROP = ["WWW-Authenticate", "Set-Cookie", "CDN-Cache-Control", "Cloudflare-CDN-Cache-Control", "Surrogate-Control", "Expires"];

// The dashboard's buttons. true: the action needs a page address.
export const ACTIONS = {
  "run-weekly": false, "refresh-boxes": false, "plan-new": false,
  "rebuild-box": true, "remove-box": true, "undo-change": true, "purge-page": true, "resubmit-page": true,
};
export const WORKFLOWS = {
  "weekly-audit.yml": "weekly", "daily-boxes.yml": "daily", "control.yml": "control", "tests.yml": "tests", "dashboard.yml": "dashboard",
};
export const RATE_MAX = 6;                    // actions per person
export const RATE_WINDOW_MS = 10 * 60 * 1000; // per 10 minutes
export const MARKER = "data-ace-box";
// Per cron run: purge up to PURGE_PER_RUN queued pages (one Cloudflare call per zone takes up to
// PURGE_FILES_PER_CALL URLs), and check the first CHECKS_PER_RUN of them as a visitor would, up to
// PURGE_TRIES times each. About 1 + zones*(1+PURGE_TRIES) + CHECKS_PER_RUN*PURGE_TRIES subrequests: inside
// the Worker's limit of 50. The rest of the batch is purged without a check (a weekly run saves ~1,000).
export const PURGE_PER_RUN = 30;
export const PURGE_FILES_PER_CALL = 30;
export const CHECKS_PER_RUN = 8;
export const PURGE_TRIES = 3;
export const PURGE_MAX_AGE_MS = 3 * 24 * 3600 * 1000;  // older saves are past caring about
// Runs in which an entry's purge was refused (or its zone was not found) before it is settled:
// reported stale one last time and not tried again. Refused entries go after untried ones in each batch,
// so a zone that keeps refusing never holds back the other sites' pages. An entry is only given up in a
// run where Cloudflare accepted some other purge: when every purge is refused (an API outage, an expired
// or under-scoped token) nothing is given up, and the queue is purged once Cloudflare accepts again.
export const PURGE_REFUSALS = 12;
export const SUBREQUEST_BUDGET = 42;  // leave headroom for runStarter inside Cloudflare's 50-subrequest limit
export const IDLE_KV_MS = 3600 * 1000;
const FETCH_TIMEOUT_MS = 10000;
const CF_API = "https://api.cloudflare.com/client/v4";
const GH_API = "https://api.github.com";
const memory = { rate: new Map(), kv: new Map(), skip: new Map() };    // used when ACE_KV is not bound

function withTimeout(init = {}, ms = FETCH_TIMEOUT_MS) {
  if (init.signal || typeof AbortSignal === "undefined" || typeof AbortSignal.timeout !== "function") return init;
  return { ...init, signal: AbortSignal.timeout(ms) };
}

async function drain(r) {
  try { await r?.body?.cancel?.(); } catch { /* ignore */ }
}

function text(status, body) {
  return new Response(body, { status, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" } });
}

function json(status, body) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow" },
  });
}

const fail = (status, error) => json(status, { ok: false, error });

// ---------- small KV wrapper (ACE_KV or memory) ----------

async function kvGet(env, key) {
  if (env.ACE_KV) {
    try { return await env.ACE_KV.get(key, "json"); } catch { return null; }
  }
  return memory.kv.has(key) ? JSON.parse(memory.kv.get(key)) : null;
}

async function kvPut(env, key, value, ttlSeconds) {
  const raw = JSON.stringify(value);
  if (env.ACE_KV) {
    try { await env.ACE_KV.put(key, raw, ttlSeconds ? { expirationTtl: Math.max(60, ttlSeconds) } : undefined); return true; } catch { return false; }
  }
  memory.kv.set(key, raw);
  return true;
}

// ---------- GitHub ----------

function github(env, path, init = {}) {
  return fetch(GH_API + path, withTimeout({
    ...init,
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "ace-gateway", ...(init.headers || {}),
    },
  }));
}

function githubProblem(status) {
  if (status === 401 || status === 403) return "GitHub refused the dashboard's access token (the gateway's GITHUB_TOKEN secret): it may have expired or lack Actions access. Nothing was started.";
  if (status === 404) return "GitHub could not find the repository or the control workflow. Nothing was started.";
  if (status === 422) return "GitHub would not start the control workflow (it must be on the main branch). Nothing was started.";
  return "GitHub did not answer as expected. Nothing was started; try again in a minute.";
}

function runOf(run) {
  const file = String(run.path || "").split("/").pop();
  const workflow = WORKFLOWS[file];
  if (!workflow) return null;
  let action = null, target = null;
  const title = String(run.display_title || run.name || "");
  if (workflow === "control") {  // run-name: "Control: <action> <url>"
    const m = title.match(/^Control:\s+(\S+)(?:\s+(\S+))?/);
    if (m && Object.hasOwn(ACTIONS, m[1])) { action = m[1]; target = m[2] || null; }
  }
  // A weekly preview (fixes or submissions off) is not a full run: marked like a run whose work was skipped,
  // so the dashboard never reads it as the last full run (the same rule as coversSlot and schedule_guard).
  const preview = workflow === "weekly" && !coversSlot({ display_title: title });
  return {
    workflow, name: title || workflow, status: run.status, conclusion: run.conclusion ?? null,
    created_at: run.created_at, updated_at: run.updated_at, url: run.html_url, action, target,
    ...(run.id != null ? { id: run.id } : {}), ...(run.event ? { event: run.event } : {}),
    ...(preview ? { preview: true, skipped_work: true } : {}),
  };
}

// The work job of each workflow the schedule guard can skip (tools/schedule_guard.py).
export const WORK_JOBS = { weekly: "audit", daily: "refresh" };
export const SKIP_CHECKS = 4;   // GitHub calls per status request, at most

// A late scheduled run whose slot a catch-up already did skips its work job and still ends "success".
// Such runs are marked skipped_work, so the dashboard never reads one as the last full run.
// Completed runs' job conclusions are immutable, so verdicts are cached to avoid burning GitHub API quota.
export async function markSkipped(env, runs) {
  let calls = 0;
  for (const run of runs) {
    const job = WORK_JOBS[run.workflow];
    if (!job || run.event !== "schedule" || run.status !== "completed" || run.conclusion !== "success" || run.id == null) continue;
    const cacheKey = `${env.GITHUB_REPO || ""}:${run.id}`;
    if (memory.skip.has(cacheKey)) {
      if (memory.skip.get(cacheKey)) run.skipped_work = true;
      continue;
    }
    const kvKey = `skip:${run.id}`;
    if (env.ACE_KV) {
      const cached = await kvGet(env, kvKey);
      if (typeof cached === "boolean") {
        memory.skip.set(cacheKey, cached);
        if (cached) run.skipped_work = true;
        continue;
      }
    }
    if (calls++ >= SKIP_CHECKS) break;
    try {
      const r = await github(env, `/repos/${env.GITHUB_REPO}/actions/runs/${run.id}/jobs?per_page=10`);
      if (!r.ok) { await drain(r); continue; }
      const jobs = (await r.json()).jobs || [];
      const skipped = jobs.some(j => j.name === job && j.conclusion === "skipped");
      if (skipped) run.skipped_work = true;
      memory.skip.set(cacheKey, skipped);
      if (memory.skip.size > 200) memory.skip.delete(memory.skip.keys().next().value);
      if (env.ACE_KV) await kvPut(env, kvKey, skipped, 7 * 86400);
    } catch { /* unknown: leave the run as it is */ }
  }
  return runs;
}

const CORE_WORKFLOWS = [
  ["weekly", "weekly-audit.yml"],
  ["daily", "daily-boxes.yml"],
  ["control", "control.yml"],
];

async function listRuns(env) {
  const r = await github(env, `/repos/${env.GITHUB_REPO}/actions/runs?per_page=20`);
  if (!r.ok) {
    await drain(r);
    throw new Error(r.status === 401 || r.status === 403
      ? "GitHub refused the gateway's access token (its GITHUB_TOKEN secret), so the runs cannot be listed."
      : "GitHub did not answer as expected, so the runs cannot be listed right now.");
  }
  const body = await r.json();
  const rawRuns = body.workflow_runs || [];
  const mapped = rawRuns.map(runOf).filter(Boolean);
  // If bursty PR runs (tests/dashboard) fill all 20 slots, fetch missing operational workflows directly
  // so weekly/daily/control status never disappears from the dashboard.
  if (rawRuns.length >= 20) {
    const have = new Set(mapped.map(x => x.workflow));
    const missing = CORE_WORKFLOWS.filter(([wf]) => !have.has(wf));
    if (missing.length) {
      const seen = new Set(mapped.map(x => x.id ?? x.url));
      const extras = await Promise.all(missing.map(async ([, file]) => {
        try {
          const resp = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/${file}/runs?per_page=5`);
          if (!resp.ok) { await drain(resp); return []; }
          return ((await resp.json()).workflow_runs || []).map(runOf).filter(Boolean);
        } catch { return []; }
      }));
      for (const list of extras) {
        for (const item of list) {
          const k = item.id ?? item.url;
          if (!seen.has(k)) { seen.add(k); mapped.push(item); }
        }
      }
      mapped.sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
    }
  }
  return mapped;
}

// ---------- checks ----------

export function siteDomains(env) {
  return String(env.SITE_DOMAINS || "").split(",").map(d => d.trim().toLowerCase().replace(/^www\./, "")).filter(Boolean);
}

export function checkPageUrl(value, env) {
  if (typeof value !== "string" || !value.startsWith("https://") || value.length > 2000) return "The page address must start with https://.";
  if (/[\s"'<>`\\]/.test(value) || /[\u0000-\u001f]/.test(value)) return "The page address contains characters a page address cannot have.";
  let u;
  try { u = new URL(value); } catch { return "The page address is not a valid web address."; }
  if (u.username || u.password || u.port) return "The page address must be a plain https://<site>/... address.";
  const host = u.hostname.toLowerCase().replace(/^www\./, "");
  if (!siteDomains(env).includes(host)) return `${u.hostname} is not one of the engine's sites.`;
  return "";
}

async function rateLimited(env, user, now) {
  const key = `rate:${user}`;
  const recent = ((env.ACE_KV ? await kvGet(env, key) : memory.rate.get(key)) || []).filter(t => now - t < RATE_WINDOW_MS);
  if (recent.length >= RATE_MAX) return true;
  recent.push(now);
  if (env.ACE_KV) await kvPut(env, key, recent, RATE_WINDOW_MS / 1000);
  else memory.rate.set(key, recent);
  return false;
}

// ---------- /api ----------

async function status(env, identity) {
  const canAct = Boolean(env.GITHUB_TOKEN && env.GITHUB_REPO);
  const out = { ok: true, user: identity.email || "", can_act: canAct && Boolean(identity.email), runs: [], purge: { checked: null, purged: 0, fresh: 0, stale: [] } };
  const purge = await kvGet(env, "purge:last");
  const caught = await kvGet(env, "start:last");
  if (caught) out.catch_up = { workflow: caught.workflow, slot: caught.slot, started: caught.started };
  if (purge) out.purge = { checked: purge.checked ?? null, ...(purge.purged_at ? { purged_at: purge.purged_at } : {}), purged: purge.purged | 0, fresh: purge.fresh | 0, stale: purge.stale || [], ...(purge.unchecked ? { unchecked: purge.unchecked } : {}), ...(purge.pending ? { pending: purge.pending } : {}), ...(purge.error ? { error: purge.error } : {}) };
  if (!canAct) {
    out.runs_error = "The gateway has no GitHub access configured (GITHUB_TOKEN, GITHUB_REPO), so runs cannot be shown or started.";
    return json(200, out);
  }
  try { out.runs = await markSkipped(env, await listRuns(env)); } catch (e) { out.runs_error = e.message || "GitHub did not answer; the runs could not be listed."; }
  return json(200, out);
}

async function action(request, env, identity, now) {
  const origin = new URL(request.url).origin;
  if (!(request.headers.get("Content-Type") || "").toLowerCase().startsWith("application/json") ||
      request.headers.get("X-Ace-Action") !== "1" || request.headers.get("Origin") !== origin) {
    return fail(403, "This request did not come from the dashboard, so it was refused.");
  }
  if (!identity.email) return fail(403, "Your sign-in carries no email address, so actions are not allowed.");
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return fail(403, "The gateway has no GitHub access configured, so the dashboard is read-only.");
  let body;
  try {
    const raw = await request.text();
    if (raw.length > 4096) return fail(400, "The request is too large.");
    body = JSON.parse(raw);
  } catch { return fail(400, "The request was not valid JSON."); }
  if (!body || typeof body !== "object" || Array.isArray(body)) return fail(400, "The request was not a JSON object.");
  const name = body.action;
  if (typeof name !== "string" || !Object.hasOwn(ACTIONS, name)) return fail(400, "That is not one of the dashboard's actions.");
  let url = null;
  if (ACTIONS[name]) {
    const problem = checkPageUrl(body.url, env);
    if (problem) return fail(400, problem);
    url = body.url;
  }
  if (await rateLimited(env, identity.email.toLowerCase(), now)) {
    return fail(429, `Too many actions: at most ${RATE_MAX} every ${RATE_WINDOW_MS / 60000} minutes. Wait a few minutes and try again.`);
  }
  let r;
  try {
    r = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/control.yml/dispatches`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { action: name, url: url || "", requested_by: "dashboard" } }),   // never the email: Actions logs are public
    });
  } catch { return fail(502, "GitHub could not be reached. Nothing was started; try again in a minute."); }
  if (r.status !== 204 && r.status !== 200) { await drain(r); return fail(502, githubProblem(r.status)); }
  await drain(r);
  return json(202, { ok: true, queued: name, url, runs_url: `https://github.com/${env.GITHUB_REPO}/actions/workflows/control.yml` });
}

async function api(request, env, identity, path) {
  if (path === "/api/status") {
    if (request.method !== "GET" && request.method !== "HEAD") return fail(405, "Use GET for the status.");
    return status(env, identity);
  }
  if (path === "/api/action") {
    if (request.method !== "POST") return fail(405, "Actions are started with POST.");
    return action(request, env, identity, Date.now());
  }
  return fail(404, "There is no such dashboard address.");
}

// ---------- scheduled purge ----------

// The site's zone id; null when Cloudflare listed no such zone to the purge token (it lists only the zones
// the token can reach, so this may be a token not scoped to that site), undefined when it could not be
// asked (an error or a refusal, such as 429 or 5xx). Either way the entry is tried again on the next run.
// The answer is kept for the run, so a site's pages cost one lookup however many are queued.
async function zoneFor(env, host, cache, budget) {
  const domain = host.toLowerCase().replace(/^www\./, "");
  if (Object.hasOwn(cache, domain)) return cache[domain];
  const stored = await kvGet(env, `zone:${domain}`);
  if (stored) return (cache[domain] = stored);
  if (budget && budget.left < 2) return "BUDGET";  // defer rather than miscounting as refusal
  if (budget) budget.left--;
  let body;
  try {
    const r = await fetch(`${CF_API}/zones?name=${encodeURIComponent(domain)}`, withTimeout({ headers: { Authorization: `Bearer ${env.CF_PURGE_TOKEN}` } }));
    if (!r.ok) { await drain(r); return (cache[domain] = undefined); }
    body = await r.json();
  } catch { return (cache[domain] = undefined); }
  const id = body && body.result && body.result[0] && body.result[0].id;
  if (!id) return (cache[domain] = null);
  await kvPut(env, `zone:${domain}`, id, 7 * 24 * 3600);
  return (cache[domain] = id);
}

async function purgeFiles(env, zone, urls, budget) {
  if (budget) budget.left--;
  try {
    const r = await fetch(`${CF_API}/zones/${zone}/purge_cache`, withTimeout({
      method: "POST", headers: { Authorization: `Bearer ${env.CF_PURGE_TOKEN}`, "Content-Type": "application/json" },
      body: JSON.stringify({ files: urls }),
    }));
    if (!r.ok) { await drain(r); return false; }
    const body = await r.json().catch(() => null);
    return Boolean(body && body.success === true);
  } catch { return false; }
}

export function shows(html, expect) {
  if (!expect) return true;
  return expect.startsWith("!") ? !html.includes(expect.slice(1)) : html.includes(expect);
}

async function looksFresh(entry, budget) {
  if (budget) budget.left--;
  try {  // as a visitor: no cache-buster, so the copy visitors get is the one checked
    const r = await fetch(entry.url, withTimeout({ headers: { "User-Agent": "Mozilla/5.0 (compatible; ace-cache-check)", Accept: "text/html" }, redirect: "follow" }));
    if (r.status !== 200) { await drain(r); return { ok: false, originCache: "" }; }
    const originCache = r.headers.get("x-seraph-accel-cache") || r.headers.get("x-litespeed-cache") || r.headers.get("x-wp-rocket") || "";
    const ok = shows(await r.text(), entry.expect || "");
    return { ok, originCache: originCache ? String(originCache).slice(0, 60) : "" };
  } catch { return { ok: false, originCache: "" }; }
}

const keyOf = e => `${e.url}|${e.saved}`;

async function readQueue(env) {
  const r = await github(env, `/repos/${env.GITHUB_REPO}/contents/data/purge-queue.json?ref=${encodeURIComponent(env.GITHUB_BRANCH || "main")}`,
    { headers: { Accept: "application/vnd.github.raw+json" } });
  if (r.status === 404) { await drain(r); return []; }
  if (!r.ok) { await drain(r); throw new Error("GitHub did not return the purge queue (check the gateway's GITHUB_TOKEN)."); }
  const body = await r.json();
  const entries = Array.isArray(body) ? body : (body && body.entries) || [];
  return entries.filter(e => e && typeof e.url === "string" && e.url.startsWith("https://") && typeof e.saved === "string");
}

// One cron run: purge the queue's new entries, check them, record the result. Returns the record.
export async function runPurge(env, { now = Date.now(), sleep = ms => new Promise(r => setTimeout(r, ms)), budget = SUBREQUEST_BUDGET } = {}) {
  const checked = new Date(now).toISOString();
  const previous = (await kvGet(env, "purge:last")) || { purged: 0, fresh: 0, stale: [] };
  const record = async (result, { idle = false } = {}) => {
    const prevAt = Date.parse(previous.checked || "");
    const shouldWrite = !idle || result.error !== previous.error || (previous.pending | 0) > 0 || !(prevAt > 0) || (now - prevAt) >= IDLE_KV_MS;
    if (shouldWrite) await kvPut(env, "purge:last", result);
    return result;
  };
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO || !env.CF_PURGE_TOKEN) {
    return record({ ...previous, checked, error: "The gateway's GITHUB_TOKEN or CF_PURGE_TOKEN secret is missing, so nothing was purged." });
  }
  const sub = { left: Math.max(1, budget - 1) };  // 1 subrequest spent on readQueue below
  let queue;
  try { queue = await readQueue(env); } catch (e) { return record({ ...previous, checked, error: e.message }); }
  const done = (await kvGet(env, "purge:done")) || {};
  const refusals = (await kvGet(env, "purge:retry")) || {};   // key -> runs whose purge of it was refused
  const refusalsBefore = JSON.stringify(refusals);
  const tries = e => refusals[keyOf(e)] | 0;
  const allowed = new Set(siteDomains(env));
  const unknown = new Map();   // host -> queued pages on a site missing from SITE_DOMAINS
  const pending = queue.filter(e => {
    if (done[keyOf(e)]) return false;
    const saved = Date.parse(e.saved);
    if (!(saved > now - PURGE_MAX_AGE_MS)) return false;
    let host;
    try { host = new URL(e.url).hostname.toLowerCase().replace(/^www\./, ""); } catch { return false; }
    if (allowed.has(host)) return true;  // an empty SITE_DOMAINS allows nothing (as checkPageUrl)
    unknown.set(host, (unknown.get(host) || 0) + 1);  // never purge or fetch outside the engine's sites,
    return false;                                     // but say so: the site may be new in sites.yaml
  }).sort((a, b) => tries(a) - tries(b) || a.saved.localeCompare(b.saved));  // untried first, then oldest
  const problems = [];
  if (unknown.size) {
    const n = [...unknown.values()].reduce((a, b) => a + b, 0);
    problems.push(`${n} queued page${n === 1 ? " is" : "s are"} on sites the gateway does not know (${[...unknown.keys()].slice(0, 5).join(", ")}), so ${n === 1 ? "it was" : "they were"} not purged: run infra/deploy_gateway.py again so its SITE_DOMAINS lists every site.`);
  }
  const problem = () => problems.length ? problems.join(" ") : undefined;
  // nothing to do: keep the last purge's counts, and when that purge ran (purged_at), so they are not read as this run's
  if (!pending.length) return record({ ...previous, checked, purged_at: previous.purged_at || previous.checked || null, pending: 0, error: problem() }, { idle: true });

  const batch = pending.slice(0, PURGE_PER_RUN);
  const zones = {};
  const byZone = new Map();
  const unasked = [], deferred = new Set(), noZone = new Set();
  for (const e of batch) {
    const zone = e.zone || await zoneFor(env, new URL(e.url).hostname, zones, sub);
    if (zone === "BUDGET") { deferred.add(e); continue; }
    // no zone found, or the lookup failed: counted as a refusal and tried again next run (a zone the
    // purge token cannot see is listed as no zone, so it is never taken to mean there is nothing to purge)
    if (!zone) { unasked.push(e); if (zone === null) noZone.add(new URL(e.url).hostname.toLowerCase().replace(/^www\./, "")); continue; }
    if (!byZone.has(zone)) byZone.set(zone, []);
    byZone.get(zone).push(e);
  }
  if (noZone.size) {
    problems.push(`Cloudflare listed no zone for ${[...noZone].join(", ")} to the purge token (CF_PURGE_TOKEN), so ${noZone.size === 1 ? "that site's" : "those sites'"} pages were not purged: give the token Zone > Cache Purge and Zone > Zone Read on ${noZone.size === 1 ? "that zone" : "those zones"} (the pages of a site not on Cloudflare at all are given up after a few runs, or once 3 days old).`);
  }
  let purged = 0, fresh = 0, unchecked = 0, checks = CHECKS_PER_RUN;
  const stale = unasked.map(e => e.url);
  const cleared = new Set();   // settled: Cloudflare accepted its purge
  const originCached = new Set();
  let zoneIdx = 0;
  for (const [zone, entries] of byZone) {
    const reserve = Math.max(0, byZone.size - ++zoneIdx);  // keep 1 purge call for every remaining zone
    const active = [];
    for (let i = 0; i < entries.length; i += PURGE_FILES_PER_CALL) {
      const chunk = entries.slice(i, i + PURGE_FILES_PER_CALL);
      if (sub.left < 1) { chunk.forEach(e => deferred.add(e)); continue; }
      active.push(...chunk);
      if (await purgeFiles(env, zone, chunk.map(e => e.url), sub)) { purged += chunk.length; chunk.forEach(e => cleared.add(e)); }
    }
    const maxCheck = Math.min(Math.max(0, checks), Math.max(0, sub.left - reserve));
    const toCheck = active.slice(0, maxCheck);
    checks -= toCheck.length;
    for (const e of active.slice(toCheck.length)) if (cleared.has(e)) unchecked++; else stale.push(e.url);  // refused: tried again next run
    let left = toCheck;
    for (let attempt = 1; attempt <= PURGE_TRIES && left.length; attempt++) {
      if (attempt > 1) {
        if (sub.left - reserve < 1 + left.length) break;  // stay inside Cloudflare's 50-subrequest limit
        if (await purgeFiles(env, zone, left.map(e => e.url), sub)) {
          for (const e of left) if (!cleared.has(e)) { cleared.add(e); purged++; }
        }
      }
      await sleep(2000 * 2 ** (attempt - 1));  // 2 s, 4 s, 8 s: give the edge time to drop its copy
      const results = await Promise.all(left.map(e => looksFresh(e, sub)));
      const still = [];
      // A page that looks fresh although no purge of it was accepted proves nothing (with no marker, any
      // copy that loads looks fresh): it stays unsettled, shown as stale, and is tried again next run.
      for (let i = 0; i < left.length; i++) {
        const e = left[i], res = results[i];
        if (!res.ok) {
          if (res.originCache) originCached.add(new URL(e.url).hostname.toLowerCase().replace(/^www\./, ""));
          still.push(e);
        } else if (cleared.has(e)) fresh++;
        else stale.push(e.url);
      }
      left = still;
    }
    stale.push(...left.map(e => e.url));
  }
  if (originCached.size) {
    problems.push(`Origin page cache detected on ${[...originCached].join(", ")} after Cloudflare purge; clear the WordPress page cache plugin if pages stay stale.`);
  }
  for (const e of batch) {
    if (deferred.has(e)) continue;  // deferred for subrequest budget: retry next tick without counting as refusal
    const k = keyOf(e);
    if (cleared.has(e)) { done[k] = checked; delete refusals[k]; continue; }
    refusals[k] = tries(e) + 1;
    // given up (stale in this record, not retried), but only when this run proved Cloudflare purges work
    if (refusals[k] >= PURGE_REFUSALS && purged > 0) { done[k] = checked; delete refusals[k]; }
  }
  const live = new Set(queue.map(keyOf));   // forget what left the queue
  for (const k of Object.keys(done)) if (!live.has(k)) delete done[k];
  for (const k of Object.keys(refusals)) if (!live.has(k)) delete refusals[k];
  if (!(await kvPut(env, "purge:done", done))) {
    problems.push("Could not save purge progress to ACE_KV; entries may be retried on the next tick.");
  }
  if (JSON.stringify(refusals) !== refusalsBefore) await kvPut(env, "purge:retry", refusals);  // spare KV writes
  return record({ checked, purged, fresh, unchecked, stale, pending: (pending.length - batch.length) + deferred.size, ...(problems.length ? { error: problem() } : {}) });
}

// ---------- scheduled catch-up ----------
// GitHub starts scheduled workflows late, sometimes by 10 hours or more (daily refresh 2026-11-29/30),
// which lets Amazon product data get older than a day. Every 10 minutes the gateway checks each
// schedule's latest slot: when no run of that workflow has been created within START_GRACE_MS of it,
// it starts one (workflow_dispatch with catch_up=true), once per slot. The workflow's guard job then
// skips GitHub's own late run of that slot, so the work is done once. A run still queued or running is
// looked at again on later ticks (the wordpress-writes group may cancel it while pending). Once a
// catch-up is dispatched the slot is done for the gateway: if it gets cancelled, GitHub's own late run
// (the guard ignores cancelled runs) or the next slot does the work. START_TRIES bounds failed calls.
export const SCHEDULES = [
  { file: "daily-boxes.yml", cron: "41 3 * * *" },   // must match the workflow's schedule (tested)
  { file: "weekly-audit.yml", cron: "17 5 * * 1" },
];
export const START_GRACE_MS = 60 * 60 * 1000;        // GitHub gets an hour to start it itself
export const START_WINDOW_MS = 12 * 3600 * 1000;     // older slots are left to the next one (and the 8-day weekly watchdog)
export const START_TRIES = 3;

// The latest time at or before `now` that a "M H * * D" or "M H * * *" line fires (UTC), else null.
export function lastSlot(cron, now) {
  const [m, h, , , dow] = String(cron).trim().split(/\s+/);
  if (!/^\d+$/.test(m) || !/^\d+$/.test(h)) return null;
  for (let back = 0; back < 8; back++) {
    const d = new Date(now - back * 86400000);
    const slot = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), +h, +m);
    if (slot <= now && (dow === "*" || (/^\d+$/.test(dow) && new Date(slot).getUTCDay() === +dow % 7))) return slot;
  }
  return null;
}

// A run that does (or is doing) a slot's whole work: any run not cancelled and not a weekly preview
// (a manual run with fixes or submissions off; its run-name says so, as tools/schedule_guard.py reads it).
export function coversSlot(r) {
  return r.conclusion !== "cancelled" && !String(r.display_title || "").includes("(preview)");
}

export async function runStarter(env, { now = Date.now() } = {}) {
  const started = [];
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return started;
  for (const s of SCHEDULES) {
    try {
      const slot = lastSlot(s.cron, now);
      if (slot === null || now - slot < START_GRACE_MS || now - slot > START_WINDOW_MS) continue;
      const iso = new Date(slot).toISOString(), key = `start:${s.file}`;
      const seen = (await kvGet(env, key)) || {};
      const prev = seen.slot === iso ? seen : {}, tries = prev.tries | 0;
      if (prev.done || tries >= START_TRIES) continue;   // ran, or a catch-up was started: done
      const ttl = 8 * 86400;
      const list = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/${s.file}/runs?per_page=10`);
      if (!list.ok) { await drain(list); await kvPut(env, key, { slot: iso, tries: tries + 1 }, ttl); continue; }
      const runs = ((await list.json()).workflow_runs || []).filter(r => Date.parse(r.created_at) >= slot && coversSlot(r));
      if (runs.some(r => r.conclusion)) {
        await kvPut(env, key, { slot: iso, done: "ran" }, ttl);   // GitHub ran it (or a manual full run did)
        continue;
      }
      if (runs.length) continue;   // queued or running: it can still be cancelled, so look again next tick
      // nothing ran the slot, or every run of it was cancelled: start it
      const d = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/${s.file}/dispatches`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { catch_up: "true" } }),
      });
      await drain(d);
      if (d.status === 204) {
        const at = new Date(now).toISOString();
        await kvPut(env, key, { slot: iso, done: "started", at, tries: tries + 1 }, ttl);
        await kvPut(env, "start:last", { workflow: s.file, slot: iso, started: at });
        started.push(s.file);
      } else {
        await kvPut(env, key, { slot: iso, tries: tries + 1 }, ttl);
      }
    } catch { /* GitHub unreachable: the next run tries again (START_TRIES per slot) */ }
  }
  return started;
}

// Basic credentials as UTF-8, the way the dashboard (functions/_middleware.js) decodes them: btoa alone
// takes Latin-1 and throws on any character above U+00FF.
export function basicAuth(user, password) {
  const bytes = new TextEncoder().encode(`${user}:${password}`);
  let raw = "";
  for (const b of bytes) raw += String.fromCharCode(b);
  return "Basic " + btoa(raw);
}

export default {
  async fetch(request, env) {
    if (!env.ACCESS_TEAM_DOMAIN || !env.ACCESS_AUD || !env.ORIGIN || !env.DASHBOARD_PASSWORD) {
      return text(503, "This dashboard is locked: its sign-in is not configured.");
    }
    const url = new URL(request.url);
    const isApi = url.pathname === "/api" || url.pathname.startsWith("/api/");
    let identity = null;
    try { identity = await accessIdentity(request, env); } catch { identity = null; }
    if (!identity) {
      return isApi ? fail(403, "Sign in through the email code page first.") : text(403, "Sign in through the email code page to see the dashboard.");
    }
    if (isApi) {
      try { return await api(request, env, identity, url.pathname); } catch { return fail(502, "Something went wrong on the gateway. Nothing was started."); }
    }
    if (request.method !== "GET" && request.method !== "HEAD") return text(405, "This dashboard is read-only.");

    // Never resolve the path against the dashboard's address: "//evil.example/x" (or "/\\evil.example/x",
    // which the URL parser turns into it) would name another host, and the password would go there.
    const origin = new URL(env.ORIGIN);
    if (url.pathname.startsWith("//") || url.pathname.includes("\\")) return text(400, "This address is not on the dashboard.");
    const target = new URL(origin.href);
    target.pathname = url.pathname;
    target.search = url.search;
    target.hash = "";
    if (target.origin !== origin.origin) return text(400, "This address is not on the dashboard.");
    const upstream = await fetch(target, {
      method: request.method,
      headers: { Authorization: basicAuth("gateway", env.DASHBOARD_PASSWORD), Accept: request.headers.get("Accept") || "*/*" },
      redirect: "manual",
    });
    const out = new Response(upstream.body, upstream);
    for (const h of DROP) out.headers.delete(h);
    out.headers.set("Cache-Control", cacheControl(target.pathname, upstream));  // only content-named assets are kept
    out.headers.set("Content-Security-Policy", CSP);
    out.headers.set("X-Frame-Options", "DENY");
    out.headers.set("X-Content-Type-Options", "nosniff");
    out.headers.set("Referrer-Policy", "no-referrer");
    out.headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()");
    out.headers.set("X-Robots-Tag", "noindex, nofollow");
    const location = out.headers.get("Location");
    if (location) {  // keep redirects on this address, never send the browser to the dashboard's own host
      const next = new URL(location, target);
      if (next.host === origin.host) out.headers.set("Location", next.pathname + next.search + next.hash);
    }
    if (upstream.status === 401) return text(502, "The dashboard refused the gateway's password; update the DASHBOARD_PASSWORD secret.");
    return out;
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(Promise.all([runPurge(env), runStarter(env)]));
  },
};
