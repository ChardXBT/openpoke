import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const pokePanelSource = fs.readFileSync(path.join(__dirname, 'PokePanel.tsx'), 'utf8');
const settingsModalSource = fs.readFileSync(path.join(__dirname, 'SettingsModal.tsx'), 'utf8');

function extractFunction(source, name) {
  const sf = ts.createSourceFile('mod.ts', source, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TSX);
  for (const stmt of sf.statements) {
    if (ts.isFunctionDeclaration(stmt) && stmt.name?.text === name) {
      return stmt.getText(sf);
    }
  }
  throw new Error(`function ${name} not found`);
}

function loadSnippet(code) {
  const { outputText } = ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const mod = { exports: {} };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(require, mod, mod.exports);
  return mod.exports;
}

test('PokePanel passes AbortSignal.timeout to getJson and forget fetches', () => {
  assert.match(pokePanelSource, /export const FETCH_TIMEOUT_MS = 10_000;/);
  assert.match(pokePanelSource, /fetch\(url, \{ cache: 'no-store', signal: AbortSignal\.timeout\(FETCH_TIMEOUT_MS\) \}\)/);
  assert.match(pokePanelSource, /fetch\(`\/api\/me\?subject=\$\{encodeURIComponent\(subject\)\}`, \{\s*method: 'DELETE',\s*signal: AbortSignal\.timeout\(FETCH_TIMEOUT_MS\),\s*\}\)/);
});

test('SettingsModal passes AbortSignal.timeout to all three Gmail API fetches', () => {
  assert.match(settingsModalSource, /export const GMAIL_FETCH_TIMEOUT_MS = 15_000;/);
  for (const endpoint of ['/api/gmail/connect', '/api/gmail/status', '/api/gmail/disconnect']) {
    const pattern = new RegExp(`fetch\\('${endpoint.replaceAll('/', '\\/')}', \\{[\\s\\S]*?signal: AbortSignal\\.timeout\\(GMAIL_FETCH_TIMEOUT_MS\\),[\\s\\S]*?\\}\\);`);
    assert.match(settingsModalSource, pattern, `${endpoint} missing AbortSignal.timeout`);
  }
});

test('getJson returns null when a hanging fetch times out via AbortSignal.timeout', async () => {
  const getJsonSrc = extractFunction(pokePanelSource, 'getJson');
  const { getJson } = loadSnippet(`const FETCH_TIMEOUT_MS = 20;\nexport ${getJsonSrc}`);
  const origFetch = globalThis.fetch;
  let receivedSignal;
  globalThis.fetch = (_url, init) =>
    new Promise((_resolve, reject) => {
      receivedSignal = init?.signal;
      receivedSignal.addEventListener('abort', () => reject(receivedSignal.reason));
    });
  try {
    const result = await getJson('/api/me');
    assert.equal(result, null);
    assert.equal(receivedSignal.aborted, true);
    assert.equal(receivedSignal.reason?.name, 'TimeoutError');
  } finally {
    globalThis.fetch = origFetch;
  }
});

test('formatGmailError maps TimeoutError and AbortError to a friendly message', () => {
  const fnSrc = extractFunction(settingsModalSource, 'formatGmailError');
  const { formatGmailError } = loadSnippet(`export ${fnSrc}`);
  const timeoutErr = new DOMException('timed out', 'TimeoutError');
  const abortErr = new DOMException('aborted', 'AbortError');
  assert.equal(formatGmailError(timeoutErr, 'fallback'), 'Request timed out. Please try again.');
  assert.equal(formatGmailError(abortErr, 'fallback'), 'Request timed out. Please try again.');
  assert.equal(formatGmailError(new Error('network down'), 'fallback'), 'network down');
  assert.equal(formatGmailError('unknown', 'fallback'), 'fallback');
});
