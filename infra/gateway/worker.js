// Email-code front door for the dashboard, and its remote control (a Cloudflare Worker, deployed
// by infra/deploy_gateway.py).
//
// Cloudflare Access sits in front of this Worker's address and asks for an email address, then
// emails a one-time code. This Worker checks Access's signed sign-in token itself as well (the same
// check the dashboard uses, functions/_middleware.js, uploaded alongside as _middleware.mjs), and
// only then answers:
//
//   GET  /api/status   the latest GitHub Actions runs and the last cache purge, for the dashboard
//   POST /api/action   start one of the engine's actions: dispatches .github/workflows/control.yml,
//                      once per Idempotency-Key (the client's header, else action + page for IDEM_WINDOW_MS)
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
// namespace ACE_KV (rate limits, idempotency records and recent dispatches, the purge and catch-up
// state; without it all are kept in memory, best effort).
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
// The same action on the same page within IDEM_WINDOW_MS (a double click, a retried request) is one
// dispatch: the repeat gets the first one's answer. A client's own Idempotency-Key is kept a day.
export const IDEM_WINDOW_MS = 2 * 60 * 1000;
// A dispatch GitHub did not answer (a timeout, a dropped connection, a 5xx) may still have started a run.
// Its record is held as "unknown" for RECONCILE_HOLD_MS; a repeat of the request looks for the run on
// GitHub first (reconcile) and dispatches again only when GitHub has had RECONCILE_GRACE_MS to list it
// and has no such run. Never a blind retry.
export const RECONCILE_HOLD_MS = 10 * 60 * 1000;
export const RECONCILE_GRACE_MS = 60 * 1000;
export const IDEM_CLIENT_WINDOW_MS = 24 * 3600 * 1000;
export const DISPATCHES_KEPT = 10;            // recent dispatches shown by /api/status
export const MARKER = "data-ace-box";
// Per cron run: purge up to PURGE_PER_RUN queued pages (one Cloudflare call per zone takes up to
// PURGE_FILES_PER_CALL URLs), and check the first CHECKS_PER_RUN of them as a visitor would, up to
// PURGE_TRIES times each. Every call is counted against SUBREQUEST_BUDGET as it is made: purge calls that
// do not fit are deferred to the next run (never counted as refusals) and checks get what is left, so a
// run stays inside the Worker's limit of 50 however large PURGE_PER_RUN is. The rest of the batch is
// purged without a check. 300 a run (at most 10 purge calls a zone): a daily refresh that rebuilds a few
// hundred boxes clears in one run, a weekly run (~1,000 saves) in about four, well inside Cloudflare's
// 4-hour HTML edge cache. At 30 a run, 2026-12-16's 230 rebuilt pages took ~80 minutes to reach visitors.
export const PURGE_PER_RUN = 300;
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
// Runs in which a page's purge was accepted but its check still saw the old copy after PURGE_TRIES tries:
// only a passing check settles such a page; after PURGE_VERIFY_TRIES failed runs it is dead-lettered
// (settled, counted in the record's dead_letter, and not tried again).
export const PURGE_VERIFY_TRIES = 3;
export const SUBREQUEST_BUDGET = 42;  // leave headroom for runStarter inside Cloudflare's 50-subrequest limit
export const IDLE_KV_MS = 3600 * 1000;
const FETCH_TIMEOUT_MS = 10000;
const CF_API = "https://api.cloudflare.com/client/v4";
const GH_API = "https://api.github.com";
// rate and idem are also this isolate's own view when ACE_KV is bound (see reserveRate and action)
const memory = { rate: new Map(), kv: new Map(), skip: new Map(), idem: new Map() };    // used when ACE_KV is not bound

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

// { ok: true, value } (value null when the key is missing) or { ok: false } when KV could not be read.
// A caller that writes back what it read must tell the two apart: after a failed read, writing back an
// empty default would wipe the stored progress (purge:done, purge:retry, a slot's catch-up state).
async function kvRead(env, key) {
  if (env.ACE_KV) {
    try { return { ok: true, value: (await env.ACE_KV.get(key, "json")) ?? null }; } catch { return { ok: false, value: null }; }
  }
  return { ok: true, value: memory.kv.has(key) ? JSON.parse(memory.kv.get(key)) : null };
}

