import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Download, FileSpreadsheet, Play } from "lucide-react";
import { api, result } from "../api/runtime";
import { Badge, Button, ErrorNotice, Field, plural } from "../components/ui";
import { useBusiness } from "./context";

type PayrollRegime = "pakistan" | "uae_wps" | "ksa_gosi" | "generic";

type ParsedPayroll = {
  provider: string;
  employee_rows: number;
  balanced: boolean;
  totals: Record<string, string>;
  journal_lines: { account: string; debit: string; credit: string }[];
};

export function RegionalPayrollCard() {
  const b = useBusiness();
  const [regime, setRegime] = useState<PayrollRegime>("pakistan");
  const [csvText, setCsvText] = useState("");
  const [parsed, setParsed] = useState<ParsedPayroll | null>(null);

  const downloadTemplate = useMutation({
    mutationFn: async () => {
      const blob = await result(
        api.GET(
          "/api/v1/businesses/{business_id}/connectors/payroll/templates/{regime}",
          {
            params: { path: { business_id: b.id, regime } },
            parseAs: "blob",
          },
        ),
      );
      const url = URL.createObjectURL(blob as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `payroll-template-${regime}.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });

  const parseCsv = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/connectors/payroll/parse", {
          params: { path: { business_id: b.id } },
          body: { provider: regime, csv_text: csvText },
        }),
      ) as Promise<ParsedPayroll>,
    onSuccess: (res) => setParsed(res),
  });

  const parseFile = useMutation({
    mutationFn: async (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/connectors/payroll/parse-file",
          {
            params: {
              path: { business_id: b.id },
              query: { provider: regime },
            },
            body: fd as unknown as { file: string },
          },
        ),
      )) as ParsedPayroll;
    },
    onSuccess: (res) => setParsed(res),
  });

  return (
    <section className="panel" style={{ marginTop: "16px" }}>
      <h2>Pakistan & GCC Payroll Sheet Importer (CSV / .SIF / Excel .XLSX)</h2>
      <p className="muted">
        Generate balanced payroll journals for Pakistan (FBR Sec 149, EOBI,
        PESSI/SESSI, Provident Fund, Gratuity), UAE WPS (.SIF or CSV + EOSB),
        and KSA GOSI (Saudi/Expat split + EOSB).
      </p>
      <ErrorNotice
        error={downloadTemplate.error || parseCsv.error || parseFile.error}
      />
      <div
        className="form-grid"
        style={{ alignItems: "end", marginBottom: "12px" }}
      >
        <Field label="Payroll template regime">
          <select
            value={regime}
            onChange={(e) => setRegime(e.target.value as PayrollRegime)}
          >
            <option value="pakistan">
              Pakistan (FBR Sec 149 / EOBI / PESSI / PF / Gratuity)
            </option>
            <option value="uae_wps">UAE WPS (.SIF or CSV + EOSB)</option>
            <option value="ksa_gosi">KSA GOSI (Saudi/Expat + EOSB)</option>
            <option value="generic">Generic / US Payroll CSV</option>
          </select>
        </Field>
        <Button
          type="button"
          variant="secondary"
          busy={downloadTemplate.isPending}
          onClick={() => downloadTemplate.mutate()}
        >
          <Download size={14} /> Download sample template
        </Button>
        <Field label="Upload .csv, .sif, or .xlsx">
          <input
            type="file"
            accept=".csv,.sif,.xlsx,.txt"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) parseFile.mutate(file);
            }}
          />
        </Field>
      </div>
      <Field label="Or paste CSV / UAE WPS .SIF rows">
        <textarea
          rows={4}
          value={csvText}
          onChange={(e) => setCsvText(e.target.value)}
          placeholder="Paste payroll CSV or UAE WPS EDR rows…"
        />
      </Field>
      <div style={{ marginTop: "8px" }}>
        <Button
          type="button"
          disabled={!csvText.trim()}
          busy={parseCsv.isPending}
          onClick={() => parseCsv.mutate()}
        >
          <Play size={14} /> Preview balanced payroll journal
        </Button>
      </div>
      {parsed && (
        <div style={{ marginTop: "14px" }}>
          <p>
            <FileSpreadsheet size={15} />{" "}
            <strong>
              {plural(parsed.employee_rows, "employee row")} · Debits{" "}
              {parsed.totals.total_debits} / Credits{" "}
              {parsed.totals.total_credits}
            </strong>{" "}
            <Badge tone={parsed.balanced ? "good" : "danger"}>
              {parsed.balanced ? "Balanced" : "Out of balance"}
            </Badge>
          </p>
          <div className="table-scroll">
            <table className="data-table">
              <caption className="sr-only">
                Previewed payroll journal lines
              </caption>
              <thead>
                <tr>
                  <th scope="col">Account</th>
                  <th scope="col" className="num">
                    Debit
                  </th>
                  <th scope="col" className="num">
                    Credit
                  </th>
                </tr>
              </thead>
              <tbody>
                {parsed.journal_lines.map((ln, idx) => (
                  <tr key={`${ln.account}-${idx}`}>
                    <td>{ln.account}</td>
                    <td className="num">{ln.debit}</td>
                    <td className="num">{ln.credit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
