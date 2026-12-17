import { describe, expect, it, vi } from 'vitest';
import { isTypingTarget, ShortcutRegistry } from './shortcuts';

function keydown(key: string): KeyboardEvent {
  return new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
}

describe('isTypingTarget', () => {
  it('detects inputs, textareas, selects and contenteditable', () => {
    const input = document.createElement('input');
    const textarea = document.createElement('textarea');
    const select = document.createElement('select');
    const editable = document.createElement('div');
    editable.setAttribute('contenteditable', 'true');
    const button = document.createElement('button');

    expect(isTypingTarget(input)).toBe(true);
    expect(isTypingTarget(textarea)).toBe(true);
    expect(isTypingTarget(select)).toBe(true);
    expect(isTypingTarget(editable)).toBe(true);
    expect(isTypingTarget(button)).toBe(false);
    expect(isTypingTarget(null)).toBe(false);
  });
});

describe('ShortcutRegistry', () => {
  it('fires the handler for a registered key', () => {
    const registry = new ShortcutRegistry();
    const handler = vi.fn();
    registry.register({ key: 'n', description: 'new note', handler });

    const event = keydown('n');
    expect(registry.handleKey(event)).toBe(true);
    expect(handler).toHaveBeenCalledOnce();
  });

  it('ignores keys while typing in an input', () => {
    const registry = new ShortcutRegistry();
    const handler = vi.fn();
    registry.register({ key: 'n', description: 'new note', handler });

    const input = document.createElement('input');
    document.body.append(input);
    const event = new KeyboardEvent('keydown', { key: 'n', bubbles: true, cancelable: true });
    Object.defineProperty(event, 'target', { value: input });

    expect(registry.handleKey(event)).toBe(false);
    expect(handler).not.toHaveBeenCalled();
    input.remove();
  });

  it('fires in inputs only when allowInInputs is set', () => {
    const registry = new ShortcutRegistry();
    const handler = vi.fn();
    registry.register({ key: 'Escape', description: 'close', handler, allowInInputs: true });

    const input = document.createElement('input');
    const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    Object.defineProperty(event, 'target', { value: input });

    expect(registry.handleKey(event)).toBe(true);
    expect(handler).toHaveBeenCalledOnce();
  });

  it('never captures modifier combos', () => {
    const registry = new ShortcutRegistry();
    const handler = vi.fn();
    registry.register({ key: 'n', description: 'new note', handler });

    const event = new KeyboardEvent('keydown', {
      key: 'n',
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    });
    expect(registry.handleKey(event)).toBe(false);
    expect(handler).not.toHaveBeenCalled();
  });

  it('unregisters', () => {
    const registry = new ShortcutRegistry();
    const handler = vi.fn();
    const unregister = registry.register({ key: 'n', description: 'new note', handler });
    unregister();
    expect(registry.handleKey(keydown('n'))).toBe(false);
    expect(registry.list()).toHaveLength(0);
  });

  it('lists shortcuts sorted by key', () => {
    const registry = new ShortcutRegistry();
    registry.register({ key: 'n', description: 'n', handler: () => {} });
    registry.register({ key: '?', description: '?', handler: () => {} });
    expect(registry.list().map((s) => s.key)).toEqual(['?', 'n']);
  });
});
