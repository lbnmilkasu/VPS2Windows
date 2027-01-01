// Run offline with node tests/test_generator.js. No packages or browser needed.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');

const html = fs.readFileSync(path.join(__dirname, '../docs/index.html'), 'utf8')
  .replace(/\r\n/g, '\n');
const code = html.split('<script>')[1].split('</script>')[0];
const policy = html.match(/http-equiv="Content-Security-Policy" content="([^"]+)"/)[1];
for (const tag of ['style', 'script']) {
  const text = html.split('<' + tag + '>')[1].split('</' + tag + '>')[0];
  const digest = crypto.createHash('sha256').update(text).digest('base64');
  assert.ok(policy.includes(tag + "-src 'sha256-" + digest + "'"), tag + ' CSP hash');
}
for (const key of ['default-src', 'connect-src', 'base-uri', 'form-action']) {
  assert.ok(policy.includes(key + " 'none'"));
}
assert.doesNotMatch(html, /unsafe-inline|unsafe-eval|<input[^>]*password|<iframe|<script[^>]+src/i);
assert.doesNotMatch(code, /localStorage|sessionStorage|cookie|fetch\(|XMLHttpRequest|location\.search|WebSocket/);
assert.match(html, /<html lang="ar" dir="rtl">/);
assert.match(html, /id="port"[^>]+value="3389"/);
assert.equal((html.match(/<input /g) || []).length, 2);

function page(hash) {
  let clicks = 0, file, revoked = false;
  const fields = {};
  for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) {
    fields[id] = {
      value: id === 'port' ? '3389' : '',
      events: {},
      addEventListener(type, fn) { this.events[type] = fn; },
      setAttribute(key, value) { this[key] = value; },
      focus() { this.focused = true; }
    };
  }
  const link = { click() { clicks++; }, remove() {} };
  const heading = { textContent: 'عنوان', dataset: { en: 'Title' } };
  const document = {
    body: { appendChild(a) { assert.equal(a, link); } },
    documentElement: {},
    getElementById(id) { assert.ok(fields[id]); return fields[id]; },
    querySelectorAll(selector) { assert.equal(selector, '[data-en]'); return [heading]; },
    createElement(name) { assert.equal(name, 'a'); return link; },
  };
  const context = {
    document, location: { hash },
    Blob: class { constructor(parts, {type}) { file = parts.join(''); this.type = type; } },
    URL: {
      createObjectURL(blob) { assert.equal(blob.type, 'application/x-rdp'); return 'blob:test'; },
      revokeObjectURL(url) { assert.equal(url, 'blob:test'); revoked = true; }
    },
    setTimeout(fn) { fn(); }
  };
  vm.runInNewContext(code, context);
  assert.equal(clicks, 0);
  assert.equal(file, undefined);
  return {
    context, fields, link, heading,
    submit() {
      let prevented = false;
      fields.generator.events.submit({preventDefault() { prevented = true; }});
      assert.ok(prevented);
      return { clicks, file, revoked };
    },
  };
}

const demo = page('#192.0.2.25');
const {connectionFile, validHost, validPort} = demo.context;
assert.equal(demo.fields.host.value, '192.0.2.25');
for (const fragment of ['#example.org', '#192.0.2.25:443', '#192.0.2.25%0D', '#999.0.2.1', '#1234']) {
  assert.equal(page(fragment).fields.host.value, '');
}
for (const valid of ['192.0.2.25', 'host.EXAMPLE.com', 'one-two.example.org', 'host.xn--p1ai']) {
  assert.ok(validHost(valid), valid);
}
for (const bad of [
  '', '127.1', '255.256.1.1', '192.0.2.003', 'test', 'example..org', '-host.test',
  'host-.test', 'https://host.test', 'example.org/xyz', 'a'.repeat(64) + '.example',
  'host.test:123', 'u@host.test', 'example.org ', '[::1]', 'host.test\0',
  'host.test\n', 'host.test\r\nalternate shell:s:invalid'
]) {
  assert.equal(validHost(bad), false, bad);
  assert.throws(() => connectionFile(bad, '3389'));
}
for (const port of ['1', '3389', '65535']) assert.ok(validPort(port));
for (const bad of ['0', '', '65536', '-1', '1.0', '2e3', '80 ', '80\n', '80\r\nother:s:test']) {
  assert.equal(validPort(bad), false);
  assert.throws(() => connectionFile('host.example', bad));
}
demo.fields.lang.events.click();
assert.equal(demo.context.document.documentElement.dir, 'ltr');
assert.equal(demo.heading.textContent, 'Title');
demo.fields.lang.events.click();
assert.equal(demo.context.document.documentElement.dir, 'rtl');
assert.equal(demo.heading.textContent, 'عنوان');
demo.fields.host.value = 'bad';
assert.equal(demo.submit().clicks, 0);
assert.equal(demo.fields.host['aria-invalid'], 'true');
demo.fields.host.value = 'server.EXAMPLE.com';
demo.fields.port.value = '99999';
assert.equal(demo.submit().clicks, 0);
assert.equal(demo.fields.port['aria-invalid'], 'true');
demo.fields.port.value = '443';
const result = demo.submit();
assert.equal(result.clicks, 1);
assert.equal(result.revoked, true);
assert.equal(demo.link.download, 'VPS2Windows.rdp');
assert.doesNotMatch(result.file, /password|alternate shell/i);
assert.ok(result.file.endsWith('\r\n'));
const lines = result.file.split('\r\n');
for (const expected of [
  'full address:s:server.example.com:443', 'username:s:Administrator',
  'prompt for credentials:i:1', 'enablecredsspsupport:i:1', 'authentication level:i:2',
  'redirectclipboard:i:1', 'redirectdrives:i:0', 'drivestoredirect:s:'
]) assert.ok(lines.includes(expected), expected);
assert.equal(lines.length - 1, result.file.split('\n').length - 1);
console.log('RDP generator: CSP, privacy, bilingual controls, validation and local download passed.');
