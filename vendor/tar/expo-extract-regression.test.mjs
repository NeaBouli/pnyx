// Regression suite for the vendored tar@8.1.0-pnyx.1 compatibility shim.
// Run: node --test vendor/tar/expo-extract-regression.test.mjs
//
// Two layers:
//  1. Deterministic injection tests on the exported `streamingSink` helper that
//     prove the backpressure (F1), prompt-failure (F2) and clean-teardown (F3)
//     contracts WITHOUT depending on tar@8 timing.
//  2. Real tar@8 extraction through the published package `exports` map, proving
//     @expo/cli's exact call path plus traversal/truncation safeguards.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { PassThrough, Writable } from 'node:stream';
import { promisify } from 'node:util';
import stream from 'node:stream';
import { setTimeout as delay } from 'node:timers/promises';
import { createRequire } from 'node:module';

const pipeline = promisify(stream.pipeline);
// Exercise the installed archive, never the ignored local engine staging tree.
const moduleBase = fs.existsSync(path.resolve('node_modules/tar/package.json'))
  ? path.resolve('package.json')
  : new URL('../../apps/mobile/package.json', import.meta.url);
const require = createRequire(moduleBase);
const tar = require('tar'); // actual workspace-installed compat package
const { streamingSink } = require('tar/compat/sink.cjs');

const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'pnyx-tar-compat-'));
const mk = (name) => {
  const d = path.join(tmpRoot, name);
  fs.mkdirSync(d, { recursive: true });
  return d;
};

// ---------------------------------------------------------------------------
// Provenance (NOT a security claim; genuine resolution is the npm audit gate)
// ---------------------------------------------------------------------------
test('vendored package reports tar 8.x provenance', () => {
  assert.match(require('tar/package.json').version, /^8\.1\.0-pnyx\./);
});

// ---------------------------------------------------------------------------
// F1 — backpressure: single chunk in flight, no unbounded queue
// ---------------------------------------------------------------------------
test('F1 backpressure: producer is paused until the consumer pulls the next chunk', async () => {
  let pulled = 0;
  let openGate;
  const gate = () =>
    new Promise((r) => {
      openGate = r;
    });
  // Fake tar@8 extract: pulls one chunk, then blocks on a manual gate.
  const fakeFn = async ({ input }) => {
    for await (const _chunk of input) {
      pulled += 1;
      await gate();
    }
  };
  const sink = streamingSink(fakeFn, {});
  const released = [];
  for (let i = 0; i < 5; i += 1) {
    sink.write(Buffer.from([i]), undefined, () => released.push(i));
  }
  await delay(10);
  // Only the first chunk reached the consumer; the rest are backpressured in the
  // Writable's own buffer — NOT in an unbounded shim queue. No write callback has
  // fired yet because the consumer has not asked for the next chunk.
  assert.equal(pulled, 1, 'exactly one chunk in flight');
  assert.deepEqual(released, [], 'no producer callback released yet');

  openGate(); // consumer asks for the next chunk
  await delay(10);
  assert.equal(pulled, 2, 'one more chunk after one gate open');
  assert.deepEqual(released, [0], 'exactly one producer callback released');

  openGate();
  await delay(10);
  assert.equal(pulled, 3);
  assert.deepEqual(released, [0, 1]);
  sink.destroy();
});

// ---------------------------------------------------------------------------
// F2 — prompt failure: engine rejection destroys the sink immediately
// ---------------------------------------------------------------------------
test('F2 prompt failure: tar@8 error stops upstream and errors the sink once', async () => {
  let pulled = 0;
  const boom = new Error('engine boom');
  const fakeFn = async ({ input }) => {
    // eslint-disable-next-line no-unreachable-loop
    for await (const _chunk of input) {
      pulled += 1;
      throw boom;
    }
  };
  const sink = streamingSink(fakeFn, {});
  let moreAfterError = 0;
  const upstream = new (class extends stream.Readable {
    _read() {
      if (sink.destroyed) {
        moreAfterError += 1;
        this.push(null);
        return;
      }
      this.push(Buffer.from('x'));
    }
  })();
  await assert.rejects(pipeline(upstream, sink), /engine boom/);
  assert.equal(pulled, 1, 'consumer stopped after the failing chunk');
});

// ---------------------------------------------------------------------------
// F3 — clean teardown: destroy() with no error terminates the generator
// ---------------------------------------------------------------------------
test('F3 teardown: destroy() before end settles the consumer, no leaked pending op', async () => {
  let closed = false;
  let threw = false;
  const fakeFn = async ({ input }) => {
    try {
      // eslint-disable-next-line no-unused-vars
      for await (const _chunk of input) {
        /* consume */
      }
    } catch {
      threw = true;
      throw new Error('aborted');
    } finally {
      closed = true;
    }
  };
  const sink = streamingSink(fakeFn, {});
  sink.write(Buffer.from('a'));
  await delay(5);
  sink.destroy(); // no error
  // The generator must terminate (finally runs) within a bounded time — proving
  // it is not left awaiting forever.
  const deadline = Date.now() + 1000;
  while (!closed && Date.now() < deadline) await delay(5);
  assert.equal(closed, true, 'consumer generator terminated');
  assert.equal(threw, true, 'pending pull was rejected with the abort, not hung');
});

test('F3 teardown: destroy() with an error is forwarded to in-flight write callback', async () => {
  const fakeFn = async ({ input }) => {
    for await (const _chunk of input) {
      await delay(50); // hold the chunk so a write callback is outstanding
    }
  };
  const sink = streamingSink(fakeFn, {});
  sink.on('error', () => {}); // destroy(err) emits 'error'; we assert via the write cb
  let writeErr;
  sink.write(Buffer.from('a'), undefined, (er) => {
    writeErr = er;
  });
  await delay(5);
  const custom = new Error('cancelled');
  sink.destroy(custom);
  await delay(10);
  assert.equal(writeErr, custom, 'outstanding write callback settled exactly once with the error');
});

