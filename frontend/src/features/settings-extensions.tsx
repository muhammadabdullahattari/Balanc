import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Archive, Download, RefreshCw, ShieldCheck } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import { Badge, Button, ErrorNotice, Field, Table } from "../components/ui";
import { today, useBusiness } from "./context";

type FxRateRow = {
  id: string;
  is_override: boolean;
  base_currency: string;
  quote_currency: string;
  rate_date: string;
  rate: string;
  source: string;
};

export function FullWorkspaceExportCard() {
  const b = useBusiness();
  const [includeEvidence, setIncludeEvidence] = useState(true);
  const [notice, setNotice] = useState("");

  const verifyKey = useQuery({
    queryKey: [...keys.business(b.id), "export-verify-key"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/exports/verification-key", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ),
  });

  const downloadAll = useMutation({
    mutationFn: async () => {
      const blob = await result(
        api.GET(
          "/api/v1/businesses/{business_id}/exports/full-archive/download",
          {
            params: {
              path: { business_id: b.id },
              query: { include_evidence: includeEvidence },
            },
            parseAs: "blob",
          },
        ),
      );
      const url = URL.createObjectURL(blob as Blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `balanc-full-archive-${b.id.slice(0, 8)}.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    onSuccess: () => {
      setNotice(
        "Full signed workspace archive downloaded (CSV + JSON + SHA-256 manifest + Ed25519 signature).",
      );
    },
  });

  return (
    <section
      style={{
        marginTop: "20px",
        padding: "16px",
        border: "1px solid var(--border)",
        borderRadius: "10px",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: "12px",
          flexWrap: "wrap",
        }}
      >
        <div>
          <h3
            style={{
              margin: 0,
              display: "flex",
              alignItems: "center",
              gap: "8px",
            }}
          >
            <Archive size={18} /> Export Everything (No Lock-In Archive)
          </h3>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Download your entire chart of accounts, general ledger, journals,
            contacts, invoices, bills, payments, estimates, bank rows, reports,
            audit events, and optional clean evidence in one signed ZIP archive.
          </p>
        </div>
        <Button
          type="button"
          busy={downloadAll.isPending}
          onClick={() => downloadAll.mutate()}
        >
          <Download size={15} /> Export everything (.zip)
        </Button>
      </div>
      <label className="checkbox" style={{ marginTop: "10px" }}>
        <input
          type="checkbox"
          checked={includeEvidence}
          onChange={(e) => setIncludeEvidence(e.target.checked)}
        />{" "}
        Include scanned receipt & document attachments
      </label>
      <ErrorNotice error={downloadAll.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {verifyKey.data?.sha256_fingerprint && (
        <p className="muted" style={{ fontSize: "0.8rem", marginTop: "8px" }}>
          <ShieldCheck size={14} /> Ed25519 public key fingerprint:{" "}
          <code>{verifyKey.data.sha256_fingerprint.slice(0, 24)}…</code>
        </p>
      )}
    </section>
  );
}

export function FxRatesSettingsCard() {
  const b = useBusiness();
  const [notice, setNotice] = useState("");

  const rates = useQuery({
    queryKey: [...keys.business(b.id), "fx-rates"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/fx/rates", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 40 } },
        }),
      ) as Promise<{
        base_currency: string;
        items: FxRateRow[];
        count: number;
      }>,
  });

  const refreshLive = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/fx/rates/refresh", {
          params: { path: { business_id: b.id } },
        }),
      ),
    onSuccess: () => {
      setNotice("Daily spot rates refreshed from free open.er-api.com feed.");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "fx-rates"],
      });
    },
  });

  const saveOverride = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/fx/rates", {
          params: { path: { business_id: b.id } },
          body: {
            base_currency: String(
              fd.get("base_currency") || "USD",
            ).toUpperCase(),
            quote_currency: String(
              fd.get("quote_currency") || b.currency,
            ).toUpperCase(),
            rate_date: String(fd.get("rate_date") || today(b.timezone)),
            rate: Number(fd.get("rate") || 1),
          },
        }),
      );
    },
    onSuccess: () => {
      setNotice("Manual FX override saved for this workspace.");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "fx-rates"],
      });
    },
  });

  const items = rates.data?.items ?? [];
  return (
    <section
      style={{
        marginTop: "20px",
        padding: "16px",
        border: "1px solid var(--border)",
        borderRadius: "10px",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: "12px",
          flexWrap: "wrap",
          marginBottom: "12px",
        }}
      >
        <div>
          <h3 style={{ margin: 0 }}>Multi-Currency FX Rates & Overrides</h3>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Free daily spot rates for PKR, AED, SAR, USD, GBP, EUR plus custom
            manual rate overrides.
          </p>
        </div>
        <Button
          type="button"
          variant="secondary"
          busy={refreshLive.isPending}
          onClick={() => refreshLive.mutate()}
        >
          <RefreshCw size={14} /> Refresh spot rates
        </Button>
      </div>
      <ErrorNotice
        error={rates.error || refreshLive.error || saveOverride.error}
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          saveOverride.mutate(e.currentTarget);
        }}
        className="form-grid"
        style={{ marginBottom: "14px", alignItems: "end" }}
      >
        <Field label="From currency">
          <select name="base_currency" defaultValue="USD">
            {["USD", "EUR", "GBP", "AED", "SAR", "PKR"].map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </Field>
        <Field label="To currency">
          <select name="quote_currency" defaultValue={b.currency}>
            {["PKR", "AED", "SAR", "USD", "GBP", "EUR"].map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Rate date">
          <input
            type="date"
            name="rate_date"
            defaultValue={today(b.timezone)}
            required
          />
        </Field>
        <Field label="Rate (1 From = X To)">
          <input
            name="rate"
            type="number"
            step="0.0001"
            required
            placeholder="278.50"
          />
        </Field>
        <Button type="submit" busy={saveOverride.isPending}>
          Save override
        </Button>
      </form>
      {items.length > 0 && (
        <Table
          caption="Recent exchange rates"
          rows={items.slice(0, 15)}
          rowKey={(r) => r.id}
          columns={[
            {
              label: "Pair",
              render: (r) => (
                <strong>
                  {r.base_currency} → {r.quote_currency}
                </strong>
              ),
            },
            { label: "Date", render: (r) => r.rate_date },
            {
              label: "Rate",
              align: "right",
              render: (r) => Number(r.rate).toFixed(4),
            },
            {
              label: "Source",
              render: (r) => (
                <Badge tone={r.is_override ? "warning" : "neutral"}>
                  {r.is_override ? "Manual override" : r.source}
                </Badge>
              ),
            },
          ]}
        />
      )}
    </section>
  );
}

export function RegionalDemoSeedCard() {
  const b = useBusiness();
  const [preset, setPreset] = useState<"pakistan_pkr" | "gulf_aed">(
    "pakistan_pkr",
  );
  const [allowAppend, setAllowAppend] = useState(false);
  const [notice, setNotice] = useState("");

  const seedDemo = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/demo/seed-regional", {
          params: { path: { business_id: b.id } },
          body: { preset, allow_append: allowAppend },
        }),
      ),
    onSuccess: (res) => {
      const r = res as unknown as {
        preset?: string;
        invoice_ids?: string[];
        inventory_sku?: string;
      };
      setNotice(
        `Loaded ${r.preset === "gulf_aed" ? "Gulf SME (AED)" : "Pakistan SME (PKR)"} demo dataset (${(r.invoice_ids || []).length} invoices, bill, estimate, cash-flow alerts & low-stock SKU ${r.inventory_sku || ""}).`,
      );
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  return (
    <section
      style={{
        marginTop: "20px",
        padding: "16px",
        border: "1px solid var(--border)",
        borderRadius: "10px",
      }}
    >
      <h3 style={{ margin: 0 }}>Realistic Regional Demo Dataset</h3>
      <p className="muted" style={{ margin: "4px 0 12px" }}>
        Populate an empty or sandbox workspace in one click with balanced
        opening capital, regional bank accounts, issued invoices, supplier bill,
        estimate, low-stock inventory, and Cash-Flow Early Warning thresholds.
      </p>
      <ErrorNotice error={seedDemo.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <div
        style={{
          display: "flex",
          gap: "12px",
          alignItems: "end",
          flexWrap: "wrap",
        }}
      >
        <Field label="Regional SME Preset">
          <select
            value={preset}
            onChange={(e) =>
              setPreset(e.target.value as "pakistan_pkr" | "gulf_aed")
            }
          >
            <option value="pakistan_pkr">
              Pakistan SME (Meezan Bank · FBR/SRB · Lahore Trading)
            </option>
            <option value="gulf_aed">
              Gulf / UAE SME (Emirates NBD · UAE VAT · Dubai Services)
            </option>
          </select>
        </Field>
        <label className="checkbox" style={{ marginBottom: "8px" }}>
          <input
            type="checkbox"
            checked={allowAppend}
            onChange={(e) => setAllowAppend(e.target.checked)}
          />{" "}
          Append to existing journals
        </label>
        <Button
          type="button"
          variant="secondary"
          busy={seedDemo.isPending}
          onClick={() => seedDemo.mutate()}
        >
          Load regional demo data
        </Button>
      </div>
    </section>
  );
}
