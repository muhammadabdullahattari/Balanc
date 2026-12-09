import { useQuery } from "@tanstack/react-query";
import { api, keys, result } from "../api/runtime";

export interface WorkspaceCapabilities {
  hosted: boolean;
  ai_enabled: boolean;
  email_delivery: boolean;
  whatsapp_delivery: boolean;
  bank_feed_sync: boolean;
  connector_bank_feed_sync: boolean;
  ecommerce_sync: boolean;
  cloud_drive_sync: boolean;
  supplier_portal_sync: boolean;
  online_migration: boolean;
  disaster_recovery_drill: boolean;
}

const SAFE_CLOSED_DEFAULTS: WorkspaceCapabilities = {
  hosted: true,
  ai_enabled: false,
  email_delivery: false,
  whatsapp_delivery: false,
  bank_feed_sync: false,
  connector_bank_feed_sync: false,
  ecommerce_sync: false,
  cloud_drive_sync: false,
  supplier_portal_sync: false,
  online_migration: false,
  disaster_recovery_drill: false,
};

/**
 * Query server-reported feature availability for the active workspace.
 * Defaults closed (`false`) while loading or on error so guarded hosted
 * operations cannot be clicked in a race window.
 */
export function useWorkspaceCapabilities(businessId: string) {
  const query = useQuery({
    queryKey: [...keys.business(businessId), "capabilities"],
    enabled: Boolean(businessId),
    staleTime: 60_000,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/capabilities", {
          signal,
          params: { path: { business_id: businessId } },
        }),
      ) as unknown as Promise<WorkspaceCapabilities>,
  });

  const caps: WorkspaceCapabilities =
    query.data && !query.isError ? query.data : SAFE_CLOSED_DEFAULTS;

  return {
    ...query,
    capabilities: caps,
    isAllowed: (
      op:
        | "bank_feed_sync"
        | "connector_bank_feed_sync"
        | "ecommerce_sync"
        | "cloud_drive_sync"
        | "supplier_portal_sync"
        | "online_migration"
        | "disaster_recovery_drill",
    ) => Boolean(!query.isPending && !query.isError && caps[op]),
  };
}
