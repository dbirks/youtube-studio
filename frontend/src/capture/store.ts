/**
 * IndexedDB persistence for capture. Every chunk is written here BEFORE
 * upload and deleted only after the server acks it, so nothing is ever lost
 * across reloads, crashes and offline periods. Capture meta and context
 * events live here too.
 */

import type { CaptureMeta, ChunkRecord, ContextEventRecord } from './types';

const DB_NAME = 'studio-capture';
const DB_VERSION = 1;
const STORE_CHUNKS = 'chunks';
const STORE_META = 'meta';
const STORE_EVENTS = 'events';

export interface CaptureStore {
  putMeta(meta: CaptureMeta): Promise<void>;
  getMeta(clientId: string): Promise<CaptureMeta | null>;
  /** All metas, newest started first. */
  listMeta(): Promise<CaptureMeta[]>;
  deleteMeta(clientId: string): Promise<void>;

  putChunk(chunk: ChunkRecord): Promise<void>;
  getChunk(clientId: string, seq: number): Promise<ChunkRecord | null>;
  /** Chunks of one capture, ordered by seq. */
  listChunks(clientId: string): Promise<ChunkRecord[]>;
  /** Client ids that still have un-acked chunks. */
  listPendingChunkClientIds(): Promise<string[]>;
  deleteChunk(clientId: string, seq: number): Promise<void>;
  deleteChunks(clientId: string, seqs: number[]): Promise<void>;

  putEvent(event: ContextEventRecord): Promise<void>;
  /** Unsented events of one capture, ordered by clientSeq. */
  listEvents(clientId: string): Promise<ContextEventRecord[]>;
  deleteEvents(clientId: string, clientSeqs: number[]): Promise<void>;

  /** Drop all local data for a capture (chunks, events, meta). */
  deleteCapture(clientId: string): Promise<void>;
}

function chunkKey(clientId: string, seq: number): string {
  return `${clientId}:${seq}`;
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_CHUNKS)) {
        const store = db.createObjectStore(STORE_CHUNKS, { keyPath: 'key' });
        store.createIndex('clientId', 'clientId');
      }
      if (!db.objectStoreNames.contains(STORE_META)) {
        db.createObjectStore(STORE_META, { keyPath: 'clientId' });
      }
      if (!db.objectStoreNames.contains(STORE_EVENTS)) {
        const store = db.createObjectStore(STORE_EVENTS, { keyPath: 'key' });
        store.createIndex('clientId', 'clientId');
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('IndexedDB open failed'));
  });
}

function txDone(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onabort = () => reject(tx.error ?? new Error('IndexedDB transaction failed'));
    tx.onerror = () => reject(tx.error ?? new Error('IndexedDB transaction failed'));
  });
}

