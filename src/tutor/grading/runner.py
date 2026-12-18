"""Async parent side of the sandbox."""

import asyncio
import json
import signal
import sys
from pathlib import Path

from tutor.grading import sandbox
from tutor.grading.models import RunOutcome, RunStatus

WORKER_COMMAND = (sys.executable, "-I", str(Path(sandbox.__file__)))


CPU_KILL_SIGNALS = (signal.SIGXCPU, signal.SIGKILL)


def _internal(message: str) -> RunOutcome:
    return RunOutcome(RunStatus.INTERNAL, message=message)


def _parse(stdout: bytes) -> RunOutcome:
    try:
        data = json.loads(stdout)
        return RunOutcome(
            status=RunStatus(data["status"]),
            columns=list(data["columns"]),
            rows=[list(row) for row in data["rows"]],
            message=str(data["message"]),
        )
    except (ValueError, KeyError, TypeError):
        return _internal("Sandbox returned unreadable output.")


class SandboxRunner:
    def __init__(self, *, timeout_s: float, concurrency: int) -> None:
        self.timeout_s = timeout_s
        self._slots = asyncio.Semaphore(concurrency)

    async def run(self, setup_sql: str, query: str) -> RunOutcome:
        """Run WORKER_COMMAND in a child process and parse its JSON reply.

        Requirements:
        - At most `concurrency` children at once.
        - Never block the event loop.
        - The child must not inherit our environment variables (secrets live there).
        - On timeout or cancellation, the child is killed AND reaped.
        - A crashed child or unreadable output becomes a RunOutcome, not an exception.
          A child killed for using too much CPU counts as a timeout.
        """
        async with self._slots:
            return await self._run_child(setup_sql, query)

    async def _run_child(self, setup_sql: str, query: str) -> RunOutcome:
        payload = json.dumps({"setup_sql": setup_sql, "query": query}).encode()
        process = await asyncio.create_subprocess_exec(
            *WORKER_COMMAND,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={},
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(self.timeout_s):
                stdout, _ = await process.communicate(payload)
        except TimeoutError:
            return RunOutcome(RunStatus.TIMEOUT, message="Query took too long.")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode in tuple(-s for s in CPU_KILL_SIGNALS):
            return RunOutcome(RunStatus.TIMEOUT, message="Query used too much CPU.")
        if process.returncode != 0:
            return _internal(f"Sandbox exited with code {process.returncode}.")
        return _parse(stdout)
