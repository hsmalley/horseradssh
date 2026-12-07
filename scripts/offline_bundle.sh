#!/usr/bin/env bash
# Build the air-gapped pip-install bundle (`make offline`).
#
# Output: dist/horseradssh-offline-<version>-<platform>.tar.gz containing
#   wheels/       horseradssh plus every runtime dependency pinned in
#                 uv.lock, and a pip wheel for bootstrapping the target
#   INSTALL.txt   the offline install steps, also printed when this exits
#
# Knobs (make offline PYVER=3.14 PLAT=<wheel platform tag>):
#   PYVER  target CPython version. Default 3.14 - the project floor: the
#          tree uses 3.14-only syntax (bare `except A, B:`), so nothing
#          lower exists without rewriting those clauses.
#   PLAT   wheel platform tag for a foreign machine, e.g.
#          manylinux_2_17_aarch64. Cross builds are download-only: pip
#          cannot compile for a platform it is not running on, so a wheel
#          PyPI lacks for that tag fails the build instead of building.
#
# Always a clean build: staging is a throwaway directory (removed on any
# exit, pass or fail) and any previous offline tarball in dist/ is removed
# before the new one is written.
set -euo pipefail

PYVER="${PYVER:-3.14}"
PLAT="${PLAT:-}"

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"

# pip is not in the project venv (uv syncs without it), so uv brings a
# throwaway one, pinned to the target interpreter: the wheels pip fetches
# must match PYVER, not whatever python3 happens to be on PATH. My earlier
# mistake this guards against: a host on 3.15 fetched cp315 wheels that a
# 3.14 target cannot install.
pip_cmd=(uv run --isolated --python "$PYVER" --with pip python -m pip)

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
wheels="$stage/wheels"
mkdir -p "$wheels"

echo "==> Runtime requirements pinned by uv.lock"
uv export --frozen --no-hashes --no-emit-project --no-default-groups \
    --output-file "$stage/requirements.txt"

echo "==> Dependency wheels (CPython $PYVER, ${PLAT:-this machine})"
if [ -n "$PLAT" ]; then
    # Cross-target: pip can neither run on nor build for a foreign
    # platform, so download published wheels only.
    "${pip_cmd[@]}" download --requirement "$stage/requirements.txt" \
        --dest "$wheels" --only-binary=:all: \
        --implementation cp --python-version "$PYVER" --platform "$PLAT"
else
    # Native: published wheels are used as-is; anything without one is
    # built from its sdist here, where we still have a compiler.
    "${pip_cmd[@]}" wheel --requirement "$stage/requirements.txt" \
        --wheel-dir "$wheels"
fi

echo "==> pip wheel (bootstrap for the target machine)"
"${pip_cmd[@]}" download pip --no-deps --dest "$wheels"

echo "==> horseradssh wheel"
uv build --wheel --out-dir "$wheels"

built=("$wheels"/horseradssh-*.whl)
if [ ! -f "${built[0]}" ]; then
    echo "offline bundle: uv build produced no horseradssh wheel" >&2
    exit 1
fi
version=$(basename "${built[0]}" | sed -E 's/^horseradssh-(.*)-py3-none-any\.whl$/\1/')
plat_label=${PLAT:-$(uname -s | tr '[:upper:]' '[:lower:]')-$(uname -m)}
name="horseradssh-offline-$version-$plat_label"

bundle="$stage/$name"
mkdir -p "$bundle"
mv "$wheels" "$bundle/wheels"

# Written for the person on the air-gapped machine, who never saw this
# terminal. Escaped \$( keeps the pip-from-wheel line literal for them.
cat >"$bundle/INSTALL.txt" <<EOF
HorseradSSH offline install bundle
==================================

Built for CPython $PYVER on $plat_label.
Contents: wheels/ - horseradssh, every runtime dependency it needs, and pip.

Install on the air-gapped machine (no network required):

1. Copy the tarball over and unpack it:

     tar xzf $name.tar.gz
     cd $name

2. Install straight from the bundled wheels:

     python3 -m pip install --no-index --find-links wheels horseradssh

   python3 must be CPython $PYVER - the bundled cffi wheel is built for
   exactly that version, so a newer interpreter cannot install it. Activate
   a virtualenv first, or add --user, for a non-system install.

3. If step 2 fails with "No module named pip", bootstrap pip - pick one:

   a. ensurepip ships inside CPython and works offline:

        python3 -m ensurepip

      then rerun step 2.

   b. No ensurepip (Debian/Ubuntu split it into a separate package): run
      pip directly from the wheel in this bundle:

        PYTHONPATH=\$(ls wheels/pip-*.whl) python3 -m pip install --no-index --find-links wheels horseradssh

4. Verify:

     horseradssh --version
EOF

mkdir -p dist
rm -f dist/horseradssh-offline-*.tar.gz
tar -C "$stage" -czf "dist/$name.tar.gz" "$name"

echo
echo "==> dist/$name.tar.gz ($(du -h "dist/$name.tar.gz" | cut -f1))"
echo
cat "$bundle/INSTALL.txt"
