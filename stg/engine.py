"""Gesture recognition state machine.

Deliberately free of syscalls: it consumes decoded multi-touch events and calls
methods on an output sink. That makes the interesting half of the daemon
testable without a touchscreen (see ``test_engine.py``).

Coordinate handling
-------------------
The engine works in *screen pixels*. Raw device coordinates are normalised
against the digitiser's reported range, optionally rotated/flipped, then scaled
to the configured screen size. Every threshold below is therefore in pixels and
means the same thing regardless of digitiser resolution.

Gesture vocabulary
------------------
1 finger               -> forwarded to a cloned virtual touchscreen (unchanged
                          tap / drag / scroll / long-press behaviour)
1 finger + 2nd tap     -> right click at the first finger
2 fingers apart/together -> zoom (KWin magnifier, or Ctrl+wheel)
2 fingers dragged      -> relative cursor movement (trackpad style)
2 fingers + 3rd finger -> left mouse button: tap to click, hold to drag
4 fingers held         -> toggle bypass (release the touchscreen entirely)
"""

import math

# States
IDLE = "idle"
PENDING = "pending"  # one finger down, not yet committed to anything
PASSTHRU = "passthru"  # one finger being mirrored to the virtual touchscreen
ARMED = "armed"  # second finger just landed; may become a right click
GESTURE = "gesture"  # two-finger cursor / zoom mode
DEAD = "dead"  # gesture consumed; ignore until every finger lifts
BYPASS = "bypass"  # daemon is passive, real touchscreen is ungrabbed

