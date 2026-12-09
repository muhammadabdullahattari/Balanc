import { useCallback, useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ArrowLeft, ArrowRight, Check, X } from "lucide-react";
import { PiloAvatar } from "./PiloAvatar";
import { useT } from "../../i18n";

export interface HelperTourStep {
  target: string;
  route: string;
  title: string;
  body: string;
}

interface HelperTourOverlayProps {
  steps: HelperTourStep[];
  tourTitle?: string;
  onClose: () => void;
}

interface SpotlightRect {
  top: number;
  left: number;
  width: number;
  height: number;
}

export function HelperTourOverlay({
  steps,
  tourTitle,
  onClose,
}: HelperTourOverlayProps) {
  const { tx } = useT();
  const navigate = useNavigate();
  const location = useLocation();
  const [index, setIndex] = useState(0);
  const [rect, setRect] = useState<SpotlightRect | null>(null);

  const step = steps[index];

  const locateTarget = useCallback(() => {
    if (!step) return false;
    const safeTarget =
      typeof CSS !== "undefined" && typeof CSS.escape === "function"
        ? CSS.escape(step.target)
        : step.target.replace(/"/g, '\\"');
    const el = document.querySelector<HTMLElement>(
      `[data-help-id="${safeTarget}"]`,
    );
    if (!el) return false;
    el.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
    const box = el.getBoundingClientRect();
    if (box.width === 0 && box.height === 0) return false;
    const pad = 8;
    const top = Math.max(8, box.top - pad);
    const left = Math.max(8, box.left - pad);
    const maxHeight = Math.max(44, window.innerHeight - top - 16);
    const maxWidth = Math.max(44, window.innerWidth - left - 16);
    setRect({
      top,
      left,
      width: Math.min(box.width + pad * 2, maxWidth),
      height: Math.min(box.height + pad * 2, maxHeight),
    });
    return true;
  }, [step]);

  // Navigate to the step's route if we aren't already there.
  useEffect(() => {
    if (!step) return;
    setRect(null);
    if (step.route && location.pathname !== step.route) {
      navigate(step.route);
    }
  }, [step, location.pathname, navigate]);

  // Poll briefly while lazy-loaded route mounts, then keep spotlight aligned on resize/scroll.
  useEffect(() => {
    if (!step) return;
    let attempts = 0;
    let cancelled = false;
    const tryFind = () => {
      if (cancelled) return;
      if (locateTarget()) return;
      attempts += 1;
      if (attempts < 28) {
        timer = window.setTimeout(tryFind, 115);
      }
    };
    let timer = window.setTimeout(tryFind, 60);

    const reposition = () => {
      locateTarget();
    };
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
    };
  }, [step, location.pathname, locateTarget]);

  // Escape closes tour; ArrowRight / ArrowLeft step through.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowRight" && index < steps.length - 1) {
        setIndex((i) => i + 1);
      } else if (e.key === "ArrowLeft" && index > 0) {
        setIndex((i) => i - 1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, steps.length, onClose]);

  if (!step) return null;

  const isFirst = index === 0;
  const isLast = index === steps.length - 1;

  // Position tooltip cleanly below or above the spotlighted element (fallback centered).
  const cardStyle: React.CSSProperties = rect
    ? (() => {
        const viewportH = window.innerHeight;
        const viewportW = window.innerWidth;
        const cardW = Math.min(372, viewportW - 32);
        const spaceBelow = viewportH - (rect.top + rect.height);
        const spaceAbove = rect.top;
        let top: number;
        if (spaceBelow >= 225) {
          top = rect.top + rect.height + 14;
        } else if (spaceAbove >= 225) {
          top = Math.max(16, rect.top - 220);
        } else {
          top = Math.max(16, viewportH - 240);
        }
        const left = Math.min(
          Math.max(16, rect.left),
          Math.max(16, viewportW - cardW - 16),
        );
        return { top, left, width: cardW };
      })()
    : {
        top: "50%",
        left: "50%",
        transform: "translate(-50%, -50%)",
        width: "min(380px, calc(100vw - 32px))",
      };

  return (
    <div
      className="pilo-tour-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={tx("Guided walkthrough")}
    >
      {rect && (
        <div
          className="pilo-tour-spotlight"
          style={{
            top: rect.top,
            left: rect.left,
            width: rect.width,
            height: rect.height,
          }}
        />
      )}

      <div className="pilo-tour-card" style={cardStyle}>
        <div className="pilo-tour-header">
          <div className="pilo-tour-identity">
            <PiloAvatar mood={isLast ? "happy" : "talking"} size={36} />
            <div>
              <div className="pilo-tour-step-count">
                {tourTitle ? `${tourTitle} · ` : ""}
                {tx("Step")} {index + 1} / {steps.length}
              </div>
              <h3 className="pilo-tour-title">{step.title}</h3>
            </div>
          </div>
          <button
            type="button"
            className="pilo-icon-btn"
            onClick={onClose}
            aria-label={tx("Close walkthrough")}
          >
            <X size={16} />
          </button>
        </div>

        <p className="pilo-tour-body">{step.body}</p>

        {steps.length > 1 && (
          <div className="pilo-tour-dots" aria-hidden="true">
            {steps.map((s, i) => (
              <span
                key={`${s.target}-${i}`}
                className={`pilo-tour-dot ${i === index ? "is-active" : i < index ? "is-done" : ""}`}
              />
            ))}
          </div>
        )}

        <div className="pilo-tour-actions">
          <button
            type="button"
            className="pilo-tour-btn ghost"
            onClick={() => setIndex((i) => Math.max(0, i - 1))}
            disabled={isFirst}
          >
            <ArrowLeft size={14} />
            {tx("Back")}
          </button>
          {isLast ? (
            <button
              type="button"
              className="pilo-tour-btn primary"
              onClick={onClose}
            >
              <Check size={14} />
              {tx("Done")}
            </button>
          ) : (
            <button
              type="button"
              className="pilo-tour-btn primary"
              onClick={() => setIndex((i) => Math.min(steps.length - 1, i + 1))}
            >
              {tx("Next")}
              <ArrowRight size={14} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
