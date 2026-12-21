"""Workers forked on demand from one preloaded template process (Linux)."""

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakValueDictionary

from ._linux_proc import ENDED_STATES, read_state_and_start
from ._output import OutputHub
from ._pool import Worker, WorkerUnavailable, attach, new_worker_identity
from ._process_tree import (
    SpawnedTree,
    process_group_members,
    remove_stale_pipe,
    server_command,
    spawn_tree,
)
from ._template import fork_blockers, template_environment

logger = logging.getLogger(__name__)

TEMPLATE_START_TIMEOUT_SECONDS = 300.0
FORK_TIMEOUT_SECONDS = 30.0

_CLOSE_GRACE_SECONDS = 5.0
_REAP_SECONDS = 5.0
_EXIT_REPORT_SECONDS = 2.0
_EVENT_LIMIT_BYTES = 65536
_POLL_SECONDS = 0.05


class ForkFailed(WorkerUnavailable):
    """The template reported that fork failed before it created a child."""


class TemplateNotForkSafe(RuntimeError):
    """The fork template holds more than one thread, an open socket or an excluded module."""


class TemplateGone(RuntimeError):
    """The fork template is gone and could not be brought back."""


class _ControlLost(Exception):
    pass


_forked_workers: WeakValueDictionary[int, "ForkedTree"] = WeakValueDictionary()


def clean_up_adopted_worker(pid: int) -> None:
    """End a known worker's group before the subreaper releases its PID."""
    worker = _forked_workers.get(pid)
    if worker is not None:
        worker.end_owned_group(exited_only=True)


