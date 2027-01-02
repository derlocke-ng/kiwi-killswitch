#!/usr/bin/env bash
# check-version.sh — the version is written in four places; they must agree.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
m="$(sed -n 's/^VERSION=//p' kiwi.manifest)"
p="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
i="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/*/__init__.py | head -1)"
# the kill switch's own: the daemon says its version in the status
d="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' daemon/kiwi-killswitchd | head -1)"
for other in "$p" "$i" "$d"; do
    if [[ $other != "$m" ]]; then
        echo "check-version: kiwi.manifest=$m pyproject.toml=$p __init__.py=$i daemon=$d" >&2
        exit 1
    fi
done
# The README's "Latest release: **vX.Y.Z**" line, where it has one, says the same.
r="$(sed -n 's/^- Latest release: \*\*v\([0-9][0-9.]*\)\*\*.*/\1/p' README.md 2>/dev/null | head -1)"
if [[ -n $r && $r != "$m" ]]; then
    echo "check-version: kiwi.manifest=$m but README.md says the latest release is v$r" >&2
    exit 1
fi
echo "check-version: ok ($m)"
