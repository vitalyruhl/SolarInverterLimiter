// [MOCKED!] Execute both Power dashboard generators with synthetic HA attributes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, file), 'utf8').replace(/\r/g, '');

for (const name of fs.readdirSync(__dirname).filter(name => /^dashboard-.*\.yaml$/.test(name))) {
  if (name !== 'dashboard-power-home.yaml') assert.doesNotMatch(read(name), /sil_auto2/);
}
const power = read('dashboard-power-home.yaml');
const stack = power.split('\ncards:\n- type: vertical-stack\n')[1].split('\n- type:')[0];
assert.ok(stack.includes('sensor.sil_auto2_status') && stack.includes('sensor.sil_auto2_comparison'));
assert.equal(power.split(stack).join('').includes('sil_auto2'), false);
assert.deepEqual([...stack.matchAll(/perform_action: (.*)/g)].map(m => m[1]),
  Array(4).fill('pyscript.sil_auto2_adjust'));
assert.deepEqual([...stack.matchAll(/key: (\w+)\s+step: (-?\d+)/g)].map(m => m.slice(1)),
  [['target', '-5'], ['target', '5'], ['margin', '-1'], ['margin', '1']]);
assert.match(stack, /breakpoint: 768\s+options:\s+yaxis:\s+- show: false/);
assert.match(stack, /show_states: false/);
assert.match(stack, /Jetzt \| 🔵 Auto \| 🟠 Auto2/);
assert.match(stack, /is_state\(s,'live'\)/);
assert.match(stack, /Auto2 am ESP/);
assert.match(stack, /Diese Werte gelten auch für Auto2 am ESP/);
assert.match(stack, /graph_span: 36h\s+update_interval: 1min\s+span:\s+start: minute/);
assert.equal(stack.match(/extend_to: false/g)?.length, 2);
assert.match(stack, /b_night/);
assert.match(stack, /w\.get\('quarters',0\)/);
const generators = [...stack.matchAll(/data_generator: \|-\n((?: {12}[^\n]*\n)+)/g)];
assert.equal(generators.length, 2);
const t = 1798637400, d = 900, n = 144;
const attrs = {t, d, n, charge: Array(n).fill(0), discharge: Array(n).fill(0),
  auto_charge: Array(n).fill(0), auto_discharge: Array(n).fill(0)};
for (const [i, match] of generators.entries()) {
  const scale = i + 1;
  const prefix = i ? '' : 'auto_';
  attrs[prefix + 'charge'][0] = 330 * scale;
  attrs[prefix + 'charge'][1] = null;
  attrs[prefix + 'charge'][2] = null;
  attrs[prefix + 'discharge'][2] = 400 * scale;
  const fn = new Function('entity', 'Date', match[1]);
  const run = (now, attributes = attrs) => fn({attributes}, {now: () => now * 1000});
  const data = run(t + 60);
  assert.equal(data.length, n + 1);
  assert.deepEqual(data.slice(0, 3), [
    [(t + 60) * 1000, -330 * scale], [(t + d) * 1000, null], [(t + 2 * d) * 1000, 400 * scale]
  ]);
  assert.equal(Math.abs(data[3][1]), 0);
  assert.deepEqual(run(t + 3 * 3600), data.slice(12));
  assert.equal(data.at(-1)[0], (t + d * n) * 1000);
  assert.deepEqual(run(t + d * n - 1).map(p => p[0]), [(t + d*n - 1) * 1000, (t + d*n) * 1000]);
  assert.deepEqual(run(t, {...attrs, [prefix + 'charge']: [1]}), []);
  assert.deepEqual(run(t + d * n), []);
  assert.deepEqual(run(t, {}), []);
}
console.log('Auto2 Power placement, mobile axes, controls and both chart generators passed.');
