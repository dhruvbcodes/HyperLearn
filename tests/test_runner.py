import asyncio
import time

from tutor.grading.models import RunStatus
from tutor.grading.runner import SandboxRunner

MANY_ROWS = """CREATE TABLE t (x INTEGER);
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 1000)
INSERT INTO t SELECT i FROM n;"""
SLOW = "SELECT COUNT(*) FROM t a, t b, t c, t d"


async def test_runs_query_in_child():
    outcome = await SandboxRunner(timeout_s=5, concurrency=2).run(MANY_ROWS, "SELECT MAX(x) FROM t")
    assert outcome.status is RunStatus.OK
    assert outcome.rows == [[1000]]


async def test_timeout_is_enforced_and_loop_stays_responsive():
    runner = SandboxRunner(timeout_s=1, concurrency=1)
    ticks = 0

    async def tick():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    ticker = asyncio.create_task(tick())
    started = time.monotonic()
    outcome = await runner.run(MANY_ROWS, SLOW)
    ticker.cancel()
    assert outcome.status is RunStatus.TIMEOUT
    assert time.monotonic() - started < 3
    assert ticks >= 10


async def test_slot_is_released_after_timeout():
    runner = SandboxRunner(timeout_s=1, concurrency=1)
    await runner.run(MANY_ROWS, SLOW)
    assert (await runner.run(MANY_ROWS, "SELECT 1")).status is RunStatus.OK


async def test_broken_setup_does_not_raise():
    outcome = await SandboxRunner(timeout_s=5, concurrency=1).run("NOT SQL", "SELECT 1")
    assert outcome.status is not RunStatus.OK


async def test_huge_output_is_cut_off_quickly():
    wide = ", ".join(f"printf('%.*c', 99000, 'x') AS c{i}" for i in range(20))
    started = time.monotonic()
    outcome = await SandboxRunner(timeout_s=5, concurrency=1).run(
        MANY_ROWS, f"SELECT {wide} FROM t a, t b"
    )
    assert outcome.status is RunStatus.TOO_LARGE
    assert time.monotonic() - started < 3


async def test_parent_stops_reading_at_the_output_cap(monkeypatch):
    from tutor.grading import runner as module

    monkeypatch.setattr(module, "WORKER_COMMAND", (module.sys.executable, "-c", FLOOD))
    outcome = await SandboxRunner(timeout_s=5, concurrency=1).run("", "SELECT 1")
    assert outcome.status is RunStatus.TOO_LARGE


FLOOD = "import sys\nwhile True: sys.stdout.write('x' * 1_000_000); sys.stdout.flush()"
