"""The tutoring loop: pause for an event, then branch on its type.

    await_event --hint---> give_hint ----> await_event
         |
         +------answer---> grade_answer -> END (or back here if the answer was refused)

Nodes that change data (give_hint, grade_answer) delegate to the service, which
dedupes on event_id. A node can therefore re-run after a crash without harm.
"""

from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from tutor.workflow.errors import TutorError
from tutor.workflow.events import Event, run_event
from tutor.workflow.sessions import SessionService

AWAIT_NODE = "await_event"


class TutorState(TypedDict):
    user_id: int
    session_id: str
    question_id: str
    question_version: int
    hints_used: int
    last_event: dict[str, Any] | None
    result: dict[str, Any] | None
    error: dict[str, str] | None  # a refused event, kept so the caller can re-raise it
    done: bool


TutorGraph = CompiledStateGraph[TutorState, None, TutorState, TutorState]


def initial_state(user_id: int, session_id: UUID, question_id: str, version: int) -> TutorState:
    return TutorState(
        user_id=user_id,
        session_id=str(session_id),
        question_id=question_id,
        question_version=version,
        hints_used=0,
        last_event=None,
        result=None,
        error=None,
        done=False,
    )


def route_event(state: TutorState) -> Literal["give_hint", "grade_answer"]:
    kind = (state["last_event"] or {}).get("type")
    if kind not in ("hint", "answer"):
        raise ValueError(f"unknown event type: {kind!r}")
    return "give_hint" if kind == "hint" else "grade_answer"


def route_after_grading(state: TutorState) -> Literal["await_event", "__end__"]:
    return END if state["done"] else AWAIT_NODE


async def await_event(state: TutorState) -> dict[str, Any]:
    """Pause. No side effects: on resume this node starts again from the top."""
    event = interrupt(
        {
            "expect": ["hint", "answer"],
            "question_id": state["question_id"],
            "question_version": state["question_version"],
        }
    )
    return {"last_event": event}


def build_tutor_graph(service: SessionService, checkpointer: BaseCheckpointSaver) -> TutorGraph:
    async def apply(state: TutorState) -> dict[str, Any]:
        """Run the pending event; a refused event is recorded, not raised, so the thread
        stays resumable and the caller can re-raise it from the state."""
        if state["last_event"] is None:
            raise RuntimeError("no event to apply")
        event = Event.from_dict(state["last_event"])
        try:
            result = await run_event(service, state["user_id"], UUID(state["session_id"]), event)
        except TutorError as exc:
            error = {"event_id": str(event.event_id), "name": type(exc).__name__}
            return {"result": None, "error": error | {"message": exc.message}}
        return {"result": result, "error": None}

    async def give_hint(state: TutorState) -> dict[str, Any]:
        update = await apply(state)
        if update["result"] is not None:
            update["hints_used"] = update["result"]["hints_used"]
        return update

    async def grade_answer(state: TutorState) -> dict[str, Any]:
        update = await apply(state)
        return update | {"done": update["result"] is not None}

    builder = StateGraph(TutorState)
    builder.add_node(AWAIT_NODE, await_event)
    builder.add_node("give_hint", give_hint)
    builder.add_node("grade_answer", grade_answer)
    builder.add_edge(START, AWAIT_NODE)
    builder.add_conditional_edges(AWAIT_NODE, route_event)
    builder.add_edge("give_hint", AWAIT_NODE)
    builder.add_conditional_edges("grade_answer", route_after_grading)
    return builder.compile(checkpointer=checkpointer)
