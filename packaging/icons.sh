#!/usr/bin/env bash
# Regenerate every app icon from assets/app-icon/limonitepaint.svg (the canonical master).
#
# Needs: resvg (brew install resvg / cargo install resvg). On macOS, iconutil also writes the
# .icns. The outputs are committed, so packaging never needs these tools.
#
#   packaging/icons.sh
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIR="$ROOT/assets/app-icon"
SVG="$DIR/limonitepaint.svg"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

command -v rsvg-convert >/dev/null || { echo "error: rsvg-convert not found" >&2; exit 1; }

# The Norite badge is already a 1024 artboard with a 232 px corner radius. Do not pad it.
grep -q 'viewBox="0 0 1024 1024"' "$SVG" || { echo "error: expected viewBox=\"0 0 1024 1024\" in $SVG" >&2; exit 1; }
MAC="$SVG"

render() { rsvg-convert -w "$2" -h "$2" -o "$3" "$1" </dev/null; }

render "$MAC" 1024 "$DIR/limonitepaint-1024.png"

# Linux hicolor theme.
for s in 16 24 32 48 64 128 256 512; do
  mkdir -p "$DIR/hicolor/${s}x${s}/apps"
  render "$SVG" "$s" "$DIR/hicolor/${s}x${s}/apps/studio.norite.limonitepaint.png"
done
mkdir -p "$DIR/hicolor/scalable/apps"
# QtSvg drops a path whose data is over roughly 250 KB. The traced -small.svg is one 319 KB ink
# path and renders as a flat silhouette in Qt-based launchers, so the scalable icon wraps the
# 512 px render instead. limonitepaint-small.svg stays as the source for the macOS DMG background.
png="$DIR/hicolor/512x512/apps/studio.norite.limonitepaint.png"
b64="$(base64 <"$png" | tr -d '\n')"
# Qt 5.15's QtSvg reads xlink:href on <image>; newer renderers read href. Keep both.
printf '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 512 512"><image width="512" height="512" href="data:image/png;base64,%s" xlink:href="data:image/png;base64,%s"/></svg>\n' "$b64" "$b64" \
  >"$DIR/hicolor/scalable/apps/studio.norite.limonitepaint.svg"

# Windows .ico.
ICO_PNGS=()
for s in 16 20 24 32 40 48 64 128 256; do
  render "$SVG" "$s" "$TMP/ico-$s.png"
  ICO_PNGS+=("$TMP/ico-$s.png")
done
(cd "$ROOT" && cargo run -q -p xtask -- ico "$DIR/limonitepaint.ico" "${ICO_PNGS[@]}")

# macOS .icns.
if command -v iconutil >/dev/null; then
  SET="$TMP/limonitepaint.iconset"
  mkdir -p "$SET"
  for s in 16 32 128 256 512; do
    render "$MAC" "$s" "$SET/icon_${s}x${s}.png"
    render "$MAC" $((s * 2)) "$SET/icon_${s}x${s}@2x.png"
  done
  iconutil -c icns -o "$DIR/limonitepaint.icns" "$SET"
else
  echo "warning: iconutil not found (macOS only); limonitepaint.icns not regenerated" >&2
fi
echo "icons written to $DIR"
