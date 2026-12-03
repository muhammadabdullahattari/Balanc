import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Plus, Tag, TrendingUp } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  Table,
  money,
} from "../components/ui";
import { today, useBusiness } from "./context";

type ProjectProfitRow = {
  project_id: string;
  project_name: string;
  customer_name: string;
  income: string;
  cost: string;
  gross_margin: string;
  margin_pct: string;
  unbilled_billable_cost: string;
};

type AccountingTag = {
  id: string;
  category: string;
  name: string;
  active: boolean;
};

export function ProjectProfitabilityAndTags() {
  const b = useBusiness();
  const nowDate = today(b.timezone);
  const [start, setStart] = useState(`${nowDate.slice(0, 4)}-01-01`);
  const [end, setEnd] = useState(nowDate);
  const [tagCategory, setTagCategory] = useState("department");
  const [tagName, setTagName] = useState("");

  const prof = useQuery({
    queryKey: [...keys.business(b.id), "projects-profitability", start, end],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/projects/profitability", {
          signal,
          params: { path: { business_id: b.id }, query: { start, end } },
        }),
      ) as Promise<{
        currency: string;
        totals: {
          income: string;
          cost: string;
          gross_margin: string;
          unbilled_billable_cost: string;
        };
        items: ProjectProfitRow[];
      }>,
  });

  const tags = useQuery({
    queryKey: [...keys.business(b.id), "accounting-tags"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/tags", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: AccountingTag[] }>,
  });

  const addTag = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/tags", {
          params: { path: { business_id: b.id } },
          body: { category: tagCategory, name: tagName.trim() },
        }),
      ),
    onSuccess: () => {
      setTagName("");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "accounting-tags"],
      });
    },
  });

  const rows = Array.isArray(prof.data?.items)
    ? prof.data.items.filter(
        (r) =>
          typeof r?.project_id === "string" && typeof r?.income === "string",
      )
    : [];
  const tagList = Array.isArray(tags.data?.items)
    ? tags.data.items.filter(
        (t) => typeof t?.id === "string" && typeof t?.name === "string",
      )
    : [];

  return (
    <>
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>
              <TrendingUp size={18} /> Project profitability leaderboard
            </h2>
            <p className="muted">
              Compare revenue, direct costs, gross margin %, and unbilled
              reimbursable costs across every project.
            </p>
          </div>
          <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
            <input
              type="date"
              aria-label="Profitability start"
              value={start}
              onChange={(e) => setStart(e.target.value)}
            />
            <input
              type="date"
              aria-label="Profitability end"
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </div>
        </div>
        <ErrorNotice error={prof.error} />
        {prof.data?.totals && typeof prof.data.totals.income === "string" && (
          <div className="kpi-grid" style={{ marginBottom: "14px" }}>
            <div className="kpi-card">
              <small>Total project revenue</small>
              <strong>
                {money(prof.data.totals.income, prof.data.currency)}
              </strong>
            </div>
            <div className="kpi-card">
              <small>Total project cost</small>
              <strong>
                {money(prof.data.totals.cost, prof.data.currency)}
              </strong>
            </div>
            <div className="kpi-card">
              <small>Gross margin</small>
              <strong>
                {money(prof.data.totals.gross_margin, prof.data.currency)}
              </strong>
            </div>
            <div className="kpi-card">
              <small>Unbilled billable costs</small>
              <strong>
                {money(
                  prof.data.totals.unbilled_billable_cost,
                  prof.data.currency,
                )}
              </strong>
            </div>
          </div>
        )}
        {rows.length > 0 && (
          <Table
            caption="Project profitability"
            rows={rows}
            rowKey={(r) => r.project_id}
            columns={[
              {
                label: "Project",
                render: (r) => <strong>{r.project_name}</strong>,
              },
              { label: "Customer", render: (r) => r.customer_name || "—" },
              {
                label: "Revenue",
                align: "right",
                render: (r) =>
                  money(r.income, prof.data?.currency || b.currency),
              },
              {
                label: "Cost",
                align: "right",
                render: (r) => money(r.cost, prof.data?.currency || b.currency),
              },
              {
                label: "Gross margin",
                align: "right",
                render: (r) => (
                  <strong>
                    {money(r.gross_margin, prof.data?.currency || b.currency)}
                  </strong>
                ),
              },
              {
                label: "Margin %",
                render: (r) => (
                  <Badge tone={Number(r.margin_pct) >= 20 ? "good" : "warning"}>
                    {r.margin_pct}%
                  </Badge>
                ),
              },
              {
                label: "Unbilled",
                align: "right",
                render: (r) =>
                  money(
                    r.unbilled_billable_cost,
                    prof.data?.currency || b.currency,
                  ),
              },
            ]}
          />
        )}
      </section>

      <section className="panel">
        <h2>
          <Tag size={18} /> Flexible accounting tags & classes
        </h2>
        <p className="muted">
          Track departments, branches, locations, or cost centers independently
          of projects.
        </p>
        <ErrorNotice error={tags.error || addTag.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!tagName.trim()) return;
            addTag.mutate();
          }}
          className="form-grid"
          style={{ alignItems: "end", marginBottom: "12px" }}
        >
          <Field label="Category">
            <select
              value={tagCategory}
              onChange={(e) => setTagCategory(e.target.value)}
            >
              <option value="department">Department</option>
              <option value="branch">Branch / City</option>
              <option value="class">Class</option>
              <option value="channel">Sales channel</option>
            </select>
          </Field>
          <Field label="Tag name">
            <input
              value={tagName}
              onChange={(e) => setTagName(e.target.value)}
              placeholder="e.g. Lahore HQ, Karachi Warehouse, Retail"
              required
            />
          </Field>
          <Button type="submit" busy={addTag.isPending}>
            <Plus size={14} /> Add tag
          </Button>
        </form>
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          {tagList.map((t) => (
            <Badge key={t.id} tone="neutral">
              {t.category}: {t.name}
            </Badge>
          ))}
        </div>
      </section>
    </>
  );
}
