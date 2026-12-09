import { useAccess } from "../features/context";
import {
  Children,
  cloneElement,
  isValidElement,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type ReactElement,
} from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  AlertCircle,
  ArrowRight,
  LoaderCircle,
  X,
  Inbox,
  Eye,
  EyeOff,
} from "lucide-react";
import { ApiError, queryClient } from "../api/runtime";
import { useT } from "../i18n";

/**
 * The button pressed most recently. Several buttons often share one request
 * (for example "Send on WhatsApp" and "Send on Slack" both use the same
 * dispatch), so a shared `busy` flag would spin every one of them. Only the
 * button the person actually pressed shows the spinner; the others are just
 * held disabled until the request finishes.
 */
let lastPressed = { id: "", at: 0 };
const PRESS_WINDOW_MS = 2000;

export function Button({
  children,
  busy,
  variant = "primary",
  permission,
  onClick,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  busy?: boolean;
  permission?: "post" | "invite";
  variant?: "primary" | "secondary" | "ghost" | "danger";
}) {
  const access = useAccess();
  const { tx, txNode } = useT();
  const id = useId();
  const wasBusy = useRef(false);
  const spinning = useRef(false);
  if (busy && !wasBusy.current) {
    // Busy just started: spin if this button started it, or if nothing was
    // pressed just now (the work began on its own, such as an automatic load).
    const pressedRecently = Date.now() - lastPressed.at < PRESS_WINDOW_MS;
    spinning.current = !pressedRecently || lastPressed.id === id;
  }
  if (!busy) spinning.current = false;
  wasBusy.current = !!busy;
  const forbidden =
    permission === "post"
      ? !(access?.can_post || access?.role === "accountant")
      : permission === "invite"
        ? !(access?.can_invite || access?.role === "owner")
        : false;
  const showSpinner = !!busy && spinning.current;
  return (
    <button
      {...props}
      onClick={(event) => {
        lastPressed = { id, at: Date.now() };
        onClick?.(event);
      }}
      title={
        forbidden ? tx("Your role does not allow this action.") : props.title
      }
      className={`button ${variant} ${props.className || ""}`}
      disabled={busy || props.disabled || forbidden}
      aria-busy={showSpinner || undefined}
    >
      {showSpinner && <LoaderCircle className="spin" size={16} />} {txNode(children)}
    </button>
  );
}
export function Field({
  label,
  children,
  hint,
}: {
  label: string;
  children: ReactNode;
  hint?: string;
}) {
  const { tx } = useT();
  const labelId = useId();
  const hintId = useId();
  const controlId = useId();
  const controls = Children.toArray(children);
  const first = controls.find(
    (c) =>
      isValidElement(c) &&
      (["input", "select", "textarea"].includes(String(c.type)) ||
        c.type === PasswordInput),
  ) as ReactElement<{ id?: string }> | undefined;
  const inputId = first?.props.id || controlId;
  return (
    <div className="field">
      <label id={labelId} htmlFor={inputId}>
        {tx(label)}
      </label>
      {Children.map(children, (child) => {
        // Formatter-inserted spaces would otherwise render as an extra grid row
        // and push this field's input below its neighbours.
        if (typeof child === "string" && !child.trim()) return null;
        if (
          !isValidElement(child) ||
          (!["input", "select", "textarea"].includes(String(child.type)) &&
            child.type !== PasswordInput)
        )
          return child;
        const control = child as ReactElement<{
          id?: string;
          "aria-labelledby"?: string;
          "aria-describedby"?: string;
        }>;
        return cloneElement(control, {
          id: control.props.id || controlId,
          "aria-labelledby": control.props["aria-labelledby"] || labelId,
          "aria-describedby":
            [control.props["aria-describedby"], hint ? hintId : undefined]
              .filter(Boolean)
              .join(" ") || undefined,
        });
      })}
      {hint && <small id={hintId}>{tx(hint)}</small>}
    </div>
  );
}
export function PasswordInput(props: React.ComponentProps<"input">) {
  const { tx } = useT();
  const [visible, setVisible] = useState(false);
  return (
    <div className="password-control">
      <input {...props} type={visible ? "text" : "password"} />
      <button
        type="button"
        className="icon-button"
        aria-label={tx(visible ? "Hide password" : "Show password")}
        aria-pressed={visible}
        onClick={() => setVisible((v) => !v)}
      >
        {visible ? <EyeOff size={18} /> : <Eye size={18} />}
      </button>
    </div>
  );
}

