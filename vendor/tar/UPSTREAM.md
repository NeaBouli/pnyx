# Upstream provenance

- Engine: [`tar@8.1.0`](https://registry.npmjs.org/tar/-/tar-8.1.0.tgz), from [isaacs/node-tar](https://github.com/isaacs/node-tar).
- npm archive integrity: `sha512-0QsCa04wk0hddEWM4hSNMtgewhgvFTW+KzMKJzsSIGO2/snEWyaD9s72p9Is8SXHvbd6sxjInzzT39/yxOWTTw==`.
- All 330 `dist/` files inside the checked-in archive are byte-for-byte identical to that verified archive.
- Upstream license is **BlueOak-1.0.0**, retained verbatim in `LICENSE.md`. The local compatibility adapter is under the project MIT license, retained in `LICENSE.MIT`.
- Local changes: `compat/` streaming extraction adapter, package entry-point wiring and provenance metadata. Engine parsing/extraction/security checks are not patched. Local package version `8.1.0-pnyx.1` identifies this wrapper, not an upstream release.

Do not replace the engine or extend archive APIs without revalidating provenance, bounded backpressure, early error handling, cancellation, real Expo prebuild and the genuine audit gates.

To regenerate the archive, unpack the verified upstream archive in a temporary directory, retain its unmodified `dist/` tree, overlay the checked-in `compat/`, package metadata and notices, and run `npm pack --ignore-scripts`. Keep staging files outside Git. Tests deliberately load the workspace-installed archive; a checkout does not require the ignored engine staging tree.
