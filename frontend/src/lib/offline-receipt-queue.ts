/** Offline IndexedDB queue for mobile receipt capture with safe memory fallback. */

export interface OfflineReceiptItem {
  id: string;
  businessId: string;
  filename: string;
  contentBase64: string;
  rawText: string;
  projectId: string | null;
  createdAt: string;
}

const DB_NAME = "ledgerpilot-offline-queue";
const STORE_NAME = "receipts";
const DB_VERSION = 1;

const memoryFallback: OfflineReceiptItem[] = [];

function hasIndexedDb(): boolean {
  return typeof indexedDB !== "undefined";
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        const store = db.createObjectStore(STORE_NAME, { keyPath: "id" });
        store.createIndex("by_business", "businessId", { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function enqueueOfflineReceipt(
  item: Omit<OfflineReceiptItem, "id" | "createdAt">,
): Promise<OfflineReceiptItem> {
  const full: OfflineReceiptItem = {
    ...item,
    id:
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `offline-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`,
    createdAt: new Date().toISOString(),
  };

  if (!hasIndexedDb()) {
    memoryFallback.push(full);
    return full;
  }

  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(full);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    return full;
  } finally {
    db.close();
  }
}

export async function listOfflineReceipts(
  businessId: string,
): Promise<OfflineReceiptItem[]> {
  if (!hasIndexedDb()) {
    return memoryFallback.filter((item) => item.businessId === businessId);
  }
  const db = await openDb();
  try {
    return await new Promise<OfflineReceiptItem[]>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readonly");
      const idx = tx.objectStore(STORE_NAME).index("by_business");
      const req = idx.getAll(businessId);
      req.onsuccess = () =>
        resolve(
          ((req.result as OfflineReceiptItem[]) || []).sort((a, b) =>
            a.createdAt.localeCompare(b.createdAt),
          ),
        );
      req.onerror = () => reject(req.error);
    });
  } finally {
    db.close();
  }
}

export async function removeOfflineReceipt(id: string): Promise<void> {
  if (!hasIndexedDb()) {
    const idx = memoryFallback.findIndex((x) => x.id === id);
    if (idx >= 0) memoryFallback.splice(idx, 1);
    return;
  }
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

export async function flushOfflineReceipts(
  businessId: string,
  uploader: (item: OfflineReceiptItem) => Promise<void>,
): Promise<{ synced: number; failed: number }> {
  const items = await listOfflineReceipts(businessId);
  let synced = 0;
  let failed = 0;
  for (const item of items) {
    try {
      await uploader(item);
      await removeOfflineReceipt(item.id);
      synced += 1;
    } catch {
      failed += 1;
    }
  }
  return { synced, failed };
}
