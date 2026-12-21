"""An isolated, dedicated GUI connection for engine-credited hand crafting.

The Steam user's profile and any existing observer window are never read or
controlled. The dedicated player's fresh join inventory is discarded when its
controller takes over the existing automation character: no second starter kit
enters the production economy.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import sys
from pathlib import Path
from .process_launch import spawn_console_independent
import time
from typing import Any

from .deterministic_state import _atomic_json


PLAYER_NAME = "FactoryAutomaton"
_PROCESSES: dict[str, Any] = {}


BIND_CRAFTING_PLAYER_LUA = r"""
local name=d and d.crafting_player_name or"FactoryAutomaton"
if d and d.detached_actor~=nil then return {status="blocked",reason="actor_detached_server_only",player_name=name} end
local p=nil
if d and d.crafting_player_index then
 p=game.get_player(d.crafting_player_index)
 if not p or p.name~=name or game.get_player(name)~=p then
  return {status="blocked",reason="dedicated_pinned_owner_changed",player_name=name}
 end
else p=game.get_player(name)end
if (not p or not p.connected)and d and not d.crafting_player_index then
 local candidates={}
 for _,candidate in pairs(game.connected_players)do
  if candidate.force==f and candidate.surface==s then candidates[#candidates+1]=candidate end
 end
 if #candidates>1 then return {status="blocked",reason="dedicated_client_identity_ambiguous"}end
 if #candidates==1 then p=candidates[1];name=p.name end
end
if not p or not p.connected then return {status="running",reason="dedicated_client_connecting",player_name=name} end
if d and (not a or not a.valid) and d.crafting_player_index==p.index and p.character and p.character.valid then
 if d.crafting_actor_unit_number and p.character.unit_number~=d.crafting_actor_unit_number then
  return {status="blocked",reason="dedicated_character_replaced",player_name=name}
 end
 d.actor=p.character
 a=d.actor
end
if not d or not a or not a.valid then return {status="blocked",reason="automation_character_missing",player_name=name} end
if a.player and a.player~=p then return {status="blocked",reason="automation_character_owned_by_another_player",player_name=name} end
local spawned=p.character
local discarded={}
if spawned~=a then
 if spawned and spawned.valid then
  for index=1,spawned.get_max_inventory_index() do
   local inventory=spawned.get_inventory(index)
   if inventory then
    for _,item in pairs(inventory.get_contents()) do discarded[item.name]=(discarded[item.name] or 0)+item.count end
   end
  end
 end
 p.set_controller{type=defines.controllers.character,character=a}
 if p.character~=a then return {status="blocked",reason="dedicated_character_bind_failed",player_name=name} end
 if spawned and spawned.valid and spawned~=a then spawned.destroy() end
end
d.crafting_player_index=p.index
d.crafting_player_name=p.name
d.crafting_actor_unit_number=a.unit_number
return {status="ready",player_name=p.name,player_index=p.index,connected=p.connected,
 character_unit_number=a.unit_number,discarded_join_inventory=discarded}
"""


def _identity(pid: int) -> int | None:
    """Process creation time prevents a reused PID from identifying our client."""
    if sys.platform == "linux":
        try:
            # comm in /proc/<pid>/stat may contain spaces and closing parentheses.
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
            if fields[0] in (b"Z", b"X"):
                return None
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            return (int(boot.replace("-", ""), 16) << 64) | int(fields[19])
        except (OSError, IndexError, ValueError):
            return None
    if os.name != "nt":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)
        ):
            return None
        if exited.dwLowDateTime or exited.dwHighDateTime:
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def _park_window(user32, hwnd, title):
    # SW_HIDE alone leaves Factorio drawing every frame. Minimize without
    # activation first so halt-rendering-when-minimized takes effect.
    if (title == "Factorio" or title.startswith("Factorio:")) and not user32.IsIconic(hwnd):
        # The first request on a hidden window only makes it visible.
        if not user32.IsWindowVisible(hwnd):
            user32.ShowWindowAsync(hwnd, 7)
        user32.ShowWindowAsync(hwnd, 7)
        user32.ShowWindowAsync(hwnd, 0)
    elif user32.IsWindowVisible(hwnd):
        user32.ShowWindowAsync(hwnd, 0)


def _hide_client_windows(pid: int, created: int) -> None:
    """Only windows belonging to the exact spawned client PID are hidden."""
    if os.name != "nt":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]

    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and created and _identity(pid) == created:
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title, len(title))
            _park_window(user32, hwnd, title.value)
        return True

    callback = callback_type(visit)
    user32.EnumWindows(callback, 0)


def _view_requested(root: Path, state: dict[str, Any]) -> bool:
    try:
        view = json.loads((root / "client-view.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(view, dict)
        and view.get("visible") is True
        and bool(state.get("creation_time"))
        and view.get("pid") == state.get("pid")
        and view.get("creation_time") == state["creation_time"]
    )


def dropped_log(tail):
    """A disconnect dialog can still respond to window messages."""
    dropped = max(
        tail.rfind(b"You have been dropped from the game."),
        tail.rfind(
            b"You have been disconnected as your computer or network wasn't fast enough to keep up with the server."
        ),
    )
    waiting = tail.rfind(b"to(WaitingForUserToSaveOrQuitAfterServerLeft)")
    return tail.rfind(b"to(InGame)") < dropped < waiting


def client_log_tail(root, state):
    log = root / "data" / "factorio-current.log"
    if log.stat().st_mtime < state["started_at"]:
        return b""
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 8192))
        return stream.read()


def _wait_chain(tid):
    """Windows wct.h. Keep object types and wait durations, never object names."""

    class Node(ctypes.Structure):
        # WAIT_CHAIN_NODE_INFO union, sized for WCHAR[128], LARGE_INTEGER, BOOL.
        _fields_ = [("kind", wintypes.DWORD), ("status", wintypes.DWORD), ("payload", ctypes.c_uint64 * 34)]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.OpenThreadWaitChainSession.restype = wintypes.HANDLE
    api.CloseThreadWaitChainSession.argtypes = [wintypes.HANDLE]
    api.GetThreadWaitChain.argtypes = [
        wintypes.HANDLE,
        ctypes.c_size_t,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(Node),
        ctypes.POINTER(wintypes.BOOL),
    ]
    session = api.OpenThreadWaitChainSession(0, None)
    if not session:
        return {}
    try:
        count, nodes, cycle = wintypes.DWORD(16), (Node * 16)(), wintypes.BOOL()
        if not api.GetThreadWaitChain(session, 0, 0, tid, ctypes.byref(count), nodes, ctypes.byref(cycle)):
            return {"error": ctypes.get_last_error()}
        chain = []
        for node in nodes[: count.value]:
            row = dict(kind=node.kind, status=node.status)
            if node.kind == 8:  # WctThreadType
                thread = (wintypes.DWORD * 4).from_buffer(node.payload)
                row.update(pid=thread[0], tid=thread[1], wait_ms=thread[2])
            chain.append(row)
        return dict(chain=chain, cycle=bool(cycle))
    finally:
        api.CloseThreadWaitChainSession(session)


def hung_client(root):
    """Inspect only the exact owned client's windows, without sending messages."""
    if os.name != "nt":
        return None
    path = Path(root) / "agent-client" / "client-process.json"
    if not path.exists():
        return None
    state = json.loads(path.read_text(encoding="utf-8"))
    pid, created = state["pid"], state["creation_time"]
    if not pid or not created or _identity(pid) != created:
        return None
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsHungAppWindow.argtypes = [wintypes.HWND]
    stalled = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        tid = user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsHungAppWindow(hwnd):
            stalled.append(tid)
            return False
        return True

    user.EnumWindows(visit, 0)
    if stalled and _identity(pid) == created:
        return dict(pid=pid, tid=stalled[0], **_wait_chain(stalled[0]))
    return None


def _show_client_windows(pid: int, creation_time: int, *, activate=True) -> int:
    """Restore only game windows owned by this exact client, once on request."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    for fn in (user32.SetForegroundWindow, user32.IsWindowVisible, user32.IsIconic, user32.IsHungAppWindow):
        fn.argtypes = [wintypes.HWND]
    hung = False
    shown = 0

    def visit(hwnd, _):
        nonlocal shown, hung
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or _identity(pid) != creation_time:
            return True
        title = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title, len(title))
        if title.value == "Factorio" or title.value.startswith("Factorio:"):
            if user32.IsHungAppWindow(hwnd):
                hung = True
                return True
            if _reveal_window(user32, hwnd, activate):
                shown += 1
        return True

    user32.EnumWindows(callback_type(visit), 0)
    return shown or (-1 if hung else 0)


def _reveal_window(user32, hwnd, activate):
    """Avoid cross-thread synchronous resize/restore calls and preserve the user's window placement."""
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        user32.ShowWindowAsync(hwnd, 9 if activate else 4)
        for _ in range(20):
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                break
            time.sleep(0.025)
        else:
            return False
    if activate:
        user32.SetForegroundWindow(hwnd)
    return True


def set_client_visibility(cfg: Any, *, visible: bool = True, activate: bool = True) -> dict[str, Any]:
    """Watch the existing automation connection without a second Steam login."""
    if os.name != "nt":
        return {"status": "blocked", "reason": "window_control_requires_windows"}
    root = (Path(cfg.runtime_dir) / "agent-client").resolve()
    try:
        state = json.loads((root / "client-process.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "blocked", "reason": "no_owned_client"}
    if not isinstance(state, dict):
        return {"status": "blocked", "reason": "no_owned_client"}
    pid, created = state.get("pid"), state.get("creation_time")
    if not pid or not created or _identity(pid) != created:
        return {"status": "blocked", "reason": "owned_client_not_running"}
    _atomic_json(root / "client-view.json", {"pid": pid, "creation_time": created, "visible": visible})
    if visible:
        try:
            if dropped_log(client_log_tail(root, state)):
                return {"status": "running", "reason": "client_disconnected", "pid": pid}
        except (OSError, KeyError, TypeError):
            pass
        shown = _show_client_windows(pid, created, activate=activate)
        if shown == -1:
            return {"status": "blocked", "reason": "client_window_not_responding", "pid": pid}
        if not shown:
            return {"status": "running", "reason": "client_window_not_ready", "pid": pid}
    elif _identity(pid) == created:
        _hide_client_windows(pid, created)
    return {"status": "ready", "pid": pid, "visible": visible, "address": f"{cfg.rcon_host}:{cfg.server_port}"}


def stop_crafting_client(cfg: Any) -> dict[str, Any]:
    """Close only the client whose saved PID and creation time both match."""
    root = (Path(cfg.runtime_dir) / "agent-client").resolve()
    registry = root / "client-process.json"
    if not registry.exists():
        return {"status": "stopped", "reason": "no_owned_client"}
    state = json.loads(registry.read_text(encoding="utf-8"))
    pid = state.get("pid")
    if not pid or not state.get("creation_time") or _identity(pid) != state["creation_time"]:
        return {"status": "stopped", "reason": "owned_client_not_running"}
    # subprocess on Windows uses TerminateProcess for terminate; operate only on
    # a newly opened handle after the creation-time ownership check.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    handle = kernel.OpenProcess(0x1001, False, pid)
    if not handle:
        return {"status": "blocked", "reason": "owned_client_stop_failed", "pid": pid}
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)
        ):
            return {"status": "blocked", "reason": "owned_client_identity_unavailable", "pid": pid}
        identity = (created.dwHighDateTime << 32) | created.dwLowDateTime
        if identity != state["creation_time"]:
            return {"status": "stopped", "reason": "owned_client_not_running"}
        if not kernel.TerminateProcess(handle, 0):
            return {"status": "blocked", "reason": "owned_client_stop_failed", "pid": pid}
    finally:
        kernel.CloseHandle(handle)
    _PROCESSES.pop(str(root), None)
    return {"status": "stopped", "pid": pid}


def client_defaults(cfg: Any, root: Path) -> str:
    data = root / "data"
    install = Path(cfg.factorio_exe).parent.parent.parent
    return "\n".join(
        [
            "; version=13",
            "[path]",
            f"read-data={(install / 'data').as_posix()}",
            f"write-data={data.as_posix()}",
            "",
            "[general]",
            "locale=en",
            "",
            "[other]",
            "check-updates=false",
            "enable-blueprint-storage-cloud-sync=false",
            "",
            "[graphics]",
            "full-screen=false",
            "",
        ]
    )


def prepare_client(cfg: Any) -> tuple[list[str], Path]:
    """Prepare only runtime/agent-client; never copy an authenticated profile."""
    root = (Path(cfg.runtime_dir) / "agent-client").resolve()
    root.mkdir(parents=True, exist_ok=True)
    data = root / "data"
    data.mkdir(exist_ok=True)
    player_data = data / "player-data.json"
    if not player_data.exists():
        player_data.write_text(json.dumps({"service-username": PLAYER_NAME, "service-token": ""}), encoding="utf-8")
    # Steamworks honors this only in this process's working directory. It keeps
    # Steam from relaunching the executable with a different PID/show state.
    # The installed, already licensed Steam binary still initializes Steam.
    (root / "steam_appid.txt").write_text("427520", encoding="ascii")
    mods = root / "mods"
    mods.mkdir(exist_ok=True)
    (mods / "mod-list.json").write_text(
        json.dumps(
            {
                "mods": [
                    {"name": name, "enabled": True}
                    for name in ("base", "elevated-rails", "recycler", "quality", "space-age")
                ]
            }
        ),
        encoding="utf-8",
    )
    config = root / "client-config.ini"
    defaults = client_defaults(cfg, root)
    # Only upgrade our exact minimal template. Leave Factorio's expanded
    # settings and any locally customized files untouched.
    if not config.exists() or config.read_text(encoding="utf-8") == defaults:
        config.write_text(defaults + "\n[sound]\nmaster-volume=0\n", encoding="utf-8")
    command = [
        str(cfg.factorio_exe),
        "--config",
        str(config),
        "--mod-directory",
        str(mods),
        "--disable-migration-window",
        "--disable-audio",
        # The automation uses keyboard and mouse. Avoid DirectInput/HID
        # gamepad enumeration, observed blocking during a fleet-wide hang.
        "--nogamepad",
        "--force-graphics-preset",
        "very-low",
        "--window-size",
        "1280x720",
        "--port",
        "0",
        "--mp-connect",
        f"{cfg.rcon_host}:{cfg.server_port}",
    ]
    settings = Path(cfg.runtime_dir) / "vanilla" / "server-settings.json"
    if settings.exists():
        password = json.loads(settings.read_text(encoding="utf-8")).get("game_password")
        if password:
            command.extend(["--password", password])
    return command, root


def ensure_crafting_player(game: Any) -> dict[str, Any]:
    """Start/poll our own client and bind its controller to the conserved actor.

    Nonblocking: call again while status is running. Failed clients are retried
    with a delay, and connection failure is explicit after 120 seconds.
    """
    cfg = game.cfg
    result = game.query(BIND_CRAFTING_PLAYER_LUA)
    root = (Path(cfg.runtime_dir) / "agent-client").resolve()
    registry = root / "client-process.json"
    state = json.loads(registry.read_text(encoding="utf-8")) if registry.exists() else {}
    process = _PROCESSES.get(str(root))
    live = process is not None and process.poll() is None
    if not live and state.get("pid") and state.get("creation_time"):
        live = _identity(int(state["pid"])) == state["creation_time"]
    owned = bool(
        state.get("pid")
        and state.get("creation_time")
        and (process is None or process.pid == state["pid"])
        and _identity(int(state["pid"])) == state["creation_time"]
    )
    if owned and not _view_requested(root, state):
        _hide_client_windows(int(state["pid"]), state["creation_time"])
    if result.get("status") == "ready":
        return dict(result, pid=state.get("pid"))
    if result.get("status") == "blocked":
        return result
    if live:
        if time.time() - state.get("started_at", time.time()) > 120:
            return {
                "status": "blocked",
                "reason": "dedicated_client_connection_timeout",
                "player_name": PLAYER_NAME,
                "pid": state["pid"],
                "log_path": str(root / "data" / "factorio-current.log"),
            }
        return dict(result, pid=state["pid"])
    if time.time() - state.get("started_at", 0) < 10:
        return {"status": "running", "reason": "dedicated_client_restart_backoff", "player_name": PLAYER_NAME}
    command, root = prepare_client(cfg)
    process = spawn_console_independent(command, cwd=str(root), log_path=root / "client-process.log", hide_window=True)
    _PROCESSES[str(root)] = process
    state = {
        "pid": process.pid,
        "creation_time": _identity(process.pid),
        "started_at": time.time(),
        "player_name": PLAYER_NAME,
    }
    registry.write_text(json.dumps(state), encoding="utf-8")
    return {"status": "running", "reason": "dedicated_client_started", **state}