// Missing or unreadable: null. Only for reads whose result is shown, never written back.
async function kvGet(env, key) {
  return (await kvRead(env, key)).value;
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
  // GitHub may append @main (or another ref) to the workflow path.
  const file = String(run.path || "").split("@", 1)[0].split("/").pop();
  const workflow = WORKFLOWS[file];
  if (!workflow) return null;
  let action = null, target = null, job_id = null;
  const title = String(run.display_title || run.name || "");
  if (workflow === "control") {
    const m = title.match(/^Control:\s+(?:\[job:([0-9a-f-]{36})\]\s+)?(\S+)(?:\s+(\S+))?/);
    if (m && Object.hasOwn(ACTIONS, m[2])) { job_id = m[1] || null; action = m[2]; target = m[3] || null; }
  }
  // A weekly preview (fixes or submissions off) is not a full run: marked like a run whose work was skipped,
  // so the dashboard never reads it as the last full run (the same rule as coversSlot and schedule_guard).
  const preview = workflow === "weekly" && !coversSlot({ display_title: title });
  return {
    workflow, name: title || workflow, status: run.status, conclusion: run.conclusion ?? null,
    created_at: run.created_at, updated_at: run.updated_at, url: run.html_url, action, target,
    ...(run.id != null ? { id: run.id } : {}), ...(run.event ? { event: run.event } : {}),
    ...(job_id ? { job_id } : {}),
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

// Reserve one of the person's RATE_MAX actions before anything is dispatched; false when none is left.
// In this isolate the count and the reservation happen with no await in between, so of a burst of
// concurrent requests at most RATE_MAX get through, whatever KV answers. With ACE_KV the reservations
// other isolates stored are added (each reservation has an id, so this isolate's are not counted twice).
// Residual window: KV has no compare-and-set and is eventually consistent (a write can take up to a
// minute to show elsewhere), so requests reaching different isolates at the same moment can each see
// room and pass; each isolate still stops at RATE_MAX, and identical requests are still one dispatch
// (action's idempotency record).
let reservationSeq = 0;
async function reserveRate(env, user, now) {
  const key = `rate:${user}`;
  const live = list => (list || []).filter(r => now - r.t < RATE_WINDOW_MS);
  const local = live(memory.rate.get(key));
  if (local.length >= RATE_MAX) { memory.rate.set(key, local); return false; }
  const mine = { t: now, id: `${now.toString(36)}.${(++reservationSeq).toString(36)}.${Math.random().toString(36).slice(2, 8)}` };
  memory.rate.set(key, [...local, mine]);
  if (!env.ACE_KV) return true;
  const stored = await kvRead(env, key);
  const ours = live(memory.rate.get(key)), ids = new Set(ours.map(r => r.id));   // after the await: what this isolate holds now
  const theirs = (Array.isArray(stored.value) ? stored.value : [])
    .map((r, i) => typeof r === "number" ? { t: r, id: `kv${i}.${r}` } : r)    // the old format: bare times
    .filter(r => r && typeof r.t === "number" && now - r.t < RATE_WINDOW_MS && !ids.has(r.id));
  if (theirs.length + ours.length > RATE_MAX) {   // over once the other isolates' reservations count: give it back
    memory.rate.set(key, ours.filter(r => r.id !== mine.id));
    return false;
  }
  await kvPut(env, key, [...theirs, ...ours], RATE_WINDOW_MS / 1000);
  return true;
}

async function sha256Hex(value) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
}

// The page as one key: host without www., path without a trailing slash, query kept.
export function normalTarget(url) {
  if (!url) return "";
  const u = new URL(url);
  return `${u.hostname.toLowerCase().replace(/^www\./, "")}${u.pathname.replace(/\/+$/, "") || "/"}${u.search}`;
}

const IDEM_KEY_RE = /^[A-Za-z0-9._:-]{8,128}$/;

// ---------- /api ----------

async function status(env, identity) {
  const canAct = Boolean(env.GITHUB_TOKEN && env.GITHUB_REPO);
  const durable = Boolean(env.ACE_CONTROL);
  const out = { ok: true, user: identity.email || "", can_act: canAct && Boolean(identity.email) && (durable || legacyControl(env)), control_store: durable, runs: [], purge: { checked: null, purged: 0, fresh: 0, stale: [] } };
  const purge = await kvGet(env, "purge:last");
  const caught = await kvGet(env, "start:last");
  if (caught) out.catch_up = { workflow: caught.workflow, slot: caught.slot, started: caught.started };
  // catch-ups the gateway gave up on (runStarter's dead letter), with the reason
  const gaveUp = [];
  for (const s of SCHEDULES) {
    const st = await kvGet(env, `start:${s.file}`);
    if (st && st.gave_up) gaveUp.push({ workflow: s.file, slot: st.slot, reason: st.gave_up, at: st.at || null, tries: st.tries | 0 });
  }
  if (gaveUp.length) out.catch_up_failed = gaveUp;
  const recent = await kvGet(env, "dispatch:recent");
  if (Array.isArray(recent) && recent.length) out.dispatches = recent;
  if (purge) out.purge = { checked: purge.checked ?? null, ...(purge.purged_at ? { purged_at: purge.purged_at } : {}), purged: purge.purged | 0, fresh: purge.fresh | 0, stale: purge.stale || [], ...(purge.unchecked ? { unchecked: purge.unchecked } : {}), ...(purge.pending ? { pending: purge.pending } : {}), ...(purge.expired ? { expired: purge.expired } : {}), ...(purge.dead_letter ? { dead_letter: purge.dead_letter, dead: purge.dead || [] } : {}), ...(purge.error ? { error: purge.error } : {}) };
  if (!canAct) {
    out.runs_error = "The gateway has no GitHub access configured (GITHUB_TOKEN, GITHUB_REPO), so runs cannot be shown or started.";
    return json(200, out);
  }
  try { out.runs = await markSkipped(env, await listRuns(env)); } catch (e) { out.runs_error = e.message || "GitHub did not answer; the runs could not be listed."; }
  if (durable) {
    try {
      const ledger = await controlCall(env, "/snapshot", { runs: out.runs });
      if (!ledger.ok) throw new Error("ledger");
      out.dispatches = ledger.jobs;
    } catch { out.can_act = false; out.control_error = "The durable execution ledger is unavailable; actions are held."; }
  } else if (!legacyControl(env)) out.control_error = "The durable execution ledger is not configured; actions are held.";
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
  const clientKey = request.headers.get("Idempotency-Key");
  if (clientKey !== null && !IDEM_KEY_RE.test(clientKey)) return fail(400, "The Idempotency-Key header must be 8 to 128 letters, digits, dots, dashes, underscores or colons.");
  const user = identity.email.toLowerCase(), target = normalTarget(url);
  // A client's key is the person's own (scoped to them); without one, the same action on the same page
  // is the same request for IDEM_WINDOW_MS, whoever asks.
  const key = clientKey ? "c-" + (await sha256Hex(`${user}\n${clientKey}`)).slice(0, 40) : "a-" + (await sha256Hex(`${name}\n${target}`)).slice(0, 40);
  const windowMs = clientKey ? IDEM_CLIENT_WINDOW_MS : IDEM_WINDOW_MS;
  if (env.ACE_CONTROL) {
    const userHash = await sha256Hex(user);
    const actionKey = await sha256Hex(name + "\n" + target);
    try {
      return await controlStub(env).fetch(new Request("https://ace-control.internal/dispatch", {
        method: "POST", body: JSON.stringify({ userHash, actionKey, name, url, target, key, windowMs, now }),
      }));
    } catch { return json(503, { ok: false, state: "unknown", error: "The execution ledger could not confirm the request. Retry only through the same action so its record can be reconciled." }); }
  }
  if (!legacyControl(env)) return fail(503, "The durable execution ledger is not configured. Nothing was started.");
  // In this isolate: check and claim with no await in between, so concurrent duplicates wait for the
  // first one and get its answer instead of dispatching again.
  for (const [k, v] of memory.idem) if (v.until <= now) memory.idem.delete(k);
  const held = memory.idem.get(key);
  if (held) {
    if (held.action !== name || held.target !== target) return fail(422, "This Idempotency-Key was already used for another action or page.");
    const res = await held.done;
    return json(res.status, res.record ? accepted(env, res.record, true) : res.body);
  }
  if (memory.idem.size > 500) memory.idem.delete(memory.idem.keys().next().value);
  const claim = { action: name, target, until: now + windowMs };
  memory.idem.set(key, claim);
  claim.done = dispatchOnce(env, user, name, url, target, key, windowMs, now).catch(() => ({ status: 502, body: { ok: false, error: "Something went wrong on the gateway. Nothing was started." } }));
  const res = await claim.done;
  if (!res.record && memory.idem.get(key) === claim) memory.idem.delete(key);   // nothing dispatched: a retry may dispatch
  return json(res.status, res.record ? accepted(env, res.record, res.duplicate) : res.body);
}

// The answer to a dispatched action (and to its duplicates, with duplicate: true). "dispatched" means
// GitHub accepted the workflow_dispatch; it is not a promise that the run starts or succeeds (a run can
// still wait, be cancelled or fail): runs_url and /api/status show what became of it.
// Legacy behavior remains only for the existing offline regression harness, never enabled by deploy_gateway.py.
function legacyControl(env) { return env.ACE_CONTROL_LEGACY_FOR_TESTS === "1"; }
function accepted(env, record, duplicate) {
  return { ok: true, dispatched: record.action, url: record.target, duplicate: Boolean(duplicate), dispatch: record,
           runs_url: `https://github.com/${env.GITHUB_REPO}/actions/workflows/control.yml` };
}

// One dispatch per idempotency key: the KV record is written BEFORE the dispatch, so another isolate
// that reads it answers with it instead of dispatching. KV is eventually consistent, so two isolates
// reading at the same moment can both miss it (the residual cross-isolate window: at worst two runs of
// the same control request, which their per-URL WordPress locks keep from clobbering each other).
// The control run a dispatch started, found by its run-name ("Control: <action> <url>") among the
// workflow_dispatch runs created since the dispatch (30 s of clock skew allowed). null: no such run;
// undefined: GitHub could not be asked.
async function findControlRun(env, record) {
  let r;
  try {
    r = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/control.yml/runs?event=workflow_dispatch&per_page=30`);
  } catch { return undefined; }
  if (r.status !== 200) { await drain(r); return undefined; }
  let runs;
  try { runs = (await r.json()).workflow_runs; } catch { return undefined; }
  if (!Array.isArray(runs)) return undefined;
  const title = `Control: ${record.action} ${record.target || ""}`.trim(), since = Date.parse(record.at) - 30000;
  return runs.find(run => String(run.display_title || "").trim() === title && Date.parse(run.created_at) >= since) || null;
}

// A repeat of a dispatch whose outcome GitHub never confirmed: the run if GitHub lists it, a wait while
// GitHub may still be creating it, or null (no run after the grace period: safe to dispatch again).
async function reconcile(env, seen, idemKey, now) {
  const run = await findControlRun(env, seen);
  if (run) {
    const done = { ...seen, state: "dispatched", reconciled: true, run_url: String(run.html_url || "") };
    await kvPut(env, idemKey, done, RECONCILE_HOLD_MS / 1000);
    return { status: 202, record: done, duplicate: true };
  }
  if (run === undefined) {
    return { status: 503, body: { ok: false, state: "unknown", error: "GitHub did not confirm whether the earlier request started, and its runs could not be checked now. Nothing was started again; try again in a minute." } };
  }
  if (now - Date.parse(seen.at) < RECONCILE_GRACE_MS) {
    return { status: 409, body: { ok: false, state: "unknown", error: "GitHub has not listed the earlier request's run yet. Nothing was started again; try again in a minute." } };
  }
  return null;
}

async function dispatchOnce(env, user, name, url, target, key, windowMs, now) {
  const idemKey = `idem:${key}`, ttl = windowMs / 1000;
  const seen = (await kvRead(env, idemKey)).value;   // unreadable: decided by this isolate alone
  if (seen && (seen.action !== name || normalTarget(seen.target) !== target) && seen.state !== "failed"
      && now - Date.parse(seen.at) < Math.max(windowMs, seen.state === "unknown" ? RECONCILE_HOLD_MS : 0)) {
    return { status: 422, body: { ok: false, error: "This Idempotency-Key was already used for another action or page." } };
  }
  if (seen && seen.state === "unknown" && now - Date.parse(seen.at) < RECONCILE_HOLD_MS) {
    const settled = await reconcile(env, seen, idemKey, now);
    if (settled) return settled;   // otherwise GitHub has no such run: dispatch below
  } else if (seen && seen.state !== "failed" && seen.state !== "unknown" && now - Date.parse(seen.at) < windowMs) {
    return { status: 202, record: seen, duplicate: true };
  }
  if (!(await reserveRate(env, user, now))) {
    return { status: 429, body: { ok: false, error: `Too many actions: at most ${RATE_MAX} every ${RATE_WINDOW_MS / 60000} minutes. Wait a few minutes and try again.` } };
  }
  const record = { action: name, target: url, key, at: new Date(now).toISOString(), state: "dispatching" };
  await kvPut(env, idemKey, record, ttl);
  const refused = async error => { await kvPut(env, idemKey, { ...record, state: "failed" }, 60); return { status: 502, body: { ok: false, error } }; };
  // GitHub may have started the run without the answer reaching us: hold the record, never say "nothing started"
  const unknown = async () => {
    await kvPut(env, idemKey, { ...record, state: "unknown" }, RECONCILE_HOLD_MS / 1000);
    return { status: 502, body: { ok: false, state: "unknown", error: "GitHub did not confirm whether the action started. Do not start it another way: pressing the same button again checks GitHub's runs first and starts it only if no run exists." } };
  };
  let r;
  try {
    r = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/control.yml/dispatches`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { action: name, url: url || "", requested_by: "dashboard" } }),   // never the email: Actions logs are public
    });
  } catch { return unknown(); }   // a timeout or a dropped connection: the request may have reached GitHub
  if (r.status >= 500 || r.status === 408) { await drain(r); return unknown(); }
  if (r.status !== 204 && r.status !== 200) { await drain(r); return refused(githubProblem(r.status)); }
  await drain(r);
  const done = { ...record, state: "dispatched" };
  await kvPut(env, idemKey, done, ttl);
  // for /api/status (display only: two dispatches at the same moment may keep only one of the two here)
  const recent = (await kvRead(env, "dispatch:recent")).value;
  await kvPut(env, "dispatch:recent", [done, ...(Array.isArray(recent) ? recent : [])].slice(0, DISPATCHES_KEPT), 7 * 86400);
  return { status: 202, record: done, duplicate: false };
}