MODE_MOVE = "move"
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

        # Single finger.
        self.tap_ms = 250  # max duration of a tap
        self.tap_slop = 16  # max travel for a tap
        self.move_slop = 14  # travel that commits a finger to a drag
        self.hold_handoff_ms = 600  # stationary hold handed to the compositor

        # Two finger.
        self.mode_lock_px = 18  # displacement needed to lock zoom vs move
        self.mode_lock_ms = 60  # evidence window before committing to a mode
        # "absolute" puts the pointer at the midpoint of your two fingers, so
        # you can see it and the magnifier zooms where you are pinching.
        # "relative" nudges it from wherever it already is, trackpad style,
        # which gives finer control but is subject to pointer acceleration and
        # leaves the cursor somewhere else entirely until you find it.
        self.cursor_mode = "absolute"
        self.cursor_speed = 1.4  # relative-mode motion multiplier
        self.zoom_step_px = 55  # finger separation per zoom step
        # "desktop" drives KWin's Zoom effect (Meta +/-) and magnifies the whole
        # screen, panels and all. "app" sends Ctrl+wheel, which browsers and
        # editors treat as their own zoom but the bare desktop ignores.
        self.zoom_mode = "desktop"

        # Bypass.
        self.bypass_fingers = 4
        self.bypass_hold_ms = 1500

        self.enable_right_click = True
        self.enable_cursor_drag = True
        self.enable_zoom = True
        self.enable_click_at_cursor = True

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
        self._lifted = {}  # slots that went up this frame, for tap inspection

        self.primary = None
        self.second = None
        self._armed_at = 0.0
        self._third = None
        self._third_at = 0.0
        self._button_down = False
        self._gesture_slots = []
        self._bypass_since = None
        self._bypass_latched = False
        self._gesture_at = 0.0

        self._mode = None
        self._last_cx = self._last_cy = self._last_spread = None
        self._start_cx = self._start_cy = self._start_spread = None
        self._zoom_acc = 0.0
        self._rem_x = self._rem_y = 0.0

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
        """Apply this frame's slot changes; return (new slots, lifted slots)."""
        downs, ups = [], []

        for slot in list(self._pending_up):
            finger = self.fingers.pop(slot, None)
            if finger is not None:
                self._lifted[slot] = finger
                ups.append(slot)
            # Drop the cached coordinates too: the kernel reuses slot numbers,
            # and a new finger must not inherit the old one's position if its
            # own position lands in a later frame than its tracking id.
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

        # Bypass toggle is checked in every state so it can always rescue you.
        # It latches after firing: keeping the fingers down must not flip it
        # back and forth once per hold interval.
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

        if self.state == IDLE:
            if downs:
                self._begin_primary(now)
                if len(self.fingers) >= 2:
                    self._begin_gesture(now)
        elif self.state == PENDING:
            self._frame_pending(now, ups)
        elif self.state == PASSTHRU:
            self._frame_passthru(now, ups)
        elif self.state == ARMED:
            self._frame_armed(now, downs, ups)
        elif self.state == GESTURE:
            self._frame_gesture(now, downs, ups)

        self._lifted.clear()

    def _begin_primary(self, now):
        first = self._ordered()[0]
        self.primary = first.slot
        self.state = PENDING

    def _frame_pending(self, now, ups):
        if self.primary in ups:
            finger = self._lifted[self.primary]
            if (
                (now - finger.t_down) * 1000 <= self.cfg.tap_ms
                and finger.travel <= self.cfg.tap_slop
            ):
                self.out.touch_tap(finger.sx, finger.sy)
            self.state = IDLE if not self.fingers else DEAD
            return

        if len(self.fingers) >= 2:
            self.state = ARMED
            self._armed_at = now
            others = [f for f in self._ordered() if f.slot != self.primary]
            self.second = others[0].slot if others else None
            if self.second is None or len(self.fingers) > 2:
                self._begin_gesture(now)
            return

        finger = self.fingers[self.primary]
        if finger.travel > self.cfg.move_slop:
            self.out.touch_down(finger.sx, finger.sy)
            self.out.touch_move(finger.x, finger.y)
            self.state = PASSTHRU

    def _frame_passthru(self, now, ups):
        if self.primary in ups:
            self.out.touch_up()
            self.state = IDLE if not self.fingers else DEAD
            return
        if len(self.fingers) >= 2:
            # The compositor already owns this touch; end it cleanly before
            # switching to gesture mode.
            self.out.touch_up()
            self._begin_gesture(now)
            return
        finger = self.fingers[self.primary]
        self.out.touch_move(finger.x, finger.y)

    def _frame_armed(self, now, downs, ups):
        if self.primary in ups:
            self.state = DEAD if self.fingers else IDLE
            return

        if self.second in ups:
            finger = self._lifted[self.second]
            is_tap = (
                (now - finger.t_down) * 1000 <= self.cfg.tap_ms
                and finger.travel <= self.cfg.tap_slop
            )
            if is_tap and self.cfg.enable_right_click:
                anchor = self.fingers.get(self.primary)
                if anchor is not None:
                    self.out.right_click_at(anchor.x, anchor.y)
            self.state = DEAD if self.fingers else IDLE
            return

        if downs or len(self.fingers) > 2:
            self._begin_gesture(now)
            return

        if (now - self._armed_at) * 1000 > self.cfg.tap_ms:
            self._begin_gesture(now)
            return

        moved = max(f.travel for f in self.fingers.values())
        if moved > self.cfg.move_slop:
            self._begin_gesture(now)

    def _release_button(self):
        if self._button_down:
            self._button_down = False
            self.out.button_up()

    def _end_gesture(self):
        self._release_button()
        self.out.zoom_end()
        self._gesture_slots = []
        self._third = None
        self.state = DEAD if self.fingers else IDLE

    def _begin_gesture(self, now):
        self.state = GESTURE
        self._gesture_at = now
        self._gesture_slots = [f.slot for f in self._ordered()[:2]]
        self._mode = None
        self._zoom_acc = 0.0
        self._rem_x = self._rem_y = 0.0
        self._last_cx = self._last_cy = self._last_spread = None
        self._third = None
        sample = self._sample_gesture()
        if sample is not None:
            self._start_cx, self._start_cy, self._start_spread = sample

    def _sample_gesture(self):
        if len(self._gesture_slots) < 2:
            return None
        a = self.fingers.get(self._gesture_slots[0])
        b = self.fingers.get(self._gesture_slots[1])
        if a is None or b is None:
            return None
        cx, cy = (a.x + b.x) / 2.0, (a.y + b.y) / 2.0
        spread = math.hypot(a.x - b.x, a.y - b.y)
        self._last_cx, self._last_cy, self._last_spread = cx, cy, spread
        return cx, cy, spread

    def _frame_gesture(self, now, downs, ups):
        # The third finger is the left mouse button: down is press, up is
        # release. A quick tap therefore clicks, and holding it while the other
        # two fingers move drags -- which is what makes text selection, window
        # dragging and drag-and-drop possible with the cursor at all.
        primaries = set(self._gesture_slots)
        for slot in downs:
            if slot not in primaries and self._third is None:
                self._third = slot
                self._third_at = now
                if self.cfg.enable_click_at_cursor:
                    self._button_down = True
                    self.out.button_down()
        if self._third is not None and self._third in ups:
            self._release_button()
            self._third = None

        # End the gesture if either finger it started with is gone. Letting a
        # third finger silently take over as a "primary" would teleport the
        # cursor, because the centroid would jump to a different pair.
        if any(slot not in self.fingers for slot in self._gesture_slots):
            self._end_gesture()
            return

        if len(self.fingers) < 2:
            self._end_gesture()
            return

        previous = (self._last_cx, self._last_cy, self._last_spread)
        current = self._sample_gesture()
        if current is None or previous[0] is None:
            return
        if self._start_cx is None:
            self._start_cx, self._start_cy, self._start_spread = current
            return
        dcx = current[0] - previous[0]
        dcy = current[1] - previous[1]
        dspread = current[2] - previous[2]

        # In absolute mode the pointer simply follows the midpoint of the two
        # fingers, from the very first frame and regardless of which mode we
        # settle into. That makes the cursor visibly track your hand instead of
        # creeping from wherever it was, and it means the magnifier zooms where
        # you are pinching rather than at a stale pointer position.
        absolute = self.cfg.cursor_mode == "absolute"
        if absolute and self.cfg.enable_cursor_drag:
            self.out.move_abs(current[0], current[1])

        if self._mode is None:
            # Decide on *net displacement since the gesture began*, not on the
            # per-frame path length, so sensor jitter cancels instead of piling
            # up. And wait out a short evidence window first: a single frame can
            # catch the two fingers momentarily out of sync (panels that report
            # one slot per frame swing the separation by a whole step), which
            # would otherwise mislock a straight drag into zoom.
            if (now - self._gesture_at) * 1000 < self.cfg.mode_lock_ms:
                return
            moved = math.hypot(
                current[0] - self._start_cx, current[1] - self._start_cy
            )
            zoomed = abs(current[2] - self._start_spread)
            if max(moved, zoomed) < self.cfg.mode_lock_px:
                return
            self._mode = MODE_ZOOM if zoomed > moved else MODE_MOVE
            # Nothing was emitted while we were deciding. Replay the whole
            # displacement so the gesture has no dead zone at its start.
            dcx = current[0] - self._start_cx
            dcy = current[1] - self._start_cy
            dspread = current[2] - self._start_spread

        if self._mode == MODE_MOVE:
            if not self.cfg.enable_cursor_drag or absolute:
                return  # absolute mode already placed the pointer above
            fx = dcx * self.cfg.cursor_speed + self._rem_x
            fy = dcy * self.cfg.cursor_speed + self._rem_y
            ix, iy = int(fx), int(fy)
            self._rem_x, self._rem_y = fx - ix, fy - iy
            if ix or iy:
                self.out.move_rel(ix, iy)
        else:
            if not self.cfg.enable_zoom:
                return
            if not absolute:
                # KWin's magnifier centres on the pointer, so put the pointer
                # between the fingers first. Without this the zoom lands
                # wherever the cursor was last left -- the same spot every
                # time, no matter where you actually pinch.
                self.out.move_abs(current[0], current[1])
            self._zoom_acc += dspread
            step = self.cfg.zoom_step_px
            notches = int(self._zoom_acc / step)
            if notches:
                self._zoom_acc -= notches * step
                self.out.zoom(notches)

    # ----------------------------------------------------------------- timers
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
            self._reset_outputs()
            self.out.set_bypass(True)
            self.state = BYPASS
        return True

    def _reset_outputs(self):
        if self.state == PASSTHRU:
            self.out.touch_up()
        self._release_button()
        self.out.zoom_end()

    def tick(self, now):
        """Fire time-based transitions. Call regularly, even without events."""
        if self._check_bypass(now):
            return
        if self.state == PENDING:
            finger = self.fingers.get(self.primary)
            if finger is None:
                return
            if (now - finger.t_down) * 1000 >= self.cfg.hold_handoff_ms:
                self.out.touch_down(finger.sx, finger.sy)
                if (finger.x, finger.y) != (finger.sx, finger.sy):
                    self.out.touch_move(finger.x, finger.y)
                self.state = PASSTHRU
        elif self.state == ARMED:
            if (now - self._armed_at) * 1000 > self.cfg.tap_ms:
                self._begin_gesture(now)

    def next_deadline(self, now):
        """Seconds until :meth:`tick` next has work, or None."""
        deadlines = []
        if self.state == PENDING:
            finger = self.fingers.get(self.primary)
            if finger is not None:
                deadlines.append(finger.t_down + self.cfg.hold_handoff_ms / 1000.0)
        elif self.state == ARMED:
            deadlines.append(self._armed_at + self.cfg.tap_ms / 1000.0)
        if self._bypass_since is not None:
            deadlines.append(self._bypass_since + self.cfg.bypass_hold_ms / 1000.0)
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - now)
