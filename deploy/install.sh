#!/usr/bin/env bash
# Lichtfabriek kubusd installer for Raspberry Pi OS (Pi Zero W, systemd).
#
#   sudo KUBUSD_VERSION=<tag> ./install.sh            install or upgrade from GitHub
#   sudo KUBUSD_TARBALL=<file.tar.gz> ./install.sh    the same from a local file
#                                                     (its .sha256 next to it)
#   sudo ./install.sh --rollback                      back to the previous release
#
# The release tarball is SHA256-verified before anything is touched (V10).
# Running it again is safe. Under the prefix:
#
#   releases/<version>/    one release: code plus its Python environment
#   current  -> the release in use (the systemd unit points here)
#   previous -> the release before it, kept for rollback
#   kubusd.env             your configuration, never overwritten
#   data/                  runtime state (SQLite), never overwritten
#
# No host paths are baked into the repo (V20): everything below can be set
# from the environment.
set -euo pipefail

PREFIX="${KUBUSD_PREFIX:-/opt/lichtfabriek}"
RUN_USER="${KUBUSD_USER:-lichtfabriek}"
BASE_URL="${KUBUSD_RELEASE_URL:-https://github.com/stevanov/lichtfabriek/releases/download}"
SYSTEMD_DIR="${KUBUSD_SYSTEMD_DIR:-/etc/systemd/system}"
PYTHON="${KUBUSD_PYTHON:-python3}"
VERSION="${KUBUSD_VERSION:-}"
TARBALL="${KUBUSD_TARBALL:-}"
SKIP_APT="${KUBUSD_SKIP_APT:-0}"

ENV_FILE="$PREFIX/kubusd.env"
DATA_DIR="$PREFIX/data"
VERSION_RE='^v[0-9]{2}\.[0-9]{2}_[0-9]+\.[0-9]+(-(alpha|beta|rc)[0-9]+)?$'
TMP=""

say()  { printf '==> %s\n' "$*"; }
warn() { printf '!!! %s\n' "$*" >&2; }
die()  { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

cleanup() { if [ -n "$TMP" ]; then rm -rf "$TMP"; fi; }
trap cleanup EXIT

preflight() {
  [ "$(id -u)" -eq 0 ] || die "run this as root (sudo)"
  local tool
  for tool in tar sha256sum sed systemctl "$PYTHON"; do
    command -v "$tool" >/dev/null 2>&1 || die "'$tool' is needed but not installed"
  done
  "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "Python 3.11 or newer is needed ($("$PYTHON" -V 2>&1) found)"
}

# The output driver the env file asks for (pigpio unless it says otherwise).
driver() {
  local value=""
  if [ -f "$ENV_FILE" ]; then
    value="$(sed -n 's/^OUTPUT_DRIVER=//p' "$ENV_FILE" | tail -n 1 | tr -d "\"' \r")"
  fi
  printf '%s' "${value:-pigpio}"
}

resolve_version() {
  if [ -n "$TARBALL" ]; then
    [ -f "$TARBALL" ] || die "no such file: $TARBALL"
    local base
    base="$(basename "$TARBALL")"
    base="${base#lichtfabriek-}"
    VERSION="${VERSION:-${base%.tar.gz}}"
  fi
  [ -n "$VERSION" ] || die "set KUBUSD_VERSION (a release tag, e.g. v26.11_0.0-beta1) or KUBUSD_TARBALL"
  [[ "$VERSION" =~ $VERSION_RE ]] || die "'$VERSION' is not a release version"
}

fetch() {
  local name="lichtfabriek-$VERSION"
  TMP="$(mktemp -d)"
  if [ -n "$TARBALL" ]; then
    say "using $TARBALL"
    cp "$TARBALL" "$TMP/$name.tar.gz"
    cp "${TARBALL%.tar.gz}.sha256" "$TMP/$name.sha256" 2>/dev/null \
      || die "the checksum file ${TARBALL%.tar.gz}.sha256 is missing"
  else
    command -v curl >/dev/null 2>&1 || die "'curl' is needed to download the release"
    say "downloading release $VERSION"
    curl -fsSL --retry 3 -o "$TMP/$name.tar.gz" "$BASE_URL/$VERSION/$name.tar.gz" \
      || die "cannot download $BASE_URL/$VERSION/$name.tar.gz"
    curl -fsSL --retry 3 -o "$TMP/$name.sha256" "$BASE_URL/$VERSION/$name.sha256" \
      || die "cannot download the checksum of release $VERSION"
  fi
  say "verifying the checksum (V10)"
  ( cd "$TMP" && sha256sum -c "$name.sha256" >/dev/null ) \
    || die "checksum mismatch: the release file is damaged or was tampered with"
}

