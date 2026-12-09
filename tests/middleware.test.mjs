// Checks the dashboard's own sign-in (functions/_middleware.js) without Cloudflare: password mode,
// email-code (Access) mode with a locally made signing key, the locked default, and the cache headers.
// Run: node tests/middleware.test.mjs   (also run by tests/test_engine.py)
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const source = pathToFileURL(path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "functions", "_middleware.js")).href;
let loads = 0;
const fresh = () => import(`${source}?copy=${++loads}`);  // a new module, so the key cache starts empty

// Node 20+ has Web Crypto as a global, as Cloudflare does; older releases only export it.
if (!globalThis.crypto) globalThis.crypto = webcrypto;
const { subtle } = globalThis.crypto;
const gen = () => subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
const pair = await gen(), other = await gen();
const jwk = { ...(await subtle.exportKey("jwk", pair.publicKey)), kid: "k1" };
const b64u = b => Buffer.from(b).toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
async function sign(claims, { kid = "k1", alg = "RS256", key = pair.privateKey } = {}) {
  const h = b64u(JSON.stringify({ alg, kid, typ: "JWT" })), p = b64u(JSON.stringify(claims));
  const sig = await subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(`${h}.${p}`));
  return `${h}.${p}.${b64u(new Uint8Array(sig))}`;
}

