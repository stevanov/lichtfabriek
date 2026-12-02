# Lichtfabriek

```
.-------..___  
  '-._     :_.-' 
      ) _ (      
     '-' '-'     
```

Lichtfabriek drives the 3 RGB cubes (1 m³ / 1000 liter each) and the analog
LED sign at Stadsfabriek makerspace in Alkmaar. Two services in one monorepo:

| Service | Where | What |
|---|---|---|
| **kubusd** | Raspberry Pi Zero W v1.1 (armv6, headless) | Daemon driving the 9 PWM channels (3 strips × RGB) + 5 on/off sign outputs. Receives patterns over MQTT, keeps animating on its own when offline. |
| **console** | your server (Docker) | Flask web app: users build patterns and publish them immediately; admins see who published what, can revoke the live pattern, ban users and control the sign. |

A pattern is a looping sequence of steps; in each step every cube runs one of
15 built-in primitives (rainbow, pulse, fade, fire, strobe, ...) with its own
speed, brightness, color and phase offset. The console sends patterns to
kubusd over MQTT in an authenticated, encrypted envelope; the broker is
configurable (v1 uses a public broker). kubusd reports back what it is
showing, so the console displays the Pi's real state.

## Layout

```
kubusd/     the Pi daemon (headless)
console/    the Flask web app
shared/     what both use: payload crypto, message schema, animation model
deploy/     systemd unit, install.sh for the Pi, build-release.sh
tests/      the test suite
SPEC.md     the design: constraints, interfaces, invariants (V1...), bug log
```

`shared/animation.py` is the single definition of what the cubes show;
`console/static/viz.js` is its JavaScript twin for the live preview. Tests run
both on the same inputs.

## Quick start (development, no hardware)

Needs Python >= 3.11 and, for the preview tests, Node.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Run the whole thing locally: a broker, the console, and kubusd in simulator
mode (the cubes and the sign drawn in the terminal).

```bash
docker run -d --name lf-broker -p 127.0.0.1:1883:1883 eclipse-mosquitto:2 \
    mosquitto -c /mosquitto-no-auth.conf

KEY="$(.venv/bin/python -m kubusd keygen)"

cp kubusd/.env.example .env                  # then set PAYLOAD_KEY=<that key>
.venv/bin/python -m kubusd sim --config .env

cp console/.env.example console/.env         # same PAYLOAD_KEY, plus SECRET_KEY
.venv/bin/python -m console                  # and ADMIN_PASSWORD; http://localhost:5001
```

Log in as `admin` with `ADMIN_PASSWORD`; the first login asks for a new
password. `docker compose --profile dev up --build` runs the console and a
broker in containers instead (then use `MQTT_BROKER=broker` in `console/.env`).

## Hardware

14 outputs: 9 PWM channels (cube 0 R, G, B / cube 1 R, G, B / cube 2 R, G, B)
and 5 on/off outputs for the sign (anvil, hammer raised, mid-swing, impact,
sparks). **Cube 0 is the topmost tank**, 1 the middle, 2 the bottom.

Each output switches its LEDs through a logic-level N-channel MOSFET (gate to
the output through a small series resistor, a 10 kΩ pull-down from gate to
ground, grounds joined). Nothing is powered from the Pi.

Two ways to reach the outputs, chosen with `OUTPUT_DRIVER`:

- **`pigpio`** (default): the Pi's GPIO pins through the pigpio daemon, which
  gives hardware-timed PWM on any pin. `PWM_PINS` and `SIGN_PINS` are BCM
  numbers. The defaults (17, 27, 22, 23, 24, 25, 16, 20, 21 and 12, 13, 18,
  19, 26) are low at power-up, so the LEDs stay dark until kubusd runs, and
  they leave I2C, SPI and the serial console free. GPIO 0-8 are pulled high
  at power-up: outputs on those pins are on until kubusd starts.
- **`pca9685`**: a PCA9685 board (16 channels, 12 bit, on I2C) drives all 14
  outputs; no pigpio needed. Power the board's logic from the Pi's 3.3 V,
  tie its OE pin to ground, enable I2C with `raspi-config`.

The LED brightness is gamma-corrected (`LED_GAMMA`, default 2.2), so a color
looks on the cubes as it does in the console's preview. `PWM_ACTIVE_LOW=1` /
`SIGN_ACTIVE_LOW=1` are for driver stages that invert (relay boards).

Flash safety: no cube flashes more than three times per second. Every
primitive stays at or under 2.5 flashes per second at any speed the console
or the Pi accepts, and a guard on the Pi's output holds that limit for whole
patterns as well. The preview applies the same guard.

## Install on the Pi

Raspberry Pi OS Lite, **32-bit** (the Pi Zero W cannot run 64-bit), Trixie or
Bookworm. Releases are public, so nothing needs an account.