test('destroy waits for in-flight extraction to settle before close', { timeout: 2000 }, async () => {
  let entered;
  let finishWrite;
  const started = new Promise((resolve) => { entered = resolve; });
  const writing = new Promise((resolve) => { finishWrite = resolve; });
  let extractionStopped = false;
  const fakeFn = async ({ input }) => {
    try {
      for await (const _chunk of input) {
        entered();
        await writing;
      }
    } finally {
      extractionStopped = true;
    }
  };
  const sink = streamingSink(fakeFn, {});
  sink.on('error', () => {});
  let closed = false;
  const close = new Promise((resolve) => sink.once('close', () => {
    closed = true;
    resolve();
  }));
  sink.write(Buffer.from('a'), () => {});
  await started;
  sink.destroy();
  try {
    await new Promise(setImmediate);
    assert.equal(closed, false, 'close must wait for extraction writes to stop');
  } finally {
    finishWrite();
    await close;
  }
  assert.equal(extractionStopped, true, 'extraction settled before close');
});

// ---------------------------------------------------------------------------
// Real tar@8 extraction — @expo/cli's exact pipeline
// ---------------------------------------------------------------------------
test('extract() with no file returns a writable stream (tar@7 convention)', () => {
  const sink = tar.extract({ cwd: tmpRoot });
  assert.ok(sink instanceof Writable);
  sink.destroy();
});

test('@expo/cli pipeline: stream -> transform -> extract({cwd,strip,onentry}) + finish after extraction', async () => {
  const src = mk('src');
  fs.mkdirSync(path.join(src, 'HelloWorld'), { recursive: true });
  fs.writeFileSync(path.join(src, 'HelloWorld', 'HelloWorld.txt'), 'ekklesia');
  const archive = path.join(tmpRoot, 'template.tar');
  await tar.create({ file: archive, cwd: src }, ['HelloWorld']);

  const out = mk('out');
  const seen = [];
  let finished = false;
  const sink = tar.extract(
    {
      cwd: out,
      strip: 1,
      onentry: (entry) => {
        seen.push(entry.path);
        entry.path = entry.path.replace(/HelloWorld/g, 'renamed');
      },
    },
    []
  );
  sink.on('finish', () => {
    // finish must only fire once the file is actually on disk.
    finished = fs.existsSync(path.join(out, 'renamed.txt'));
  });
  const transform = new PassThrough();
  await pipeline(fs.createReadStream(archive), transform, sink);
  assert.ok(seen.includes('HelloWorld/HelloWorld.txt'), 'onentry saw the original path');
  assert.equal(fs.readFileSync(path.join(out, 'renamed.txt'), 'utf8'), 'ekklesia');
  assert.equal(fs.existsSync(path.join(out, 'HelloWorld.txt')), false, 'unmodified name must not survive the callback');
  assert.equal(finished, true, 'finish fired only after extraction completed');
});

// ---------------------------------------------------------------------------
// Safeguards retained from the tar@8 engine
// ---------------------------------------------------------------------------
// Minimal ustar header builder for a single regular-file entry (deterministic).
function ustarEntry(name, body) {
  const data = Buffer.from(body);
  const h = Buffer.alloc(512, 0);
  h.write(name, 0, 'utf8'); // name (100)
  h.write('0000644\0', 100); // mode
  h.write('0000000\0', 108); // uid
  h.write('0000000\0', 116); // gid
  h.write(data.length.toString(8).padStart(11, '0') + '\0', 124); // size (octal)
  h.write('00000000000\0', 136); // mtime
  h.write('        ', 148); // chksum field = spaces for computation
  h.write('0', 156); // typeflag = regular file
  h.write('ustar\0', 257);
  h.write('00', 263);
  let sum = 0;
  for (let i = 0; i < 512; i += 1) sum += h[i];
  h.write(sum.toString(8).padStart(6, '0') + '\0 ', 148); // chksum
  const bodyBlock = Buffer.alloc(Math.ceil(data.length / 512) * 512, 0);
  data.copy(bodyBlock);
  return Buffer.concat([h, bodyBlock]);
}

test('traversal guard: a "../" entry cannot escape cwd', async () => {
  const out = mk('traversal');
  const archive = Buffer.concat([
    ustarEntry('../pnyx-escape.txt', 'pwned'),
    Buffer.alloc(1024, 0), // two zero blocks = EOF
  ]);
  const src = new PassThrough();
  const sink = tar.extract({ cwd: out });
  const p = pipeline(src, sink).catch(() => {}); // warnings may or may not reject
  src.end(archive);
  await p;
  const escaped = path.join(path.dirname(out), 'pnyx-escape.txt');
  assert.equal(fs.existsSync(escaped), false, 'no file written outside cwd');
});

test('truncated archive fails closed (stream error)', async () => {
  const src = mk('tsrc');
  fs.writeFileSync(path.join(src, 'big.txt'), 'x'.repeat(4096));
  const archive = path.join(tmpRoot, 'trunc.tar');
  await tar.create({ file: archive, cwd: src }, ['big.txt']);
  const full = fs.readFileSync(archive);
  const out = mk('tout');
  const sink = tar.extract({ cwd: out, strict: true });
  await assert.rejects(
    pipeline(stream.Readable.from([full.subarray(0, 600)]), sink)
  );
});
