// Run both actual ApexCharts generators with [MOCKED!] HA state and history.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

// [MOCKED!] The plan may span a controller outage or a Home Assistant restart.
async function checkPlan(chart, charge) {
  const id = 'sensor.solarlimiter_' + (charge ? 'charge_plan' : 'discharge_budget');
  const series = chart.split('- entity: ' + id)[1].split('- entity: ')[0];
  if (charge) assert.match(series, /legend_value: false/, 'a missing last PV slot must not label the full curve N/A');
  const generate = new AsyncFunction('entity', 'hass', 'start', 'end', 'Date',
    series.split('data_generator: |-')[1]);
  const t = 1797431400, end = t + 144 * 900;
  const attrs = {v: 1, t, g: t + 5, n: 144, d: 900, valid: true, w: Array(144).fill(100)};
  if (charge) {
    attrs.kind = 'intent_projection';
    attrs.w[13] = null;
  }
  attrs.w[12] = 0;
  let queries = 0;
  const run = (now, state = 'ready', attributes = attrs, rows = []) => generate(
    {entity_id: id, state, attributes}, {callWS: async request => {
      queries++;
      assert.deepEqual(request.entity_ids, [id]);
      assert.equal(request.type, 'history/history_during_period');
      assert.equal(request.no_attributes, false);
      if (rows === null) throw new Error('Recorder unavailable');
      return {[id]: typeof rows === 'function' ? rows(request) : rows};
    }},
    new Date((t - 900) * 1000), new Date((end + 900) * 1000),
    class extends Date {static now() {return now * 1000;}});
  for (const age of [181, 7200, 10800]) {
    const now = attrs.g + age;
    const visible = await run(now);
    assert.deepEqual(visible[0], [now * 1000, attrs.w[Math.floor(age / 900)]]);
    assert.deepEqual(visible.at(-1), [end * 1000, 100]);
    assert.deepEqual(await run(now, 'unavailable'), visible);
  }
  const afterThreeHours = await run(t + 10800);
  assert.deepEqual(afterThreeHours.slice(0, 4).map(p => p[1]), [0, 0, charge ? null : 100, charge ? null : 100]);
  assert.deepEqual(await run(end - 1), [[(end - 1) * 1000, 100], [end * 1000, 100]]);
  assert.deepEqual(await run(end), []);
  assert.deepEqual(await run(t + 10, 'invalid'), []);
  assert.deepEqual(await run(t + 10, 'ready', {...attrs, valid: false}), []);
  assert.deepEqual(await run(t + 10, 'ready', {...attrs, w: [0]}), []);
  assert.deepEqual(await run(t + 10, 'ready', {...attrs, g: t + 131}), []);
  assert.equal(queries, 0);
  const saved = [{s: 'ready', a: attrs}, {s: 'unavailable', a: {}}];
  assert.deepEqual(await run(t + 10800, 'unavailable', {}, saved), afterThreeHours);
  const windows = [];
  assert.deepEqual(await run(t + 10800, 'unknown', {}, request => {
    const now = (t + 10800) * 1000;
    windows.push([request.start_time, request.end_time].map(iso => (now - Date.parse(iso)) / 60000));
    return windows.length === 3 ? saved : [];
  }), afterThreeHours);
  assert.deepEqual(windows, [[15, 0], [180, 15], [2160, 180]]);
  assert.deepEqual(await run(t + 10800, 'unknown', {}, [...saved, {s: 'invalid'}]), []);
  assert.deepEqual(await run(end, 'unavailable', {}, saved), []);
  assert.deepEqual(await run(t + 10800, 'unavailable', {}, null), []);
  assert.deepEqual(await run(t + 10800, 'unavailable', {}, [
    ...saved, {s: 'ready', a: {...attrs, n: 2, w: [1, 2]}}
  ]), []);
}

