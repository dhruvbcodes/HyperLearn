import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from tutor.grading.models import Verdict


class FakeGrader:
    def __init__(self):
        self.calls = 0

    async def grade(self, question, sql, user_id):
        self.calls += 1
        await asyncio.sleep(0.01)  # a real await, so races can happen
        details = {"score": 1.0, "criteria": []} if sql == "details" else None
        return Verdict(sql in ("right", "details"), "feedback", details)


class Clock:
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


def answer(service, user_id, session, sql="right", event_id=None):
    return service.submit_answer(
        user_id,
        session.id,
        event_id or uuid4(),
        session.question_id,
        session.question_version,
        sql,
    )


def hint(service, user_id, session, event_id):
    return service.use_hint(
        user_id, session.id, event_id, session.question_id, session.question_version
    )
