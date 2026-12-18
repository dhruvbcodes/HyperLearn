"""Entry point for the tutoring session: starts the graph and feeds it events."""

import asyncio
import logging
from typing import Any
from uuid import UUID

from langgraph.types import Command

from tutor.storage.models import Session
from tutor.workflow.checkpoint import Checkpointers
from tutor.workflow.errors import error_by_name
from tutor.workflow.events import Event, EventOutcome, outcome_from, run_event
from tutor.workflow.graph import AWAIT_NODE, TutorGraph, build_tutor_graph, initial_state
from tutor.workflow.sessions import SessionService

log = logging.getLogger(__name__)


def thread_config(session_id: UUID) -> dict[str, Any]:
    return {"configurable": {"thread_id": str(session_id)}}


def is_paused(snapshot: Any) -> bool:
    """Waiting at await_event for the learner."""
    return snapshot.next == (AWAIT_NODE,) and any(task.interrupts for task in snapshot.tasks)


def is_stuck(snapshot: Any) -> bool:
    """A step is queued but the process died before it finished."""
    return bool(snapshot.next) and not is_paused(snapshot)


class TutorWorkflow:
    """The service stays the source of truth. The graph decides what may happen next.

    A session with no live graph thread (older sessions, a lost checkpoint) is still
    served by calling the service directly.
    """

    def __init__(self, service: SessionService, checkpointers: Checkpointers) -> None:
        self.service = service
        self._checkpointers = checkpointers
        self._graph: TutorGraph | None = None
        self._graph_lock = asyncio.Lock()

    async def open(self) -> None:
        await self._get_graph()

    async def close(self) -> None:
        await self._checkpointers.close()

    async def _get_graph(self) -> TutorGraph:
        async with self._graph_lock:
            if self._graph is None:
                saver = await self._checkpointers.saver()
                self._graph = build_tutor_graph(self.service, saver)
            return self._graph

    async def start(self, user_id: int, skill: str | None = None) -> Session:
        session = await self.service.start(user_id, skill)
        state = initial_state(user_id, session.id, session.question_id, session.question_version)
        graph = await self._get_graph()
        await graph.ainvoke(state, thread_config(session.id))  # runs to the first pause
        return session

    async def send_event(self, user_id: int, session_id: UUID, event: Event) -> EventOutcome:
        # Ownership and staleness are checked before the graph is touched, so other
        # users' threads cannot be probed and bad input writes no checkpoints.
        session = await self.service.get(user_id, session_id)
        self.service.check_question(session, event.question_id, event.question_version)
        graph = await self._get_graph()
        config = thread_config(session_id)
        snapshot = await graph.aget_state(config)
        if is_stuck(snapshot):
            values = await self._finish_stuck_step(graph, config)
            outcome = await self._read(values, user_id, session_id, event)
            if outcome is not None:
                return outcome
            snapshot = await graph.aget_state(config)
        if is_paused(snapshot):
            values = await graph.ainvoke(Command(resume=event.to_dict()), config)
            outcome = await self._read(values, user_id, session_id, event)
            if outcome is not None:
                return outcome
        return await self._direct(user_id, session_id, event)

    async def _finish_stuck_step(self, graph: TutorGraph, config: dict[str, Any]) -> Any:
        """Re-run the queued node (safe: the service dedupes on event_id)."""
        try:
            return await graph.ainvoke(None, config)
        except Exception:
            log.exception("could not resume a stuck session thread; using the service directly")
            return None

    async def _read(
        self, values: dict[str, Any] | None, user_id: int, session_id: UUID, event: Event
    ) -> EventOutcome | None:
        """The outcome for this event, if the graph run was about this event."""
        if not values:
            return None
        key = str(event.event_id)
        error = values.get("error")
        if error and error["event_id"] == key:
            raise error_by_name(error["name"], error["message"])
        result = values.get("result")
        if result and result["event_id"] == key:
            return outcome_from(await self.service.get(user_id, session_id), result)
        return None  # e.g. a concurrent request advanced the thread; the service decides

    async def _direct(self, user_id: int, session_id: UUID, event: Event) -> EventOutcome:
        result = await run_event(self.service, user_id, session_id, event)
        return outcome_from(await self.service.get(user_id, session_id), result)
