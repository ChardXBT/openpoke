import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const sourcePath = path.join(__dirname, 'SettingsModal.tsx');

function createReactHarness() {
  const stateSlots = [];
  const effects = [];
  let hookIndex = 0;

  const React = {
    useState(initialValue) {
      const index = hookIndex++;
      if (stateSlots.length <= index) {
        stateSlots.push(typeof initialValue === 'function' ? initialValue() : initialValue);
      }
      const setValue = (nextValue) => {
        stateSlots[index] = typeof nextValue === 'function' ? nextValue(stateSlots[index]) : nextValue;
      };
      return [stateSlots[index], setValue];
    },
    useEffect(fn) {
      effects.push(fn);
    },
    useCallback(fn) {
      return fn;
    },
    useMemo(fn) {
      return fn();
    },
    createElement(type, props, ...children) {
      return { type, props: { ...(props || {}), children: children.length <= 1 ? children[0] : children } };
    },
  };
  React.default = React;

  return {
    React,
    effects,
    stateSlots,
    resetHooks() {
      hookIndex = 0;
      effects.length = 0;
    },
  };
}

function loadSettingsModule() {
  const harness = createReactHarness();
  const source = fs.readFileSync(sourcePath, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
    fileName: sourcePath,
  });
  const mod = { exports: {} };
  const requireStub = (id) => {
    if (id === 'react') return harness.React;
    throw new Error(`Unexpected import in test harness: ${id}`);
  };
  const run = new Function('require', 'module', 'exports', '__filename', 'React', outputText);
  run(requireStub, mod, mod.exports, sourcePath, harness.React);
  return { exports: mod.exports, harness };
}

function flattenChildren(children) {
  if (children === undefined || children === null || typeof children === 'boolean') return [];
  if (Array.isArray(children)) return children.flatMap(flattenChildren);
  return [children];
}

function textOf(node) {
  if (node === undefined || node === null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  return flattenChildren(node.props?.children).map(textOf).join('');
}

function* walk(node) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) yield* walk(child);
    return;
  }
  if (!node.props) return;
  yield node;
  for (const child of flattenChildren(node.props.children)) {
    yield* walk(child);
  }
}

function findButton(tree, label) {
  for (const node of walk(tree)) {
    if (node.type === 'button' && textOf(node).includes(label)) return node;
  }
  throw new Error(`button not found: ${label}; rendered text: ${textOf(tree)}`);
}

function installLocalStorageMock(behavior) {
  const calls = [];
  const storage = {
    getItem(key) {
      calls.push(['getItem', key]);
      return behavior.getItem?.(key) ?? null;
    },
    setItem(key, value) {
      calls.push(['setItem', key, value]);
      return behavior.setItem?.(key, value);
    },
    removeItem(key) {
      calls.push(['removeItem', key]);
      return behavior.removeItem?.(key);
    },
  };
  globalThis.localStorage = storage;
  return calls;
}

function captureConsoleWarn() {
  const messages = [];
  const original = console.warn;
  console.warn = (...args) => messages.push(args);
  return {
    messages,
    restore() {
      console.warn = original;
    },
  };
}

function jsonResponse(data, init = {}) {
  return {
    ok: init.ok ?? true,
    status: init.status ?? 200,
    json: async () => data,
  };
}

function renderModal(exports, harness) {
  harness.resetHooks();
  return exports.default({
    open: true,
    onClose() {},
    settings: { timezone: 'UTC' },
    onSave() {},
  });
}

test('useSettings logs once and keeps fallback when timezone persistence hits quota', () => {
  const { exports: mod, harness } = loadSettingsModule();
  installLocalStorageMock({
    setItem(key) {
      if (key === 'user_timezone') throw new DOMException('quota exceeded', 'QuotaExceededError');
    },
  });
  const warn = captureConsoleWarn();
  try {
    harness.resetHooks();
    const hook = mod.useSettings();
    assert.doesNotThrow(() => hook.setSettings({ timezone: 'Europe/London' }));
    assert.equal(harness.stateSlots[0].timezone, 'Europe/London');
    assert.equal(warn.messages.length, 1);
    assert.equal(warn.messages[0].length, 1);
    assert.match(String(warn.messages[0][0]), /user_timezone/);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
  }
});

test('useSettings rethrows unexpected localStorage read errors', () => {
  const { exports: mod, harness } = loadSettingsModule();
  installLocalStorageMock({
    getItem() {
      throw new TypeError('unexpected storage proxy failure');
    },
  });
  const warn = captureConsoleWarn();
  try {
    harness.resetHooks();
    mod.useSettings();
    assert.throws(() => harness.effects[0](), TypeError);
    assert.equal(warn.messages.length, 0);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
  }
});

test('useSettings rethrows unexpected localStorage write errors', () => {
  const { exports: mod, harness } = loadSettingsModule();
  installLocalStorageMock({
    setItem() {
      throw new TypeError('unexpected storage proxy failure');
    },
  });
  const warn = captureConsoleWarn();
  try {
    harness.resetHooks();
    const hook = mod.useSettings();
    assert.throws(() => hook.setSettings({ timezone: 'Europe/London' }), TypeError);
    assert.equal(warn.messages.length, 0);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
  }
});

