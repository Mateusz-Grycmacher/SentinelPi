"""Armed / disarmed state with exit and entry delays.

    DISARMED  detection and the preview keep running, but nothing is recorded and no alert is sent
    ARMING    exit delay after "arm" (time to leave and lock the door); detections are ignored
    ARMED     an intrusion starts the entry delay: recording starts at once, the alert goes out
              when the delay ends without "disarm" (time to open the door and disarm on the phone)

The state is saved to a file, so a power cut or a container restart keeps the system armed. Arming
and disarming come from the web panel (HTTP threads) while the main loop calls update(), hence the
lock.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

DISARMED = "DISARMED"
ARMING = "ARMING"
ARMED = "ARMED"

ENTRY = "ENTRY"  # update(): an intrusion started the entry delay
ALERT = "ALERT"  # update(): send the alert now


class Arming:
    def __init__(self, exit_delay=60.0, entry_delay=30.0, state_file=None, default_armed=True, clock=time.time):
        self.exit_delay = max(0.0, float(exit_delay))
        self.entry_delay = max(0.0, float(entry_delay))
        self.state_file = Path(state_file) if state_file else None
        self.clock = clock
        self._lock = threading.Lock()
        self._armed, self._armed_at = default_armed, 0.0  # armed long ago: no exit delay
        self._pending = {}  # kind -> time when its entry delay ends
        self._episode = set()  # kinds whose current alarm already started an entry delay / alert
        self._was_armed = None
        self._load()

    # -- control (web panel) -----------------------------------------------------------------
    def arm(self, source="panel"):
        with self._lock:
            if not self._armed:
                self._armed, self._armed_at = True, self.clock()
                self._pending, self._episode = {}, set()
                self._save()
                log.warning("System armed by %s, exit delay %.0f s", source, self.exit_delay)
            return self._status(self.clock())

    def disarm(self, source="panel"):
        with self._lock:
            if self._armed:
                cancelled = bool(self._pending)
                self._armed, self._pending, self._episode = False, {}, set()
                self._save()
                log.warning("System disarmed by %s%s", source, " (pending alert cancelled)" if cancelled else "")
            return self._status(self.clock())

    def status(self):
        with self._lock:
            return self._status(self.clock())

    @property
    def mode(self):
        with self._lock:
            return self._mode(self.clock())

    # -- main loop ---------------------------------------------------------------------------
    def update(self, intrusion, now=None, kind="person"):
        """Feed the state of one alarm (``kind``: person, motion) every frame; returns ENTRY, ALERT or None."""
        with self._lock:
            now = self.clock() if now is None else now
            if self._mode(now) != ARMED:
                self._pending.pop(kind, None)
                self._episode.discard(kind)
                return None
            event = None
            if not intrusion:
                self._episode.discard(kind)  # the next intrusion is a new one (and may alert again)
            elif kind not in self._episode:
                self._episode.add(kind)
                if self.entry_delay <= 0:
                    return ALERT
                if kind not in self._pending:
                    self._pending[kind] = now + self.entry_delay
                    log.warning("%s while armed: alert in %.0f s unless disarmed", kind.capitalize(), self.entry_delay)
                    event = ENTRY
            # The alert goes out even if the intruder left the view during the entry delay.
            if kind in self._pending and now >= self._pending[kind]:
                del self._pending[kind]
                log.warning("Entry delay over without disarming: %s alert", kind)
                return ALERT
            return event

    # -- internals ---------------------------------------------------------------------------
    def _mode(self, now):
        if not self._armed:
            mode = DISARMED
        elif now < self._armed_at + self.exit_delay:
            mode = ARMING
        else:
            mode = ARMED
        if mode == ARMED and self._was_armed is False:
            log.warning("Exit delay over: system armed")
        self._was_armed = mode == ARMED
        return mode

    def _status(self, now):
        mode = self._mode(now)
        status = {"mode": mode, "exit_left": 0.0, "entry_left": None}
        if mode == ARMING:
            status["exit_left"] = round(self._armed_at + self.exit_delay - now, 1)
        if mode == ARMED and self._pending:
            status["entry_left"] = round(max(0.0, min(self._pending.values()) - now), 1)
        return status

    def _load(self):
        if not self.state_file:
            return
        try:
            data = json.loads(self.state_file.read_text())
            self._armed, self._armed_at = bool(data["armed"]), float(data.get("armed_at", 0.0))
        except FileNotFoundError:
            log.info("No saved arming state: starting %s", "armed" if self._armed else "disarmed")
        except (OSError, ValueError, KeyError, TypeError) as e:
            # A broken file must not leave the system disarmed.
            log.error("Arming state file unreadable (%s): starting armed", e)
            self._armed, self._armed_at = True, 0.0

    def _save(self):
        if not self.state_file:
            return
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"armed": self._armed, "armed_at": self._armed_at}))
            os.replace(tmp, self.state_file)
        except OSError as e:
            log.error("Could not save the arming state: %s", e)
