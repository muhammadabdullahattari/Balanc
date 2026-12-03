import { useParams, Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, CreditCard, ShieldCheck } from "lucide-react";
import { api, result } from "../api/runtime";
import { Badge, ErrorNotice, Loading } from "../components/ui";

interface PublicPayLinkView {
  business_name: string;
  invoice_number: string;
  provider: string;
  mode: string;
  currency: string;
  amount: string;
  status: string;
  supported_rails: string[];
  expires_at: string | null;
  paid_at: string | null;
}

export function PublicPayLink() {
  const { token = "" } = useParams();
  const linkQ = useQuery({
    queryKey: ["public-pay-link", token],
    enabled: Boolean(token),
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/public/pay-links/{public_token}", {
          signal,
          params: { path: { public_token: token } },
        }),
      )) as unknown as PublicPayLinkView,
  });

  return (
    <main
      style={{
        maxWidth: "540px",
        margin: "48px auto",
        padding: "24px",
      }}
    >
      <section className="panel">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span
            style={{
              fontWeight: 700,
              display: "flex",
              alignItems: "center",
              gap: "8px",
            }}
          >
            <CreditCard size={18} /> LedgerPilot Pay
          </span>
          {linkQ.data && (
            <Badge tone={linkQ.data.status === "paid" ? "good" : "warning"}>
              {linkQ.data.status.toUpperCase()}
            </Badge>
          )}
        </div>

        {linkQ.isLoading && <Loading />}
        <ErrorNotice error={linkQ.error} />

        {linkQ.data && (
          <div style={{ marginTop: "18px" }}>
            <p className="muted" style={{ margin: 0 }}>
              Billed by <strong>{linkQ.data.business_name}</strong>
            </p>
            <h1 style={{ margin: "6px 0 4px", fontSize: "1.9rem" }}>
              {linkQ.data.currency} {linkQ.data.amount}
            </h1>
            <p className="muted" style={{ margin: "0 0 16px" }}>
              Invoice #{linkQ.data.invoice_number} · Gateway:{" "}
              <strong>{linkQ.data.provider.toUpperCase()}</strong> (
              {linkQ.data.mode})
            </p>

            <div
              style={{
                padding: "12px",
                borderRadius: "8px",
                border: "1px solid var(--border)",
                marginBottom: "16px",
              }}
            >
              <p style={{ margin: "0 0 6px", fontWeight: 600 }}>
                Supported payment methods
              </p>
              <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                {(linkQ.data.supported_rails || []).map((rail) => (
                  <Badge key={rail}>{rail}</Badge>
                ))}
              </div>
            </div>

            {linkQ.data.status === "paid" ? (
              <p className="notice" role="status">
                <CheckCircle2 size={16} style={{ verticalAlign: "middle" }} />{" "}
                Paid in full
                {linkQ.data.paid_at
                  ? ` on ${linkQ.data.paid_at.slice(0, 10)}`
                  : ""}
                . Thank you!
              </p>
            ) : (
              <p className="muted" style={{ fontSize: "0.9rem" }}>
                {linkQ.data.mode === "sandbox"
                  ? "Sandbox preview mode: use Simulate payment inside Sales -> Payment links to test instant AR auto-reconciliation, or connect live Stripe / Safepay / PayFast keys in Railway."
                  : "Proceed through the verified gateway checkout link provided on your invoice."}
              </p>
            )}

            <p
              className="muted"
              style={{ fontSize: "0.8rem", marginTop: "16px" }}
            >
              <ShieldCheck size={14} style={{ verticalAlign: "middle" }} />{" "}
              Payments settle directly to {linkQ.data.business_name} and post
              automatically to their double-entry books.
            </p>
          </div>
        )}

        <div style={{ marginTop: "18px" }}>
          <Link to="/" className="button ghost">
            Return to LedgerPilot
          </Link>
        </div>
      </section>
    </main>
  );
}
