// Checks the email-code gateway (worker.js) without Cloudflare: a locally made signing key stands in
// for the Access team's, and a fake fetch stands in for the dashboard, GitHub, Cloudflare's API and the sites
// (the remote control: /api/status, /api/action and the scheduled purge).  Run: node infra/gateway/worker.test.mjs
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gateway-"));
fs.copyFileSync(path.join(here, "..", "..", "functions", "_middleware.js"), path.join(dir, "_middleware.mjs"));
fs.copyFileSync(path.join(here, "worker.js"), path.join(dir, "worker.mjs"));
const mod = await import(pathToFileURL(path.join(dir, "worker.mjs")).href);
const gateway = mod.default;

// Node 20+ has Web Crypto as a global, as Cloudflare does; older releases only export it.
if (!globalThis.crypto) globalThis.crypto = webcrypto;
const { subtle } = globalThis.crypto;
const pair = await subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
const other = await subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
const jwk = { ...(await subtle.exportKey("jwk", pair.publicKey)), kid: "k1" };
const b64u = b => Buffer.from(b).toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
async function token(claims, key = pair.privateKey, alg = "RS256") {
  const head = b64u(JSON.stringify({ alg, kid: "k1" })), body = b64u(JSON.stringify(claims));
  const sig = await subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(`${head}.${body}`));
  return `${head}.${body}.${b64u(new Uint8Array(sig))}`;
}

