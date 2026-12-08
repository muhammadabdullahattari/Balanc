"""Collaboration Inside the Books: Threaded comments, @mentions, and email notifications."""

from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import DB, Identity, Principal
from ledgerpilot.identity.mail import enqueue_workspace_email
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

ResourceKind = Literal["journal", "trade_document", "bank_transaction", "evidence", "estimate"]

router = APIRouter(prefix="/businesses/{business_id}/comments", tags=["collaboration"])

_MENTION_RE = re.compile(r"@([A-Za-z0-9._%+\-]+(?:@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})?)")


class CommentCreate(Schema):
    resource_kind: ResourceKind
    resource_id: UUID
    body: str = Field(min_length=1, max_length=4000)
    parent_id: UUID | None = None


class CommentResolveInput(Schema):
    resolved: bool = True


def extract_mentions(body: str) -> list[str]:
    """Extract normalized @email or @handle tokens from comment body."""
    seen: list[str] = []
    for match in _MENTION_RE.finditer(body):
        tok = match.group(1).strip().lower()
        if tok and tok not in seen:
            seen.append(tok)
    return seen


def resolve_mentioned_members(
    db: Session,
    bid: UUID,
    tokens: list[str],
) -> list[dict[str, Any]]:
    if not tokens:
        return []
    members = (
        db.execute(
            text(
                """
                SELECT m.user_id, u.email
                FROM app.memberships m
                JOIN app.users u ON u.id = m.user_id
                WHERE m.business_id = :bid AND m.active = true AND NOT u.suspended
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for m in members:
        email = str(m["email"]).strip().lower()
        local_part = email.split("@")[0]
        if any(tok in (email, local_part) for tok in tokens):
            uid = str(m["user_id"])
            if uid not in seen_ids:
                seen_ids.add(uid)
                matched.append({"user_id": UUID(uid), "email": str(m["email"])})
    return matched


def list_comments(
    db: Session,
    bid: UUID,
    *,
    resource_kind: ResourceKind,
    resource_id: UUID,
) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT c.id, c.resource_kind, c.resource_id, c.parent_id, c.author_id,
                       u.email AS author_email, c.body, c.mentioned_user_ids,
                       c.resolved_at, c.resolved_by, c.created_at
                FROM app.transaction_comments c
                LEFT JOIN app.users u ON u.id = c.author_id
                WHERE c.business_id = :bid
                  AND c.resource_kind = :rk
                  AND c.resource_id = :rid
                ORDER BY c.created_at ASC
                LIMIT 200
                """
            ),
            {"bid": bid, "rk": resource_kind, "rid": resource_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "resource_kind": str(r["resource_kind"]),
            "resource_id": str(r["resource_id"]),
            "parent_id": str(r["parent_id"]) if r["parent_id"] else None,
            "author_id": str(r["author_id"]),
            "author_email": str(r["author_email"] or ""),
            "body": str(r["body"]),
            "mentioned_user_ids": [str(x) for x in (r["mentioned_user_ids"] or [])],
            "resolved": r["resolved_at"] is not None,
            "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
            "resolved_by": str(r["resolved_by"]) if r["resolved_by"] else None,
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


def create_comment(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    data: CommentCreate,
) -> dict[str, Any]:
    authorize(db, who, bid)
    business = get_business(db, bid)
    tokens = extract_mentions(data.body)
    mentioned = resolve_mentioned_members(db, bid, tokens)
    mentioned_ids = [m["user_id"] for m in mentioned]

    if data.parent_id is not None:
        parent_exists = db.scalar(
            text("SELECT 1 FROM app.transaction_comments WHERE business_id = :bid AND id = :pid"),
            {"bid": bid, "pid": data.parent_id},
        )
        if not parent_exists:
            raise DomainError("ERR_NOT_FOUND", "Parent comment not found.", 404)

    cid = uuid4()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.transaction_comments (
                    id, business_id, resource_kind, resource_id, parent_id,
                    author_id, body, mentioned_user_ids
                ) VALUES (
                    :id, :bid, :rk, :rid, :pid,
                    :uid, :body, CAST(:mids AS uuid[])
                )
                RETURNING id, resource_kind, resource_id, parent_id, author_id,
                          body, mentioned_user_ids, resolved_at, resolved_by, created_at
                """
            ),
            {
                "id": cid,
                "bid": bid,
                "rk": data.resource_kind,
                "rid": data.resource_id,
                "pid": data.parent_id,
                "uid": who.user.id,
                "body": data.body.strip(),
                "mids": [str(x) for x in mentioned_ids],
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "comment.created", bid, cid)

    notified = 0
    for target in mentioned:
        if target["user_id"] == who.user.id:
            continue
        ok, _prov, _errs, _jid = enqueue_workspace_email(
            db,
            settings,
            business_id=bid,
            actor_id=who.user.id,
            recipient=target["email"],
            subject=(
                f"[{business.name}] {who.user.email} mentioned you on a "
                f"{data.resource_kind.replace('_', ' ')}"
            ),
            body_text=(
                f"{who.user.email} mentioned you inside {business.name}:\n\n"
                f"{data.body.strip()}\n\n"
                f"Record: {data.resource_kind} ({data.resource_id})"
            ),
            tag="comment_mention",
            idempotency_key=f"mention:{cid}:{target['user_id']}",
            prefer_sync=True,
        )
        if ok:
            notified += 1

    return {
        "id": str(row["id"]),
        "resource_kind": str(row["resource_kind"]),
        "resource_id": str(row["resource_id"]),
        "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
        "author_id": str(row["author_id"]),
        "author_email": who.user.email,
        "body": str(row["body"]),
        "mentioned_user_ids": [str(x) for x in (row["mentioned_user_ids"] or [])],
        "notified_mentions": notified,
        "resolved": False,
        "resolved_at": None,
        "resolved_by": None,
        "created_at": row["created_at"].isoformat(),
    }


@router.get("")
def get_comments_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
    resource_kind: ResourceKind,
    resource_id: UUID,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = list_comments(db, business_id, resource_kind=resource_kind, resource_id=resource_id)
    open_count = sum(1 for i in items if not i["resolved"])
    return {"items": items, "count": len(items), "open_count": open_count}


@router.post("", status_code=201)
def post_comment_endpoint(
    business_id: UUID,
    data: CommentCreate,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return create_comment(db, request.app.state.settings, identity, business_id, data)


@router.patch("/{comment_id}/resolve")
def resolve_comment_endpoint(
    business_id: UUID,
    comment_id: UUID,
    data: CommentResolveInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    row = (
        db.execute(
            text(
                """
                UPDATE app.transaction_comments
                SET resolved_at = CASE WHEN :res THEN now() ELSE NULL END,
                    resolved_by = CASE WHEN :res THEN :uid ELSE NULL END
                WHERE business_id = :bid AND id = :cid
                RETURNING id, resolved_at, resolved_by
                """
            ),
            {"bid": business_id, "cid": comment_id, "res": data.resolved, "uid": identity.user.id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Comment not found.", 404)
    record(
        db,
        identity.user.id,
        "comment.resolved" if data.resolved else "comment.reopened",
        business_id,
        comment_id,
    )
    return {
        "id": str(row["id"]),
        "resolved": row["resolved_at"] is not None,
        "resolved_at": row["resolved_at"].isoformat() if row["resolved_at"] else None,
        "resolved_by": str(row["resolved_by"]) if row["resolved_by"] else None,
    }
