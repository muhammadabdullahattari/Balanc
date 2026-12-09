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
    ARTICLE_BY_ID,
    HelpArticle,
    app_directory_summary,
    article_for_route,
    search_help,
    suggestions_for_route,
)
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared.containment import is_hosted, operation_allowed
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize

router = APIRouter(tags=["helper"])

_RATE_LIMIT_MAX = 40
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
    quick_tour_title: str = ""


class HelperHistoryTurnIn(BaseModel):
    role: Literal["user", "pilo"]
    text: str = Field(min_length=1, max_length=400)


class HelperAskIn(BaseModel):
    question: str = Field(min_length=2, max_length=600)
    current_route: str = Field(default="/", max_length=160)
    locale: HelperLocale = "en"
    history: list[HelperHistoryTurnIn] = Field(default_factory=list, max_length=6)


class HelperAskOut(BaseModel):
    answer: str
    steps: list[str] = Field(default_factory=list)
    links: list[HelperLinkOut] = Field(default_factory=list)
    tour: list[HelperTourStepOut] = Field(default_factory=list)
    tour_title: str = ""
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
    page_article = article_for_route(clean_route)
    quick_tour: list[HelperTourStepOut] = []
    quick_tour_title = ""
    if page_article and page_article.tour:
        quick_tour_title = page_article.short_title
        quick_tour = [
            HelperTourStepOut(
                target=s.target,
                route=s.route,
                title=s.title,
                body=s.body,
            )
            for s in page_article.tour
        ]
    return HelperSuggestionsOut(
        route=clean_route,
        suggestions=suggestions_for_route(clean_route),
        quick_tour=quick_tour,
        quick_tour_title=quick_tour_title,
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
    """Answer an app-usage question grounded in LedgerPilot's whole-app Help Knowledge Base."""
    membership = authorize(
        db,
        identity,
        business_id,
        {"owner", "accountant", "bookkeeper", "reviewer", "viewer"},
    )
    _enforce_rate_limit(f"{business_id}:{identity.user.id}")

    question_clean = " ".join(body.question.split()).strip()
    masked_question, _ = mask_private(question_clean)

    # Search with the current question first; if very short follow-up (e.g. "how do I add one?"),
    # include the last user message as fallback retrieval context.
    ranked = search_help(masked_question, current_route=body.current_route, limit=5)
    if (not ranked or ranked[0][1] < 2.0) and body.history:
        prior_text = " ".join(turn.text for turn in body.history[-2:])
        masked_prior, _ = mask_private(prior_text)
        combined = search_help(
            f"{masked_question} {masked_prior}",
            current_route=body.current_route,
            limit=5,
        )
        if combined and (not ranked or combined[0][1] > ranked[0][1]):
            ranked = combined

    if not ranked or ranked[0][1] < 1.2:
        fallback_answer = (
            "I couldn't find an exact match for that in my LedgerPilot guide yet. "
            "Try asking about Chart of Accounts, Bank Accounts, Invoices, Supplier Bills, "
            "Supplier Payments, Refunds, Loans, Inventory, Tax Returns, Reports, "
            "WhatsApp/Slack Reminders, or Month-End Close — or press Ctrl+K to search every page."
        )
        return HelperAskOut(
            answer=fallback_answer,
            steps=[
                "Press Ctrl+K (or click Jump to…) to jump straight to any feature in LedgerPilot.",
                (
                    "Ask a specific question like 'How do I add a bank account?' "
                    "or 'How do I approve a supplier payment?'."
                ),
            ],
            links=[
                HelperLinkOut(label="Open Overview", route="/"),
                HelperLinkOut(label="Open Chart of Accounts", route="/accounts"),
                HelperLinkOut(label="Open Settings", route="/settings"),
            ],
            tour=[],
            tour_title="",
            sources=[],
            mood="confused",
            grounded=False,
            used_llm=False,
        )

    top_article = ranked[0][0]
    context_blocks: list[str] = []
    for art, _ in ranked:
        note = _article_hosted_note(art, request)
        block = (
            f"### [{art.id}] {art.title} (route: {art.route})\n"
            f"Summary: {art.summary}\n"
            f"Steps:\n" + "\n".join(f"- {s}" for s in art.steps)
        )
        if note:
            block += f"\nHosted limitation: {note}"
        context_blocks.append(block)

    history_lines: list[str] = []
    for turn in body.history[-4:]:
        speaker = "User" if turn.role == "user" else "Pilo"
        masked_turn, _ = mask_private(" ".join(turn.text.split()))
        history_lines.append(f"{speaker}: {masked_turn}")
    history_block = (
        "\nRecent conversation:\n" + "\n".join(history_lines) + "\n" if history_lines else ""
    )

    locale_instruction = {
        "en": (
            "Respond in warm, super-clear, beginner-friendly English (2-4 concise sentences)."
        ),
        "ur": (
            "Respond in warm, super-clear, beginner-friendly Urdu script (اردو) "
            "in 2-4 concise sentences."
        ),
        "ur-Latn": (
            "Respond in warm, super-clear, beginner-friendly Roman Urdu "
            "in 2-4 concise sentences."
        ),
    }[body.locale]

    system_prompt = (
        "You are Pilo, LedgerPilot's cute, knowledgeable, strictly read-only in-app guide owl. "
        "You know every feature across the entire LedgerPilot app listed in the directory "
        "and detailed docs below. "
        "Explain in simple, easy-to-follow language using the real page names and button "
        "labels from the documentation. "
        "Never invent features, buttons, or routes not present in the documentation, and "
        "never claim to edit books or view live financial balances. "
        f"{locale_instruction} "
        'Return JSON with exactly two keys: {"answer": "...", '
        '"primary_article_id": "<exact article id from the docs/directory that best '
        'matches the user question>"}. '
        "IMPORTANT: Pick primary_article_id for the exact feature you explained "
        "(for example 'accounts' for adding a bank account, 'banking' for importing "
        "statements, 'supplier-payments' for paying suppliers) — do NOT pick 'overview' "
        "unless the user specifically asked about the Overview dashboard or navigation."
    )
    user_prompt = (
        f"User role: {membership.role}\n"
        f"Current page route: {body.current_route}\n"
        f"{history_block}"
        f"User question: {masked_question}\n\n"
        f"Most relevant detailed docs:\n" + "\n\n".join(context_blocks) + "\n\n"
        f"Complete LedgerPilot app directory (all valid primary_article_id values):\n"
        f"{app_directory_summary()}"
    )

    hosted_note_top = _article_hosted_note(top_article, request)
    fallback_answer = top_article.summary
    if hosted_note_top:
        fallback_answer = f"{fallback_answer} {hosted_note_top}"

    adapter = GroqModelAdapter(request.app.state.settings)
    gen = adapter.generate_structured(
        feature_id="helper_pilo",
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        fallback_payload={
            "answer": fallback_answer,
            "primary_article_id": top_article.id,
        },
        text_fields=frozenset({"answer", "primary_article_id"}),
    )

    chosen_id = str(gen.structured.get("primary_article_id") or "").strip()
    primary = ARTICLE_BY_ID.get(chosen_id, top_article)

    # Recompute fallback if LLM wasn't used or returned empty text.
    primary_hosted_note = _article_hosted_note(primary, request)
    primary_fallback = primary.summary
    if primary_hosted_note:
        primary_fallback = f"{primary_fallback} {primary_hosted_note}"

    final_answer = str(gen.structured.get("answer") or primary_fallback).strip() or primary_fallback
    used_llm = not gen.fallback_used

    steps = list(primary.steps)
    links = [HelperLinkOut(label=lk.label, route=lk.route) for lk in primary.links]
    if not links:
        links = [HelperLinkOut(label=f"Open {primary.short_title}", route=primary.route)]
    tour = [
        HelperTourStepOut(target=s.target, route=s.route, title=s.title, body=s.body)
        for s in primary.tour
    ]
    sources = [primary.title] + [art.title for art, _ in ranked if art.id != primary.id][:2]

    return HelperAskOut(
        answer=final_answer,
        steps=steps,
        links=links,
        tour=tour,
        tour_title=primary.short_title if tour else "",
        sources=sources,
        mood="happy" if tour else "talking",
        grounded=True,
        used_llm=used_llm,
    )
