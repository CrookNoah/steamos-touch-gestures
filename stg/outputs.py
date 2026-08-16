"""Output sinks the gesture engine drives.

Three synthetic devices are published, because one device cannot sanely be a
touchscreen, a relative mouse and an absolute pointer at once:

``touch``    a clone of the real digitiser. Single-finger input is forwarded
             here verbatim, so taps, drags, flick-scrolling, text selection and
             the compositor's own long-press behaviour keep working. It reuses
             the real device's name and USB ids so any udev/hwdb calibration
             quirk that matches the panel also matches the clone.
``mouse``    relative pointer used for two-finger cursor dragging and for
             Ctrl+wheel zooming.
``pointer``  absolute pointer, used only to place the cursor under your finger
             before a synthetic right click. Under Wayland a touch event does
             not move the pointer, so a right click would otherwise land
             wherever the cursor happened to be.
"""

import time

from .constants import (
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    ABS_POINTER_RANGE,
    ABS_X,
    ABS_Y,
    BTN_LEFT,
    BTN_MIDDLE,
    BTN_RIGHT,
    BTN_TOUCH,
    EV_ABS,
    EV_KEY,
    EV_REL,
    INPUT_PROP_DIRECT,
    KEY_EQUAL,
    KEY_LEFTCTRL,
    KEY_LEFTMETA,
    KEY_MINUS,
    REL_WHEEL,
    REL_X,
    REL_Y,
)
from .linuxinput import UinputDevice


class Output:
    """Interface the engine talks to. See FakeOutput in the tests."""

    def touch_down(self, x, y): ...
    def touch_move(self, x, y): ...
    def touch_up(self): ...
    def touch_tap(self, x, y): ...
    def move_rel(self, dx, dy): ...
    def move_abs(self, x, y): ...
    def zoom(self, notches): ...
    def zoom_end(self): ...
    def right_click_at(self, x, y): ...
    def button_down(self): ...
    def button_up(self): ...
    def set_bypass(self, enabled): ...


