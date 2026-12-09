import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { MessageSquare, CheckCircle2, RotateCcw } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import { useBusiness } from "../features/context";
import { Badge, Button, ErrorNotice, Modal } from "./ui";

export type CommentResourceKind =
  "journal" | "trade_document" | "bank_transaction" | "evidence" | "estimate";

type CommentItem = {
  id: string;
  body: string;
  author_email: string;
  created_at: string;
  resolved: boolean;
  mentioned_user_ids: string[];
};

export function CommentThreadDrawer({
  resourceKind,
  resourceId,
  title = "Comments & mentions",
}: {
  resourceKind: CommentResourceKind;
  resourceId: string;
  title?: string;
}) {
  const b = useBusiness();
  const [open, setOpen] = useState(false);
  const [body, setBody] = useState("");
  const qKey = [
    ...keys.business(b.id),
    "comments",
    resourceKind,
    resourceId,
  ] as const;

  const comments = useQuery({
    queryKey: qKey,
    enabled: open,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/comments", {
          signal,
          params: {
            path: { business_id: b.id },
            query: { resource_kind: resourceKind, resource_id: resourceId },
          },
        }),
      ) as Promise<{ items: CommentItem[]; count: number; open_count: number }>,
  });

  const members = useQuery({
    queryKey: [...keys.business(b.id), "members"],
    enabled: open,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/memberships", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ),
  });

  const postComment = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/comments", {
          params: { path: { business_id: b.id } },
          body: {
            resource_kind: resourceKind,
            resource_id: resourceId,
            body: body.trim(),
          },
        }),
      ),
    onSuccess: () => {
      setBody("");
      void queryClient.invalidateQueries({ queryKey: qKey });
    },
  });

  const toggleResolve = useMutation({
    mutationFn: ({ id, resolved }: { id: string; resolved: boolean }) =>
      result(
        api.PATCH(
          "/api/v1/businesses/{business_id}/comments/{comment_id}/resolve",
          {
            params: { path: { business_id: b.id, comment_id: id } },
            body: { resolved },
          },
        ),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qKey });
    },
  });

  const items = comments.data?.items ?? [];
  const openCount = comments.data?.open_count ?? 0;
  const memberEmails = (members.data?.items ?? [])
    .map((m) => m.email)
    .filter((e): e is string => Boolean(e));

  return (
    <>
      <Button
        variant="ghost"
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Open comments"
      >
        <MessageSquare size={15} />
        Comments
        {openCount > 0 && <Badge tone="warning">{openCount}</Badge>}
      </Button>
      <Modal
        open={open}
        title={title}
        description="Discuss this record with your team. Use @email to notify a teammate."
        onClose={() => setOpen(false)}
      >
        <ErrorNotice
          error={comments.error || postComment.error || toggleResolve.error}
        />
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "10px",
            maxHeight: "320px",
            overflowY: "auto",
            marginBottom: "12px",
          }}
        >
          {items.length === 0 ? (
            <p className="muted">
              No comments yet. Add a note or tag a colleague with @email.
            </p>
          ) : (
            items.map((c) => (
              <div
                key={c.id}
                style={{
                  border: "1px solid var(--border)",
                  borderRadius: "8px",
                  padding: "10px 12px",
                  opacity: c.resolved ? 0.65 : 1,
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: "8px",
                    marginBottom: "4px",
                  }}
                >
                  <strong style={{ fontSize: "0.85rem" }}>
                    {c.author_email || "Team member"}
                  </strong>
                  <div
                    style={{
                      display: "flex",
                      gap: "6px",
                      alignItems: "center",
                    }}
                  >
                    {c.resolved && <Badge tone="good">Resolved</Badge>}
                    <Button
                      variant="ghost"
                      type="button"
                      onClick={() =>
                        toggleResolve.mutate({
                          id: c.id,
                          resolved: !c.resolved,
                        })
                      }
                    >
                      {c.resolved ? (
                        <>
                          <RotateCcw size={13} /> Reopen
                        </>
                      ) : (
                        <>
                          <CheckCircle2 size={13} /> Resolve
                        </>
                      )}
                    </Button>
                  </div>
                </div>
                <p style={{ margin: 0, whiteSpace: "pre-wrap" }}>{c.body}</p>
              </div>
            ))
          )}
        </div>
        {memberEmails.length > 0 && (
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: "6px",
              marginBottom: "8px",
            }}
          >
            <small className="muted">Mention:</small>
            {memberEmails.slice(0, 6).map((email) => (
              <button
                key={email}
                type="button"
                className="button ghost"
                style={{ fontSize: "0.75rem", padding: "2px 6px" }}
                onClick={() =>
                  setBody(
                    (prev) =>
                      `${prev}${prev && !prev.endsWith(" ") ? " " : ""}@${email} `,
                  )
                }
              >
                @{email.split("@")[0]}
              </button>
            ))}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!body.trim()) return;
            postComment.mutate();
          }}
          style={{ display: "flex", flexDirection: "column", gap: "8px" }}
        >
          <textarea
            aria-label="Comment message"
            rows={3}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder="Write a comment or @mention a teammate…"
            required
          />
          <div className="modal-actions">
            <Button type="submit" busy={postComment.isPending}>
              Post comment
            </Button>
          </div>
        </form>
      </Modal>
    </>
  );
}
