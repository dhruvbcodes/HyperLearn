"""Latency of the slow stages inside a request, one log line each.

Only names, durations and success are logged: never answers, prompts, notes, SQL or errors.
"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger("tutor.timing")

# Set by the request middleware. Tasks started during a request copy it.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


@contextmanager
def stage(name: str) -> Iterator[None]:
    started = time.perf_counter()
    ok = False
    try:
        yield
        ok = True
    finally:
        logger.info(
            "request_id=%s stage=%s duration_ms=%.1f ok=%s",
            request_id_var.get(),
            name,
            (time.perf_counter() - started) * 1000,
            "true" if ok else "false",
        )
