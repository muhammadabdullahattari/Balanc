import {
  Component,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { Badge, Button, Field, money } from "./ui";
import { safeHttpsUrl } from "../lib/safe-url";

export class ChartErrorBoundary extends Component<
  { children: ReactNode },
  { hasError: boolean }
> {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="notice" role="status">
          Visual chart summary is temporarily unavailable — exact figures are
          shown in the table below.
        </div>
      );
    }
    return this.props.children;
  }
}

export interface SeriesPoint {
  period_label: string;
  income: string;
  expense: string;
  net_profit: string;
  running_cash?: string;
}

export interface CategorySlice {
  label: string;
  amount: string;
  share_pct?: string;
}

export interface BalanceSheetSection {
  section: string;
  amount: string;
}

export interface TopEntryItem {
  entry_date?: string;
  label: string;
  kind?: string;
  amount: string;
}

export interface GrafanaStatusInfo {
  configured?: boolean;
  reachable?: boolean;
  embed_enabled?: boolean;
  dashboard_uid?: string;
  visual_source?: string;
  status_message?: string;
  embed_urls?: Record<string, string>;
}

// One palette for every chart, readable on light and dark surfaces.
// Theme tokens, so every chart follows the light or dark ledger.
const CHART_COLORS = {
  navy: "var(--chart-net)",
  emerald: "var(--chart-income)",
  copper: "var(--chart-expense)",
  slate: "var(--muted)",
  crimson: "var(--danger)",
};

function num(v: string | number | undefined): number {
  const parsed = Number(v ?? 0);
  return Number.isFinite(parsed) ? parsed : 0;
}

export function VisualKpiRow({
  items,
}: {
  items: Array<{
    label: string;
    value: string;
    sub?: string;
    deficit?: boolean;
  }>;
}) {
  return (
    <div
      className="visual-kpi-grid"
      role="region"
      aria-label="Headline figures"
    >
      {items.map((it) => (
        <div
          key={it.label}
          className={`visual-kpi-card${it.deficit ? " is-deficit" : ""}`}
        >
          <span className="visual-kpi-label">{it.label}</span>
          <strong className="visual-kpi-value">{it.value}</strong>
          {it.sub && <small className="visual-kpi-sub">{it.sub}</small>}
        </div>
      ))}
    </div>
  );
}

export function GrafanaEmbedBanner({
  grafana,
  showLiveGrafana,
  onToggleLiveGrafana,
}: {
  grafana?: GrafanaStatusInfo;
  showLiveGrafana: boolean;
  onToggleLiveGrafana: (next: boolean) => void;
}) {
  // Grafana is optional infrastructure. Without it the built-in charts are simply the
  // charts, so there is nothing for the reader to be told.
  if (!grafana || !grafana.configured) return null;
  const canEmbed = Boolean(
    grafana.embed_enabled &&
    grafana.reachable &&
    grafana.embed_urls &&
    Object.keys(grafana.embed_urls).length > 0,
  );
  return (
    <div className="grafana-status-strip" role="status">
      <div className="grafana-status-text">
        <Badge tone={grafana.reachable ? "good" : "neutral"}>
          {grafana.reachable ? "Grafana connected" : "Server-verified charts"}
        </Badge>
        <span>
          {grafana.status_message ||
            "Charts are computed directly from posted ledger figures."}
        </span>
      </div>
      {canEmbed && (
        <Button
          type="button"
          variant="secondary"
          onClick={() => onToggleLiveGrafana(!showLiveGrafana)}
        >
          {showLiveGrafana
            ? "Show built-in charts"
            : "Show live Grafana panels"}
        </Button>
      )}
    </div>
  );
}