export function ErrorNotice({
  error,
  retry,
}: {
  error: unknown;
  retry?: () => void;
}) {
  const { tx } = useT();
  if (!error) return null;
  return (
    <div role="alert" className="notice error">
      <AlertCircle size={18} />
      <div>
        {error instanceof Error
          ? tx(error.message)
          : tx(
              "We couldn’t finish this action. Check your connection and try again.",
            )}
        {error instanceof ApiError && error.fields?.length ? (
          <ul>
            {error.fields.map((field, i) => {
              const path = field.location
                .filter(
                  (part) =>
                    part !== "body" && part !== "query" && part !== "path",
                )
                .join(" / ");
              const label =
                path === "control"
                  ? "Control account purpose"
                  : path.replaceAll("_", " ");
              return (
                <li key={i}>
                  {label && <strong>{tx(label)}: </strong>}
                  {tx(validationMessage(field.type))}
                </li>
              );
            })}
          </ul>
        ) : null}
        {error instanceof ApiError && error.requestId && (
          <details>
            <summary>{tx("Support reference")}</summary>
            <small>{error.requestId}</small>
          </details>
        )}
      </div>
      {!retry && error instanceof ApiError && error.status === 409 && (
        <Button
          type="button"
          variant="ghost"
          onClick={() => {
            void queryClient.invalidateQueries();
          }}
        >
          Refresh records
        </Button>
      )}
      {retry && (
        <Button type="button" variant="ghost" onClick={retry}>
          Try again
        </Button>
      )}
    </div>
  );
}
export function Empty({
  title,
  children,
  action,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  const { tx, txNode } = useT();
  return (
    <div className="empty">
      <span className="empty-icon">
        <Inbox size={25} />
      </span>
      <h3>{tx(title)}</h3>
      {children && <p>{txNode(children)}</p>}
      {action}
    </div>
  );
}
export function Loading() {
  const { tx } = useT();
  return (
    <div role="status" className="loading">
      <div className="loading-lines" aria-hidden="true">
        <i />
        <i />
        <i />
      </div>
      <span className="sr-only">{tx("Loading your workspace…")}</span>
    </div>
  );
}
export function PageHeading({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description: string;
  actions?: ReactNode;
}) {
  const { tx } = useT();
  return (
    <header className="page-heading">
      <div>
        {eyebrow && <p className="eyebrow">{tx(eyebrow)}</p>}
        <h1>{tx(title)}</h1>
        <p className="muted">{tx(description)}</p>
      </div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}
export function Modal({
  title,
  description,
  open,
  onClose,
  children,
}: {
  title: string;
  description: string;
  open: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const { tx } = useT();
  const id = useId();
  return (
    <Dialog.Root
      open={open}
      onOpenChange={(v) => {
        if (!v) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="modal-overlay" />
        <Dialog.Content className="modal" aria-describedby={id}>
          <Dialog.Title>{tx(title)}</Dialog.Title>
          <Dialog.Description id={id}>{tx(description)}</Dialog.Description>
          <Dialog.Close
            className="icon-button modal-close"
            aria-label={tx("Close dialog")}
          >
            <X size={20} />
          </Dialog.Close>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
/** Turns raw codes such as "awaiting_confirmation" into "Awaiting confirmation". */
export function humanize(value: string): string {
  if (!value) return value;
  const spaced = value.replace(/[_-]+/g, " ").trim().toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
/** Formats an ISO timestamp for people, e.g. "Nov 26, 2026, 4:42 PM". */
export function formatWhen(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}
export function Badge({
  children,
  tone = "neutral",
}: {
  children: ReactNode;
  tone?: "neutral" | "good" | "warning" | "danger";
}) {
  const { tx, txNode } = useT();
  const shown =
    typeof children === "string" &&
    (/^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+$/.test(children) ||
      /^[a-z]{3,}$/.test(children))
      ? tx(humanize(children))
      : txNode(children);
  return <span className={`badge ${tone}`}>{shown}</span>;
}
export function SectionTabs({
  id,
  label,
  items,
  value,
  onChange,
}: {
  id: string;
  label: string;
  items: ReadonlyArray<readonly [string, string]>;
  value: string;
  onChange: (value: string) => void;
}) {
  const { tx } = useT();
  return (
    <div className="tabs" role="tablist" aria-label={tx(label)}>
      {items.map(([key, text], index) => (
        <button
          type="button"
          key={key}
          id={`${id}-${key}`}
          role="tab"
          aria-selected={value === key}
          aria-controls={value === key ? `${id}-panel` : undefined}
          tabIndex={value === key ? 0 : -1}
          onClick={() => onChange(key)}
          onKeyDown={(event) => {
            const last = items.length - 1;
            const isRtl =
              typeof document !== "undefined" &&
              document.documentElement.dir === "rtl";
            const forwardKey = isRtl ? "ArrowLeft" : "ArrowRight";
            const backKey = isRtl ? "ArrowRight" : "ArrowLeft";
            const next =
              event.key === forwardKey
                ? index === last
                  ? 0
                  : index + 1
                : event.key === backKey
                  ? index === 0
                    ? last
                    : index - 1
                  : event.key === "Home"
                    ? 0
                    : event.key === "End"
                      ? last
                      : undefined;
            if (next === undefined) return;
            event.preventDefault();
            const nextTab =
              event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>(
                "button",
              )[next];
            nextTab?.focus();
            nextTab?.scrollIntoView({ block: "nearest", inline: "nearest" });
            onChange(items[next][0]);
          }}
        >
          {tx(text)}
        </button>
      ))}
    </div>
  );
}
/** Money and count columns line up on the right, like a ledger. */
const NUMERIC_LABEL =
  /^(amount|balance|total|debit|credit|outstanding|open balance|net|tax|due amount|value|price|quantity|count)\b/i;
function numericColumn(label: string) {
  return NUMERIC_LABEL.test(label.trim());
}
function isRightAligned(col: { label: string; align?: "left" | "right" }) {
  return (
    col.align === "right" || (col.align !== "left" && numericColumn(col.label))
  );
}
export function Table<T>({
  rows,
  columns,
  rowKey,
  caption,
  emptyText = "No records yet.",
}: {
  rows: T[];
  columns: {
    label: string;
    align?: "left" | "right";
    render: (row: T) => ReactNode;
  }[];
  rowKey: (row: T, index: number) => string;
  caption: string;
  emptyText?: string;
}) {
  const { tx } = useT();
  const tCaption = tx(caption);
  return (
    <div
      className="table-scroll"
      tabIndex={0}
      role="region"
      aria-label={tCaption}
    >
      <table>
        <caption className="sr-only">{tCaption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th
                scope="col"
                key={c.label}
                className={isRightAligned(c) ? "num" : undefined}
              >
                {tx(c.label)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr className="table-empty-row">
              <td colSpan={columns.length} className="table-empty-cell">
                {tx(emptyText)}
              </td>
            </tr>
          ) : (
            rows.map((row, index) => (
              <tr key={rowKey(row, index)}>
                {columns.map((c) => (
                  <td
                    key={c.label}
                    className={isRightAligned(c) ? "num" : undefined}
                  >
                    {c.render(row)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
export function NextPage({
  cursor,
  onNext,
  onReset,
}: {
  cursor?: string | null;
  onNext: () => void;
  onReset: () => void;
}) {
  return (
    <div className="pagination">
      <Button type="button" variant="ghost" onClick={onReset}>
        First page
      </Button>
      <Button
        type="button"
        variant="secondary"
        disabled={!cursor}
        onClick={onNext}
      >
        Next page <ArrowRight size={14} />
      </Button>
    </div>
  );
}
export function money(value: string, currency?: string) {
  // Format the exact decimal text; never convert ledger values to floating point.
  const code = (currency || "USD").trim() || "USD";
  const raw = String(value ?? "0").trim() || "0";
  const [whole, decimal = ""] = raw.split(".");
  let digits = 2;
  try {
    digits =
      new Intl.NumberFormat("en", {
        style: "currency",
        currency: code,
      }).resolvedOptions().maximumFractionDigits ?? 2;
  } catch {
    digits = 2;
  }
  const sign = whole.startsWith("-") ? "-" : "";
  const absWhole = whole.replace(/^-/, "") || "0";
  let formattedWhole = absWhole;
  try {
    formattedWhole = BigInt(absWhole).toLocaleString("en");
  } catch {
    formattedWhole = absWhole;
  }
  return `${code} ${sign}${formattedWhole}${digits ? "." + decimal.padEnd(digits, "0").slice(0, digits) : ""}`;
}

function validationMessage(type: string) {
  const messages: Record<string, string> = {
    missing: "This field is required.",
    string_too_short: "This value is too short.",
    string_too_long: "This value is too long.",
    string_pattern_mismatch: "Use the requested format.",
    account_control_kind:
      "Choose a control purpose that matches the classification, or select Ordinary account.",
    value_error: "Review the values entered together and try again.",
    extra_forbidden: "Refresh this form and try again.",
    int_parsing: "Enter a whole number.",
  };
  return messages[type] || "Check this field and try again.";
}

/** An in-app confirmation step for actions that are hard to undo. */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  variant = "primary",
  busy,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmLabel: string;
  variant?: "primary" | "danger";
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  if (!open) return null;
  return (
    <Modal open title={title} description={description} onClose={onCancel}>
      <div className="p3-modal-actions">
        <Button type="button" variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="button" variant={variant} busy={busy} onClick={onConfirm}>
          {confirmLabel}
        </Button>
      </div>
    </Modal>
  );
}

/** A reference people need to paste elsewhere, with a one-click copy. */
export function CopyReference({ value }: { value: string }) {
  const { tx } = useT();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);
  return (
    <button
      type="button"
      className="copy-reference"
      onClick={() => {
        navigator.clipboard
          ?.writeText(value)
          .then(() => {
            setCopied(true);
            if (timerRef.current !== null) {
              window.clearTimeout(timerRef.current);
            }
            timerRef.current = window.setTimeout(() => {
              setCopied(false);
              timerRef.current = null;
            }, 1800);
          })
          .catch(() => {
            // Clipboard permission denied or unavailable; keep button interactive.
          });
      }}
    >
      <code>{value}</code>
      <span aria-live="polite">
        {tx(copied ? "Copied" : "Copy reference")}
      </span>
    </button>
  );
}

/** "1 bill", "3 bills": counts read naturally instead of "bill(s)". */
export function plural(
  count: number | null | undefined,
  one: string,
  many?: string,
) {
  const n = Number(count ?? 0);
  return `${n} ${n === 1 ? one : many || `${one}s`}`;
}
