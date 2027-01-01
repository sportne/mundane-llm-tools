"""Run one foreground group. Only the owner touches input and publishes progress."""

from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, SimpleQueue

from . import interaction


INTERRUPTED = object()
SKIPPED = object()


def run_batch(jobs, run_one, emit, stop=None, *, width=1):
    """Keep at most width jobs in flight and return outcomes in submission order.

    Production uses one slot. Higher widths exercise independent, simulated
    workers in tests. Each worker installs its own interaction context.
    """
    if stop is None:
        stop = interaction.ChildStop()
    events = SimpleQueue()
    outcomes = [SKIPPED] * len(jobs)

    def run(index):
        if stop.is_set():
            return SKIPPED
        try:
            result = run_one(jobs[index], stop, lambda text: events.put((index, text)))
        except interaction.Cancelled:
            if stop.is_set():
                return INTERRUPTED
            stop.set()
            raise
        except BaseException:
            stop.set()
            raise
        return INTERRUPTED if stop.is_set() else result

    def drive(pool):
        started = active = 0
        while active or started < len(jobs):
            interaction.check_cancelled()
            # Admit lazily so a steer can skip every remaining assignment.
            if not stop.is_set() and active < width and started < len(jobs):
                future = pool.submit(run, started)
                future.add_done_callback(lambda done, i=started: events.put((i, done)))
                started += 1
                active += 1
                continue
            if not active:
                break
            try:
                index, event = events.get(timeout=0.05)
            except Empty:
                continue
            if isinstance(event, Future):
                active -= 1
                outcomes[index] = event.result()
            elif not stop.is_set():
                emit(index, event)

    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="agent") as pool:
        # Keep the interrupt boundary outside the polling loop. Ctrl+C can
        # arrive on the loop's backward jump after a Windows queue timeout.
        try:
            drive(pool)
        finally:
            stop.set()
    interaction.check_cancelled()
    return outcomes