// ---------- authoritative execution and task ledger ----------
// One strongly consistent object per repository. Transactions reserve both the client idempotency
// key and the normalized action BEFORE any network I/O. A crash/timeout leaves an unresolved
// reservation; it is reconciled by its unique job ID, never by assuming an absent run means failure.
// Do not use a KV or memory fallback in production. Existing WordPress page locks remain mandatory.
function controlStub(env) {
  return env.ACE_CONTROL.get(env.ACE_CONTROL.idFromName("control-v1:" + env.GITHUB_REPO));
}
async function controlCall(env, path, body) {
  const r = await controlStub(env).fetch(new Request("https://ace-control.internal" + path, { method: "POST", body: JSON.stringify(body) }));
  if (!r.ok) throw new Error("execution ledger unavailable");
  return r.json();
}
const CONTROL_JOB_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const REPORT_RE = /^\d{4}-\d{2}-\d{2}$/;
const openJob = j => j && !["failed", "released"].includes(j.state) && j.run_status !== "completed";
const unknownJob = j => j.state === "dispatching" || j.state === "unknown";
const pendingJob = j => json(409, { ok: false, state: "unknown", job_id: j.job_id,
  error: "Execution is unconfirmed (job " + j.job_id + "). No second run was started. Check the original job before releasing it." });