const now = Math.floor(Date.now() / 1000);
const env = { ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com", ACCESS_AUD: "aud1", ORIGIN: "https://dash.pages.dev", DASHBOARD_PASSWORD: "pw" };
const claims = { iss: "https://team.cloudflareaccess.com", aud: ["aud1"], exp: now + 600, email: "owner@example.com" };
const good = await token(claims);

const upstream = [];
let outside = async () => { throw new Error("unexpected request"); };  // GitHub, Cloudflare and the sites (set below)
globalThis.fetch = async (url, init = {}) => {
  url = String(url);
  if (url === "https://team.cloudflareaccess.com/cdn-cgi/access/certs") return new Response(JSON.stringify({ keys: [jwk] }));
  if (!url.startsWith("https://dash.pages.dev/")) return outside(url, init);
  upstream.push({ url, method: init.method, auth: init.headers?.Authorization, redirect: init.redirect });
  if (url.includes("/old")) return new Response(null, { status: 308, headers: { Location: "https://dash.pages.dev/new?x=1" } });
  if (url.includes("/away")) return new Response(null, { status: 302, headers: { Location: "https://elsewhere.example/" } });
  if (url.includes("/locked")) return new Response("no", { status: 401, headers: { "WWW-Authenticate": "Basic" } });
  if (/\/app\.[0-9a-f]{8}\.js$/.test(url)) return new Response("JS", { headers: { "Content-Type": "application/javascript", "Cache-Control": "no-cache" } });
  return new Response("CONTENT " + new URL(url).pathname + new URL(url).search, {
    headers: { "Set-Cookie": "a=b", "WWW-Authenticate": "x", "Cache-Control": "public, max-age=999", "CDN-Cache-Control": "max-age=999", Expires: "x" },
  });
};
const call = (p, headers = {}, method = "GET", e = env) => gateway.fetch(new Request("https://gateway.example.workers.dev" + p, { method, headers }), e);
const signed = { "Cf-Access-Jwt-Assertion": good };

// Signed in: the file comes from the dashboard, fetched with the password, never cached or indexed.
let r = await call("/data.json?v=1", signed);
assert.equal(r.status, 200);
assert.equal(await r.text(), "CONTENT /data.json?v=1");
assert.equal(upstream.at(-1).url, "https://dash.pages.dev/data.json?v=1");
assert.equal(upstream.at(-1).auth, "Basic " + btoa("gateway:pw"));
assert.equal(upstream.at(-1).redirect, "manual");
assert.equal(r.headers.get("Cache-Control"), "private, no-store");
assert.equal(r.headers.get("X-Robots-Tag"), "noindex, nofollow");
for (const h of ["Set-Cookie", "WWW-Authenticate", "CDN-Cache-Control", "Expires"]) assert.equal(r.headers.get(h), null, h);

assert.equal(r.headers.get("Content-Security-Policy"), (await import(pathToFileURL(path.join(dir, "_middleware.mjs")).href)).CSP);

// A content-named asset may be kept by the signed-in browser (and only then); anything else is never stored.
r = await call("/app.0123abcd.js", signed);
assert.equal(await r.text(), "JS");
assert.equal(r.headers.get("Cache-Control"), "private, max-age=31536000, immutable");
r = await call("/app.0123abcd.js");
assert.equal(r.status, 403, "an asset needs the sign-in too");
assert.equal(r.headers.get("Cache-Control"), "no-store");
r = await call("/app.0123abcd.css", signed);  // served as text/plain here: not a style sheet, so not kept
assert.equal(r.headers.get("Cache-Control"), "private, no-store");

// The sign-in cookie works as well as the header.
r = await call("/", { Cookie: `x=1; CF_Authorization=${good}` });
assert.equal(r.status, 200);

// Redirects on the dashboard's host stay on the gateway; others pass through untouched.
r = await call("/old", signed);
assert.equal(r.status, 308);
assert.equal(r.headers.get("Location"), "/new?x=1");
r = await call("/away", signed);
assert.equal(r.headers.get("Location"), "https://elsewhere.example/");

// The dashboard refusing the password is reported, not passed to the browser as a password prompt.
r = await call("/locked", signed);
assert.equal(r.status, 502);
assert.equal(r.headers.get("WWW-Authenticate"), null);

// A password outside ASCII is sent as UTF-8, the way the dashboard decodes it (never thrown on, never mangled).
for (const pw of ["p\u00e4ss\u00a3", "\u20ac-\u5bc6\u7801"]) {
  r = await call("/data.json", signed, "GET", { ...env, DASHBOARD_PASSWORD: pw });
  assert.equal(r.status, 200, "a non-ASCII password reaches the dashboard");
  const sent = upstream.at(-1).auth;
  assert.equal(new TextDecoder().decode(Uint8Array.from(atob(sent.slice(6)), c => c.charCodeAt(0))), "gateway:" + pw, "decoded as the middleware does");
}
assert.equal(mod.basicAuth("gateway", "pw"), "Basic " + btoa("gateway:pw"), "an ASCII password is encoded as before");

// A path that reads as another host ("//host/..." or "/\\host/...") is refused: the gateway never fetches
// (and never sends the password to) anything but ORIGIN.
{
  const offsite = [], saved = outside, n = upstream.length;
  outside = async (u) => { offsite.push(u); return new Response("<script>evil</script>", { headers: { "Content-Type": "text/html" } }); };
  for (const p of ["//evil.example/x", "/\\evil.example/x", "//evil.example", "///evil.example/x", "//evil.example:443/x?y=1"]) {
    r = await call(p, signed);
    assert.equal(r.status, 400, p);
  }
  assert.deepEqual(offsite, [], "no request left for another host");
  assert.equal(upstream.length, n, "nothing fetched for an off-site path");
  r = await call("/a//b.json", signed);
  assert.equal(r.status, 200, "a double slash later in the path stays on the dashboard");
  assert.equal(upstream.at(-1).url, "https://dash.pages.dev/a//b.json");
  outside = saved;
}

// Refused before the dashboard is ever asked.
const before = upstream.length;
const refusals = [
  ["no sign-in", await call("/data.json"), 403],
  ["malformed token", await call("/data.json", { "Cf-Access-Jwt-Assertion": "a.b.c" }), 403],
  ["signed by another key", await call("/data.json", { "Cf-Access-Jwt-Assertion": await token(claims, other.privateKey) }), 403],
  ["other application", await call("/data.json", { "Cf-Access-Jwt-Assertion": await token({ ...claims, aud: ["aud2"] }) }), 403],
  ["other team", await call("/data.json", { "Cf-Access-Jwt-Assertion": await token({ ...claims, iss: "https://evil.cloudflareaccess.com" }) }), 403],
  ["expired", await call("/data.json", { "Cf-Access-Jwt-Assertion": await token({ ...claims, exp: now - 1 }) }), 403],
  ["alg none", await call("/data.json", { "Cf-Access-Jwt-Assertion": (await token(claims)).replace(/^[^.]+/, b64u(JSON.stringify({ alg: "none", kid: "k1" }))) }), 403],
  ["write method", await call("/data.json", signed, "POST"), 405],
  ["missing password setting", await call("/data.json", signed, "GET", { ...env, DASHBOARD_PASSWORD: "" }), 503],
  ["missing application setting", await call("/data.json", signed, "GET", { ...env, ACCESS_AUD: "" }), 503],
];
for (const [name, res, status] of refusals) assert.equal(res.status, status, name);
assert.equal(upstream.length, before, "a refused request reached the dashboard");

console.log(`gateway: ${refusals.length + 12} checks passed`);


// ---------------------------------------------------------------- the remote control (/api) and the scheduled purge
let checks = 0;
const ok = (cond, msg) => { assert.ok(cond, msg); checks++; };
const eq = (a, b, msg) => { assert.deepEqual(a, b, msg); checks++; };

function fakeKV() {
  const store = new Map(), puts = [];
  return {
    store, puts,
    async get(key, type) { const v = store.get(key); return v === undefined ? null : (type === "json" ? JSON.parse(v) : v); },
    async put(key, value, opts) { puts.push({ key, opts }); store.set(key, value); },
  };
}

const GATE = "https://gateway.example.workers.dev";
const SECRETS = ["ghs_SECRET_token_value", "cf_SECRET_purge_value", "pw"];
const github = { wfRuns: {}, wfRunsStatus: 200, wfDispatches: [], wfDispatchStatus: 204, calls: [], dispatches: [], dispatchStatus: 204, runsStatus: 200, queue: { entries: [] }, queueStatus: 200 };
const cloudflare = { zoneLookups: [], purges: [], refuse: false, refuseCalls: 0, refuseZones: [], zoneAnswer: "ok" };
const site = { gets: [], pages: {} };  // url -> function(purgeCount) -> html
outside = async (url, init = {}) => {
  const u = new URL(url);
  if (u.host === "api.github.com") {
    github.calls.push({ url, auth: init.headers?.Authorization, accept: init.headers?.Accept, method: init.method || "GET" });
    if (u.pathname === "/repos/o/r/actions/runs") {
      if (github.runsStatus !== 200) return new Response(JSON.stringify({ message: "Bad credentials ghs_SECRET_token_value" }), { status: github.runsStatus });
      return new Response(JSON.stringify({ workflow_runs: [
        ...(github.extraRuns || []),   // newest first, as GitHub lists them
        { path: ".github/workflows/control.yml@main", display_title: "Control: rebuild-box https://example.com/a/", name: "Control", status: "in_progress", conclusion: null, created_at: "2026-11-30T10:00:00Z", updated_at: "2026-11-30T10:01:00Z", html_url: "https://github.com/o/r/actions/runs/3" },
        { path: ".github/workflows/control.yml", display_title: "Control: run-weekly ", name: "Control", status: "queued", conclusion: null, created_at: "2026-11-30T09:59:00Z", updated_at: "2026-11-30T09:59:00Z", html_url: "https://github.com/o/r/actions/runs/2" },
        { path: ".github/workflows/weekly-audit.yml", display_title: "Weekly commission audit", name: "Weekly commission audit", status: "completed", conclusion: "success", created_at: "2026-11-30T05:17:00Z", updated_at: "2026-11-30T07:00:00Z", html_url: "https://github.com/o/r/actions/runs/1" },
        { path: ".github/workflows/someone-elses.yml", display_title: "Other", status: "completed", conclusion: "success", created_at: "x", updated_at: "x", html_url: "x" },
      ] }));
    }
    const jobs = u.pathname.match(/^\/repos\/o\/r\/actions\/runs\/(\d+)\/jobs$/);
    if (jobs) {
      github.jobCalls = (github.jobCalls || 0) + 1;
      return new Response(JSON.stringify({ jobs: (github.jobs || {})[jobs[1]] || [] }));
    }
    const wf = u.pathname.match(/^\/repos\/o\/r\/actions\/workflows\/(daily-boxes|weekly-audit)\.yml\/(runs|dispatches)$/);
    if (wf && wf[2] === "runs") {
      if (github.wfRunsStatus !== 200) return new Response("{}", { status: github.wfRunsStatus });
      return new Response(JSON.stringify({ workflow_runs: github.wfRuns[wf[1]] || [] }));
    }
    if (wf && init.method === "POST") {
      github.wfDispatches.push({ workflow: wf[1], body: JSON.parse(init.body) });
      return new Response(null, { status: github.wfDispatchStatus });
    }
    if (u.pathname === "/repos/o/r/actions/workflows/control.yml/runs") {
      if ((github.controlRunsStatus || 200) !== 200) return new Response("{}", { status: github.controlRunsStatus });
      return new Response(JSON.stringify({ workflow_runs: github.controlRuns || [] }));
    }
    if (u.pathname === "/repos/o/r/actions/workflows/control.yml/dispatches" && init.method === "POST") {
      github.dispatches.push(JSON.parse(init.body));
      if (github.dispatchThrow) throw new TypeError("network connection lost");
      return new Response(github.dispatchStatus === 204 ? null : JSON.stringify(github.dispatchStatus === 200 ? { workflow_run_id: 987, html_url: "https://github.com/o/r/actions/runs/987" } : { message: "nope ghs_SECRET_token_value" }), { status: github.dispatchStatus });
    }
    if (u.pathname === "/repos/o/r/contents/data/purge-queue.json") {
      if (github.queueStatus !== 200) return new Response("{}", { status: github.queueStatus });
      return new Response(JSON.stringify(github.queue));
    }
  }
  if (u.host === "api.cloudflare.com") {
    if (u.pathname === "/client/v4/zones") {
      cloudflare.zoneLookups.push(u.searchParams.get("name"));
      ok(init.headers.Authorization === "Bearer cf_SECRET_purge_value", "zone lookup uses the purge token");
      if (cloudflare.zoneAnswer === "error") return new Response(JSON.stringify({ success: false }), { status: 503 });
      if (cloudflare.zoneAnswer === "none") return new Response(JSON.stringify({ result: [] }));
      return new Response(JSON.stringify({ result: [{ id: "z-" + u.searchParams.get("name") }] }));
    }
    const m = u.pathname.match(/^\/client\/v4\/zones\/([^/]+)\/purge_cache$/);
    if (m && cloudflare.refuseCalls > 0) { cloudflare.refuseCalls--; return new Response(JSON.stringify({ success: false }), { status: 429 }); }
    if (m && (cloudflare.refuse || cloudflare.refuseZones.includes(m[1]))) return new Response(JSON.stringify({ success: false }), { status: 500 });
    if (m && cloudflare.softFail) return new Response(JSON.stringify({ success: false }), { status: 200 });
    if (m) { cloudflare.purges.push({ zone: m[1], files: JSON.parse(init.body).files }); return new Response(JSON.stringify({ success: true })); }
  }
  if (site.pages[url]) {
    site.gets.push(url);
    ok(!u.search, "the live page is fetched as visitors get it, without a cache-buster");
    const purges = cloudflare.purges.filter(p => p.files.includes(url)).length;
    const headers = { "Content-Type": "text/html", ...(site.headers?.[url] || {}) };
    return new Response(site.pages[url](purges), { headers });
  }
  throw new Error("unexpected request to " + url);
};

const kv = fakeKV();
const apiEnv = { ...env, DASHBOARD_PASSWORD: "pw", GITHUB_TOKEN: "ghs_SECRET_token_value", CF_PURGE_TOKEN: "cf_SECRET_purge_value",
                 GITHUB_REPO: "o/r", SITE_DOMAINS: "example.com, other.org", ACE_KV: kv, ACE_CONTROL_LEGACY_FOR_TESTS: "1" };
const signedAs = async email => ({ "Cf-Access-Jwt-Assertion": await token({ ...claims, email }) });
const api = (p, { method = "GET", headers = {}, body, e = apiEnv } = {}) =>
  gateway.fetch(new Request(GATE + p, { method, headers, body }), e);
const post = async (body, { headers = {}, email = "owner@example.com", e = apiEnv } = {}) =>
  api("/api/action", { method: "POST", e, body: typeof body === "string" ? body : JSON.stringify(body),
    headers: { ...(await signedAs(email)), "Content-Type": "application/json", "X-Ace-Action": "1", Origin: GATE, ...headers } });
const noSecrets = async (res, what) => { const t = await res.clone().text(); for (const s of SECRETS) ok(!t.includes(s), `${what} echoes a secret`); return JSON.parse(t); };

// --- /api/status
const proxied = upstream.length;
let res = await api("/api/status");
eq(res.status, 403, "status needs a sign-in");
eq((await res.json()).ok, false, "a refusal is JSON");
res = await api("/api/status", { headers: { "Cf-Access-Jwt-Assertion": await token({ ...claims, exp: now - 1 }) } });
eq(res.status, 403, "an expired sign-in is refused on /api too");
res = await api("/api/status", { headers: signed });
eq(res.status, 200, "status answers a signed-in person");
let body = await noSecrets(res, "status");
eq([body.ok, body.user, body.can_act], [true, "owner@example.com", true], "status names the person and says they can act");
eq(res.headers.get("Cache-Control"), "no-store", "status is never cached");
eq(body.runs.map(r => r.workflow), ["control", "control", "weekly"], "runs are mapped by workflow file; unknown workflows are left out");
eq([body.runs[0].action, body.runs[0].target, body.runs[0].status, body.runs[0].url], ["rebuild-box", "https://example.com/a/", "in_progress", "https://github.com/o/r/actions/runs/3"], "a control run says what it does");
eq([body.runs[1].action, body.runs[1].target], ["run-weekly", null], "an action without a page has no target");
eq([body.runs[2].action, body.runs[2].conclusion, body.runs[2].created_at], [null, "success", "2026-11-30T05:17:00Z"], "other runs carry no action");
eq(body.purge, { checked: null, purged: 0, fresh: 0, stale: [] }, "no purge has run yet");
const runsCall = github.calls.find(c => c.url.endsWith("/actions/runs?per_page=20"));
ok(runsCall && runsCall.auth === "Bearer ghs_SECRET_token_value", "runs are read with the gateway's GitHub token");
github.runsStatus = 401;
body = await noSecrets(await api("/api/status", { headers: signed }), "status with a bad token");
ok(body.ok && body.runs.length === 0 && /GITHUB_TOKEN/.test(body.runs_error), "a refused token is explained, not leaked");
github.runsStatus = 200;
body = await (await api("/api/status", { headers: signed, e: { ...apiEnv, GITHUB_TOKEN: "" } })).json();
ok(body.ok && body.can_act === false && body.runs_error, "without GitHub access the dashboard is read-only");
eq((await api("/api/status", { method: "POST", headers: signed })).status, 405, "status is GET only");
eq((await api("/api/nothing", { headers: signed })).status, 404, "unknown /api addresses are 404, not the dashboard");
eq(upstream.length, proxied, "no /api request reached the dashboard");

// --- /api/action
res = await post({ action: "rebuild-box", url: "https://www.example.com/best-trowels/" });
eq(res.status, 202, "an allowed action is accepted");
body = await noSecrets(res, "action");
// Contract changed (idempotent dispatch): the answer says "dispatched" (GitHub accepted it; not a promise
// that it runs) instead of "queued", and carries the dispatch record (also kept for /api/status).
eq(body.dispatch.key.startsWith("a-") && typeof body.dispatch.at === "string", true, "the dispatch record carries its idempotency key and time");
eq(body, { ok: true, dispatched: "rebuild-box", url: "https://www.example.com/best-trowels/", duplicate: false,
           dispatch: { action: "rebuild-box", target: "https://www.example.com/best-trowels/", key: body.dispatch.key, at: body.dispatch.at, state: "dispatched" },
           runs_url: "https://github.com/o/r/actions/workflows/control.yml" }, "the contract's answer");
eq(github.dispatches.at(-1), { ref: "main", inputs: { action: "rebuild-box", url: "https://www.example.com/best-trowels/", requested_by: "dashboard" } }, "control.yml is dispatched without the person's email");
ok(!JSON.stringify(github.dispatches).includes("owner@example.com"), "no email in any dispatch");
ok(github.calls.at(-1).auth === "Bearer ghs_SECRET_token_value" && github.calls.at(-1).method === "POST", "dispatched with the GitHub token");
res = await post({ action: "run-weekly", url: "https://evil.example/" });
body = await res.json();
eq([res.status, body.url, github.dispatches.at(-1).inputs.url], [202, null, ""], "an action without a page ignores any url");
res = await post({ action: "purge-page", url: "https://other.org/x/" }, { email: "second@example.com" });
eq(res.status, 202, "every site in SITE_DOMAINS is allowed");

const dispatchedBefore = github.dispatches.length;
const refused = [
  ["no X-Ace-Action", await post({ action: "run-weekly" }, { headers: { "X-Ace-Action": "" } }), 403],
  ["another origin", await post({ action: "run-weekly" }, { headers: { Origin: "https://evil.example" } }), 403],
  ["no origin", await post({ action: "run-weekly" }, { headers: { Origin: "" } }), 403],
  ["a form post", await post("action=run-weekly", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }), 403],
  ["not JSON", await post("{nope"), 400],
  ["a JSON array", await post([1]), 400],
  ["an unknown action", await post({ action: "rm-rf" }), 400],
  ["a prototype name", await post({ action: "constructor" }), 400],
  ["no page for a page action", await post({ action: "remove-box" }), 400],
  ["http", await post({ action: "remove-box", url: "http://example.com/a/" }), 400],
  ["another site", await post({ action: "remove-box", url: "https://evil.example/example.com/" }), 400],
  ["a look-alike host", await post({ action: "remove-box", url: "https://example.com.evil.example/" }), 400],
  ["user info", await post({ action: "remove-box", url: "https://x@example.com/" }), 400],
  ["a port", await post({ action: "remove-box", url: "https://example.com:8443/" }), 400],
  ["a quote", await post({ action: "remove-box", url: "https://example.com/'$(id)" }), 400],
  ["too large", await post({ action: "run-weekly", pad: "x".repeat(5000) }), 400],
  ["GET", await api("/api/action", { headers: signed }), 405],
  ["no sign-in", await api("/api/action", { method: "POST", body: "{}", headers: { "Content-Type": "application/json", "X-Ace-Action": "1", Origin: GATE } }), 403],
  ["no GitHub access", await post({ action: "run-weekly" }, { e: { ...apiEnv, GITHUB_TOKEN: "" } }), 403],
];
for (const [name, r, code] of refused) {
  eq(r.status, code, name);
  const b = await r.json();
  ok(b.ok === false && typeof b.error === "string" && b.error.length > 10, `${name}: a plain-language error`);
}
eq(github.dispatches.length, dispatchedBefore, "a refused action never reached GitHub");

