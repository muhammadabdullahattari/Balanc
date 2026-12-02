import { describe, expect, it, vi } from "vitest";
import {
  enqueueOfflineReceipt,
  flushOfflineReceipts,
  listOfflineReceipts,
} from "../src/lib/offline-receipt-queue";

describe("Offline mobile PWA receipt queue", () => {
  it("queues receipts offline and flushes them in order when signal returns", async () => {
    const biz = "biz-test-offline-1";
    await enqueueOfflineReceipt({
      businessId: biz,
      filename: "lunch-karachi.jpg",
      contentBase64: "dGVzdA==",
      rawText: "Cafe Clifton 1200 PKR",
      projectId: null,
    });
    await enqueueOfflineReceipt({
      businessId: biz,
      filename: "fuel-lahore.jpg",
      contentBase64: "dGVzdDI=",
      rawText: "PSO Fuel 4500 PKR",
      projectId: null,
    });

    const queued = await listOfflineReceipts(biz);
    expect(queued).toHaveLength(2);
    expect(queued[0].filename).toBe("lunch-karachi.jpg");

    const uploaded: string[] = [];
    const uploader = vi.fn(async (item: { filename: string }) => {
      uploaded.push(item.filename);
    });
    const res = await flushOfflineReceipts(biz, uploader);
    expect(res).toEqual({ synced: 2, failed: 0 });
    expect(uploaded).toEqual(["lunch-karachi.jpg", "fuel-lahore.jpg"]);
    expect(await listOfflineReceipts(biz)).toHaveLength(0);
  });
});
