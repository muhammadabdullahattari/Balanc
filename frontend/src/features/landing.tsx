import { useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  Bot,
  CreditCard,
  Globe,
  Landmark,
  ListChecks,
  MessageSquare,
  Receipt,
  ShieldCheck,
} from "lucide-react";
import { Link } from "react-router-dom";
import { api, result } from "../api/runtime";

interface PublicPlan {
  id: string;
  name: string;
  tagline: string;
  price_display: string;
  monthly_equivalent: string;
  badge: string;
  features: string[];
}

const FEATURES = [
  {
    icon: Landmark,
    title: "Pakistan & Gulf bank auto-parsers",
    body: "Import PDF or CSV statements from Meezan, HBL, UBL, MCB, Bank Alfalah, SadaPay, NayaPay, Emirates NBD, FAB, and Al Rajhi with automatic running-balance verification.",
  },
  {
    icon: Receipt,
    title: "Pakistan tax & Gulf VAT + ZATCA QR",
    body: "Prepare FBR / SRB / PRA / KPRA / BRA returns, WHT Sec 153 schedules, UAE FTA VAT 201, and KSA ZATCA Phase-1/2 QR codes and UBL XML directly from your ledger.",
  },
  {
    icon: MessageSquare,
    title: "2-Way WhatsApp & Urdu / Roman Urdu RTL",
    body: "Forward receipt photos into reviewable draft bills, approve payment runs with your authenticator code, answer clarifications into transaction threads, and switch the full workspace to Urdu RTL.",
  },
  {
    icon: CreditCard,
    title: "Get paid via Stripe & Pakistan Raast",
    body: "Send multi-currency Stripe links (USD, AED, GBP, EUR) or PKR Raast P2M, JazzCash, and Easypaisa links via Safepay and PayFast with automatic AR reconciliation.",
  },
  {
    icon: Bot,
    title: "AI you can check + cash-flow early warning",
    body: "Every explanation is verified against your posted ledger with source drill-downs, paired with a 13-week forecast that flags payroll buffer shortfalls weeks ahead.",
  },
  {
    icon: ListChecks,
    title: "Close in a day & no lock-in archive",
    body: "Track live close readiness from 0–100%, lock and Ed25519-sign periods in one click, and export your entire workspace (CSV, JSON, and evidence) anytime.",
  },
  {
    icon: ShieldCheck,
    title: "Payment fraud shield & dual approval",
    body: "Catch duplicate bills, unusual amount spikes, and changed supplier bank details automatically, with two-person approval on every payment run.",
  },
  {
    icon: Globe,
    title: "Multi-currency FX, inventory & firm workspace",
    body: "Invoice in any currency with automatic realized/unrealized FX revaluation, track trader stock reorder points, and manage 500+ client books in one firm triage queue.",
  },
];

async function loadPlans(signal: AbortSignal): Promise<PublicPlan[]> {
  const reply = (await result(
    api.GET("/api/v1/public/plans", { signal }),
  )) as unknown as { plans: PublicPlan[] };
  return reply.plans;
}

export function Landing() {
  const plans = useQuery({
    queryKey: ["public-plans"],
    queryFn: ({ signal }) => loadPlans(signal),
    staleTime: 60 * 60 * 1000,
    retry: 1,
  });
  return (
    <div className="landing">
      <header className="landing-bar">
        <Link to="/" className="landing-brand">
          <span className="landing-mark" aria-hidden="true">
            L
          </span>
          LedgerPilot
        </Link>
        <nav aria-label="Website">
          <a href="#features">Features</a>
          <a href="#pricing">Pricing</a>
          <Link to="/sign-in" className="button secondary">
            Sign in
          </Link>
        </nav>
      </header>
      <main>
        <section className="landing-hero" aria-labelledby="landing-title">
          <p className="eyebrow">
            Built for Pakistan, UAE, KSA &amp; Global SMEs · PKR · AED · SAR ·
            USD · GBP · EUR
          </p>
          <h1 id="landing-title">Books you can trust, closed on time.</h1>
          <p className="landing-lede">
            LedgerPilot combines a strict double-entry general ledger with local
            bank PDF/CSV parsers, FBR &amp; Gulf VAT compliance, 2-way WhatsApp
            bookkeeping, Urdu RTL support, and AI verified against your exact
            books.
          </p>
          <div className="landing-actions">
            <Link to="/sign-up" className="button primary">
              Start your books <ArrowRight size={16} aria-hidden="true" />
            </Link>
            <a href="#pricing" className="button secondary">
              See pricing
            </a>
          </div>
        </section>

        <section
          id="features"
          className="landing-section"
          aria-labelledby="features-title"
        >
          <h2 id="features-title">Everything your finance office needs</h2>
          <ul className="landing-features">
            {FEATURES.map((feature) => (
              <li key={feature.title}>
                <feature.icon size={22} aria-hidden="true" />
                <h3>{feature.title}</h3>
                <p>{feature.body}</p>
              </li>
            ))}
          </ul>
        </section>

        <section
          className="landing-section landing-trust"
          aria-labelledby="trust-title"
        >
          <h2 id="trust-title">Built for control, not just convenience</h2>
          <p>
            Every business&apos;s records are isolated with PostgreSQL row-level
            security, sign-in and WhatsApp approvals use an authenticator app,
            posted journals are immutable, and full workspace archives are
            cryptographically signed with Ed25519.
          </p>
        </section>

        <section
          id="pricing"
          className="landing-section"
          aria-labelledby="pricing-title"
        >
          <h2 id="pricing-title">Simple yearly pricing</h2>
          {plans.isPending && <p className="muted">Loading plans…</p>}
          {plans.isError && (
            <p role="alert">
              Plans could not be loaded. Create an account to see current
              pricing.
            </p>
          )}
          {plans.data && (
            <ul className="landing-plans">
              {plans.data.map((plan) => (
                <li
                  key={plan.id}
                  className={plan.id === "growth" ? "is-featured" : undefined}
                >
                  {plan.badge && <span className="badge">{plan.badge}</span>}
                  <h3>{plan.name}</h3>
                  <p className="landing-price">
                    {plan.price_display}
                    <span> per year</span>
                  </p>
                  <p className="muted">{plan.monthly_equivalent}</p>
                  <p>{plan.tagline}</p>
                  <ul>
                    {plan.features.map((feature) => (
                      <li key={feature}>{feature}</li>
                    ))}
                  </ul>
                  <Link
                    to="/sign-up"
                    className={`button ${plan.id === "growth" ? "primary" : "secondary"}`}
                  >
                    Choose {plan.name}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="landing-section landing-final">
          <h2>Ready when you are</h2>
          <p>
            Create your account, load a realistic PKR or AED demo workspace, or
            import your first bank statement in seconds.
          </p>
          <Link to="/sign-up" className="button primary">
            Start your books <ArrowRight size={16} aria-hidden="true" />
          </Link>
        </section>
      </main>
      <footer className="landing-footer">
        <span>LedgerPilot</span>
        <Link to="/sign-in">Sign in</Link>
      </footer>
    </div>
  );
}