const s = Math.floor(Date.now() / 1000);
const good = { iss: "https://team.cloudflareaccess.com", aud: ["aud123"], exp: s + 3600, iat: s, email: "owner@example.com" };
const access = { ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com", ACCESS_AUD: "aud123" };
const password = { DASHBOARD_PASSWORD: "right-password" };
const req = (headers = {}) => new Request("https://dashboard.example.pages.dev/data.json", { headers });
const basic = text => ({ Authorization: "Basic " + btoa(text) });
const jwt = token => ({ "Cf-Access-Jwt-Assertion": token });
let reached = 0;
const next = async () => { reached++; return new Response("DATA", { headers: { "Cache-Control": "public, max-age=999", "CDN-Cache-Control": "max-age=999", Expires: "Thu, 01 Jan 2099 00:00:00 GMT" } }); };

let certFetches = 0;
const keysServer = async () => { certFetches++; return new Response(JSON.stringify({ keys: [jwk] }), { headers: { "content-type": "application/json" } }); };
globalThis.fetch = keysServer;

let mw = await fresh();
const run = (request, env) => mw.onRequest({ request, env, next });
async function expect(name, request, env, status) {
  const before = reached;
  const r = await run(request, env);
  assert.equal(r.status, status, name);
  if (status === 200) {
    assert.equal(await r.text(), "DATA", name);
    assert.equal(r.headers.get("Cache-Control"), "private, no-store", name + ": cache");
    assert.equal(r.headers.get("Content-Security-Policy"), mw.CSP, name + ": content security policy");
    assert.equal(r.headers.get("X-Frame-Options"), "DENY", name + ": anti-framing");
    assert.match(r.headers.get("Permissions-Policy"), /geolocation=\(\)/, name + ": permissions");
    for (const h of ["CDN-Cache-Control", "Expires"]) assert.equal(r.headers.get(h), null, name + ": " + h);
  } else {
    assert.equal(reached, before, name + ": a refused request reached the dashboard");
    assert.equal(r.headers.get("Cache-Control"), "no-store", name + ": refusal cached");
    assert.equal(r.headers.get("Content-Security-Policy"), mw.CSP, name + ": content security policy");
  }
  return r;
}

// Locked by default.
await expect("nothing configured", req(basic("x:right-password")), {}, 503);

// Password mode: any user name, the exact password, a challenge otherwise.
await expect("right password", req(basic("anyone:right-password")), password, 200);
const challenged = await expect("no credentials", req(), password, 401);
assert.match(challenged.headers.get("WWW-Authenticate"), /^Basic realm=/);
await expect("wrong password", req(basic("anyone:wrong")), password, 401);
await expect("password with a colon", req(basic("u:right-password:extra")), password, 401);
await expect("no colon", req(basic("right-password")), password, 401);
await expect("not base64", req({ Authorization: "Basic %%%" }), password, 401);
await expect("bearer instead of basic", req({ Authorization: "Bearer right-password" }), password, 401);
await expect("colon in the password itself", req(basic("u:a:b")), { DASHBOARD_PASSWORD: "a:b" }, 200);

// With the email-code gateway configured, people never get a password box: no password sends them to
// the email-code page at the same path; the gateway's password still reads the dashboard.
const gw = { ...password, GATEWAY_URL: "https://gate.example.workers.dev/ignored/path?x=1" };
await expect("gateway: its password reads the dashboard", req(basic("gateway:right-password")), gw, 200);
for (const [name, url, to] of [
  ["visit without a password", "https://dashboard.example.pages.dev/data.json?v=2", "https://gate.example.workers.dev/data.json?v=2"],
  ["visit to the home page", "https://dashboard.example.pages.dev/", "https://gate.example.workers.dev/"],
  ["path that looks like another host", "https://dashboard.example.pages.dev//evil.example/x", "https://gate.example.workers.dev//evil.example/x"],
]) {
  const before = reached;
  const r = await run(new Request(url), gw);
  assert.equal(r.status, 302, name);
  assert.equal(r.headers.get("Location"), to, name);
  assert.equal(new URL(r.headers.get("Location")).host, "gate.example.workers.dev", name + ": stays on the gateway");
  assert.equal(r.headers.get("WWW-Authenticate"), null, name + ": no password box");
  assert.equal(reached, before, name + ": reached the dashboard");
}
{
  const r = await run(req({ ...basic("x:password-remembered-by-the-browser"), "Sec-Fetch-Mode": "navigate" }), gw);
  assert.equal(r.status, 302, "browser holding an old password");
  assert.equal(r.headers.get("Location"), "https://gate.example.workers.dev/data.json");
  const g = await run(req(basic("gateway:right-password")), gw);
  assert.equal(g.status, 200, "gateway unaffected");
}
for (const [name, request, status] of [
  ["gateway: wrong password", req(basic("gateway:old-password")), 401],
  ["gateway: write method", new Request("https://dashboard.example.pages.dev/data.json", { method: "POST" }), 405],
]) {
  const r = await expect(name, request, gw, status);
  assert.equal(r.headers.get("WWW-Authenticate"), null, name + ": no password box");
}
for (const bad of ["http://gate.example.workers.dev", "javascript:alert(1)", "not a url", "https://user:pw@gate.example.workers.dev"]) {
  const r = await expect("unsafe GATEWAY_URL " + bad, req(), { ...password, GATEWAY_URL: bad }, 401);
  assert.match(r.headers.get("WWW-Authenticate"), /^Basic/, "unsafe GATEWAY_URL falls back to the password box, never a redirect");
}

// Email-code mode: the signed Access token is required, and the password stops working.
const both = { ...access, ...password };
await expect("valid token (header)", req(jwt(await sign(good))), both, 200);
await expect("valid token (cookie)", req({ Cookie: `a=b; CF_Authorization=${await sign(good)}` }), both, 200);
await expect("no token", req(), both, 403);
await expect("password no longer enough", req(basic("x:right-password")), both, 403);
await expect("expired", req(jwt(await sign({ ...good, exp: s - 10 }))), both, 403);
await expect("expires this second", req(jwt(await sign({ ...good, exp: s }))), both, 403);
await expect("not yet valid", req(jwt(await sign({ ...good, nbf: s + 3600 }))), both, 403);
await expect("other application", req(jwt(await sign({ ...good, aud: ["other"] }))), both, 403);
await expect("other team", req(jwt(await sign({ ...good, iss: "https://evil.cloudflareaccess.com" }))), both, 403);
await expect("signed by another key", req(jwt(await sign(good, { key: other.privateKey }))), both, 403);
await expect("unknown key id", req(jwt(await sign(good, { kid: "k9" }))), both, 403);
const [h, , sig] = (await sign(good)).split(".");
await expect("tampered claims", req(jwt(`${h}.${b64u(JSON.stringify({ ...good, email: "x@example.com" }))}.${sig}`)), both, 403);
await expect("alg none", req(jwt(`${b64u(JSON.stringify({ alg: "none", kid: "k1" }))}.${b64u(JSON.stringify(good))}.`)), both, 403);
await expect("alg HS256", req(jwt(await sign(good, { alg: "HS256" }))), both, 403);
await expect("garbage", req(jwt("a.b.c")), both, 403);
await expect("JSON null header", req(jwt(`${b64u("null")}.${b64u("{}")}.AA`)), both, 403);
await expect("JSON null claims", req(jwt(`${b64u(JSON.stringify({ alg: "RS256", kid: "k1" }))}.${b64u("null")}.AA`)), both, 403);

// Half an Access configuration never falls back to the password.
await expect("team without application", req(basic("x:right-password")), { ACCESS_TEAM_DOMAIN: access.ACCESS_TEAM_DOMAIN, ...password }, 503);
await expect("application without team", req(basic("x:right-password")), { ACCESS_AUD: access.ACCESS_AUD, ...password }, 503);

// The team's keys are cached; unknown key ids may force at most one refetch a minute.
mw = await fresh();
certFetches = 0;
await expect("first sign-in fetches keys", req(jwt(await sign(good))), access, 200);
for (let i = 0; i < 20; i++) await expect("unknown kid " + i, req(jwt(await sign(good, { kid: "rnd" + i }))), access, 403);
await expect("cached keys still work", req(jwt(await sign(good))), access, 200);
assert.ok(certFetches <= 2, `keys fetched ${certFetches} times for 1 sign-in + 20 unknown key ids`);

// A broken or unreachable key server refuses rather than lets anyone in.
mw = await fresh();
globalThis.fetch = async () => new Response("<html>oops</html>", { status: 200 });
await expect("keys endpoint answers HTML", req(jwt(await sign(good))), access, 403);
mw = await fresh();
globalThis.fetch = async () => { throw new Error("network down"); };
await expect("keys endpoint unreachable", req(jwt(await sign(good))), access, 403);
mw = await fresh();
globalThis.fetch = async () => new Response(JSON.stringify({ keys: [{ kid: "k1", kty: "EC" }] }));
await expect("keys endpoint answers junk keys", req(jwt(await sign(good))), access, 403);
globalThis.fetch = keysServer;

// Caching: only the content-named script and style files may be kept (a year, by the browser alone);
// HTML and every JSON file are never stored, and nothing is served, cached or not, before the sign-in check.
mw = await fresh();
assert.match(mw.CSP, /script-src 'self';/);
assert.doesNotMatch(mw.CSP, /script-src[^;]*unsafe/, "no inline or eval script is allowed");
const IMM = "private, max-age=31536000, immutable", NO = "private, no-store";
const at = (p, headers = {}) => new Request("https://dashboard.example.pages.dev" + p, { headers });
const serve = (type, status = 200) => async () => { reached++; return new Response(status === 304 ? null : "ASSET", { status, headers: { "Content-Type": type, "Cache-Control": "public, max-age=999" } }); };
for (const [p, type, status, want] of [
  ["/app.0123abcd.js", "application/javascript", 200, IMM],
  ["/app.0123abcd.js", "text/javascript; charset=utf-8", 200, IMM],
  ["/app.89abcdef.css", "text/css; charset=utf-8", 200, IMM],
  ["/theme.0123abcd.js", "application/javascript", 200, IMM],
  ["/app.0123abcd.js", "text/html; charset=utf-8", 200, NO],  // a fallback page under an asset's name
  ["/app.0123abcd.css", "application/javascript", 200, NO],  // the wrong kind of file
  ["/app.0123abcd.js", "application/javascript", 404, NO],
  ["/app.0123abcd.js", "", 304, IMM],  // the browser's copy is still current
  ["/data.json", "", 304, NO],
  ["/app.js", "application/javascript", 200, NO],
  ["/app.css", "text/css", 200, NO],
  ["/app.0123ABCD.js", "application/javascript", 200, NO],
  ["/app.0123abc.js", "application/javascript", 200, NO],
  ["/app.0123abcd.js.map", "application/json", 200, NO],
  ["/x/app.0123abcd.js", "application/javascript", 200, NO],
  ["/other.0123abcd.js", "application/javascript", 200, NO],
  ["/data.json", "application/json", 200, NO],
  ["/data-pages.0123abcd.json", "application/json", 200, NO],
  ["/links.json", "application/json", 200, NO],
  ["/", "text/html", 200, NO],
  ["/index.html", "text/html", 200, NO],
  ["/manifest.webmanifest", "application/manifest+json", 200, NO],
  ["/icon-192.png", "image/png", 200, NO],
  ["/downloads/pages.csv", "text/csv", 200, NO],
]) {
  const r = await mw.onRequest({ request: at(p, basic("x:right-password")), env: password, next: serve(type, status) });
  assert.equal(r.headers.get("Cache-Control"), want, `${p} (${type}, ${status})`);
  assert.equal(r.headers.get("Content-Security-Policy"), mw.CSP, p + ": content security policy");
}
for (const [name, request, env, status] of [
  ["asset without a password", at("/app.0123abcd.js"), password, 401],
  ["asset with a wrong password", at("/app.0123abcd.js", basic("x:wrong")), password, 401],
  ["asset without a token", at("/app.0123abcd.js"), access, 403],
  ["asset with a forged token", at("/app.0123abcd.js", jwt(await sign(good, { key: other.privateKey }))), access, 403],
  ["asset without sign-in, gateway set", at("/theme.0123abcd.js"), gw, 302],
  ["asset, nothing configured", at("/app.89abcdef.css", basic("x:right-password")), {}, 503],
]) {
  const before = reached;
  const r = await mw.onRequest({ request, env, next: serve("application/javascript") });
  assert.equal(r.status, status, name);
  assert.equal(reached, before, name + ": reached the dashboard");
  assert.notEqual(await r.text(), "ASSET", name + ": served the asset");
  assert.equal(r.headers.get("Cache-Control"), "no-store", name + ": refusal cached");
}
{
  const r = await mw.onRequest({ request: at("/app.0123abcd.js", jwt(await sign(good))), env: access, next: serve("application/javascript") });
  assert.equal(r.status, 200, "signed in by email code");
  assert.equal(r.headers.get("Cache-Control"), IMM, "email code: the asset may be kept");
}

console.log("middleware: all checks passed");
