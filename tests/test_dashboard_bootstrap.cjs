// Regression check for the published inline-data build's parser-order race.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const zlib = require('node:zlib');
const vm = require('node:vm');
const html = zlib.gunzipSync(fs.readFileSync(process.argv[2])).toString();
const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)];
const bootstrap = scripts[1][1];
async function check(readyState) {
  let appExists = readyState !== 'loading', ready, appended = false, error = '';
  const document = {
    readyState,
    getElementById(id) {
      if (id === 'speed-data') return {textContent: '{}', remove() {}};
      if (id === 'app') return appExists ? {textContent: 'app code', remove() {}} : null;
      if (id === 'main') return {set innerHTML(value) { error = value; }};
    },
    addEventListener(name, callback) { assert.equal(name, 'DOMContentLoaded'); ready = callback; },
    createElement() { return {}; },
    body: {appendChild(script) { assert.equal(script.textContent, 'app code'); appended = true; }}
  };
  vm.runInNewContext(bootstrap, {document, window: {}, JSON, Promise});
  if (readyState === 'loading') {
    assert.equal(appended, false);
    assert.equal(typeof ready, 'function');
    appExists = true;
    document.readyState = 'interactive';
    ready();
  }
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(error, '');
  assert.equal(appended, true);
}
(async () => {
  await check('loading');
  await check('complete');
  console.log('Dashboard bootstrap passes during parsing and after DOM readiness.');
})().catch(error => { console.error(error); process.exitCode = 1; });
