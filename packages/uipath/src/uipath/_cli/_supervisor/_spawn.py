"""Start spare workers as separate processes."""

import os
from collections.abc import Mapping

from ._output import OutputHub
from ._pool import Worker, attach, new_worker_identity, read_output_to_end
from ._process_tree import remove_stale_pipe, server_command, spawn_tree


class SpawnFactory:
    """Makes workers by starting `uipath server --worker` processes.

    Attributes:
        model: "spawn".
        reusable: Whether a worker may run a second job.
    """

    model = "spawn"
    reusable = True

    def __init__(
        self, output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> None:
        """Create a factory.

        Args:
            output: Where the workers' output goes. The caller closes it.
            worker_environment: Variables set in every worker process.
        """
        self._output = output
        self._worker_environment = worker_environment

    async def start(self) -> None:
        """Prepare to create workers; spawned workers need no preparation."""

    async def create(self) -> Worker:
        """Start a worker process and wait until it serves.

        Returns:
            The attached worker.

        Raises:
            RuntimeError: When the process exits before it serves.
            TimeoutError: When it does not serve in time.
        """
        worker_id, pipe_name = new_worker_identity()
        command, env = server_command(
            "--ipc-pipe",
            pipe_name,
            "--worker",
            "--parent-pid",
            str(os.getpid()),
            **(
                {"extra_environment": self._worker_environment}
                if self._worker_environment
                else {}
            ),
        )
        tree = await spawn_tree(command, env)
        try:
            worker = Worker(
                worker_id=worker_id,
                pipe_name=pipe_name,
                tree=tree,
                label=f"worker {worker_id}",
            )
            self._output.watch(worker, tree.output)
            await attach(worker)
        except BaseException:
            tree.kill()
            try:
                await read_output_to_end(tree)
            finally:
                tree.close()
                remove_stale_pipe(pipe_name)
            raise
        return worker

    async def aclose(self) -> None:
        """Release what the factory holds; it holds nothing."""