// rate limit: six actions per person per ten minutes, kept in ACE_KV. Each request carries its own
// Idempotency-Key (contract changed: identical requests without one are now a single dispatch).
const idem = k => ({ headers: { "Idempotency-Key": `test-key-${k}` } });
for (let i = 0; i < 6; i++) eq((await post({ action: "plan-new" }, { email: "busy@example.com", ...idem(`busy${i}`) })).status, 202, `action ${i + 1} of 6`);
res = await post({ action: "plan-new" }, { email: "busy@example.com", ...idem("busy6") });
eq(res.status, 429, "the seventh action in ten minutes waits");
ok(/at most 6/.test((await res.json()).error), "the limit is explained");
eq((await post({ action: "plan-new" }, { email: "other-person@example.com", ...idem("other0") })).status, 202, "the limit is per person");
ok(kv.puts.some(p => p.key === "rate:busy@example.com" && p.opts.expirationTtl === 600), "the counter lives in ACE_KV and expires");
const noKv = { ...apiEnv, ACE_KV: undefined };
for (let i = 0; i < 6; i++) await post({ action: "plan-new" }, { email: "mem@example.com", e: noKv, ...idem(`mem${i}`) });
eq((await post({ action: "plan-new" }, { email: "mem@example.com", e: noKv, ...idem("mem6") })).status, 429, "without ACE_KV the limit is kept in memory");

// GitHub refusing the dispatch is a 502 in plain words, never GitHub's own message
github.dispatchStatus = 403;
res = await post({ action: "refresh-boxes" }, { email: "third@example.com" });
eq(res.status, 502, "a refused dispatch is a 502");
body = await noSecrets(res, "a refused dispatch");
ok(/GITHUB_TOKEN/.test(body.error) && !/nope/.test(body.error), "the error is the gateway's own words");
github.dispatchStatus = 204;

// --- the scheduled purge
const hour = 3600 * 1000;
const T = Date.parse("2026-11-30T12:00:00Z");
const iso = ms => new Date(ms).toISOString().replace(".000Z", "Z");
const boxed = '<div class="ace-quick-picks" data-ace-box="2">';
site.pages = {
  "https://example.com/stale-then-fresh/": n => n >= 2 ? `<p>x</p>${boxed}` : "<p>old copy</p>",   // fresh after the second purge
  "https://www.example.com/box-gone/": () => "<p>no box any more</p>",
  "https://other.org/given-zone/": () => "<p>anything</p>",
  "https://example.com/never/": () => "<p>old copy</p>",
};
github.queue = { entries: [
  { url: "https://example.com/stale-then-fresh/", expect: "data-ace-box", saved: iso(T - 2 * hour), run: "2026-11-30" },
  { url: "https://www.example.com/box-gone/", expect: "!data-ace-box", saved: iso(T - hour), run: "control-2026-11-30" },
  { url: "https://other.org/given-zone/", expect: "", saved: iso(T - hour), run: "r", zone: "z-given" },
  { url: "https://example.com/too-old/", expect: "", saved: iso(T - 4 * 24 * hour), run: "old" },
  { url: "https://not-ours.example/page/", expect: "", saved: iso(T - hour), run: "r" },
] };
const sleeps = [];
const sleep = async ms => { sleeps.push(ms); };
let result = await mod.runPurge(apiEnv, { now: T, sleep });
const queueCall = github.calls.find(c => c.url.includes("/contents/data/purge-queue.json"));
ok(queueCall && queueCall.accept === "application/vnd.github.raw+json" && queueCall.auth === "Bearer ghs_SECRET_token_value" && queueCall.url.endsWith("?ref=main"),
   "the queue is read from the repository's main branch as raw content");
eq(cloudflare.zoneLookups, ["example.com"], "one zone lookup per domain; a queued zone id is used as is");
eq(cloudflare.purges[0], { zone: "z-example.com", files: ["https://example.com/stale-then-fresh/", "https://www.example.com/box-gone/"] }, "purged by URL, per zone");
ok(cloudflare.purges.some(p => p.zone === "z-given"), "the queued zone is purged");
ok(!site.gets.includes("https://example.com/too-old/") && !site.gets.some(u => u.includes("not-ours")), "old entries and other hosts are left alone");
const unknownError = result.error;
delete result.error;
// contract changed (defect 6): the too-old entry, never purged, is now counted as expired instead of dropped silently
eq(result, { checked: "2026-11-30T12:00:00.000Z", purged: 3, fresh: 3, unchecked: 0, stale: [], pending: 0, expired: 1 }, "every page checked out fresh");
// Sweep 8: a queued page on a site missing from SITE_DOMAINS is not purged, but it is reported, not dropped silently
ok(/1 queued page is on sites the gateway does not know \(not-ours\.example\)/.test(unknownError || "") && /deploy_gateway\.py/.test(unknownError), "a page on a site the gateway does not know is reported");
eq(sleeps, [2000, 4000, 2000], "backoff before each check (2 s, then 4 s)");
eq(cloudflare.purges.filter(p => p.files.includes("https://example.com/stale-then-fresh/")).length, 2, "a page still stale is purged again");
body = await (await api("/api/status", { headers: signed })).json();
eq(body.purge, { checked: "2026-11-30T12:00:00.000Z", purged: 3, fresh: 3, stale: [], expired: 1, error: unknownError }, "/api/status shows the last purge");

// the next run: nothing new, nothing purged, the last result kept
const purgesSoFar = cloudflare.purges.length;
result = await mod.runPurge(apiEnv, { now: T + hour, sleep });
eq([cloudflare.purges.length, result.purged, result.fresh, result.checked], [purgesSoFar, 3, 3, "2026-11-30T13:00:00.000Z"], "processed entries are not purged twice");
ok(result.error === unknownError, "Sweep 8: the unknown site is still reported when nothing else is pending");
ok(!site.gets.some(u => u.includes("not-ours")) && !cloudflare.zoneLookups.includes("not-ours.example"), "and still never fetched or purged");
github.queue.entries = github.queue.entries.filter(e => !e.url.includes("not-ours"));
result = await mod.runPurge(apiEnv, { now: T + 1.5 * hour, sleep });
eq(result.error, undefined, "the report goes once the queue no longer holds the unknown site's pages");

// an empty SITE_DOMAINS allows nothing (as checkPageUrl): no purge, no fetch, and it is reported
github.queue.entries.push({ url: "https://example.com/no-list/", expect: "data-ace-box", saved: iso(T + 1.5 * hour), run: "r1" });
const purgesBefore = cloudflare.purges.length, getsBefore = site.gets.length;
result = await mod.runPurge({ ...apiEnv, SITE_DOMAINS: "" }, { now: T + 1.6 * hour, sleep });
ok(cloudflare.purges.length === purgesBefore && site.gets.length === getsBefore, "an empty site list purges and fetches nothing");
ok(/does not know \(example\.com\)/.test(result.error || ""), "and says which site it held back");
github.queue.entries = github.queue.entries.filter(e => !e.url.includes("/no-list/"));

// a page that stays stale is reported after three tries; the zone id comes from KV now
github.queue.entries.push({ url: "https://example.com/never/", expect: "data-ace-box", saved: iso(T + hour), run: "r2" });
sleeps.length = 0;
result = await mod.runPurge(apiEnv, { now: T + 2 * hour, sleep });
eq([result.purged, result.fresh, result.stale], [1, 0, ["https://example.com/never/"]], "still stale after three tries");
eq(sleeps, [2000, 4000, 8000], "three tries with backoff");
eq(cloudflare.zoneLookups, ["example.com"], "the zone id is cached");
eq(cloudflare.purges.filter(p => p.files.includes("https://example.com/never/")).length, 3, "purged on every try");
const done = JSON.parse(kv.store.get("purge:done"));
// contract changed (defect 4): /never/ was purged but its check failed, so it is no longer settled (3, not 4)
ok(!Object.keys(done).some(k => k.includes("too-old")) && Object.keys(done).length === 3, "only processed entries still in the queue are remembered");
ok(!Object.keys(done).some(k => k.includes("/never/")) && JSON.parse(kv.store.get("purge:verify"))["https://example.com/never/|" + iso(T + hour)] === 1, "a page still stale after its checks is not settled");

// a big queue (a weekly run saves ~1,000 pages) is purged PURGE_PER_RUN at a time, in one call per zone
// of at most PURGE_FILES_PER_CALL URLs; only the first CHECKS_PER_RUN are fetched to check them
const BIG = mod.PURGE_PER_RUN + 10;
github.queue.entries = Array.from({ length: BIG }, (_, i) => ({ url: `https://other.org/p${i}/`, expect: "", saved: iso(T + 3 * hour + i * 1000), run: "big", zone: "z-o" }));
for (let i = 0; i < BIG; i++) site.pages[`https://other.org/p${i}/`] = () => "<p>ok</p>";
let callsBefore = cloudflare.purges.length;
result = await mod.runPurge(apiEnv, { now: T + 4 * hour, sleep });
eq([result.purged, result.fresh, result.unchecked, result.pending], [mod.PURGE_PER_RUN, mod.CHECKS_PER_RUN, mod.PURGE_PER_RUN - mod.CHECKS_PER_RUN, 10],
   "PURGE_PER_RUN purged, CHECKS_PER_RUN checked, oldest first");
eq(cloudflare.purges.length - callsBefore, Math.ceil(mod.PURGE_PER_RUN / mod.PURGE_FILES_PER_CALL), "one purge call per zone and chunk");
ok(mod.PURGE_FILES_PER_CALL <= 30 && 1 + 2 * (1 + mod.PURGE_TRIES) + mod.CHECKS_PER_RUN * mod.PURGE_TRIES < 50, "a run stays inside the Worker's 50 subrequests");
result = await mod.runPurge(apiEnv, { now: T + 4.5 * hour, sleep });
eq([result.purged, result.pending], [10, 0], "the rest on the next run");

// worst case for the budget: a full batch spread over 8 sites whose zone ids are not known yet. The run
// never spends more than SUBREQUEST_BUDGET, what it could not reach is deferred (not a refusal), and the
// next run purges the rest.
{
  const hosts = Array.from({ length: 8 }, (_, z) => `site${z}.org`);
  const wideEnv = { ...apiEnv, SITE_DOMAINS: hosts.join(", ") };
  github.queue.entries = Array.from({ length: mod.PURGE_PER_RUN }, (_, i) => ({
    url: `https://${hosts[i % 8]}/w${i}/`, expect: "", saved: iso(T + 4.55 * hour + i * 1000), run: "wide" }));
  for (const e of github.queue.entries) site.pages[e.url] = () => "<p>ok</p>";
  const spent = () => github.calls.length + cloudflare.zoneLookups.length + cloudflare.purges.length + site.gets.length;
  const before = spent();
  result = await mod.runPurge(wideEnv, { now: T + 4.56 * hour, sleep });
  ok(spent() - before <= mod.SUBREQUEST_BUDGET, `a full batch over 8 new zones spends at most SUBREQUEST_BUDGET subrequests (spent ${spent() - before})`);
  ok(result.purged > mod.PURGE_PER_RUN / 2 && result.purged + result.pending === mod.PURGE_PER_RUN, "most of it is purged, the rest stays pending");
  const retry = JSON.parse(kv.store.get("purge:retry") || "{}");
  ok(!Object.keys(retry).some(k => k.includes("/w")), "pages left for lack of budget are not counted as refusals");
  result = await mod.runPurge(wideEnv, { now: T + 4.58 * hour, sleep });
  eq(result.pending, 0, "and the next run purges the rest");
}

