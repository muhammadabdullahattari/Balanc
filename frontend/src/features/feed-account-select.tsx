import { useQuery } from "@tanstack/react-query";
import { api, keys, result } from "../api/runtime";
import { ErrorNotice, Field } from "../components/ui";
import { useBusiness } from "./context";

/** The bank or card account that imported transactions are saved to. */
export function FeedAccountSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (accountId: string) => void;
}) {
  const b = useBusiness();
  const accounts = useQuery({
    queryKey: [...keys.business(b.id), "accounts"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/accounts", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 200 } },
        }),
      ),
  });
  const eligible = (accounts.data?.items ?? []).filter(
    (a) =>
      a.active && !a.control && (a.kind === "asset" || a.kind === "liability"),
  );
  return (
    <>
      <Field label="Import into account">
        <select value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">
            {accounts.isPending
              ? "Loading accounts…"
              : "Choose a bank or card account"}
          </option>
          {eligible.map((a) => (
            <option key={a.id} value={a.id}>
              {a.code} · {a.name}
            </option>
          ))}
        </select>
      </Field>
      <ErrorNotice error={accounts.error} retry={() => accounts.refetch()} />
    </>
  );
}
