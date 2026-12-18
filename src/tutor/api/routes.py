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
from tutor.storage.models import Session, SessionStatus
from tutor.workflow.events import Event
from tutor.workflow.runner import TutorWorkflow
from tutor.workflow.sessions import SessionService

router = APIRouter()


def get_service(request: Request) -> SessionService:
    return request.app.state.service


def get_workflow(request: Request) -> TutorWorkflow:
    return request.app.state.workflow


Service = Annotated[SessionService, Depends(get_service)]
Workflow = Annotated[TutorWorkflow, Depends(get_workflow)]


async def to_response(service: SessionService, session: Session) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        status=session.status,
        hints_used=session.hints_used,
        next_action="done" if session.status is SessionStatus.COMPLETED else "answer_or_hint",
        question=(await service.question(session.question_id)).public(),
    )


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/sessions", status_code=201)
async def start_session(
    body: StartSessionRequest, user: CurrentUser, service: Service, workflow: Workflow
) -> SessionResponse:
    return await to_response(service, await workflow.start(user.id, body.skill))


@router.get("/sessions/{session_id}")
async def get_session(session_id: UUID, user: CurrentUser, service: Service) -> SessionResponse:
    return await to_response(service, await service.get(user.id, session_id))


@router.post("/sessions/{session_id}/events")
async def post_event(
    session_id: UUID, body: EventRequest, user: CurrentUser, service: Service, workflow: Workflow
) -> EventResponse:
    event = Event(body.event_id, body.type, body.question_id, body.question_version, body.text)
    outcome = await workflow.send_event(user.id, session_id, event)
    return EventResponse(
        session=await to_response(service, outcome.session),
        hint=outcome.hint,
        hint_level=outcome.hint_level,
        hints_total=outcome.hints_total,
        correct=outcome.correct,
        feedback=outcome.feedback,
        details=outcome.details,
    )


@router.get("/reviews/today")
async def reviews_today(user: CurrentUser, service: Service) -> list[ReviewResponse]:
    due = await service.repo.due_reviews(user.id, service.clock())
    return [ReviewResponse(**asdict(review)) for review in due]
