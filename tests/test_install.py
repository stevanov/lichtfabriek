"""Rehearsal of the release build and the Pi installer (V10, V20).

deploy/build-release.sh and deploy/install.sh are run for real, against a
throwaway prefix. Only what needs root or a network is replaced by small
stand-ins on PATH (systemctl, useradd, apt-get, chown, ...), and "python -m
venv" hands back the test interpreter, so no package is downloaded.
"""

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RELEASE_PATHS = ["kubusd", "shared", "deploy", "requirements.txt", "VERSION",
                 "LICENSE", "README.md", "CHANGELOG.md"]
KEY = "PAYLOAD_KEY=" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("git") or not shutil.which("bash"),
    reason="needs bash and git")


def run(cmd, cwd, env=None, check=True):
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if check and res.returncode != 0:
        raise AssertionError(f"{cmd} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    return res


def git(repo, *args):
    return run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], repo)


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    """A git repository holding the working tree as it is now."""
    repo = tmp_path_factory.mktemp("source")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".env", "data", "*.db")
    for name in RELEASE_PATHS + ["console", "tests"]:
        src = REPO / name
        if src.is_dir():
            shutil.copytree(src, repo / name, ignore=ignore)
        else:
            shutil.copy(src, repo / name)
    for script in ("install.sh", "build-release.sh"):
        path = repo / "deploy" / script
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    git(repo, "init", "-q", "-b", "devel")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "working tree")
    return repo


def build(source, version=None):
    """Run build-release.sh, optionally after bumping VERSION to `version`."""
    if version:
        (source / "VERSION").write_text(version + "\n")
        git(source, "commit", "-q", "-am", f"release {version}")
    out = run(["bash", "deploy/build-release.sh"], source).stdout.split()
    return source / out[0], source / out[1]


@pytest.fixture(scope="module")
def release(source):
    tarball, checksum = build(source)
    return tarball, checksum, (source / "VERSION").read_text().strip()


# ---- build-release.sh ----

def test_release_contains_what_the_pi_needs_and_nothing_else(release):
    tarball, checksum, version = release
    assert tarball.name == f"lichtfabriek-{version}.tar.gz"
    with tarfile.open(tarball) as tar:
        names = tar.getnames()
    top = {n.split("/")[1] for n in names if n.count("/") >= 1}
    assert {n.split("/")[0] for n in names} == {f"lichtfabriek-{version}"}
    assert top == set(RELEASE_PATHS), "no console, no tests, no docs"
    for needed in ("kubusd/__main__.py", "kubusd/.env.example", "shared/animation.py",
                   "deploy/install.sh", "deploy/kubusd.service"):
        assert f"lichtfabriek-{version}/{needed}" in names
    assert not [n for n in names if n.endswith((".env", ".db", ".pyc"))]


def test_checksum_file_is_what_sha256sum_expects(release):
    tarball, checksum, _ = release
    digest, name = checksum.read_text().split()
    assert name == tarball.name, "a bare file name, so it verifies wherever it is downloaded"
    assert digest == hashlib.sha256(tarball.read_bytes()).hexdigest()
    run(["sha256sum", "-c", checksum.name], tarball.parent)


def test_release_notes_are_this_versions_changelog_section(source, release):
    """The release page shows what the changelog says about the version."""
    import re

    tarball, _, version = release
    notes = (tarball.parent / f"lichtfabriek-{version}.notes.md").read_text()
    changelog = (REPO / "CHANGELOG.md").read_text()
    section = re.search(rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", changelog,
                        re.S | re.M)
    assert section, f"CHANGELOG.md has no section for {version}"
    # the same words, with the 80-column wrapping undone: a release page
    # would show every line break
    assert notes.split() == section.group(1).split()
    assert notes.strip() and "\n## " not in notes
    blocks = [b for b in notes.split("\n\n") if b.strip()]
    wrapped = [b for b in blocks
               if any(not line.lstrip().startswith(("-", "*", "#"))
                      for line in b.strip().split("\n")[1:])]
    assert not wrapped, f"still wrapped: {wrapped[0][:80]!r}"
    with tarfile.open(tarball) as tar:
        assert not [n for n in tar.getnames() if n.endswith(".notes.md")]


def test_release_build_is_reproducible(source, release):
    tarball, _, _ = release
    before = tarball.read_bytes()
    build(source)
    assert tarball.read_bytes() == before


def test_a_tag_must_match_its_version_file(source, release):
    _, _, version = release
    git(source, "tag", "v99.01_0.0")
    try:
        res = run(["bash", "deploy/build-release.sh", "v99.01_0.0"], source, check=False)
        assert res.returncode != 0 and "fix the VERSION file" in res.stderr
    finally:
        git(source, "tag", "-d", "v99.01_0.0")
    res = run(["bash", "deploy/build-release.sh", "no-such-ref"], source, check=False)
    assert res.returncode != 0 and "unknown git ref" in res.stderr


