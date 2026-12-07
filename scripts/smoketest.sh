#!/bin/bash
# Smoke-test the built release artifacts the way each is first exercised.
#
# Mirrors CI's package/build smoke jobs (horseradssh --help, the no-args run
# must list the loaded plugins) so a release candidate is checked locally the
# same way a tag pipeline checks it. The venvs are CPython $PYVER on purpose:
# the offline bundle's cffi wheel is built for exactly that version, so
# whatever python3 is on PATH reports a false failure (tried: 3.15 against a
# cp314 wheel - "no matching distribution" from a bundle that is fine).
# Output is captured before grepping: grep -q closing the pipe early would
# SIGPIPE the binary and fail the pipeline it did not fail.
set -euo pipefail

cd "$(dirname "$0")/.."

PYVER="${PYVER:-3.14}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

# find, not ls: SC2012, and dist/ names here are version-templated anyway.
# Exactly one of each: -print -quit took the first NAME match, so a stale
# artifact from an earlier build passed its leg in place of the freshly
# built one (seen at 2.3.0 - a leftover 2.2.2 wheel was installed and booted
# while the new wheel went untested). Ambiguous is now a failure, not a
# silent pick.
wheel=$(find dist -maxdepth 1 -name 'horseradssh-*.whl' | sort)
[ -n "$wheel" ] || fail "no wheel in dist/ - run 'uv build'"
[ "$(printf '%s\n' "$wheel" | wc -l)" -eq 1 ] \
    || fail "more than one wheel in dist/ (stale build?) - keep exactly the one under test"
[ -x dist/horseradssh ] || fail "no dist/horseradssh - run 'make binary'"
bundle=$(find dist -maxdepth 1 -name 'horseradssh-offline-*.tar.gz' | sort)
[ -n "$bundle" ] || fail "no offline bundle in dist/ - run 'make offline'"
[ "$(printf '%s\n' "$bundle" | wc -l)" -eq 1 ] \
    || fail "more than one offline bundle in dist/ (stale build?) - keep exactly the one under test"

echo "==> wheel: clean-venv install of $wheel"
uv venv --python "$PYVER" "$work/venv" >/dev/null || fail "wheel: venv creation failed"
uv pip install --python "$work/venv/bin/python" "$wheel" >/dev/null \
    || fail "wheel: install from $wheel failed"
report=$("$work/venv/bin/horseradssh" --version 2>&1 || :)
printf '%s\n' "$report" | grep -q "^HorseradSSH " \
    || fail "wheel: horseradssh --version did not report a version"

echo "==> binary: --help and the no-args plugin listing"
dist/horseradssh --help >/dev/null 2>&1 || fail "binary: --help exited nonzero"
noargs=$(dist/horseradssh </dev/null 2>&1 || :)
printf '%s\n' "$noargs" | grep -q "loaded plugins" \
    || fail "binary: no-args run did not list the loaded plugins"

echo "==> offline: air-gapped pip install of $bundle"
tar -xzf "$bundle" -C "$work" || fail "offline: unpacking $bundle failed"
inner=$(ls -d "$work"/horseradssh-offline-*/)
uv venv --python "$PYVER" "$work/offvenv" >/dev/null || fail "offline: venv creation failed"
PYTHONPATH=$(ls "$inner"wheels/pip-*.whl) "$work/offvenv/bin/python" -m pip install \
    --no-index --find-links "$inner"wheels horseradssh >/dev/null \
    || fail "offline: pip install from the bundle failed"
report=$("$work/offvenv/bin/horseradssh" --version 2>&1 || :)
printf '%s\n' "$report" | grep -q "^HorseradSSH " \
    || fail "offline: horseradssh --version did not report a version"

echo "smoketest: wheel, binary, and offline bundle all build and boot"