```bash
TAG=v26.11_0.0-beta1    # the release to install: this one or any newer tag
curl -fsSLO "https://raw.githubusercontent.com/stevanov/lichtfabriek/$TAG/deploy/install.sh"
sudo KUBUSD_VERSION="$TAG" bash install.sh
```

The installer downloads the release, checks its SHA256, installs what kubusd
needs with apt (Python packages and, for the pigpio driver, `pigpiod`: no
compiling on the Pi), creates the `lichtfabriek` user and the `kubusd`
service. Everything lives under `/opt/lichtfabriek` (`KUBUSD_PREFIX` to
change):

```
releases/<version>/   one release and its Python environment
current, previous     the release in use, and the one before it
kubusd.env            your configuration: never overwritten
data/                 runtime state (SQLite): never overwritten
```

After the first install kubusd is not started yet. Fill in the configuration
and start it:

```bash
sudoedit /opt/lichtfabriek/kubusd.env      # PAYLOAD_KEY, MQTT_BROKER, MQTT_TOPIC_PREFIX, pins
sudo systemctl start kubusd
journalctl -u kubusd -f
```

`PAYLOAD_KEY` must be the same on the Pi and in the console. Generate one
with `python -m kubusd keygen` (on the Pi: from `/opt/lichtfabriek/current`,
with `.venv/bin/python`). On a public broker also choose your own
`MQTT_TOPIC_PREFIX`, the same on both sides.

Check the wiring with the smoke test, which lights each output in turn
(stop the service first, so the two do not fight over the outputs):

```bash
sudo systemctl stop kubusd
cd /opt/lichtfabriek/current
sudo -u lichtfabriek .venv/bin/python -m kubusd smoke --config /opt/lichtfabriek/kubusd.env
sudo systemctl start kubusd
```

Upgrading is the same install command with a newer tag; configuration and
state stay. Keep the console on the same release (see below). A release that
does not start is backed out by the installer, and
`sudo bash install.sh --rollback` goes back to the previous release by hand.
To install without internet on the Pi, copy the release's `.tar.gz` and
`.sha256` over and run `sudo KUBUSD_TARBALL=<file.tar.gz> bash install.sh`.

kubusd runs fine without a network: it shows the last pattern it received (or
the built-in rainbow on first boot) and picks up the current pattern from the
broker when it gets back online.

## Run the console

```bash
cp console/.env.example console/.env     # fill in SECRET_KEY, ADMIN_PASSWORD, PAYLOAD_KEY,
docker compose up -d --build             # MQTT_BROKER and MQTT_TOPIC_PREFIX
```

Build it from the same release the Pi runs (`git checkout <tag>` first). The
console and the Pi only understand each other when they speak the same
message format; a release that changes it says so in the changelog, and then
both have to be upgraded together. Until they match, the Pi ignores what the
console publishes, and both say why: the status strip in the console, and
`journalctl -u kubusd` on the Pi.

The image runs gunicorn as an unprivileged user and keeps its database in a
Docker volume. Put a reverse proxy with HTTPS in front of it for anything but
local use, and set `COOKIE_SECURE=1` and `TRUST_PROXY=1`. Accounts are created
by an admin; a password an admin chose has to be replaced at first login.

The strip at the top of the Patterns and Admin pages is what the Pi last
reported: online or not, what it shows, and anything that needs attention (a
refused message, an LED driver that does not answer, an unset clock, a Pi on
another release than the console). When the console cannot read the Pi's
status at all, the strip says what is wrong with it: another message format
(the two run different releases) or another key (`PAYLOAD_KEY` or `KEY_ID`
differ). On a public broker such a message can also be somebody else's, so it
is a hint, and it is not shown while the Pi's own status keeps arriving.

## What the broker can and cannot do

Every message is sealed with ChaCha20-Poly1305 under the shared key, bound to
its topic and carrying a counter. A broker, or anyone else on a public one,
cannot read a pattern, change it, move it to another topic or replay an old
one. They can see that messages are sent, and they can overwrite the retained
message with rubbish: the Pi ignores that and keeps showing its last good
pattern, and the next publish from the console puts things right. No names or
IP addresses ever leave the console.

If the Pi refuses everything as "replay" after the console lost its database
*and* its clock was wrong, run `python -m kubusd reset-counters --config
<env file>` on the Pi and restart kubusd.

## Notes for contributors

Initial build (grill + spec + scaffold + both services, 2026-11-26) was written
by the **DeepSeek V4 Flash 0731** model, with the design reviewed by two other
models (gpt-6-luna, claude-sonnet-5.5). Not all code is original: verify any
`from shared` imports and the deploy scripts against the SPEC before trusting
them blindly. See `AGENTS.md` for how to work in this repo.

## License

MIT — see `LICENSE`.
