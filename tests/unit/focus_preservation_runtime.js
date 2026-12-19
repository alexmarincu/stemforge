'use strict';

class FakeSessionStorage {
  constructor(entries = {}) {
    this.store = new Map(Object.entries(entries));
  }
  getItem(key) {
    return this.store.has(key) ? this.store.get(key) : null;
  }
  setItem(key, value) {
    this.store.set(key, String(value));
  }
  removeItem(key) {
    this.store.delete(key);
  }
}

function matchesSelector(el, selector) {
  return selector.split(',').some((part) => {
    part = part.trim();
    if (!part) return false;
    const tagMatch = /^([a-zA-Z][\w-]*)/.exec(part);
    const tag = tagMatch ? tagMatch[1].toLowerCase() : '';
    if (tag && el.tagName.toLowerCase() !== tag) return false;
    const rest = tag ? part.slice(tagMatch[0].length) : part;
    if (!rest) return true;
    const attrRe = /\[([^\]=]+)(?:="([^"]*)")?\]/g;
    let consumed = 0;
    let match;
    while ((match = attrRe.exec(rest)) !== null) {
      consumed += match[0].length;
      const actual = el.getAttribute(match[1]);
      if (actual === null) return false;
      if (match[2] !== undefined && actual !== match[2]) return false;
    }
    return consumed === rest.length;
  });
}

class FakeElement {
  constructor(document, tag, opts = {}) {
    this.document = document;
    this.tagName = tag.toUpperCase();
    this.attrs = {};
    for (const [name, value] of Object.entries(opts.attrs || {})) {
      this.attrs[name.toLowerCase()] = String(value);
    }
    const classes = [...(opts.classes || [])];
    this.classList = {
      [Symbol.iterator]: () => classes[Symbol.iterator](),
      contains: (name) => classes.includes(name),
      add: (name) => {
        if (!classes.includes(name)) classes.push(name);
      },
      remove: (name) => {
        const index = classes.indexOf(name);
        if (index >= 0) classes.splice(index, 1);
      },
    };
    this.children = [];
    this.parent = null;
    this._isBody = Boolean(opts.body);
    this._visible = opts.visible !== false;
    const text = opts.text || '';
    this.textContent = text;
    this.innerText = text;
    this.value = opts.value || '';
    this.disabled = Object.prototype.hasOwnProperty.call(this.attrs, 'disabled');
    if (Object.prototype.hasOwnProperty.call(this.attrs, 'tabindex')) {
      this.tabIndex = Number(this.attrs.tabindex);
    } else if (['button', 'input', 'select', 'textarea'].includes(tag.toLowerCase())) {
      this.tabIndex = 0;
    } else if (tag.toLowerCase() === 'a' && 'href' in this.attrs) {
      this.tabIndex = 0;
    } else {
      this.tabIndex = -1;
    }
  }
  get isConnected() {
    let node = this;
    while (node.parent) node = node.parent;
    return Boolean(node._isBody);
  }
  getClientRects() {
    return this._visible && this.isConnected ? [{}] : [];
  }
  getAttribute(name) {
    const key = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(this.attrs, key) ? this.attrs[key] : null;
  }
  setAttribute(name, value) {
    this.attrs[name.toLowerCase()] = String(value);
  }
  appendChild(child) {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index >= 0) this.children.splice(index, 1);
    child.parent = null;
    return child;
  }
  remove() {
    if (this.parent) this.parent.removeChild(this);
  }
  contains(node) {
    let current = node;
    while (current) {
      if (current === this) return true;
      current = current.parent;
    }
    return false;
  }
  closest(selector) {
    let current = this;
    while (current) {
      if (matchesSelector(current, selector)) return current;
      current = current.parent;
    }
    return null;
  }
  querySelectorAll(selector) {
    const found = [];
    const visit = (node) => {
      for (const child of node.children) {
        if (matchesSelector(child, selector)) found.push(child);
        visit(child);
      }
    };
    visit(this);
    return found;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  focus() {
    this.document.activeElement = this;
  }
  matches(selector) {
    return matchesSelector(this, selector);
  }
}

class FakeDocument {
  constructor() {
    this.body = new FakeElement(this, 'body', {body: true});
    this.activeElement = this.body;
    this.listeners = new Map();
  }
  createElement(tag, opts = {}) {
    return new FakeElement(this, tag, opts);
  }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  dispatch(type, event) {
    for (const handler of this.listeners.get(type) || []) handler(event);
  }
  querySelectorAll(selector) {
    return this.body.querySelectorAll(selector);
  }
  querySelector(selector) {
    return this.body.querySelector(selector);
  }
}

