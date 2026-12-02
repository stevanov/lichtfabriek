// Runs console/static/viz.js on the inputs test_visualizer_parity.py sends
// on stdin and prints the results, so Python can compare both
// implementations.
'use strict';
const path = require('path');
const { create } = require(path.join(__dirname, '..', 'console', 'static', 'viz.js'));

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => { input += chunk; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const viz = create(job.table);
  const out = {};
  out.rnd = (job.rnd || []).map(([seed, k, stream]) => viz.rnd(seed, k, stream));
  out.evaluate = (job.evaluate || []).map(([name, t, params]) => viz.evaluate(name, t, params));
  out.render = (job.render || []).map(([steps, times]) => {
    const seq = viz.compile(steps);
    return times.map(t => viz.render(seq, t));
  });
  out.sign = (job.sign || []).map(t => viz.signFrame(t));
  out.guard = (job.guard || []).map(samples => {
    const guard = new viz.FlashGuard(1);
    const shown = samples.map(([lum, now], i) => guard.filter(0, lum, i, now));
    return { shown, holds: guard.holds };
  });
  process.stdout.write(JSON.stringify(out));
});