class ForkedTree:
    """A worker forked by the template, which is not the supervisor's child.

    Its exit is reported by the template; once the template is gone it is read from
    `/proc`, and its exit code is then unknown.

    Attributes:
        pid: The worker's pid.
    """

    def __init__(self, control: "_Control") -> None:
        """Create a tree that is bound to its process when the template reports it."""
        self.pid = 0
        self._start_ticks = 0
        self._control = control
        self.cancelled_pipe: str | None = None
        self.output: asyncio.StreamReader | None = None
        self._output_writer: asyncio.StreamWriter | None = None
        self._exit_timer: asyncio.TimerHandle | None = None
        self._exited: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    def bind(self, pid: int, start_ticks: int) -> None:
        """Record the process the template forked."""
        self.pid = pid
        self._start_ticks = start_ticks
        _forked_workers[pid] = self

    def _bind_output(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.output, self._output_writer = reader, writer

    def report_exit(self, code: int) -> None:
        """Record the exit code the template reported."""
        if self._exit_timer is not None:
            self._exit_timer.cancel()
            self._control.process.exited.remove_done_callback(self._finish_stop)
        if not self._exited.done():
            self._exited.set_result(code)
        if _forked_workers.get(self.pid) is self:
            del _forked_workers[self.pid]
            if self.cancelled_pipe is not None:
                remove_stale_pipe(self.cancelled_pipe)

    def alive(self) -> bool:
        """Whether the worker is still running."""
        if self._exited.done():
            return False
        if self.pid <= 0:
            return not self._control.gone
        return self._running()

    def pids(self) -> list[int]:
        """The live processes of the worker's process group; empty once it exited."""
        if self.pid <= 0 or not self.alive():
            return []
        return process_group_members(self.pid)

    def _expect_exit(self) -> None:
        if self._exit_timer is None:
            self._exit_timer = asyncio.get_running_loop().call_later(
                _EXIT_REPORT_SECONDS, self._retire_unresponsive_template
            )
            # Closing the control pipe can precede adoption. The template's
            # exit completes the handoff even if nobody is waiting on this tree.
            self._control.process.exited.add_done_callback(self._finish_stop)

    def _finish_stop(self, _: asyncio.Future[int]) -> None:
        if self._exit_timer is not None:
            self._exit_timer.cancel()
        self.end_owned_group()

    def _retire_unresponsive_template(self) -> None:
        if self._exited.done() or self._control.process.exited.done():
            return
        logger.warning(
            "Fork template failed to report the exit of worker %s after a kill. Retiring it.",
            self.pid,
        )
        self._control.terminate()

    def kill(self) -> None:
        """Only the process that owns the worker may signal its numeric group."""
        if sys.platform != "linux" or self.pid <= 0 or self._exited.done():
            return
        if self.end_owned_group():
            return
        self._expect_exit()
        # A pidfd stays bound across a concurrent template waitpid. Open it
        # before checking start ticks, including during reparenting.
        try:
            fd = os.pidfd_open(self.pid)
            try:
                if self._holds_pid():
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                return
            finally:
                os.close(fd)
        except (AttributeError, OSError):
            pass
        # The template serializes this request with waitpid. It also checks
        # that the worker is still its child before acting on a delayed request.
        self._control.stop_worker(self.pid, self._start_ticks)

    def end_owned_group(self, *, exited_only: bool = False) -> bool:
        """Signal a worker adopted after template loss, while it is our child."""
        if sys.platform != "linux" or self.pid <= 0 or self._exited.done():
            return False
        try:
            # WNOHANG returns None for a live child and raises for a non-child.
            # Only the supervisor's event loop reaps adopted workers. Do not
            # yield between proving ownership, checking the birth time and kill.
            exited = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            return False
        if (exited_only and exited is None) or not self._holds_pid():
            return False
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            # The child has not started its own session yet.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(self.pid, signal.SIGKILL)
        except PermissionError:
            pass
        return True

    async def wait(self, timeout: float) -> int | None:
        """Wait for the worker to exit.

        Returns:
            The exit code the template reported, 1 when the template is gone and
            the code is unknown, or None when the timeout passed first.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if self._exited.done():
                return self._exited.result()
            remaining = deadline - loop.time()
            if self._control.gone:
                if not self._running():
                    return 1
                if remaining <= 0:
                    return None
                await asyncio.sleep(min(_POLL_SECONDS, remaining))
                continue
            if remaining <= 0:
                return None
            waiting: set[asyncio.Future[Any]] = {self._exited, self._control.closed}
            done, _ = await asyncio.wait(
                waiting, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                return None

    def close(self) -> None:
        """End whatever is left of the worker; idempotent."""
        if self._output_writer is not None:
            self._output_writer.close()
        self.kill()

    def _holds_pid(self) -> bool:
        # A zombie still holds its pid, so its group id cannot have been reused.
        stat = self._read_stat()
        return stat is not None and stat[1] == self._start_ticks

    def _running(self) -> bool:
        stat = self._read_stat()
        return (
            stat is not None
            and stat[1] == self._start_ticks
            and stat[0] not in ENDED_STATES
        )

    def _read_stat(self) -> tuple[str, int] | None:
        return read_state_and_start(self.pid) if self.pid > 0 else None


@dataclass
class _Pending:
    tree: ForkedTree
    answer: "asyncio.Future[dict[str, Any] | None]"
    pipe_name: str


@dataclass
class _Control:
    """The supervisor's end of one template's control connection."""

    process: SpawnedTree
    writer: asyncio.StreamWriter
    gone: bool = False
    closed: "asyncio.Future[None]" = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    ready: "asyncio.Future[dict[str, Any] | None]" = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    pending: dict[str, _Pending] = field(default_factory=dict)
    exits: dict[int, ForkedTree] = field(default_factory=dict)
    reader_task: "asyncio.Task[None] | None" = None

    def start_reading(self, reader: asyncio.StreamReader) -> None:
        self.reader_task = asyncio.ensure_future(self._read(reader))
        # A helper may hold the peer open after the template itself has exited.
        self.process.exited.add_done_callback(lambda _: self.lose())

    async def send(self, request: dict[str, Any]) -> None:
        if self.gone:
            raise _ControlLost("the fork template is gone")
        try:
            self.writer.write(json.dumps(request).encode() + b"\n")
            await self.writer.drain()
        except (OSError, RuntimeError) as error:
            self.lose()
            raise _ControlLost(str(error)) from error

    def stop_worker(self, pid: int, start_ticks: int) -> None:
        """Queue a stop for the template that owns the worker."""
        if self.gone:
            return
        request = {"op": "stop", "pid": pid, "startTicks": start_ticks}
        try:
            self.writer.write(json.dumps(request).encode() + b"\n")
        except (OSError, RuntimeError):
            self.lose()

    def lose(self) -> None:
        if self.gone:
            return
        self.gone = True
        if not self.closed.done():
            self.closed.set_result(None)
        if not self.ready.done():
            self.ready.set_result(None)
        for pending in self.pending.values():
            if not pending.answer.done():
                pending.answer.set_result(None)
        self.pending.clear()
        self.exits.clear()

    def terminate(self) -> None:
        self.process.kill()
        self.process.close()
        with contextlib.suppress(Exception):
            self.writer.close()
        if self.reader_task is not None:
            self.reader_task.cancel()
        self.lose()

    async def shutdown(self, grace: float) -> None:
        if grace > 0:
            with contextlib.suppress(Exception):
                self.writer.close()
            await self.process.wait(grace)
        self.terminate()
        await self.process.wait(_REAP_SECONDS)
        if self.reader_task is not None:
            await asyncio.gather(self.reader_task, return_exceptions=True)

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                self._handle(json.loads(line))
        except (ConnectionError, OSError):
            return
        except (ValueError, KeyError, TypeError) as error:
            logger.warning(
                "The fork template sent an event that cannot be read (%s); "
                "treating it as gone",
                error,
            )
        finally:
            self.lose()

    def _handle(self, event: dict[str, Any]) -> None:
        kind = event["event"]
        if kind == "ready":
            if not self.ready.done():
                self.ready.set_result(event)
        elif kind == "forked":
            self._forked(event)
        elif kind == "forkFailed":
            pending = self.pending.pop(event["workerId"], None)
            if pending is not None and not pending.answer.done():
                pending.answer.set_result(event)
        elif kind == "exit":
            tree = self.exits.pop(int(event["pid"]), None)
            if tree is not None:
                tree.report_exit(int(event["exitCode"]))

    def _forked(self, event: dict[str, Any]) -> None:
        pending = self.pending.pop(event["workerId"], None)
        tree = pending.tree if pending is not None else ForkedTree(self)
        tree.bind(int(event["pid"]), int(event["startTicks"]))
        self.exits[tree.pid] = tree
        if pending is None:
            tree.kill()
        elif pending.answer.done():
            tree.kill()
            # The worker may have bound the pipe again after its create removed it.
            remove_stale_pipe(pending.pipe_name)
        else:
            pending.answer.set_result(event)


class ForkFactory:
    """Makes workers by asking one preloaded template process to fork them.

    Attributes:
        model: "fork".
        reusable: False; a forked worker runs one job.
    """

    model = "fork"
    reusable = False

    def __init__(
        self, output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> None:
        """Create a factory.

        Args:
            output: Where the template's and the workers' output goes. The caller
                closes it.
            worker_environment: Variables set in the template, and so in every worker
                forked from it.
        """
        self._output = output
        self._worker_environment = worker_environment
        self._control: _Control | None = None
        self._restarting: asyncio.Future[_Control] | None = None
        self._closed = False

    @property
    def template_pid(self) -> int:
        """The pid of the running template.

        Raises:
            TemplateGone: When no template has been started.
        """
        if self._control is None:
            raise TemplateGone("no fork template is running")
        return self._control.process.pid

    async def start(self) -> None:
        """Start the template and wait until it has imported its preload.

        Raises:
            TemplateNotForkSafe: When the template holds a thread, an open socket or
                a module marked not fork safe.
            TemplateGone: When the template cannot be brought up.
        """
        if self._closed:
            raise TemplateGone("the fork factory is closed")
        if self._control is None or self._control.gone:
            self._control = await self._launch_unless_closed("started")

    async def create(self) -> Worker:
        """Fork a worker and wait until it serves.

        A template that is gone is restarted once for this call.

        Returns:
            The attached worker.

        Raises:
            TemplateGone: When the template is gone and cannot be restarted, or the
                factory is closed.
            WorkerUnavailable: When the template cannot fork or does not answer; a
                template that does not answer is ended, and the next call starts a
                new one.
        """
        restarted = False
        while True:
            if self._closed:
                raise TemplateGone("the fork factory is closed")
            control = self._control
            if control is None or control.gone:
                if restarted:
                    raise TemplateGone("the fork template is gone again")
                control = await self._restart()
                restarted = True
            try:
                return await self._fork_from(control)
            except _ControlLost as lost:
                control.lose()
                if restarted:
                    raise TemplateGone(
                        f"the fork template was lost again: {lost}"
                    ) from lost

    async def aclose(self) -> None:
        """End the template; idempotent. The output hub stays open."""
        self._closed = True
        restarting = self._restarting
        if restarting is not None:
            restarting.cancel()
            await asyncio.gather(restarting, return_exceptions=True)
        control, self._control = self._control, None
        if control is not None:
            await control.shutdown(_CLOSE_GRACE_SECONDS)

    async def _restart(self) -> _Control:
        if self._restarting is None:
            task = asyncio.ensure_future(self._replace())
            task.add_done_callback(self._restart_finished)
            self._restarting = task
        restarting = self._restarting
        await asyncio.wait({restarting})
        if restarting.cancelled() and self._closed:
            raise TemplateGone("the fork factory was closed")
        return restarting.result()

    def _restart_finished(self, task: "asyncio.Future[_Control]") -> None:
        if self._restarting is task:
            self._restarting = None
        if not task.cancelled():
            task.exception()

    async def _replace(self) -> _Control:
        if self._closed:
            raise TemplateGone("the fork factory is closed")
        old, self._control = self._control, None
        if old is not None:
            await old.shutdown(0)
        try:
            control = await self._launch_unless_closed("restarted")
        except TemplateNotForkSafe as error:
            raise TemplateGone(str(error)) from error
        self._control = control
        return control

    async def _launch_unless_closed(self, doing: str) -> _Control:
        control = await self._launch()
        # aclose() can run while the launch is awaited.
        if self._closed:
            await control.shutdown(0)
            raise TemplateGone(f"the fork factory was closed while it {doing}")
        return control

    async def _launch(self) -> _Control:
        if sys.platform == "win32":  # pragma: no cover
            raise TemplateGone("forked workers need Linux")
        ours, theirs = socket.socketpair()
        process: SpawnedTree | None = None
        control: _Control | None = None
        try:
            output_path = await self._output.listen()
            command, base_env = server_command(
                "--fork-template",
                "--parent-pid",
                str(os.getpid()),
                "--control-fd",
                str(theirs.fileno()),
                "--output-socket",
                output_path,
                extra_environment=self._worker_environment,
            )
            env = template_environment(os.environ if base_env is None else base_env)
            process = await spawn_tree(command, env, pass_fds=(theirs.fileno(),))
            theirs.close()
            self._output.watch(
                Worker("fork-template", "", process, label="fork template"),
                process.output,
            )
            reader, writer = await asyncio.open_unix_connection(
                sock=ours, limit=_EVENT_LIMIT_BYTES
            )
            control = _Control(process, writer)
            control.start_reading(reader)
            ready = await asyncio.wait_for(
                control.ready, TEMPLATE_START_TIMEOUT_SECONDS
            )
            if ready is None:
                raise TemplateGone("the fork template exited before it was ready")
            threads, sockets = ready.get("threads"), ready.get("sockets")
            blockers = fork_blockers(
                threads,
                sockets,
                ready.get("excludedLoaded") or [],
                can_reap=ready.get("canReap") is not False,
            )
            if blockers:
                raise TemplateNotForkSafe(blockers[0].message)
        except BaseException as error:
            if control is not None:
                control.terminate()
            elif process is not None:
                process.kill()
                process.close()
            ours.close()
            theirs.close()
            if process is not None:
                await process.wait(_REAP_SECONDS)
            if isinstance(error, (TemplateGone, TemplateNotForkSafe)):
                raise
            if isinstance(error, Exception):
                raise TemplateGone(
                    f"the fork template could not be started: {error!r}"
                ) from error
            raise
        logger.info(
            "fork template ready: pid=%s threads=%s sockets=%s preloadSeconds=%s",
            ready.get("pid"),
            threads,
            sockets,
            ready.get("preloadSeconds"),
        )
        return control

    async def _fork_from(self, control: _Control) -> Worker:
        worker_id, pipe_name = new_worker_identity()
        tree = ForkedTree(control)
        worker = Worker(
            worker_id=worker_id,
            pipe_name=pipe_name,
            tree=tree,
            label=f"worker {worker_id}",
            single_use=True,
        )
        answer: asyncio.Future[dict[str, Any] | None] = (
            asyncio.get_running_loop().create_future()
        )
        control.pending[worker_id] = _Pending(tree, answer, pipe_name)
        connected = self._output.expect(worker, forked=answer, bind=tree._bind_output)
        deadline = asyncio.get_running_loop().time() + FORK_TIMEOUT_SECONDS
        try:
            await self._ask(
                {"op": "fork", "workerId": worker_id, "pipe": pipe_name},
                answer,
                control,
            )
            # The child connects its output before serving. Keep verification
            # within the fork deadline, even if a rejected socket stalls startup.
            if not connected.done():
                waiting: set[asyncio.Future[Any]] = {
                    connected,
                    tree._exited,
                    control.closed,
                }
                await asyncio.wait(
                    waiting,
                    timeout=deadline - asyncio.get_running_loop().time(),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            if not connected.done() or connected.cancelled():
                if control.gone:
                    raise _ControlLost("template lost during output verification")
                raise WorkerUnavailable("could not verify the forked worker's output")
            try:
                await attach(worker)
            except (RuntimeError, TimeoutError) as error:
                # An unattached worker exits when its parent disappears. The
                # control reader may not have processed EOF yet.
                if control.gone or not control.process.alive():
                    raise _ControlLost("template lost during registration") from error
                raise
        except BaseException:
            answer.cancel()
            self._output.forget(worker)
            tree.cancelled_pipe = pipe_name
            tree.kill()
            tree.close()
            remove_stale_pipe(pipe_name)
            raise
        return worker

    async def _ask(
        self,
        request: dict[str, Any],
        answer: "asyncio.Future[dict[str, Any] | None]",
        control: _Control,
    ) -> None:
        try:
            async with asyncio.timeout(FORK_TIMEOUT_SECONDS):
                await control.send(request)
                event = await answer
        except TimeoutError:
            control.terminate()
            raise WorkerUnavailable(
                f"the fork template did not answer within {FORK_TIMEOUT_SECONDS:g}s"
            ) from None
        if event is None:
            raise _ControlLost("the fork template is gone")
        if event["event"] == "forkFailed":
            raise ForkFailed(f"the fork failed: {event.get('error')}")
