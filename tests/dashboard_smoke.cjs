// Loads a built dashboard in a real browser and fails on any script error, a page that never
// leaves "Loading…", or a card that drew its inline error instead of its content. Covers every
// view, a site page, the page drawer, the Ctrl+K palette and a work-queue tick, then the live
// controls twice: read-only (no /api, as on the Pages address) and signed in (a mocked /api/status
// and /api/action, as behind the gateway): confirm, cancel, post, progress, outcome and API errors.
// Every response is served with the Content-Security-Policy from the build's _headers file (a local
// server does not send it), so an inline script or an unlisted host shows up as an error here too.
// Run: node tests/dashboard_smoke.cjs <url>   (also run by tests/test_engine.py, tests/test_dashboard.py and CI)
const { chromium } = require('playwright');
(async () => {
  const base = process.argv[2];
  const b = await chromium.launch();
  const p = await b.newPage();
  const errors = [];
  const fail = msg => errors.push(msg);
  p.on('pageerror', e => fail(e.message));
  // A missing /api (the Pages address, a local server) is an expected state, not an error.
  p.on('console', m => { if (m.type() === 'error' && !/\/api\//.test((m.location() || {}).url || '')) fail(m.text()); });
  await p.route('https://api.github.com/**', r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"workflow_runs":[]}' }));
  const csp = await fetch(base + '/_headers').then(r => (r.ok ? r.text() : '')).then(t => (/^\s*Content-Security-Policy:\s*(.+)$/m.exec(t) || [])[1] || '').catch(() => '');
  if (csp) await p.route(base + '/**', async r => {
    const res = await r.fetch();
    await r.fulfill({ response: res, headers: { ...res.headers(), 'content-security-policy': csp } });
  });
  p.on('console', m => { if (/Content Security Policy/i.test(m.text())) fail('CSP: ' + m.text()); });
  // The whole dashboard data: data.json with the parts it names (loaded lazily by the page).
  const fullData = () => p.evaluate(async () => {
    const d = await fetch('data.json').then(r => r.json());
    const parts = {};
    for (const [k, f] of Object.entries(d.parts || {})) parts[k] = await fetch(f).then(r => r.json());
    const { leaders, site_detail: detail, ...rest } = parts;
    Object.assign(d, rest);
    if (leaders) (d.intelligence = d.intelligence || {}).leaders = leaders;
    if (detail) for (const s of d.sites || []) Object.assign(s, detail[s.domain] || {});
    return d;
  });
  const label = hash => (hash || '#/today').replace(/^#\//, '');
  const visit = async hash => {
    await p.goto('about:blank');  // a full load each time: a hash change alone would not start the page afresh
    await p.goto(base + '/' + hash);
    await p.waitForSelector('h1', { timeout: 15000 }).catch(() => fail(`no heading on ${label(hash)}`));
    // a view whose data is still loading says so on #view (aria-busy); wait for it to draw
    await p.waitForSelector('#view:not([aria-busy])', { timeout: 15000 }).catch(() => fail(`still loading on ${label(hash)}`));
    const h1 = await p.textContent('h1').catch(() => '');
    if (/loading/i.test(h1 || '')) fail(`stuck loading on ${label(hash)}`);
    const broken = await p.$$eval('.card.error', els => els.map(e => e.textContent.trim().slice(0, 160))).catch(() => []);
    broken.forEach(t => fail(`error card on ${label(hash)}: ${t}`));
    return h1;
  };
  const step = async (name, fn) => { try { await fn(); } catch (e) { fail(`${name}: ${e.message.split('\n')[0]}`); } };

  if ((await visit('')) !== 'Today') fail('the home view is not Today');
  for (const hash of ['#/overview', '#/money', '#/queue', '#/findings', '#/pages', '#/activity', '#/notes', '#/controls']) await visit(hash);
  const domains = await p.evaluate(() => fetch('data.json').then(r => r.json()).then(d => (d.sites || []).map(s => s.domain))).catch(() => []);
  if (domains.length) await visit('#/site/' + domains[0]);
  else fail('data.json lists no site');

  await step('drawer', async () => {
    await visit('#/pages');
    await p.click('tr.row[data-open] >> nth=0');
    await p.waitForSelector('#drawer:not([hidden]) h2', { timeout: 5000 });
    await p.waitForTimeout(300);  // lets the lazy links.json and queries.json fill in
    if (!(await p.$('#drawer .dr-body'))) fail('drawer: no detail body');
    await p.keyboard.press('Escape');
    if (!(await p.$eval('#drawer', e => e.hidden))) fail('drawer: Esc did not close it');
  });

  await step('palette', async () => {
    await visit('');
    await p.keyboard.press('Control+k');
    await p.waitForSelector('#palette:not([hidden])', { timeout: 3000 });
    const first = await p.$$eval('.pal-i', e => e.length);
    if (!first) fail('palette: no entries');
    await p.keyboard.type(domains[0] ? domains[0].split('.')[0] : 'overview');
    await p.waitForTimeout(100);
    if (!(await p.$$eval('.pal-i', e => e.length))) fail('palette: search found nothing');
    await p.keyboard.press('Escape');
    if (!(await p.$eval('#palette', e => e.hidden))) fail('palette: Esc did not close it');
  });

  await step('bounded queue and site filters', async () => {
    await visit('#/queue?show=all');
    if (await p.locator('tr.row[data-open]').count() > 50) fail('queue: more than 50 data rows rendered');
    if (domains.length) {
      await p.selectOption('#queue-filters select[name=site]', domains[0]);
      await p.click('#queue-filters button[type=submit]');
      await p.waitForFunction(d => document.querySelector('#queue-filters')?.dataset.renderSite === d, domains[0]);
      await p.waitForSelector('#queue-filters select[name=site]');
      const urls = await p.locator('tr.row[data-open]').evaluateAll(rows => rows.map(row => row.dataset.open));
      const x = await fullData(), si = x.sites.findIndex(s => s.domain === domains[0]);
      const valid = x.pages.filter(row => row[x.cols.indexOf('site')] === si).map(row => row[x.cols.indexOf('url')]);
      if (urls.some(u => !valid.includes(u))) fail('queue: site filter returned wrong site');
    }
  });

  await step('monetization scenario', async () => {
    await visit('#/money');
    if (!await p.$('#money-scenario')) return; // older snapshot
    await p.fill('#money-scenario input[name=amazonRate]', '12');
    const out = await p.textContent('#money-estimate');
    if (!out.includes('illustrative upside')) fail('money: calculator did not update');
    await p.fill('#money-scenario input[name=otherRate]', '100');
    if (!(await p.textContent('#money-estimate')).includes('valid assumptions')) fail('money: invalid combined rates accepted');
    await p.fill('#money-scenario input[name=otherRate]', '2');
    await p.setViewportSize({ width: 390, height: 844 });
    if (await p.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2)) fail('money: mobile viewport overflows');
    await p.setViewportSize({ width: 1280, height: 720 });
  });

  await step('queue tick', async () => {
    await visit('#/queue');
    const box = await p.$('input[data-done]');
    if (!box) return;  // every page in the queue is already handled: nothing to tick
    const before = await p.textContent('.card b');
    await box.click();
    await p.waitForTimeout(150);
    const after = await p.textContent('.card b');
    if (before === after) fail(`queue tick: the handled count stayed at "${before}"`);
  });

  await step('read-only without /api', async () => {
    await visit('');
    await p.waitForSelector('[data-ro-note]:not([hidden])', { timeout: 5000 }).catch(() => {});  // once /api/status has answered
    if (await p.$('[data-act]')) fail('read-only: an action button is shown without /api');
    const ro = await p.$$eval('[data-ro-note]:not([hidden])', e => e.map(x => x.textContent).join(' '));
    if (!/signed-in dashboard/.test(ro)) fail(`read-only: no note pointing at the signed-in dashboard (got "${ro.slice(0, 80)}")`);
  });

  // ---------- signed in: a mocked gateway API ----------
  const now = Date.now();
  let runs = [{ workflow: 'weekly', name: 'Weekly commission audit', status: 'completed', conclusion: 'success', created_at: new Date(now - 7200e3).toISOString(),
                updated_at: new Date(now - 3600e3).toISOString(), url: 'https://github.com/o/r/actions/runs/1', action: null, target: null }];
  let statusCode = 200, actionReply = null;
  const posts = [];
  await p.route('**/api/status', r => r.fulfill({ status: statusCode, contentType: 'application/json',
    body: JSON.stringify(statusCode === 200 ? { ok: true, user: 'owner@example.com', can_act: true, runs, purge: { checked: new Date(now - 600e3).toISOString(), purged: 3, fresh: 9, stale: [] } } : { ok: false, error: 'down' }) }));
  await p.route('**/api/action', async r => {
    const req = r.request();
    posts.push({ headers: req.headers(), body: JSON.parse(req.postData() || '{}') });
    const [code, body] = actionReply || [202, { ok: true, queued: posts.at(-1).body.action, url: posts.at(-1).body.url || null, runs_url: 'https://github.com/o/r/actions' }];
    await r.fulfill({ status: code, contentType: 'application/json', body: JSON.stringify(body) });
  });
  const confirmOpen = () => p.$eval('#confirm', e => !e.hidden);

  await step('signed in: engine actions on Today', async () => {
    await visit('');
    await p.waitForSelector('[data-act="run-weekly"]', { timeout: 5000 });
    for (const a of ['refresh-boxes', 'plan-new']) if (!(await p.$(`[data-act="${a}"]`))) fail(`signed in: no "${a}" button`);
    if (await p.$$eval('[data-ro-note]:not([hidden])', e => e.length)) fail('signed in: the read-only note is still shown');
    if (!(await p.textContent('#run-pill')).trim()) fail('signed in: no live run chip in the top bar');
    await p.click('.status [data-act="run-weekly"]');
    if (!(await confirmOpen())) fail('signed in: no confirmation before running the engine');
    await p.keyboard.press('Escape');
    if (await confirmOpen()) fail('signed in: Esc did not cancel the confirmation');
    if (posts.length) fail('signed in: a cancelled action was sent');
    await p.click('.status [data-act="run-weekly"]');
    await p.click('#confirm [data-cf="yes"]');
    await p.waitForSelector('.status [data-act="run-weekly"][disabled]', { timeout: 5000 })
      .catch(() => fail('signed in: the button is not shown as working while the action is pending'));
    const sent = posts.at(-1);
    if (!sent || sent.body.action !== 'run-weekly' || sent.headers['x-ace-action'] !== '1' || !/json/.test(sent.headers['content-type'] || ''))
      fail(`signed in: the run-weekly request is not per the contract: ${JSON.stringify(sent)}`);
    if (!(await p.$('#toasts .toast'))) fail('signed in: no progress message after the action was accepted');
    runs = [{ workflow: 'control', name: 'Control', status: 'completed', conclusion: 'success', created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
              url: 'https://github.com/o/r/actions/runs/2', action: 'run-weekly', target: null }, ...runs];
    await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await p.waitForFunction(() => /weekly|full engine run/i.test(document.querySelector('#toasts').textContent), null, { timeout: 5000 });
    if (/Done/.test(await p.textContent('#toasts'))) fail('signed in: "Done" when only the control run finished, not the engine run it started');
    // the control run only starts the weekly run: "Done" comes from that run
    runs = [{ workflow: 'weekly', name: 'Weekly', status: 'completed', conclusion: 'success', created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
              url: 'https://github.com/o/r/actions/runs/3', action: null, target: null }, ...runs];
    await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await p.waitForFunction(() => /Done/.test(document.querySelector('#toasts').textContent), null, { timeout: 5000 });
    if (!(await p.$('#toasts a[href="https://github.com/o/r/actions/runs/3"]'))) fail('signed in: the outcome does not link to the run');
  });

  await step('signed in: page actions in the drawer', async () => {
    await visit('#/pages');
    await p.click('tr.row[data-open] >> nth=0');
    await p.waitForSelector('#drawer:not([hidden]) [data-act="purge-page"]', { timeout: 5000 });
    const url = await p.$eval('#drawer [data-act="purge-page"]', e => e.dataset.url);
    await p.click('#drawer [data-act="purge-page"]');
    const page = await p.textContent('#cf-body');
    if (!page.includes(new URL(url).pathname)) fail('drawer: the confirmation does not name the page');
    const before = posts.length;
    await p.click('#confirm [data-cf="yes"]');
    for (let i = 0; i < 50 && posts.length === before; i++) await p.waitForTimeout(100);
    const sent = posts.at(-1);
    if (sent.body.action !== 'purge-page' || sent.body.url !== url) fail(`drawer: purge-page sent ${JSON.stringify(sent.body)}`);
    await p.keyboard.press('Escape');
  });

  await step('signed in: a refused action shows the plain error', async () => {
    actionReply = [429, { ok: false, error: 'Three actions are already waiting. Try again in a few minutes.' }];
    await visit('');
    await p.waitForSelector('.status [data-act="plan-new"]', { timeout: 5000 });
    await p.click('.status [data-act="plan-new"]');
    await p.click('#confirm [data-cf="yes"]');
    await p.waitForSelector('#toasts .toast.bad', { timeout: 5000 });
    if (!/already waiting/.test(await p.textContent('#toasts .toast.bad'))) fail('refused action: the API message is not shown');
    actionReply = null;
  });

  await step('signed in: the API failing leaves the dashboard read-only', async () => {
    statusCode = 500;
    await visit('');
    await p.waitForTimeout(300);
    if (await p.$('[data-act]')) fail('API down: action buttons are still shown');
    statusCode = 200;
  });

  await step('signed in: live runs on Controls', async () => {
    await visit('#/controls');
    await p.waitForSelector('[data-live-runs] table', { timeout: 5000 })
      .catch(async () => fail(`live runs: no table (${(await p.$eval('[data-live-runs]', e => e.textContent).catch(() => 'no panel')).slice(0, 160)})`));
  });

  await b.close();
  if (errors.length) { console.error(errors.join('\n')); process.exit(1); }
  console.log('dashboard: every view, a site page, the drawer, the palette, a queue tick and the live controls (read-only and signed in) work without errors');
})().catch(e => { console.error(e); process.exit(1); });
