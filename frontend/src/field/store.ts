/** IndexedDB storage for the offline field app (no external library).
 *
 * Stores: assignments (downloaded visits), drafts (local submissions), outbox (queued sync
 * operations, in order), photos (image blobs waiting for upload), meta (identity, device).
 */

const NAME = "jalniva-field";
const VERSION = 1;
export const STORES = ["assignments", "drafts", "outbox", "photos", "meta"] as const;
export type StoreName = (typeof STORES)[number];

let opening: Promise<IDBDatabase> | null = null;

export function openDb(): Promise<IDBDatabase> {
  if (!opening) {
    opening = new Promise((resolve, reject) => {
      const req = indexedDB.open(NAME, VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        for (const s of STORES) {
          if (!db.objectStoreNames.contains(s)) {
            db.createObjectStore(s, s === "outbox" ? { keyPath: "seq", autoIncrement: true } : { keyPath: "id" });
          }
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  return opening;
}

function tx<T>(store: StoreName, mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return openDb().then((db) => new Promise<T>((resolve, reject) => {
    const t = db.transaction(store, mode);
    const r = fn(t.objectStore(store));
    t.oncomplete = () => resolve(r.result);
    t.onerror = () => reject(t.error);
    t.onabort = () => reject(t.error);
  }));
}

export const idb = {
  all: <T>(s: StoreName) => tx<T[]>(s, "readonly", (x) => x.getAll() as IDBRequest<T[]>),
  get: <T>(s: StoreName, key: IDBValidKey) => tx<T | undefined>(s, "readonly", (x) => x.get(key) as IDBRequest<T | undefined>),
  put: <T>(s: StoreName, v: T) => tx<IDBValidKey>(s, "readwrite", (x) => x.put(v)),
  del: (s: StoreName, key: IDBValidKey) => tx<undefined>(s, "readwrite", (x) => x.delete(key) as IDBRequest<undefined>),
  clear: (s: StoreName) => tx<undefined>(s, "readwrite", (x) => x.clear() as IDBRequest<undefined>),
};
