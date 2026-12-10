"""Fair job scheduler (Plan §19.2).

Every image is a job (:class:`Ticket`). A ticket is **admitted** at intake, when the
capacity limits are checked: at most ``global_capacity`` unfinished jobs in total and
``user_capacity`` per user. New uploads beyond either limit are refused, never dropped
silently (back-pressure). Admitted tickets then wait for a **processing slot** — the
right to send provider requests — granted:

* round-robin across users that have waiting tickets (each user's next ticket in turn),
  FIFO within a user, so one user's backlog cannot take every slot;
* at most ``user_concurrency`` running tickets per user and ``provider_concurrency``
  running tickets in total.

Everything here is in memory and holds only IDs, never image bytes. Persistent job state
(when secure storage is on) lives in ``processing_jobs``; after a restart the bot rebuilds
the queue from it (§19.7).
"""

import asyncio
import itertools
import secrets
from collections import deque
from dataclasses import dataclass, field
from typing import Final, Literal

from image_inspector.errors import ErrorCode

TicketState = Literal["waiting", "running", "finished"]
CancelOutcome = Literal["queued", "in_flight", "not_cancellable", "unknown"]

GLOBAL_CAPACITY_DEFAULT: Final[int] = 50
USER_CAPACITY_DEFAULT: Final[int] = 10
USER_CONCURRENCY_DEFAULT: Final[int] = 1
PROVIDER_CONCURRENCY_DEFAULT: Final[int] = 2


class AdmissionRefused(Exception):  # noqa: N818 - a refusal, not a programming error
    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


class TicketCancelled(Exception):  # noqa: N818 - control flow for a cancelled queued job
    pass


@dataclass(eq=False)
class Ticket:
    user_key: str
    seq: int
    job_id: str = field(default_factory=lambda: secrets.token_hex(16))
    state: TicketState = "waiting"
    cancel_requested: bool = False
    persisted: bool = False  # True once the job is a database row (storage on)
    _granted: asyncio.Future[None] | None = None


@dataclass(frozen=True)
class QueueMetrics:
    """Content-free counts for health monitoring (no user keys)."""

    waiting: int
    running: int
    users_waiting: int
    global_capacity: int
    provider_concurrency: int