install_packages() {
  if [ "$SKIP_APT" = "1" ]; then
    return 0
  fi
  if ! command -v apt-get >/dev/null 2>&1; then
    warn "no apt-get here: python3-venv, PyNaCl and paho-mqtt must already be installed"
    return 0
  fi
  say "installing system packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq || warn "apt-get update failed; using the package lists that are there"
  apt-get install -y -qq --no-install-recommends \
      python3 python3-venv python3-nacl python3-paho-mqtt \
    || warn "apt could not install the Python packages; pip will be tried"
  if [ "$(driver)" = "pigpio" ]; then
    if apt-get install -y -qq --no-install-recommends pigpiod python3-pigpio; then
      systemctl enable --now pigpiod >/dev/null 2>&1 \
        || warn "could not enable pigpiod: sudo systemctl enable --now pigpiod"
    else
      warn "pigpio is not in apt on this system (it is on 32-bit Raspberry Pi OS)."
      warn "Install pigpio yourself, or use a PCA9685 board: OUTPUT_DRIVER=pca9685"
    fi
  fi
}

ensure_user() {
  if ! id "$RUN_USER" >/dev/null 2>&1; then
    say "creating user $RUN_USER"
    useradd --system --home-dir "$PREFIX" --shell /usr/sbin/nologin "$RUN_USER"
  fi
  # the PCA9685 driver needs the I2C bus; harmless otherwise
  if getent group i2c >/dev/null 2>&1; then
    usermod -a -G i2c "$RUN_USER" || warn "could not add $RUN_USER to group i2c"
  fi
}

# Unpack and build the release next to the live one; nothing running is
# touched until it is known to be complete.
unpack() {
  local name="lichtfabriek-$VERSION"
  local stage="$PREFIX/releases/.staging-$VERSION"
  local dest="$PREFIX/releases/$VERSION"
  local py="$stage/.venv/bin/python"
  local needed
  mkdir -p "$PREFIX/releases"
  rm -rf "$stage"
  mkdir "$stage"
  tar -xzf "$TMP/$name.tar.gz" -C "$stage" --strip-components=1 --no-same-owner
  for needed in kubusd/__main__.py kubusd/.env.example shared/crypto.py \
                deploy/kubusd.service requirements.txt VERSION; do
    [ -f "$stage/$needed" ] || die "this is not a Lichtfabriek release tarball ($needed is missing)"
  done
  [ "$(tr -d '[:space:]' < "$stage/VERSION")" = "$VERSION" ] \
    || die "the tarball contains version $(cat "$stage/VERSION"), not $VERSION"

  say "building the Python environment"
  # --system-site-packages: the apt packages are used as they are, so on
  # Raspberry Pi OS pip has nothing to download or compile
  "$PYTHON" -m venv --system-site-packages "$stage/.venv" \
    || die "cannot create a virtual environment (is python3-venv installed?)"
  "$py" -m pip install --quiet --disable-pip-version-check --no-input \
      -r "$stage/requirements.txt" \
    || warn "pip could not install everything (no network?); checking what is there"
  ( cd "$stage" && "$py" -c 'import nacl.bindings, paho.mqtt.client, kubusd.__main__, shared.crypto' ) \
    || die "the Python environment is incomplete: PyNaCl and paho-mqtt are required"
  if [ "$(driver)" = "pigpio" ] && ! "$py" -c 'import pigpio' 2>/dev/null; then
    warn "the pigpio Python module is missing: kubusd will run but cannot drive the LEDs"
  fi
  ( cd "$stage" && "$py" -m compileall -q kubusd shared ) || true

  # the environment is only ever used as '<release>/.venv/bin/python -m ...',
  # which keeps working after the move
  local old="$PREFIX/releases/.replaced-$VERSION"
  rm -rf "$old"
  if [ -e "$dest" ]; then
    mv "$dest" "$old"
  fi
  mv "$stage" "$dest"
  rm -rf "$old"
}

# What a symlink under the prefix points to ("" when it is not there).
target_of() {
  if [ -L "$PREFIX/$1" ]; then readlink "$PREFIX/$1"; fi
}