test('connect Gmail logs when the connection request id cannot be persisted', async () => {
  const { exports: mod, harness } = loadSettingsModule();
  installLocalStorageMock({
    getItem() {
      return null;
    },
    setItem(key) {
      if (key === 'gmail_connection_request_id') throw new DOMException('blocked', 'SecurityError');
    },
  });
  globalThis.fetch = async () => jsonResponse({ ok: true, redirect_url: 'https://example.invalid/auth', connection_request_id: 'conn-1' });
  globalThis.window = { open() {}, confirm: () => true };
  const warn = captureConsoleWarn();
  try {
    const tree = renderModal(mod, harness);
    await findButton(tree, 'Connect Gmail').props.onClick();
    assert.equal(harness.stateSlots[7], 'conn-1');
    assert.equal(warn.messages.length, 1);
    assert.equal(warn.messages[0].length, 1);
    assert.match(String(warn.messages[0][0]), /gmail_connection_request_id/);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
    delete globalThis.fetch;
    delete globalThis.window;
  }
});

test('refresh Gmail status logs when connected state cannot be cached', async () => {
  const { exports: mod, harness } = loadSettingsModule();
  const storageCalls = installLocalStorageMock({
    getItem(key) {
      if (key === 'openpoke_user_id') return 'user-1';
      if (key === 'gmail_connection_request_id') return 'conn-1';
      return null;
    },
    setItem(key) {
      if (key === 'gmail_connected') throw new DOMException('quota exceeded', 'QuotaExceededError');
    },
  });
  globalThis.fetch = async () => jsonResponse({ ok: true, connected: true, email: 'person@example.com', user_id: 'user-1' });
  globalThis.window = {};
  const warn = captureConsoleWarn();
  try {
    const tree = renderModal(mod, harness);
    await findButton(tree, 'Refresh status').props.onClick();
    assert.equal(harness.stateSlots[5], true);
    assert.deepEqual(
      storageCalls.filter(([op]) => op === 'setItem').map(([, key]) => key),
      ['gmail_connected', 'gmail_email', 'openpoke_user_id'],
    );
    assert.equal(warn.messages.length, 1);
    assert.equal(warn.messages[0].length, 1);
    assert.match(String(warn.messages[0][0]), /gmail_connected/);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
    delete globalThis.fetch;
    delete globalThis.window;
  }
});

test('refresh Gmail status logs when stale connected cache cannot be cleared', async () => {
  const { exports: mod, harness } = loadSettingsModule();
  const storageCalls = installLocalStorageMock({
    getItem(key) {
      if (key === 'openpoke_user_id') return 'user-1';
      return null;
    },
    removeItem(key) {
      if (key === 'gmail_connected') throw new DOMException('blocked', 'SecurityError');
    },
  });
  globalThis.fetch = async () => jsonResponse({ ok: true, connected: false, status: 'PENDING' });
  globalThis.window = {};
  const warn = captureConsoleWarn();
  try {
    const tree = renderModal(mod, harness);
    await findButton(tree, 'Refresh status').props.onClick();
    assert.equal(harness.stateSlots[5], false);
    assert.deepEqual(
      storageCalls.filter(([op]) => op === 'removeItem').map(([, key]) => key),
      ['gmail_connected', 'gmail_email'],
    );
    assert.equal(warn.messages.length, 1);
    assert.equal(warn.messages[0].length, 1);
    assert.match(String(warn.messages[0][0]), /gmail_connected/);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
    delete globalThis.fetch;
    delete globalThis.window;
  }
});

test('disconnect Gmail logs when persisted state cannot be cleared', async () => {
  const { exports: mod, harness } = loadSettingsModule();
  const storageCalls = installLocalStorageMock({
    getItem(key) {
      if (key === 'openpoke_user_id') return 'user-1';
      return null;
    },
    removeItem() {
      throw new DOMException('blocked', 'SecurityError');
    },
  });
  globalThis.fetch = async () => jsonResponse({ ok: true });
  globalThis.window = { confirm: () => true };
  const warn = captureConsoleWarn();
  try {
    renderModal(mod, harness);
    harness.stateSlots[5] = true;
    const refreshed = renderModal(mod, harness);
    await findButton(refreshed, 'Disconnect').props.onClick();
    assert.deepEqual(
      storageCalls.filter(([op]) => op === 'removeItem').map(([, key]) => key),
      ['gmail_connected', 'gmail_email', 'gmail_connection_request_id', 'openpoke_user_id'],
    );
    assert.equal(harness.stateSlots[5], false);
    assert.equal(harness.stateSlots[7], '');
    assert.equal(warn.messages.length, 1);
    assert.equal(warn.messages[0].length, 1);
    assert.match(String(warn.messages[0][0]), /localStorage cleanup/);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
    delete globalThis.fetch;
    delete globalThis.window;
  }
});

test('initial Gmail state rethrows unexpected localStorage read errors', () => {
  const { exports: mod, harness } = loadSettingsModule();
  installLocalStorageMock({
    getItem() {
      throw new TypeError('unexpected storage proxy failure');
    },
  });
  const warn = captureConsoleWarn();
  try {
    renderModal(mod, harness);
    assert.throws(() => harness.effects[0](), TypeError);
    assert.equal(warn.messages.length, 0);
  } finally {
    warn.restore();
    delete globalThis.localStorage;
  }
});