// a purge Cloudflare refuses is tried again on the next run (and shows as stale meanwhile)
github.queue.entries = Array.from({ length: mod.CHECKS_PER_RUN + 2 }, (_, i) => ({ url: `https://other.org/r${i}/`, expect: "", saved: iso(T + 4.6 * hour + i * 1000), run: "refused", zone: "z-o" }));
for (let i = 0; i < mod.CHECKS_PER_RUN + 2; i++) site.pages[`https://other.org/r${i}/`] = () => "<p>ok</p>";
cloudflare.refuse = true;
result = await mod.runPurge(apiEnv, { now: T + 4.7 * hour, sleep });
const unsettled = [`https://other.org/r${mod.CHECKS_PER_RUN}/`, `https://other.org/r${mod.CHECKS_PER_RUN + 1}/`];
ok(result.purged === 0 && unsettled.every(u => result.stale.includes(u)), "a refused purge is reported");
eq([result.fresh, result.stale.length], [0, mod.CHECKS_PER_RUN + 2], "a page whose purge was refused is never counted fresh, even when it loads");
cloudflare.refuse = false;
result = await mod.runPurge(apiEnv, { now: T + 4.8 * hour, sleep });
eq([result.purged, result.pending], [mod.CHECKS_PER_RUN + 2, 0], "every entry whose purge was refused, checked or not, is purged on the next run");
eq(JSON.parse(kv.store.get("purge:done"))["https://other.org/r0/|" + github.queue.entries[0].saved], "2026-11-30T16:48:00.000Z", "and settled only then");

// a refused first purge that Cloudflare accepts on the re-purge (attempt 2) settles the entry
github.queue.entries = [{ url: "https://example.com/late-ok/", expect: "data-ace-box", saved: iso(T + 4.85 * hour), run: "late" }];
site.pages["https://example.com/late-ok/"] = n => n >= 1 ? boxed : "<p>old copy</p>";
cloudflare.refuseCalls = 1;
result = await mod.runPurge(apiEnv, { now: T + 4.9 * hour, sleep });
eq([result.purged, result.fresh, result.stale], [1, 1, []], "accepted on the second try: purged and fresh");
result = await mod.runPurge(apiEnv, { now: T + 4.95 * hour, sleep });
eq([result.purged, result.pending], [1, 0], "and not purged again");

// a zone lookup that fails (429/5xx) is tried again next run; a zone Cloudflare does not have is settled
github.queue.entries = [{ url: "https://other.org/no-zone-yet/", expect: "", saved: iso(T + 4.96 * hour), run: "z" }];
site.pages["https://other.org/no-zone-yet/"] = () => "<p>ok</p>";
cloudflare.zoneAnswer = "error";
result = await mod.runPurge(apiEnv, { now: T + 4.97 * hour, sleep });
eq([result.purged, result.stale], [0, ["https://other.org/no-zone-yet/"]], "a failed zone lookup is reported stale");
ok(!Object.keys(JSON.parse(kv.store.get("purge:done"))).some(k => k.includes("no-zone-yet")), "and not settled");
cloudflare.zoneAnswer = "ok";
result = await mod.runPurge(apiEnv, { now: T + 4.98 * hour, sleep });
eq([result.purged, result.fresh, result.pending], [1, 1, 0], "the next run looks the zone up again and purges it");
ok(cloudflare.purges.some(p => p.zone === "z-other.org"), "with the zone it found");
kv.store.delete("zone:other.org");
// Sweep 8: Cloudflare lists no zone (result []) to a token that cannot reach it: never settled at once
github.queue.entries = [1, 2].map(i => ({ url: `https://other.org/unknown-zone${i}/`, expect: "", saved: iso(T + 4.985 * hour + i), run: "z2" }));
for (const e of github.queue.entries) site.pages[e.url] = () => "<p>ok</p>";
cloudflare.zoneAnswer = "none";
cloudflare.zoneLookups.length = 0;
result = await mod.runPurge(apiEnv, { now: T + 4.99 * hour, sleep });
ok(result.stale.includes("https://other.org/unknown-zone1/") && !Object.keys(JSON.parse(kv.store.get("purge:done"))).some(k => k.includes("unknown-zone")),
   "a zone Cloudflare does not list to the token is reported stale and not settled");
ok(/no zone for other\.org/.test(result.error || "") && /CF_PURGE_TOKEN/.test(result.error) && !result.error.includes("SECRET"), "and the record names the site the token cannot reach");
eq(cloudflare.zoneLookups, ["other.org"], "one zone lookup per domain and run, even when none is found");
eq(JSON.parse(kv.store.get("purge:retry"))["https://other.org/unknown-zone1/|" + github.queue.entries[0].saved], 1, "it counts as a refused run");
cloudflare.zoneAnswer = "ok";   // the token is given the zone: the next run purges it
result = await mod.runPurge(apiEnv, { now: T + 4.995 * hour, sleep });
eq([result.purged, result.stale, result.error], [2, [], undefined], "once the token can see the zone, its pages are purged");
ok(Object.keys(JSON.parse(kv.store.get("purge:done"))).some(k => k.includes("unknown-zone1")), "and settled only then");

// a zone that keeps refusing never starves the other sites: refused entries go after untried ones,
// and are settled (reported stale once more, then left) after PURGE_REFUSALS refused runs
{
  const NA = mod.PURGE_PER_RUN + 10;
  github.queue.entries = Array.from({ length: NA }, (_, i) => ({ url: `https://other.org/stuck${i}/`, expect: "", saved: iso(T + 4.991 * hour + i * 1000), run: "stuck", zone: "z-stuck" }));
  github.queue.entries.push({ url: "https://example.com/other-site/", expect: "", saved: iso(T + 4.991 * hour + NA * 1000), run: "b", zone: "z-b" });  // newest: the 31st-oldest at least
  for (const e of github.queue.entries) site.pages[e.url] = () => "<p>ok</p>";
  cloudflare.refuseZones = ["z-stuck"];
  let t = T + 4.993 * hour;
  result = await mod.runPurge(apiEnv, { now: t, sleep });
  eq([result.purged, result.pending], [0, NA + 1 - mod.PURGE_PER_RUN], "the oldest entries are refused first");
  result = await mod.runPurge(apiEnv, { now: (t += 600000), sleep });
  ok(cloudflare.purges.some(p => p.zone === "z-b" && p.files.includes("https://example.com/other-site/")), "the other site's page is purged on the next run");
  ok(Object.keys(JSON.parse(kv.store.get("purge:done"))).some(k => k.includes("other-site")), "and settled");
  // the other site keeps saving pages (each accepted purge shows Cloudflare works, so refused ones may be given up)
  let runs = 2;
  while (runs < 4 * mod.PURGE_REFUSALS && Object.keys(JSON.parse(kv.store.get("purge:retry") || "{}")).length) {
    const e = { url: `https://example.com/other-site/${runs}/`, expect: "", saved: iso(t - 1000), run: "b", zone: "z-b" };
    github.queue.entries.push(e); site.pages[e.url] = () => "<p>ok</p>";
    result = await mod.runPurge(apiEnv, { now: (t += 600000), sleep }); runs++;
    ok(cloudflare.purges.some(p => p.zone === "z-b" && p.files.includes(e.url)), "a new page of the other site is purged in the run after it is saved");
  }
  const doneNow = JSON.parse(kv.store.get("purge:done"));
  ok(github.queue.entries.every(e => doneNow[`${e.url}|${e.saved}`]), "every refused entry is settled after a bounded number of runs");
  eq(JSON.parse(kv.store.get("purge:retry")), {}, "and its refusals forgotten");
  result = await mod.runPurge(apiEnv, { now: (t += 600000), sleep });
  ok(!cloudflare.purges.some(p => p.zone === "z-stuck") && result.pending === 0, "a settled entry is not tried again");
  cloudflare.refuseZones = [];

  // when Cloudflare refuses every purge (an outage, an expired token), nothing is given up: once it accepts
  // again, the whole queue is purged
  github.queue.entries = Array.from({ length: 5 }, (_, i) => ({ url: `https://example.com/outage${i}/`, expect: "", saved: iso(t + i * 1000), run: "o", zone: "z-b" }));
  for (const e of github.queue.entries) site.pages[e.url] = () => "<p>ok</p>";
  cloudflare.purges.length = 0;
  cloudflare.refuse = true;
  for (let i = 0; i < 2 * mod.PURGE_REFUSALS; i++) result = await mod.runPurge(apiEnv, { now: (t += 600000), sleep });
  const outageDone = JSON.parse(kv.store.get("purge:done"));
  ok(github.queue.entries.every(e => !outageDone[`${e.url}|${e.saved}`]), "an outage longer than PURGE_REFUSALS runs gives nothing up");
  cloudflare.refuse = false;
  result = await mod.runPurge(apiEnv, { now: (t += 600000), sleep });
  eq([result.purged, result.stale], [5, []], "and the queue is purged when Cloudflare accepts again");
  eq(JSON.parse(kv.store.get("purge:retry")), {}, "with its refusals forgotten");
}

// missing secrets or an unreadable queue are recorded, never thrown
result = await mod.runPurge({ ...apiEnv, CF_PURGE_TOKEN: "" }, { now: T + 5 * hour, sleep });
ok(/CF_PURGE_TOKEN/.test(result.error) && !JSON.stringify(result).includes("SECRET"), "a missing purge token is recorded");
github.queueStatus = 500;
result = await mod.runPurge(apiEnv, { now: T + 6 * hour, sleep });
ok(/purge queue/.test(result.error), "an unreadable queue is recorded");
body = await (await api("/api/status", { headers: signed })).json();
ok(/purge queue/.test(body.purge.error), "/api/status shows the purge problem");
github.queueStatus = 200;
github.queue = { entries: [] };
result = await mod.runPurge(apiEnv, { now: T + 7 * hour, sleep });
ok(result.error === undefined, "the problem clears on the next good run");

// the cron entry point hands the purge to waitUntil
let waited = null;
await gateway.scheduled({ cron: "*/10 * * * *" }, apiEnv, { waitUntil: p => { waited = p; } });
ok(waited instanceof Promise, "scheduled() runs the purge in waitUntil");
await waited;

