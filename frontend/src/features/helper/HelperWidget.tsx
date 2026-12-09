import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Compass,
  EyeOff,
  RotateCcw,
  Send,
  Sparkles,
  X,
} from "lucide-react";
import { api, ApiError, result } from "../../api/runtime";
import { useBusiness } from "../context";
import { useT } from "../../i18n";
import { PiloAvatar, type PiloMood } from "./PiloAvatar";
import { HelperTourOverlay, type HelperTourStep } from "./HelperTourOverlay";

const HIDDEN_STORAGE_KEY = "ledgerpilot_pilo_hidden";
export const OPEN_PILO_EVENT = "ledgerpilot:open-pilo";

interface HelperLink {
  label: string;
  route: string;
}

interface ChatMessage {
  id: string;
  role: "user" | "pilo";
  text: string;
  steps?: string[];
  links?: HelperLink[];
  tour?: HelperTourStep[];
  tourTitle?: string;
  sources?: string[];
  mood?: PiloMood;
}

interface ActiveTourState {
  steps: HelperTourStep[];
  title: string;
}

export function HelperWidget() {
  const business = useBusiness();
  const { locale, tx } = useT();
  const location = useLocation();
  const navigate = useNavigate();

  const [open, setOpen] = useState(false);
  const [hidden, setHidden] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(HIDDEN_STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [input, setInput] = useState("");
  const [mood, setMood] = useState<PiloMood>("idle");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [activeTour, setActiveTour] = useState<ActiveTourState | null>(null);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const feedEndRef = useRef<HTMLDivElement | null>(null);

  const suggestionsQuery = useQuery({
    queryKey: ["helper-suggestions", business.id, location.pathname],
    queryFn: () =>
      result(
        api.GET("/api/v1/businesses/{business_id}/helper/suggestions", {
          params: {
            path: { business_id: business.id },
            query: { route: location.pathname },
          },
        }),
      ),
    enabled: open,
    staleTime: 60_000,
  });

  const askMutation = useMutation({
    mutationFn: ({
      question,
      history,
    }: {
      question: string;
      history: Array<{ role: "user" | "pilo"; text: string }>;
    }) =>
      result(
        api.POST("/api/v1/businesses/{business_id}/helper/ask", {
          params: { path: { business_id: business.id } },
          body: {
            question,
            current_route: location.pathname,
            locale: locale as "en" | "ur" | "ur-Latn",
            history,
          },
        }),
      ),
    onMutate: () => {
      setMood("thinking");
    },
    onSuccess: (data) => {
      const nextMood: PiloMood =
        data.mood === "happy"
          ? "happy"
          : data.mood === "confused"
            ? "confused"
            : "talking";
      setMood(nextMood);
      setMessages((prev) => [
        ...prev,
        {
          id: `pilo-${Date.now()}`,
          role: "pilo",
          text: data.answer,
          steps: data.steps ?? [],
          links: data.links ?? [],
          tour: data.tour ?? [],
          tourTitle: data.tour_title ?? "",
          sources: data.sources ?? [],
          mood: nextMood,
        },
      ]);
    },
    onError: (err) => {
      setMood("confused");
      const message =
        err instanceof ApiError
          ? err.message
          : tx("I couldn't reach the guide service right now. Please try again.");
      setMessages((prev) => [
        ...prev,
        {
          id: `pilo-err-${Date.now()}`,
          role: "pilo",
          text: message,
          mood: "confused",
        },
      ]);
    },
  });

  const sendQuestion = useCallback(
    (raw: string) => {
      const text = raw.trim();
      if (text.length < 2 || askMutation.isPending) return;
      const history = messages.slice(-4).map((m) => ({
        role: m.role,
        text: m.text.slice(0, 380),
      }));
      setInput("");
      setMessages((prev) => [
        ...prev,
        { id: `user-${Date.now()}`, role: "user", text },
      ]);
      askMutation.mutate({ question: text, history });
    },
    [askMutation, messages],
  );

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    sendQuestion(input);
  };

  const openPanel = useCallback(() => {
    setHidden(false);
    try {
      window.localStorage.removeItem(HIDDEN_STORAGE_KEY);
    } catch {
      // ignore storage errors
    }
    setOpen(true);
    setMood("happy");
  }, []);

  const hideLauncher = () => {
    setOpen(false);
    setHidden(true);
    try {
      window.localStorage.setItem(HIDDEN_STORAGE_KEY, "1");
    } catch {
      // ignore storage errors
    }
  };

  const startTour = (steps: HelperTourStep[], title = "") => {
    if (!steps.length) return;
    setOpen(false);
    setActiveTour({ steps, title });
  };

  // Keyboard shortcut: Ctrl+/ toggles Pilo; Escape closes panel.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "/") {
        e.preventDefault();
        setHidden(false);
        setOpen((prev) => {
          const next = !prev;
          if (next) setMood("happy");
          return next;
        });
      } else if (e.key === "Escape" && open) {
        e.preventDefault();
        setOpen(false);
      }
    };
    const onOpenEvent = () => openPanel();
    window.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_PILO_EVENT, onOpenEvent);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener(OPEN_PILO_EVENT, onOpenEvent);
    };
  }, [open, openPanel]);

  useEffect(() => {
    if (open) {
      window.setTimeout(() => inputRef.current?.focus(), 60);
    } else {
      setMood("idle");
    }
  }, [open]);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, askMutation.isPending]);

  const suggestions = suggestionsQuery.data?.suggestions ?? [];
  const quickTour = suggestionsQuery.data?.quick_tour ?? [];
  const quickTourTitle = suggestionsQuery.data?.quick_tour_title ?? "";

  return (
    <>
      {activeTour && (
        <HelperTourOverlay
          steps={activeTour.steps}
          tourTitle={activeTour.title}
          onClose={() => setActiveTour(null)}
        />
      )}

      {!open && !hidden && (
        <button
          type="button"
          className="pilo-launcher"
          onClick={openPanel}
          aria-label={tx("Ask Pilo — App Guide (Ctrl+/)")}
          title={tx("Ask Pilo — App Guide (Ctrl+/)")}
          data-testid="pilo-launcher"
        >
          <PiloAvatar mood="idle" size={44} />
          <span className="pilo-launcher-label">{tx("Ask Pilo")}</span>
        </button>
      )}

      {open && (
        <section
          className="pilo-panel"
          role="dialog"
          aria-label={tx("Pilo — App Guide")}
          data-testid="pilo-panel"
        >
          <header className="pilo-panel-header">
            <div className="pilo-panel-brand">
              <PiloAvatar mood={mood} size={42} />
              <div>
                <div className="pilo-panel-title">{tx("Pilo · App Guide")}</div>
                <div className="pilo-panel-subtitle">
                  {tx("Read-only guide · Knows every LedgerPilot feature")}
                </div>
              </div>
            </div>
            <div className="pilo-panel-header-actions">
              {messages.length > 0 && (
                <button
                  type="button"
                  className="pilo-icon-btn"
                  onClick={() => {
                    setMessages([]);
                    setMood("happy");
                  }}
                  title={tx("Back to page suggestions")}
                  aria-label={tx("Back to page suggestions")}
                >
                  <RotateCcw size={15} />
                </button>
              )}
              <button
                type="button"
                className="pilo-icon-btn"
                onClick={hideLauncher}
                title={tx(
                  "Hide Pilo button (press Ctrl+/ anytime to bring back)",
                )}
                aria-label={tx("Hide Pilo button")}
              >
                <EyeOff size={15} />
              </button>
              <button
                type="button"
                className="pilo-icon-btn"
                onClick={() => setOpen(false)}
                aria-label={tx("Close Pilo")}
              >
                <X size={16} />
              </button>
            </div>
          </header>

          <div className="pilo-panel-body">
            {messages.length === 0 ? (
              <div className="pilo-welcome">
                <p className="pilo-welcome-copy">
                  {tx(
                    "Hi! I'm Pilo. Ask me how any LedgerPilot feature works — from adding bank accounts and invoices to supplier payments, tax returns, or WhatsApp — and I'll walk you through it step by step.",
                  )}
                </p>

                {quickTour.length > 0 && (
                  <button
                    type="button"
                    className="pilo-tour-launch-btn"
                    onClick={() => startTour(quickTour, quickTourTitle)}
                  >
                    <Compass size={15} />
                    <span>
                      {quickTourTitle
                        ? `${tx("Quick tour")}: ${quickTourTitle} (${quickTour.length})`
                        : tx("Quick tour of this page")}
                    </span>
                  </button>
                )}

                {suggestions.length > 0 && (
                  <div className="pilo-suggestions">
                    <div className="pilo-suggestions-label">
                      <Sparkles size={13} />
                      <span>{tx("Suggested for this page")}</span>
                    </div>
                    {suggestions.map((q) => (
                      <button
                        key={q}
                        type="button"
                        className="pilo-suggestion-chip"
                        onClick={() => sendQuestion(q)}
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="pilo-feed">
                {messages.map((msg) => (
                  <div
                    key={msg.id}
                    className={`pilo-msg pilo-msg-${msg.role}`}
                  >
                    <div className="pilo-msg-text">{msg.text}</div>

                    {msg.steps && msg.steps.length > 0 && (
                      <ol className="pilo-msg-steps">
                        {msg.steps.map((step, i) => (
                          <li key={i}>{step}</li>
                        ))}
                      </ol>
                    )}

                    {((msg.links && msg.links.length > 0) ||
                      (msg.tour && msg.tour.length > 0)) && (
                      <div className="pilo-msg-actions">
                        {msg.tour && msg.tour.length > 0 && (
                          <button
                            type="button"
                            className="pilo-action-btn primary"
                            onClick={() =>
                              startTour(msg.tour!, msg.tourTitle ?? "")
                            }
                          >
                            <Compass size={14} />
                            {msg.tourTitle
                              ? `${tx("Guide me")}: ${msg.tourTitle} (${msg.tour.length})`
                              : tx("Show me step by step")}
                          </button>
                        )}
                        {msg.links?.map((link) => (
                          <button
                            key={`${link.route}-${link.label}`}
                            type="button"
                            className="pilo-action-btn"
                            onClick={() => {
                              navigate(link.route);
                              setOpen(false);
                            }}
                          >
                            <span>{link.label}</span>
                            <ArrowUpRight size={14} />
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}

                {askMutation.isPending && (
                  <div className="pilo-msg pilo-msg-pilo pilo-typing">
                    {tx("Pilo is checking the guide…")}
                  </div>
                )}
                <div ref={feedEndRef} />
              </div>
            )}
          </div>

          <form className="pilo-input-bar" onSubmit={handleSubmit}>
            <input
              ref={inputRef}
              type="text"
              className="pilo-input"
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                if (!askMutation.isPending) {
                  setMood(e.target.value.trim() ? "listening" : "idle");
                }
              }}
              placeholder={tx("Ask how to use any feature…")}
              maxLength={600}
              disabled={askMutation.isPending}
              aria-label={tx("Ask Pilo a question")}
            />
            <button
              type="submit"
              className="pilo-send-btn"
              disabled={input.trim().length < 2 || askMutation.isPending}
              aria-label={tx("Send question")}
            >
              <Send size={15} />
            </button>
          </form>
        </section>
      )}
    </>
  );
}
