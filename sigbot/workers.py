"""Per-chat workers: the ordering and batching layer.

One worker per chat owns an asyncio.Queue and a single long-lived task. Messages arriving while a
reply is generated accumulate in the queue; when the in-flight turn completes, everything pending
drains as ONE batched turn. Within a chat there is never more than one writer, so no locks are
needed anywhere; across chats workers run fully in parallel because per-chat state is disjoint.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sigbot.models import Message

log = logging.getLogger(__name__)

# A batch is a list of (message, chat key, rendered text) tuples, oldest first, all in one chat.
Batch = list[tuple[Message, str, str]]
ProcessBatch = Callable[[Batch], Awaitable[None]]


class ChatWorker:
    def __init__(self, chat: str, process: ProcessBatch):
        self.chat = chat
        self.process = process
        self.queue: asyncio.Queue[tuple[Message, str, str]] = asyncio.Queue()
        self.task: asyncio.Task | None = None

    def enqueue(self, msg: Message, chat: str, text: str) -> None:
        self.queue.put_nowait((msg, chat, text))
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())
            self.task.add_done_callback(self._died)

    def _died(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception():
            log.error("chat worker failed; queued messages will be picked up by the next one",
                      exc_info=task.exception())

    async def _run(self) -> None:
        while True:
            first = await self.queue.get()
            batch: Batch = [first]
            while not self.queue.empty():  # drain everything pending into this one turn
                batch.append(self.queue.get_nowait())
            try:
                await self.process(batch)
            except Exception:
                log.exception("batch processing failed")
            finally:
                for _ in batch:
                    self.queue.task_done()
            if self.queue.empty():
                return  # exit the task; the next enqueue starts a fresh one

    async def join(self) -> None:
        """Test drain: returns when every queued item has been processed."""
        await self.queue.join()
        if self.task is not None and not self.task.done():
            await asyncio.wait([self.task], timeout=10)


class ChatWorkers:
    """Registry of per-chat workers. Workers appear on first use and never block each other."""

    def __init__(self, process: ProcessBatch):
        self.process = process
        self._workers: dict[str, ChatWorker] = {}

    def enqueue(self, msg: Message, chat: str, text: str) -> None:
        worker = self._workers.get(chat)
        if worker is None:
            worker = self._workers[chat] = ChatWorker(chat, self.process)
        worker.enqueue(msg, chat, text)

    async def idle(self, timeout: float = 10.0) -> None:
        """Test drain: wait until every chat queue is empty and no turn is in-flight."""
        await asyncio.wait_for(
            asyncio.gather(*(w.join() for w in list(self._workers.values()))), timeout=timeout
        )
