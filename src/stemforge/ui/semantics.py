"""The page's structural semantics: headings, dialog names, and button keys.

The shell owns exactly one top-level heading for its subject, nests card titles
at the second level, and nests a dialog's own sections at the third. Components
call :func:`heading` so the outline is declared in one place instead of inferred
from a font size.

Names and states are written as prop strings, which NiceGUI parses as Python
literals and sends to the client as data. They are quoted with :func:`json.dumps`
rather than HTML-escaped: no HTML decoder runs on a prop value, so an entity such
as ``&#x27;`` would become part of the announced name.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Final

from nicegui import events, ui

from stemforge import i18n

# Enter activates a clickable div; Space belongs to the shortcut listener, which
# claims it before this handler runs.
BUTTON_KEYS_JS: Final = """
(e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    emit(e.key);
  }
}
"""


# Quasar leaves the next Tab after a dialog's last control on the document body
# before wrapping; the page keeps Tab cycling inside the topmost open modal.
DIALOG_FOCUS_TRAP_JS: Final = """
(() => {
  if (window.sfDialogFocusTrap) return;
  window.sfDialogFocusTrap = true;
  const selector = 'a[href], button, input, select, textarea, [tabindex]';
  const shown = (el) => el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden';
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Tab' || event.altKey || event.ctrlKey || event.metaKey) return;
    const dialogs = [...document.querySelectorAll('[role="dialog"][aria-modal="true"]')]
      .filter((dialog) => shown(dialog) && dialog.getAttribute('aria-hidden') !== 'true');
    if (dialogs.length === 0) return;
    const dialog = dialogs[dialogs.length - 1];
    const items = [...dialog.querySelectorAll(selector)]
      .filter((el) => el.tabIndex >= 0 && !el.disabled && shown(el));
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (!items.includes(active)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    } else if (event.shiftKey && active === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  }, true);
})();
"""


# WebKitGTK includes aria-hidden Material icon ligature text in its parent's
# text interface; CSS-generated content is not exposed, so each Material icon
# keeps its ligature in data-sf-icon with no DOM text for WebKitGTK to collect.
ICON_LIGATURE_JS: Final = r"""
(() => {
  if (window.sfIconLigatures) return;
  window.sfIconLigatures = true;
  const ICON = [
    '.q-icon.material-icons',
    '.q-icon.material-icons-outlined',
    '.q-icon.material-icons-round',
    '.q-icon.material-icons-sharp',
    '.q-icon.material-symbols-outlined',
    '.q-icon.material-symbols-rounded',
    '.q-icon.material-symbols-sharp',
  ].join(', ');
  const convert = (el) => {
    if (!(el instanceof Element) || !el.matches(ICON)) return;
    const ligature = (el.textContent || '').trim();
    if (!ligature) return;
    if (el.getAttribute('data-sf-icon') !== ligature) {
      el.setAttribute('data-sf-icon', ligature);
    }
    el.replaceChildren();
  };
  const scan = (root) => {
    if (!(root instanceof Element)) return;
    if (root.matches(ICON)) convert(root);
    root.querySelectorAll(ICON).forEach(convert);
  };
  const observer = new MutationObserver((records) => {
    for (const record of records) {
      if (record.type === 'childList') {
        if (record.target instanceof Element) convert(record.target);
        record.addedNodes.forEach((node) => {
          if (node instanceof Element) scan(node);
        });
      } else if (record.type === 'characterData') {
        const parent = record.target.parentNode;
        const icon = parent instanceof Element ? parent.closest(ICON) : null;
        if (icon) convert(icon);
      }
    }
  });
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  scan(document.body || document.documentElement);
})();
"""


# A server re-render replaces a control's DOM node, so the browser drops focus
# to the body; a dialog opener can also vanish before Quasar restores it. The
# page remembers the last focused control's stable key, the last dialog opener,
# and restores the matching control after a mutation or reload.
FOCUS_PRESERVATION_JS: Final = r"""
(() => {
  if (window.sfFocusPreservation) return;
  window.sfFocusPreservation = true;

  const FOCUSABLE =
    'a[href], button, input, select, textarea, [tabindex], [role="button"], [role="radio"]';
  const DIALOG = '[role="dialog"][aria-modal="true"]';
  const shown = (el) => Boolean(el && el.isConnected && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden');
  const dialogs = () => [...document.querySelectorAll(DIALOG)]
    .filter((dialog) => shown(dialog) && dialog.getAttribute('aria-hidden') !== 'true');

  const openers = new WeakMap();
  const seenDialogs = new Set();
  let focusKey = null;
  let focusEl = null;
  let outsideKey = null;
  let outsideEl = null;
  let activation = null;
  let restoring = false;

  const keyOf = (el) => {
    if (!(el instanceof Element) || el === document.body) return null;
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || '';
    const explicit = el.getAttribute('data-focus-key');
    const classes = [...el.classList]
      .filter((name) => !name.startsWith('is-') && !name.startsWith('q-'))
      .sort().join('.');
    const base = `${tag}|${role}|${classes}|${explicit || ''}`;
    if (explicit) return base;
    const label = el.getAttribute('aria-label');
    if (label) return `${base}|label:${label}`;
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      const name = el.getAttribute('name') || '';
      const type = el.getAttribute('type') || '';
      const placeholder = el.getAttribute('placeholder') || '';
      return `${base}|field:${name}|${type}|${placeholder}`;
    }
    const text = (el.innerText || el.textContent || el.value || '')
      .replace(/\s+/g, ' ').trim().slice(0, 120);
    return `${base}|text:${text}`;
  };

  const remember = (el, key) => {
    focusKey = key;
    focusEl = el;
    if (!el.closest(DIALOG)) {
      outsideKey = key;
      outsideEl = el;
    }
    try {
      sessionStorage.setItem(
        'sfFocusReturn',
        JSON.stringify({focus: focusKey, opener: outsideKey}),
      );
    } catch (_) {}
  };

  const moveFocus = (el) => {
    if (!el || !el.isConnected || el.disabled || !shown(el)) return;
    const key = keyOf(el);
    if (key) remember(el, key);
    restoring = true;
    try { el.focus({preventScroll: true}); } catch (_) { el.focus(); }
    restoring = false;
  };

  const match = (key) => {
    if (!key) return null;
    const open = dialogs();
    const roots = open.length ? [open[open.length - 1]] : [document];
    for (const root of roots) {
      for (const el of root.querySelectorAll(FOCUSABLE)) {
        if (el.disabled || el.tabIndex < 0 || !shown(el)) continue;
        if (keyOf(el) === key) return el;
      }
    }
    return null;
  };

  const restoreOpener = (dialog) => {
    const opener = openers.get(dialog);
    if (opener && opener.isConnected && !opener.disabled && shown(opener)) {
      moveFocus(opener);
      return;
    }
    const fallback =
      document.querySelector('[aria-current="true"]') ||
      document.querySelector('[data-focus-key="import-audio"]') ||
      document.querySelector('[data-focus-key="dropzone"]') ||
      document.querySelector(FOCUSABLE);
    moveFocus(fallback);
  };

  const syncDialogs = () => {
    const open = dialogs();
    for (const dialog of [...seenDialogs]) {
      if (open.includes(dialog)) continue;
      seenDialogs.delete(dialog);
      restoreOpener(dialog);
    }
    for (const dialog of open) {
      if (seenDialogs.has(dialog)) continue;
      const opener = activation && activation.isConnected && !dialog.contains(activation)
        ? activation
        : (outsideEl && outsideEl.isConnected ? outsideEl : null);
      openers.set(dialog, opener);
      seenDialogs.add(dialog);
      activation = null;
      const heading = dialog.querySelector('[data-autofocus]');
      const first = [...dialog.querySelectorAll(FOCUSABLE)]
        .find((el) => el.tabIndex >= 0 && !el.disabled && shown(el));
      const target = heading || first;
      const active = document.activeElement;
      const onChrome = active === dialog ||
        (active instanceof Element && active.classList.contains('q-dialog__inner'));
      if (target && active !== target && (!dialog.contains(active) || onChrome)) {
        moveFocus(target);
      }
    }
  };

  const restoreFocus = () => {
    if (restoring) return;
    if (document.activeElement && document.activeElement !== document.body) return;
    if (focusEl && focusEl.isConnected) return;
    const target = match(focusKey) || match(outsideKey);
    if (target) moveFocus(target);
  };

  document.addEventListener('focusin', (event) => {
    if (restoring || !(event.target instanceof Element)) return;
    const key = keyOf(event.target);
    if (key) remember(event.target, key);
  }, true);

  for (const type of ['pointerdown', 'click', 'keydown']) {
    document.addEventListener(type, (event) => {
      if (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ') return;
      const target = event.target instanceof Element
        ? event.target.closest(FOCUSABLE)
        : null;
      if (target) activation = target;
    }, true);
  }

  const observer = new MutationObserver(() => {
    syncDialogs();
    requestAnimationFrame(() => {
      syncDialogs();
      restoreFocus();
    });
  });
  observer.observe(document.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['class', 'style', 'aria-hidden', 'disabled', 'hidden'],
  });

  window.addEventListener('focus', () => {
    if (document.activeElement === document.body && focusEl && focusEl.isConnected) {
      moveFocus(focusEl);
    }
  });

  try {
    const saved = JSON.parse(sessionStorage.getItem('sfFocusReturn') || 'null');
    if (saved && (saved.focus || saved.opener)) {
      focusKey = saved.focus || null;
      outsideKey = saved.opener || null;
      focusEl = null;
      outsideEl = null;
      requestAnimationFrame(() => {
        syncDialogs();
        restoreFocus();
      });
    }
  } catch (_) {}
})();
"""


def heading(text: str, *, level: int, css_class: str = "") -> ui.label:
    """One heading element at ``level`` carrying literal ``text``.

    ``ui.label`` hardcodes a ``div``; overriding the tag keeps the text element's
    plain-text rendering and gives the outline the element a screen reader jumps
    to. The tag is read when the element serialises, so it is set before the
    first client flush.
    """
    if not 1 <= level <= 6:
        raise ValueError(f"a heading level is 1 to 6, not {level}")
    element = ui.label(text)
    element.tag = f"h{level}"
    if css_class:
        element.classes(css_class)
    return element


def dialog_heading(text: str, *, css_class: str = "sf-title") -> ui.label:
    """The h2 title of :func:`titled_dialog`, focused when the dialog opens.

    The heading is programmatically focusable rather than a Tab stop, and
    Quasar's ``data-autofocus`` marker selects it over the first control.
    """
    return heading(text, level=2, css_class=css_class).props("tabindex=-1 data-autofocus")


def titled_dialog(title: str) -> ui.dialog:
    """A modal named by its visible title.

    Quasar owns the Escape close and the return of focus to the opening control;
    ``DIALOG_FOCUS_TRAP_JS`` keeps Tab cycling inside the open modal. ``role`` and
    ``aria-modal`` are written out so the modal contract is explicit on the
    element rather than only a runtime default; the caller renders ``title``
    with :func:`dialog_heading` so initial focus announces the title.
    """
    return ui.dialog().props("role=dialog aria-modal=true").props(aria_label(title))


def _quoted_prop(name: str, value: str) -> str:
    """One quote-safe prop assignment for a value NiceGUI parses as a literal."""
    return f"{name}={json.dumps(value)}"


def aria_label(text: str) -> str:
    """A quote-safe ``aria-label`` prop value for one translated name."""
    return _quoted_prop("aria-label", text)


def focus_key(key: str) -> str:
    """A quote-safe ``data-focus-key`` identity that survives a subtree rebuild."""
    return _quoted_prop("data-focus-key", key)


def pressed(active: bool) -> str:
    """The pressed state a toggle button announces."""
    return f'aria-pressed="{"true" if active else "false"}"'


def dismiss_button(
    dialog: ui.dialog,
    *,
    on_click: Callable[[], object] | None = None,
) -> ui.button:
    """The shared round dialog close control, named by its action."""
    label = i18n.t("common.dismiss")
    action = on_click if on_click is not None else dialog.close
    return ui.button(icon="close", on_click=action, color=None).props(
        "flat dense round size=sm " + aria_label(label)
    )


def value_text(text: str) -> str:
    """A quote-safe ``aria-valuetext`` prop value for a slider's current value."""
    return _quoted_prop("aria-valuetext", text)


def button_key_handler(
    action: Callable[[], object],
) -> Callable[[events.GenericEventArguments], Awaitable[None]]:
    """Run ``action`` on Enter, the activation key for a custom button."""

    async def handle(event: events.GenericEventArguments) -> None:
        if event.args != "Enter":
            return
        result = action()
        if inspect.isawaitable(result):
            await result

    return handle
