"""Per-user rate limits shared by every route. Counted in the repository, so all instances agree."""

from fastapi import Request

from tutor.workflow.errors import RateLimited, TutorError
from tutor.workflow.sessions import RATE_WINDOW_S


async def enforce(
    request: Request, user_id: int, bucket: str, limit: int, refusal: TutorError | None = None
) -> None:
    """Count one request in `bucket`, or raise `refusal` (default 429) when over `limit`."""
    service = request.app.state.service
    if not await service.repo.hit(user_id, bucket, limit, RATE_WINDOW_S, service.clock()):
        raise refusal or RateLimited("Too many requests, try again in a minute")