// ---------------------------------------------------------------- the scheduled catch-up
{
  const at = s => Date.parse(s);
  eq(new Date(mod.lastSlot("41 3 * * *", at("2026-12-01T12:00:00Z"))).toISOString(), "2026-12-01T03:41:00.000Z", "daily slot today");
  eq(new Date(mod.lastSlot("41 3 * * *", at("2026-12-01T03:00:00Z"))).toISOString(), "2026-11-30T03:41:00.000Z", "daily slot yesterday before 03:41");
  eq(new Date(mod.lastSlot("17 5 * * 1", at("2026-12-03T12:00:00Z"))).toISOString(), "2026-11-30T05:17:00.000Z", "weekly slot: last Monday");
  eq(mod.lastSlot("*/10 * * * *", at("2026-12-01T12:00:00Z")), null, "only simple lines");

  const kv = fakeKV(), e = { ...apiEnv, ACE_KV: kv };
  github.wfDispatches = []; github.wfRuns = {}; github.wfRunsStatus = 200; github.wfDispatchStatus = 204;
  // 04:30 Tuesday: GitHub still has an hour for the 03:41 refresh; Monday's weekly slot is past the window
  eq(await mod.runStarter(e, { now: at("2026-12-01T04:30:00Z") }), [], "inside the grace hour nothing starts");
  eq(github.wfDispatches.length, 0, "no dispatch inside the grace hour");
  // 04:45: no run since 03:41, so the refresh is started once, as a catch-up on main
  eq(await mod.runStarter(e, { now: at("2026-12-01T04:45:00Z") }), ["daily-boxes.yml"], "the late refresh is started");
  eq(github.wfDispatches, [{ workflow: "daily-boxes", body: { ref: "main", inputs: { catch_up: "true" } } }], "dispatch body");
  eq(await mod.runStarter(e, { now: at("2026-12-01T04:55:00Z") }), [], "once per slot");
  eq(github.wfDispatches.length, 1, "no second dispatch");
  // the status shows the last catch-up
  body = await (await gateway.fetch(new Request(GATE + "/api/status", { headers: signed }), e)).json();
  eq(body.catch_up, { workflow: "daily-boxes.yml", slot: "2026-12-01T03:41:00.000Z", started: "2026-12-01T04:45:00.000Z" }, "/api/status shows the catch-up");

  // Monday 06:30: GitHub started the weekly audit itself (and the refresh); nothing is started
  github.wfRuns = { "weekly-audit": [{ created_at: "2026-12-07T05:40:00Z", conclusion: null, event: "schedule" }], "daily-boxes": [{ created_at: "2026-12-07T03:50:00Z", conclusion: "success", event: "schedule" }] };
  eq(await mod.runStarter(e, { now: at("2026-12-07T06:30:00Z") }), [], "runs GitHub started are left alone");
  eq(kv.store.get("start:weekly-audit.yml"), undefined, "a run still queued or running is looked at again (it can be cancelled)");
  github.wfRuns["weekly-audit"][0].conclusion = "success";
  eq(await mod.runStarter(e, { now: at("2026-12-07T06:40:00Z") }), [], "a finished run is left alone");
  eq(JSON.parse(kv.store.get("start:weekly-audit.yml")).done, "ran", "the slot is marked as run");
  // a cancelled run does not count; a refused dispatch is retried START_TRIES times, then left
  const kv2 = fakeKV(), e2 = { ...apiEnv, ACE_KV: kv2 };
  github.wfRuns = { "daily-boxes": [{ created_at: "2026-12-08T03:45:00Z", conclusion: "cancelled" }] };
  github.wfDispatchStatus = 403; github.wfDispatches = [];
  for (let i = 0; i < mod.START_TRIES + 2; i++) await mod.runStarter(e2, { now: at("2026-12-08T05:00:00Z") + i * 600000 });
  eq(github.wfDispatches.length, mod.START_TRIES, "a refused dispatch is tried START_TRIES times per slot");
  eq(kv2.store.get("start:last"), undefined, "nothing recorded as started");
  github.wfDispatchStatus = 204;
  // GitHub unreachable: counted as a try, nothing thrown
  github.wfRunsStatus = 500; github.wfDispatches = [];
  eq(await mod.runStarter({ ...apiEnv, ACE_KV: fakeKV() }, { now: at("2026-12-09T05:00:00Z") }), [], "listing failure starts nothing");
  eq(github.wfDispatches.length, 0, "no dispatch without a run list");
  github.wfRunsStatus = 200;
  // A weekly preview (a manual run with fixes or submits off) does not stand in for the slot: the catch-up starts
  github.wfRuns = { "daily-boxes": [{ created_at: "2026-12-14T03:50:00Z", conclusion: "success", event: "schedule" }], "weekly-audit": [{ created_at: "2026-12-14T05:40:00Z", conclusion: "success", event: "workflow_dispatch", display_title: "Weekly commission audit (preview)" }] };
  github.wfDispatches = [];
  const kv3 = fakeKV(), e3 = { ...apiEnv, ACE_KV: kv3 };
  eq(await mod.runStarter(e3, { now: at("2026-12-14T06:20:00Z") }), ["weekly-audit.yml"], "a manual preview run does not cover the slot");
  ok(mod.coversSlot({ event: "workflow_dispatch", display_title: "Weekly commission audit (catch-up)" }) && mod.coversSlot({ event: "schedule" }), "catch-up and scheduled runs cover a slot");
  // A pending catch-up is left alone. Contract changed (defect 3): a catch-up that is cancelled (or fails)
  // does not cover the slot (as tools/schedule_guard.py), so it is dispatched again, at most START_TRIES
  // dispatches per slot, and then dead-lettered with the reason, shown by /api/status.
  const wk = github.wfRuns["weekly-audit"];
  wk.push({ id: 61, created_at: "2026-12-14T06:20:05Z", conclusion: null, event: "workflow_dispatch", display_title: "Weekly commission audit (catch-up)" });
  eq(await mod.runStarter(e3, { now: at("2026-12-14T06:30:00Z") }), [], "a pending catch-up is left alone");
  eq(JSON.parse(kv3.store.get("start:weekly-audit.yml")).done, "started", "the slot is started");
  wk.at(-1).conclusion = "cancelled";
  eq(await mod.runStarter(e3, { now: at("2026-12-14T06:40:00Z") }), ["weekly-audit.yml"], "a cancelled catch-up is dispatched again");
  for (let i = 1; i < 12; i++) {
    wk.unshift({ id: 61 + i, created_at: new Date(at("2026-12-14T06:40:00Z") + (i - 1) * 600000 + 5000).toISOString(), conclusion: "cancelled", event: "workflow_dispatch", display_title: "Weekly commission audit (catch-up)" });
    await mod.runStarter(e3, { now: at("2026-12-14T06:40:00Z") + i * 600000 });
  }
  eq(github.wfDispatches.length, mod.START_TRIES, "at most START_TRIES dispatches per slot");
  ok(/cancelled/.test(JSON.parse(kv3.store.get("start:weekly-audit.yml")).gave_up || ""), "then the slot is dead-lettered with the reason");
  // ... and a catch-up that finished is never dispatched again
  const kv4 = fakeKV(), e4 = { ...apiEnv, ACE_KV: kv4 };
  github.wfRuns = { "daily-boxes": [{ created_at: "2026-12-14T03:50:00Z", conclusion: "success", event: "schedule" }], "weekly-audit": [] }; github.wfDispatches = [];
  eq(await mod.runStarter(e4, { now: at("2026-12-14T06:20:00Z") }), ["weekly-audit.yml"], "started");
  eq(await mod.runStarter(e4, { now: at("2026-12-14T06:30:00Z") }), [], "not listed yet: no second dispatch");
  github.wfRuns["weekly-audit"].push({ created_at: "2026-12-14T06:20:05Z", conclusion: "success", event: "workflow_dispatch", display_title: "Weekly commission audit (catch-up)" });
  eq(await mod.runStarter(e4, { now: at("2026-12-14T06:40:00Z") }), [], "a finished catch-up is left alone");
  eq(github.wfDispatches.length, 1, "dispatched once");
  // GitHub's own run was cancelled, so a catch-up is started, once
  const kv5 = fakeKV(), e5 = { ...apiEnv, ACE_KV: kv5 };
  github.wfRuns = { "daily-boxes": [{ created_at: "2026-12-14T03:50:00Z", conclusion: "success", event: "schedule" }], "weekly-audit": [{ created_at: "2026-12-14T05:40:00Z", conclusion: "cancelled", event: "schedule" }] }; github.wfDispatches = [];
  eq(await mod.runStarter(e5, { now: at("2026-12-14T06:20:00Z") }), ["weekly-audit.yml"], "a cancelled scheduled run gets a catch-up");
  eq(await mod.runStarter(e5, { now: at("2026-12-14T06:30:00Z") }), [], "no second dispatch");
  eq(github.wfDispatches.length, 1, "dispatched once despite the older cancelled run");
  // Sweep 4: the owner's full manual run (dashboard "Run the engine", no inputs) covers the slot: no catch-up
  for (const [title, conclusion] of [["Weekly commission audit", null], ["Weekly commission audit", "success"]]) {
    github.wfRuns = { "daily-boxes": [{ created_at: "2026-12-14T03:50:00Z", conclusion: "success", event: "workflow_dispatch", display_title: "Daily product box refresh" }], "weekly-audit": [{ created_at: "2026-12-14T05:30:00Z", conclusion, event: "workflow_dispatch", display_title: title }] };
    github.wfDispatches = [];
    eq(await mod.runStarter({ ...apiEnv, ACE_KV: fakeKV() }, { now: at("2026-12-14T06:20:00Z") }), [], "a full manual run covers the slot");
    eq(github.wfDispatches.length, 0, "no duplicate catch-up after a full manual run");
  }
  ok(!mod.coversSlot({ event: "workflow_dispatch", conclusion: "cancelled", display_title: "Weekly commission audit" }), "a cancelled run never covers");
  github.wfRuns = {}; github.wfDispatches = [];
  // without GitHub access the gateway never calls GitHub for this
  const before = github.calls.length;
  eq(await mod.runStarter({ ...apiEnv, GITHUB_TOKEN: "" }, { now: at("2026-12-09T05:00:00Z") }), [], "no token, no catch-up");
  eq(github.calls.length, before, "no GitHub call without a token");
}

// ---------------------------------------------------------------- a run with nothing to purge keeps the last purge's time
{
  const kv = fakeKV(), e = { ...apiEnv, ACE_KV: kv };
  await kv.put("purge:last", JSON.stringify({ checked: "2026-12-01T13:20:00.000Z", purged: 29, fresh: 8, stale: [] }));
  await kv.put("purge:done", JSON.stringify({}));
  github.queue = { entries: [] };
  const r = await mod.runPurge(e, { now: Date.parse("2026-12-01T20:10:00Z"), sleep });
  eq([r.checked, r.purged_at, r.purged], ["2026-12-01T20:10:00.000Z", "2026-12-01T13:20:00.000Z", 29], "an idle run keeps when pages were last cleared");
  const r2 = await mod.runPurge(e, { now: Date.parse("2026-12-01T20:20:00Z"), sleep });
  eq([r2.checked, r2.purged_at], ["2026-12-01T20:20:00.000Z", "2026-12-01T13:20:00.000Z"], "and keeps it across idle runs");
}

