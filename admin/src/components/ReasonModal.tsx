import { useEffect, useState, type FormEvent } from "react";
import { X } from "lucide-react";

interface ReasonModalProps {
  title: string;
  description: string;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  error?: string | null;
  onConfirm: (reason: string) => void;
  onClose: () => void;
}

export function ReasonModal({
  title,
  description,
  confirmLabel,
  danger = false,
  busy = false,
  error = null,
  onConfirm,
  onClose,
}: ReasonModalProps) {
  const [reason, setReason] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (reason.trim().length < 5) return;
    onConfirm(reason.trim());
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="modal-card">
        <div className="modal-header">
          <div>
            <h3>{title}</h3>
            <p className="muted">{description}</p>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close">
            <X size={16} />
          </button>
        </div>

        <form onSubmit={submit} className="stack">
          {error && <div className="alert error">{error}</div>}
          <label className="field">
            <span>Audit reason (required, min 5 characters)</span>
            <textarea
              required
              minLength={5}
              maxLength={500}
              rows={3}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="e.g. Support ticket #412 — customer requested session reset"
              autoFocus
            />
          </label>
          <div className="modal-actions">
            <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button
              type="submit"
              className={`btn ${danger ? "danger" : "primary"}`}
              disabled={busy || reason.trim().length < 5}
            >
              {busy ? "Applying…" : confirmLabel}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
