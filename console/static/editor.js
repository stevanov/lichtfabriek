/* Lichtfabriek pattern editor: the step editor and its live preview.
 *
 * The preview runs the same math as the Pi (viz.js, V23), flash guard
 * included, so what flashes here is what will flash on the cubes.
 * Everything the page needs arrives in the #editor-data JSON block.
 */
(function () {
  'use strict';
  const dataEl = document.getElementById('editor-data');
  if (!dataEl || !window.LichtViz) return;
  const data = JSON.parse(dataEl.textContent);
  const T = data.strings;
  const LIM = data.table.limits;
  const PRIMITIVES = data.table.primitives;
  const NAMES = Object.keys(PRIMITIVES);
  const CUBES = LIM.num_cubes;
  const viz = window.LichtViz.create(data.table);

  // ---- model: [{duration_s, cubes: [spec | null, ...]}], spec = {primitive, params} ----

  const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));
  const number = (v, fallback, lo, hi) =>
    (typeof v === 'number' && isFinite(v) ? clamp(v, lo, hi) : fallback);

  function cleanSpec(raw) {
    if (!raw || typeof raw !== 'object' || !PRIMITIVES[raw.primitive]) return null;
    const p = raw.params && typeof raw.params === 'object' ? raw.params : {};
    const params = {
      brightness: number(p.brightness, 1, 0, LIM.max_brightness),
      speed: number(p.speed, 1, LIM.min_speed, LIM.max_speed),
      offset: number(p.offset, 0, 0, 1),
    };
    if (Number.isInteger(p.seed) && p.seed >= 0) params.seed = p.seed;
    if (Array.isArray(p.colors) && p.colors.length && p.colors.every(c =>
      Array.isArray(c) && c.length === 3 && c.every(x => typeof x === 'number' && x >= 0 && x <= 255))) {
      params.colors = p.colors.map(c => c.slice());
    }
    return { primitive: raw.primitive, params };
  }

  function cleanSteps(raw) {
    if (!Array.isArray(raw)) return [];
    return raw.slice(0, data.limits.max_steps).filter(s => s && typeof s === 'object').map(s => {
      const cubes = [];
      for (let c = 0; c < CUBES; c++) cubes.push(cleanSpec(s.cubes && s.cubes[c]));
      return { duration_s: number(s.duration_s, 5, data.limits.min_step, 600), cubes };
    });
  }

  function newStep(first) {
    const cubes = Array(CUBES).fill(null);
    if (first) cubes[0] = { primitive: 'rainbow', params: { brightness: 1, speed: 1, offset: 0 } };
    return { duration_s: 5, cubes };
  }

  let steps = cleanSteps(data.steps);
  if (!steps.length) steps = [newStep(true)];
  let dirty = true;

  const duration = step => number(step.duration_s, data.limits.min_step, data.limits.min_step, 600);

  function toJSON() {
    return steps.map(step => {
      const cubes = {};
      step.cubes.forEach((spec, c) => {
        cubes[c] = spec ? { primitive: spec.primitive, params: Object.assign({}, spec.params) } : null;
      });
      return { duration_s: duration(step), cubes };
    });
  }

  // ---- editor ----

  const root = document.getElementById('steps-editor');
  const statusEl = document.getElementById('seq-status');
  const addButton = document.getElementById('add-step');

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(([key, value]) => {
      if (key === 'text') node.textContent = value;
      else if (key === 'data') Object.assign(node.dataset, value);
      else if (value === true) node.setAttribute(key, '');
      else if (value !== false && value != null) node.setAttribute(key, value);
    });
    (children || []).forEach(child => node.appendChild(child));
    return node;
  }

  const toHex = color => '#' + color.slice(0, 3).map(
    v => Math.round(clamp(v, 0, 255)).toString(16).padStart(2, '0')).join('');
  const fromHex = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
  const usesOneColor = spec => !!spec && PRIMITIVES[spec.primitive].colors === 'one';

  function slider(action, where, value, min, max, step, enabled) {
    return el('span', { class: 'slider', title: T[action] }, [
      el('input', { type: 'range', min, max, step, value, disabled: !enabled,
                    data: Object.assign({ action }, where) }),
      el('output', { text: String(value) }),
    ]);
  }

  function cubeRow(i, c) {
    const spec = steps[i].cubes[c];
    const where = { step: i, cube: c };
    const select = el('select', { data: Object.assign({ action: 'primitive' }, where) },
      [el('option', { value: '', text: T['(keep)'] })].concat(NAMES.map(name =>
        el('option', { value: name, text: name, selected: !!spec && spec.primitive === name }))));
    const params = spec ? spec.params : { brightness: 1, speed: 1, offset: 0 };
    const palette = spec && (spec.params.colors || PRIMITIVES[spec.primitive].palette);
    const color = el('input', {
      type: 'color', value: toHex(palette ? palette[0] : [255, 255, 255]),
      disabled: !usesOneColor(spec), title: T.color,
      data: Object.assign({ action: 'color' }, where),
    });
    return el('div', { class: 'cube-row' }, [
      el('span', { class: 'cube-label', text: T['cube ' + (c + 1)] }),
      select, color,
      slider('brightness', where, params.brightness, 0, LIM.max_brightness, 0.05, !!spec),
      slider('speed', where, params.speed, 0.1, LIM.max_speed, 0.1, !!spec),
      slider('offset', where, params.offset, 0, 1, 0.01, !!spec),
    ]);
  }

  function stepCard(i) {
    const head = el('div', { class: 'step-head' }, [
      el('strong', { text: T['Step {n}'].replace('{n}', i + 1) }),
      el('label', { text: T['duration (s)'] }),
      el('input', { type: 'number', min: data.limits.min_step, max: 600, step: 0.5,
                    value: steps[i].duration_s, required: true,
                    data: { action: 'duration', step: i } }),
      el('button', { type: 'button', class: 'secondary', text: '×', title: T['Remove step'],
                     data: { action: 'remove', step: i } }),
    ]);
    const labels = el('div', { class: 'cube-head' }, ['cube', 'primitive', 'color', 'brightness',
      'speed', 'offset'].map(key => el('span', { text: T[key] })));
    const rows = [];
    for (let c = 0; c < CUBES; c++) rows.push(cubeRow(i, c));
    return el('div', { class: 'step-card' }, [head, labels].concat(rows));
  }

  function showStatus() {
    const total = steps.reduce((sum, step) => sum + duration(step), 0);
    statusEl.textContent = T['steps: {n} · loop: {s} s']
      .replace('{n}', steps.length).replace('{s}', Math.round(total * 10) / 10);
    addButton.disabled = steps.length >= data.limits.max_steps;
  }

  function draw() {
    root.textContent = '';
    steps.forEach((_, i) => root.appendChild(stepCard(i)));
    playing = -1;
    changed();
  }

  function changed() {
    dirty = true;
    showStatus();
  }

  function onInput(event) {
    const input = event.target;
    const action = input.dataset.action;
    if (!action) return;
    const step = steps[+input.dataset.step];
    if (!step) return;
    if (action === 'duration') {
      step.duration_s = parseFloat(input.value);
      return changed();
    }
    const c = +input.dataset.cube;
    const spec = step.cubes[c];
    if (action === 'primitive') {
      if (!input.value) {
        step.cubes[c] = null;
      } else {
        // a changed primitive keeps the cube's brightness, speed and offset
        const params = Object.assign({ brightness: 1, speed: 1, offset: 0 }, spec && spec.params);
        delete params.colors;
        delete params.seed;
        step.cubes[c] = { primitive: input.value, params };
      }
      return draw();
    }
    if (!spec) return;
    if (action === 'color') {
      spec.params.colors = [fromHex(input.value)];
    } else {
      spec.params[action] = parseFloat(input.value);
      input.parentNode.querySelector('output').textContent = input.value;
    }
    changed();
  }

  root.addEventListener('input', onInput);
  root.addEventListener('click', event => {
    const button = event.target;
    if (button.dataset.action !== 'remove') return;
    steps.splice(+button.dataset.step, 1);
    if (!steps.length) steps = [newStep(true)];
    draw();
  });
  addButton.addEventListener('click', () => {
    if (steps.length < data.limits.max_steps) steps.push(newStep(false));
    draw();
  });
  document.getElementById('pattern-form').addEventListener('submit', () => {
    document.getElementById('steps-field').value = JSON.stringify(toJSON());
  });

  // ---- preview ----

  const cubeEls = Array.from(document.querySelectorAll('.cube[data-cube]'));
  const lampEls = Array.from(document.querySelectorAll('.sign-lamp[data-sign]'));
  const hammer = document.getElementById('hammer-g');
  const sparks = document.getElementById('spark-g');
  const PIVOT = '170 118';  // the bottom end of the handle
  const ANGLE = { raised: 0, swing: -45 };  // every later phase: flat on the anvil
  const guard = new viz.FlashGuard();
  const started = performance.now();
  let sequence = null;
  let playing = -1;

  function frame() {
    const t = (performance.now() - started) / 1000;
    if (dirty) {
      sequence = viz.compile(toJSON());
      dirty = false;
    }
    viz.render(sequence, t).forEach((color, c) => {
      const shown = guard.filter(c, viz.luminance(viz.toLinear(color)), color, t);
      if (cubeEls[c]) {
        cubeEls[c].style.backgroundColor =
          'rgb(' + shown.map(v => Math.round(v * 255)).join(',') + ')';
      }
    });
    const now = viz.stepAt(sequence, t);
    if (now !== playing) {
      Array.from(root.children).forEach((card, i) => card.classList.toggle('playing', i === now));
      playing = now;
    }
    // the sign runs on its own clock, whatever the cubes do
    const lit = viz.signFrame(t);
    lampEls.forEach(lamp => lamp.classList.toggle('on', lit[+lamp.dataset.sign]));
    const phase = data.table.sign.phases[viz.signPhase(t)][0];
    const angle = phase in ANGLE ? ANGLE[phase] : -90;
    hammer.setAttribute('transform', 'rotate(' + angle + ' ' + PIVOT + ')');
    sparks.setAttribute('opacity', lit[4] ? '1' : '0');
    requestAnimationFrame(frame);
  }

  draw();
  requestAnimationFrame(frame);
})();