// ---------------------------------------------------------------- runs whose work the schedule guard skipped
{
  github.jobs = { 11: [{ name: "guard", conclusion: "success" }, { name: "audit", conclusion: "skipped" }],
                  12: [{ name: "guard", conclusion: "success" }, { name: "refresh", conclusion: "success" }] };
  github.jobCalls = 0;
  const runs = [
    { workflow: "weekly", event: "schedule", status: "completed", conclusion: "success", id: 11 },
    { workflow: "daily", event: "schedule", status: "completed", conclusion: "success", id: 12 },
    { workflow: "weekly", event: "workflow_dispatch", status: "completed", conclusion: "success", id: 13 },
    { workflow: "control", event: "workflow_dispatch", status: "completed", conclusion: "success", id: 14 },
    { workflow: "daily", event: "schedule", status: "in_progress", conclusion: null, id: 15 },
  ];
  await mod.markSkipped(apiEnv, runs);
  eq(runs.map(r => Boolean(r.skipped_work)), [true, false, false, false, false], "only a scheduled run whose work job was skipped is marked");
  eq(github.jobCalls, 2, "jobs are read only for finished, successful scheduled weekly/daily runs");
  const many = Array.from({ length: 9 }, (_, i) => ({ workflow: "daily", event: "schedule", status: "completed", conclusion: "success", id: 100 + i }));
  github.jobCalls = 0;
  await mod.markSkipped(apiEnv, many);
  eq(github.jobCalls, mod.SKIP_CHECKS, "at most SKIP_CHECKS GitHub calls per status request");
}

// Sweep 8: a weekly preview (fixes or submits off) is never the last full run on the dashboard
{
  github.extraRuns = [
    { path: ".github/workflows/weekly-audit.yml", display_title: "Weekly commission audit (preview)", status: "completed", conclusion: "success", event: "workflow_dispatch", id: 21, created_at: "2026-12-01T09:00:00Z", updated_at: "2026-12-01T09:20:00Z", html_url: "https://github.com/o/r/actions/runs/21" },
    { path: ".github/workflows/weekly-audit.yml", display_title: "Weekly commission audit (catch-up)", status: "completed", conclusion: "failure", event: "workflow_dispatch", id: 22, created_at: "2026-11-30T06:20:00Z", updated_at: "2026-11-30T06:40:00Z", html_url: "https://github.com/o/r/actions/runs/22" },
  ];
  const b = await (await api("/api/status", { headers: signed })).json();
  const weekly = b.runs.filter(r => r.workflow === "weekly");
  eq(weekly.map(r => [r.name, Boolean(r.preview), Boolean(r.skipped_work)]), [
    ["Weekly commission audit (preview)", true, true],
    ["Weekly commission audit (catch-up)", false, false],
    ["Weekly commission audit", false, false],
  ], "a weekly preview is marked preview and skipped_work; full runs are not");
  // the dashboard's lastWorkflowRun (ace/dashboard/app.js) skips skipped_work runs
  const lastFull = b.runs.find(r => r.workflow === "weekly" && r.status === "completed" && !r.skipped_work);
  eq(lastFull && lastFull.conclusion, "failure", "so the failed catch-up, not the preview, is read as the last full run");
  github.extraRuns = [];
}

// ---------------------------------------------------------------- P6 hardening: budget, success flag, caching, crowding, idle KV, origin cache
{
  // 1. Cloudflare HTTP 200 with {success: false} must NOT settle an entry as purged.
  const kvP6 = fakeKV(), eP6 = { ...apiEnv, ACE_KV: kvP6 };
  github.queue = { entries: [{ url: "https://example.com/soft-fail/", expect: "data-ace-box", saved: iso(T + 8 * hour), run: "sf", zone: "z-sf" }] };
  site.pages["https://example.com/soft-fail/"] = () => "<p>old</p>";
  cloudflare.softFail = true;
  let r = await mod.runPurge(eP6, { now: T + 8.1 * hour, sleep });
  eq([r.purged, r.fresh, r.stale], [0, 0, ["https://example.com/soft-fail/"]], "HTTP 200 with success:false is treated as refused");
  ok(!kvP6.store.get("purge:done")?.includes("soft-fail"), "soft-fail is not settled");
  cloudflare.softFail = false;

  // 2. Origin page cache header on persistently stale page surfaces diagnostic hint.
  site.headers = { "https://example.com/soft-fail/": { "x-seraph-accel-cache": "hit" } };
  r = await mod.runPurge(eP6, { now: T + 8.2 * hour, sleep });
  ok(/Origin page cache detected on example\.com/.test(r.error || ""), "origin page cache header is reported when stale");
  site.headers = {};

  // 3. Subrequest budget defers overflow entries cleanly without miscounting them as refusals.
  const kvBud = fakeKV(), eBud = { ...apiEnv, ACE_KV: kvBud };
  github.queue = { entries: [
    { url: "https://example.com/b1/", expect: "", saved: iso(T + 8.3 * hour), run: "bud", zone: "z-1" },
    { url: "https://other.org/b2/", expect: "", saved: iso(T + 8.3 * hour + 1000), run: "bud", zone: "z-2" },
    { url: "https://example.com/b3/", expect: "", saved: iso(T + 8.3 * hour + 2000), run: "bud", zone: "z-3" },
  ] };
  for (const x of github.queue.entries) site.pages[x.url] = () => "<p>ok</p>";
  r = await mod.runPurge(eBud, { now: T + 8.4 * hour, sleep, budget: 3 }); // 1 queue + 2 purges -> 3rd zone deferred
  eq([r.purged, r.pending, r.stale.length], [2, 1, 0], "tight subrequest budget defers remaining zones without false refusals");
  eq(JSON.parse(kvBud.store.get("purge:retry") || "{}"), {}, "deferred entries are never counted as refusals");

  // 4. Idle runs within an hour skip redundant purge:last KV writes.
  const kvIdle = fakeKV(), eIdle = { ...apiEnv, ACE_KV: kvIdle };
  await kvIdle.put("purge:last", JSON.stringify({ checked: "2026-12-01T10:00:00.000Z", purged: 2, fresh: 2, stale: [], pending: 0 }));
  github.queue = { entries: [] };
  kvIdle.puts.length = 0;
  await mod.runPurge(eIdle, { now: Date.parse("2026-12-01T10:10:00Z"), sleep });
  eq(kvIdle.puts.filter(p => p.key === "purge:last").length, 0, "idle tick within 1h skips redundant purge:last KV write");
  await mod.runPurge(eIdle, { now: Date.parse("2026-12-01T11:05:00Z"), sleep });
  eq(kvIdle.puts.filter(p => p.key === "purge:last").length, 1, "idle tick after 1h refreshes purge:last heartbeat");

  // 5. markSkipped caches completed run job verdicts across repeated /api/status calls.
  const kvSkip = fakeKV(), eSkip = { ...apiEnv, ACE_KV: kvSkip };
  github.jobs[901] = [{ name: "guard", conclusion: "success" }, { name: "audit", conclusion: "skipped" }];
  github.jobCalls = 0;
  const once = [{ workflow: "weekly", event: "schedule", status: "completed", conclusion: "success", id: 901 }];
  await mod.markSkipped(eSkip, once);
  const twice = [{ workflow: "weekly", event: "schedule", status: "completed", conclusion: "success", id: 901 }];
  await mod.markSkipped(eSkip, twice);
  eq([once[0].skipped_work, twice[0].skipped_work, github.jobCalls], [true, true, 1], "markSkipped caches completed run verdicts");

  // 6. Crowded /actions/runs?per_page=20 recovers missing daily/weekly workflows directly.
  github.extraRuns = Array.from({ length: 20 }, (_, i) => ({
    path: ".github/workflows/tests.yml", display_title: "Tests", status: "completed", conclusion: "success",
    id: 500 + i, created_at: `2026-12-01T12:${String(59 - i).padStart(2, "0")}:00Z`, updated_at: "2026-12-01T13:00:00Z",
    html_url: `https://github.com/o/r/actions/runs/${500 + i}`,
  }));
  github.wfRuns = {
    "daily-boxes": [{ path: ".github/workflows/daily-boxes.yml", display_title: "Daily product box refresh", status: "completed", conclusion: "success", id: 777, created_at: "2026-12-01T03:45:00Z", updated_at: "2026-12-01T04:00:00Z", html_url: "https://github.com/o/r/actions/runs/777" }],
  };
  const crowded = await (await api("/api/status", { headers: signed })).json();
  ok(crowded.runs.some(x => x.workflow === "daily" && x.id === 777), "missing daily workflow recovered when 20+ test runs crowd /actions/runs");
  github.extraRuns = []; github.wfRuns = {};

  // 7. runStarter honors GITHUB_BRANCH.
  const kvBr = fakeKV(), eBr = { ...apiEnv, ACE_KV: kvBr, GITHUB_BRANCH: "release" };
  github.wfDispatches = [];
  await mod.runStarter(eBr, { now: Date.parse("2026-12-01T04:45:00Z") });
  eq(github.wfDispatches[0]?.body?.ref, "release", "runStarter dispatches configured GITHUB_BRANCH");
}