# ---- install.sh ----

SHIMS = {
    # root, and every user exists
    "id": 'if [ "${1:-}" = "-u" ]; then echo "${FAKE_UID:-0}"; fi; exit 0',
    "chown": "exit 0",
    "useradd": 'echo "useradd $*" >> "$SHIM_LOG"',
    "usermod": 'echo "usermod $*" >> "$SHIM_LOG"',
    "getent": "exit 2",
    "apt-get": 'echo "apt-get $*" >> "$SHIM_LOG"',
    "journalctl": "exit 0",
    "sleep": "exit 0",
    "systemctl": textwrap.dedent('''\
        echo "systemctl $*" >> "$SHIM_LOG"
        if [ "$1" = "restart" ] && [ -e "$SHIM_DIR/fail-restart" ]; then
          rm "$SHIM_DIR/fail-restart"
          exit 1
        fi
        exit 0'''),
}


class Pi:
    """A pretend Pi: a prefix, a systemd directory and the stand-ins."""

    def __init__(self, root: Path):
        self.root = root
        self.prefix = root / "opt" / "lichtfabriek"
        self.units = root / "systemd"
        self.shims = root / "shims"
        self.log = root / "shim.log"
        self.units.mkdir(parents=True)
        self.shims.mkdir()
        for name, body in SHIMS.items():
            self._script(self.shims / name, body)
        # 'python -m venv DIR' gives DIR/bin/python: this interpreter, with
        # its installed packages, and a pip that only takes notes
        self._script(self.shims / "fakepython", textwrap.dedent(f'''\
            if [ "${{1:-}}" = "-m" ] && [ "${{2:-}}" = "venv" ]; then
              dir="${{@: -1}}"
              mkdir -p "$dir/bin"
              cat > "$dir/bin/python" <<'INNER'
            #!/usr/bin/env bash
            if [ "${{1:-}}" = "-m" ] && [ "${{2:-}}" = "pip" ]; then
              echo "pip $*" >> "$SHIM_LOG"
              exit 0
            fi
            exec "{sys.executable}" "$@"
            INNER
              chmod +x "$dir/bin/python"
              exit 0
            fi
            exec "{sys.executable}" "$@"'''))

    @staticmethod
    def _script(path: Path, body: str):
        path.write_text("#!/usr/bin/env bash\n" + body + "\n")
        path.chmod(0o755)

    def install(self, *args, check=True, **env):
        environment = dict(
            os.environ, PATH=f"{self.shims}{os.pathsep}{os.environ['PATH']}",
            SHIM_LOG=str(self.log), SHIM_DIR=str(self.shims),
            KUBUSD_PREFIX=str(self.prefix), KUBUSD_SYSTEMD_DIR=str(self.units),
            KUBUSD_USER="lichtfabriek", KUBUSD_PYTHON=str(self.shims / "fakepython"))
        environment.pop("KUBUSD_VERSION", None)
        environment.update({k: str(v) for k, v in env.items()})
        return run(["bash", str(REPO / "deploy" / "install.sh"), *args], self.root,
                   env=environment, check=check)

    def calls(self, clear=True) -> list[str]:
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        if clear and self.log.exists():
            self.log.unlink()
        return lines

    def current(self) -> str:
        return os.readlink(self.prefix / "current").removeprefix("releases/")

    def previous(self) -> str | None:
        link = self.prefix / "previous"
        return os.readlink(link).removeprefix("releases/") if link.is_symlink() else None

    def releases(self) -> list[str]:
        return sorted(p.name for p in (self.prefix / "releases").iterdir())

    def set_key(self):
        env = self.prefix / "kubusd.env"
        env.write_text(env.read_text().replace("PAYLOAD_KEY=", KEY)
                       .replace("OUTPUT_DRIVER=pigpio", "OUTPUT_DRIVER=null"))


@pytest.fixture()
def pi(tmp_path):
    return Pi(tmp_path)


