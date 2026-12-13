import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const ownerAuthPath = path.join(__dirname, '../../../lib/ownerAuth.ts');
const jsonBodyPath = path.join(__dirname, '../../../lib/jsonBody.ts');

function loadTsModule(sourcePath, requireForModule) {
  const source = fs.readFileSync(sourcePath, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: sourcePath,
  });
  const module = { exports: {} };
  const run = new Function('require', 'module', 'exports', '__filename', '__dirname', outputText);
  run(requireForModule, module, module.exports, sourcePath, path.dirname(sourcePath));
  return module.exports;
}

function loadRoute(routeName) {
  const ownerAuth = loadTsModule(ownerAuthPath, (id) => require(id));
  const jsonBody = loadTsModule(jsonBodyPath, (id) => require(id));
  const routePath = path.join(__dirname, routeName, 'route.ts');
  return loadTsModule(routePath, (id) => {
    if (id === '@/lib/ownerAuth') return ownerAuth;
    if (id === '@/lib/jsonBody') return jsonBody;
    return require(id);
  });
}

const routes = [
  { name: 'connect', emptyPayload: { user_id: '', auth_config_id: '' } },
  { name: 'status', emptyPayload: {} },
  { name: 'disconnect', emptyPayload: {} },
];

function requestFor(routeName, body) {
  return new Request(`http://localhost/api/gmail/${routeName}`, {
    method: 'POST',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body,
  });
}

async function withMockedUpstream(fn) {
  const originalFetch = globalThis.fetch;
  const originalToken = process.env.OPENPOKE_OWNER_TOKEN;
  const originalServer = process.env.PY_SERVER_URL;
  const calls = [];
  process.env.OPENPOKE_OWNER_TOKEN = 'test-owner-token';
  process.env.PY_SERVER_URL = 'http://python.test/';
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return new Response(JSON.stringify({ ok: true, upstream: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  try {
    return await fn(calls);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalToken === undefined) delete process.env.OPENPOKE_OWNER_TOKEN;
    else process.env.OPENPOKE_OWNER_TOKEN = originalToken;
    if (originalServer === undefined) delete process.env.PY_SERVER_URL;
    else process.env.PY_SERVER_URL = originalServer;
  }
}

for (const route of routes) {
  test(`${route.name} returns 400 and does not proxy malformed JSON`, async () => {
    const { POST } = loadRoute(route.name);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, '{"userId":'));
      assert.equal(response.status, 400);
      assert.equal(response.headers.get('content-type'), 'application/json; charset=utf-8');
      assert.deepEqual(await response.json(), { ok: false, error: 'Invalid JSON body' });
      assert.equal(calls.length, 0);
    });
  });

  test(`${route.name} returns 400 and does not proxy whitespace-only JSON`, async () => {
    const { POST } = loadRoute(route.name);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, '   \n\t  '));
      assert.equal(response.status, 400);
      assert.equal(calls.length, 0);
    });
  });

  test(`${route.name} proxies an empty request body as an empty JSON object`, async () => {
    const { POST } = loadRoute(route.name);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name));
      assert.equal(response.status, 200);
      assert.deepEqual(await response.json(), { ok: true, upstream: true });
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, `http://python.test/api/v1/gmail/${route.name}`);
      assert.deepEqual(JSON.parse(calls[0].init.body), route.emptyPayload);
    });
  });

  test(`${route.name} proxies a valid empty JSON object`, async () => {
    const { POST } = loadRoute(route.name);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, '{}'));
      assert.equal(response.status, 200);
      assert.equal(calls.length, 1);
      assert.deepEqual(JSON.parse(calls[0].init.body), route.emptyPayload);
    });
  });

  test(`${route.name} proxies valid null JSON with the existing empty-body semantics`, async () => {
    const { POST } = loadRoute(route.name);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, 'null'));
      assert.equal(response.status, 200);
      assert.equal(calls.length, 1);
      assert.deepEqual(JSON.parse(calls[0].init.body), route.emptyPayload);
    });
  });
}

for (const route of routes) {
  test(`${route.name} rejects invalid UTF-8 without changing the identifier`, async () => {
    const { POST } = loadRoute(route.name);
    const before = Buffer.from('{"userId":"fixture-');
    const after = Buffer.from('"}');
    const corrupted = Buffer.concat([before, Buffer.from([0xff]), after]);
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, corrupted));
      assert.equal(response.status, 400);
      assert.deepEqual(await response.json(), { ok: false, error: 'Invalid JSON body' });
      assert.equal(calls.length, 0);
    });
  });

  test(`${route.name} reports interrupted body reads without exposing the raw error`, async () => {
    const { POST } = loadRoute(route.name);
    const readFailure = new ReadableStream({
      start(controller) { controller.error(new Error('PRIVATE_FIXTURE_READ_DETAIL')); },
    });
    const request = new Request(`http://localhost/api/gmail/${route.name}`, {
      method: 'POST',
      body: readFailure,
      duplex: 'half',
    });
    await withMockedUpstream(async (calls) => {
      const response = await POST(request);
      assert.equal(response.status, 400);
      assert.deepEqual(await response.json(), { ok: false, error: 'Unable to read request body' });
      assert.equal(calls.length, 0);
    });
  });

  test(`${route.name} preserves valid Unicode and accepted UTF-8 BOM behavior`, async () => {
    const { POST } = loadRoute(route.name);
    const userId = 'café-fixture-🧪';
    const encoded = Buffer.from('\uFEFF' + JSON.stringify({ userId }), 'utf8');
    await withMockedUpstream(async (calls) => {
      const response = await POST(requestFor(route.name, encoded));
      assert.equal(response.status, 200);
      assert.equal(calls.length, 1);
      assert.deepEqual(JSON.parse(calls[0].init.body), { ...route.emptyPayload, user_id: userId });
    });
  });
}