export function idbStore(): CaptureStore {
  let dbPromise: Promise<IDBDatabase> | null = null;
  const db = () => (dbPromise ??= openDb());

  return {
    async putMeta(meta) {
      const database = await db();
      const tx = database.transaction(STORE_META, 'readwrite');
      tx.objectStore(STORE_META).put(meta);
      await txDone(tx);
    },
    async getMeta(clientId) {
      const database = await db();
      const tx = database.transaction(STORE_META, 'readonly');
      const result = await new Promise<CaptureMeta | null>((resolve, reject) => {
        const request = tx.objectStore(STORE_META).get(clientId);
        request.onsuccess = () => resolve((request.result as CaptureMeta) ?? null);
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result;
    },
    async listMeta() {
      const database = await db();
      const tx = database.transaction(STORE_META, 'readonly');
      const result = await new Promise<CaptureMeta[]>((resolve, reject) => {
        const request = tx.objectStore(STORE_META).getAll();
        request.onsuccess = () => resolve((request.result as CaptureMeta[]) ?? []);
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result.sort((a, b) => (a.startedAt < b.startedAt ? 1 : -1));
    },
    async deleteMeta(clientId) {
      const database = await db();
      const tx = database.transaction(STORE_META, 'readwrite');
      tx.objectStore(STORE_META).delete(clientId);
      await txDone(tx);
    },

    async putChunk(chunk) {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readwrite');
      tx.objectStore(STORE_CHUNKS).put(chunk);
      await txDone(tx);
    },
    async getChunk(clientId, seq) {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readonly');
      const result = await new Promise<ChunkRecord | null>((resolve, reject) => {
        const request = tx.objectStore(STORE_CHUNKS).get(chunkKey(clientId, seq));
        request.onsuccess = () => resolve((request.result as ChunkRecord) ?? null);
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result;
    },
    async listChunks(clientId) {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readonly');
      const result = await new Promise<ChunkRecord[]>((resolve, reject) => {
        const request = tx.objectStore(STORE_CHUNKS).index('clientId').getAll(clientId);
        request.onsuccess = () => resolve((request.result as ChunkRecord[]) ?? []);
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result.sort((a, b) => a.seq - b.seq);
    },
    async listPendingChunkClientIds() {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readonly');
      const result = await new Promise<string[]>((resolve, reject) => {
        const ids = new Set<string>();
        const request = tx.objectStore(STORE_CHUNKS).openCursor();
        request.onsuccess = () => {
          const cursor = request.result;
          if (!cursor) {
            resolve([...ids]);
            return;
          }
          const record = cursor.value as ChunkRecord;
          ids.add(record.clientId);
          cursor.continue();
        };
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result;
    },
    async deleteChunk(clientId, seq) {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readwrite');
      tx.objectStore(STORE_CHUNKS).delete(chunkKey(clientId, seq));
      await txDone(tx);
    },
    async deleteChunks(clientId, seqs) {
      const database = await db();
      const tx = database.transaction(STORE_CHUNKS, 'readwrite');
      const store = tx.objectStore(STORE_CHUNKS);
      for (const seq of seqs) store.delete(chunkKey(clientId, seq));
      await txDone(tx);
    },

    async putEvent(event) {
      const database = await db();
      const tx = database.transaction(STORE_EVENTS, 'readwrite');
      tx.objectStore(STORE_EVENTS).put(event);
      await txDone(tx);
    },
    async listEvents(clientId) {
      const database = await db();
      const tx = database.transaction(STORE_EVENTS, 'readonly');
      const result = await new Promise<ContextEventRecord[]>((resolve, reject) => {
        const request = tx.objectStore(STORE_EVENTS).index('clientId').getAll(clientId);
        request.onsuccess = () => resolve((request.result as ContextEventRecord[]) ?? []);
        request.onerror = () => reject(request.error);
      });
      await txDone(tx);
      return result.sort((a, b) => a.clientSeq - b.clientSeq);
    },
    async deleteEvents(clientId, clientSeqs) {
      const database = await db();
      const tx = database.transaction(STORE_EVENTS, 'readwrite');
      const store = tx.objectStore(STORE_EVENTS);
      for (const clientSeq of clientSeqs) store.delete(chunkKey(clientId, clientSeq));
      await txDone(tx);
    },

    async deleteCapture(clientId) {
      const database = await db();
      const tx = database.transaction([STORE_CHUNKS, STORE_EVENTS, STORE_META], 'readwrite');
      const chunkStore = tx.objectStore(STORE_CHUNKS);
      const eventStore = tx.objectStore(STORE_EVENTS);
      const chunkRequest = chunkStore.index('clientId').openCursor(clientId);
      await new Promise<void>((resolve, reject) => {
        chunkRequest.onsuccess = () => {
          const cursor = chunkRequest.result;
          if (!cursor) {
            resolve();
            return;
          }
          cursor.delete();
          cursor.continue();
        };
        chunkRequest.onerror = () => reject(chunkRequest.error);
      });
      const eventRequest = eventStore.index('clientId').openCursor(clientId);
      await new Promise<void>((resolve, reject) => {
        eventRequest.onsuccess = () => {
          const cursor = eventRequest.result;
          if (!cursor) {
            resolve();
            return;
          }
          cursor.delete();
          cursor.continue();
        };
        eventRequest.onerror = () => reject(eventRequest.error);
      });
      tx.objectStore(STORE_META).delete(clientId);
      await txDone(tx);
    },
  };
}

/** In-memory store for unit tests and non-persistent contexts. */
export function memoryStore(): CaptureStore & { _dump(): unknown } {
  const meta = new Map<string, CaptureMeta>();
  const chunks = new Map<string, ChunkRecord>();
  const events = new Map<string, ContextEventRecord>();
  return {
    async putMeta(value) {
      meta.set(value.clientId, structuredClone(value));
    },
    async getMeta(clientId) {
      const value = meta.get(clientId);
      return value ? structuredClone(value) : null;
    },
    async listMeta() {
      return [...meta.values()]
        .sort((a, b) => (a.startedAt < b.startedAt ? 1 : -1))
        .map((value) => structuredClone(value));
    },
    async deleteMeta(clientId) {
      meta.delete(clientId);
    },
    // NOTE: chunk records are shallow-copied, NOT structuredClone-d: jsdom's
    // structuredClone flattens a Blob into a plain object, which would
    // corrupt chunk payloads in tests. Sharing the blob reference is fine
    // for an in-memory store.
    async putChunk(chunk) {
      chunks.set(chunk.key, { ...chunk });
    },
    async getChunk(clientId, seq) {
      const value = chunks.get(chunkKey(clientId, seq));
      return value ? { ...value } : null;
    },
    async listChunks(clientId) {
      return [...chunks.values()]
        .filter((chunk) => chunk.clientId === clientId)
        .sort((a, b) => a.seq - b.seq)
        .map((chunk) => ({ ...chunk }));
    },
    async listPendingChunkClientIds() {
      return [...new Set([...chunks.values()].map((chunk) => chunk.clientId))];
    },
    async deleteChunk(clientId, seq) {
      chunks.delete(chunkKey(clientId, seq));
    },
    async deleteChunks(clientId, seqs) {
      for (const seq of seqs) chunks.delete(chunkKey(clientId, seq));
    },
    async putEvent(event) {
      events.set(event.key, structuredClone(event));
    },
    async listEvents(clientId) {
      return [...events.values()]
        .filter((event) => event.clientId === clientId)
        .sort((a, b) => a.clientSeq - b.clientSeq)
        .map((event) => structuredClone(event));
    },
    async deleteEvents(clientId, clientSeqs) {
      for (const clientSeq of clientSeqs) events.delete(chunkKey(clientId, clientSeq));
    },
    async deleteCapture(clientId) {
      for (const key of [...chunks.keys()]) if (key.startsWith(`${clientId}:`)) chunks.delete(key);
      for (const key of [...events.keys()]) if (key.startsWith(`${clientId}:`)) events.delete(key);
      meta.delete(clientId);
    },
    _dump() {
      return {
        meta: [...meta.values()],
        chunks: [...chunks.values()],
        events: [...events.values()],
      };
    },
  };
}