class FairScheduler:
    def __init__(
        self,
        *,
        global_capacity: int = GLOBAL_CAPACITY_DEFAULT,
        user_capacity: int = USER_CAPACITY_DEFAULT,
        user_concurrency: int = USER_CONCURRENCY_DEFAULT,
        provider_concurrency: int = PROVIDER_CONCURRENCY_DEFAULT,
    ) -> None:
        if min(global_capacity, user_capacity, user_concurrency, provider_concurrency) < 1:
            raise ValueError("queue limits must be positive")
        self.global_capacity = global_capacity
        self.user_capacity = user_capacity
        self.user_concurrency = user_concurrency
        self.provider_concurrency = provider_concurrency
        self._seq = itertools.count(1)
        self._tickets: dict[str, Ticket] = {}
        self._waiting: dict[str, deque[Ticket]] = {}
        self._rotation: deque[str] = deque()
        self._running_by_user: dict[str, int] = {}
        self._running = 0
        self._open = True

    # ------------------------------------------------------------------ admission

    def close(self) -> None:
        self._open = False

    @property
    def open(self) -> bool:
        return self._open

    def unfinished(self, user_key: str | None = None) -> int:
        return sum(
            1
            for t in self._tickets.values()
            if t.state != "finished" and (user_key is None or t.user_key == user_key)
        )

    def admit(self, user_key: str, job_id: str | None = None) -> Ticket:
        """Reserve capacity for a new job or raise :class:`AdmissionRefused`."""
        if not self._open:
            raise AdmissionRefused(ErrorCode.SHUTTING_DOWN)
        if self.unfinished() >= self.global_capacity:
            raise AdmissionRefused(ErrorCode.QUEUE_FULL)
        if self.unfinished(user_key) >= self.user_capacity:
            raise AdmissionRefused(ErrorCode.USER_QUEUE_FULL)
        ticket = Ticket(user_key, next(self._seq))
        if job_id is not None:
            ticket.job_id = job_id
        self._tickets[ticket.job_id] = ticket
        return ticket

    def get(self, job_id: str) -> Ticket | None:
        return self._tickets.get(job_id)

    # ------------------------------------------------------------------ slots

    async def acquire(self, ticket: Ticket) -> None:
        """Wait for a processing slot. Raises :class:`TicketCancelled` if the ticket is
        cancelled while waiting (no provider request was made)."""
        if ticket.state != "waiting":
            raise RuntimeError("ticket is not waiting")
        if ticket.cancel_requested:
            raise TicketCancelled
        loop = asyncio.get_running_loop()
        ticket._granted = loop.create_future()
        queue = self._waiting.setdefault(ticket.user_key, deque())
        queue.append(ticket)
        if ticket.user_key not in self._rotation:
            self._rotation.append(ticket.user_key)
        self._dispatch()
        try:
            await ticket._granted
        except asyncio.CancelledError:
            self._withdraw(ticket)
            raise
        if ticket.cancel_requested and ticket.state == "waiting":
            raise TicketCancelled

    def _withdraw(self, ticket: Ticket) -> None:
        queue = self._waiting.get(ticket.user_key)
        if queue is not None and ticket in queue:
            queue.remove(ticket)
            if not queue:
                del self._waiting[ticket.user_key]
                if ticket.user_key in self._rotation:
                    self._rotation.remove(ticket.user_key)
        elif ticket.state == "running":
            self.release(ticket)

    def _dispatch(self) -> None:
        """Grant free slots round-robin: each user with waiting tickets in turn."""
        while self._running < self.provider_concurrency and self._rotation:
            granted = False
            for _ in range(len(self._rotation)):
                user = self._rotation[0]
                self._rotation.rotate(-1)  # this user goes to the back either way
                if self._running_by_user.get(user, 0) >= self.user_concurrency:
                    continue
                queue = self._waiting[user]
                ticket = queue.popleft()
                if not queue:
                    del self._waiting[user]
                    self._rotation.remove(user)
                ticket.state = "running"
                self._running += 1
                self._running_by_user[user] = self._running_by_user.get(user, 0) + 1
                if ticket._granted is not None and not ticket._granted.done():
                    ticket._granted.set_result(None)
                granted = True
                break
            if not granted:
                return

    def release(self, ticket: Ticket) -> None:
        """Give the processing slot back (the ticket stays admitted until finish)."""
        if ticket.state != "running":
            return
        ticket.state = "finished"
        self._running -= 1
        left = self._running_by_user.get(ticket.user_key, 1) - 1
        if left > 0:
            self._running_by_user[ticket.user_key] = left
        else:
            self._running_by_user.pop(ticket.user_key, None)
        self._dispatch()

    def finish(self, ticket: Ticket) -> None:
        """The job is over (any outcome): free its slot and its capacity."""
        if ticket.state == "running":
            self.release(ticket)
        elif ticket.state == "waiting":
            self._withdraw(ticket)
        ticket.state = "finished"
        self._tickets.pop(ticket.job_id, None)

    # ------------------------------------------------------------------ status

    def position(self, ticket: Ticket) -> int:
        """1-based place among waiting tickets in grant order; 0 if not waiting.

        Simulates the round-robin from the current rotation, assuming every running
        slot frees up; it is an estimate shown to the user, not a promise."""
        if ticket.state != "waiting" or ticket.user_key not in self._waiting:
            return 0
        queues = {u: list(q) for u, q in self._waiting.items()}
        order = list(self._rotation)
        place = 0
        while order:
            for user in list(order):
                pending = queues[user]
                place += 1
                if pending.pop(0) is ticket:
                    return place
                if not pending:
                    order.remove(user)
        return 0

    def cancel(self, job_id: str, user_key: str) -> CancelOutcome:
        """Cancel a job of this user. Queued: removed, no request. In flight: marked; the
        request is not recalled and its result is still recorded (Plan §19.4, D15)."""
        ticket = self._tickets.get(job_id)
        if ticket is None or ticket.user_key != user_key:
            return "unknown"
        if ticket.state == "finished":
            return "not_cancellable"
        ticket.cancel_requested = True
        if ticket.state == "waiting":
            self._withdraw(ticket)
            if ticket._granted is not None and not ticket._granted.done():
                ticket._granted.set_result(None)  # wakes acquire(), which raises
            return "queued"
        return "in_flight"

    def metrics(self) -> QueueMetrics:
        return QueueMetrics(
            waiting=sum(len(q) for q in self._waiting.values()),
            running=self._running,
            users_waiting=len(self._waiting),
            global_capacity=self.global_capacity,
            provider_concurrency=self.provider_concurrency,
        )
