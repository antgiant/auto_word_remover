"""Shared GPU lock: a VRAM-aware admission gate for machines that run several
GPU tools (a local image/video generator, a speech-to-text pipeline, a
renderer, ...) on one GPU.

Every holder declares how much VRAM it needs (`vram_mb=`). Any set of holders
whose declared VRAM adds up to no more than the GPU's budget (total VRAM minus
a small reserve for the display/driver) runs at the same time; a request that
doesn't fit waits, strictly first-come-first-served, until enough is released.
A holder that does NOT declare `vram_mb` is *exclusive*: it needs the whole
GPU, so it waits for everyone else and blocks everyone else - exactly the old
single-mutex behaviour. Undeclared callers therefore stay safe.

Stdlib only (no torch/numpy/psutil), so every venv on the machine can import
this file directly by adding this folder to `sys.path` - no install step, no
shared dependency to keep in sync across tools that otherwise don't share a
Python environment.

State (all next to this script):
  gpu_holders/*.hold   one JSON file per current holder (pid, owner, reason,
                       acquired, vram_mb or null for exclusive), written
                       atomically. A holder left behind by a dead process
                       (crash, kill, reboot) is detected via a Windows
                       PID-liveness check and reclaimed automatically.
  gpu_queue/*.ticket   FIFO ticket queue (arrival order, so a big job can't be
                       starved by a stream of small ones).
  gpu.admit            tiny guard file held for milliseconds while "does it
                       fit? then record me" runs, so two waiters can't both
                       claim the last free VRAM.
  gpu.lock             legacy single-mutex file from before VRAM sharing; if an
                       old process still has one, it is honoured as exclusive.

Total VRAM comes from `nvidia-smi` (override with env GPU_LOCK_TOTAL_MB). The
reserve defaults to 512 MB (override with GPU_LOCK_RESERVE_MB). If total VRAM
can't be determined, every holder is treated as exclusive.

Declared VRAM is a promise, not a measurement: be honest and a little
generous (weights + activations/KV + CUDA context, ~300-500 MB each). VRAM
used by programs that don't go through this lock isn't seen - raise
GPU_LOCK_RESERVE_MB if something else (desktop apps, a resident Ollama model)
permanently takes a slice.

Usage (in-process, from a sibling project in this repo):

    import sys, pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "gpu_lock"))
    import gpu_lock
    with gpu_lock.hold("my-tool", f"transcribing {path.name}", vram_mb=5000):
        ...actual GPU work...

Usage (wrapping an external process, e.g. a renderer launched as its own exe):

    python gpu_lock.py run --owner my-renderer --reason "scene.blend" --vram-mb 6000 -- ^
        C:\\Path\\To\\renderer.exe -b -P script.py

CLI: `status` (who holds what, VRAM used/free), `release --force` (manual
recovery if stale-holder auto-repair ever needs a hand), `run [--vram-mb N] --
<command...>` (acquire, run a subprocess with the lock held, release, forward
its exit code; omit --vram-mb for exclusive).
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LEGACY_LOCK_PATH = os.path.join(HERE, "gpu.lock")   # pre-VRAM-sharing single mutex; honoured as exclusive
LOCK_PATH = LEGACY_LOCK_PATH                        # kept for any caller that imported the old name
HOLDERS_DIR = os.path.join(HERE, "gpu_holders")     # one .hold file per current holder
QUEUE_DIR = os.path.join(HERE, "gpu_queue")         # FIFO ticket queue - see _live_tickets()/acquire()
ADMIT_PATH = os.path.join(HERE, "gpu.admit")        # short-lived guard around check-fit-and-record

POLL_INTERVAL_S = 2.0
STATUS_EVERY_S = 20.0
ADMIT_STALE_S = 30.0
DEFAULT_RESERVE_MB = 512

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    # A successful OpenProcess() alone does NOT mean the process is still
    # running - Windows can keep the process object (and its PID) openable
    # for a while after it has exited, e.g. right after a forceful
    # TerminateProcess/Stop-Process -Force leaves a dangling handle
    # elsewhere. Confirmed reproducible: OpenProcess() returned a valid
    # handle for a PID Get-Process could no longer find at all. The actual
    # liveness signal is the exit code.
    exit_code = ctypes.wintypes.DWORD()
    ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
    ctypes.windll.kernel32.CloseHandle(handle)
    return bool(ok) and exit_code.value == STILL_ACTIVE


# --------------------------------------------------------------------------
# VRAM capacity
# --------------------------------------------------------------------------

_total_mb_cache: int | None | bool = False   # False = not probed yet


def total_vram_mb() -> int | None:
    """Total VRAM of the (first) GPU in MB, or None if it can't be determined
    (then every holder is treated as exclusive)."""
    global _total_mb_cache
    if _total_mb_cache is not False:
        return _total_mb_cache  # type: ignore[return-value]
    value: int | None = None
    env = os.environ.get("GPU_LOCK_TOTAL_MB")
    if env:
        with contextlib.suppress(ValueError):
            value = int(float(env))
    if value is None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            value = int(float(out.strip().splitlines()[0]))
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            value = None
    _total_mb_cache = value
    return value


def budget_mb() -> int | None:
    """VRAM available to holders (total minus the driver/display reserve)."""
    total = total_vram_mb()
    if total is None:
        return None
    try:
        reserve = int(float(os.environ.get("GPU_LOCK_RESERVE_MB", DEFAULT_RESERVE_MB)))
    except ValueError:
        reserve = DEFAULT_RESERVE_MB
    return max(total - reserve, 1)


def _normalize_request(vram_mb: int | float | None) -> int | None:
    """Declared VRAM -> int MB, or None meaning exclusive (undeclared, unknown
    GPU size, or at least the whole budget)."""
    budget = budget_mb()
    if vram_mb is None or budget is None:
        return None
    need = int(vram_mb)
    if need <= 0:
        need = 1
    return None if need >= budget else need


def _cost(holder: dict, budget: int) -> int:
    v = holder.get("vram_mb")
    return budget if v is None else min(int(v), budget)


# --------------------------------------------------------------------------
# holders
# --------------------------------------------------------------------------

def _read_json(path: str) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, PermissionError, json.JSONDecodeError, OSError):
        return None


def _live_holders(reclaim: bool = True) -> list[dict]:
    """Every current holder (each dict has 'path' added), with holders of dead
    processes removed first when `reclaim`. A legacy gpu.lock from an
    old-version process is included as an exclusive holder."""
    holders: list[dict] = []
    try:
        names = sorted(os.listdir(HOLDERS_DIR))
    except FileNotFoundError:
        names = []
    for name in names:
        if not name.endswith(".hold"):
            continue
        path = os.path.join(HOLDERS_DIR, name)
        h = _read_json(path)
        if h is None:
            continue            # vanished or (rarely) mid-write: next poll sees it
        pid = h.get("pid", -1)
        if not _pid_alive(pid):
            if reclaim:
                print(f"[gpu_lock] stale holder from dead process pid={pid} "
                      f"({h.get('owner')}: {h.get('reason')}) - reclaiming", flush=True)
                with contextlib.suppress(FileNotFoundError, PermissionError):
                    os.remove(path)
            continue
        h["path"] = path
        holders.append(h)
    legacy = _read_json(LEGACY_LOCK_PATH)
    if legacy is not None:
        if _pid_alive(legacy.get("pid", -1)):
            legacy["vram_mb"] = None
            legacy["path"] = LEGACY_LOCK_PATH
            legacy["legacy"] = True
            holders.append(legacy)
        elif reclaim:
            print(f"[gpu_lock] stale legacy lock from dead process pid={legacy.get('pid')} "
                  f"({legacy.get('owner')}: {legacy.get('reason')}) - reclaiming", flush=True)
            with contextlib.suppress(FileNotFoundError, PermissionError):
                os.remove(LEGACY_LOCK_PATH)
    return holders


def _fits(holders: list[dict], need: int | None) -> bool:
    budget = budget_mb()
    if budget is None:
        return not holders
    used = sum(_cost(h, budget) for h in holders)
    return used + (budget if need is None else need) <= budget


def _vram_text(h: dict) -> str:
    v = h.get("vram_mb")
    return "exclusive" if v is None else f"{int(v)} MB"


def _describe(holder: dict) -> str:
    held_for = int(time.time() - holder.get("acquired", time.time()))
    return (f"{holder.get('owner')} - {holder.get('reason')} "
            f"(held {held_for}s, pid {holder.get('pid')}, {_vram_text(holder)})")


def _describe_all(holders: list[dict]) -> str:
    return "; ".join(_describe(h) for h in holders) if holders else "nobody"


@contextlib.contextmanager
def _admit_guard():
    """Brief mutual exclusion around 'check it fits + record the holder'."""
    while True:
        try:
            fd = os.open(ADMIT_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError):
            # Same Windows quirk as before: PermissionError can mean another
            # process is mid-delete of this path. Either way: retry, and break
            # a guard whose owner died or that has been held implausibly long.
            owner = _read_json(ADMIT_PATH)
            stale = False
            try:
                age = time.time() - os.path.getmtime(ADMIT_PATH)
                stale = age > ADMIT_STALE_S or (owner is not None and not _pid_alive(owner.get("pid", -1))
                                                and age > 1.0)
            except OSError:
                pass
            if stale:
                with contextlib.suppress(FileNotFoundError, PermissionError):
                    os.remove(ADMIT_PATH)
            else:
                time.sleep(0.05)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid()}, f)
        break
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError, PermissionError):
            os.remove(ADMIT_PATH)


def _ticket_pid(name: str) -> int | None:
    """Parse the pid back out of a ticket filename ("{ts:020d}_{pid}.ticket") -
    used to prune tickets left behind by a process that died while queued
    (killed, crashed) before it ever reached the front and removed its own."""
    try:
        return int(name.rsplit(".", 1)[0].split("_", 1)[1])
    except (IndexError, ValueError):
        return None


def _live_tickets() -> list[str]:
    """Every still-queued ticket, oldest first, with any belonging to a dead
    process pruned first (same PID-liveness check as the holders')."""
    try:
        names = sorted(os.listdir(QUEUE_DIR))
    except FileNotFoundError:
        return []
    live = []
    for name in names:
        pid = _ticket_pid(name)
        if pid is not None and not _pid_alive(pid):
            with contextlib.suppress(FileNotFoundError, PermissionError):
                os.remove(os.path.join(QUEUE_DIR, name))
            continue
        live.append(name)
    return live


# --------------------------------------------------------------------------
# acquire / release
# --------------------------------------------------------------------------

class Lease:
    """A held slice of the GPU. Returned by acquire(); release() gives it back."""

    def __init__(self, owner: str, reason: str, vram_mb: int | None, path: str):
        self.owner, self.reason, self.vram_mb, self.path = owner, reason, vram_mb, path
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        with _leases_mu:
            if self in _leases:
                _leases.remove(self)
        # PermissionError alongside FileNotFoundError: Windows can refuse a
        # delete while another process has the file open for even a moment
        # (e.g. a waiter's status read mid-read, or a racing stale-reclaim on
        # a dead-looking holder), even though this is our own file (confirmed
        # live 2026-10-01: an unsuppressed one lost 6.5h of progress). Safe to
        # swallow: if the file truly didn't go away, our process is about to
        # exit regardless and the next waiter's dead-PID reclaim clears it.
        with contextlib.suppress(FileNotFoundError, PermissionError):
            os.remove(self.path)


_leases: list[Lease] = []
_leases_mu = threading.Lock()


def acquire(owner: str, reason: str, timeout: float | None = None,
            vram_mb: int | float | None = None) -> Lease:
    """Block until `vram_mb` of GPU memory is ours (None = the whole GPU,
    exclusive). Prints a status line as soon as we have to wait, then a
    heartbeat every STATUS_EVERY_S while still waiting. Returns a Lease (also
    remembered process-wide, so a bare release() with no argument still works
    for callers that treat acquire()/release() as a pair).

    Takes a FIFO queue ticket before ever touching the holders, so under 3+-way
    contention a waiter is served in arrival order instead of racing every
    other waiter the instant VRAM frees - a plain race let a waiter that showed
    up LATER keep winning indefinitely against one that had been queued
    longest, starving it (confirmed live 2026-09-30: one clean.py run sat
    queued 6+ hours). Only the ticket at the FRONT of the queue is considered
    for admission, and it waits there until it fits, so a big job is never
    starved by a stream of small ones that happen to fit around it. Every
    acquirer takes a ticket, even on the uncontended fast path, so a brand-new
    caller can never jump a queue that already has someone in it."""
    need = _normalize_request(vram_mb)
    os.makedirs(QUEUE_DIR, exist_ok=True)
    os.makedirs(HOLDERS_DIR, exist_ok=True)
    ticket_name = f"{time.time_ns():020d}_{os.getpid()}.ticket"
    ticket_path = os.path.join(QUEUE_DIR, ticket_name)
    with open(ticket_path, "w", encoding="utf-8"):
        pass
    try:
        start = time.time()
        announced = False
        last_status = 0.0
        want = "the whole GPU" if need is None else f"{need} MB of VRAM"
        while True:
            live = _live_tickets()
            ahead = live.index(ticket_name) if ticket_name in live else len(live)
            blocker = ""
            if ahead == 0:
                with _admit_guard():
                    holders = _live_holders()
                    if _fits(holders, need):
                        lease = _record_holder(owner, reason, need)
                        break
                blocker = f"behind {_describe_all(holders)}"
            else:
                blocker = f"queued behind {ahead} other waiter(s)"
            now = time.time()
            if not announced:
                print(f"[gpu_lock] GPU busy - {owner} needs {want}, {blocker}", flush=True)
                announced = True
                last_status = now
            elif now - last_status >= STATUS_EVERY_S:
                print(f"[gpu_lock] still waiting ({int(now - start)}s) for {want}, {blocker}", flush=True)
                last_status = now
            if timeout is not None and now - start > timeout:
                raise TimeoutError(f"gpu_lock: timed out after {timeout}s waiting for {want}, {blocker}")
            time.sleep(POLL_INTERVAL_S)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(ticket_path)
    if announced:
        print(f"[gpu_lock] {owner} acquired {want} after waiting {int(time.time() - start)}s "
              f"- {reason}", flush=True)
    return lease


def _record_holder(owner: str, reason: str, need: int | None) -> Lease:
    name = f"{time.time_ns():020d}_{os.getpid()}.hold"
    path = os.path.join(HOLDERS_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "owner": owner, "reason": reason,
                   "acquired": time.time(), "vram_mb": need}, f)
    os.replace(tmp, path)    # atomic: readers never see a half-written holder
    lease = Lease(owner, reason, need, path)
    with _leases_mu:
        _leases.append(lease)
    return lease


