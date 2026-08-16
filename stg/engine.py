"""Gesture recognition state machine — trackpad model.

The touchscreen is treated as a trackpad, the way Chrome Remote Desktop's
trackpad mode does, rather than as a direct-touch surface. Your finger does not
press what is underneath it; it moves a pointer, and you click where the pointer
is. That is what makes a desktop usable on a handheld: you can reach a 16-pixel
window control precisely, which direct touch cannot do.

Deliberately free of syscalls: it consumes decoded multi-touch events and calls
methods on an output sink, so the interesting half of the daemon is testable
without a touchscreen (see ``test_engine.py``).

Gesture vocabulary
------------------
1 finger drag          -> move the pointer
1 finger tap           -> left click at the pointer
1 finger tap, then hold and drag -> click and drag (text selection, moving
                          windows, sliders)
2 finger drag          -> scroll
2 finger pinch         -> zoom
2 finger tap           -> right click at the pointer
4 fingers held         -> toggle bypass (hand the touchscreen back to the OS)

Coordinate handling
-------------------
Raw device coordinates are normalised against the digitiser's range, optionally
rotated/flipped, then scaled to the configured screen size, so every threshold
below is in screen pixels and means the same thing on any panel.
"""

import math

# States
IDLE = "idle"
ONE = "one"  # a single finger is down: moving the pointer
DRAG = "drag"  # tap-then-hold: pointer moves with the button held
TWO = "two"  # two fingers: scroll or zoom
DEAD = "dead"  # gesture finished; ignore until every finger lifts
BYPASS = "bypass"  # daemon is passive, real touchscreen is ungrabbed

MODE_SCROLL = "scroll"
MODE_ZOOM = "zoom"


class Config:
    """Tunables. Every duration is milliseconds, every distance is pixels."""

    def __init__(self, **kw):
        # Screen geometry / digitiser orientation.
        self.screen_width = 1920
        self.screen_height = 1080
        self.rotation = 0  # 0, 90, 180 or 270
        self.invert_x = False
        self.invert_y = False

        # Pointer.
        self.cursor_speed = 1.6  # finger travel -> pointer travel multiplier
        self.move_slop = 10  # travel before a touch counts as a move

        # Taps.
        self.tap_ms = 250  # max duration of a tap
        self.tap_slop = 16  # max travel for a tap
        self.double_tap_ms = 320  # window to start a drag after a tap

        # Two finger.
        self.mode_lock_px = 18  # displacement needed to lock scroll vs zoom
        self.mode_lock_ms = 60  # evidence window before committing to a mode
        self.scroll_step_px = 34  # finger travel per scroll notch
        self.zoom_step_px = 55  # finger separation per zoom step
        self.natural_scroll = True  # content follows the fingers
        # "desktop" drives KWin's Zoom effect (Meta +/-) and magnifies the whole
        # screen, panels and all. "app" sends Ctrl+wheel, which browsers and
        # editors treat as their own zoom but the bare desktop ignores.
        self.zoom_mode = "desktop"

        # Bypass. Three fingers rather than four, and a shorter hold: this is
        # the escape hatch you reach for when the pointer model is in your way
        # -- most obviously when the Steam on-screen keyboard is up, since that
        # keyboard is touch input and a trackpad swallows it. It has to be easy
        # enough to do in a hurry, and no other gesture uses three fingers.
        self.bypass_fingers = 3
        self.bypass_hold_ms = 1000

        self.enable_pointer = True
        self.enable_click = True
        self.enable_right_click = True
        self.enable_scroll = True
        self.enable_zoom = True

        for key, value in kw.items():
            if not hasattr(self, key):
                raise KeyError("unknown option: %s" % key)
            setattr(self, key, value)


class Finger:
    __slots__ = ("slot", "x", "y", "sx", "sy", "t_down", "travel")

    def __init__(self, slot, x, y, now):
        self.slot = slot
        self.x = self.sx = x
        self.y = self.sy = y
        self.t_down = now
        self.travel = 0.0

    def update(self, x, y):
        self.x = x
        self.y = y
        self.travel = max(self.travel, math.hypot(x - self.sx, y - self.sy))


