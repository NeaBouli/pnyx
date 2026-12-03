# Expo SDK54 tar compatibility adapter

This package retains the unmodified tar8.1.0 engine and supplies the writable streaming-extract contract used by Expo SDK54. `extract`/`x` without `file` or `input` returns a bounded writable sink; file/input mode delegates to upstream. Completion waits for actual extraction, errors stop the producer, and destroy/cancel settles pending writes. Other exports retain tar8 behavior; this is not a general tar7 API replacement.

Both apps declare the local tar archive as a direct dev dependency and reference it with `overrides.tar: "$tar"`. This keeps resolution relative to the workspace root, including Expo's nested CLI. Installs require no lifecycle hook.

See `UPSTREAM.md` for verified engine provenance and licenses. The engine is BlueOak-1.0.0; local adapter additions are MIT. Run the security regressions with `node --test vendor/tar/expo-extract-regression.test.mjs` from the repository root. Actual client clean installs, audits and Expo prebuild remain required.
