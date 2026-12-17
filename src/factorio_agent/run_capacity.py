"""Five shared slots for live worlds and offline sweep workers per runtime base."""

from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import time

from factorio_agent.core.deterministic_character import _identity
from factorio_agent.core.deterministic_state import RunAlreadyOwnedError, RunLock

LIMIT = 5


@contextmanager
def _guard(base):
    lock = RunLock(base / "capacity.lock")
    deadline = time.monotonic() + 30
    while True:
        try:
            lock.acquire()
            break
        except RunAlreadyOwnedError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


def _free(base, leases=None, requested=0):
    live = set()
    for path in base.glob("v2/*/server.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        pid = record.get("pid")
        if type(pid) is int and record.get("creation_time") and _identity(pid) == record["creation_time"]:
            live.add(pid)
    free = 0
    for index in range(LIMIT):
        lock = RunLock(base / f"sweep-{index}.lock")
        try:
            lock.acquire()
        except RunAlreadyOwnedError:
            continue
        if leases is None or free >= min(requested, LIMIT - len(live)):
            lock.release()
        else:
            leases.callback(lock.release)
        free += 1
    return max(0, free - len(live))


@contextmanager
def server_capacity(base, count=1):
    """Serialize the count through publication of server.json."""
    with _guard(base):
        free = _free(base)
        if count > free:
            raise RuntimeError(f"{count} runs requested, {free} available (shared limit {LIMIT})")
        yield


@contextmanager
def sweep_workers(base: Path, requested: int):
    with ExitStack() as held:
        with _guard(base):
            count = min(requested, _free(base, held, requested))
            if count < 1:
                raise RuntimeError("no worker slots available")
        yield count