class Engine:
    def __init__(self, config, out, xinfo, yinfo):
        """``xinfo``/``yinfo`` are (minimum, maximum) of the digitiser axes."""
        self.cfg = config
        self.out = out
        self.x_min, self.x_max = xinfo
        self.y_min, self.y_max = yinfo
        if self.x_max <= self.x_min or self.y_max <= self.y_min:
            raise ValueError("digitiser reports a degenerate coordinate range")

        self.state = IDLE
        self.fingers = {}  # slot -> Finger, insertion ordered by touch-down
        self._slot = 0
        self._raw = {}  # slot -> [x, y] raw device coords
        self._pending_down = {}
        self._pending_up = set()
        self._lifted = {}

        self.primary = None
        self._moved = False
        self._last_x = self._last_y = 0.0
        self._rem_x = self._rem_y = 0.0
        self._button_down = False
        self._last_tap_at = None

        self._two_slots = []
        self._two_at = 0.0
        self._mode = None
        self._last_cx = self._last_cy = self._last_spread = None
        self._start_cx = self._start_cy = self._start_spread = None
        self._scroll_acc_x = self._scroll_acc_y = 0.0
        self._zoom_acc = 0.0

        self._bypass_since = None
        self._bypass_latched = False

    # ------------------------------------------------------------ coordinates
    def to_screen(self, rx, ry):
        nx = (rx - self.x_min) / float(self.x_max - self.x_min)
        ny = (ry - self.y_min) / float(self.y_max - self.y_min)
        if self.cfg.invert_x:
            nx = 1.0 - nx
        if self.cfg.invert_y:
            ny = 1.0 - ny
        rot = self.cfg.rotation % 360
        if rot == 90:
            nx, ny = 1.0 - ny, nx
        elif rot == 180:
            nx, ny = 1.0 - nx, 1.0 - ny
        elif rot == 270:
            nx, ny = ny, 1.0 - nx
        return nx * self.cfg.screen_width, ny * self.cfg.screen_height

    # ------------------------------------------------------------- event feed
    def handle(self, etype, code, value, now):
        """Feed one decoded input event. Frames are committed on SYN_REPORT."""
        from .constants import (
            ABS_MT_POSITION_X,
            ABS_MT_POSITION_Y,
            ABS_MT_SLOT,
            ABS_MT_TRACKING_ID,
            EV_ABS,
            EV_SYN,
            SYN_REPORT,
        )

        if etype == EV_ABS:
            if code == ABS_MT_SLOT:
                self._slot = value
            elif code == ABS_MT_TRACKING_ID:
                if value == -1:
                    self._pending_up.add(self._slot)
                    self._pending_down.pop(self._slot, None)
                else:
                    self._pending_down[self._slot] = True
                    self._pending_up.discard(self._slot)
            elif code == ABS_MT_POSITION_X:
                self._raw.setdefault(self._slot, [0, 0])[0] = value
            elif code == ABS_MT_POSITION_Y:
                self._raw.setdefault(self._slot, [0, 0])[1] = value
        elif etype == EV_SYN and code == SYN_REPORT:
            self._frame(now)

    def _commit(self, now):
        downs, ups = [], []

        for slot in list(self._pending_up):
            finger = self.fingers.pop(slot, None)
            if finger is not None:
                self._lifted[slot] = finger
                ups.append(slot)
            # The kernel reuses slot numbers; a new finger must not inherit the
            # old one's coordinates if its position lands in a later frame.
            self._raw.pop(slot, None)
        self._pending_up.clear()

        for slot in sorted(self._pending_down):
            raw = self._raw.get(slot)
            if raw is None:
                continue  # position not reported yet; wait for the next frame
            x, y = self.to_screen(raw[0], raw[1])
            if slot not in self.fingers:
                self.fingers[slot] = Finger(slot, x, y, now)
                downs.append(slot)
            del self._pending_down[slot]

        for slot, finger in self.fingers.items():
            raw = self._raw.get(slot)
            if raw is not None:
                finger.update(*self.to_screen(raw[0], raw[1]))

        return downs, ups

    def _ordered(self):
        return sorted(self.fingers.values(), key=lambda f: (f.t_down, f.slot))

    # ------------------------------------------------------------ state machine
    def _frame(self, now):
        downs, ups = self._commit(now)
        count = len(self.fingers)

        if count >= self.cfg.bypass_fingers:
            if self._bypass_since is None and not self._bypass_latched:
                self._bypass_since = now
        else:
            self._bypass_since = None
            self._bypass_latched = False
        if self._check_bypass(now):
            self._lifted.clear()
            return

        if self.state == BYPASS:
            self._lifted.clear()
            return

        if self.state == DEAD:
            if count == 0:
                self.state = IDLE
            self._lifted.clear()
            return

        # A second finger always wins: hand over to the two-finger gestures.
        if count >= 2 and self.state in (IDLE, ONE, DRAG):
            self._begin_two(now)
            self._lifted.clear()
            return

        if self.state == IDLE:
            if downs:
                self._begin_one(now)
        elif self.state in (ONE, DRAG):
            self._frame_one(now, ups)
        elif self.state == TWO:
            self._frame_two(now, ups)

        self._lifted.clear()

    # ------------------------------------------------------------- one finger
    def _begin_one(self, now):
        finger = self._ordered()[0]
        self.primary = finger.slot
        self._last_x, self._last_y = finger.x, finger.y
        self._rem_x = self._rem_y = 0.0

        # A finger landing just after a tap is the start of a drag: press the
        # button now and hold it until the finger lifts.
        recent_tap = (
            self._last_tap_at is not None
            and (now - self._last_tap_at) * 1000 <= self.cfg.double_tap_ms
        )
        self._last_tap_at = None
        if recent_tap and self.cfg.enable_click:
            self.state = DRAG
            self._moved = True  # a drag should track from the first pixel
            self._button_down = True
            self.out.button_down()
        else:
            self.state = ONE
            self._moved = False

    def _frame_one(self, now, ups):
        if self.primary in ups:
            lifted = self._lifted.get(self.primary)
            if self.state == DRAG:
                self._release_button()
            elif (
                lifted is not None
                and self.cfg.enable_click
                and not self._moved
                and (now - lifted.t_down) * 1000 <= self.cfg.tap_ms
                and lifted.travel <= self.cfg.tap_slop
            ):
                self.out.click()
                self._last_tap_at = now
            self.state = IDLE if not self.fingers else DEAD
            return

        finger = self.fingers.get(self.primary)
        if finger is None:
            return

        dx = finger.x - self._last_x
        dy = finger.y - self._last_y
        self._last_x, self._last_y = finger.x, finger.y

        if not self._moved:
            if finger.travel <= self.cfg.move_slop:
                return
            self._moved = True
            # Replay the travel spent deciding, so the pointer does not lag
            # behind the finger by the slop distance on every stroke.
            dx = finger.x - finger.sx
            dy = finger.y - finger.sy

        if self.cfg.enable_pointer:
            self._emit_motion(dx, dy)

    def _emit_motion(self, dx, dy):
        fx = dx * self.cfg.cursor_speed + self._rem_x
        fy = dy * self.cfg.cursor_speed + self._rem_y
        ix, iy = int(fx), int(fy)
        self._rem_x, self._rem_y = fx - ix, fy - iy
        if ix or iy:
            self.out.move_rel(ix, iy)

    # ------------------------------------------------------------ two fingers
    def _begin_two(self, now):
        self._release_button()
        self.state = TWO
        self._two_at = now
        self._two_slots = [f.slot for f in self._ordered()[:2]]
        self._mode = None
        self._scroll_acc_x = self._scroll_acc_y = 0.0
        self._zoom_acc = 0.0
        self._last_cx = self._last_cy = self._last_spread = None
        sample = self._sample()
        if sample is not None:
            self._start_cx, self._start_cy, self._start_spread = sample

    def _sample(self):
        if len(self._two_slots) < 2:
            return None
        a = self.fingers.get(self._two_slots[0])
        b = self.fingers.get(self._two_slots[1])
        if a is None or b is None:
            return None
        cx, cy = (a.x + b.x) / 2.0, (a.y + b.y) / 2.0
        spread = math.hypot(a.x - b.x, a.y - b.y)
        self._last_cx, self._last_cy, self._last_spread = cx, cy, spread
        return cx, cy, spread

    def _frame_two(self, now, ups):
        if any(slot not in self.fingers for slot in self._two_slots):
            # Both fingers down briefly, barely moved, never resolved into a
            # scroll or a zoom: that is a two-finger tap -> right click.
            quick = (now - self._two_at) * 1000 <= self.cfg.tap_ms
            still = True
            for slot in self._two_slots:
                # One finger may still be down when the other lifts; check both
                # wherever they now live.
                finger = self.fingers.get(slot) or self._lifted.get(slot)
                if finger is not None and finger.travel > self.cfg.tap_slop:
                    still = False
            if self._mode is None and quick and still and self.cfg.enable_right_click:
                self.out.right_click()
            self._end_two()
            return

        previous = (self._last_cx, self._last_cy, self._last_spread)
        current = self._sample()
        if current is None or previous[0] is None:
            return
        if self._start_cx is None:
            self._start_cx, self._start_cy, self._start_spread = current
            return

        dcx = current[0] - previous[0]
        dcy = current[1] - previous[1]
        dspread = current[2] - previous[2]

        if self._mode is None:
            if (now - self._two_at) * 1000 < self.cfg.mode_lock_ms:
                return
            # Decide on net displacement since the gesture began, not per-frame
            # path length: jitter cancels instead of accumulating, and a panel
            # that reports one slot per frame cannot swing the verdict.
            moved = math.hypot(
                current[0] - self._start_cx, current[1] - self._start_cy
            )
            zoomed = abs(current[2] - self._start_spread)
            if max(moved, zoomed) < self.cfg.mode_lock_px:
                return
            self._mode = MODE_ZOOM if zoomed > moved else MODE_SCROLL
            # Nothing was emitted while deciding; replay it so the gesture has
            # no dead zone at its start.
            dcx = current[0] - self._start_cx
            dcy = current[1] - self._start_cy
            dspread = current[2] - self._start_spread

        if self._mode == MODE_SCROLL:
            if not self.cfg.enable_scroll:
                return
            self._emit_scroll(dcx, dcy)
        else:
            if not self.cfg.enable_zoom:
                return
            self._zoom_acc += dspread
            notches = int(self._zoom_acc / self.cfg.zoom_step_px)
            if notches:
                self._zoom_acc -= notches * self.cfg.zoom_step_px
                self.out.zoom(notches)

    def _emit_scroll(self, dcx, dcy):
        step = self.cfg.scroll_step_px
        self._scroll_acc_x += dcx
        self._scroll_acc_y += dcy
        horizontal = int(self._scroll_acc_x / step)
        vertical = int(self._scroll_acc_y / step)
        if horizontal:
            self._scroll_acc_x -= horizontal * step
        if vertical:
            self._scroll_acc_y -= vertical * step
        if not (horizontal or vertical):
            return
        if self.cfg.natural_scroll:
            # Content follows the fingers: drag down, the page comes down.
            self.out.scroll(-horizontal, vertical)
        else:
            self.out.scroll(horizontal, -vertical)

    def _end_two(self):
        self.out.zoom_end()
        self._two_slots = []
        self._mode = None
        self.state = DEAD if self.fingers else IDLE

    # ----------------------------------------------------------------- shared
    def _release_button(self):
        if self._button_down:
            self._button_down = False
            self.out.button_up()

    # ----------------------------------------------------------------- bypass
    def _check_bypass(self, now):
        if self._bypass_since is None:
            return False
        if (now - self._bypass_since) * 1000 < self.cfg.bypass_hold_ms:
            return False
        self._bypass_since = None
        self._bypass_latched = True
        if self.state == BYPASS:
            self.out.set_bypass(False)
            self.state = DEAD
        else:
            self._release_button()
            self.out.zoom_end()
            self.out.set_bypass(True)
            self.state = BYPASS
        return True

    def tick(self, now):
        """Fire time-based transitions. Call regularly, even without events."""
        self._check_bypass(now)

    def next_deadline(self, now):
        """Seconds until :meth:`tick` next has work, or None."""
        if self._bypass_since is None:
            return None
        return max(
            0.0,
            self._bypass_since + self.cfg.bypass_hold_ms / 1000.0 - now,
        )