async function check(view) {
  const yaml = fs.readFileSync(path.join(__dirname, `dashboard-overview-${view}.yaml`), 'utf8');
  const chart = yaml.split('title: Entladeplan mit Solarprognose (36 h)')[1].split('grid_options:')[0];
  await checkPlan(chart, false);
  await checkPlan(chart, true);
  const axes = chart.split('yaxis:')[1].split('chart:')[0];
  const axis = id => axes.split('- id: ' + id)[1].split('- id: ')[0];
  // ApexCharts applies responsive overrides by axis position, not series order.
  assert.deepEqual([...axes.matchAll(/- id: (\w+)/g)].map(m => m[1]),
    ['price', 'discharge_w', 'pv_w']);
  const responsive = chart.match(/^([ ]+)responsive:\r?\n([\s\S]*?)^\1chart:/m);
  assert.ok(responsive, 'keep the mobile chart override next to apex_config.chart');
  assert.deepEqual(responsive[2].trimEnd().split(/\r?\n/).map(line => line.slice(responsive[1].length)), [
    '- breakpoint: 768', '  options:', '    yaxis:',
    '    - show: true', '    - show: false', '    - show: false'
  ]);
  assert.doesNotMatch(axes, /show: false/, 'desktop axes remain visible');
  assert.deepEqual([...chart.matchAll(/yaxis_id: (\w+)/g)].map(m => m[1]),
    ['discharge_w', 'pv_w', 'pv_w', 'price', 'price']);
  assert.doesNotMatch(chart, /sil_configured_maximum_output/);
  assert.doesNotMatch(axis('price'), /(?:min|max):\s*-?\d/);
  for (const [id, max] of [['discharge_w', 1000], ['pv_w', 2040]]) {
    assert.match(axis(id), /min: 0\s/);
    assert.equal(Number(axis(id).match(/max: (\d+)/)[1]), max);
    assert.match(axis(id), /forceNiceScale: false/);
  }
  const series = yaml.split(/- entity: (?=sensor\.)/).find(s => s.includes('name: PV-Prognose'));
  assert.equal(series.split(/\r?\n/)[0], 'sensor.shed_pv_forecast_status');
  assert.match(series, /legend_value: false/);
  const generate = new AsyncFunction('entity', 'hass', 'start', 'end', 'Date',
    series.split('data_generator: |-')[1]);
  const t = 1797431400, id = 'sensor.shed_pv_forecast_status';
  const attrs = {revision: t, forecast_start: t, forecast_w: [31, null, 0, 118]};
  const history = {s: 'uncalibrated', a: {...attrs, revision: t-900, forecast_start: t-900, forecast_w: [42]}};
  const run = (now, attributes = attrs, state = 'uncalibrated', rows = [], right = t+3600) =>
    generate({entity_id: id, state, attributes}, {callWS: async () => ({[id]: rows})},
      new Date((t-900)*1000), new Date(right*1000), class extends Date {static now() {return now*1000;}});
  const points = await run(t+299, attrs, 'uncalibrated', [history]);
  // The recorder has no entry for the first 299 seconds of the current slot.
  assert.deepEqual(points.map(p => p[1]), [42,42,null,31,31,null,null,0,0,118,118]);
  assert.equal(points[3][0], (t+299)*1000);
  assert.equal((await run(t+601)).at(-1)?.[1], 118);
  const end = t + 144 * 900;
  const offer = {...attrs, forecast_w: [...Array(141).fill(null), 0, null, 118]};
  const late = now => run(now, offer, 'calibrated', [], end+900);
  assert.deepEqual((await late(end-2400)).map(p => p[1]), [0,0,null,null,118,118]);
  assert.deepEqual(await late(end-1), [[(end-1)*1000,118],[end*1000,118]]);
  assert.deepEqual(await late(end), []);
  const elapsed = await run(t+3000, attrs, 'uncalibrated', [{s:'uncalibrated', a:attrs}]);
  assert.deepEqual(elapsed.map(p => p[1]), [31,31,null,null,0,0,118,118,118,118]);
  assert.deepEqual(await run(t, attrs, 'unavailable'), []);
  assert.deepEqual(await run(t, {...attrs, forecast_w: [-1]}), []);
  assert.deepEqual(await run(t, {...attrs, revision: t+121}), []);
  assert.equal((await run(t, attrs, 'calibrated')).length, 8);
}
Promise.all(['home', 'power'].map(check)).then(() => console.log('Home and Power passed'));
