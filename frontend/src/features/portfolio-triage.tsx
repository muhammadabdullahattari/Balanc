import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Mail, Clock, Users } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  Table,
  formatWhen,
  humanize,
  plural,
} from "../components/ui";

const SORT_LABELS: Record<
  "exceptions" | "status" | "severity" | "assignee",
  string
> = {
  exceptions: "Open exception count (highest first)",
  status: "Exception review status",
  severity: "Exception severity",
  assignee: "Assigned accountant",
};

const STATUS_LABELS: Record<"all" | "clear" | "open", string> = {
  all: "All workspaces",
  clear: "Clear (0 open exceptions)",
  open: "Workspaces with open exceptions",
};

export function PortfolioTriage() {
  const [sort, setSort] = useState<
    "exceptions" | "status" | "severity" | "assignee"
  >("exceptions");
  const [status, setStatus] = useState<"all" | "clear" | "open">("all");
  const [pageSize, setPageSize] = useState<number>(25);
  const [filterText, setFilterText] = useState("");
  const [offset, page] = useState(0),
    [selected, select] = useState("");
  const [slaFilter, setSlaFilter] = useState<
    "all" | "standard" | "priority" | "vip"
  >("all");
  const [chaseIds, setChaseIds] = useState<string[]>([]);
  const [chaseOpen, setChaseOpen] = useState(false);
  const [chaseNotice, setChaseNotice] = useState("");

  const firm = useQuery({
    queryKey: ["portfolio-firm-workspace", slaFilter],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/portfolio/firm-workspace", {
          signal,
          params: { query: { sla_tier: slaFilter, limit: 200 } },
        }),
      ) as Promise<{
        client_count: number;
        needs_attention_count: number;
        time_saved: {
          total_minutes: number;
          total_hours: number;
          auto_matched_rows: number;
          ocr_extracted_docs: number;
          scheduled_runs_completed: number;
        };
        items: {
          business_id: string;
          business_name: string;
          currency: string;
          assignee_email: string | null;
          sla_tier: "standard" | "priority" | "vip";
          attention_score: number;
          unreviewed_bank_rows: number;
          overdue_close_tasks: number;
          open_clarifications: number;
          active_cash_warning: boolean;
          days_to_tax_deadline: number | null;
          minutes_saved: number;
        }[];
      }>,
  });

  const updateSla = useMutation({
    mutationFn: ({
      bid,
      tier,
    }: {
      bid: string;
      tier: "standard" | "priority" | "vip";
    }) =>
      result(
        api.PATCH("/api/v1/portfolio/assignments/{business_id}", {
          params: { path: { business_id: bid } },
          body: { sla_tier: tier, notes: "" },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["portfolio-firm-workspace"],
      });
    },
  });

  const bulkChase = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/portfolio/bulk-chase", {
          body: {
            business_ids: chaseIds,
            subject: String(fd.get("subject") || ""),
            message: String(fd.get("message") || ""),
          },
        }),
      );
    },
    onSuccess: () => {
      setChaseOpen(false);
      setChaseIds([]);
      setChaseNotice("Client reminders queued via background email outbox.");
    },
  });

  const rows = useQuery({
    queryKey: ["portfolio", sort, status, offset, pageSize],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/portfolio", {
          signal,
          params: { query: { sort, status, offset, limit: pageSize } },
        }),
      ),
  });
  const firmClients = firm.data?.items ?? [];
  return (
    <>
      <section className="panel" style={{ marginBottom: "18px" }}>
        <div className="panel-header">
          <div>
            <h2>
              <Users size={18} /> Accounting firm workspace
            </h2>
            <p className="muted">
              Rank clients by attention score, track automation hours saved,
              manage SLA tiers, and bulk-chase missing client documents.
            </p>
          </div>
          <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
            <select
              aria-label="Filter SLA tier"
              value={slaFilter}
              onChange={(e) =>
                setSlaFilter(
                  e.target.value as "all" | "standard" | "priority" | "vip",
                )
              }
            >
              <option value="all">All SLA tiers</option>
              <option value="vip">VIP</option>
              <option value="priority">Priority</option>
              <option value="standard">Standard</option>
            </select>
            <Button
              type="button"
              disabled={chaseIds.length === 0}
              onClick={() => setChaseOpen(true)}
            >
              <Mail size={14} /> Bulk chase ({chaseIds.length})
            </Button>
          </div>
        </div>
        <ErrorNotice error={firm.error || updateSla.error || bulkChase.error} />
        {chaseNotice && (
          <p className="notice" role="status">
            {chaseNotice}
          </p>
        )}
        {firm.data?.time_saved && (
          <div className="kpi-grid" style={{ marginBottom: "14px" }}>
            <div className="kpi-card">
              <small>Active clients</small>
              <strong>{firm.data.client_count}</strong>
            </div>
            <div className="kpi-card">
              <small>Needs attention</small>
              <strong>{firm.data.needs_attention_count}</strong>
            </div>
            <div className="kpi-card">
              <small>
                <Clock size={12} /> Automation time saved
              </small>
              <strong>{firm.data.time_saved.total_hours} hrs</strong>
            </div>
            <div className="kpi-card">
              <small>Auto-matched rows / OCR docs</small>
              <strong>
                {firm.data.time_saved.auto_matched_rows} /{" "}
                {firm.data.time_saved.ocr_extracted_docs}
              </strong>
            </div>
          </div>
        )}
        {firmClients.length > 0 && (
          <Table
            caption="Client attention queue"
            rows={firmClients}
            rowKey={(c) => c.business_id}
            columns={[
              {
                label: "Chase",
                render: (c) => (
                  <input
                    type="checkbox"
                    aria-label={`Select ${c.business_name}`}
                    checked={chaseIds.includes(c.business_id)}
                    onChange={(e) =>
                      setChaseIds((prev) =>
                        e.target.checked
                          ? [...prev, c.business_id]
                          : prev.filter((x) => x !== c.business_id),
                      )
                    }
                  />
                ),
              },
              {
                label: "Client",
                render: (c) => (
                  <div>
                    <strong>{c.business_name}</strong>{" "}
                    <small className="muted">({c.currency})</small>
                  </div>
                ),
              },
              {
                label: "Attention",
                render: (c) => (
                  <Badge
                    tone={
                      c.attention_score >= 50
                        ? "danger"
                        : c.attention_score >= 25
                          ? "warning"
                          : "good"
                    }
                  >
                    {c.attention_score}/100
                  </Badge>
                ),
              },
              {
                label: "Open queue",
                render: (c) =>
                  `${c.unreviewed_bank_rows} bank · ${c.overdue_close_tasks} close · ${c.open_clarifications} Qs`,
              },
              {
                label: "SLA tier",
                render: (c) => (
                  <select
                    aria-label={`SLA tier for ${c.business_name}`}
                    value={c.sla_tier}
                    onChange={(e) =>
                      updateSla.mutate({
                        bid: c.business_id,
                        tier: e.target.value as "standard" | "priority" | "vip",
                      })
                    }
                  >
                    <option value="standard">Standard</option>
                    <option value="priority">Priority</option>
                    <option value="vip">VIP</option>
                  </select>
                ),
              },
              {
                label: "Time saved",
                align: "right",
                render: (c) => `${c.minutes_saved} min`,
              },
            ]}
          />
        )}
        <Modal
          open={chaseOpen}
          title={`Bulk chase ${plural(chaseIds.length, "client")}`}
          description="Sends reminders via the background email outbox while honoring bounce suppressions."
          onClose={() => setChaseOpen(false)}
        >
          <ErrorNotice error={bulkChase.error} />
          <form
            onSubmit={(e) => {
              e.preventDefault();
              bulkChase.mutate(e.currentTarget);
            }}
          >
            <Field label="Subject">
              <input
                name="subject"
                defaultValue="Action needed: missing receipts or open bookkeeping questions"
                required
              />
            </Field>
            <Field label="Message">
              <textarea
                name="message"
                rows={4}
                defaultValue="Please upload your pending receipts and respond to open clarifications so we can close your books on schedule."
                required
              />
            </Field>
            <div className="modal-actions">
              <Button
                type="button"
                variant="ghost"
                onClick={() => setChaseOpen(false)}
              >
                Cancel
              </Button>
              <Button type="submit" busy={bulkChase.isPending}>
                Queue client reminders
              </Button>
            </div>
          </form>
        </Modal>
      </section>
      <section className="panel portfolio-triage-panel">
        <h2>Portfolio exceptions</h2>
        <p className="muted">
          Filter workspaces across your accounting practice and click any
          business below to inspect or assign open reconciliation and close
          exceptions.
        </p>
        <div className="form-grid">
          <Field label="Sort businesses">
            <select
              value={sort}
              onChange={(e) => {
                setSort(e.target.value as typeof sort);
                page(0);
              }}
            >
              {(["exceptions", "status", "severity", "assignee"] as const).map(
                (x) => (
                  <option key={x} value={x}>
                    {SORT_LABELS[x]}
                  </option>
                ),
              )}
            </select>
          </Field>
          <Field label="Exception status">
            <select
              value={status}
              onChange={(e) => {
                setStatus(e.target.value as typeof status);
                page(0);
              }}
            >
              {(["all", "clear", "open"] as const).map((x) => (
                <option key={x} value={x}>
                  {STATUS_LABELS[x]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Workspaces per page">
            <select
              value={String(pageSize)}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                page(0);
              }}
            >
              <option value="25">25 workspaces</option>
              <option value="100">100 workspaces</option>
              <option value="250">250 workspaces (full practice)</option>
            </select>
          </Field>
          <Field label="Quick search">
            <input
              type="search"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter displayed businesses…"
            />
          </Field>
        </div>
        {rows.isPending ? <Loading /> : <ErrorNotice error={rows.error} />}
        {rows.data?.length === 0 && (
          <p className="muted" style={{ marginTop: "12px" }}>
            No matching businesses.
          </p>
        )}
        {rows.data && rows.data.length > 0 && (
          <div className="portfolio-chip-grid">
            {rows.data
              .filter(
                (r) =>
                  !filterText.trim() ||
                  r.business_name
                    .toLowerCase()
                    .includes(filterText.trim().toLowerCase()),
              )
              .map((r) => (
                <Button
                  key={r.business_id}
                  variant="secondary"
                  className={
                    selected === r.business_id ? "portfolio-chip-active" : ""
                  }
                  onClick={() => select(r.business_id)}
                >
                  {r.business_name}: {r.exceptions} exceptions
                </Button>
              ))}
          </div>
        )}
        <div className="p3-actions-row">
          <Button
            variant="secondary"
            disabled={!offset}
            onClick={() => page(Math.max(0, offset - pageSize))}
          >
            Previous {pageSize}
          </Button>
          <Button
            variant="secondary"
            disabled={rows.data?.length !== pageSize}
            onClick={() => page(offset + pageSize)}
          >
            Next {pageSize}
          </Button>
        </div>
        {selected && (
          <div className="portfolio-assignments-box">
            <Assignments
              key={selected}
              id={selected}
              changed={() => void rows.refetch()}
            />
          </div>
        )}
      </section>
    </>
  );
}
function Assignments({ id, changed }: { id: string; changed: () => void }) {
  const [offset, page] = useState(0),
    [source, choose] = useState("");
  const [before, setBefore] = useState<number>();
  const path = { business_id: id };
  const items = useQuery({
    queryKey: [...keys.business(id), "exceptions", offset],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/portfolio-exceptions", {
          signal,
          params: { path, query: { offset } },
        }),
      ),
  });
  const members = useQuery({
    queryKey: [...keys.business(id), "exception-members"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/memberships", {
          signal,
          params: { path },
        }),
      ),
  });
  const item = items.data?.find((x) => x.source_id === source);
  const history = useQuery({
    queryKey: [...keys.business(id), "assign-history", source, before],
    enabled: !!item,
    queryFn: ({ signal }) =>
      result(
        api.GET(
          "/api/v1/businesses/{business_id}/portfolio-exceptions/{kind}/{source_id}/assignment-history",
          {
            signal,
            params: {
              path: { ...path, kind: item!.kind, source_id: source },
              query: { before },
            },
          },
        ),
      ),
  });
  const assign = useMutation({
    mutationFn: (assignee: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/portfolio-exceptions/{kind}/{source_id}/assignment",
          {
            params: { path: { ...path, kind: item!.kind, source_id: source } },
            body: {
              assignee: assignee || null,
              expected_assignee: item!.assignee,
            },
          },
        ),
      ),
    onSuccess: async () => {
      setBefore(undefined);
      await Promise.all([items.refetch(), history.refetch()]);
      changed();
    },
  });
  return (
    <section>
      <h3>Assign an exception</h3>
      <ErrorNotice
        error={items.error || members.error || history.error || assign.error}
      />
      <Field label="Exception">
        <select
          value={source}
          onChange={(e) => {
            choose(e.target.value);
            setBefore(undefined);
          }}
        >
          <option value="">Select an exception</option>
          {items.data?.map((x) => (
            <option key={x.source_id} value={x.source_id}>
              {humanize(x.kind)}: {x.description}
            </option>
          ))}
        </select>
      </Field>
      <Button
        disabled={!offset}
        onClick={() => {
          page(offset - 50);
          choose("");
        }}
      >
        Previous exceptions
      </Button>
      <Button
        disabled={items.data?.length !== 50}
        onClick={() => {
          page(offset + 50);
          choose("");
        }}
      >
        More exceptions
      </Button>
      {item && (
        <>
          <Field label="Assigned accountant">
            <select
              disabled={assign.isPending || members.isPending}
              value={item.assignee || ""}
              onChange={(e) => assign.mutate(e.target.value)}
            >
              <option value="">Unassigned</option>
              {members.data?.items
                .filter((m) => m.active && m.role === "accountant")
                .map((m) => (
                  <option key={m.user_id} value={m.user_id}>
                    {m.email || m.user_id}
                  </option>
                ))}
            </select>
          </Field>
          <h4>Assignment history</h4>
          {before !== undefined && (
            <Button onClick={() => setBefore(undefined)}>
              Latest assignments
            </Button>
          )}
          <Button
            disabled={history.isFetching || history.data?.length !== 100}
            onClick={() => {
              const last = history.data?.at(-1);
              if (last) setBefore(Number(last.event_id));
            }}
          >
            Earlier assignments
          </Button>
          {history.data?.map((h) => (
            <p key={String(h.event_id)}>
              {formatWhen(String(h.changed_at))} · {String(h.actor)}:{" "}
              {String(h.previous_user ?? "Unassigned")} →{" "}
              {String(h.assigned_user ?? "Unassigned")}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
