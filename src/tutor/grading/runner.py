"""Async parent side of the sandbox."""

import asyncio
import json
import signal
import sys
from pathlib import Path

from tutor.grading import sandbox
from tutor.grading.models import RunOutcome, RunStatus

WORKER_COMMAND = (sys.executable, "-I", str(Path(sandbox.__file__)))
MAX_OUTPUT_BYTES = 2_000_000  # the worker caps its result at 1 MB; anything near this is hostile
READ_CHUNK = 65_536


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


async def _send(process: asyncio.subprocess.Process, payload: bytes) -> None:
    """Hand the request to the worker. A worker that already died is judged by its exit code."""
    stdin = process.stdin
    assert stdin is not None  # noqa: S101 (created with PIPE)
    try:
        stdin.write(payload)
        await stdin.drain()
        stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass


async def _read_bounded(stream: asyncio.StreamReader, limit: int) -> bytes | None:
    """Everything up to EOF, or None as soon as more than `limit` bytes arrive."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await stream.read(READ_CHUNK):
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _exchange(process: asyncio.subprocess.Process, payload: bytes) -> bytes | None:
    """Send the request and read the reply, never holding more than the output cap."""
    await _send(process, payload)
    assert process.stdout is not None  # noqa: S101 (created with PIPE)
    return await _read_bounded(process.stdout, MAX_OUTPUT_BYTES)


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
            stderr=asyncio.subprocess.DEVNULL,
            env={},
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(self.timeout_s):
                stdout = await _exchange(process, payload)
                if stdout is not None:
                    await process.wait()
        except TimeoutError:
            return RunOutcome(RunStatus.TIMEOUT, message="Query took too long.")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if stdout is None:
            return RunOutcome(RunStatus.TOO_LARGE, message="The result is too large.")
        if process.returncode in tuple(-s for s in CPU_KILL_SIGNALS):
            return RunOutcome(RunStatus.TIMEOUT, message="Query used too much CPU.")
        if process.returncode != 0:
            return _internal(f"Sandbox exited with code {process.returncode}.")
        return _parse(stdout)
