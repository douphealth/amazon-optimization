// Loads a built dashboard in a real browser and fails on any script error, a page that never
// leaves "Loading…", or a card that drew its inline error instead of its content. Covers every
// view, a site page, the page drawer, the Ctrl+K palette and a work-queue tick.
// Run: node tests/dashboard_smoke.cjs <url>   (also run by tests/test_engine.py, tests/test_dashboard.py and CI)
const { chromium } = require('playwright');
(async () => {
  const base = process.argv[2];
  const b = await chromium.launch();
  const p = await b.newPage();
  const errors = [];
  const fail = msg => errors.push(msg);
  p.on('pageerror', e => fail(e.message));
  p.on('console', m => { if (m.type() === 'error') fail(m.text()); });
  await p.route('https://api.github.com/**', r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"workflow_runs":[]}' }));
  const visit = async hash => {
    await p.goto(base + '/' + hash);
    await p.waitForSelector('h1', { timeout: 15000 }).catch(() => fail(`no heading on ${hash || 'overview'}`));
    const h1 = await p.textContent('h1').catch(() => '');
    if (/loading/i.test(h1 || '')) fail(`stuck loading on ${hash || 'overview'}`);
    const broken = await p.$$eval('.card.error', els => els.map(e => e.textContent.trim().slice(0, 160))).catch(() => []);
    broken.forEach(t => fail(`error card on ${hash || 'overview'}: ${t}`));
  };
  const step = async (name, fn) => { try { await fn(); } catch (e) { fail(`${name}: ${e.message.split('\n')[0]}`); } };

  for (const hash of ['', '#/queue', '#/findings', '#/pages', '#/activity', '#/notes', '#/controls']) await visit(hash);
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

  await b.close();
  if (errors.length) { console.error(errors.join('\n')); process.exit(1); }
  console.log('dashboard: every view, a site page, the drawer, the palette and a queue tick work without errors');
})().catch(e => { console.error(e); process.exit(1); });