// ---------------------------------------------------------------- P9 regressions (dispatch audit, 2026-12-11)
{
  const pause = ms => new Promise(r => setTimeout(r, ms));
  // KV with real latency, as Cloudflare's: concurrent requests interleave between a read and a write
  const slowKV = (ms = 15) => {
    const k = fakeKV();
    return { ...k, async get(key, type) { await pause(ms); return k.get(key, type); }, async put(key, v, o) { await pause(ms); return k.put(key, v, o); } };
  };

  // Defect 1: a double click is one dispatch; the repeat gets the first one's dispatch record
  {
    const e = { ...apiEnv, ACE_KV: slowKV() };
    github.dispatches = [];
    const page = "https://example.com/p9-double-click/";
    const rs = await Promise.all([post({ action: "rebuild-box", url: page }, { e, email: "p9a@example.com" }), post({ action: "rebuild-box", url: page }, { e, email: "p9a@example.com" })]);
    const bs = await Promise.all(rs.map(r => r.json()));
    eq(rs.map(r => r.status), [202, 202], "P9 defect 1: both clicks are answered");
    eq(github.dispatches.length, 1, "P9 defect 1: a double click on rebuild-box dispatches once");
    // either click may win (they race through the sign-in check): one is the dispatch, the other its repeat
    eq([bs.map(b => b.duplicate).sort(), bs[0].dispatch.key === bs[1].dispatch.key, bs[0].dispatch.at === bs[1].dispatch.at, bs.map(b => b.dispatch.state)], [[false, true], true, true, ["dispatched", "dispatched"]], "P9 defect 1: the repeat gets the original dispatch record");
    // the same request a moment later, from another isolate (a fresh module, the same KV): still one dispatch
    fs.copyFileSync(path.join(dir, "worker.mjs"), path.join(dir, "worker2.mjs"));
    const other = (await import(pathToFileURL(path.join(dir, "worker2.mjs")).href)).default;
    const r2 = await other.fetch(new Request(GATE + "/api/action", { method: "POST", body: JSON.stringify({ action: "rebuild-box", url: page.replace("://", "://www.") }),
      headers: { ...(await signedAs("p9b@example.com")), "Content-Type": "application/json", "X-Ace-Action": "1", Origin: GATE } }), e);
    const b2 = await r2.json();
    eq([r2.status, b2.duplicate, b2.dispatch.key, github.dispatches.length], [202, true, bs[0].dispatch.key, 1], "P9 defect 1: the KV record, written before the dispatch, stops another isolate's repeat");
    // and /api/status shows the dispatch
    const st = await (await api("/api/status", { headers: signed, e })).json();
    eq([st.dispatches.length, st.dispatches[0].action, st.dispatches[0].key, st.dispatches[0].state], [1, "rebuild-box", bs[0].dispatch.key, "dispatched"], "P9 defect 1: /api/status lists the dispatch");
    ok(!JSON.stringify(st.dispatches).includes("@example.com"), "P9 defect 1: no email in the dispatch record");
  }
  // Defect 1: a burst of 12 identical requests is one dispatch; 12 distinct ones stop at RATE_MAX
  {
    const e = { ...apiEnv, ACE_KV: slowKV() };
    github.dispatches = [];
    let rs = await Promise.all(Array.from({ length: 12 }, () => post({ action: "undo-change", url: "https://example.com/p9-burst/" }, { e, email: "p9c@example.com" })));
    eq([rs.every(r => r.status === 202), github.dispatches.length], [true, 1], "P9 defect 1: 12 identical concurrent requests dispatch once");
    github.dispatches = [];
    rs = await Promise.all(Array.from({ length: 12 }, (_, i) => post({ action: "plan-new" }, { e, email: "p9d@example.com", headers: { "Idempotency-Key": `p9-burst-${i}` } })));
    const codes = rs.map(r => r.status);
    eq([github.dispatches.length, codes.filter(c => c === 202).length, codes.filter(c => c === 429).length], [mod.RATE_MAX, mod.RATE_MAX, 12 - mod.RATE_MAX], "P9 defect 1: a concurrent burst never passes RATE_MAX");
    // a client's key reused for another request is refused, not dispatched
    const again = await post({ action: "refresh-boxes" }, { e, email: "p9d2@example.com", headers: { "Idempotency-Key": "p9-key-reuse" } });
    const reuse = await post({ action: "run-weekly" }, { e, email: "p9d2@example.com", headers: { "Idempotency-Key": "p9-key-reuse" } });
    eq([again.status, reuse.status], [202, 422], "P9 defect 1: an Idempotency-Key names one request");
    eq((await post({ action: "run-weekly" }, { e, email: "p9d2@example.com", headers: { "Idempotency-Key": "bad key!" } })).status, 400, "P9 defect 1: a malformed Idempotency-Key is refused");
    // a refused dispatch (a definite 4xx answer) is not remembered: the retry dispatches. A 5xx or a timeout
    // is not a refusal: it is reconciled first (the P10 block below)
    github.dispatchStatus = 403;
    eq((await post({ action: "resubmit-page", url: "https://example.com/p9-retry/" }, { e, email: "p9e@example.com" })).status, 502, "P9 defect 1: a refused dispatch is a 502");
    github.dispatchStatus = 204;
    const n = github.dispatches.length;
    eq((await post({ action: "resubmit-page", url: "https://example.com/p9-retry/" }, { e, email: "p9e@example.com" })).status, 202, "P9 defect 1: and its retry is dispatched");
    eq(github.dispatches.length, n + 1, "P9 defect 1: once");
  }

  // Defect 3: a failed run does not cover the slot; a catch-up that dies is dispatched again; a give-up is shown
  {
    const at = x => Date.parse(x);
    const slot = "2026-12-10T03:41:00Z", T0 = at("2026-12-10T05:41:00Z");
    // A: GitHub's own run of the slot failed: a catch-up is dispatched (it was marked "ran" before)
    let kvA = fakeKV(), eA = { ...apiEnv, ACE_KV: kvA };
    github.wfDispatches = []; github.wfRunsStatus = 200; github.wfDispatchStatus = 204;
    github.wfRuns = { "daily-boxes": [{ id: 1, created_at: "2026-12-10T03:42:00Z", status: "completed", conclusion: "failure", event: "schedule", display_title: "Daily product box refresh" }], "weekly-audit": [] };
    eq(await mod.runStarter(eA, { now: T0 }), ["daily-boxes.yml"], "P9 defect 3: a failed scheduled run gets a catch-up");
    // B: that catch-up dies: looked at again after START_RECHECK_MS and dispatched again
    github.wfRuns["daily-boxes"].unshift({ id: 2, created_at: "2026-12-10T05:41:05Z", status: "completed", conclusion: "failure", event: "workflow_dispatch", display_title: "Daily product box refresh (catch-up)" });
    eq(await mod.runStarter(eA, { now: T0 + 600000 }), [], "P9 defect 3: not looked at again before START_RECHECK_MS");
    eq(await mod.runStarter(eA, { now: T0 + mod.START_RECHECK_MS }), ["daily-boxes.yml"], "P9 defect 3: a failed catch-up is dispatched again");
    eq(JSON.parse(kvA.store.get("start:daily-boxes.yml")).retry_of, "the catch-up run 2 ended failure", "P9 defect 3: found by its run, with why");
    // the retry succeeds: the slot is done
    github.wfRuns["daily-boxes"].unshift({ id: 3, created_at: new Date(T0 + mod.START_RECHECK_MS + 5000).toISOString(), status: "completed", conclusion: "success", event: "workflow_dispatch", display_title: "Daily product box refresh (catch-up)" });
    eq(await mod.runStarter(eA, { now: T0 + 2 * mod.START_RECHECK_MS }), [], "P9 defect 3: a successful catch-up is left alone");
    eq(JSON.parse(kvA.store.get("start:daily-boxes.yml")), { slot: new Date(at(slot)).toISOString(), done: "ran", run_id: 3 }, "P9 defect 3: and the slot is done by that run");
    eq(github.wfDispatches.length, 2, "P9 defect 3: two dispatches in all");
    // a dispatched catch-up that never shows up as a run is dispatched again after START_TIMEOUT_MS
    const kvT = fakeKV(), eT = { ...apiEnv, ACE_KV: kvT };
    github.wfRuns = { "daily-boxes": [], "weekly-audit": [] }; github.wfDispatches = [];
    await mod.runStarter(eT, { now: T0 });
    eq(await mod.runStarter(eT, { now: T0 + mod.START_RECHECK_MS }), [], "P9 defect 3: not listed yet: waited for");
    eq(await mod.runStarter(eT, { now: T0 + mod.START_TIMEOUT_MS }), ["daily-boxes.yml"], "P9 defect 3: a catch-up lost on the way is dispatched again");
    // C: refused dispatches: bounded, then dead-lettered and shown by /api/status
    const kvC = fakeKV(), eC = { ...apiEnv, ACE_KV: kvC };
    github.wfDispatchStatus = 500; github.wfDispatches = [];
    for (let i = 0; i < mod.START_TRIES + 3; i++) await mod.runStarter(eC, { now: T0 + i * 600000 });
    eq(github.wfDispatches.length, mod.START_TRIES, "P9 defect 3: refused dispatches are bounded");
    github.wfDispatchStatus = 204;
    const st = await (await api("/api/status", { headers: signed, e: eC })).json();
    eq(st.catch_up_failed.map(x => [x.workflow, x.slot, x.tries]), [["daily-boxes.yml", new Date(at(slot)).toISOString(), mod.START_TRIES]], "P9 defect 3: the give-up is shown by /api/status");
    ok(/HTTP 500/.test(st.catch_up_failed[0].reason), "P9 defect 3: with the reason");
    // an unreadable KV state never starts the slot again
    const kvR = fakeKV(), eR = { ...apiEnv, ACE_KV: kvR };
    await mod.runStarter(eR, { now: T0 });
    github.wfDispatches = [];
    const flaky = { ...kvR, async get(key, type) { if (key.startsWith("start:")) throw new Error("KV 5xx"); return kvR.get(key, type); } };
    for (let i = 1; i < 4; i++) await mod.runStarter({ ...apiEnv, ACE_KV: flaky }, { now: T0 + i * mod.START_TIMEOUT_MS });
    eq(github.wfDispatches.length, 0, "P9 defect 5: a failed read of a slot's state starts nothing");
    github.wfRuns = {}; github.wfDispatches = [];
  }

  // Defect 4: an entry is settled only once its check passes; a page that stays stale is retried, then dead-lettered
  {
    const kvP = fakeKV(), eP = { ...apiEnv, ACE_KV: kvP };
    const t0 = Date.parse("2026-12-11T10:00:00Z");
    const stuck = { url: "https://example.com/p9-stale/", expect: "data-ace-box", saved: "2026-12-11T09:55:00Z", run: "control-2026-12-11-99", zone: "z-p9" };
    github.queue = { entries: [stuck] };
    site.pages[stuck.url] = () => "<p>old copy, no box</p>";
    let r = await mod.runPurge(eP, { now: t0, sleep });
    eq([r.purged, r.fresh, r.stale], [1, 0, [stuck.url]], "P9 defect 4: purged, still stale");
    ok(!JSON.parse(kvP.store.get("purge:done"))[`${stuck.url}|${stuck.saved}`], "P9 defect 4: a page whose check failed is not settled");
    const fresh2 = { url: "https://example.com/p9-ok/", expect: "", saved: "2026-12-11T10:05:00Z", run: "control-2026-12-11-100", zone: "z-p9" };
    github.queue.entries.push(fresh2); site.pages[fresh2.url] = () => "<p>ok</p>";
    r = await mod.runPurge(eP, { now: t0 + 600000, sleep });
    eq([r.purged, r.fresh, r.stale], [2, 1, [stuck.url]], "P9 defect 4: the stale page is purged and checked again on the next run");
    for (let i = 2; i < mod.PURGE_VERIFY_TRIES; i++) r = await mod.runPurge(eP, { now: t0 + (i + 1) * 600000, sleep });
    eq([r.dead_letter, r.dead], [1, [stuck.url]], "P9 defect 4: after PURGE_VERIFY_TRIES failed runs it is dead-lettered, with a count");
    const purgesNow = cloudflare.purges.length;
    r = await mod.runPurge(eP, { now: t0 + 10 * 600000, sleep });
    eq([cloudflare.purges.length, r.dead_letter], [purgesNow, 1], "P9 defect 4: and not tried again, still counted");
    const st = await (await api("/api/status", { headers: signed, e: eP })).json();
    eq([st.purge.dead_letter, st.purge.dead], [1, [stuck.url]], "P9 defect 4: /api/status shows the dead letter");
    // a page that goes fresh on a later run settles then
    const kvQ = fakeKV(), eQ = { ...apiEnv, ACE_KV: kvQ };
    let purgesOf = 0;
    const late = { url: "https://example.com/p9-late/", expect: "data-ace-box", saved: "2026-12-11T09:56:00Z", run: "x", zone: "z-p9" };
    github.queue = { entries: [late] };
    site.pages[late.url] = () => (++purgesOf > mod.PURGE_TRIES ? boxed : "<p>old</p>");
    await mod.runPurge(eQ, { now: t0, sleep });
    r = await mod.runPurge(eQ, { now: t0 + 600000, sleep });
    eq([r.fresh, r.stale, JSON.parse(kvQ.store.get("purge:done"))[`${late.url}|${late.saved}`]], [1, [], new Date(t0 + 600000).toISOString()], "P9 defect 4: settled once a check passes");
  }

  // Defect 5: a failed read of the purge progress never overwrites it
  {
    const kvF = fakeKV(); let failGet = null;
    const flaky = { ...kvF, async get(key, type) { if (key === failGet) throw new Error("KV 5xx"); return kvF.get(key, type); } };
    const eF = { ...apiEnv, ACE_KV: flaky };
    const t0 = Date.parse("2026-12-11T10:00:00Z");
    github.queue = { entries: Array.from({ length: 40 }, (_, i) => ({ url: `https://example.com/p9f${i}/`, expect: "", saved: `2026-12-11T09:${String(i).padStart(2, "0")}:00Z`, run: "w", zone: "z-f" })) };
    for (const x of github.queue.entries) site.pages[x.url] = () => "<p>ok</p>";
    await mod.runPurge(eF, { now: t0, sleep }); await mod.runPurge(eF, { now: t0 + 6e5, sleep });
    const doneBefore = kvF.store.get("purge:done"), purgesBefore = cloudflare.purges.length;
    eq(Object.keys(JSON.parse(doneBefore)).length, 40, "P9 defect 5: two runs settle the queue");
    for (const k of ["purge:done", "purge:retry", "purge:verify"]) {
      failGet = k;
      const r = await mod.runPurge(eF, { now: t0 + 12e5, sleep });
      ok(/Could not read the purge progress/.test(r.error || ""), `P9 defect 5: a failed read of ${k} is reported`);
    }
    failGet = null;
    eq([cloudflare.purges.length, kvF.store.get("purge:done")], [purgesBefore, doneBefore], "P9 defect 5: nothing re-purged, the progress kept");
    failGet = "purge:last";
    const lastBefore = kvF.store.get("purge:last");
    await mod.runPurge(eF, { now: t0 + 18e5, sleep });
    eq(kvF.store.get("purge:last"), lastBefore, "P9 defect 5: a record that could not be read is not overwritten");
    failGet = null;
  }

  // Defect 6: queued pages too old to purge are counted, not dropped silently
  {
    const kvE = fakeKV(), eE = { ...apiEnv, ACE_KV: kvE };
    const t0 = Date.parse("2026-12-11T10:00:00Z");
    github.queue = { entries: [
      { url: "https://example.com/p9-old1/", expect: "", saved: "2026-12-07T10:00:00Z", run: "o", zone: "z-e" },
      { url: "https://example.com/p9-old2/", expect: "", saved: "2026-12-06T10:00:00Z", run: "o", zone: "z-e" },
    ] };
    const r = await mod.runPurge(eE, { now: t0, sleep });
    eq([r.expired, r.pending], [2, 0], "P9 defect 6: expired entries are counted");
    eq((await (await api("/api/status", { headers: signed, e: eE })).json()).purge.expired, 2, "P9 defect 6: and shown by /api/status");
  }
  github.queue = { entries: [] };
}

