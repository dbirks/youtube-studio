import type { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { invalidateForEvent } from './events';
import type { StudioEvent } from './types';

/**
 * invalidateForEvent records invalidations on the client; a recording fake
 * lets us assert exactly which keys each event touches without a running
 * query cache.
 */
function recordingClient(): { client: QueryClient; keys: unknown[][] } {
  const keys: unknown[][] = [];
  const client = {
    invalidateQueries: (arg: { queryKey: unknown[] }) => {
      keys.push(arg.queryKey);
    },
  } as unknown as QueryClient;
  return { client, keys };
}

function event(name: StudioEvent['name'], extra: Partial<StudioEvent> = {}): StudioEvent {
  return { seq: 7, name, ...extra };
}

describe('invalidateForEvent', () => {
  it('invalidates home and messages for message events', () => {
    const { client, keys } = recordingClient();
    invalidateForEvent(client, event('message.created'));
    expect(keys).toContainEqual(['messages']);
    expect(keys).toContainEqual(['home']);
  });

  it('invalidates the shell and the project for task updates', () => {
    const { client, keys } = recordingClient();
    invalidateForEvent(client, event('task.updated', { project_id: 'p1' }));
    expect(keys).toContainEqual(['shell']);
    expect(keys).toContainEqual(['home']);
    expect(keys).toContainEqual(['project', 'p1']);
  });

  it('invalidates the exact revision for revision updates', () => {
    const { client, keys } = recordingClient();
    invalidateForEvent(client, event('revision.updated', { id: 'r9', project_id: 'p1' }));
    expect(keys).toContainEqual(['revision', 'r9']);
    expect(keys).toContainEqual(['project', 'p1']);
  });

  it('invalidates the exact card for card updates', () => {
    const { client, keys } = recordingClient();
    invalidateForEvent(client, event('card.updated', { id: 'c3' }));
    expect(keys).toContainEqual(['card', 'c3']);
    expect(keys).toContainEqual(['home']);
  });

  it('does nothing without an id for id-bearing keys', () => {
    const { client, keys } = recordingClient();
    invalidateForEvent(client, event('publish.updated', { project_id: null }));
    expect(keys).toEqual([]);
  });
});
