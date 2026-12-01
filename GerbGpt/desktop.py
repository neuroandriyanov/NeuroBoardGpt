from time import monotonic, sleep
from uuid import uuid4

from neuroboard.desktop import WINDOW_ACTION, get_window, set_window
from neuroboard.workspace import read_state, update_state


COMMAND = "gerber/window_command"


def window_command(db):
    return read_state(db, COMMAND)


def control_window(session, action):
    if action not in WINDOW_ACTION["enum"]:
        raise ValueError("Действие окна должно быть show, hide или close.")
    current = get_window(session)
    if not current["open"]:
        return set_window(session, "gerber", action)
    command = {"id": uuid4().hex, "pid": current["pid"], "action": action}
    with session.connect(write=True) as db:
        update_state(db, COMMAND, command)
    checks = {"show": lambda state: state["visible"], "hide": lambda state: not state["visible"],
              "close": lambda state: not state["open"]}
    deadline = monotonic() + 2
    while monotonic() < deadline:
        current = get_window(session)
        if checks[action](current):
            return {**current, "requested": action, "pending": False}
        sleep(.05)
    return {**get_window(session), "requested": action, "pending": True}
