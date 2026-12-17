/**
 * Unit tests for the pure silence state machine (task: unit tests for
 * silence). Thresholds, the 8 s warning, the 30 s auto-pause, the
 * "keep listening" deferral and configurability.
 */

import { describe, expect, it } from 'vitest';
import { createSilenceMachine, SILENCE_AUTO_PAUSE_MS, SILENCE_WARN_MS } from './silence';

describe('silence machine', () => {
  it('stays listening below the warning threshold', () => {
    const machine = createSilenceMachine();
    expect(machine.tick(SILENCE_WARN_MS - 1)).toBe('listening');
    expect(machine.phase()).toBe('listening');
  });

  it('warns at 8 s of silence', () => {
    const machine = createSilenceMachine();
    expect(machine.tick(SILENCE_WARN_MS)).toBe('warning');
    expect(machine.phase()).toBe('warning');
    // Still warning (not auto-paused) until 30 s.
    expect(machine.tick(SILENCE_AUTO_PAUSE_MS - 1)).toBe('warning');
  });

  it('auto-pauses at 30 s of silence', () => {
    const machine = createSilenceMachine();
    expect(machine.tick(SILENCE_AUTO_PAUSE_MS)).toBe('auto_paused');
    expect(machine.phase()).toBe('auto_paused');
  });

  it('speech resets the clock and clears the warning', () => {
    const machine = createSilenceMachine();
    machine.tick(SILENCE_WARN_MS + 1_000);
    expect(machine.phase()).toBe('warning');
    machine.noteSpeech();
    expect(machine.phase()).toBe('listening');
    expect(machine.tick(0)).toBe('listening');
    expect(machine.tick(SILENCE_WARN_MS - 1)).toBe('listening');
  });

  it('"keep listening" defers the warning but never cancels the auto-pause', () => {
    const machine = createSilenceMachine();
    machine.tick(5_000);
    machine.keepListening();
    expect(machine.phase()).toBe('listening');
    // The warning is deferred by one warn window…
    expect(machine.tick(5_000 + SILENCE_WARN_MS - 1)).toBe('listening');
    // …but the auto-pause rule still fires at 30 s.
    expect(machine.tick(SILENCE_AUTO_PAUSE_MS)).toBe('auto_paused');
  });

  it('an explicit resume leaves auto_paused via reset()', () => {
    const machine = createSilenceMachine();
    machine.tick(SILENCE_AUTO_PAUSE_MS);
    expect(machine.phase()).toBe('auto_paused');
    machine.reset();
    expect(machine.phase()).toBe('listening');
    expect(machine.tick(0)).toBe('listening');
  });

  it('thresholds are configurable', () => {
    const machine = createSilenceMachine({ warnAfterMs: 2_000, autoPauseAfterMs: 5_000 });
    expect(machine.tick(1_999)).toBe('listening');
    expect(machine.tick(2_000)).toBe('warning');
    expect(machine.tick(5_000)).toBe('auto_paused');
  });

  it('tracks the injected silence duration', () => {
    const machine = createSilenceMachine();
    machine.tick(12_345);
    expect(machine.silentForMs()).toBe(12_345);
    machine.noteSpeech();
    expect(machine.silentForMs()).toBe(0);
  });
});
