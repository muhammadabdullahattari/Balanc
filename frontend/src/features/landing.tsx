import { useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  BookOpen,
  Bot,
  FileText,
  Landmark,
  ListChecks,
  ShieldCheck,
} from "lucide-react";
import { Link } from "react-router-dom";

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
    title: "Bank activity, reconciled",
    body: "Import statements, apply your rules and match each line to its invoice, bill or payment.",
  },
  {
    icon: FileText,
    title: "Invoices and bills",
    body: "Send invoices, track supplier bills and see exactly what is still owed on each.",
  },
  {
    icon: BookOpen,
    title: "Receipts with the entry",
    body: "Upload or forward documents; the text is read and kept beside the record it supports.",
  },
  {
    icon: ListChecks,
    title: "A month-end you can finish",
    body: "A checklist of what is still open, from unreviewed bank lines to missing receipts.",
  },
  {
    icon: ShieldCheck,
    title: "Two people for every payment",
    body: "Bank details are checked by a second person, and whoever prepares a payment cannot release it.",
  },
  {
    icon: Bot,
    title: "AI that shows its working",
    body: "Explanations use only the numbers in your books, and nothing posts without your approval.",
  },
];

async function loadPlans(signal: AbortSignal): Promise<PublicPlan[]> {
  const reply = await fetch("/api/v1/public/plans", {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!reply.ok) throw new Error("Plans are unavailable right now.");
  return ((await reply.json()) as { plans: PublicPlan[] }).plans;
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
        <Link to="/" className="landing-brand" aria-label="LedgerPilot home">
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
          <p className="eyebrow">Bookkeeping for small businesses</p>
          <h1 id="landing-title">Books you can trust, closed on time.</h1>
          <p className="landing-lede">
            LedgerPilot keeps a proper double-entry ledger behind simple
            everyday screens, so your bank, invoices, bills and receipts stay
            reconciled and your accountant can sign off without a scramble.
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
          <h2 id="features-title">Everything the month needs, in one place</h2>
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
            Every business&apos;s records are kept apart at the database level,
            sign-in uses an authenticator app, and posted entries are never
            edited: corrections are new, traceable entries.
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
            Create your account, add your business, and import your first
            statement.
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
