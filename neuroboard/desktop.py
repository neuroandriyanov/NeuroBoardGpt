import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
from time import time

from .paths import PROJECT_ROOT
from .workspace import read_state, update_state


WINDOW_KEY = "NeuroBoardGpt.WorkspaceWindow"
WINDOW_ACTION = {"type": "string", "enum": ["show", "hide", "close"]}


def user32():
    if os.name != "nt":
        raise ValueError("Управление окном доступно на Windows.")
    api = ctypes.windll.user32
    api.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    api.GetAncestor.restype = wintypes.HWND
    api.GetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
    api.GetPropW.restype = wintypes.HANDLE
    api.SetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE)
    api.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    api.IsIconic.argtypes = (wintypes.HWND,)
    api.IsWindowVisible.argtypes = (wintypes.HWND,)
    api.SetForegroundWindow.argtypes = (wintypes.HWND,)
    api.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    return api


def attach(root, store):
    if os.name != "nt":
        return
    api = user32()
    root.update_idletasks()
    hwnd = api.GetAncestor(root.winfo_id(), 2)
    pid = os.getpid()
    if hwnd and api.SetPropW(hwnd, WINDOW_KEY, pid):
        dark = ctypes.c_int(1)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        dwm(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        with store.connect(write=True) as db:
            update_state(db, "desktop", {"hwnd": hwnd, "pid": pid, "started_at": 0})


def status(api, db):
    saved = read_state(db, "desktop")
    hwnd = saved.get("hwnd")
    opened = bool(hwnd and api.GetPropW(hwnd, WINDOW_KEY) == saved["pid"])
    launching = not opened and time() - saved.get("started_at", 0) < 20
    return {"open": opened, "launching": launching, "visible": opened and bool(api.IsWindowVisible(hwnd)),
            "pid": saved.get("pid") if opened or launching else None}, hwnd


def get_window(store):
    api = user32()
    with store.connect() as db:
        return status(api, db)[0]


def set_window(store, kind, action):
    if action not in WINDOW_ACTION["enum"]:
        raise ValueError("Действие окна должно быть show, hide или close.")
    api = user32()
    with store.connect(write=True) as db:
        current, hwnd = status(api, db)
        if action == "show" and not current["open"] and not current["launching"]:
            executable = Path(sys.executable).with_name("pythonw.exe")
            command = [str(executable), str(PROJECT_ROOT / "run-library.py"), "--data-dir", str(store.root)]
            if kind != "library":
                command.append(f"--{kind}")
            if kind in ("schematic", "board"):
                command.extend(("--library-dir", str(store.library.root)))
            child = subprocess.Popen(command, cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            update_state(db, "desktop", {"hwnd": None, "pid": child.pid, "started_at": time()})
            return status(api, db)[0]
    if current["open"]:
        if action == "show":
            api.ShowWindow(hwnd, 9 if api.IsIconic(hwnd) else 5)
            api.SetForegroundWindow(hwnd)
        elif action == "hide":
            api.ShowWindow(hwnd, 0)
        elif not api.PostMessageW(hwnd, 0x0010, 0, 0):
            raise OSError("Окно не приняло команду закрытия.")
    return {**get_window(store), "close_requested": action == "close" and current["open"]}