def release(lease: Lease | None = None) -> None:
    """Give back `lease`, or (no argument) the most recent lease this process
    still holds. Never touches anyone else's holder."""
    if lease is None:
        with _leases_mu:
            lease = _leases[-1] if _leases else None
    if lease is not None:
        lease.release()


@contextlib.contextmanager
def hold(owner: str, reason: str, timeout: float | None = None,
         vram_mb: int | float | None = None):
    """Context manager: acquire `vram_mb` of the GPU (None = exclusive),
    announce it, always release."""
    lease = acquire(owner, reason, timeout=timeout, vram_mb=vram_mb)
    share = "the whole GPU" if lease.vram_mb is None else f"{lease.vram_mb} MB of VRAM"
    print(f"[gpu_lock] {owner} holding {share} - {reason}", flush=True)
    try:
        yield lease
    finally:
        lease.release()
        print(f"[gpu_lock] {owner} released the GPU", flush=True)


# --------------------------------------------------------------------------
# inspection
# --------------------------------------------------------------------------

def free_vram_mb() -> int | None:
    """Declared-VRAM still unreserved right now (None if GPU size unknown)."""
    budget = budget_mb()
    if budget is None:
        return None
    return max(budget - sum(_cost(h, budget) for h in _live_holders(reclaim=False)), 0)


