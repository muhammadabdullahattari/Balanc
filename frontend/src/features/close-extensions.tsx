import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  CheckCircle2,
  Lock,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  Modal,
  Table,
  money,
  plural,
} from "../components/ui";
import { today, useBusiness } from "./context";

type ReadinessCheck = {
  id: string;
  label: string;
  passed: boolean;
  count: number;
  weight: number;
  earned: number;
  fix_path: string;
  fix_label: string;
};

type LiveReadinessResponse = {
  period_id: string | null;
  period_start: string;
  period_end: string;
  period_locked: boolean;
  score: number;
  ready_to_close: boolean;
  trial_balance_variance: string;
  open_fx_documents: number;
  checks: ReadinessCheck[];
};

type ExecuteCloseResult = {
  package_id: string;
  period_locked: boolean;
  readiness_score: number;
  posted_amortizations: number;
  posted_accruals: number;
  manifest_sha256: string;
  signed: boolean;
};

type FxRevalItem = {
  document_id: string;
  kind: string;
  number: string;
  party_name: string;
  document_currency: string;
  open_foreign_amount: string;
  booking_rate: string;
  closing_rate: string;
  carrying_base_amount: string;
  revalued_base_amount: string;
  unrealized_gain_loss: string;
};

export function LiveCloseReadinessCard({ periodId }: { periodId: string }) {
  const b = useBusiness();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [execResult, setExecResult] = useState<ExecuteCloseResult | null>(null);

  const live = useQuery({
    queryKey: [...keys.business(b.id), "close-live-readiness", periodId],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/close/live-readiness", {
          signal,
          params: {
            path: { business_id: b.id },
            query: periodId ? { period_id: periodId } : undefined,
          },
        }),
      ) as Promise<LiveReadinessResponse>,
  });

  const execute = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      const targetPeriod = periodId || live.data?.period_id || "";
      return result(
        api.POST("/api/v1/businesses/{business_id}/close/finalize-period", {
          params: { path: { business_id: b.id } },
          body: {
            period_id: targetPeriod,
            post_due_amortization: fd.get("post_due_amortization") === "on",
            post_approved_accruals: fd.get("post_approved_accruals") === "on",
            lock_period: fd.get("lock_period") === "on",
            notes: String(fd.get("notes") || ""),
          },
        }),
      ) as Promise<ExecuteCloseResult>;
    },
    onSuccess: (res) => {
      setExecResult(res);
      setDrawerOpen(false);
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  if (!live.data || typeof live.data.score !== "number") return null;
  const score = live.data.score;
  const checks = live.data.checks ?? [];
  const radius = 34;
  const circ = 2 * Math.PI * radius;
  const dashOffset = circ - (score / 100) * circ;
  const ringColor =
    score >= 85
      ? "var(--good, #16a34a)"
      : score >= 50
        ? "var(--warning, #d97706)"
        : "var(--danger, #dc2626)";

  return (
    <section className="panel">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "16px",
          flexWrap: "wrap",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "16px" }}>
          <svg
            width="84"
            height="84"
            viewBox="0 0 84 84"
            aria-label={`Close readiness score ${score}%`}
          >
            <circle
              cx="42"
              cy="42"
              r={radius}
              fill="none"
              stroke="var(--border)"
              strokeWidth="7"
            />
            <circle
              cx="42"
              cy="42"
              r={radius}
              fill="none"
              stroke={ringColor}
              strokeWidth="7"
              strokeDasharray={circ}
              strokeDashoffset={dashOffset}
              strokeLinecap="round"
              transform="rotate(-90 42 42)"
            />
            <text
              x="42"
              y="47"
              textAnchor="middle"
              fontSize="17"
              fontWeight="700"
              fill="currentColor"
            >
              {score}%
            </text>
          </svg>
          <div>
            <h2 style={{ margin: 0 }}>Close in a Day — Live Readiness</h2>
            <p className="muted" style={{ margin: "4px 0 0" }}>
              Period {live.data.period_start} to {live.data.period_end} · Trial
              balance variance: {live.data.trial_balance_variance}
              {live.data.open_fx_documents > 0 &&
                ` · ${plural(live.data.open_fx_documents, "open foreign-currency document")}`}
            </p>
          </div>
        </div>
        <Button
          type="button"
          disabled={!periodId && !live.data.period_id}
          onClick={() => setDrawerOpen(true)}
        >
          <Lock size={15} /> Close, lock & sign period
        </Button>
      </div>

      <ErrorNotice error={live.error} />
      {execResult && (
        <div className="info-callout" style={{ marginTop: "12px" }}>
          <p style={{ margin: 0 }}>
            <ShieldCheck size={16} /> <strong>Period closed & signed!</strong>{" "}
            Package <code>{execResult.package_id.slice(0, 8)}</code> · SHA-256{" "}
            <code>{execResult.manifest_sha256.slice(0, 16)}…</code> · Posted{" "}
            {plural(execResult.posted_amortizations, "amortization")} &{" "}
            {plural(execResult.posted_accruals, "accrual reversal")}.
          </p>
        </div>
      )}

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
          gap: "10px",
          marginTop: "14px",
        }}
      >
        {checks.map((c) => (
          <div
            key={c.id}
            style={{
              border: "1px solid var(--border)",
              borderRadius: "8px",
              padding: "10px 12px",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: "8px",
            }}
          >
            <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
              {c.passed ? (
                <CheckCircle2 size={16} color="var(--good, #16a34a)" />
              ) : (
                <XCircle size={16} color="var(--warning, #d97706)" />
              )}
              <div>
                <div style={{ fontWeight: 600, fontSize: "0.9rem" }}>
                  {c.label}
                </div>
                <small className="muted">
                  {c.passed
                    ? `+${c.weight} pts`
                    : `${plural(c.count, "item")} pending`}
                </small>
              </div>
            </div>
            {!c.passed && (
              <Link to={c.fix_path} className="button ghost">
                {c.fix_label}
              </Link>
            )}
          </div>
        ))}
      </div>

      <Modal
        open={drawerOpen}
        title="Close, lock & sign period"
        description="Run final schedule postings, lock the period against edits, and generate an Ed25519-signed close package."
        onClose={() => setDrawerOpen(false)}
      >
        <ErrorNotice error={execute.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            execute.mutate(e.currentTarget);
          }}
        >
          <label className="checkbox" style={{ marginBottom: "8px" }}>
            <input
              type="checkbox"
              name="post_due_amortization"
              defaultChecked
            />{" "}
            Post due prepaid & amortization installments
          </label>
          <label className="checkbox" style={{ marginBottom: "8px" }}>
            <input
              type="checkbox"
              name="post_approved_accruals"
              defaultChecked
            />{" "}
            Post approved Day-1 accrual reversals
          </label>
          <label className="checkbox" style={{ marginBottom: "12px" }}>
            <input type="checkbox" name="lock_period" defaultChecked /> Lock
            accounting period & sign close archive
          </label>
          <Field label="Close sign-off notes">
            <textarea
              name="notes"
              rows={2}
              placeholder="Monthly close verified by controller"
            />
          </Field>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setDrawerOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" busy={execute.isPending}>
              Confirm close, lock & sign
            </Button>
          </div>
        </form>
      </Modal>
    </section>
  );
}

