#!/usr/bin/env bash
# Build the release files deploy/install.sh downloads (RELEASING.md):
#
#   dist/lichtfabriek-<version>.tar.gz   what the Pi needs, nothing else
#   dist/lichtfabriek-<version>.sha256   its checksum, as 'sha256sum -c' reads it
#
#   deploy/build-release.sh [git-ref]    default: HEAD
#
# The version is the VERSION file of that ref. Building a tag whose name is
# not that version is refused. The tarball is made from committed files only
# and is reproducible: the same commit always gives the same bytes.
set -euo pipefail

REF="${1:-HEAD}"
cd "$(git rev-parse --show-toplevel)"

die() { printf 'build-release.sh: %s\n' "$*" >&2; exit 1; }

git rev-parse --verify --quiet "$REF^{commit}" >/dev/null || die "unknown git ref '$REF'"
VERSION="$(git show "$REF:VERSION" | tr -d '[:space:]')"
[[ "$VERSION" =~ ^v[0-9]{2}\.[0-9]{2}_[0-9]+\.[0-9]+(-(alpha|beta|rc)[0-9]+)?$ ]] \
  || die "VERSION at $REF is '$VERSION', which is not a release version"

# a tag must carry the version it is named after
TAG="$(git describe --tags --exact-match "$REF" 2>/dev/null || true)"
if [ -n "$TAG" ] && [ "$TAG" != "$VERSION" ]; then
  die "tag $TAG contains VERSION $VERSION: fix the VERSION file before tagging"
fi
if [ "$REF" = "HEAD" ] && [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "note: uncommitted changes are not part of the release" >&2
fi

NAME="lichtfabriek-$VERSION"
mkdir -p dist
git archive --format=tar --prefix="$NAME/" "$REF" -- \
    kubusd shared deploy requirements.txt VERSION LICENSE README.md CHANGELOG.md \
  | gzip -n -9 > "dist/$NAME.tar.gz"
( cd dist && sha256sum "$NAME.tar.gz" > "$NAME.sha256" )

echo "dist/$NAME.tar.gz"
echo "dist/$NAME.sha256"