def can_fit(vram_mb: int | float | None) -> bool:
    """Would a request for `vram_mb` (None = exclusive) be admitted right now,
    with nobody queued ahead? Non-blocking; for callers that want to fail fast
    instead of waiting."""
    if _live_tickets():
        return False
    return _fits(_live_holders(reclaim=False), _normalize_request(vram_mb))


def status() -> str:
    """"GPU free", or "GPU held by <holder>[; <holder>...]" with each holder's
    VRAM, plus a free-VRAM note when sharing. The two prefixes are relied on by
    batch scripts that show a "Currently Processing" line."""
    holders = _live_holders(reclaim=False)
    if not holders:
        return "GPU free"
    text = "GPU held by " + "; ".join(_describe(h) for h in holders)
    free = free_vram_mb()
    if free is not None and any(h.get("vram_mb") is not None for h in holders):
        text += f" [{free} MB VRAM still free]"
    return text


def _cli(argv: list[str]) -> int:
    if not argv or argv[0] == "status":
        print(status())
        budget = budget_mb()
        if budget is not None:
            print(f"budget {budget} MB of {total_vram_mb()} MB total; "
                  f"{free_vram_mb()} MB unreserved; {len(_live_tickets())} queued")
        return 0
    if argv[0] == "release":
        force = "--force" in argv[1:]
        if not force:
            print("refusing to release without --force (this removes EVERY holder even if something "
                  "still believes it holds the GPU)", file=sys.stderr)
            return 2
        with contextlib.suppress(FileNotFoundError):
            os.remove(LEGACY_LOCK_PATH)
        for h in _live_holders(reclaim=False):
            with contextlib.suppress(FileNotFoundError, PermissionError):
                os.remove(h["path"])
        print("all holders forcibly released")
        return 0
    if argv[0] == "run":
        rest = argv[1:]
        owner, reason, vram = "unknown", "unspecified", None
        if "--owner" in rest:
            owner = rest[rest.index("--owner") + 1]
        if "--reason" in rest:
            reason = rest[rest.index("--reason") + 1]
        if "--vram-mb" in rest:
            vram = float(rest[rest.index("--vram-mb") + 1])
        if "--" not in rest:
            print("usage: gpu_lock.py run --owner NAME --reason TEXT [--vram-mb N] -- <command...>",
                  file=sys.stderr)
            return 2
        command = rest[rest.index("--") + 1:]
        if not command:
            print("no command given after --", file=sys.stderr)
            return 2
        with hold(owner, reason, vram_mb=vram):
            return subprocess.run(command).returncode
    print(f"unknown command: {argv[0]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