def test_first_install_lays_everything_out_and_waits_for_a_key(pi, release):
    tarball, _, version = release
    res = pi.install(KUBUSD_TARBALL=tarball)
    assert pi.current() == version and pi.previous() is None
    live = pi.prefix / "current"
    assert (live / "kubusd" / "__main__.py").is_file(), "unpacked without the top directory"
    assert (live / ".venv" / "bin" / "python").exists()
    assert not (live / "console").exists()

    env_file = pi.prefix / "kubusd.env"
    assert env_file.read_text() == (live / "kubusd" / ".env.example").read_text()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert (pi.prefix / "data").is_dir()

    unit = (pi.units / "kubusd.service").read_text()
    assert "__KUBUSD_" not in unit
    assert f"ExecStart={live}/.venv/bin/python -m kubusd run --config {env_file}" in unit
    assert f"WorkingDirectory={live}" in unit and "User=lichtfabriek" in unit
    assert f"ReadWritePaths={pi.prefix}/data" in unit
    assert "Type=notify" in unit and "WatchdogSec=60" in unit

    calls = pi.calls()
    assert "systemctl daemon-reload" in calls and "systemctl enable kubusd" in calls
    assert not [c for c in calls if "restart" in c or "start kubusd" in c], \
        "no key yet: it must not be started"
    assert "PAYLOAD_KEY is not set" in res.stderr
    assert any(c.startswith("pip -m pip install") and "requirements.txt" in c for c in calls)
    assert any(c.startswith("apt-get install") and "python3-nacl" in c for c in calls)
    assert any("pigpiod" in c and c.startswith("apt-get install") for c in calls)


def test_installed_tree_runs(pi, release):
    tarball, _, version = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    pi.set_key()
    live = pi.prefix / "current"
    python = str(live / ".venv" / "bin" / "python")
    env = dict(os.environ, SHIM_LOG=str(pi.log))
    res = run([python, "-m", "kubusd", "smoke", "--hold", "0",
               "--config", str(pi.prefix / "kubusd.env")], live, env=env)
    assert "smoke test done" in res.stderr
    run([python, "-m", "kubusd", "reset-counters",
         "--config", str(pi.prefix / "kubusd.env")], live, env=env)
    assert (pi.prefix / "data" / "kubusd.db").exists(), \
        "state lives next to the config, outside the release"
    assert not list(live.glob("**/*.db"))
    version_seen = run([python, "-c", "from shared.version import release_version as v; "
                                      "print(v())"], live, env=env).stdout.strip()
    assert version_seen == version, "the baked VERSION file is what the Pi reports"
    assert list(live.glob("kubusd/__pycache__/*.pyc")), "precompiled for the service user"


def test_reinstall_keeps_config_and_state_and_restarts(pi, release):
    tarball, _, version = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    pi.set_key()
    configured = (pi.prefix / "kubusd.env").read_text()
    (pi.prefix / "data" / "kubusd.db").write_text("state")
    pi.calls()
    res = pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    assert (pi.prefix / "kubusd.env").read_text() == configured
    assert (pi.prefix / "data" / "kubusd.db").read_text() == "state"
    assert pi.releases() == [version] and pi.previous() is None
    calls = pi.calls()
    assert "systemctl restart kubusd" in calls and "systemctl is-active --quiet kubusd" in calls
    assert not [c for c in calls if c.startswith("apt-get")], "KUBUSD_SKIP_APT=1"
    assert f"kubusd {version} is running" in res.stdout


def test_upgrade_rollback_and_pruning(pi, source, release):
    tarball, _, first = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    pi.set_key()
    (pi.prefix / "data" / "kubusd.db").write_text("state")
    try:
        second_tar, _ = build(source, "v99.02_0.0-rc1")
        third_tar, _ = build(source, "v99.02_0.0")
        notes = second_tar.parent / "lichtfabriek-v99.02_0.0-rc1.notes.md"
        assert notes.read_text() == "", "no changelog section: empty notes, still a build"
        pi.install(KUBUSD_TARBALL=second_tar, KUBUSD_SKIP_APT=1)
        assert (pi.current(), pi.previous()) == ("v99.02_0.0-rc1", first)
        assert pi.releases() == sorted([first, "v99.02_0.0-rc1"])
        assert KEY in (pi.prefix / "kubusd.env").read_text()
        assert (pi.prefix / "data" / "kubusd.db").read_text() == "state"

        pi.calls()
        pi.install("--rollback")
        assert (pi.current(), pi.previous()) == (first, "v99.02_0.0-rc1")
        assert "systemctl restart kubusd" in pi.calls()
        pi.install("--rollback")
        assert (pi.current(), pi.previous()) == ("v99.02_0.0-rc1", first)

        pi.install(KUBUSD_TARBALL=third_tar, KUBUSD_SKIP_APT=1)
        assert (pi.current(), pi.previous()) == ("v99.02_0.0", "v99.02_0.0-rc1")
        assert pi.releases() == ["v99.02_0.0", "v99.02_0.0-rc1"], "one previous release is kept"
    finally:
        git(source, "reset", "-q", "--hard", "HEAD~2")
    assert (source / "VERSION").read_text().strip() == first


def test_a_release_that_does_not_start_is_backed_out(pi, source, release):
    tarball, _, first = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    pi.set_key()
    try:
        broken, _ = build(source, "v99.03_0.0")
        (pi.shims / "fail-restart").touch()
        res = pi.install(KUBUSD_TARBALL=broken, KUBUSD_SKIP_APT=1, check=False)
    finally:
        git(source, "reset", "-q", "--hard", "HEAD~1")
    assert res.returncode != 0
    assert "does not run" in res.stderr and f"going back to {first}" in res.stderr
    assert pi.current() == first
    assert pi.calls().count("systemctl restart kubusd") == 2, "the old one is started again"
    assert f"{pi.prefix}/current/" in (pi.units / "kubusd.service").read_text()


