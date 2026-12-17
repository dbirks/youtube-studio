/**
 * Central keyboard registry (handoff "Keyboard").
 *
 * Shortcuts are registered by screens and the shell; the registry owns the
 * keydown handling and the "?" overlay list. Keys typed into inputs,
 * textareas, selects or contenteditable elements are ignored unless the
 * shortcut explicitly allows it.
 */

export interface Shortcut {
  /** KeyboardEvent.key value, e.g. "n", "?", "Escape", "ArrowLeft". */
  key: string;
  /** Human-readable description shown in the "?" overlay. */
  description: string;
  handler: () => void;
  /** Fire even while typing in an input. Default false. */
  allowInInputs?: boolean;
}

const TYPING_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  let el: Element | null = target;
  while (el !== null) {
    if (TYPING_TAGS.has(el.tagName)) return true;
    const contentEditable = el.getAttribute('contenteditable');
    if (contentEditable !== null && contentEditable !== 'false') return true;
    el = el.parentElement;
  }
  return false;
}

export class ShortcutRegistry {
  private shortcuts: Shortcut[] = [];

  /** Register a shortcut; returns an unregister function. */
  register(shortcut: Shortcut): () => void {
    this.shortcuts.push(shortcut);
    return () => {
      this.shortcuts = this.shortcuts.filter((s) => s !== shortcut);
    };
  }

  /** All registered shortcuts, sorted by key for the overlay. */
  list(): Shortcut[] {
    return [...this.shortcuts].sort((a, b) => a.key.localeCompare(b.key));
  }

  /**
   * Handle a keydown. Returns true when a shortcut fired.
   * Modifier combos (ctrl/meta/alt) are never captured.
   */
  handleKey(event: KeyboardEvent): boolean {
    if (event.ctrlKey || event.metaKey || event.altKey) return false;
    const match = this.shortcuts.find((s) => s.key === event.key);
    if (!match) return false;
    if (!match.allowInInputs && isTypingTarget(event.target)) return false;
    event.preventDefault();
    match.handler();
    return true;
  }
}
