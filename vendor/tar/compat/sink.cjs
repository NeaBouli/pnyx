// SPDX-License-Identifier: MIT
'use strict';
// pnyx tar@8 compatibility shim — streaming-sink adapter with real backpressure.
//
// tar@8 made `extract` always-async: it takes the archive bytes via `opt.input`
// (a stream / async-iterable) or `opt.file`, and returns a Promise. tar@7 (and
// `@expo/cli`'s `extractNpmTarballAsync`) instead expect `extract(opt)` WITHOUT
// `file`/`input` to RETURN A WRITABLE STREAM the archive is piped into, e.g.
//     await pipeline(src, transform, tarExtract({ cwd, strip, onentry }, files))
//
// This adapter restores that calling convention WITHOUT reimplementing any
// extraction logic: bytes written into the returned Writable are handed, one
// chunk at a time, to tar@8's own `extract({ input })`. All archive parsing,
// path-traversal / symlink / absolute-path guards and the tar@8
// memory-exhaustion fixes (PAX record validation, bounded reads) run inside
// tar@8 exactly as upstream ships them.
//
// Correctness properties (see expo-extract-regression.test.mjs for proofs):
//  - Backpressure: a single-slot producer→consumer handoff. `_write`'s callback
//    is withheld until tar@8 has pulled the chunk and asked for the next one, so
//    at most one chunk is in flight. No unbounded queue is ever built (F1).
//  - Prompt failure: if tar@8 rejects at any point, the returned Writable is
//    destroyed with that error immediately, which stops the upstream pipeline
//    and ends consumption. The extraction promise is handled exactly once (F2).
//  - Clean teardown: destroy()/cancel (with or without an error) always marks
//    the stream aborted, wakes the suspended producer and consumer, and settles
//    the in-flight write callback exactly once, so no generator or callback is
//    left pending (F3).
//  - Contract: the Writable's `finish`/`close` is withheld until tar@8 reports
//    the extraction fully complete, matching the tar@7 stream contract.

const { Writable } = require('node:stream');

function streamingSink(fn, opt, files) {
  let slotChunk = null;
  let hasChunk = false;
  let pendingWriteCb = null; // the current _write callback, released on demand
  let wakeConsumer = null; // resolves the generator's wait-for-chunk promise
  let ended = false; // producer finished (final)
  let aborted = null; // Error once destroyed/cancelled — terminal
  let draining = false; // tar@8 finished consuming — accept & discard trailing bytes

  const wake = () => {
    const w = wakeConsumer;
    if (w) {
      wakeConsumer = null;
      w();
    }
  };

  // Release the outstanding producer callback exactly once (success or error).
  const releaseWrite = (err) => {
    const cb = pendingWriteCb;
    if (cb) {
      pendingWriteCb = null;
      cb(err || undefined);
    }
  };

  // The async-iterable handed to tar@8 as `opt.input`. Pulls one chunk per
  // iteration and only releases the producer after tar@8 requests the next one.
  async function* source() {
    for (;;) {
      if (aborted) throw aborted;
      if (!hasChunk) {
        if (ended) return;
        await new Promise((resolve) => {
          wakeConsumer = resolve;
        });
        continue;
      }
      hasChunk = false;
      const chunk = slotChunk;
      slotChunk = null;
      yield chunk; // tar@8 consumes; resumes only when it pulls the next chunk
      releaseWrite(); // backpressure: free the producer now, not before
    }
  }

  let op;

  const sink = new Writable({
    write(chunk, _enc, cb) {
      if (aborted) {
        cb(aborted);
        return;
      }
      if (draining) {
        // tar@8 already consumed the archive (EOF reached); a tar stream can be
        // followed by trailing padding/bytes the upstream still emits. Accept
        // and discard them so the pipeline can finish instead of deadlocking.
        cb();
        return;
      }
      slotChunk = chunk;
      hasChunk = true;
      pendingWriteCb = cb; // withheld until the consumer takes the chunk
      wake();
    },
    final(cb) {
      ended = true;
      wake();
      // finish only after tar@8 reports extraction complete (or failed).
      op.then(
        () => cb(),
        (er) => cb(er)
      );
    },
    destroy(er, cb) {
      if (!aborted) aborted = er || new Error('tar extraction sink destroyed');
      releaseWrite(aborted); // settle the in-flight write exactly once
      wake(); // let the generator observe `aborted` and throw, settling tar@8
      op.then(() => cb(er), () => cb(er));
    },
  });

  op = Promise.resolve().then(() => fn({ ...opt, input: source() }, files));
  // On success, tar@8 may stop pulling after the EOF chunk without ever
  // requesting another, leaving the last `_write` callback withheld. Release it
  // and switch to drain mode so Node can run `final`. On failure, error the
  // returned stream promptly so the upstream pipeline stops. The same `op` is
  // awaited by `final`; handled here exactly once (no unhandled rejection).
  op.then(
    () => {
      draining = true;
      releaseWrite();
    },
    (er) => {
      draining = true;
      releaseWrite(er);
      if (!sink.destroyed) sink.destroy(er);
    }
  );

  return sink;
}

// Wrap tar@8's async `extract` so a call with neither `file` nor `input` returns
// a Writable sink (tar@7 convention); otherwise delegate unchanged (tar@7
// `file:` mode also returned a Promise).
function wrapStreaming(fn) {
  return function (opt, files) {
    const o = opt || {};
    if (o.file != null || o.input != null) return fn(o, files);
    return streamingSink(fn, o, files);
  };
}

module.exports = { streamingSink, wrapStreaming };
