import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Camera,
  CheckCircle2,
  FileCheck2,
  Upload,
  WifiOff,
} from "lucide-react";
import { readPicture } from "../components/ai-draft";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  enqueueOfflineReceipt,
  flushOfflineReceipts,
  listOfflineReceipts,
  type OfflineReceiptItem,
} from "../lib/offline-receipt-queue";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  PageHeading,
  Table,
  humanize,
  money,
} from "../components/ui";
import { useBusiness } from "./context";

export function ReceiptCapture() {
  const b = useBusiness();
  const path = { business_id: b.id };
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [notesText, setNotesText] = useState("");
  const [projectId, setProjectId] = useState("");
  const [cameraError, setCameraError] = useState("");
  const [streamActive, setStreamActive] = useState(false);
  const [isOnline, setIsOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [offlineQueue, setOfflineQueue] = useState<OfflineReceiptItem[]>([]);
  const [offlineMessage, setOfflineMessage] = useState("");
  const [syncingOffline, setSyncingOffline] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const mountedRef = useRef(true);

  const reloadOfflineQueue = useCallback(async () => {
    const items = await listOfflineReceipts(b.id);
    if (mountedRef.current) {
      setOfflineQueue(items);
    }
  }, [b.id]);

  const syncOfflineQueue = useCallback(async () => {
    setSyncingOffline(true);
    try {
      const outcome = await flushOfflineReceipts(b.id, async (item) => {
        await result(
          api.POST("/api/v1/businesses/{business_id}/documents/ingest", {
            params: { path: { business_id: b.id } },
            body: {
              channel: "mobile_capture",
              filename: item.filename,
              raw_text: item.rawText,
              content_base64: item.contentBase64,
              project_id: item.projectId,
              create_draft: true,
            } as never,
          }),
        );
      });
      await reloadOfflineQueue();
      if (outcome.synced > 0 && mountedRef.current) {
        setOfflineMessage(
          `Synced ${outcome.synced} offline receipt${outcome.synced === 1 ? "" : "s"} to your workspace.`,
        );
        void queryClient.invalidateQueries({
          queryKey: [...keys.business(b.id), "document-fingerprints"],
        });
        void queryClient.invalidateQueries({
          queryKey: [...keys.business(b.id), "source-drafts"],
        });
      }
    } finally {
      if (mountedRef.current) {
        setSyncingOffline(false);
      }
    }
  }, [b.id, reloadOfflineQueue]);

  const stopCamera = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    if (mountedRef.current) {
      setStreamActive(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    reloadOfflineQueue().catch(() => {
      if (mountedRef.current) {
        setOfflineMessage(
          "Could not read the offline receipt queue on this browser.",
        );
      }
    });
    const onOnline = () => {
      setIsOnline(true);
      syncOfflineQueue().catch(() => {
        if (mountedRef.current) {
          setOfflineMessage(
            "Offline receipts could not sync automatically. Use Sync now to retry.",
          );
        }
      });
    };
    const onOffline = () => setIsOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      mountedRef.current = false;
      stopCamera();
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [reloadOfflineQueue, syncOfflineQueue, stopCamera]);

  useEffect(() => {
    if (streamActive && videoRef.current && streamRef.current) {
      videoRef.current.srcObject = streamRef.current;
    }
  }, [streamActive]);

  const projects = useQuery({
    queryKey: [...keys.business(b.id), "projects-capture"],
    enabled: Boolean(b.p2_projects_available),
    retry: false,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/projects", {
          signal,
          params: { path },
        }),
      ),
  });

  const fingerprints = useQuery({
    queryKey: [...keys.business(b.id), "document-fingerprints"],
    retry: false,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/documents/fingerprints", {
          signal,
          params: { path, query: { limit: 20 } },
        }),
      ),
  });

  const startCamera = async () => {
    setCameraError("");
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraError(
        "Live camera preview is not supported in this browser. Use the Snap or choose receipt button below.",
      );
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
      });
      if (!mountedRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
      }
      streamRef.current = stream;
      setStreamActive(true);
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
      }
    } catch {
      if (mountedRef.current) {
        setCameraError(
          "Camera permission was declined or unavailable. You can still snap or choose a photo below.",
        );
      }
    }
  };

  const captureFrame = () => {
    const video = videoRef.current;
    if (!video) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 800;
    canvas.height = video.videoHeight || 1000;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob((blob) => {
      if (blob) {
        const f = new File([blob], `receipt-${Date.now()}.jpg`, {
          type: "image/jpeg",
        });
        setSelectedFile(f);
        stopCamera();
      }
    }, "image/jpeg");
  };

  const captureMutation = useMutation({
    mutationFn: async () => {
      let b64 = "";
      let fname = "mobile-receipt.jpg";
      if (selectedFile) {
        fname = selectedFile.name;
        const picture =
          /^image\/(jpeg|png|webp)$/.test(selectedFile.type) ||
          /\.(jpe?g|png|webp)$/i.test(selectedFile.name);
        // Photos are shrunk in the browser so the whole picture arrives; other
        // files (PDF, HEIC) are sent as they are.
        b64 = picture
          ? (await readPicture(selectedFile)).data
          : await wholeFile(selectedFile);
      }
      if (!isOnline) {
        await enqueueOfflineReceipt({
          businessId: b.id,
          filename: fname,
          contentBase64: b64,
          rawText: notesText,
          projectId: projectId || null,
        });
        await reloadOfflineQueue();
        setSelectedFile(null);
        setNotesText("");
        setOfflineMessage(
          `Saved "${fname}" offline — it will upload automatically as soon as your signal returns.`,
        );
        return { status: "queued_offline" } as CaptureResult;
      }
      try {
        return (await result(
          api.POST("/api/v1/businesses/{business_id}/documents/ingest", {
            params: { path },
            body: {
              channel: "mobile_capture",
              filename: fname,
              raw_text: notesText,
              content_base64: b64,
              project_id: projectId || null,
              create_draft: true,
            } as never,
          }),
        )) as CaptureResult;
      } catch (err) {
        if (typeof navigator !== "undefined" && !navigator.onLine) {
          await enqueueOfflineReceipt({
            businessId: b.id,
            filename: fname,
            contentBase64: b64,
            rawText: notesText,
            projectId: projectId || null,
          });
          await reloadOfflineQueue();
          setSelectedFile(null);
          setNotesText("");
          setOfflineMessage(
            `Connection dropped — saved "${fname}" in the offline queue for auto-sync.`,
          );
          return { status: "queued_offline" } as CaptureResult;
        }
        throw err;
      }
    },
    onSuccess: (data) => {
      if (data.status && data.status !== "extracted") return;
      setSelectedFile(null);
      setNotesText("");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "document-fingerprints"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "source-drafts"],
      });
    },
  });

  const lastResult = captureMutation.data;
  const documents = Array.isArray(
    (fingerprints.data as { items?: unknown[] } | undefined)?.items,
  )
    ? ((fingerprints.data as { items: CapturedDocument[] }).items ?? [])
    : [];

  return (
    <>
      <PageHeading
        eyebrow="RECEIPT CAPTURE"
        title="Snap a receipt or invoice"
        description="Take a photo or upload a scan. LedgerPilot reads the vendor, date, tax and total, stops duplicates across channels, and prepares an expense draft for you to review."
      />

      {cameraError && (
        <div className="notice error" role="alert">
          {cameraError}
        </div>
      )}
      {(!isOnline || offlineQueue.length > 0 || offlineMessage) && (
        <div className="notice" role="status">
          <WifiOff size={16} aria-hidden="true" />
          <div style={{ flex: 1 }}>
            {!isOnline && (
              <strong>
                Offline mode — receipts queue safely on this device.{" "}
              </strong>
            )}
            {offlineQueue.length > 0 && (
              <span>
                {offlineQueue.length} receipt
                {offlineQueue.length === 1 ? "" : "s"} waiting for signal.{" "}
              </span>
            )}
            {offlineMessage ? <span>{offlineMessage}</span> : null}
          </div>
          {isOnline && offlineQueue.length > 0 && (
            <Button
              type="button"
              variant="secondary"
              busy={syncingOffline}
              onClick={() => {
                syncOfflineQueue().catch(() => {
                  if (mountedRef.current) {
                    setOfflineMessage(
                      "Could not sync offline receipts right now. Please try again.",
                    );
                  }
                });
              }}
            >
              Sync now
            </Button>
          )}
        </div>
      )}
      <ErrorNotice error={captureMutation.error} />

      <section
        className="panel panel-pad capture-panel"
        data-help-id="capture-upload"
      >
        <div className="capture-head">
          <div>
            <h2>Capture a receipt</h2>
            <p className="muted">
              Photos are read for you. Anything that isn&apos;t a receipt is
              refused instead of guessed.
            </p>
          </div>
          {!streamActive ? (
            <Button type="button" variant="secondary" onClick={startCamera}>
              <Camera size={16} /> Use camera
            </Button>
          ) : (
            <div className="actions">
              <Button type="button" onClick={captureFrame}>
                <Camera size={16} /> Take photo
              </Button>
              <Button type="button" variant="ghost" onClick={stopCamera}>
                Close camera
              </Button>
            </div>
          )}
        </div>

        {streamActive && (
          <video
            ref={videoRef}
            className="capture-video"
            autoPlay
            playsInline
            muted
          />
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            captureMutation.mutate();
          }}
        >
          <label
            className={`upload-zone${selectedFile ? " has-file" : ""}`}
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              const file = e.dataTransfer.files?.[0];
              if (file) {
                captureMutation.reset();
                setSelectedFile(file);
              }
            }}
          >
            <span className="upload-zone-icon" aria-hidden="true">
              {selectedFile ? <FileCheck2 size={22} /> : <Upload size={22} />}
            </span>
            <strong>
              {selectedFile
                ? selectedFile.name
                : "Drop a receipt here, or choose a file"}
            </strong>
            <span className="muted">
              {selectedFile
                ? `${Math.max(1, Math.round(selectedFile.size / 1024))} KB · choose another to replace it`
                : "JPEG, PNG or PDF"}
            </span>
            <input
              className="sr-only"
              type="file"
              accept="image/*,.pdf"
              capture="environment"
              onChange={(e) => {
                captureMutation.reset();
                setSelectedFile(e.target.files?.[0] || null);
                e.target.value = "";
              }}
            />
          </label>

          <div className="form-grid">
            <Field
              label="Receipt details (optional)"
              hint="Type these when there's no photo, e.g. Cafe Clifton lunch, Total 48.50 PKR."
            >
              <input
                value={notesText}
                onChange={(e) => setNotesText(e.target.value)}
                placeholder="Merchant, date and total"
              />
            </Field>
            {Array.isArray(projects.data?.items) &&
              projects.data.items.length > 0 && (
                <Field label="Attach to project (optional)">
                  <select
                    value={projectId}
                    onChange={(e) => setProjectId(e.target.value)}
                  >
                    <option value="">No project</option>
                    {projects.data.items.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </Field>
              )}
          </div>

          <div className="actions">
            <Button
              type="submit"
              busy={captureMutation.isPending}
              disabled={!selectedFile && !notesText.trim()}
            >
              {captureMutation.isPending
                ? "Reading receipt…"
                : "Read receipt & prepare draft"}
            </Button>
          </div>
        </form>

        {lastResult &&
        lastResult.status &&
        lastResult.status !== "extracted" &&
        lastResult.status !== "queued_offline" ? (
          <div className="notice warning-notice" role="alert">
            <AlertTriangle size={18} aria-hidden="true" />
            <div>
              <strong>
                {lastResult.status === "not_a_receipt"
                  ? "This doesn’t look like a receipt"
                  : "We couldn’t read this receipt"}
              </strong>
              <p>{lastResult.message}</p>
            </div>
          </div>
        ) : null}

        {lastResult?.extraction && (
          <div className="notice success capture-result" role="status">
            <CheckCircle2 size={18} aria-hidden="true" />
            <div>
              <strong>
                {lastResult.deduplication?.deduplicated
                  ? "Matched an existing document, so no duplicate was made"
                  : "Draft prepared for review"}
              </strong>
              <dl>
                <dt>Vendor</dt>
                <dd>{lastResult.extraction.vendor_name || "—"}</dd>
                <dt>Date</dt>
                <dd>{lastResult.extraction.issue_date || "—"}</dd>
                <dt>Total</dt>
                <dd className="mono">
                  {lastResult.extraction.total_amount
                    ? money(
                        lastResult.extraction.total_amount,
                        lastResult.extraction.currency || b.currency,
                      )
                    : "Not found"}
                </dd>
              </dl>
            </div>
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="captured-title">
        <header className="panel-heading">
          <div>
            <h2 id="captured-title">Recent documents</h2>
            <p className="muted">
              Receipts from the camera, uploads, supplier portals and email
              share one fingerprint, so nothing is entered twice.
            </p>
          </div>
        </header>
        <Table
          caption="Recent captured documents"
          rows={documents}
          rowKey={(r) => r.id}
          emptyText="No captured receipts yet."
          columns={[
            {
              label: "Vendor",
              render: (r) => <strong>{r.vendor_name || "—"}</strong>,
            },
            { label: "Reference", render: (r) => r.doc_number || "—" },
            {
              label: "Total",
              render: (r) => money(r.total_amount, r.currency || b.currency),
            },
            {
              label: "Channels",
              render: (r) => (
                <div className="badges">
                  {(r.channels?.length ? r.channels : ["upload"]).map((c) => (
                    <Badge key={c}>{humanize(c)}</Badge>
                  ))}
                </div>
              ),
            },
          ]}
        />
      </section>
    </>
  );
}

type CaptureResult = {
  status?: "extracted" | "not_a_receipt" | "needs_details" | "queued_offline";
  message?: string;
  extraction?: {
    vendor_name?: string;
    document_type?: string;
    issue_date?: string;
    total_amount?: string;
    currency?: string;
    overall_confidence?: string;
  } | null;
  deduplication?: {
    deduplicated?: boolean;
    channels?: string[];
    source_draft_id?: string | null;
  } | null;
};

type CapturedDocument = {
  id: string;
  vendor_name: string;
  doc_number: string;
  total_amount: string;
  currency: string;
  channels: string[];
};

function wholeFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(new Error("The file couldn't be read."));
    reader.readAsDataURL(file);
  });
}
