/* Lichtfabriek preview math: the JavaScript twin of shared/animation.py (V23).
 *
 * Same evaluators, same order of arithmetic, no numbers of its own: every
 * constant comes from the table the server exports (animation.export_table()).
 * tests/test_visualizer_parity.py runs both implementations on the same
 * inputs. Change the two files together.
 *
 * Usage: const viz = LichtViz.create(table);
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.LichtViz = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function create(table) {
    const LIM = table.limits;
    const PRIMITIVES = table.primitives;
    const SIGN = table.sign;
    const TWO_PI = 2.0 * Math.PI;

    // ---- helpers ----

    const clamp = (x, lo, hi) => (x < lo ? lo : x > hi ? hi : x);
    const frac = x => x - Math.floor(x);

    function mix32(x) {
      x ^= x >>> 16;
      x = Math.imul(x, 0x7feb352d);
      x ^= x >>> 15;
      x = Math.imul(x, 0x846ca68b);
      x ^= x >>> 16;
      return x >>> 0;
    }

    // deterministic uniform value in [0, 1) for slot k of a seeded primitive
    function rnd(seed, k, stream) {
      let h = mix32((seed ^ 0x9e3779b9) >>> 0);
      h = mix32((h ^ (k >>> 0)) >>> 0);
      h = mix32((h ^ Math.imul(stream, 0x85ebca6b)) >>> 0);
      return h / 4294967296.0;
    }

    function hsv(h, v) {
      const h6 = h * 6.0;
      const whole = Math.floor(h6);
      const f = h6 - whole;
      const q = 1.0 - f;
      const rgb = [[1.0, f, 0.0], [q, 1.0, 0.0], [0.0, 1.0, f],
                   [0.0, q, 1.0], [f, 0.0, 1.0], [1.0, 0.0, q]][((whole % 6) + 6) % 6];
      return [rgb[0] * v, rgb[1] * v, rgb[2] * v];
    }

    function scale(color, k) {
      return [clamp(color[0] / 255.0 * k, 0.0, 1.0),
              clamp(color[1] / 255.0 * k, 0.0, 1.0),
              clamp(color[2] / 255.0 * k, 0.0, 1.0)];
    }

    function bright(spec, p) {
      return clamp(p.brightness ?? spec.brightness ?? 1.0, 0.0, LIM.max_brightness);
    }

    function palette(spec, p) {
      return (p.colors && p.colors.length) ? p.colors : spec.palette;
    }

    // animation position in cycles (unbounded), offset included
    function phase(spec, t, p, n) {
      const speed = clamp(p.speed ?? 1.0, LIM.min_speed, LIM.max_speed);
      const offset = p.offset ?? 0.0;
      return t * speed / (spec.cycle * (n ?? 1)) + (offset - Math.floor(offset));
    }

    // 0 -> 1 -> 0 over one cycle, starting dark
    const swell = w => 0.5 - 0.5 * Math.cos(TWO_PI * w);

    // ---- evaluators: (spec, t, params) -> [r, g, b] in 0..1 ----

    const KINDS = {
      off: () => [0.0, 0.0, 0.0],

      solid: (spec, t, p) => scale(palette(spec, p)[0], bright(spec, p)),

      hue: (spec, t, p) => hsv(frac(phase(spec, t, p)), bright(spec, p)),

      blink: (spec, t, p) => (frac(phase(spec, t, p)) < spec.duty
        ? scale(palette(spec, p)[0], bright(spec, p))
        : [0.0, 0.0, 0.0]),

      alternate: (spec, t, p) => {
        const pal = palette(spec, p), n = pal.length;
        const u = frac(phase(spec, t, p, n)) * n;
        return scale(pal[Math.min(n - 1, Math.floor(u))], bright(spec, p));
      },

      breathe: (spec, t, p) => {
        const pal = palette(spec, p), n = pal.length;
        const u = frac(phase(spec, t, p, n)) * n;
        const i = Math.floor(u);
        return scale(pal[Math.min(n - 1, i)], bright(spec, p) * swell(u - i));
      },

      fade: (spec, t, p) => {
        const pal = palette(spec, p), n = pal.length;
        const u = frac(phase(spec, t, p, n)) * n;
        const i = Math.floor(u);
        const f = u - i;
        const a = pal[Math.min(n - 1, i)];
        const b = pal[(Math.min(n - 1, i) + 1) % n];
        return scale([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f,
                      a[2] + (b[2] - a[2]) * f], bright(spec, p));
      },

      sine: (spec, t, p) => {
        let pal = palette(spec, p);
        if (pal.length < 2) pal = spec.palette;
        const a = pal[0], b = pal[1];
        const m = swell(frac(phase(spec, t, p)));
        return scale([a[0] + (b[0] - a[0]) * m, a[1] + (b[1] - a[1]) * m,
                      a[2] + (b[2] - a[2]) * m], bright(spec, p));
      },

      glow: (spec, t, p) => {
        const level = 0.7 + 0.3 * rnd(p.seed ?? 0, 0, 0);
        return scale(spec.color,
                     bright(spec, p) * level * swell(frac(phase(spec, t, p))));
      },

      jump: (spec, t, p) => {
        const k = Math.floor(phase(spec, t, p));
        return hsv(rnd(p.seed ?? 0, k, 0), bright(spec, p));
      },

      twinkle: (spec, t, p) => {
        const seed = p.seed ?? 0;
        const k = Math.floor(phase(spec, t, p));
        if (rnd(seed, k, 0) >= spec.density) return [0.0, 0.0, 0.0];
        const pal = palette(spec, p), n = pal.length;
        return scale(pal[Math.min(n - 1, Math.floor(rnd(seed, k, 1) * n))],
                     bright(spec, p));
      },

      // candle flicker: a slow level per slot plus a small fast shimmer
      flicker: (spec, t, p) => {
        const seed = p.seed ?? 0;
        const x = phase(spec, t, p);
        const k = Math.floor(x);
        const f = x - k;
        const s = f * f * (3.0 - 2.0 * f);
        const a0 = 0.5 + 0.45 * rnd(seed, k, 0);
        const a1 = 0.5 + 0.45 * rnd(seed, k + 1, 0);
        const y = x * 4.0;
        const k2 = Math.floor(y);
        const f2 = y - k2;
        const s2 = f2 * f2 * (3.0 - 2.0 * f2);
        const b0 = (rnd(seed, k2, 1) - 0.5) * 0.1;
        const b1 = (rnd(seed, k2 + 1, 1) - 0.5) * 0.1;
        const level = clamp(a0 + (a1 - a0) * s + b0 + (b1 - b0) * s2, 0.0, 1.0);
        return scale(spec.color, bright(spec, p) * level);
      },
    };

    // color [r, g, b] (0..1, before gamma) of primitive `name` at time t
    function evaluate(name, t, params) {
      const spec = PRIMITIVES[name];
      return KINDS[spec.kind](spec, t, params);
    }

    // ---- sequences (V21) ----

    function specKey(spec) {
      if (spec == null) return null;
      const p = spec.params || {};
      return JSON.stringify([spec.primitive, p.speed ?? null, p.brightness ?? null,
                             p.offset ?? null, p.seed ?? null, p.colors ?? null]);
    }

    // Compile steps: per cube and step, which primitive shows and where its
    // animation clock started (null = the pattern clock, never restarting).
    function compile(steps) {
      const n = steps.length;
      const starts = [];
      let total = 0.0;
      for (const step of steps) {
        starts.push(total);
        total += step.duration_s;
      }
      const cubes = [];
      for (let c = 0; c < LIM.num_cubes; c++) {
        const effective = [];
        let current = null;
        for (const step of steps) {
          const spec = step.cubes[c];
          if (spec != null) current = spec;
          effective.push(current);
        }
        const keys = effective.map(specKey);
        const same = keys.map((key, i) => key === keys[(i - 1 + n) % n]);
        const unchanging = same.every(Boolean);
        const row = [];
        for (let i = 0; i < n; i++) {
          if (unchanging) {
            row.push([effective[i], null]);
            continue;
          }
          let j = i;
          while (same[j]) j = (j - 1 + n) % n;
          row.push([effective[i], starts[j]]);
        }
        cubes.push(row);
      }
      return { starts, total, cubes };
    }

    // index of the step showing at pattern time t
    function stepAt(seq, t) {
      const tt = t - Math.floor(t / seq.total) * seq.total;
      let i = seq.starts.length - 1;
      while (i > 0 && seq.starts[i] > tt) i--;
      return i;
    }

    // colors of the cubes at pattern time t (seconds since the start)
    function render(seq, t) {
      const tt = t - Math.floor(t / seq.total) * seq.total;
      const i = stepAt(seq, t);
      return seq.cubes.map(row => {
        const spec = row[i][0], anchor = row[i][1];
        if (spec == null) return [0.0, 0.0, 0.0];
        let ta;
        if (anchor == null) {
          ta = t;
        } else {
          ta = tt - anchor;
          if (ta < 0) ta += seq.total;
        }
        return evaluate(spec.primitive, ta, spec.params || {});
      });
    }

    // ---- light output: gamma + flash guard (V14) ----

    function toLinear(color, gamma) {
      const g = gamma ?? LIM.gamma;
      return color.map(c => Math.pow(clamp(c, 0.0, 1.0), g));
    }

    function luminance(linear) {
      return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    }

    // Holds a cube's output when it would flash more than three times a
    // second: at most flash_max_reversals large luminance changes of
    // alternating direction per flash_window seconds.
    class FlashGuard {
      constructor(cubes) {
        this.state = [];
        for (let i = 0; i < (cubes ?? LIM.num_cubes); i++) {
          this.state.push({ direction: 0, extreme: 0.0, shown: null, times: [] });
        }
        this.holds = 0;
      }

      filter(index, lum, value, now) {
        const s = this.state[index];
        if (s.shown === null) {
          s.extreme = lum;
          s.shown = value;
          return value;
        }
        const delta = lum - s.extreme;
        if (s.direction !== 0 && delta * s.direction >= 0) {
          s.extreme = lum;
        } else if (Math.abs(delta) >= LIM.flash_threshold) {
          while (s.times.length && s.times[0] <= now - LIM.flash_window) s.times.shift();
          if (s.times.length >= LIM.flash_max_reversals) {
            this.holds += 1;
            return s.shown;
          }
          s.times.push(now);
          s.direction = delta > 0 ? 1 : -1;
          s.extreme = lum;
        }
        s.shown = value;
        return value;
      }
    }

    // ---- sign: the fixed hammer animation ----

    let signCycle = 0.0;
    for (const entry of SIGN.phases) signCycle += entry[1];

    function signPhase(t) {
      const x = t - Math.floor(t / signCycle) * signCycle;
      let end = 0.0;
      for (let i = 0; i < SIGN.phases.length; i++) {
        end += SIGN.phases[i][1];
        if (x < end) return i;
      }
      return SIGN.phases.length - 1;
    }

    // the five sign outputs [anvil, raised, swing, impact, sparks] at time t
    function signFrame(t) {
      const lit = SIGN.phases[signPhase(t)][2];
      return SIGN.outputs.map((_, i) => lit.includes(i));
    }

    return { evaluate, compile, render, stepAt, toLinear, luminance, FlashGuard,
             signPhase, signFrame, rnd, table };
  }

  return { create };
});