// An unanswered dispatch is reconciled, never blindly retried (2026-12-13): a timeout or a 5xx may have
// started the run, so the record is held as "unknown" and a repeat looks for the run on GitHub first.
{
  const kvR = fakeKV(), e = { ...apiEnv, ACE_KV: kvR };
  const page = "https://example.com/p10-ambiguous/";
  const again = () => post({ action: "rebuild-box", url: page }, { e, email: "p10@example.com" });
  github.dispatches = []; github.controlRuns = []; github.dispatchThrow = true;
  let r = await again(), b = await r.json();
  eq([r.status, b.state, github.dispatches.length], [502, "unknown", 1], "P10: a dispatch with no answer is unknown, not failed");
  ok(!/Nothing was started/.test(b.error), "P10: an unknown dispatch never claims nothing started");
  github.dispatchThrow = false;
  // the run exists on GitHub: the repeat returns it and dispatches nothing
  github.controlRuns = [{ display_title: `Control: rebuild-box ${page}`, created_at: new Date().toISOString(), html_url: "https://github.com/o/r/actions/runs/77" }];
  r = await again(); b = await r.json();
  eq([r.status, b.duplicate, b.dispatch.state, b.dispatch.reconciled, b.dispatch.run_url, github.dispatches.length],
     [202, true, "dispatched", true, "https://github.com/o/r/actions/runs/77", 1], "P10: the repeat finds the run and does not dispatch again");
  // a second unknown: GitHub has no run yet and the grace period has not passed: wait, no dispatch
  const page2 = "https://example.com/p10-ambiguous-2/";
  const again2 = () => post({ action: "rebuild-box", url: page2 }, { e, email: "p10@example.com" });
  github.controlRuns = []; github.dispatchStatus = 502;
  r = await again2(); eq([r.status, (await r.json()).state], [502, "unknown"], "P10: a 5xx is unknown too");
  github.dispatchStatus = 204;
  r = await again2(); b = await r.json();
  eq([r.status, b.state, github.dispatches.length], [409, "unknown", 2], "P10: no run listed yet within the grace period: wait, no dispatch");
  // GitHub cannot be asked: no dispatch either
  github.controlRunsStatus = 500;
  r = await again2(); eq([r.status, github.dispatches.length], [503, 2], "P10: runs unreadable: nothing started again");
  github.controlRunsStatus = 200;
  // past the grace period with no run: GitHub never got it, so one new dispatch
  const idemKey = [...kvR.store.keys()].find(k => k.startsWith("idem:") && JSON.parse(kvR.store.get(k)).target === page2);
  const rec = JSON.parse(kvR.store.get(idemKey));
  await kvR.put(idemKey, JSON.stringify({ ...rec, at: new Date(Date.now() - mod.RECONCILE_GRACE_MS - 1000).toISOString() }));
  r = await again2(); b = await r.json();
  eq([r.status, b.duplicate, b.dispatch.state, github.dispatches.length], [202, false, "dispatched", 3], "P10: no run after the grace period: dispatched once more");
  r = await again2(); eq([(await r.json()).duplicate, github.dispatches.length], [true, 3], "P10: and that dispatch is not repeated");
  // a definite refusal is still "failed" and says nothing started
  github.dispatchStatus = 422;
  r = await post({ action: "rebuild-box", url: "https://example.com/p10-refused/" }, { e, email: "p10@example.com" }); b = await r.json();
  eq([r.status, b.state], [502, undefined], "P10: a 4xx refusal is not unknown");
  ok(/Nothing was started/.test(b.error), "P10: a refusal says nothing started");
  github.dispatchStatus = 204; github.controlRuns = [];
}

// P11 durable control: simulate serializable storage transactions and separate Worker requests.
// This does not claim to be a deployed Cloudflare integration test.
function durableHarness() {
  const map = new Map();
  let tail = Promise.resolve();
  const storage = {
    async get(k) { return structuredClone(map.get(k)); },
    async put(k, v) { map.set(k, structuredClone(v)); },
    async delete(k) { return map.delete(k); },
    async list({ prefix, startAfter, limit }) {
      return new Map([...map].filter(([k]) => k.startsWith(prefix) && (!startAfter || k > startAfter)).sort(([a],[b]) => a.localeCompare(b)).slice(0,limit));
    },
    transaction(fn) {
      const p = tail.then(async () => {
        const old = new Map(map);
        try { return await fn(storage); } catch(e) { map.clear(); for (const [k,v] of old) map.set(k,v); throw e; }
      });
      tail = p.catch(() => {});
      return p;
    },
  };
  return { storage, map };
}
{
  const { storage, map } = durableHarness();
  const e = { ...apiEnv, ACE_CONTROL_LEGACY_FOR_TESTS: "", ACE_KV: fakeKV() };
  let object;
  e.ACE_CONTROL = { idFromName: name => name, get: () => ({ fetch: req => object.fetch(req) }) };
  object = new mod.AceControl({ storage }, e);
  const opts = { e, email: "durable@example.com" };
  const page = "https://example.com/p11-control/";
  github.dispatches = []; github.controlRuns = []; github.dispatchStatus = 200;
  const replies = await Promise.all(Array.from({ length: 10 }, (_, i) =>
    post({ action: "rebuild-box", url: page }, { ...opts, ...idem("durable" + i) })));
  eq(github.dispatches.length, 1, "P11: ten independent client keys for one active action dispatch once");
  const jobs = await Promise.all(replies.map(r => r.json()));
  const first = jobs.find(x => x.ok && !x.duplicate);
  ok(Boolean(first?.dispatch?.job_id), "P11: unique job id");
  eq(first.dispatch.run_id, 987, "P11: GitHub's returned run id is retained");
  eq(github.dispatches[0].inputs.request_id, first.dispatch.job_id, "P11: run inputs carry only the opaque job id");
  // Object eviction/restart does not lose reservations.
  object = new mod.AceControl({ storage }, e);
  const old = await post({ action: "rebuild-box", url: page }, { ...opts, ...idem("after-restart") });
  eq((await old.json()).dispatch.job_id, first.dispatch.job_id, "P11: active job survives object restart");
  eq(github.dispatches.length, 1, "P11: no second dispatch after restart");
  // An unrelated action with the same title is NOT proof an ambiguous request was accepted.
  github.dispatchThrow = true;
  const unknownPage = "https://example.com/p11-unknown/";
  let rr = await post({ action: "remove-box", url: unknownPage }, opts), bb = await rr.json();
  eq([rr.status, bb.state], [409, "unknown"], "P11: ambiguous dispatch held");
  const jobId = bb.job_id, count = github.dispatches.length;
  github.dispatchThrow = false; github.dispatchStatus = 204;
  github.controlRuns = [{ display_title: "Control: remove-box " + unknownPage, id: 8, created_at: new Date().toISOString(), status: "queued" }];
  // Advance the persisted time far past the legacy grace period; no blind retry.
  const key = "job:" + jobId;
  map.set(key, { ...map.get(key), at: "2020-01-01T00:00:00Z", until: 0 });
  rr = await post({ action: "remove-box", url: unknownPage }, opts);
  eq([rr.status, github.dispatches.length], [409, count], "P11: absent exact run never authorizes another dispatch");
  github.controlRuns = [{ display_title: "Control: [job:" + jobId + "] remove-box " + unknownPage, id: 9, created_at: new Date().toISOString(), status: "queued", html_url: "https://github.com/o/r/actions/runs/9" }];
  rr = await post({ action: "remove-box", url: unknownPage }, opts); bb = await rr.json();
  eq([rr.status, bb.dispatch.run_id, github.dispatches.length], [202, 9, count], "P11: unique marker reconciles exactly");
  // Tasks are signed, same-origin, report-scoped and shared across sessions.
  const task = { url: page, report: "2026-12-13", regression: "", checked: true };
  const taskReq = (t, origin = GATE) => api("/api/tasks", { method: "POST", e, body: JSON.stringify(t), headers: { ...signed, Origin: origin, "Content-Type": "application/json", "X-Ace-Action": "1" } });
  eq((await taskReq(task, "https://evil.example")).status, 403, "P11: task CSRF refused");
  eq((await taskReq({ ...task, url: "https://evil.example/x" })).status, 400, "P11: unknown site task refused");
  eq((await taskReq(task)).status, 200, "P11: shared task committed");
  object = new mod.AceControl({ storage }, e);
  const shared = await (await api("/api/tasks?report=2026-12-13", { e, headers: await signedAs("second@example.com") })).json();
  eq(shared.tasks[page], { report: task.report, regression: "" }, "P11: another signed device sees the completion");
  eq((await (await api("/api/tasks?report=2026-12-14", { e, headers: signed })).json()).tasks, {}, "P11: old report completion never leaks into a new report");
  await taskReq({ ...task, checked: false });
  eq((await (await api("/api/tasks?report=2026-12-13", { e, headers: signed })).json()).tasks, {}, "P11: shared completion can be undone");
  const off = { ...e, ACE_CONTROL: undefined };
  eq((await post({ action: "rebuild-box", url: page }, { e: off })).status, 503, "P11: no durable store means read-only");
  github.dispatchStatus = 204; github.controlRuns = [];
}

ok(mod.shows("<b data-ace-box>", "data-ace-box") && mod.shows("<b>", "!data-ace-box") && !mod.shows("<b data-ace-box>", "!data-ace-box"), "marker present / absent");
console.log(`gateway control: ${checks} checks passed`);

fs.rmSync(dir, { recursive: true, force: true });