const jobView = j => {
  const { actionKey, owner, until, ...publicFields } = j;
  return publicFields;
};
const exactRun = (j, r) => Boolean(r && (
  (j.run_id != null && String(j.run_id) === String(r.id)) ||
  r.job_id === j.job_id
));
export class AceControl {
  constructor(ctx, env) { this.storage = ctx.storage; this.env = env; }
  // All callbacks contain storage operations only, never HTTP requests.
  tx(fn) { return this.storage.transaction(tx => fn(tx || this.storage)); }
  async reserve(input) {
    const { userHash, actionKey, name, url, target, key, windowMs, now } = input;
    const jobId = crypto.randomUUID();
    return this.tx(async db => {
      const old = await db.get("key:" + key);
      const oldJob = old && await db.get("job:" + old.id);
      if (oldJob && (old.until > now || openJob(oldJob)) && oldJob.state !== "failed" && oldJob.state !== "released") {
        if (oldJob.action !== name || normalTarget(oldJob.target) !== target) return { error: "This Idempotency-Key was already used for another action or page.", code: 422 };
        return { job: oldJob, duplicate: true };
      }
      const activeId = await db.get("active:" + actionKey);
      const active = activeId && await db.get("job:" + activeId);
      if (openJob(active)) {
        await db.put("key:" + key, { id: active.job_id, until: now + windowMs });
        return { job: active, duplicate: true };
      }
      const rateKey = "rate:" + userHash;
      const rate = ((await db.get(rateKey)) || []).filter(t => t > now - RATE_WINDOW_MS);
      if (rate.length >= RATE_MAX) return { error: "Too many actions: at most " + RATE_MAX + " every " + RATE_WINDOW_MS / 60000 + " minutes.", code: 429 };
      const job = { job_id: jobId, action: name, target: url, key, actionKey, owner: userHash, at: new Date(now).toISOString(),
        until: now + windowMs, state: "dispatching", run_status: null };
      const recent = (await db.get("recent")) || [];
      await db.put(rateKey, [...rate, now]);
      await db.put("job:" + jobId, job);
      await db.put("key:" + key, { id: jobId, until: now + windowMs });
      await db.put("active:" + actionKey, jobId);
      await db.put("recent", [jobId, ...recent].slice(0, 40));
      return { job, duplicate: false };
    });
  }
  async patch(id, patch) {
    return this.tx(async db => {
      const job = await db.get("job:" + id);
      if (!job) throw new Error("job missing");
      // A late HTTP error must not undo the evidence of a matching run seen by another request.
      if (job.state === "released" || (job.state === "dispatched" && ["unknown", "failed"].includes(patch.state)) ||
          (job.run_status === "completed" && patch.run_status !== "completed")) return job;
      const next = { ...job, ...patch };
      await db.put("job:" + id, next);
      return next;
    });
  }
  async recordRun(job, r) {
    if (!exactRun(job, r)) return job;
    return this.patch(job.job_id, { state: "dispatched", run_id: r.id ?? job.run_id,
      run_url: r.url || job.run_url, run_status: r.status || job.run_status,
      conclusion: r.conclusion ?? job.conclusion ?? null });
  }
  async reconcile(job) {
    if (!openJob(job)) return job;
    let r;
    try {
      if (job.run_id != null) {
        r = await github(this.env, "/repos/" + this.env.GITHUB_REPO + "/actions/runs/" + encodeURIComponent(String(job.run_id)));
        if (!r.ok) { await drain(r); return job; }
        const mapped = runOf(await r.json());
        return mapped ? this.recordRun(job, mapped) : job;
      }
      const branch = encodeURIComponent(this.env.GITHUB_BRANCH || "main");
      r = await github(this.env, "/repos/" + this.env.GITHUB_REPO + "/actions/workflows/control.yml/runs?event=workflow_dispatch&branch=" + branch + "&per_page=100");
      if (!r.ok) { await drain(r); return job; }
      const runs = (await r.json()).workflow_runs;
      if (!Array.isArray(runs)) return job;
      const match = runs.map(x => runOf({ ...x, path: ".github/workflows/control.yml" })).find(x => exactRun(job, x));
      return match ? this.recordRun(job, match) : job;
    } catch { return job; }
  }
  async dispatch(input) {
    const reserved = await this.reserve(input);
    if (reserved.error) return fail(reserved.code, reserved.error);
    let { job } = reserved;
    if (reserved.duplicate) {
      job = await this.reconcile(job);
      if (unknownJob(job)) return pendingJob(job);
      return json(202, accepted(this.env, jobView(job), true));
    }
    const uncertain = async () => {
      job = await this.patch(job.job_id, { state: "unknown" });
      return unknownJob(job) ? pendingJob(job) : json(202, accepted(this.env, jobView(job), true));
    };
    let r;
    try {
      // The version returning a run ID is used only here; the older version remains for other endpoints.
      r = await github(this.env, "/repos/" + this.env.GITHUB_REPO + "/actions/workflows/control.yml/dispatches", {
        method: "POST", headers: { "Content-Type": "application/json", "X-GitHub-Api-Version": "2026-03-10" },
        body: JSON.stringify({ ref: this.env.GITHUB_BRANCH || "main",
          inputs: { action: job.action, url: job.target || "", requested_by: "dashboard", request_id: job.job_id } }),
      });
    } catch { return uncertain(); }
    if (r.status >= 500 || r.status === 408 || ![200, 204, 400, 401, 403, 404, 422, 429].includes(r.status)) {
      await drain(r); return uncertain();
    }
    if (r.status !== 200 && r.status !== 204) {
      await drain(r);
      job = await this.patch(job.job_id, { state: "failed" });
      return job.state === "dispatched" ? json(202, accepted(this.env, jobView(job), true)) : fail(502, githubProblem(r.status));
    }
    let body = {};
    if (r.status === 200) { try { body = await r.json(); } catch { return uncertain(); } }
    else await drain(r);
    const patch = { state: "dispatched" };
    if (Number.isSafeInteger(body?.workflow_run_id) && body.workflow_run_id > 0) {
      patch.run_id = body.workflow_run_id;
      patch.run_url = "https://github.com/" + this.env.GITHUB_REPO + "/actions/runs/" + body.workflow_run_id;
    }
    job = await this.patch(job.job_id, patch);
    return json(202, accepted(this.env, jobView(job), false));
  }
  async snapshot(runs) {
    const ids = (await this.storage.get("recent")) || [];
    const jobs = [];
    for (const id of ids) {
      let j = await this.storage.get("job:" + id);
      if (!j) continue;
      const match = runs.find(r => exactRun(j, r));
      if (match && openJob(j)) j = await this.recordRun(j, match);
      jobs.push(jobView(j));
    }
    return json(200, { ok: true, jobs });
  }
  async tasks(report) {
    const prefix = "task:" + report + ":";
    const tasks = {};
    let startAfter;
    do {
      const page = await this.storage.list({ prefix, limit: 500, ...(startAfter ? { startAfter } : {}) });
      for (const [k, v] of page) { tasks[v.url] = { report, regression: v.regression }; startAfter = k; }
      if (page.size < 500) break;
    } while (startAfter);
    return json(200, { ok: true, tasks });
  }
  async task(input) {
    const { report, url, checked, regression } = input;
    const key = "task:" + report + ":" + await sha256Hex(url);
    await this.tx(async db => {
      if (checked) await db.put(key, { url, regression });
      else await db.delete(key);
    });
    return json(200, { ok: true });
  }
  async fetch(request) {
    const path = new URL(request.url).pathname;
    try {
      const input = await request.json();
      if (path === "/dispatch") return await this.dispatch(input);
      if (path === "/snapshot") return await this.snapshot(Array.isArray(input.runs) ? input.runs : []);
      if (path === "/tasks" && REPORT_RE.test(input.report)) return await this.tasks(input.report);
      if (path === "/task" && REPORT_RE.test(input.report)) return await this.task(input);
      return fail(404, "Unknown ledger operation.");
    } catch { return json(503, { ok: false, state: "unknown", error: "The durable ledger could not confirm the operation." }); }
  }
}
async function taskApi(request, env, identity) {
  if (!identity.email || !env.ACE_CONTROL) return fail(503, "The shared task ledger is not available.");
  if (request.method === "GET") {
    const report = new URL(request.url).searchParams.get("report") || "";
    if (!REPORT_RE.test(report)) return fail(400, "A report date is required.");
    try { return json(200, await controlCall(env, "/tasks", { report })); }
    catch { return fail(503, "Shared tasks could not be read."); }
  }
  if (request.method !== "POST") return fail(405, "Use GET or POST.");
  if (request.headers.get("Origin") !== new URL(request.url).origin || request.headers.get("X-Ace-Action") !== "1" ||
      !(request.headers.get("Content-Type") || "").toLowerCase().startsWith("application/json")) return fail(403, "The task request did not come from the dashboard.");
  let body;
  try { const raw = await request.text(); if (raw.length > 4096) return fail(400, "Task request is too large."); body = JSON.parse(raw); }
  catch { return fail(400, "Invalid task request."); }
  if (!body || !REPORT_RE.test(body.report || "") || typeof body.checked !== "boolean" ||
      typeof body.regression !== "string" || body.regression.length > 128 || checkPageUrl(body.url, env)) return fail(400, "Invalid task details.");
  try { return json(200, await controlCall(env, "/task", { report: body.report, url: body.url, checked: body.checked, regression: body.regression })); }
  catch { return fail(503, "Task completion was not confirmed. Refresh the shared task log."); }
}

