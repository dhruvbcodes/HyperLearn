"""Thin handlers: validate, call the service, shape the response."""

import asyncio
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from tutor.api.auth import CurrentUser
from tutor.api.limits import enforce
from tutor.api.schemas import (
    EventRequest,
    EventResponse,
    ProgressResponse,
    ReviewResponse,
    SessionResponse,
    SkillProgressResponse,
    StartSessionRequest,
    TableResponse,
    TablesResponse,
)
from tutor.decks.models import TOPIC
from tutor.progress.summary import summarize
from tutor.questions.labels import skill_label, topic_label
from tutor.questions.tables import VISIBLE_DATASET, sample_tables
from tutor.storage.models import Session, SessionStatus
from tutor.workflow.errors import NoSampleTables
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


async def to_response(service: SessionService, user_id: int, session: Session) -> SessionResponse:
    """The question is shown at the version the session pinned, so the client's answers match.

    A newer catalog version changes the grading content, not what the session accepts.
    """
    served = await service.find(user_id, session.question_id)
    question = served.question.public()
    return SessionResponse(
        id=session.id,
        status=session.status,
        hints_used=session.hints_used,
        next_action="done" if session.status is SessionStatus.COMPLETED else "answer_or_hint",
        question=question.model_copy(
            update={"version": session.question_version, "source_note": served.source_note}
        ),
        source_changed=served.source_changed,
    )


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/sessions", status_code=201)
async def start_session(
    request: Request,
    body: StartSessionRequest,
    user: CurrentUser,
    service: Service,
    workflow: Workflow,
) -> SessionResponse:
    await enforce(request, user.id, "session", request.app.state.settings.sessions_per_minute)
    return await to_response(service, user.id, await workflow.start(user.id, body.skill))


@router.get("/sessions/{session_id}")
async def get_session(session_id: UUID, user: CurrentUser, service: Service) -> SessionResponse:
    return await to_response(service, user.id, await service.get(user.id, session_id))


@router.get("/sessions/{session_id}/tables")
async def session_tables(session_id: UUID, user: CurrentUser, service: Service) -> TablesResponse:
    """Tied to a session, so the bank cannot be walked beyond what the learner was served."""
    session = await service.get(user.id, session_id)
    question = await service.question(user.id, session.question_id)
    if question.grader_type != "sql":
        raise NoSampleTables
    if VISIBLE_DATASET not in question.datasets:
        return TablesResponse(tables=[])
    sql = service.catalog.dataset_sql(VISIBLE_DATASET)
    tables = await asyncio.to_thread(sample_tables, sql)
    return TablesResponse(tables=[TableResponse(**asdict(table)) for table in tables])


@router.post("/sessions/{session_id}/events")
async def post_event(
    session_id: UUID, body: EventRequest, user: CurrentUser, service: Service, workflow: Workflow
) -> EventResponse:
    event = Event(body.event_id, body.type, body.question_id, body.question_version, body.text)
    outcome = await workflow.send_event(user.id, session_id, event)
    return EventResponse(
        session=await to_response(service, user.id, outcome.session),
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


@router.get("/progress")
async def progress(request: Request, user: CurrentUser, service: Service) -> ProgressResponse:
    await service.store.refresh_if_stale()
    repo = request.app.state.decks
    decks = {d.id: d.label for d in await repo.summaries(user.id)} if repo else {}
    rows = summarize(
        service.catalog.skills_by_topic() | ({TOPIC: list(decks)} if decks else {}),
        await service.repo.list_attempts(user.id),
        await service.repo.list_reviews(user.id),
        service.clock(),
    )
    skills = [
        SkillProgressResponse(
            **asdict(row),
            label=decks.get(row.skill) or skill_label(row.skill),
            topic_label=topic_label(row.topic),
        )
        for row in rows
    ]
    return ProgressResponse(skills=skills, due_count=sum(row.due for row in rows))