function createEnv({session = {}, handshake = true, setup = null} = {}) {
  const document = new FakeDocument();
  const windowListeners = new Map();
  const window = {
    did_handshake: handshake,
    addEventListener(type, handler) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(handler);
    },
  };
  const storage = new FakeSessionStorage(session);
  const emitted = [];
  let observerCallback = null;
  class FakeMutationObserver {
    constructor(callback) {
      observerCallback = callback;
    }
    observe() {}
    disconnect() {}
  }
  const rafQueue = [];
  const timers = [];
  const env = {
    document,
    window,
    storage,
    emitted,
    fireMutation: () => {
      if (observerCallback) observerCallback([]);
    },
    flushRaf: () => {
      let guard = 0;
      while (rafQueue.length) {
        const callback = rafQueue.shift();
        callback();
        if (++guard > 100) throw new Error('animation-frame loop');
      }
    },
    flushTimers: () => {
      let guard = 0;
      while (timers.length) {
        const callback = timers.shift();
        callback();
        if (++guard > 100) throw new Error('timer loop');
      }
    },
  };
  if (setup) setup(env);
  const factory = new Function(
    'window',
    'document',
    'Element',
    'getComputedStyle',
    'sessionStorage',
    'MutationObserver',
    'requestAnimationFrame',
    'setTimeout',
    'emitEvent',
    SF_FOCUS_SCRIPT
  );
  factory(
    window,
    document,
    FakeElement,
    (el) => ({visibility: el.attrs.visibility || 'visible'}),
    storage,
    FakeMutationObserver,
    (callback) => {
      rafQueue.push(callback);
      return rafQueue.length;
    },
    (callback) => {
      timers.push(callback);
      return timers.length;
    },
    (name, payload) => emitted.push({name, payload})
  );
  return env;
}

let checked = 0;
function assert(condition, message) {
  if (!condition) throw new Error(message);
  checked += 1;
}

const saveStorage = new FakeSessionStorage();
new Function('sessionStorage', SF_SAVE_SCRIPT)(saveStorage);
const savedViewState = saveStorage.getItem('sfViewState');
const savedFocus = saveStorage.getItem('sfFocusReturn');
assert(savedViewState !== null, 'the save script stores the view state');
assert(savedFocus !== null, 'the save script stores the focus return');
const savedView = JSON.parse(savedViewState);
assert(savedView.selected === 'track-1', 'the saved view keeps the selected Track');
assert(savedView.versions['track-1'] === 'render-1', 'the saved view keeps versions');
assert(savedView.focus === 'detail-settings', 'the saved view keeps the reload focus');
const savedReturn = JSON.parse(savedFocus);
assert(savedReturn.focus === 'detail-settings', 'the focus return keeps the opener');
assert(savedReturn.opener === 'detail-settings', 'the opener targets the Settings control');

const staleStorage = new FakeSessionStorage({sfFocusReturn: savedFocus});
new Function('sessionStorage', SF_SAVE_SCRIPT_NO_FOCUS)(staleStorage);
assert(
  staleStorage.getItem('sfFocusReturn') === null,
  'a focus-less reload clears a stale focus return'
);
const focuslessView = JSON.parse(staleStorage.getItem('sfViewState'));
assert(focuslessView.selected === null, 'a focus-less reload still saves its view state');

{
  const env = createEnv();
  const button = env.document.createElement('button', {
    attrs: {'data-focus-key': 'detail-settings'},
  });
  env.document.body.appendChild(button);
  env.window.sfRestoreFocus('detail-settings');
  assert(env.document.activeElement === button, 'a bare key restores an explicit control');
  env.document.activeElement = env.document.body;
  env.window.sfRestoreFocus('focus:detail-settings');
  assert(env.document.activeElement === button, 'a prefixed key restores an explicit control');
}

{
  const env = createEnv();
  const first = env.document.createElement('button', {attrs: {}});
  const drop = env.document.createElement('div', {
    attrs: {'data-focus-key': 'dropzone', tabindex: 0},
  });
  const importButton = env.document.createElement('button', {
    attrs: {'data-focus-key': 'import-audio'},
  });
  const track = env.document.createElement('div', {
    attrs: {role: 'button', tabindex: 0, 'aria-current': 'true'},
  });
  for (const el of [first, drop, importButton, track]) env.document.body.appendChild(el);
  env.window.sfRestoreFocus('missing');
  assert(env.document.activeElement === track, 'the selected Track row wins the fallback chain');
  track.remove();
  env.window.sfRestoreFocus('missing');
  assert(
    env.document.activeElement === importButton,
    'Import audio is the next fallback'
  );
  importButton.remove();
  env.window.sfRestoreFocus('missing');
  assert(env.document.activeElement === drop, 'the dropzone is the next fallback');
  drop.remove();
  env.window.sfRestoreFocus('missing');
  assert(env.document.activeElement === first, 'the first focusable control is last resort');
}

