import { useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  BellRing,
  Bot,
  Camera,
  CheckCheck,
  CreditCard,
  FileText,
  Globe,
  Landmark,
  Languages,
  ListChecks,
  Lock,
  MessageCircle,
  Plug,
  Receipt,
  ScanLine,
  ShieldCheck,
  Sparkles,
  Users,
  Zap,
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

/** Everyday work people can do from WhatsApp, without opening the app. */
const WHATSAPP_ACTIONS = [
  {
    icon: MessageCircle,
    title: "Ask your books anything",
    body: "Profit this month, cash and runway, who owes you, which bills are overdue. Every number in the reply is checked against your posted ledger.",
    example: "What was net profit in November?",
  },
  {
    icon: Camera,
    title: "Forward a receipt, get a draft bill",
    body: "Send a photo or PDF. LedgerPilot reads the supplier, date, tax and total and creates a draft for you to review. Nothing posts on its own.",
    example: "[photo] Lahore Supplies receipt",
  },
  {
    icon: Lock,
    title: "Approve payment runs with your code",
    body: "Reply with your authenticator code to approve a supplier payment run. Dual approval and verified bank details still apply.",
    example: "APPROVE 482913",
  },
  {
    icon: FileText,
    title: "Draft invoices, bills and journals",
    body: "Describe it in plain words. You get a preview first and confirm with YES, or cancel with NO.",
    example: "Draft invoice for Hassan Traders, 25,000 consulting",
  },
  {
    icon: BellRing,
    title: "Send reports and reminders",
    body: "Have a P&L or balance sheet PDF sent to WhatsApp or email, or remind a customer about an overdue invoice.",
    example: "Send me the balance sheet as PDF",
  },
  {
    icon: Languages,
    title: "English, Urdu and Roman Urdu",
    body: "Ask in the language you think in. Replies, weekly cash digests and early warnings come back the same way.",
    example: "Is mahine kitna kharcha hua?",
  },
];

const FEATURES = [
  {
    icon: Landmark,
    title: "Local bank statement parsers",
    body: "Import PDF or CSV statements from Meezan, HBL, UBL, MCB, Bank Alfalah, SadaPay, NayaPay, Emirates NBD, FAB and Al Rajhi, with running-balance checks.",
  },
  {
    icon: Receipt,
    title: "Pakistan tax, Gulf VAT and ZATCA",
    body: "Prepare FBR, SRB, PRA, KPRA and BRA returns, WHT 153 schedules, UAE VAT 201 and KSA ZATCA QR codes and UBL XML from your ledger.",
  },
  {
    icon: Bot,
    title: "AI assistant that shows its work",
    body: "Preview entries before posting, match bank transactions, chase missing documents and record bills by voice. Nothing posts until you approve.",
  },
  {
    icon: ShieldCheck,
    title: "Financial audit on demand",
    body: "Monthly, yearly or emergency audits check balances, period continuity, reconciliations and tie-outs, explained in plain language.",
  },
  {
    icon: CheckCheck,
    title: "Swipe-style quick review",
    body: "Approve suggested categories one transaction at a time, with the double-entry preview beside each one.",
  },
  {
    icon: ScanLine,
    title: "Snap receipts, even offline",
    body: "Install the web app on your phone, photograph receipts on the go, and they upload when you are back online. Duplicates are caught across channels.",
  },
  {
    icon: CreditCard,
    title: "Get paid via Stripe and Raast",
    body: "Send Stripe links in USD, AED, GBP or EUR, or PKR Raast, JazzCash and Easypaisa links, reconciled to the invoice automatically.",
  },
  {
    icon: Zap,
    title: "Autonomous finance office",
    body: "Scheduled close routines, approval caps, email receipt chasing and fraud alerts keep running in the background.",
  },
  {
    icon: ListChecks,
    title: "Close in a day",
    body: "Track close readiness from 0 to 100%, lock and sign periods, and export the whole workspace as CSV, JSON and evidence at any time.",
  },
  {
    icon: ShieldCheck,
    title: "Payment fraud shield",
    body: "Duplicate bills, unusual amounts, first payments to new suppliers and changed bank details are flagged before any payment run.",
  },
  {
    icon: Plug,
    title: "Connectors and open API",
    body: "Import QuickBooks or Xero books, sync Shopify and Square sales, forward bills by email, and build on API tokens and webhooks.",
  },
  {
    icon: Users,
    title: "Firm workspace",
    body: "Accountants triage hundreds of client books from one queue, with multi-currency FX revaluation and trader inventory built in.",
  },
];

const STEPS = [
  {
    title: "Create your books",
    body: "Sign up, choose PKR, AED, SAR or another currency, or load a realistic demo workspace.",
  },
  {
    title: "Link your WhatsApp number",
    body: "In Settings, bind your number and pick English, Urdu or Roman Urdu for replies and the weekly digest.",
  },
  {
    title: "Run the office from your phone",
    body: "Ask questions, forward receipts and approve payments in chat. Review and post from the web app whenever you like.",
  },
];

const FAQ = [
  {
    q: "Can WhatsApp post entries to my books on its own?",
    a: "No. WhatsApp creates drafts and previews. A person with the right role reviews and posts them, and payments need an authenticator code plus a second approver.",
  },
  {
    q: "How do I know the AI's numbers are right?",
    a: "Replies are built from deterministic ledger queries. Any number not found in your books is rejected before the message is sent.",
  },
  {
    q: "Is my data separated from other businesses?",
    a: "Yes. Each business is isolated with PostgreSQL row-level security, posted journals are immutable, and archives are signed with Ed25519.",
  },
  {
    q: "Can I leave and take my data?",
    a: "Yes. Export the whole workspace, including evidence files, as CSV and JSON at any time.",
  },
];

/** A short conversation that shows what WhatsApp bookkeeping feels like. */
const CHAT: { from: "you" | "lp"; text: string; meta?: string }[] = [
  { from: "you", text: "What's our cash position?" },
  {
    from: "lp",
    text: "Cash today: PKR 1,284,500 across 3 accounts. At the current burn you have about 19 weeks of runway.",
    meta: "Checked against your ledger",
  },
  { from: "you", text: "📎 lahore-supplies-receipt.jpg" },
  {
    from: "lp",
    text: "Draft bill ready: Lahore Supplies, PKR 14,500, due 15 Dec. Review it in LedgerPilot before posting.",
  },
  { from: "you", text: "APPROVE 482913" },
  {
    from: "lp",
    text: "Payment run approved (1 of 2). Waiting for the second approver.",
    meta: "Authenticator verified",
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
          <a href="#whatsapp">WhatsApp</a>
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
            For SMEs in Pakistan, the UAE, KSA and beyond · PKR · AED · SAR ·
            USD · GBP · EUR
          </p>
          <h1 id="landing-title">Books you can trust, closed on time.</h1>
          <p className="landing-lede">
            A strict double-entry ledger with local bank parsers, FBR and Gulf
            VAT, an AI assistant that checks its own numbers, and full
            bookkeeping from WhatsApp in English, Urdu or Roman Urdu.
          </p>
          <div className="landing-actions">
            <Link to="/sign-up" className="button primary">
              Start your books <ArrowRight size={16} aria-hidden="true" />
            </Link>
            <a href="#whatsapp" className="button secondary">
              <MessageCircle size={16} aria-hidden="true" /> See WhatsApp
              bookkeeping
            </a>
          </div>
          <ul className="landing-proof" aria-label="Highlights">
            <li>
              <strong>10</strong> local banks parsed
            </li>
            <li>
              <strong>3</strong> languages, including Urdu RTL
            </li>
            <li>
              <strong>0</strong> entries posted without your approval
            </li>
          </ul>
        </section>

        <section
          id="whatsapp"
          className="landing-section landing-whatsapp"
          aria-labelledby="whatsapp-title"
        >
          <div className="landing-whatsapp-copy">
            <p className="eyebrow">New · Two-way WhatsApp</p>
            <h2 id="whatsapp-title">Run your books from WhatsApp</h2>
            <p className="landing-section-lede">
              Link your number once. Then ask questions, forward receipts, draft
              invoices and approve payments from the chat you already use every
              day. Every action is previewed first and checked against your
              role.
            </p>
            <ul className="landing-wa-actions">
              {WHATSAPP_ACTIONS.map((action) => (
                <li key={action.title}>
                  <span className="landing-wa-icon" aria-hidden="true">
                    <action.icon size={18} />
                  </span>
                  <div>
                    <h3>{action.title}</h3>
                    <p>{action.body}</p>
                    <code>{action.example}</code>
                  </div>
                </li>
              ))}
            </ul>
          </div>
          <figure className="landing-phone" aria-label="Example WhatsApp chat">
            <div className="landing-phone-head">
              <span className="landing-mark" aria-hidden="true">
                L
              </span>
              <div>
                <strong>LedgerPilot</strong>
                <small>Business account · online</small>
              </div>
            </div>
            <ol className="landing-chat">
              {CHAT.map((m, i) => (
                <li key={i} className={`is-${m.from}`}>
                  <span>{m.text}</span>
                  {m.meta && <small>✓ {m.meta}</small>}
                </li>
              ))}
            </ol>
            <figcaption className="sr-only">
              A person asks for cash, forwards a receipt and approves a payment
              run; LedgerPilot replies with verified figures and drafts.
            </figcaption>
          </figure>
        </section>

        <section
          className="landing-section landing-steps"
          aria-labelledby="steps-title"
        >
          <h2 id="steps-title">Up and running in three steps</h2>
          <ol>
            {STEPS.map((step, i) => (
              <li key={step.title}>
                <span className="landing-step-number" aria-hidden="true">
                  {i + 1}
                </span>
                <h3>{step.title}</h3>
                <p>{step.body}</p>
              </li>
            ))}
          </ol>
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
          <div className="landing-trust-grid">
            <p>
              <Lock size={18} aria-hidden="true" /> Every business is isolated
              with PostgreSQL row-level security.
            </p>
            <p>
              <ShieldCheck size={18} aria-hidden="true" /> Sign-in and WhatsApp
              approvals use an authenticator app.
            </p>
            <p>
              <Sparkles size={18} aria-hidden="true" /> AI replies are rejected
              if they contain a number your books do not.
            </p>
            <p>
              <Globe size={18} aria-hidden="true" /> Posted journals are
              immutable and archives are signed with Ed25519.
            </p>
          </div>
        </section>

        <section
          id="pricing"
          className="landing-section"
          aria-labelledby="pricing-title"
        >
          <h2 id="pricing-title">Simple yearly pricing</h2>
          {plans.isPending && (
            <ul className="landing-plans" aria-hidden="true">
              {[0, 1, 2].map((i) => (
                <li key={i} className="landing-plan-skeleton" />
              ))}
            </ul>
          )}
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

        <section
          className="landing-section landing-faq"
          aria-labelledby="faq-title"
        >
          <h2 id="faq-title">Questions owners ask</h2>
          <div>
            {FAQ.map((item) => (
              <details key={item.q}>
                <summary>{item.q}</summary>
                <p>{item.a}</p>
              </details>
            ))}
          </div>
        </section>

        <section className="landing-section landing-final">
          <h2>Ready when you are</h2>
          <p>
            Create your account, load a PKR or AED demo workspace, or import
            your first bank statement in seconds. Link WhatsApp whenever you are
            ready.
          </p>
          <Link to="/sign-up" className="button primary">
            Start your books <ArrowRight size={16} aria-hidden="true" />
          </Link>
        </section>
      </main>
      <footer className="landing-footer">
        <span>LedgerPilot · Your finance office</span>
        <nav aria-label="Footer">
          <a href="#whatsapp">WhatsApp</a>
          <a href="#features">Features</a>
          <a href="#pricing">Pricing</a>
          <Link to="/sign-in">Sign in</Link>
        </nav>
      </footer>
    </div>
  );
}
