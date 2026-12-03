// SPDX-License-Identifier: MIT
'use strict';
// pnyx tar@8 compatibility entry (CommonJS) — consumed by `@expo/cli`'s
// `require("tar")`. Re-exports the full, unmodified tar@8 server API and
// overrides ONLY `extract`/`x` with the streaming-sink adapter so the tar@7
// "pipe into the returned stream" convention keeps working. `@expo/cli` (SDK 54)
// uses only `extract`; `list`/`create`/`replace`/`update` and every class/type
// (Unpack, Parser, ReadEntry, …) are the untouched tar@8 implementations. See
// sink.cjs for the backpressure / failure / teardown contract.
const base = require('../dist/commonjs/server/index.js');
const { wrapStreaming } = require('./sink.cjs');

const extract = wrapStreaming(base.extract);

module.exports = Object.assign({}, base, {
  extract,
  x: extract,
});
