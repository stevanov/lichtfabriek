# RELEASING

How Lichtfabriek versions and releases. One version line for both services.

## Version format

`v<year>.<month>_<minor>.<bugfix>` with an optional pre-release suffix.

Regex: `^v\d{2}\.\d{2}_\d+\.\d+(-(alpha|beta|rc)\d+)?$`

- `<year>.<month>` — release month (e.g. `26.11` = Nov 2026)
- `<minor>` — feature/minor counter since month start
- `<bugfix>` — patch counter
- pre-release suffix: `-alphaN` → `-betaN` → `-rcN` → final

## Pre-release ladder

For v26.11_0.0 (Steven 2026-11-26): iterate alphas, then betas, then release
candidates, then the final tag.

```
v26.11_0.0-alpha1  ->  ...  ->  v26.11_0.0-alphaN
   ->  v26.11_0.0-beta1  ->  ...  ->  v26.11_0.0-betaN
   ->  v26.11_0.0-rc1    ->  ...  ->  v26.11_0.0-rcN
   ->  v26.11_0.0  (final, tagged on master)
```

- Pre-release tags are created on `master` (merged from `devel` with `--no-ff`),
  so each alpha/beta/rc is a buildable, tagged state of the repo.
- Each pre-release runs the full test suite + simulator demo; anything broken
  is fixed before the next tag.
- `shared/version.next_version()` suggests the next suffix automatically
  (alphaN→alphaN+1); moving alpha→beta→rc is a human decision based on how
  stable the build feels.
- The final `v26.11_0.0` is the release tag on `master`; pre-releases are
  earlier tags on the same branch.

Between tags `git describe` appends `-<n>-g<sha>`. Release artifacts (tarball,
image) carry a baked `VERSION` file; the target has no `.git`, so version comes
from the file, not from git describe.

## Git flow

```
feature/*  ──>  devel  ──no-ff──>  master  ──tag──>  release
```

- All work on `feature/*` branches off `devel`.
- Merge to `devel` with `--no-ff`.
- `master` holds releases: every alpha/beta/rc AND the final release is tagged
  there (each is merged `devel` → `master` with `--no-ff`).
- Never move or delete a tag.

CI (`.github/workflows/ci.yml`) runs on every push to `devel`, `master` and
`feature/*`: the tests on Python 3.11, 3.12 and 3.13 (and with paho-mqtt 1.6,
as Bookworm ships it), shellcheck on the deploy scripts, a real install under
systemd, and a build of the console image.

## Release procedure (per pre-release or final)

1. On `devel`: set the version (`VERSION` file — e.g. `v26.11_0.0-alpha1`),
   move the "Unreleased" notes in `CHANGELOG.md` under that version, commit.
2. Run tests: `.venv/bin/python -m pytest` — all green. CI green on `devel`.
3. Merge `devel` → `master` with `--no-ff`, then tag (pre-release OR final):
   ```bash
   git checkout master && git merge --no-ff devel
   git tag -a v26.11_0.0-alpha1 -m "alpha 1"   # or v26.11_0.0 for the final
   ```
   The tag name must equal the `VERSION` file; the release build refuses
   anything else.
4. Push master + the tag.
5. The release on GitHub is made by `.github/workflows/release.yml` when the
   tag arrives: it runs the tests, builds the release files and publishes
   them (marked pre-release for alpha/beta/rc), with that version's section
   of `CHANGELOG.md` as the release notes. `deploy/install.sh` on the Pi
   downloads exactly these, by name:

   - `lichtfabriek-<tag>.tar.gz` — `kubusd/`, `shared/`, `deploy/` and what
     else the Pi needs; not the console, not the tests
   - `lichtfabriek-<tag>.sha256` — its checksum

   If that run fails, fix the cause and run the workflow again for the same
   tag ("Run workflow" on the Actions page, with the tag as input): the tag
   itself is never moved. To do it by hand instead:
   `deploy/build-release.sh <tag>` writes the files to `dist/`; attach the
   tarball, the checksum and `deploy/install.sh` to a release for that tag
   (`https://github.com/stevanov/lichtfabriek`).
6. Announce in the makerspace channel.

The console is deployed from the repo with Docker (`docker compose up -d
--build` on the server, at the released tag); it has no release file.

A release that changes the message format (the envelope version, a new
message kind) needs the console and the Pi upgraded together: say so in the
changelog. While only one of them runs it, each says so: the console in its
status strip, kubusd in its log. A new envelope version is the next number
(`ENVELOPE_VERSION` in `shared/crypto.py`); the first byte of an envelope
stays the version in every release, which is how the other side recognises
it.

## Rollback

On the Pi, the installer keeps the previous release next to the current one:
`sudo bash install.sh --rollback` switches back to it, and a new release that
does not start is backed out automatically. An older release than that:
re-run the installer with its tag, `sudo KUBUSD_VERSION=<older tag> bash
install.sh`. Configuration (`kubusd.env`) and state (`data/`) are kept in all
cases.
