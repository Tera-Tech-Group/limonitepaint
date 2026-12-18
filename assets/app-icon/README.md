# LimonitePaint app icon

The Norite mark for LimonitePaint: a deep ochre rounded-square badge and a bone
halftone glyph. Artboard 1024×1024, corner radius 232. No gradient, shadow, or
second colour.

| Colour | Hex | Used for |
|---|---|---|
| Limonite badge | `#8F7512` | the badge |
| Bone | `#F2EEE6` | the glyph |
| Nightly badge | `#4E4210` | the nightly badge only |

## Files

- `limonitepaint.svg`: canonical master.
- `limonitepaint-1024.png`: 1024 px render.
- `limonitepaint.icns`: macOS bundle icon (`CFBundleIconFile`).
- `limonitepaint.ico`: Windows icon, 16–256 px, embedded by `apps/photocraft/build.rs`.
- `hicolor/<size>/apps/studio.norite.limonitepaint.png` and the scalable SVG: Linux icon theme.
- `limonitepaint-nightly.*`: the same glyph with only the badge darkened.

The names and artwork are Norite trademarks. See `LICENSE.txt`.

## Regenerate

Replace `limonitepaint.svg` from the Norite brand kit, then run `packaging/icons.sh`
(`rsvg-convert`). The `.ico` is a PNG-in-ICO container; macOS `.icns` is packed
in the same script when `iconutil` is absent, with PNG icon slots.