class UinputOutput(Output):
    def __init__(self, source, config, on_bypass=None):
        self.cfg = config
        self.on_bypass = on_bypass
        self._ctrl_held = False
        self._meta_held = False
        self._touch_id = 0
        self._touching = False
        self._last_abs = None

        x = source.absinfo(ABS_MT_POSITION_X)
        y = source.absinfo(ABS_MT_POSITION_Y)
        bus, vendor, product, version = source.ids

        self.touch = UinputDevice(
            source.name,
            keys=(BTN_TOUCH,),
            absaxes=(
                (ABS_X, x),
                (ABS_Y, y),
                (ABS_MT_POSITION_X, x),
                (ABS_MT_POSITION_Y, y),
                (ABS_MT_SLOT, {"min": 0, "max": 9}),
                (ABS_MT_TRACKING_ID, {"min": 0, "max": 65535}),
            ),
            props=(INPUT_PROP_DIRECT,),
            bustype=bus,
            vendor=vendor,
            product=product,
            version=version,
        )
        self.mouse = UinputDevice(
            "SteamOS Touch Gestures Pointer",
            keys=(BTN_LEFT, BTN_RIGHT, BTN_MIDDLE,
                  KEY_LEFTCTRL, KEY_LEFTMETA, KEY_EQUAL, KEY_MINUS),
            rels=(REL_X, REL_Y, REL_WHEEL),
        )
        self.pointer = UinputDevice(
            "SteamOS Touch Gestures Absolute Pointer",
            keys=(BTN_LEFT, BTN_RIGHT, BTN_MIDDLE),
            absaxes=(
                (ABS_X, {"min": 0, "max": ABS_POINTER_RANGE}),
                (ABS_Y, {"min": 0, "max": ABS_POINTER_RANGE}),
            ),
        )

        self._x_min, self._x_span = x["min"], max(1, x["max"] - x["min"])
        self._y_min, self._y_span = y["min"], max(1, y["max"] - y["min"])

    # ------------------------------------------------------------------ helpers
    def _to_device(self, sx, sy):
        """Screen pixels -> raw digitiser coordinates (inverse of Engine)."""
        nx = min(1.0, max(0.0, sx / float(self.cfg.screen_width)))
        ny = min(1.0, max(0.0, sy / float(self.cfg.screen_height)))
        rot = self.cfg.rotation % 360
        if rot == 90:
            nx, ny = ny, 1.0 - nx
        elif rot == 180:
            nx, ny = 1.0 - nx, 1.0 - ny
        elif rot == 270:
            nx, ny = 1.0 - ny, nx
        if self.cfg.invert_x:
            nx = 1.0 - nx
        if self.cfg.invert_y:
            ny = 1.0 - ny
        return (
            int(round(self._x_min + nx * self._x_span)),
            int(round(self._y_min + ny * self._y_span)),
        )

    # -------------------------------------------------------------- touchscreen
    def touch_down(self, x, y):
        if self._touching:
            return
        dx, dy = self._to_device(x, y)
        self._touch_id = (self._touch_id + 1) % 65535 or 1
        self.touch.emit(
            [
                (EV_ABS, ABS_MT_SLOT, 0),
                (EV_ABS, ABS_MT_TRACKING_ID, self._touch_id),
                (EV_ABS, ABS_MT_POSITION_X, dx),
                (EV_ABS, ABS_MT_POSITION_Y, dy),
                (EV_KEY, BTN_TOUCH, 1),
                (EV_ABS, ABS_X, dx),
                (EV_ABS, ABS_Y, dy),
            ]
        )
        self._touching = True

    def touch_move(self, x, y):
        if not self._touching:
            return
        dx, dy = self._to_device(x, y)
        self.touch.emit(
            [
                (EV_ABS, ABS_MT_SLOT, 0),
                (EV_ABS, ABS_MT_POSITION_X, dx),
                (EV_ABS, ABS_MT_POSITION_Y, dy),
                (EV_ABS, ABS_X, dx),
                (EV_ABS, ABS_Y, dy),
            ]
        )

    def touch_up(self):
        if not self._touching:
            return
        self.touch.emit(
            [
                (EV_ABS, ABS_MT_SLOT, 0),
                (EV_ABS, ABS_MT_TRACKING_ID, -1),
                (EV_KEY, BTN_TOUCH, 0),
            ]
        )
        self._touching = False

    def touch_tap(self, x, y):
        self.touch_down(x, y)
        time.sleep(0.025)
        self.touch_up()

    # -------------------------------------------------------------------- mouse
    def move_rel(self, dx, dy):
        events = []
        if dx:
            events.append((EV_REL, REL_X, int(dx)))
        if dy:
            events.append((EV_REL, REL_Y, int(dy)))
        self.mouse.emit(events)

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

    def button_down(self):
        self.mouse.emit([(EV_KEY, BTN_LEFT, 1)])

    def button_up(self):
        self.mouse.emit([(EV_KEY, BTN_LEFT, 0)])

    # -------------------------------------------------------- absolute pointer
    def move_abs(self, x, y):
        """Place the system pointer at a screen position."""
        ax = int(round(min(1.0, max(0.0, x / float(self.cfg.screen_width))) * ABS_POINTER_RANGE))
        ay = int(round(min(1.0, max(0.0, y / float(self.cfg.screen_height))) * ABS_POINTER_RANGE))
        if (ax, ay) == self._last_abs:
            return
        self._last_abs = (ax, ay)
        self.pointer.emit([(EV_ABS, ABS_X, ax), (EV_ABS, ABS_Y, ay)])

    def right_click_at(self, x, y):
        self.move_abs(x, y)
        time.sleep(0.015)
        self.pointer.emit([(EV_KEY, BTN_RIGHT, 1)])
        time.sleep(0.012)
        self.pointer.emit([(EV_KEY, BTN_RIGHT, 0)])

    # ------------------------------------------------------------------- bypass
    def set_bypass(self, enabled):
        self.zoom_end()
        self.touch_up()
        if self.on_bypass:
            self.on_bypass(enabled)

    def close(self):
        self.zoom_end()
        self.button_up()
        self.touch_up()
        for device in (self.touch, self.mouse, self.pointer):
            device.close()
