#!/bin/sh
# An extracted or integrated nightly AppImage also uses the nightly launch profile.
set -eu
app_dir="$(dirname -- "$(readlink -f -- "$0")")"

nightly_dir() {
  printf '%s/limonitepaint-nightly\n' "${XDG_DATA_HOME:-${HOME:?HOME is required}/.local/share}"
}

run_cli() {
  unset ARGV0 LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT
  # Match the nightly distro wrappers and pass explicit overrides through to the CLI.
  if [ "${LIMONITEPAINT_CONFIG_DIR+x}" != x ]; then
    LIMONITEPAINT_CONFIG_DIR="$(nightly_dir)"
    export LIMONITEPAINT_CONFIG_DIR
  fi
  if [ -n "${XDG_DATA_HOME:-${HOME-}}" ] && [ "$LIMONITEPAINT_CONFIG_DIR" = "$(nightly_dir)" ]; then
    LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT="$LIMONITEPAINT_CONFIG_DIR"
    export LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT
  fi
  exec "$app_dir/usr/bin/limonitepaint-cli" "$@"
}

if [ "${1-}" = --cli ]; then
  shift
  run_cli "$@"
fi
case "${ARGV0:-}" in
  limonitepaint-cli | */limonitepaint-cli) run_cli "$@" ;;
esac

case "${1-}" in
  # The Launcher already named the profile. A plain version query uses no profile.
  --launch-profile | --version | -V)
    unset LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT
    exec "$app_dir/usr/bin/limonitepaint-nightly-bin" "$@"
    ;;
esac

# The CLI relaunch inherits its settings. Clear the override only when both stages
# select the same default root. The desktop still validates the profile argument.
profile_root="$(nightly_dir)"
if [ "${LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT-}" = "$profile_root" ] &&
   [ "${LIMONITEPAINT_CONFIG_DIR-}" = "$profile_root" ]; then
  unset LIMONITEPAINT_CONFIG_DIR
fi
unset LIMONITEPAINT_NIGHTLY_APPIMAGE_CLI_DEFAULT
exec "$app_dir/usr/bin/limonitepaint-nightly-bin" \
  --launch-profile nightly-v1 --profile-root "$profile_root" -- "$@"
