# AGENTS.md

Guidance for AI agents (and humans) working in this repo. Keep it short; the
design lives in `SPEC.md`.

## Repo conventions

- **Two services, one monorepo**: `kubusd/` (Pi daemon, headless) and
  `console/` (Flask web app). Both are Python 3 (3.11 to 3.13: the Pi runs
  what Raspberry Pi OS ships). Shared code in `shared/`.
- **Git flow**: `feature/*` → `devel` → `master`. Never push directly to
  `master`; every release (alpha/beta/rc/final) is merged `devel` → `master`
  with `--no-ff` and tagged there (see `RELEASING.md`).
- **Versioning**: one version line `v<year>.<month>_<minor>.<bugfix>` with an
  optional `-(alpha|beta|rc)<n>` (regex
  `^v\d{2}\.\d{2}_\d+\.\d+(-(alpha|beta|rc)\d+)?$`). See `RELEASING.md`.
- **No hardware on dev**: test animation and MQTT with the simulator
  (`python -m kubusd sim`) or `OUTPUT_DRIVER=null`; the drivers are tested
  against fakes. Hardware smoke test = `python -m kubusd smoke`.
- **Env, never hard-coded config**: all config via `.env` (`.env.example` is
  the contract, and a test fails when it drifts from the code). Keys/secrets
  never committed.
- **The repo is public on GitHub** — `deploy/install.sh` pulls release
  tarballs from `github.com/stevanov/lichtfabriek` without auth. Never commit
  `.env` or PAYLOAD_KEY values; secrets stay out of the repo (V9).
- **V20: no absolute/host paths in the repo.** No `/home/`, `/mnt/c`,
  `/opt/...`, `/etc/...`, `/var/lib/...` in committed code or config. Defaults
  are relative (`./data/...`); the systemd unit is a template
  (`__KUBUSD_*__` placeholders) filled by `deploy/install.sh` at install time.

## Load-bearing invariants (from SPEC §V)

- V2/V13: MQTT messages are AEAD-authenticated + replay-counted before apply;
  invalid messages are dropped and rate-limited-logged, never interrupting the
  current pattern. The counter is the only replay protection: the Pi has no
  clock to check a timestamp against.
- V14: no cube flashes more than three times per second. Speed is capped at
  3 on both ends, every primitive stays at or under 2.5 flashes/s
  (`tests/test_flash_safety.py`), and the flash guard covers sequences. Never
  loosen a cap without a SPEC amendment.
- V19: IP + username never in the MQTT payload — console DB only.
- V9: AEAD crypto is ChaCha20-Poly1305 (PyNaCl, or `cryptography` for the
  same cipher); `key_id` in every message; key only in `.env`/secrets, never
  in compose.yaml or an image.
- V23: `shared/animation.py` and `console/static/viz.js` are twins. Change
  them together; numbers live only in the Python table.

## When editing

- If a change touches SPEC §V or the payload schema → update SPEC.md too
  (via the spec skill) and say so in the MR. A bug gets a row in §B.
- Keep patterns as built-in primitives + params; no raw frame data in v1.
- Tests: `python -m pytest`. Run before pushing to devel. Node is needed for
  the preview parity tests, bash + git for the installer rehearsal.
- Don't assume the Pi has internet, an RTC, or a working clock.
- The render loop must not block: no SQLite, no network, nothing that can
  raise out of it.
- Console pages are served with a Content-Security-Policy: no inline
  `<script>`, `<style>`, `style=` or `on...=`. Scripts and styles live in
  `console/static/`.
- Every string the console shows goes through `t()` and gets a Dutch entry
  in `console/i18n.py` (`tests/test_i18n.py` checks).

## Do NOT

- Don't add TLS requirements — v1 is payload-encryption-only (replay counter
  is the protection; see SPEC).
- Don't put broker credentials or PAYLOAD_KEY in code or compose.yaml.
- Don't self-register users — accounts are admin-created only.
- Don't run the console with more than one worker process: it holds one MQTT
  connection, one publish counter and its rate limits in memory.
