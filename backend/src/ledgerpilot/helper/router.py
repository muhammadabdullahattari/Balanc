"""FastAPI router for Pilo — LedgerPilot's read-only animated app guide."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ledgerpilot.ai.adapter import GroqModelAdapter
from ledgerpilot.ai.form_drafts import mask_private
from ledgerpilot.helper.knowledge import (
    HelpArticle,
    search_help,
    suggestions_for_route,
)
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared.containment import is_hosted, operation_allowed
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize

router = APIRouter(tags=["helper"])

_RATE_LIMIT_MAX = 30
_RATE_LIMIT_WINDOW_SECONDS = 3600.0
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = {}

HelperMood = Literal["happy", "talking", "confused"]
HelperLocale = Literal["en", "ur", "ur-Latn"]


class HelperLinkOut(BaseModel):
    label: str
    route: str


class HelperTourStepOut(BaseModel):
    target: str
    route: str
    title: str
    body: str


class HelperSuggestionsOut(BaseModel):
    route: str
    suggestions: list[str]
    quick_tour: list[HelperTourStepOut] = Field(default_factory=list)


class HelperAskIn(BaseModel):
    question: str = Field(min_length=2, max_length=600)
    current_route: str = Field(default="/", max_length=160)
    locale: HelperLocale = "en"


class HelperAskOut(BaseModel):
    answer: str
    steps: list[str] = Field(default_factory=list)
    links: list[HelperLinkOut] = Field(default_factory=list)
    tour: list[HelperTourStepOut] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    mood: HelperMood = "talking"
    grounded: bool = True
    used_llm: bool = False


def _enforce_rate_limit(actor_key: str) -> None:
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = _RATE_BUCKETS.setdefault(actor_key, deque())
        cutoff = now - _RATE_LIMIT_WINDOW_SECONDS
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT_MAX:
            raise DomainError(
                "ERR_RATE_LIMIT",
                "You've asked Pilo a lot of questions this hour. Please wait a bit and try again.",
                429,
            )
        bucket.append(now)


def _article_hosted_note(article: HelpArticle, request: Request) -> str | None:
    if not article.hosted_guard or not article.hosted_note:
        return None
    settings = request.app.state.settings
    if is_hosted(settings) and not operation_allowed(settings, article.hosted_guard):  # type: ignore[arg-type]
        return article.hosted_note
    return None


@router.get(
    "/businesses/{business_id}/helper/suggestions",
    response_model=HelperSuggestionsOut,
)
def get_helper_suggestions(
    business_id: UUID,
    identity: Identity,
    db: DB,
    route: str = Query(default="/", max_length=160),
) -> HelperSuggestionsOut:
    """Return contextual starter questions and an optional quick tour for the current page."""
    authorize(
        db, identity, business_id, {"owner", "accountant", "bookkeeper", "reviewer", "viewer"}
    )
    clean_route = (route or "/").split("?")[0].rstrip("/") or "/"
    ranked = search_help("this page", current_route=clean_route, limit=1)
    quick_tour: list[HelperTourStepOut] = []
    if ranked and ranked[0][0].route.rstrip("/") == clean_route and ranked[0][0].tour:
        quick_tour = [
            HelperTourStepOut(
                target=s.target,
                route=s.route,
                title=s.title,
                body=s.body,
            )
            for s in ranked[0][0].tour
        ]
    return HelperSuggestionsOut(
        route=clean_route,
        suggestions=suggestions_for_route(clean_route),
        quick_tour=quick_tour,
    )


@router.post(
    "/businesses/{business_id}/helper/ask",
    response_model=HelperAskOut,
)
def ask_helper(
    business_id: UUID,
    body: HelperAskIn,
    request: Request,
    identity: Identity,
    db: DB,
) -> HelperAskOut:
    """Answer an app-usage question grounded strictly in LedgerPilot's Help Knowledge Base."""
    membership = authorize(
        db,
        identity,
        business_id,
        {"owner", "accountant", "bookkeeper", "reviewer", "viewer"},
    )
    _enforce_rate_limit(f"{business_id}:{identity.user.id}")

    question_clean = " ".join(body.question.split()).strip()
    masked_question, _ = mask_private(question_clean)
    ranked = search_help(masked_question, current_route=body.current_route, limit=3)

    if not ranked or ranked[0][1] < 1.2:
        fallback_answer = (
            "I couldn't find an exact help guide for that question yet. "
            "Try asking about invoices, bills, bank imports, supplier payments, "
            "refunds, reports, tax returns, WhatsApp reminders, or month-end close — "
            "or press Ctrl+K to jump directly to any page."
        )
        return HelperAskOut(
            answer=fallback_answer,
            steps=[
                "Press Ctrl+K (or click Jump to…) to search every page in LedgerPilot.",
                "Pick one of the suggested questions below to see a step-by-step guide.",
            ],
            links=[
                HelperLinkOut(label="Open Overview", route="/"),
                HelperLinkOut(label="Open Settings", route="/settings"),
            ],
            tour=[],
            sources=[],
            mood="confused",
            grounded=False,
            used_llm=False,
        )

    primary = ranked[0][0]
    hosted_note = _article_hosted_note(primary, request)
    base_answer = primary.summary
    if hosted_note:
        base_answer = f"{base_answer} {hosted_note}"

    steps = list(primary.steps)
    links = [HelperLinkOut(label=lk.label, route=lk.route) for lk in primary.links]
    if not links:
        links = [HelperLinkOut(label=f"Open {primary.title}", route=primary.route)]
    tour = [
        HelperTourStepOut(target=s.target, route=s.route, title=s.title, body=s.body)
        for s in primary.tour
    ]
    sources = [art.title for art, _ in ranked]

    context_blocks: list[str] = []
    for art, _ in ranked:
        note = _article_hosted_note(art, request)
        block = (
            f"### {art.title} (route: {art.route})\n"
            f"Summary: {art.summary}\n"
            f"Steps:\n" + "\n".join(f"- {s}" for s in art.steps)
        )
        if note:
            block += f"\nHosted limitation: {note}"
        context_blocks.append(block)

    locale_instruction = {
        "en": "Respond in clear, friendly, concise English (2-4 sentences).",
        "ur": "Respond in clear, friendly, concise Urdu script (اردو) in 2-4 sentences.",
        "ur-Latn": "Respond in clear, friendly, concise Roman Urdu in 2-4 sentences.",
    }[body.locale]

    system_prompt = (
        "You are Pilo, LedgerPilot's friendly, concise in-app guide owl. "
        "Answer ONLY using the provided LedgerPilot help documentation below. "
        "Never invent features, buttons, or routes that are not in the documentation. "
        "Never claim to modify books, post entries, or access live financial numbers. "
        f"{locale_instruction} "
        'Return JSON with a single key: {"answer": "..."}.'
    )
    user_prompt = (
        f"User role: {membership.role}\n"
        f"Current page route: {body.current_route}\n"
        f"User question: {masked_question}\n\n"
        f"Help documentation:\n" + "\n\n".join(context_blocks)
    )

    adapter = GroqModelAdapter(request.app.state.settings)
    gen = adapter.generate_structured(
        feature_id="helper_pilo",
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        fallback_payload={"answer": base_answer},
        text_fields=frozenset({"answer"}),
    )
    final_answer = str(gen.structured.get("answer") or base_answer).strip() or base_answer
    used_llm = not gen.fallback_used

    return HelperAskOut(
        answer=final_answer,
        steps=steps,
        links=links,
        tour=tour,
        sources=sources,
        mood="happy" if tour else "talking",
        grounded=True,
        used_llm=used_llm,
    )
