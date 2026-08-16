"""Output sink the gesture engine drives.

In trackpad mode the daemon publishes exactly one synthetic device: a relative
mouse. The touchscreen's own touches never reach the compositor at all — the
daemon holds an exclusive grab on the panel and translates everything into
pointer motion, buttons, wheel and key chords.

That is a deliberate simplification over forwarding touches. There is one
pointer, it goes where you push it, and clicks land where it is.
"""

import time

from .constants import (
    BTN_LEFT,
    BTN_MIDDLE,
    BTN_RIGHT,
    EV_KEY,
    EV_REL,
    KEY_EQUAL,
    KEY_LEFTCTRL,
    KEY_LEFTMETA,
    KEY_MINUS,
    REL_HWHEEL,
    REL_WHEEL,
    REL_X,
    REL_Y,
)
from .linuxinput import UinputDevice


class Output:
    """Interface the engine talks to. See FakeOutput in the tests."""

    def move_rel(self, dx, dy): ...
    def scroll(self, horizontal, vertical): ...
    def click(self): ...
    def right_click(self): ...
    def button_down(self): ...
    def button_up(self): ...
    def zoom(self, notches): ...
    def zoom_end(self): ...
    def set_bypass(self, enabled): ...


class UinputOutput(Output):
    def __init__(self, source, config, on_bypass=None):
        self.cfg = config
        self.on_bypass = on_bypass
        self._ctrl_held = False
        self._meta_held = False
        self._pressed = False

        self.mouse = UinputDevice(
            "SteamOS Touch Gestures Pointer",
            keys=(BTN_LEFT, BTN_RIGHT, BTN_MIDDLE,
                  KEY_LEFTCTRL, KEY_LEFTMETA, KEY_EQUAL, KEY_MINUS),
            rels=(REL_X, REL_Y, REL_WHEEL, REL_HWHEEL),
        )

    # ------------------------------------------------------------------ motion
    def move_rel(self, dx, dy):
        events = []
        if dx:
            events.append((EV_REL, REL_X, int(dx)))
        if dy:
            events.append((EV_REL, REL_Y, int(dy)))
        self.mouse.emit(events)

    def scroll(self, horizontal, vertical):
        events = []
        if horizontal:
            events.append((EV_REL, REL_HWHEEL, int(horizontal)))
        if vertical:
            events.append((EV_REL, REL_WHEEL, int(vertical)))
        self.mouse.emit(events)

    # ----------------------------------------------------------------- buttons
    def button_down(self):
        if self._pressed:
            return
        self._pressed = True
        self.mouse.emit([(EV_KEY, BTN_LEFT, 1)])

    def button_up(self):
        if not self._pressed:
            return
        self._pressed = False
        self.mouse.emit([(EV_KEY, BTN_LEFT, 0)])

    def click(self):
        self.mouse.emit([(EV_KEY, BTN_LEFT, 1)])
        time.sleep(0.012)
        self.mouse.emit([(EV_KEY, BTN_LEFT, 0)])

    def right_click(self):
        self.mouse.emit([(EV_KEY, BTN_RIGHT, 1)])
        time.sleep(0.012)
        self.mouse.emit([(EV_KEY, BTN_RIGHT, 0)])

    # -------------------------------------------------------------------- zoom
    def zoom(self, notches):
        """Zoom in (notches > 0) or out (notches < 0).

        In "desktop" mode this taps KWin's Zoom effect shortcuts, Meta+= and
        Meta+-. The modifier is held for the whole gesture rather than pressed
        per step: fewer events, and it guarantees a real chord. A bare Meta
        press and release with nothing in between opens the app launcher.
        """
        count = min(abs(int(notches)), 12)
        if not count:
            return

        if self.cfg.zoom_mode == "app":
            if not self._ctrl_held:
                self.mouse.emit([(EV_KEY, KEY_LEFTCTRL, 1)])
                self._ctrl_held = True
                time.sleep(0.008)
            step = 1 if notches > 0 else -1
            for _ in range(count):
                self.mouse.emit([(EV_REL, REL_WHEEL, step)])
            return

        if not self._meta_held:
            self.mouse.emit([(EV_KEY, KEY_LEFTMETA, 1)])
            self._meta_held = True
            time.sleep(0.008)
        key = KEY_EQUAL if notches > 0 else KEY_MINUS
        for _ in range(count):
            self.mouse.emit([(EV_KEY, key, 1)])
            time.sleep(0.006)
            self.mouse.emit([(EV_KEY, key, 0)])
            time.sleep(0.006)

    def zoom_end(self):
        if self._ctrl_held:
            self.mouse.emit([(EV_KEY, KEY_LEFTCTRL, 0)])
            self._ctrl_held = False
        if self._meta_held:
            self.mouse.emit([(EV_KEY, KEY_LEFTMETA, 0)])
            self._meta_held = False

    # ------------------------------------------------------------------ bypass
    def set_bypass(self, enabled):
        self.zoom_end()
        self.button_up()
        if self.on_bypass:
            self.on_bypass(enabled)

    def close(self):
        self.zoom_end()
        self.button_up()
        self.mouse.close()
