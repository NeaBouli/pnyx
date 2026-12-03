// SPDX-License-Identifier: MIT
// pnyx tar@8 compatibility entry (ESM). Re-exports the full tar@8 server API
// (`export *` below) and overrides ONLY `extract`/`x` with the streaming-sink
// adapter. Per the ES spec, these local named exports shadow the same names
// coming from `export *`, so no ambiguity is introduced. See sink.cjs.
export * from '../dist/esm/server/index.js';
import { extract as _extract } from '../dist/esm/server/index.js';
import sink from './sink.cjs';

const { wrapStreaming } = sink;

export const extract = wrapStreaming(_extract);
export const x = extract;