async function api(request, env, identity, path) {
  if (path === "/api/tasks") return taskApi(request, env, identity);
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
  const last = await kvRead(env, "purge:last");
  const previous = last.value || { purged: 0, fresh: 0, stale: [] };
  const record = async (result, { idle = false } = {}) => {
    const prevAt = Date.parse(previous.checked || "");
    const shouldWrite = !idle || result.error !== previous.error || (previous.pending | 0) > 0 || !(prevAt > 0) || (now - prevAt) >= IDLE_KV_MS;
    if (shouldWrite && last.ok) await kvPut(env, "purge:last", result);   // never over a record that could not be read
    return result;
  };
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO || !env.CF_PURGE_TOKEN) {
    return record({ ...previous, checked, error: "The gateway's GITHUB_TOKEN or CF_PURGE_TOKEN secret is missing, so nothing was purged." });
  }
  const sub = { left: Math.max(1, budget - 1) };  // 1 subrequest spent on readQueue below
  let queue;
  try { queue = await readQueue(env); } catch (e) { return record({ ...previous, checked, error: e.message }); }
  // The progress: a failed read is not an empty map. Writing an empty default back would forget every
  // settled entry (all purged again) and every refusal count, so nothing is purged or written this run.
  const reads = await Promise.all(["purge:done", "purge:retry", "purge:verify"].map(k => kvRead(env, k)));
  if (reads.some(x => !x.ok)) {
    return record({ ...previous, checked, error: "Could not read the purge progress from ACE_KV, so nothing was purged and the stored progress was left as it was; the next run tries again." });
  }
  const done = reads[0].value || {};       // key -> when it was settled (or { at, dead }: dead-lettered)
  const refusals = reads[1].value || {};   // key -> runs whose purge of it was refused
  const verifyFails = reads[2].value || {};   // key -> runs whose purge was accepted but whose check still saw the old copy
  const refusalsBefore = JSON.stringify(refusals), verifyBefore = JSON.stringify(verifyFails);
  const tries = e => (refusals[keyOf(e)] | 0) + (verifyFails[keyOf(e)] | 0);
  const allowed = new Set(siteDomains(env));
  const unknown = new Map();   // host -> queued pages on a site missing from SITE_DOMAINS
  let expired = 0;             // queued, never settled, and now past PURGE_MAX_AGE_MS: never purged
  const pending = queue.filter(e => {
    if (done[keyOf(e)]) return false;
    const saved = Date.parse(e.saved);
    if (!(saved > now - PURGE_MAX_AGE_MS)) { expired++; return false; }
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
  // The record counts what was left out (expired: queued pages past PURGE_MAX_AGE_MS that were never
  // purged) and the dead letter (queued pages given up after PURGE_REFUSALS refusals or PURGE_VERIFY_TRIES
  // failed checks, with up to 20 of their addresses).
  const deadOf = () => queue.filter(e => done[keyOf(e)] && done[keyOf(e)].dead).map(e => e.url);
  const counts = (out, dead = deadOf()) => {
    delete out.expired; delete out.dead_letter; delete out.dead;
    if (expired) out.expired = expired;
    if (dead.length) { out.dead_letter = dead.length; out.dead = dead.slice(0, 20); }
    return out;
  };
  // nothing to do: keep the last purge's counts, and when that purge ran (purged_at), so they are not read as this run's
  if (!pending.length) return record(counts({ ...previous, checked, purged_at: previous.purged_at || previous.checked || null, pending: 0, error: problem() }), { idle: true });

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
  const cleared = new Set();   // Cloudflare accepted its purge
  const verified = new Set();  // and its check as a visitor showed the change: settled
  const uncheckedSet = new Set();   // accepted, not checked (CHECKS_PER_RUN): settled, unless an earlier check of it failed
  const failedCheck = new Set();    // accepted, but every one of PURGE_TRIES checks still saw the old copy
  const originCached = new Set();
  let zoneIdx = 0;
  for (const [zone, entries] of byZone) {
    const reserve = Math.max(0, byZone.size - ++zoneIdx);  // keep 1 purge call for every remaining zone
    const active = [];
    // a page whose earlier check failed is settled only by a passing check: check it first
    entries.sort((a, b) => (verifyFails[keyOf(b)] ? 1 : 0) - (verifyFails[keyOf(a)] ? 1 : 0));
    for (let i = 0; i < entries.length; i += PURGE_FILES_PER_CALL) {
      const chunk = entries.slice(i, i + PURGE_FILES_PER_CALL);
      if (sub.left < 1) { chunk.forEach(e => deferred.add(e)); continue; }
      active.push(...chunk);
      if (await purgeFiles(env, zone, chunk.map(e => e.url), sub)) { purged += chunk.length; chunk.forEach(e => cleared.add(e)); }
    }
    const maxCheck = Math.min(Math.max(0, checks), Math.max(0, sub.left - reserve));
    const toCheck = active.slice(0, maxCheck);
    checks -= toCheck.length;
    for (const e of active.slice(toCheck.length)) if (cleared.has(e)) { unchecked++; uncheckedSet.add(e); } else stale.push(e.url);  // refused: tried again next run
    let left = toCheck, allTries = true;
    for (let attempt = 1; attempt <= PURGE_TRIES && left.length; attempt++) {
      if (attempt > 1) {
        if (sub.left - reserve < 1 + left.length) { allTries = false; break; }  // stay inside Cloudflare's 50-subrequest limit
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
        } else if (cleared.has(e)) { fresh++; verified.add(e); }
        else stale.push(e.url);
      }
      left = still;
    }
    for (const e of left) {
      stale.push(e.url);
      if (cleared.has(e) && allTries) failedCheck.add(e);   // cut short by the budget: not counted, tried again next run
    }
  }
  if (originCached.size) {
    problems.push(`Origin page cache detected on ${[...originCached].join(", ")} after Cloudflare purge; clear the WordPress page cache plugin if pages stay stale.`);
  }
  for (const e of batch) {
    if (deferred.has(e)) continue;  // deferred for subrequest budget: retry next tick without counting as refusal
    const k = keyOf(e);
    if (verified.has(e) || (uncheckedSet.has(e) && !verifyFails[k])) { done[k] = checked; delete refusals[k]; delete verifyFails[k]; continue; }
    if (failedCheck.has(e)) {   // purged, yet visitors still get the old copy: not settled, tried again next run
      delete refusals[k];
      verifyFails[k] = (verifyFails[k] | 0) + 1;
      if (verifyFails[k] >= PURGE_VERIFY_TRIES) {   // dead letter: counted in the record, not tried again
        done[k] = { at: checked, dead: `still showed the old copy after ${verifyFails[k]} purged and checked runs` };
        delete verifyFails[k];
      }
      continue;
    }
    if (cleared.has(e)) continue;   // accepted but not proven fresh (an earlier check failed, or the checks were cut short): next run
    refusals[k] = (refusals[k] | 0) + 1;
    // given up (stale in this record, not retried), but only when this run proved Cloudflare purges work
    if (refusals[k] >= PURGE_REFUSALS && purged > 0) { done[k] = { at: checked, dead: `purge refused in ${refusals[k]} runs` }; delete refusals[k]; }
  }
  const live = new Set(queue.map(keyOf));   // forget what left the queue
  for (const k of Object.keys(done)) if (!live.has(k)) delete done[k];
  for (const k of Object.keys(refusals)) if (!live.has(k)) delete refusals[k];
  for (const k of Object.keys(verifyFails)) if (!live.has(k)) delete verifyFails[k];
  if (!(await kvPut(env, "purge:done", done))) {
    problems.push("Could not save purge progress to ACE_KV; entries may be retried on the next tick.");
  }
  if (JSON.stringify(refusals) !== refusalsBefore) await kvPut(env, "purge:retry", refusals);  // spare KV writes
  if (JSON.stringify(verifyFails) !== verifyBefore) await kvPut(env, "purge:verify", verifyFails);
  return record(counts({ checked, purged, fresh, unchecked, stale, pending: (pending.length - batch.length) + deferred.size, ...(problems.length ? { error: problem() } : {}) }));
}