export function MonthEndFxRevaluationCard({
  asOfDate,
  periodId,
}: {
  asOfDate: string;
  periodId?: string;
}) {
  const b = useBusiness();
  const [dateVal, setDateVal] = useState(asOfDate || today(b.timezone));
  const [notice, setNotice] = useState("");

  const preview = useQuery({
    queryKey: [...keys.business(b.id), "fx-reval-preview", dateVal],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/fx/revaluation-preview", {
          signal,
          params: { path: { business_id: b.id }, query: { as_of: dateVal } },
        }),
      ) as Promise<{
        business_currency: string;
        as_of_date: string;
        open_foreign_documents: number;
        total_unrealized_gain_loss: string;
        items: FxRevalItem[];
      }>,
  });

  const postReval = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/fx/revalue", {
          params: { path: { business_id: b.id } },
          body: {
            as_of_date: dateVal,
            period_id: periodId || null,
            auto_reverse: true,
          },
        }),
      ),
    onSuccess: () => {
      setNotice(
        "Unrealized FX revaluation journal and next-day auto-reversal posted.",
      );
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  const items = preview.data?.items ?? [];
  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Month-end FX revaluation</h2>
          <p className="muted">
            Revalue open foreign-currency receivables & payables to closing spot
            rates with automatic next-day reversal.
          </p>
        </div>
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          <input
            type="date"
            aria-label="FX revaluation date"
            value={dateVal}
            onChange={(e) => setDateVal(e.target.value)}
          />
          <Button
            type="button"
            variant="secondary"
            disabled={items.length === 0}
            busy={postReval.isPending}
            onClick={() => postReval.mutate()}
          >
            <RefreshCw size={14} /> Post revaluation
          </Button>
        </div>
      </div>
      <ErrorNotice error={preview.error || postReval.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {preview.data && items.length > 0 ? (
        <>
          <p style={{ marginBottom: "8px" }}>
            <strong>Net unrealized FX gain / (loss): </strong>
            <Badge
              tone={
                Number(preview.data.total_unrealized_gain_loss) >= 0
                  ? "good"
                  : "danger"
              }
            >
              {money(
                preview.data.total_unrealized_gain_loss,
                preview.data.business_currency || b.currency,
              )}
            </Badge>
          </p>
          <Table
            caption="Open foreign-currency balances"
            rows={items}
            rowKey={(r) => r.document_id}
            columns={[
              { label: "Document", render: (r) => <strong>{r.number}</strong> },
              { label: "Party", render: (r) => r.party_name },
              {
                label: "Open foreign",
                align: "right",
                render: (r) =>
                  `${r.document_currency} ${r.open_foreign_amount}`,
              },
              {
                label: "Book → Close rate",
                render: (r) =>
                  `${Number(r.booking_rate).toFixed(4)} → ${Number(r.closing_rate).toFixed(4)}`,
              },
              {
                label: "Unrealized FX",
                align: "right",
                render: (r) =>
                  money(
                    r.unrealized_gain_loss,
                    preview.data?.business_currency || b.currency,
                  ),
              },
            ]}
          />
        </>
      ) : (
        <p className="muted">
          No open foreign-currency invoices or bills as of {dateVal}.
        </p>
      )}
    </section>
  );
}
