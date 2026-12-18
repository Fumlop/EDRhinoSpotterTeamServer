// E2E: a new commander, a new key and their one-time links in a real browser (headless Edge, mouse clicks over CDP).
//
//     node e2e/new_key_browser.mjs        (Node 22+, .venv, Microsoft Edge)
//
// Own server and db in e2e/out/new_key_browser/; report.txt and screenshots there. Exit 1 on FAIL.
// Ways it can fail: one wrong click replaces a key; the CSP blocks the scripts; the copy button copies
// nothing or something else; the link shows no key, needs a click, or still opens the second time;
// a chat preview uses it up; the trial's date can be picked without Trial; two buttons out of place;
// the commanders table needs a second click to store role or box, loses them on reload, scrolls sideways at 1440 px, shows a
// key, or the name does not unfold the buttons;
// a long name on the Deposits page moves the columns of its system or its count, runs over the
// next column or wraps below 34 (body) and 20 (commander) characters; Delete wraps. Not covered: other browsers, a phone, https.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const OUT = path.join(REPO, 'e2e', 'out', 'new_key_browser');
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PASSWORD = 'e2e-Browser-u3Wm7Kx';
const lines = [];
let failed = 0;
const sleep = ms => new Promise(done => setTimeout(done, ms));
const check = (name, ok, detail = '') => {
  failed += !ok;
  lines.push(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `  [${detail}]` : ''}`);
  console.log(lines.at(-1));
};
const freePort = () => new Promise(done => {
  const s = net.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => done(port)); });
});
const until = async (what, test) => {
  for (let i = 0; i < 100; i++) { try { const got = await test(); if (got) return got; } catch { } await sleep(100); }
  throw new Error(`timeout: ${what}`);
};

fs.rmSync(OUT, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const [port, adminPort, cdp] = [await freePort(), await freePort(), await freePort()];
// The team server has another address than the admin page: key links open there.
const team = `http://team.test:${port}`, TEAM_URL = `${team}/submit`;
fs.writeFileSync(path.join(OUT, 'run.env'), `ADMIN_PASSWORD=${PASSWORD}\nADMIN_PORT=${adminPort}\nTEAM_URL=${TEAM_URL}\n`);
const server = spawn(path.join(REPO, '.venv/Scripts/python.exe'),
  ['-m', 'uvicorn', 'deposits_server:app', '--host', '127.0.0.1', '--port', port], {
    cwd: REPO, stdio: 'ignore',
    env: { ...process.env, DEPOSITS_ENV: path.join(OUT, 'run.env'), DEPOSITS_DB: path.join(OUT, 'run.db'), PID_FILE: path.join(OUT, 's.pid'),
      LOG_DIR: path.join(OUT, 'logs'), TEAMSERVER_RELEASES: 'http://127.0.0.1:9' } });
const edge = spawn(EDGE, ['--headless=new', '--disable-gpu', `--remote-debugging-port=${cdp}`, `--user-data-dir=${path.join(OUT, 'profile')}`,
  '--window-size=2200,800', '--host-resolver-rules=MAP manage.test 127.0.0.1, MAP team.test 127.0.0.1', 'about:blank'], { stdio: 'ignore' });
const admin = `http://127.0.0.1:${adminPort}`;
// For the browser the admin page has an address of its own.
const site = `http://manage.test:${adminPort}`;

try {
  await until('server', async () => (await fetch(`${admin}/login`)).ok);
  const { webSocketDebuggerUrl } = await until('browser', async () => (await fetch(`http://127.0.0.1:${cdp}/json/version`)).json());
  const ws = new WebSocket(webSocketDebuggerUrl);
  await new Promise(done => ws.addEventListener('open', done));
  const waiting = new Map(), blocked = [];
  let id = 0;
  ws.addEventListener('message', ({ data }) => {
    const got = JSON.parse(data);
    if (waiting.has(got.id)) { waiting.get(got.id)(got); waiting.delete(got.id); }
    if (got.method === 'Log.entryAdded' && got.params.entry.source === 'security') blocked.push(got.params.entry.text.slice(0, 120));
  });
  const send = (method, params = {}, sessionId) => new Promise((done, fail) => {
    waiting.set(++id, got => got.error ? fail(new Error(`${method}: ${got.error.message}`)) : done(got.result));
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });

  // A browser of its own: no cookies of another one.
  const person = async () => {
    const { browserContextId } = await send('Target.createBrowserContext');
    const { targetId } = await send('Target.createTarget', { url: 'about:blank', browserContextId });
    const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
    const to = (method, params) => send(method, params, sessionId);
    for (const domain of ['Page', 'Runtime', 'Log']) await to(`${domain}.enable`);
    const run = async expression => (await to('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })).result.value;
    const self = {
      run, clicks: 0,
      go: async url => { await to('Page.navigate', { url }); await sleep(900); },
      size: (width, height) => to('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }),
      text: () => run('document.body.innerText'),
      code: () => run("[...document.querySelectorAll('.key code')].at(-1)?.textContent"),
      shot: async name => fs.writeFileSync(path.join(OUT, `${name}.png`), Buffer.from((await to('Page.captureScreenshot')).data, 'base64')),
      // A mouse click on the visible element with this text.
      click: async (selector, text) => {
        const at = await run(`(() => { const e = [...document.querySelectorAll('${selector}')].find(e => e.textContent.trim() === '${text}' && e.checkVisibility());
          if (!e) return null; e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
        if (!at) throw new Error(`not visible: ${text}`);
        for (const type of ['mousePressed', 'mouseReleased']) await to('Input.dispatchMouseEvent', { type, x: at[0], y: at[1], button: 'left', clickCount: 1 });
        self.clicks++;
        await sleep(900);
      } };
    return self;
  };
  // What the copy command took; the event is stopped, so this PC's clipboard stays as it is.
  const watchCopy = who => who.run("document.addEventListener('copy', e => { window.taken = getSelection().toString().trim(); e.preventDefault(); })");
  const visible = (who, text) => who.run(`[...document.querySelectorAll('button')].some(b => b.textContent.trim() === '${text}' && b.checkVisibility())`);
  const submit = async key => (await fetch(`http://127.0.0.1:${port}/submit`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ access_key: key, deposits: [] }) })).status;

  const boss = await person();
  await boss.go(`${site}/login`);
  await boss.run(`document.querySelector('input[type=password]').value = '${PASSWORD}'; document.querySelector('form').requestSubmit()`);
  await sleep(900);
  await boss.go(`${site}/commanders`);
  await boss.run("document.querySelector('#new-name').value = 'CMDR Wren Halvardson'");
  const dates = () => boss.run("getComputedStyle(document.querySelector('select[name=trial]')).visibility");
  const before = await dates();
  await boss.click('b', 'Trial: upload only');
  const picked = [await dates(), await boss.run("document.querySelector('[name=rights]:checked').value")];
  await boss.shot('0-trial');
  await boss.click('b', 'Full member');
  check('0 the date of a trial can be picked only with Trial chosen', before === 'hidden' && picked.join() === 'visible,trial' && await dates() === 'hidden', picked.join());
  await boss.click('button', 'Create one-time link');
  const invite = await boss.code();
  await boss.shot('0-link');
  const badge = () => boss.run("document.querySelector('.who .badge')?.textContent ?? 'ACTIVE'");
  const waits = await badge();
  const newcomer = await person();
  await newcomer.go(invite);
  await sleep(500);
  const first = await newcomer.code();
  await boss.go(`${site}/commanders`);
  check('0 new commander: a link at the team server, no key on the admin page; LINK NOT OPENED until they open it; their key works', invite.startsWith(`${team}/key/`) && /\/key\/[\w-]{43}$/.test(invite)
    && waits === 'LINK NOT OPENED' && await badge() === 'ACTIVE' && await submit(first) === 200, waits);
  const onCard = await visible(boss, 'Replace the key');
  boss.clicks = 0;
  await boss.click('button', 'New key');
  await boss.shot('1-question');
  check('1 New key in the list only asks; the question shows no key; the old key still works before the last click',
    !onCard && !/[0-9a-f]{64}/.test(await boss.run('document.documentElement.outerHTML')) && await visible(boss, 'Replace the key') && await submit(first) === 200);
  check('1 wide window: the button is below the warning, at its left edge', await boss.run(`(() => {
    const text = document.querySelector('form.box p').getBoundingClientRect(), button = document.querySelector('form.box button').getBoundingClientRect();
    return button.top >= text.bottom && button.left === text.left; })()`));
  await boss.click('button', 'Replace the key');
  const link = await boss.code();
  await boss.shot('2-link');
  check('2 two clicks from the list: a link, not the key; the old key is dead', boss.clicks === 2 && /\/key\/[\w-]{43}$/.test(link)
    && !/[0-9a-f]{64}/.test(await boss.run('document.documentElement.outerHTML')) && await submit(first) === 401, `${boss.clicks} clicks`);
  await watchCopy(boss);
  await boss.click('button', 'Copy');
  check('3 Copy takes exactly the link and says Copied', await boss.run('window.taken') === link && await visible(boss, 'Copied'));

  const preview = await (await fetch(link.replace(team, `http://127.0.0.1:${port}`), { headers: { 'User-Agent': 'Discordbot/2.0' } })).text();
  const pilot = await person();
  await pilot.go(link);
  await sleep(500);
  const key = await pilot.code();
  await pilot.shot('3-key');
  check('4 after a chat preview: opened in another browser, without a login or a click, the key is there and works',
    !/[0-9a-f]{64}/.test(preview) && pilot.clicks === 0 && /^[0-9a-f]{64}$/.test(key ?? '') && key !== first && await submit(key) === 200);
  await watchCopy(pilot);
  await pilot.click('button', 'Copy');
  const url = await pilot.run('window.taken');
  await pilot.click('button', 'Copy');                    // the first one now says Copied
  check('5 two copy buttons: exactly the server URL, exactly the key', url === TEAM_URL && await pilot.run('window.taken') === key
    && await pilot.run("[...document.querySelectorAll('.copy')].every(b => b.textContent === 'Copied')"), url);
  const other = await person();
  const ended = [];
  for (const who of [other, pilot]) { await who.go(link); ended.push(/link not valid/i.test(await who.text())); }
  await other.shot('4-dead-link');
  check('6 opened again, by someone else and by the same person: not valid', ended.every(Boolean), ended.join());
  // The table: name unfolds the rest; role and Blacklist-System are sent on change.
  await boss.go(`${site}/commanders`);
  const table = () => boss.run(`({ head: [...document.querySelectorAll('.crew th')].map(e => e.textContent).join(), role: document.querySelector('.crew select').value,
    ticked: document.querySelector('.crew input[type=checkbox]').checked, open: document.querySelector('.fold').checkVisibility(),
    wide: document.querySelector('.crew').scrollWidth > document.querySelector('.crew').clientWidth })`);
  await boss.size(1440, 800);
  const closed = await table();
  await boss.click('.who b', 'CMDR Wren Halvardson');
  const unfolded = await table();
  const inside = await visible(boss, 'Disable');
  await boss.shot('4-table');
  await boss.click('.crew input[type=checkbox]', '');
  const ticked = await table();
  await boss.run("(() => { const s = document.querySelector('.crew select'); s.value = 'admin'; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
  await sleep(900);
  const promoted = await table();
  const shows = /[0-9a-f]{64}/.test(await boss.run('document.documentElement.outerHTML')) || (await boss.text()).includes(first.slice(0, 4) + '...');
  await boss.click('.who b', 'CMDR Wren Halvardson');
  const loginLink = await visible(boss, 'Login link');
  await boss.shot('4-table-admin');
  await boss.run("(() => { const s = document.querySelector('.crew select'); s.value = 'user'; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
  await sleep(900);
  await boss.click('.crew input[type=checkbox]', '');
  await boss.go(`${site}/commanders`);
  const back = await table();
  check('10 table: five columns, no sideways scrolling at 1440 px; a click on the name unfolds the buttons; box and role are stored on change, there and back, without another click; no key on it',
    closed.head === 'Name,Added,Role,Blacklist-System,Key' && !closed.open && !closed.wide && unfolded.open && inside && !closed.ticked && ticked.ticked
    && closed.role === 'user' && promoted.role === 'admin' && promoted.ticked && loginLink && !shows && back.role === 'user' && !back.ticked, JSON.stringify([closed, ticked, promoted, back]));
  await boss.size(2200, 800);
  check('7 the browser blocked nothing (CSP)', blocked.length === 0, blocked.join(' | '));
  // Deposits page: short and long names. [system, body, material, rigs, longitude]
  const spots = [['Eme', 'Eme 5 b', 'Ruby', 6, 1], ['Col 285 Sector QD-I c10-16', 'Col 285 Sector QD-I c10-16 ABC 1 c', 'Low Temp Diamonds', 3, -123.4567],
    ['Col 285 Sector QD-I c10-16', 'Col 285 Sector QD-I c10-16 2', 'Methanol Monohydrate Crystals', 4, 5], ['W'.repeat(64), 'W'.repeat(64), 'Monazite', 5, 9],
    ['Hyades', 'Hyades 1', 'Ruby', 3, 20], ['Hyades', 'Hyades 2', 'Ruby', 3, 30]];           // no medal; the second one gets deleted
  const sent = await fetch(`http://127.0.0.1:${port}/submit`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ access_key: key, deposits: spots.map(([system, body, material, rigs, longitude]) => ({ system, body, location: 1, material, rigs,
      latitude: -12.3456, longitude, planet_radius: 1800000, amount: 'High', density: 'Medium', depleted: longitude < 0, depleted_at: longitude < 0 ? new Date().toISOString().slice(0, 19) + 'Z' : null,
      marked_at: new Date().toISOString().slice(0, 19) + 'Z', commander: 'x' })) }) });
  const layout = `(() => { const lefts = (e, s) => [...e.querySelectorAll(s)].map(x => Math.round(x.getBoundingClientRect().left)).join();
    const all = [...document.querySelectorAll('.sys')];
    return { systems: all.length, rows: document.querySelectorAll('.spots td').length / 9, columns: [...new Set(all.map(e => lefts(e, 'th')))],
      counts: [...new Set(all.map(e => lefts(e, 'summary .mono')))],
      wrapped: [...document.querySelectorAll('.spots button')].filter(e => e.offsetHeight > 36).length,
      wide: [...document.querySelectorAll('.scroll')].some(e => e.scrollWidth > e.clientWidth),
      over: [...document.querySelectorAll('.spots td, .sys summary > b')].filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.textContent.trim()),
      buttons: document.querySelectorAll('.spots button').length, medals: all.map(e => e.querySelectorAll('summary .medal').length).join(''),
      line: Object.fromEntries([...document.querySelectorAll('.spots tr:has(td)')].map(e => [e.cells[0].textContent.slice(-9), e.offsetHeight])) }; })()`;
  await boss.go(`${site}/deposits?q=Hyades%202`);
  await boss.click('.spots button', 'Delete');
  for (const width of [2200, 1440, 700]) {
    await boss.size(width, 800);
    await boss.go(`${site}/deposits?since=2026-01-01`);
    const got = await boss.run(layout);
    await boss.shot(`5-deposits-${width}`);
    check(`8 deposits, window ${width} px: columns of every system at the same place, ${width < 1000 ? 'long counts below the name' : 'counts too'}, no text over the next column, names of 34 and 20 characters on one line`, sent.status === 200
      && got.systems === 4 && got.rows === 6 && got.buttons === 5 && got.medals === '1101' && got.columns.length === 1 && (width < 1000 || got.counts.length === 1 && !got.wide) && got.over.length === 0
      && got.wrapped === 0 && got.line[' ABC 1 c'.padStart(9, '6')] <= 50 && got.line['Eme 5 b'] <= 50, JSON.stringify(got));
  }
  await boss.size(1440, 800);
  await boss.go(`${site}/blacklist`);
  await boss.run("document.querySelector('#name').value = 'eme'");
  await boss.click('button', 'Add');
  const listed = await boss.text();
  await boss.click('summary', 'Remove...');
  await boss.shot('6-blacklist');
  const asked = await visible(boss, 'Remove and share') && (await boss.text()).includes('gets its deposits (1)');
  await boss.go(`${site}/deposits?since=2026-01-01`);
  const badged = await boss.run("[...document.querySelectorAll('.sys')].filter(e => e.innerText.includes('BLACKLISTED')).map(e => e.querySelector('b').textContent).join()");
  await boss.shot('6-deposits');
  await boss.go(`${site}/blacklist`);
  await boss.click('summary', 'Remove...');
  await boss.click('button', 'Remove and share');
  check('9 blacklist: add by name, the hidden deposit is counted, BLACKLISTED on Deposits; removed only by a second click that says what it shares',
    /1 deposit\b/.test(listed) && asked && badged === 'Eme' && (await boss.text()).includes('No system on the list'), badged);
} catch (error) {
  check('harness ran to the end', false, error.message);
} finally {
  edge.kill();
  server.kill();
}
fs.writeFileSync(path.join(OUT, 'report.txt'), `new key in a browser  ${new Date().toISOString()}\n${lines.length - failed}/${lines.length} passed\n\n${lines.join('\n')}\n`);
console.log(`${lines.length - failed}/${lines.length} passed`);
process.exit(failed ? 1 : 0);
