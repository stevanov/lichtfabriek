# Changelog

All notable changes to Lichtfabriek. Format: reverse chronological.
Versions follow `RELEASING.md` (v26.11_0.0-alphaN → betaN → rcN → v26.11_0.0).

## Unreleased

### Added

- **The console says when it and the Pi do not match.** A Pi on a release
  with another message format, or with another key, used to look exactly
  like no Pi at all ("No status from the Pi yet."). The status strip now says
  why the Pi's status cannot be read: another message format (the two run
  different releases), another `KEY_ID`, or a seal that does not open with
  the console's `PAYLOAD_KEY`. A Pi that reports another release than the
  console's own is flagged as well. On a public broker an unreadable message
  can be somebody else's, so this is a hint, and it stays away while the
  Pi's own status keeps arriving.
- kubusd's log names a console on another release (`envelope version 3, this
  is version 2: the sender runs another release`) instead of an unsupported
  version number.

## v26.11_0.0-beta1 — 2026-12-02

Fixes for the full review of 2026-12-02 (bug list: SPEC.md §B). Until now no
release could actually be installed and run on a Pi; this one is the first
that can.

A beta: feature-complete and verified in CI (the tests, an install under a
real systemd, the console image), but not yet run on a Pi with the cubes and
the sign attached. That field test is what stands between this and a release
candidate.

**Upgrade the console and the Pi together.** The message envelope changed
(v2), so an older console and a newer kubusd, or the other way round, do not
understand each other.

### Changed behaviour

- **Speed is capped at 3 everywhere** (it was 20 on the server, 3 on the
  slider), and the base pace of the flashing primitives and of fade is
  retuned so that the top of the slider is the fastest safe speed: strobe,
  chase, knight, police and pulse run a 1.2 s cycle at speed 1 (0.4 s at
  speed 3), fade takes 0.6 s per color, random and sparkle 0.6 s per slot. No
  primitive makes more than 2.5 flashes per second any more.
- **fire** is a smooth candle flicker instead of rapid jumps;
  **random** jumps between fully saturated colors; **pulse** breathes up from
  dark and changes color in the dark; **chase** is lit a third of its cycle,
  so three cubes at offset 0 / 0.33 / 0.66 light up one at a time.
- **Animations no longer restart at step boundaries.** A cube keeps its
  animation running for as long as its primitive and settings stay the same,
  across steps and across the loop: a one-step rainbow no longer snaps back
  every loop. A cube that changes starts its new primitive from the
  beginning.
- **LED brightness is gamma-corrected** (`LED_GAMMA`, default 2.2): colors on
  the cubes now look like the preview. Set 1.0 for the old linear output.
- **Revoke returns to the default show** at once and for good, also after a
  reboot. It used to turn the cubes dark until the next reboot.
- **The sign runs 24/7 unless a schedule is set** (the code defaulted to
  18:00-23:00). A manual override is no longer retained on the broker and its
  hour counts from when it was sent.
- Seeded primitives (random, fire, sparkle, holiday) draw from a hash instead
  of an LCG: existing seeds give different, and now properly random, results.
- Patterns stored in the console with a speed above 3 can no longer be
  activated; open them with "Use as template" and publish them again.
- Default GPIO pins changed to ones that are low at power-up: 17, 27, 22, 23,
  24, 25, 16, 20, 21 (PWM) and 12, 13, 18, 19, 26 (sign). Set `PWM_PINS` and
  `SIGN_PINS` to keep an existing wiring.

### Added

- **Pi status in the console**: kubusd reports what it shows, the sign state,
  the LED driver's health and the last message it refused; the console shows
  whether the Pi is online and whether it followed the last publish.
- **PCA9685 output driver** (`OUTPUT_DRIVER=pca9685`) next to pigpio, and
  `PWM_ACTIVE_LOW` / `SIGN_ACTIVE_LOW` for inverting driver stages.
- **Flash guard**: a last-line limiter on the Pi's output (and in the
  preview) that holds any pattern to three flashes per second.
- Configurable topic prefix (`MQTT_TOPIC_PREFIX`) and per-installation client
  ids, for sharing a public broker.
- Console: delete a pattern, "Use as template", "My patterns", reset a
  user's password, a Pi status strip, `/healthz`.
- `kubusd keygen`, `kubusd reset-counters`; `kubusd smoke` uses the
  configured driver.
- `deploy/build-release.sh`, CI on every push, and a workflow that publishes
  the release files when a version tag is pushed.

### Fixed

- **kubusd never came up under systemd**: the unit is `Type=notify` but
  `READY=1` was never sent, so systemd killed it at the start timeout, over
  and over. It now reports ready after the first frame and feeds the watchdog
  a few times per timeout instead of on every frame.
- **The installer could not install a release**: the tarball's top directory
  was not stripped, and `pigpio` for Python was not installed. The installer
  is rewritten: dependencies from apt (nothing compiled on the Pi), releases
  side by side with `current` / `previous` links, configuration and state
  outside the releases, automatic back-out of a release that does not start,
  `--rollback`, install from a local file.
- **A console with a new database was refused by the Pi forever** (its
  counter restarted at 1) while reporting "published". Counters now follow
  the clock, in microseconds, so not even a burst of messages can leave a
  restarted console below what it sent before.
- The envelope's timestamp could be rewritten by anyone; the envelope now
  authenticates every header field and the timestamp window is gone (the Pi
  has no clock to check it against).
- A publish while the broker was unreachable was reported as failed and then
  delivered anyway at the next reconnect.
- kubusd crashed at startup on a stored pattern that newer rules refuse, on a
  `SIGN_SCHEDULE` of the wrong shape, and could lose its render loop to a
  pattern arriving mid-frame or to a message with absurd numbers.
- After a pigpiod restart the LEDs stayed dead until kubusd was restarted.
- SQLite was used from the render loop and from two threads without a lock; a
  corrupt database was moved aside without its WAL; a database that could
  not be opened kept kubusd from starting.
- Preview and Pi disagreed at high speed (two copies of the constants). Both
  now read one table and are compared over the whole range.
- Console: sessions of deleted or banned users stayed valid; logout was a
  GET; accounts created by an admin kept the admin's password; the only
  admin could ban itself; an invalid pattern threw away the editor's content;
  activate did not check stored patterns; messages were not translated.
- The console image could contain `console/.env` and ran the development
  server as root.
- A weak `PAYLOAD_KEY` was accepted.

### Corrections to the alpha4 notes

Some things listed under alpha4 did not hold: the watchdog change left the
service unable to start; "pigpio auto-reconnect" could not notice a dead
daemon; the preview and the Pi differed towards the top of the speed slider
for seven primitives; flash messages and eight editor strings were not
translated; the database migrations were not
transactional. All are fixed here.

## v26.11_0.0-alpha4 — 2026-11-27

- **Full-codebase review fixes** (gemini-4-argon delta review ×6, Kimi K3.1
  Pro blind review ×21 real, Claude Sonnet 5.5 full sweep — cross-checked):
  - Deployment: `Type=notify` watchdog fed from the render loop (a wedged
    loop restarts, a healthy one is never killed); install.sh preserves
    `kubusd.env` + SQLite data across upgrades (chmod 600) and refuses to
    start with a blank PAYLOAD_KEY; clean SIGTERM zeroes the LEDs.
  - Crash-proofing: per-primitive color arity (sine needs 2) + integer seed
    validation; render errors fall back to off instead of crash-looping on
    resume; persistence resolved by replay from off (matches the preview);
    alpha-DB migrations rebuild legacy tables into canonical steps.
  - Protocol: per-topic replay counters; retained/unsynced-clock messages
    skip the timestamp window; oversize rejected at the console; the
    never-implemented control topic removed; periodic TTL sweep.
  - Security: CSRF token on every POST; one rate-limit bucket covering
    login/activate/revoke; XFF last-hop only; forced password change is now
    a hard guard; `UnicodeDecodeError` → Reject; rate-limited audit writes.
  - Parity: seeded primitives share one LCG across Python + JS (preview now
    honors `seed`, holiday matches); primitive math extracted to
    `console/static/viz.js` (single source) with an exact node-parity test;
    pigpio auto-reconnect; strobe floor strictly < 3 Hz; paho pinned <2.
- **Dutch/English UI toggle** (alpha4 feature): lightweight dict catalog
  (`console/i18n.py`), EN default, cookie-persisted, console only.
- fix: the NL/EN toggle button read the wrong store (session instead of the
  `lf_lang` cookie) — the label now flips and the button toggles both ways.

## v26.11_0.0-alpha3 — 2026-11-26

- **Sign loop confirmed** (SPEC §C, `docs/sign-layout.svg`): hammer pivots at
  the bottom of its handle on the right of the anvil, swings CCW to the left,
  sparks flash up-left, then JUMPS back upright. Cycle ~3 s; the board never
  goes dark. Constants in `kubusd/scheduler.py`; the sign runs on its own
  clock in the visualizer.
- **Animator page** reworked to the physical layout: step editor left,
  physical rig right (hammer board on top, 3 true-cube IBC tanks stacked
  below). Cube 1 (index 0) = topmost tank (SPEC V24).
- **Step editor columns**: cube / primitive / color / brightness / speed /
  offset, with a per-cube **color picker** (single-color primitives only),
  **speed** (uniform multiplier, 1 = normal) and **offset** (phase shift as a
  fraction of one animation cycle — stagger cubes for a knight/chase sweep).
  Switching a primitive keeps the cube's speed/brightness/offset.
- **Sparkle is multi-color**: each flash picks a random palette color.
- **Primitive reference table** at the bottom of the page.
- **ANSI simulator** matches the same layout (sign LEDs top, cube stack right).
- **`.env.example`** added for kubusd + console (the contract referenced by
  install.sh/config/README/SPEC, V9/V20).
- **Console theme**: dark/light toggle + anvil favicon.
- **Gemini-4-argon review fixes** (6 findings): chase flash-rate cap + engine/
  preview parity + offset; no dead speed range (fire/random/fade unclamped);
  admin-password placeholder now rejected; offset full-cycle no-op; editor
  keep-row sliders disabled; SIM_COLS actually read.

## v26.11_0.0-alpha2 — 2026-11-26

- Patterns are now **sequences of steps** (looped), each with per-cube
  independent primitives (SPEC V21/V22). Cubes not set in a step persist their
  previous step's look.
- **5 new primitives**: random, fire, sparkle, huesweep, sine, strobe, police,
  knight, static (15 total).
- **Live visualizer** in the Console: 3 cubes + sign animate in the browser
  while authoring (mirrors kubusd engine, V23).
- Sequence safety bounds: max 20 steps, min step 0.5 s, max total 10 min (V14).
- Legacy single-primitive patterns still accepted (V22).

## v26.11_0.0-alpha1 — 2026-11-26

- Initial build of `kubusd` (Pi daemon) + `console` (Flask web app).
- Design: grill + ghce review 2026-11-26 (gpt-6-luna, claude-sonnet-5.5),
  V1–V20 in SPEC.md.
- Security (privacy review): reject placeholder `SECRET_KEY`/`ADMIN_PASSWORD`;
  guard open redirect on `?next=`.
- Migrated to GitHub (public), history rewritten: no private host refs,
  author = stevanov.
- Alpha/beta/rc pre-release ladder documented (RELEASING.md).