export function GrafanaIframePanel({
  title,
  src,
  fallback,
}: {
  title: string;
  src?: string;
  fallback: React.ReactNode;
}) {
  const [failed, setFailed] = useState(false);
  const safeSrc = safeHttpsUrl(src, { allowHttpLocalhost: true });
  if (!safeSrc || failed) {
    return <>{fallback}</>;
  }
  return (
    <div className="visual-card">
      <div className="visual-card-head">
        <h3>{title}</h3>
        <Badge tone="good">Grafana panel</Badge>
      </div>
      <iframe
        title={title}
        src={safeSrc}
        className="grafana-panel-iframe"
        loading="lazy"
        sandbox="allow-scripts allow-same-origin"
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
      />
    </div>
  );
}

type Line = {
  name: string;
  color: string;
  values: number[];
  raw: string[];
  dashed?: boolean;
  area?: boolean;
};

const compact = new Intl.NumberFormat("en", {
  notation: "compact",
  maximumFractionDigits: 1,
});

/** Round tick spacing to 1, 2, 2.5 or 5 times a power of ten. */
function niceTicks(min: number, max: number, count = 4): number[] {
  const span = Math.max(1, max - min);
  const raw = span / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step =
    [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ||
    10 * power;
  const start = Math.floor(min / step) * step;
  const ticks: number[] = [];
  for (let v = start; v <= max + step * 0.001; v += step) ticks.push(v);
  if (ticks[ticks.length - 1] < max) ticks.push(ticks[ticks.length - 1] + step);
  return ticks;
}

/** Width of the element in CSS pixels, so chart text keeps its real size. */
function useWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      const next = Math.round(entry.contentRect.width);
      if (next > 0) setWidth(next);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

function TimeSeriesChart({
  title,
  labels,
  lines,
  currency,
  height = 240,
}: {
  title: string;
  labels: string[];
  lines: Line[];
  currency: string;
  height?: number;
}) {
  const [frame, width] = useWidth(540);
  const [active, setActive] = useState<number | null>(null);
  const gradientId = useId().replace(/:/g, "");
  const all = lines.flatMap((l) => l.values);
  const ticks = niceTicks(Math.min(0, ...all), Math.max(1, ...all));
  const minVal = ticks[0];
  const maxVal = ticks[ticks.length - 1];
  const span = Math.max(1, maxVal - minVal);
  const padL = 48;
  const padR = 16;
  const padT = 14;
  const padB = 30;
  const plotW = Math.max(40, width - padL - padR);
  const plotH = height - padT - padB;
  const count = labels.length;
  const xAt = (i: number) =>
    count === 1 ? padL + plotW / 2 : padL + (i / (count - 1)) * plotW;
  const yAt = (v: number) => padT + ((maxVal - v) / span) * plotH;
  const zeroY = yAt(0);
  const path = (values: number[]) =>
    values
      .map(
        (v, i) =>
          `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`,
      )
      .join(" ");
  const every = Math.max(1, Math.ceil(count / Math.max(2, plotW / 90)));
  const pick = (clientX: number, box: DOMRect) => {
    const x = clientX - box.left;
    const index =
      count === 1 ? 0 : Math.round(((x - padL) / plotW) * (count - 1));
    setActive(Math.min(count - 1, Math.max(0, index)));
  };
  const tipLeft =
    active === null ? 0 : Math.min(Math.max(xAt(active), 90), width - 90);
  return (
    <div className="ts-chart" ref={frame}>
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="visual-svg"
        role="img"
        tabIndex={0}
        aria-label={`${title} in ${currency}. Use the left and right arrow keys to read each period.`}
        onPointerMove={(e) =>
          pick(e.clientX, e.currentTarget.getBoundingClientRect())
        }
        onPointerLeave={() => setActive(null)}
        onBlur={() => setActive(null)}
        onKeyDown={(e) => {
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          e.preventDefault();
          const step = e.key === "ArrowLeft" ? -1 : 1;
          setActive((i) =>
            Math.min(
              count - 1,
              Math.max(0, (i ?? (step > 0 ? -1 : count)) + step),
            ),
          );
        }}
      >
        <defs>
          {lines.map((l, i) => (
            <linearGradient
              key={l.name}
              id={`${gradientId}-${i}`}
              x1="0"
              x2="0"
              y1="0"
              y2="1"
            >
              <stop
                offset="0%"
                style={{ stopColor: l.color }}
                stopOpacity="0.24"
              />
              <stop
                offset="100%"
                style={{ stopColor: l.color }}
                stopOpacity="0"
              />
            </linearGradient>
          ))}
        </defs>
        {ticks.map((t) => (
          <g key={t}>
            <line
              x1={padL}
              x2={width - padR}
              y1={yAt(t)}
              y2={yAt(t)}
              className="visual-grid-line"
            />
            <text
              x={padL - 8}
              y={yAt(t) + 4}
              textAnchor="end"
              className="visual-axis-text"
            >
              {compact.format(t)}
            </text>
          </g>
        ))}
        {minVal < 0 && (
          <line
            x1={padL}
            x2={width - padR}
            y1={zeroY}
            y2={zeroY}
            className="visual-zero-line"
          />
        )}
        {count > 1 &&
          lines.map((l, i) => (
            <g key={l.name}>
              {l.area && (
                <path
                  d={`${path(l.values)} L${xAt(count - 1).toFixed(1)},${zeroY.toFixed(1)} L${xAt(0).toFixed(1)},${zeroY.toFixed(1)} Z`}
                  fill={`url(#${gradientId}-${i})`}
                />
              )}
              <path
                d={path(l.values)}
                fill="none"
                style={{ stroke: l.color }}
                strokeWidth={l.dashed ? 2 : 2.5}
                strokeDasharray={l.dashed ? "5 4" : undefined}
                strokeLinejoin="round"
                strokeLinecap="round"
                className="ts-line"
              />
            </g>
          ))}
        {active !== null && (
          <line
            x1={xAt(active)}
            x2={xAt(active)}
            y1={padT}
            y2={padT + plotH}
            className="ts-guide"
          />
        )}
        {lines.map((l) =>
          l.values.map((v, i) =>
            count <= 24 || i === active ? (
              <circle
                key={`${l.name}-${i}`}
                cx={xAt(i)}
                cy={yAt(v)}
                r={i === active ? 5 : 3.2}
                style={{
                  stroke: l.color,
                  fill: i === active ? "var(--surface)" : l.color,
                }}
                strokeWidth={i === active ? 2.5 : 0}
              />
            ) : null,
          ),
        )}
        {labels.map((label, i) =>
          i % every === 0 || i === count - 1 ? (
            <text
              key={`${label}-${i}`}
              x={xAt(i)}
              y={height - 8}
              textAnchor={
                count > 1 && i === 0
                  ? "start"
                  : count > 1 && i === count - 1
                    ? "end"
                    : "middle"
              }
              className="visual-axis-text"
            >
              {label}
            </text>
          ) : null,
        )}
      </svg>
      {active !== null && (
        <div
          className="ts-tooltip"
          role="status"
          style={{ left: tipLeft, top: padT }}
        >
          <strong>{labels[active]}</strong>
          {lines.map((l) => (
            <span key={l.name}>
              <i style={{ background: l.color }} />
              {l.name}
              <b>{money(l.raw[active], currency)}</b>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export function IncomeExpenseLineChart({
  title = "Income vs. expenses over time",
  series,
  currency,
}: {
  title?: string;
  series: SeriesPoint[];
  currency: string;
}) {
  if (!series.length) {
    return (
      <div className="visual-card">
        <h3>{title}</h3>
        <p className="visual-empty">No data for this period</p>
      </div>
    );
  }
  const lines: Line[] = [
    {
      name: "Income",
      color: CHART_COLORS.emerald,
      values: series.map((s) => num(s.income)),
      raw: series.map((s) => String(s.income)),
      area: true,
    },
    {
      name: "Expenses",
      color: CHART_COLORS.copper,
      values: series.map((s) => num(s.expense)),
      raw: series.map((s) => String(s.expense)),
    },
    {
      name: "Net balance",
      color: CHART_COLORS.navy,
      values: series.map((s) => num(s.net_profit)),
      raw: series.map((s) => String(s.net_profit)),
      dashed: true,
    },
  ];
  return (
    <div className="visual-card wide">
      <div className="visual-card-head">
        <h3>{title}</h3>
        <span className="muted">{currency}</span>
      </div>
      <TimeSeriesChart
        title={title}
        labels={series.map((s) => s.period_label)}
        lines={lines}
        currency={currency}
      />
      <div className="visual-legend">
        {lines.map((l) => (
          <span key={l.name}>
            <i style={{ background: l.color }} /> {l.name}
          </span>
        ))}
      </div>
    </div>
  );
}

export function PeriodGroupedBarsChart({
  title = "Period comparison",
  series,
  currency,
}: {
  title?: string;
  series: SeriesPoint[];
  currency: string;
}) {
  if (!series.length) {
    return (
      <div className="visual-card">
        <h3>{title}</h3>
        <p className="visual-empty">No data for this period</p>
      </div>
    );
  }
  const maxVal = Math.max(
    1,
    ...series.flatMap((s) => [
      Math.abs(num(s.income)),
      Math.abs(num(s.expense)),
    ]),
  );
  return (
    <div className="visual-card">
      <div className="visual-card-head">
        <h3>{title}</h3>
        <span className="muted">{currency}</span>
      </div>
      <div className="grouped-bar-strip" role="img" aria-label={title}>
        {series.map((pt) => {
          const incPct = Math.min(
            100,
            (Math.max(0, num(pt.income)) / maxVal) * 100,
          );
          const expPct = Math.min(
            100,
            (Math.max(0, num(pt.expense)) / maxVal) * 100,
          );
          return (
            <div className="grouped-bar-col" key={pt.period_label}>
              <div className="grouped-bar-pair">
                <span
                  style={{
                    height: `${Math.max(incPct, num(pt.income) > 0 ? 4 : 0)}%`,
                    background: CHART_COLORS.emerald,
                  }}
                  title={`${pt.period_label} Income: ${money(pt.income, currency)}`}
                />
                <span
                  style={{
                    height: `${Math.max(expPct, num(pt.expense) > 0 ? 4 : 0)}%`,
                    background: CHART_COLORS.copper,
                  }}
                  title={`${pt.period_label} Expenses: ${money(pt.expense, currency)}`}
                />
              </div>
              <small>{pt.period_label}</small>
            </div>
          );
        })}
      </div>
      <div className="visual-legend">
        <span>
          <i style={{ background: CHART_COLORS.emerald }} /> Income
        </span>
        <span>
          <i style={{ background: CHART_COLORS.copper }} /> Expenses
        </span>
      </div>
    </div>
  );
}

export function HorizontalBarBreakdown({
  title,
  items,
  currency,
  isCount = false,
  barColor = CHART_COLORS.navy,
  emptyText = "No data for this period",
}: {
  title: string;
  items: Array<{
    label: string;
    value: string | number;
    sub?: string;
    tone?: "danger" | "warn" | "good";
  }>;
  currency?: string;
  isCount?: boolean;
  barColor?: string;
  emptyText?: string;
}) {
  const nonZero = items.filter((i) => Math.abs(num(i.value)) > 0 || isCount);
  if (!items.length || (!isCount && nonZero.length === 0)) {
    return (
      <div className="visual-card">
        <h3>{title}</h3>
        <p className="visual-empty">{emptyText}</p>
      </div>
    );
  }
  const maxVal = Math.max(1, ...items.map((i) => Math.abs(num(i.value))));
  return (
    <div className="visual-card">
      <div className="visual-card-head">
        <h3>{title}</h3>
        {currency && !isCount && <span className="muted">{currency}</span>}
      </div>
      <div className="hbar-list" role="img" aria-label={title}>
        {items.map((it) => {
          const val = num(it.value);
          const pct = Math.min(100, (Math.abs(val) / maxVal) * 100);
          const fill =
            it.tone === "danger" || val < 0
              ? CHART_COLORS.crimson
              : it.tone === "warn"
                ? CHART_COLORS.copper
                : it.tone === "good"
                  ? CHART_COLORS.emerald
                  : barColor;
          return (
            <div className="hbar-row" key={it.label}>
              <div className="hbar-meta">
                <span className="hbar-label">{it.label}</span>
                <strong className="hbar-value">
                  {isCount
                    ? String(Math.round(val))
                    : money(String(val.toFixed(2)), currency || "USD")}
                  {it.sub ? ` (${it.sub})` : ""}
                </strong>
              </div>
              <div className="hbar-track">
                <div
                  className="hbar-fill"
                  style={{ width: `${pct}%`, background: fill }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function CashBalanceTrendChart({
  title = "Cash flow & running balance trend",
  points,
  currency,
}: {
  title?: string;
  points: Array<{ label: string; balance: string }>;
  currency: string;
}) {
  if (!points.length) {
    return (
      <div className="visual-card">
        <h3>{title}</h3>
        <p className="visual-empty">No data for this period</p>
      </div>
    );
  }
  const values = points.map((p) => num(p.balance));
  const hasDeficit = values.some((v) => v < 0);
  return (
    <div className="visual-card wide">
      <div className="visual-card-head">
        <h3>{title}</h3>
        <Badge tone={hasDeficit ? "warning" : "good"}>
          {hasDeficit ? "Deficit detected" : "Positive trajectory"}
        </Badge>
      </div>
      <TimeSeriesChart
        title={title}
        labels={points.map((p) => p.label)}
        currency={currency}
        height={220}
        lines={[
          {
            name: "Balance",
            color: hasDeficit ? CHART_COLORS.crimson : CHART_COLORS.navy,
            values,
            raw: points.map((p) => p.balance),
            area: true,
          },
        ]}
      />
    </div>
  );
}

export function VisualExportBar({
  downloadPdfUrl,
  downloadHtmlUrl,
  onDownloadPdf,
  onDownloadHtml,
  downloadBusy,
  downloadingFormat,
  onSendEmail,
  emailBusy,
  emailNotice,
}: {
  downloadPdfUrl: string;
  downloadHtmlUrl: string;
  onDownloadPdf?: () => void;
  onDownloadHtml?: () => void;
  downloadBusy?: boolean;
  /** Which download is running, so only that button shows a spinner. */
  downloadingFormat?: "pdf" | "html" | null;
  onSendEmail?: (recipientEmail: string) => void;
  emailBusy?: boolean;
  emailNotice?: string;
}) {
  const [emailAddr, setEmailAddr] = useState("");
  return (
    <div
      className="visual-export-bar"
      role="region"
      aria-label="Export visual report"
    >
      <div className="p4-inline-actions">
        {onDownloadPdf ? (
          <Button
            type="button"
            variant="secondary"
            busy={downloadBusy && downloadingFormat !== "html"}
            disabled={downloadBusy}
            onClick={onDownloadPdf}
          >
            Download PDF with charts
          </Button>
        ) : (
          <a className="button secondary" href={downloadPdfUrl} download>
            Download PDF with charts
          </a>
        )}
        {onDownloadHtml ? (
          <Button
            type="button"
            variant="secondary"
            busy={downloadBusy && downloadingFormat !== "pdf"}
            disabled={downloadBusy}
            onClick={onDownloadHtml}
          >
            Download HTML report
          </Button>
        ) : (
          <a className="button secondary" href={downloadHtmlUrl} download>
            Download HTML report
          </a>
        )}
      </div>
      {onSendEmail && (
        <form
          className="visual-email-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (emailAddr.trim()) {
              onSendEmail(emailAddr.trim());
            }
          }}
        >
          <Field label="Email report with charts">
            <input
              type="email"
              value={emailAddr}
              onChange={(e) => setEmailAddr(e.target.value)}
              placeholder="colleague@company.com"
              required
            />
          </Field>
          <Button type="submit" variant="secondary" busy={emailBusy}>
            Send visual report
          </Button>
        </form>
      )}
      {emailNotice && (
        <small className="success-text" role="status">
          {emailNotice}
        </small>
      )}
    </div>
  );
}
