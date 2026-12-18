#!/usr/bin/env bash
# Sign release files with the OpenPGP key in LINUX_SIGNING_KEY.
#
# The secret is an ASCII-armored private key, or the base64 of that armored key.
# It is not passphrase-protected: gpg imports it in batch mode.
#
# Usage: packaging/linux/sign-release.sh [file ...]
#   With files, signs those paths (signature is <file>.asc).
#   With no files, signs every regular file in $DIST except existing .asc files.
#   $DIST defaults to <repo>/dist/release.
#
# When LINUX_SIGNING_KEY is unset, prints a warning and exits 0 so a dry run
# still produces unsigned packages.
set -euo pipefail

if [[ -z "${LINUX_SIGNING_KEY:-}" ]]; then
  echo "::warning::LINUX_SIGNING_KEY is not set; leaving unsigned"
  exit 0
fi

export GNUPGHOME="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/limonitepaint-gnupg"
mkdir -p "$GNUPGHOME"
chmod 700 "$GNUPGHOME"

key="$(mktemp)"
trap 'rm -f "$key"' EXIT
printf '%s\n' "$LINUX_SIGNING_KEY" >"$key"
if ! grep -q 'BEGIN PGP' "$key"; then
  base64 -d "$key" >"$key.decoded"
  mv "$key.decoded" "$key"
fi
gpg --batch --import "$key"
rm -f "$key"
fingerprint="$(gpg --batch --with-colons --list-secret-keys | awk -F: '/^fpr:/ { print $10; exit }')"
if [[ -z "$fingerprint" ]]; then
  echo "error: LINUX_SIGNING_KEY did not import a secret key" >&2
  exit 1
fi

sign() {
  gpg --batch --yes --local-user "$fingerprint" --detach-sign --armor --output "$1.asc" "$1"
}

if [[ $# -gt 0 ]]; then
  for file in "$@"; do
    if [[ ! -f "$file" ]]; then
      echo "error: nothing to sign at $file" >&2
      exit 1
    fi
    sign "$file"
  done
  exit 0
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dist="${DIST:-$root/dist/release}"
shopt -s nullglob
found=0
for file in "$dist"/*; do
  [[ -f "$file" ]] || continue
  [[ "$file" == *.asc ]] && continue
  sign "$file"
  found=1
done
if [[ "$found" != 1 ]]; then
  echo "error: no files to sign in $dist" >&2
  exit 1
fi
