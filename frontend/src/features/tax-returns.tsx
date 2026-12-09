import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Calendar,
  Download,
  FileSpreadsheet,
  QrCode,
  Sparkles,
} from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  PageHeading,
  SectionTabs,
  Table,
  money,
  plural,
} from "../components/ui";
import { today, useBusiness } from "./context";

type TaxRegime = "pakistan" | "uae" | "ksa";

type TaxBox = {
  box: string;
  jurisdiction: string;
  label: string;
  direction: string;
  taxable_base: string;
  tax_amount: string;
  document_count: number;
  drilldown_path: string;
};

type TaxReturnData = {
  regime: TaxRegime;
  business_name: string;
  seller_tax_number: string;
  currency: string;
  period_start: string;
  period_end: string;
  totals: {
    output_tax: string;
    input_tax: string;
    withholding_tax: string;
    net_payable: string;
  };
  boxes: TaxBox[];
};

type CalendarEntry = {
  id: string;
  jurisdiction: string;
  period_label: string;
  period_start: string;
  period_end: string;
  due_date: string;
  status: "upcoming" | "prepared" | "filed" | "remitted";
  notes: string;
};

export function TaxReturns() {
  const b = useBusiness();
  const [tab, setTab] = useState("returns");
  const [regime, setRegime] = useState<TaxRegime>("pakistan");
  const nowDate = today(b.timezone);
  const [start, setStart] = useState(`${nowDate.slice(0, 7)}-01`);
  const [end, setEnd] = useState(nowDate);
  const [sellerTaxId, setSellerTaxId] = useState("");
  const [selectedDocId, setSelectedDocId] = useState("");
  const [notice, setNotice] = useState("");

  const ret = useQuery({
    queryKey: [...keys.business(b.id), "tax-returns", regime, start, end],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/tax/returns", {
          signal,
          params: {
            path: { business_id: b.id },
            query: { regime, start, end },
          },
        }),
      ) as Promise<TaxReturnData>,
  });

  const calendar = useQuery({
    queryKey: [...keys.business(b.id), "tax-calendar"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/tax/calendar", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: CalendarEntry[]; count: number }>,
  });

  const invoices = useQuery({
    queryKey: [...keys.business(b.id), "tax-zatca-invoices"],
    enabled: tab === "zatca",
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/trade-documents", {
          signal,
          params: {
            path: { business_id: b.id },
            query: { as_of: nowDate, kind: "invoice", limit: 50 },
          },
        }),
      ),
  });

  const zatca = useQuery({
    queryKey: [...keys.business(b.id), "zatca-bundle", selectedDocId],
    enabled: tab === "zatca" && !!selectedDocId,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/tax/zatca/{document_id}", {
          signal,
          params: {
            path: { business_id: b.id, document_id: selectedDocId },
          },
        }),
      ) as Promise<{
        invoice_number: string;
        seller_name: string;
        seller_vat_number: string;
        grand_total: string;
        vat_total: string;
        currency: string;
        invoice_hash_sha256_b64: string;
        phase1_qr_base64: string;
        phase2_qr_base64: string;
        ubl_xml: string;
      }>,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
  };

  const seedPreset = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/tax/presets", {
          params: { path: { business_id: b.id } },
          body: {
            regime,
            seller_tax_number: sellerTaxId.trim() || null,
            fiscal_year: Number(nowDate.slice(0, 4)),
          },
        }),
      ),
    onSuccess: () => {
      setNotice(
        `Seeded statutory tax codes and filing calendar for ${regime.toUpperCase()}.`,
      );
      refresh();
    },
  });

  const updateCal = useMutation({
    mutationFn: ({
      id,
      status,
    }: {
      id: string;
      status: CalendarEntry["status"];
    }) =>
      result(
        api.PATCH("/api/v1/businesses/{business_id}/tax/calendar/{entry_id}", {
          params: { path: { business_id: b.id, entry_id: id } },
          body: { status },
        }),
      ),
    onSuccess: refresh,
  });

  const exportPack = useMutation({
    mutationFn: async (fmt: "csv" | "html") => {
      const blob = await result(
        api.GET("/api/v1/businesses/{business_id}/tax/returns/export", {
          params: {
            path: { business_id: b.id },
            query: { regime, start, end, format: fmt },
          },
          parseAs: "blob",
        }),
      );
      const url = URL.createObjectURL(blob as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `tax-return-${regime}-${start}-to-${end}.${fmt}`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });

  return (
    <>
      <PageHeading
        eyebrow="REGIONAL TAX & VAT"
        title="Regional tax & VAT returns"
        description="Pakistan (FBR / SRB / PRA / KPRA / BRA / WHT Sec 153), UAE FTA VAT 201, and KSA ZATCA returns with Phase-1/2 QR & UBL XML."
      />
      <div data-help-id="tax-panel">
        <SectionTabs
          id="tax-tabs"
          label="Tax views"
          value={tab}
          onChange={setTab}
          items={[
            ["returns", "Statutory returns"],
            ["calendar", "Filing calendar"],
            ["zatca", "KSA ZATCA e-Invoice QR"],
          ]}
        />
      </div>
      <ErrorNotice
        error={
          ret.error ||
          calendar.error ||
          invoices.error ||
          zatca.error ||
          seedPreset.error ||
          updateCal.error ||
          exportPack.error
        }
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}

      <div
        id="tax-tabs-panel"
        role="tabpanel"
        aria-labelledby={`tax-tabs-${tab}`}
        className="tab-panel"
      >
      {tab === "returns" && (
        <>
          <section className="panel">
            <div className="form-grid" style={{ alignItems: "end" }}>
              <Field label="Tax jurisdiction">
                <select
                  value={regime}
                  onChange={(e) => setRegime(e.target.value as TaxRegime)}
                >
                  <option value="pakistan">
                    Pakistan (FBR / SRB / PRA / KPRA / BRA / WHT 153)
                  </option>
                  <option value="uae">
                    UAE Federal Tax Authority (VAT 201)
                  </option>
                  <option value="ksa">Saudi Arabia ZATCA (VAT 15%)</option>
                </select>
              </Field>
              <Field label="Period start">
                <input
                  type="date"
                  value={start}
                  onChange={(e) => setStart(e.target.value)}
                />
              </Field>
              <Field label="Period end">
                <input
                  type="date"
                  value={end}
                  onChange={(e) => setEnd(e.target.value)}
                />
              </Field>
              <Field label="NTN / STRN / TRN / VAT ID (optional)">
                <input
                  value={sellerTaxId}
                  onChange={(e) => setSellerTaxId(e.target.value)}
                  placeholder="e.g. 310122393500003"
                />
              </Field>
            </div>
            <div
              style={{
                display: "flex",
                gap: "8px",
                marginTop: "12px",
                flexWrap: "wrap",
              }}
            >
              <Button
                type="button"
                busy={seedPreset.isPending}
                onClick={() => seedPreset.mutate()}
              >
                <Sparkles size={15} /> Seed {regime.toUpperCase()} tax codes &
                calendar
              </Button>
              <Button
                type="button"
                variant="secondary"
                busy={exportPack.isPending}
                onClick={() => exportPack.mutate("csv")}
              >
                <FileSpreadsheet size={15} /> Export CSV return
              </Button>
              <Button
                type="button"
                variant="ghost"
                busy={exportPack.isPending}
                onClick={() => exportPack.mutate("html")}
              >
                <Download size={15} /> Printable HTML pack
              </Button>
            </div>
          </section>

          {ret.isPending ? (
            <Loading />
          ) : ret.data ? (
            <section className="panel">
              <div className="kpi-grid" style={{ marginBottom: "16px" }}>
                <div className="kpi-card">
                  <small>Output tax</small>
                  <strong>
                    {money(ret.data.totals.output_tax, ret.data.currency)}
                  </strong>
                </div>
                <div className="kpi-card">
                  <small>Input tax credit</small>
                  <strong>
                    {money(ret.data.totals.input_tax, ret.data.currency)}
                  </strong>
                </div>
                <div className="kpi-card">
                  <small>Withholding tax (WHT)</small>
                  <strong>
                    {money(ret.data.totals.withholding_tax, ret.data.currency)}
                  </strong>
                </div>
                <div className="kpi-card">
                  <small>Net tax payable</small>
                  <strong>
                    {money(ret.data.totals.net_payable, ret.data.currency)}
                  </strong>
                </div>
              </div>
              <Table
                caption="Statutory return boxes"
                rows={ret.data.boxes}
                rowKey={(x) => x.box}
                columns={[
                  { label: "Box", render: (x) => <code>{x.box}</code> },
                  {
                    label: "Authority",
                    render: (x) => <Badge>{x.jurisdiction}</Badge>,
                  },
                  { label: "Description", render: (x) => x.label },
                  {
                    label: "Taxable base",
                    align: "right",
                    render: (x) => money(x.taxable_base, ret.data!.currency),
                  },
                  {
                    label: "Tax amount",
                    align: "right",
                    render: (x) => (
                      <strong>{money(x.tax_amount, ret.data!.currency)}</strong>
                    ),
                  },
                  {
                    label: "Drill-down",
                    render: (x) => (
                      <Link to={x.drilldown_path} className="button ghost">
                        {plural(x.document_count, "document")}
                      </Link>
                    ),
                  },
                ]}
              />
            </section>
          ) : null}
        </>
      )}

      {tab === "calendar" && (
        <section className="panel">
          <h2>
            <Calendar size={18} /> Statutory filing calendar
          </h2>
          <p className="muted">
            Automatic email reminders fire 7 days and 2 days before each due
            date.
          </p>
          {calendar.isPending ? (
            <Loading />
          ) : (calendar.data?.items.length ?? 0) === 0 ? (
            <Empty title="No filing periods scheduled yet">
              Use the Statutory returns tab to load Pakistan, UAE, or KSA
              presets.
            </Empty>
          ) : (
            <Table
              caption="Tax filing deadlines"
              rows={calendar.data!.items}
              rowKey={(c) => c.id}
              columns={[
                {
                  label: "Authority",
                  render: (c) => <Badge>{c.jurisdiction}</Badge>,
                },
                {
                  label: "Period",
                  render: (c) => <strong>{c.period_label}</strong>,
                },
                {
                  label: "Range",
                  render: (c) => `${c.period_start} → ${c.period_end}`,
                },
                { label: "Due date", render: (c) => c.due_date },
                {
                  label: "Status",
                  render: (c) => (
                    <select
                      aria-label={`Status for ${c.period_label}`}
                      value={c.status}
                      onChange={(e) =>
                        updateCal.mutate({
                          id: c.id,
                          status: e.target.value as CalendarEntry["status"],
                        })
                      }
                    >
                      <option value="upcoming">Upcoming</option>
                      <option value="prepared">Prepared</option>
                      <option value="filed">Filed</option>
                      <option value="remitted">Remitted</option>
                    </select>
                  ),
                },
              ]}
            />
          )}
        </section>
      )}

      {tab === "zatca" && (
        <section className="panel">
          <h2>
            <QrCode size={18} /> KSA ZATCA Phase-1 & Phase-2 e-Invoice QR & UBL
            XML
          </h2>
          <Field label="Select a posted sales invoice">
            <select
              value={selectedDocId}
              onChange={(e) => setSelectedDocId(e.target.value)}
            >
              <option value="">Choose invoice…</option>
              {(invoices.data?.items ?? []).map((inv) => (
                <option key={inv.id} value={inv.id}>
                  {inv.number} · {inv.accounting_date} ·{" "}
                  {money(inv.total, b.currency)}
                </option>
              ))}
            </select>
          </Field>
          {zatca.isPending && selectedDocId && <Loading />}
          {zatca.data && (
            <div
              style={{
                display: "flex",
                gap: "20px",
                flexWrap: "wrap",
                marginTop: "16px",
                alignItems: "flex-start",
              }}
            >
              <div style={{ textAlign: "center" }}>
                <QRCodeSVG value={zatca.data.phase1_qr_base64} size={160} />
                <p
                  className="muted"
                  style={{ marginTop: "6px", fontSize: "0.8rem" }}
                >
                  Phase-1 TLV QR (Tags 1–5)
                </p>
              </div>
              <div style={{ flex: 1, minWidth: "260px" }}>
                <dl className="review-summary">
                  <dt>Invoice</dt>
                  <dd>{zatca.data.invoice_number}</dd>
                  <dt>Seller VAT</dt>
                  <dd>{zatca.data.seller_vat_number}</dd>
                  <dt>Total (incl. VAT)</dt>
                  <dd>{money(zatca.data.grand_total, zatca.data.currency)}</dd>
                  <dt>SHA-256 XML Hash</dt>
                  <dd style={{ wordBreak: "break-all" }}>
                    <code>{zatca.data.invoice_hash_sha256_b64}</code>
                  </dd>
                </dl>
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => {
                    const blob = new Blob([zatca.data!.ubl_xml], {
                      type: "application/xml",
                    });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = `zatca-${zatca.data!.invoice_number}.xml`;
                    a.click();
                    setTimeout(() => URL.revokeObjectURL(url), 1000);
                  }}
                >
                  <Download size={14} /> Download UBL 2.1 XML
                </Button>
              </div>
            </div>
          )}
        </section>
      )}
      </div>
    </>
  );
}