// ---------- scheduled catch-up ----------
// GitHub starts scheduled workflows late, sometimes by 10 hours or more (daily refresh 2026-11-29/30),
// which lets Amazon product data get older than a day. Every 10 minutes the gateway checks each
// schedule's latest slot: when no run of that workflow has been created within START_GRACE_MS of it,
// it starts one (workflow_dispatch with catch_up=true). The workflow's guard job then skips GitHub's
// own late run of that slot, so the work is done once. As tools/schedule_guard.py reads it, a run covers
// the slot while it is queued or running and once it succeeded; a failed or cancelled one does not (the
// wordpress-writes group may cancel a pending run). So a slot is done ("ran") only when a covering run
// succeeded; a run still queued or running is looked at again on later ticks; a dispatched catch-up is
// looked at again START_RECHECK_MS later and, when it failed, was cancelled, or never showed up as a
// run within START_TIMEOUT_MS, is dispatched again. START_TRIES bounds the dispatches and failed GitHub
// calls per slot; then the slot is dead-lettered (gave_up, with the reason), shown by /api/status.
export const SCHEDULES = [
  { file: "daily-boxes.yml", cron: "41 3 * * *" },   // must match the workflow's schedule (tested)
  { file: "weekly-audit.yml", cron: "17 5 * * 1" },
];
export const START_GRACE_MS = 60 * 60 * 1000;        // GitHub gets an hour to start it itself
export const START_WINDOW_MS = 12 * 3600 * 1000;     // older slots are left to the next one (and the 8-day weekly watchdog)
export const START_TRIES = 3;
export const START_RECHECK_MS = 20 * 60 * 1000;      // a dispatched catch-up is looked at again after this
export const START_TIMEOUT_MS = 2 * 3600 * 1000;     // a dispatched catch-up not listed as a run by then is taken as lost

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
      const read = await kvRead(env, key);
      if (!read.ok) continue;   // unreadable: an empty default could start the slot a second time; next tick
      const seen = read.value || {};
      const prev = seen.slot === iso ? seen : {}, tries = prev.tries | 0;
      if (prev.done === "ran" || prev.gave_up) continue;   // ran, or dead-lettered (see /api/status)
      if (prev.done === "started" && now - Date.parse(prev.at) < START_RECHECK_MS) continue;   // give it time
      const ttl = 8 * 86400;
      const giveUp = reason => kvPut(env, key, { ...prev, slot: iso, done: undefined, gave_up: reason, at: new Date(now).toISOString(), tries }, ttl);
      const failedCall = async reason => {
        if (tries + 1 >= START_TRIES) await kvPut(env, key, { ...prev, slot: iso, done: undefined, gave_up: reason, at: new Date(now).toISOString(), tries: tries + 1 }, ttl);
        else await kvPut(env, key, { ...prev, slot: iso, tries: tries + 1 }, ttl);
      };
      const list = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/${s.file}/runs?per_page=10`);
      if (!list.ok) {   // while a catch-up is out, a failed listing only delays the look (it may be running well)
        await drain(list);
        if (prev.done !== "started") await failedCall(`GitHub did not list the runs (HTTP ${list.status}) ${START_TRIES} times.`);
        continue;
      }
      const all = ((await list.json()).workflow_runs || []).filter(r => Date.parse(r.created_at) >= slot);
      const runs = all.filter(coversSlot);
      const good = runs.find(r => r.conclusion === "success");
      if (good) {
        await kvPut(env, key, { slot: iso, done: "ran", ...(good.id != null ? { run_id: good.id } : {}) }, ttl);   // GitHub ran it (or a catch-up or manual full run did)
        continue;
      }
      if (runs.some(r => !r.conclusion)) {   // queued or running: it can still fail or be cancelled, so look again
        if (prev.done === "started" && prev.run_id == null) {   // remember the catch-up's run id, to find it again by id
          const ours = all.find(r => Date.parse(r.created_at) >= Date.parse(prev.at) - 60000);
          if (ours && ours.id != null) await kvPut(env, key, { ...prev, run_id: ours.id }, ttl);
        }
        continue;
      }
      // Nothing covers the slot: no run, or every run of it failed or was cancelled.
      let reason = "no run covered the slot";
      if (prev.done === "started") {   // the catch-up the gateway dispatched: by its run id once known, else the first run after the dispatch
        let ours = prev.run_id != null ? all.find(r => r.id === prev.run_id) : all.find(r => Date.parse(r.created_at) >= Date.parse(prev.at) - 60000);
        if (!ours && prev.run_id != null) {
          const one = await github(env, `/repos/${env.GITHUB_REPO}/actions/runs/${prev.run_id}`);
          if (one.ok) ours = await one.json(); else await drain(one);
          if (ours && !ours.conclusion) continue;   // still queued or running
          if (ours && ours.conclusion === "success" && coversSlot(ours)) { await kvPut(env, key, { slot: iso, done: "ran", run_id: ours.id }, ttl); continue; }
        }
        if (!ours && now - Date.parse(prev.at) < START_TIMEOUT_MS) continue;   // not listed yet
        reason = ours ? `the catch-up run${ours.id != null ? ` ${ours.id}` : ""} ended ${ours.conclusion}` : "the dispatched catch-up never showed up as a run";
      }
      if (tries >= START_TRIES) { await giveUp(`${reason}; ${tries} dispatches or failed GitHub calls, so it is not started again (start it from the dashboard).`); continue; }
      const d = await github(env, `/repos/${env.GITHUB_REPO}/actions/workflows/${s.file}/dispatches`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { catch_up: "true" } }),
      });
      await drain(d);
      if (d.status === 204) {
        const at = new Date(now).toISOString();
        await kvPut(env, key, { slot: iso, done: "started", at, tries: tries + 1, ...(prev.done === "started" ? { retry_of: reason } : {}) }, ttl);
        await kvPut(env, "start:last", { workflow: s.file, slot: iso, started: at });
        started.push(s.file);
      } else {
        await failedCall(`GitHub refused to start the catch-up (HTTP ${d.status}) after ${reason}.`);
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
      try { return await api(request, env, identity, url.pathname); } catch { return json(502, { ok: false, state: "unknown", error: "The gateway could not confirm the operation." }); }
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
