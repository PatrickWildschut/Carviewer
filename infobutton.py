import threading
import time

LONG_PRESS_SECONDS = 1.0
DOUBLE_CLICK_SECONDS = 0.4


class InfoButton:
    """Splits the info button into short presses (fired on release) and long presses.

    A long press ticks once per LONG_PRESS_SECONDS while the button is held, the first
    tick at the moment the hold counts as long.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._down = False
        self._down_since = 0.0
        self._ticks_seen = 0
        self._short_pending = False
        self._long_pending = 0
        # cruise click detection: a short press is held back until it is known whether a second follows
        self._click_count = 0         # short presses in the current click sequence
        self._last_release = 0.0
        self._cruise_click = None     # 1, 2 or 3 clicks waiting to be collected

    def _update(self, pressed):
        pressed = not pressed  # raw reading is inverted: 0 means pressed
        now = time.monotonic()
        if pressed and not self._down:
            self._down = True
            self._down_since = now
            self._ticks_seen = 0
            if self._click_count and now - self._last_release > DOUBLE_CLICK_SECONDS:
                self._emit_clicks()
        elif pressed:
            ticks = int((now - self._down_since) / LONG_PRESS_SECONDS)
            if ticks > self._ticks_seen:
                self._long_pending += ticks - self._ticks_seen
                self._ticks_seen = ticks
                # press turned into a long press: not a click at all
                self._click_count = 0
        elif self._down:
            self._down = False
            if self._ticks_seen == 0:
                self._short_pending = True
                self._click_count += 1
                self._last_release = now
        if (self._click_count and not self._down
                and now - self._last_release > DOUBLE_CLICK_SECONDS):
            self._emit_clicks()

    def _emit_clicks(self):
        self._cruise_click = min(self._click_count, 3)
        self._click_count = 0

    def short_pressed(self, pressed):
        with self._lock:
            self._update(pressed)
            result, self._short_pending = self._short_pending, False
            return result

    def cruise_click(self, pressed):
        # number of clicks (1-3), reported once the click window has passed, or None
        with self._lock:
            self._update(pressed)
            result, self._cruise_click = self._cruise_click, None
            return result

    def long_ticks(self, pressed):
        # number of long press ticks since the last call
        with self._lock:
            self._update(pressed)
            result, self._long_pending = self._long_pending, 0
            return result

    def held(self, pressed):
        # True while the button is down
        with self._lock:
            self._update(pressed)
            return self._down
