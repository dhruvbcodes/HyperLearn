"""Thin handlers: validate, call the service, shape the response."""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from tutor.api.auth import CurrentUser
from tutor.api.schemas import (
    EventRequest,
    EventResponse,
    ReviewResponse,
    SessionResponse,
    StartSessionRequest,
)
from tutor.storage.models import Session
from tutor.workflow.sessions import SessionService

router = APIRouter()


def get_service(request: Request) -> SessionService:
    return request.app.state.service


Service = Annotated[SessionService, Depends(get_service)]


def to_response(service: SessionService, session: Session) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        status=session.status,
        hints_used=session.hints_used,
        question=service.catalog.get(session.question_id).public(),
    )


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/sessions", status_code=201)
async def start_session(
    body: StartSessionRequest, user: CurrentUser, service: Service
) -> SessionResponse:
    return to_response(service, await service.start(user.id, body.skill))


@router.get("/sessions/{session_id}")
async def get_session(session_id: UUID, user: CurrentUser, service: Service) -> SessionResponse:
    return to_response(service, await service.get(user.id, session_id))


@router.post("/sessions/{session_id}/events")
async def post_event(
    session_id: UUID, body: EventRequest, user: CurrentUser, service: Service
) -> EventResponse:
    ids = (user.id, session_id, body.event_id, body.question_id, body.question_version)
    if body.sql is None:
        result = await service.use_hint(*ids)
        return EventResponse(session=to_response(service, result.session), hint=result.hint)
    attempt = await service.submit_answer(*ids, body.sql)
    return EventResponse(
        session=to_response(service, await service.get(user.id, session_id)),
        correct=attempt.correct,
        feedback=attempt.feedback,
    )


@router.get("/reviews/today")
async def reviews_today(user: CurrentUser, service: Service) -> list[ReviewResponse]:
    due = await service.repo.due_reviews(user.id, service.clock())
    return [ReviewResponse(**asdict(review)) for review in due]
