import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, Package, Plus, ShoppingCart } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  PageHeading,
  Table,
  money,
  plural,
} from "../components/ui";
import { useBusiness } from "./context";

type TraderSku = {
  id: string;
  sku: string;
  name: string;
  warehouse_location: string;
  costing_method: string;
  currency: string;
  quantity_on_hand: string;
  unit_cost: string;
  total_valuation: string;
  reorder_point: string;
  reorder_quantity: string;
  preferred_supplier_name: string | null;
  sku_barcode: string | null;
  low_stock: boolean;
  stock_state: "healthy" | "low_stock" | "out_of_stock";
};

type InventorySummary = {
  currency: string;
  sku_count: number;
  total_units: string;
  total_valuation: string;
  low_stock_count: number;
  out_of_stock_count: number;
  low_stock_skus: string[];
  items: TraderSku[];
};

export function Inventory() {
  const b = useBusiness();
  const [addOpen, setAddOpen] = useState(false);
  const [adjustTarget, setAdjustTarget] = useState<TraderSku | null>(null);
  const [notice, setNotice] = useState("");

  const summary = useQuery({
    queryKey: [...keys.business(b.id), "trader-inventory-summary"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/inventory/summary", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<InventorySummary>,
  });

  const suppliers = useQuery({
    queryKey: [...keys.business(b.id), "parties"],
    enabled: addOpen,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/parties", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 200 } },
        }),
      ),
  });

  const refresh = () => {
    void queryClient.invalidateQueries({
      queryKey: [...keys.business(b.id), "trader-inventory-summary"],
    });
  };

  const createItem = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/inventory/items", {
          params: { path: { business_id: b.id } },
          body: {
            sku: String(fd.get("sku") || "").trim(),
            name: String(fd.get("name") || "").trim(),
            warehouse_location: String(fd.get("warehouse_location") || "MAIN"),
            costing_method: (fd.get("costing_method") === "WEIGHTED_AVERAGE"
              ? "WEIGHTED_AVERAGE"
              : "FIFO") as "FIFO" | "WEIGHTED_AVERAGE",
            initial_quantity: Number(fd.get("initial_quantity") || 0),
            initial_unit_cost: Number(fd.get("initial_unit_cost") || 0),
            reorder_point: Number(fd.get("reorder_point") || 0),
            reorder_quantity: Number(fd.get("reorder_quantity") || 0),
            preferred_supplier_id:
              String(fd.get("preferred_supplier_id") || "") || null,
            sku_barcode: String(fd.get("sku_barcode") || "") || null,
          },
        }),
      );
    },
    onSuccess: () => {
      setAddOpen(false);
      setNotice("Inventory SKU added.");
      refresh();
    },
  });

  const adjustStock = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST(
          "/api/v1/businesses/{business_id}/inventory/items/{item_id}/adjust",
          {
            params: { path: { business_id: b.id, item_id: adjustTarget!.id } },
            body: {
              direction: (fd.get("direction") === "OUT" ? "OUT" : "IN") as
                "IN" | "OUT",
              quantity: Number(fd.get("quantity") || 1),
              unit_cost: fd.get("unit_cost")
                ? Number(fd.get("unit_cost"))
                : null,
              note: String(fd.get("note") || "Stock adjustment"),
            },
          },
        ),
      );
    },
    onSuccess: () => {
      setAdjustTarget(null);
      setNotice("Stock quantity updated.");
      refresh();
    },
  });

  const reorderPo = useMutation({
    mutationFn: (item: TraderSku) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/inventory/items/{item_id}/draft-reorder-po",
          {
            params: { path: { business_id: b.id, item_id: item.id } },
            body: { notes: "Auto-created from low-stock alert" },
          },
        ),
      ),
    onSuccess: () => {
      setNotice(
        "Draft reorder Purchase Order created. Open Purchase orders to approve.",
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "purchase-orders"],
      });
      refresh();
    },
  });

  const data = summary.data;
  const items = data?.items ?? [];
  const supplierList = (suppliers.data?.items ?? []).filter(
    (p) => p.active && p.roles.includes("supplier"),
  );

  return (
    <>
      <PageHeading
        eyebrow="TRADER INVENTORY"
        title="Inventory & low-stock alerts"
        description="Track on-hand units, FIFO valuation, reorder points, and draft supplier purchase orders in one click."
        actions={
          <Button
            type="button"
            data-help-id="inventory-add-btn"
            onClick={() => setAddOpen(true)}
          >
            <Plus size={16} /> Add SKU
          </Button>
        }
      />
      <ErrorNotice error={summary.error || suppliers.error || reorderPo.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {data && (
        <section className="kpi-grid" style={{ marginBottom: "16px" }}>
          <div className="kpi-card">
            <small>Active SKUs</small>
            <strong>{data.sku_count}</strong>
          </div>
          <div className="kpi-card">
            <small>Total units on hand</small>
            <strong>{data.total_units}</strong>
          </div>
          <div className="kpi-card">
            <small>Total inventory valuation</small>
            <strong>{money(data.total_valuation, data.currency)}</strong>
          </div>
          <div className="kpi-card">
            <small>Low / out-of-stock alerts</small>
            <strong>
              <Badge tone={data.low_stock_count > 0 ? "danger" : "good"}>
                {plural(data.low_stock_count, "item")}
              </Badge>
            </strong>
          </div>
        </section>
      )}

      {data && data.low_stock_count > 0 && (
        <section
          className="panel"
          style={{ borderLeft: "4px solid var(--warning, #d97706)" }}
        >
          <p
            style={{
              margin: 0,
              display: "flex",
              alignItems: "center",
              gap: "8px",
            }}
          >
            <AlertTriangle size={18} />
            <strong>Low-stock alert:</strong> {data.low_stock_skus.join(", ")}{" "}
            need replenishment. Click Draft reorder PO on any flagged row.
          </p>
        </section>
      )}

      <section className="panel" data-help-id="inventory-panel">
        {summary.isPending ? (
          <Loading />
        ) : items.length === 0 ? (
          <Empty title="No inventory items yet">
            Add your first product SKU with a reorder point to monitor stock and
            valuation.
          </Empty>
        ) : (
          <Table
            caption="Trader inventory items"
            rows={items}
            rowKey={(i) => i.id}
            columns={[
              {
                label: "SKU",
                render: (i) => (
                  <div>
                    <strong>{i.sku}</strong>
                    {i.sku_barcode && (
                      <div>
                        <small className="muted">{i.sku_barcode}</small>
                      </div>
                    )}
                  </div>
                ),
              },
              { label: "Product", render: (i) => i.name },
              { label: "Warehouse", render: (i) => i.warehouse_location },
              {
                label: "On hand",
                align: "right",
                render: (i) => <strong>{i.quantity_on_hand}</strong>,
              },
              {
                label: "Reorder at",
                align: "right",
                render: (i) => i.reorder_point,
              },
              {
                label: "Unit cost",
                align: "right",
                render: (i) => money(i.unit_cost, i.currency || b.currency),
              },
              {
                label: "Valuation",
                align: "right",
                render: (i) =>
                  money(i.total_valuation, i.currency || b.currency),
              },
              {
                label: "Status",
                render: (i) => (
                  <Badge
                    tone={
                      i.stock_state === "out_of_stock"
                        ? "danger"
                        : i.stock_state === "low_stock"
                          ? "warning"
                          : "good"
                    }
                  >
                    {i.stock_state === "out_of_stock"
                      ? "Out of stock"
                      : i.stock_state === "low_stock"
                        ? "Low stock"
                        : "Healthy"}
                  </Badge>
                ),
              },
              {
                label: "Actions",
                render: (i) => (
                  <div
                    style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}
                  >
                    <Button
                      variant="ghost"
                      type="button"
                      onClick={() => setAdjustTarget(i)}
                    >
                      <Package size={14} /> Adjust
                    </Button>
                    {i.low_stock && (
                      <Button
                        variant="secondary"
                        type="button"
                        busy={reorderPo.isPending}
                        onClick={() => reorderPo.mutate(i)}
                      >
                        <ShoppingCart size={14} /> Reorder PO
                      </Button>
                    )}
                  </div>
                ),
              },
            ]}
          />
        )}
      </section>

      <Modal
        open={addOpen}
        title="Add inventory SKU"
        description="Track quantities, FIFO unit cost, and low-stock thresholds."
        onClose={() => setAddOpen(false)}
      >
        <ErrorNotice error={createItem.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            createItem.mutate(e.currentTarget);
          }}
        >
          <div className="form-grid">
            <Field label="SKU code">
              <input name="sku" required placeholder="USB-DOCK-01" />
            </Field>
            <Field label="Product name">
              <input name="name" required placeholder="USB-C Docking Station" />
            </Field>
            <Field label="Warehouse">
              <input name="warehouse_location" defaultValue="MAIN" required />
            </Field>
            <Field label="Costing method">
              <select name="costing_method" defaultValue="FIFO">
                <option value="FIFO">FIFO</option>
                <option value="WEIGHTED_AVERAGE">Weighted average</option>
              </select>
            </Field>
            <Field label="Initial quantity">
              <input
                type="number"
                step="0.01"
                name="initial_quantity"
                defaultValue="0"
              />
            </Field>
            <Field label={`Unit cost (${b.currency})`}>
              <input
                type="number"
                step="0.01"
                name="initial_unit_cost"
                defaultValue="0"
              />
            </Field>
            <Field label="Reorder point (low-stock trigger)">
              <input
                type="number"
                step="0.01"
                name="reorder_point"
                defaultValue="5"
              />
            </Field>
            <Field label="Default reorder quantity">
              <input
                type="number"
                step="0.01"
                name="reorder_quantity"
                defaultValue="20"
              />
            </Field>
            <Field label="Preferred supplier">
              <select name="preferred_supplier_id">
                <option value="">None</option>
                {supplierList.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Barcode / EAN">
              <input name="sku_barcode" placeholder="Optional barcode" />
            </Field>
          </div>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setAddOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" busy={createItem.isPending}>
              Save SKU
            </Button>
          </div>
        </form>
      </Modal>

      <Modal
        open={!!adjustTarget}
        title={`Adjust stock: ${adjustTarget?.sku ?? ""}`}
        description="Record a quick stock receipt (IN) or stock issue/shrinkage (OUT)."
        onClose={() => setAdjustTarget(null)}
      >
        <ErrorNotice error={adjustStock.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            adjustStock.mutate(e.currentTarget);
          }}
        >
          <div className="form-grid">
            <Field label="Direction">
              <select name="direction" defaultValue="IN">
                <option value="IN">Stock IN (receive)</option>
                <option value="OUT">Stock OUT (dispatch / adjust)</option>
              </select>
            </Field>
            <Field label="Quantity">
              <input
                type="number"
                step="0.01"
                min="0.01"
                name="quantity"
                required
              />
            </Field>
            <Field label="Unit cost (optional)">
              <input
                type="number"
                step="0.01"
                name="unit_cost"
                defaultValue={adjustTarget?.unit_cost ?? ""}
              />
            </Field>
            <Field label="Note">
              <input name="note" defaultValue="Stock count adjustment" />
            </Field>
          </div>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setAdjustTarget(null)}
            >
              Cancel
            </Button>
            <Button type="submit" busy={adjustStock.isPending}>
              Apply adjustment
            </Button>
          </div>
        </form>
      </Modal>
    </>
  );
}