{
  const env = createEnv();
  const button = env.document.createElement('button', {attrs: {}});
  env.document.body.appendChild(button);
  env.fireMutation();
  env.flushRaf();
  assert(
    env.document.activeElement === env.document.body,
    'an idle mutation does not steal focus when no target was remembered'
  );
}

{
  const env = createEnv();
  const host = env.document.createElement('div', {attrs: {}});
  const opener = env.document.createElement('button', {
    attrs: {'data-focus-key': 'detail-settings'},
  });
  host.appendChild(opener);
  env.document.body.appendChild(host);
  env.document.dispatch('click', {target: opener});
  const dialog = env.document.createElement('div', {
    attrs: {role: 'dialog', 'aria-modal': 'true'},
  });
  const action = env.document.createElement('button', {
    attrs: {'data-focus-key': 'dialog-action'},
  });
  dialog.appendChild(action);
  env.document.body.appendChild(dialog);
  env.fireMutation();
  env.flushRaf();
  assert(dialog.contains(env.document.activeElement), 'the open dialog takes focus');
  host.remove();
  const replacementHost = env.document.createElement('div', {attrs: {}});
  const replacement = env.document.createElement('button', {
    attrs: {'data-focus-key': 'detail-settings'},
  });
  replacementHost.appendChild(replacement);
  env.document.body.appendChild(replacementHost);
  env.fireMutation();
  env.flushRaf();
  assert(dialog.contains(env.document.activeElement), 'focus stays inside the open dialog');
  dialog.remove();
  env.fireMutation();
  env.flushRaf();
  assert(
    env.document.activeElement === replacement,
    'closing restores a re-rendered opener by its key'
  );
}

{
  const env = createEnv();
  const track = env.document.createElement('div', {
    attrs: {role: 'button', tabindex: 0, 'aria-current': 'true'},
  });
  env.document.body.appendChild(track);
  const dialog = env.document.createElement('div', {
    attrs: {role: 'dialog', 'aria-modal': 'true'},
  });
  const cancel = env.document.createElement('button', {
    attrs: {'data-focus-key': 'consent-cancel'},
  });
  const disabled = env.document.createElement('button', {
    attrs: {'data-focus-key': 'youtube-modal-import', disabled: ''},
  });
  dialog.appendChild(cancel);
  dialog.appendChild(disabled);
  env.document.body.appendChild(dialog);
  env.fireMutation();
  env.flushRaf();
  env.document.activeElement = env.document.body;
  env.window.sfRestoreFocus('missing');
  assert(
    env.document.activeElement === cancel,
    'a missing target falls back inside the open dialog'
  );
  env.document.activeElement = env.document.body;
  env.window.sfRestoreFocus('youtube-modal-import');
  assert(
    env.document.activeElement === cancel,
    'a disabled target falls back inside the open dialog'
  );
}

{
  const env = createEnv({session: {sfFocusReturn: savedFocus}});
  env.flushRaf();
  const button = env.document.createElement('button', {
    attrs: {'data-focus-key': 'detail-settings'},
  });
  env.document.body.appendChild(button);
  env.fireMutation();
  env.flushRaf();
  assert(
    env.document.activeElement === button,
    'a reload restores the Settings opener after the page re-renders'
  );
}

{
  const env = createEnv({
    session: {sfFocusReturn: savedFocus, sfViewState: savedViewState},
    setup(context) {
      const importButton = context.document.createElement('button', {
        attrs: {'data-focus-key': 'import-audio'},
      });
      context.document.body.appendChild(importButton);
    },
  });
  env.flushRaf();
  assert(
    env.document.activeElement === env.document.body,
    'a pending view-state rebuild waits instead of overwriting the reload focus'
  );
  const button = env.document.createElement('button', {
    attrs: {'data-focus-key': 'detail-settings'},
  });
  env.document.body.appendChild(button);
  env.fireMutation();
  env.flushRaf();
  assert(
    env.document.activeElement === button,
    'the rebuilt detail Settings opener receives focus after the view state arrives'
  );
}

{
  const env = createEnv({session: {sfViewState: savedViewState}, handshake: false});
  assert(env.emitted.length === 0, 'the view-state relay waits for the handshake');
  env.window.did_handshake = true;
  env.flushTimers();
  assert(env.emitted.length === 1, 'the view-state relay emits once');
  assert(env.emitted[0].name === 'sf_view_state', 'the relay emits the page event');
  assert(env.emitted[0].payload.selected === 'track-1', 'the relay carries the selection');
  assert(
    env.emitted[0].payload.versions['track-1'] === 'render-1',
    'the relay carries the active versions'
  );
  assert(
    env.emitted[0].payload.focus === 'detail-settings',
    'the relay carries the reload focus'
  );
  assert(env.storage.getItem('sfViewState') === null, 'the relay consumes the saved view state');
}

assert(checked > 0, 'the runtime checks ran');