def test_rollback_without_a_previous_release(pi, release):
    tarball, _, _ = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    res = pi.install("--rollback", check=False)
    assert res.returncode != 0 and "no previous release" in res.stderr


def test_bad_checksum_changes_nothing(pi, release, tmp_path):
    tarball, checksum, version = release
    pi.install(KUBUSD_TARBALL=tarball, KUBUSD_SKIP_APT=1)
    marker = pi.prefix / "current" / "marker"
    marker.touch()
    bad = tmp_path / "download"
    bad.mkdir()
    damaged = bytearray(tarball.read_bytes())
    damaged[len(damaged) // 2] ^= 0xFF
    (bad / tarball.name).write_bytes(damaged)
    shutil.copy(checksum, bad / checksum.name)
    res = pi.install(KUBUSD_TARBALL=bad / tarball.name, KUBUSD_SKIP_APT=1, check=False)
    assert res.returncode != 0 and "checksum mismatch" in res.stderr
    assert marker.exists(), "the running release was not touched"
    os.remove(bad / checksum.name)
    res = pi.install(KUBUSD_TARBALL=bad / tarball.name, KUBUSD_SKIP_APT=1, check=False)
    assert res.returncode != 0 and "checksum file" in res.stderr


def test_wrong_tarballs_are_refused(pi, source, release, tmp_path):
    """The alpha tarballs were plain 'git archive' output: a top directory
    the installer did not strip, so nothing was where it looked."""
    _, _, version = release
    odd = tmp_path / f"lichtfabriek-{version}.tar.gz"
    with tarfile.open(odd, "w:gz") as tar:
        tar.add(source / "README.md", arcname="something/README.md")
    digest = hashlib.sha256(odd.read_bytes()).hexdigest()
    (tmp_path / f"lichtfabriek-{version}.sha256").write_text(f"{digest}  {odd.name}\n")
    res = pi.install(KUBUSD_TARBALL=odd, KUBUSD_SKIP_APT=1, check=False)
    assert res.returncode != 0 and "not a Lichtfabriek release tarball" in res.stderr
    assert not (pi.prefix / "current").exists()

    tarball, checksum, _ = release
    renamed = tmp_path / "lichtfabriek-v99.09_0.0.tar.gz"
    shutil.copy(tarball, renamed)
    digest = hashlib.sha256(renamed.read_bytes()).hexdigest()
    renamed.with_suffix("").with_suffix(".sha256").write_text(f"{digest}  {renamed.name}\n")
    res = pi.install(KUBUSD_TARBALL=renamed, KUBUSD_SKIP_APT=1, check=False)
    assert res.returncode != 0 and f"contains version {version}" in res.stderr


@pytest.mark.parametrize("env, args, message", [
    ({"FAKE_UID": 1000, "KUBUSD_VERSION": "v26.11_0.0"}, (), "run this as root"),
    ({}, (), "set KUBUSD_VERSION"),
    ({"KUBUSD_VERSION": "latest"}, (), "is not a release version"),
    ({"KUBUSD_VERSION": "v26.11_0.0; rm -rf /"}, (), "is not a release version"),
    ({"KUBUSD_TARBALL": "nowhere.tar.gz"}, (), "no such file"),
    ({"KUBUSD_VERSION": "v26.11_0.0"}, ("--force",), "unknown argument"),
])
def test_installer_refuses_bad_input_before_touching_anything(pi, env, args, message):
    res = pi.install(*args, check=False, **env)
    assert res.returncode != 0 and message in res.stderr
    assert not pi.prefix.exists()
    assert not [c for c in pi.calls() if c.startswith(("systemctl", "apt-get", "useradd"))]


def test_download_failure_is_reported(pi):
    res = pi.install(check=False, KUBUSD_VERSION="v26.11_0.0",
                     KUBUSD_RELEASE_URL="file:///nonexistent")
    assert res.returncode != 0 and "cannot download" in res.stderr


def test_help(pi):
    res = pi.install("--help")
    assert "--rollback" in res.stdout and "KUBUSD_VERSION" in res.stdout


def test_scripts_are_committed_executable():
    res = subprocess.run(["git", "ls-files", "-s", "deploy/install.sh",
                          "deploy/build-release.sh"], cwd=REPO, capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        pytest.skip("not a git checkout")
    modes = {line.split()[3]: line.split()[0] for line in res.stdout.splitlines()}
    assert modes == {"deploy/install.sh": "100755", "deploy/build-release.sh": "100755"}