# Point 'current' at a release, atomically.
activate() {
  ln -sfn "releases/$1" "$PREFIX/.current.new"
  mv -T "$PREFIX/.current.new" "$PREFIX/current"
}

ensure_config() {
  mkdir -p "$DATA_DIR"
  chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
  if [ ! -f "$ENV_FILE" ]; then
    cp "$PREFIX/current/kubusd/.env.example" "$ENV_FILE"
    say "created $ENV_FILE"
  fi
  chown "$RUN_USER:$RUN_USER" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
}

write_unit() {
  sed -e "s|__KUBUSD_USER__|$RUN_USER|g" \
      -e "s|__KUBUSD_INSTALL_DIR__|$PREFIX/current|g" \
      -e "s|__KUBUSD_PYTHON__|$PREFIX/current/.venv/bin/python|g" \
      -e "s|__KUBUSD_ENV_FILE__|$ENV_FILE|g" \
      -e "s|__KUBUSD_DATA_DIR__|$DATA_DIR|g" \
      "$PREFIX/current/deploy/kubusd.service" > "$SYSTEMD_DIR/kubusd.service"
  systemctl daemon-reload
  systemctl enable kubusd >/dev/null 2>&1 || warn "could not enable the kubusd unit"
}

configured() {
  grep -Eq '^PAYLOAD_KEY=.+' "$ENV_FILE"
}

# Restart and make sure it stays up. 'systemctl restart' only returns
# success once kubusd has reported READY=1.
start_service() {
  systemctl restart kubusd || return 1
  local _
  for _ in 1 2 3; do
    sleep 2
    systemctl is-active --quiet kubusd || return 1
  done
}

prune() {
  local keep_a keep_b dir
  keep_a="$(target_of current)"
  keep_b="$(target_of previous)"
  for dir in "$PREFIX"/releases/* "$PREFIX"/releases/.staging-* "$PREFIX"/releases/.replaced-*; do
    [ -e "$dir" ] || continue
    case "releases/$(basename "$dir")" in
      "$keep_a"|"$keep_b") ;;
      *) rm -rf "$dir" ;;
    esac
  done
}

report_failure() {
  warn "kubusd did not start. Its last log lines:"
  journalctl -u kubusd -n 25 --no-pager >&2 || true
}

install_release() {
  resolve_version
  fetch
  ensure_user
  install_packages
  unpack

  local before
  before="$(target_of current)"
  activate "$VERSION"
  if [ -n "$before" ] && [ "$before" != "releases/$VERSION" ] && [ -d "$PREFIX/$before" ]; then
    ln -sfn "$before" "$PREFIX/previous"
  fi
  ensure_config
  write_unit

  if ! configured; then
    prune
    warn "PAYLOAD_KEY is not set in $ENV_FILE: kubusd is installed but NOT started."
    warn "Put in the same key as the console (generate one with"
    warn "  $PREFIX/current/.venv/bin/python -m kubusd keygen"
    warn "run from $PREFIX/current), then: sudo systemctl start kubusd"
    return 0
  fi
  say "starting kubusd $VERSION"
  if start_service; then
    prune
    say "kubusd $VERSION is running (logs: journalctl -u kubusd -f)"
    return 0
  fi
  report_failure
  if [ -n "$before" ] && [ "$before" != "releases/$VERSION" ] && [ -d "$PREFIX/$before" ]; then
    warn "going back to ${before#releases/}"
    activate "${before#releases/}"
    write_unit
    systemctl restart kubusd || warn "the previous release does not start either"
  fi
  die "release $VERSION was installed but does not run"
}

rollback() {
  local now back
  now="$(target_of current)"
  back="$(target_of previous)"
  [ -n "$back" ] && [ -d "$PREFIX/$back" ] || die "there is no previous release to go back to"
  say "going back from ${now#releases/} to ${back#releases/}"
  activate "${back#releases/}"
  if [ -n "$now" ] && [ -d "$PREFIX/$now" ]; then
    ln -sfn "$now" "$PREFIX/previous"
  fi
  ensure_config
  write_unit
  if configured; then
    start_service || { report_failure; die "the previous release does not start"; }
    say "kubusd ${back#releases/} is running"
  fi
}

case "${1:-}" in
  "")         preflight; install_release ;;
  --rollback) preflight; rollback ;;
  -h|--help)  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)          die "unknown argument '$1' (try --help)" ;;
esac
