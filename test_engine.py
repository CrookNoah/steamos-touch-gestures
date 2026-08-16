#!/usr/bin/env python3
"""Gesture engine tests.

The engine is pure logic, so the full gesture vocabulary can be exercised
without a touchscreen: we synthesise the same multi-touch event frames the
kernel would produce and assert on what the output sink was asked to do.

Run with:  python3 -m unittest discover -s steamos-touch-gestures -v
       or:  python3 steamos-touch-gestures/test_engine.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stg.constants import (  # noqa: E402
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    EV_ABS,
    EV_SYN,
    SYN_REPORT,
)
from stg.engine import (  # noqa: E402
    ARMED,
    BYPASS,
    Config,
    DEAD,
    Engine,
    GESTURE,
    IDLE,
    PASSTHRU,
    PENDING,
)

# A digitiser whose range maps 1:1 onto a 1920x1080 screen keeps the arithmetic
# in the tests readable: device coordinates are screen pixels.
X_RANGE = (0, 1920)
Y_RANGE = (0, 1080)


class FakeOutput:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def record(*args):
            self.calls.append((name, args))

        return record

    def names(self):
        return [name for name, _ in self.calls]

    def only(self, name):
        return [args for call, args in self.calls if call == name]


class Touchscreen:
    """Drives an Engine the way the kernel drives the daemon."""

    def __init__(self, engine):
        self.engine = engine
        self.now = 1000.0
        self.slots = {}

    def advance(self, ms):
        self.now += ms / 1000.0
        self.engine.tick(self.now)

    def _syn(self):
        self.engine.handle(EV_SYN, SYN_REPORT, 0, self.now)

    def down(self, slot, x, y, tracking_id=None):
        self.slots[slot] = (x, y)
        self.engine.handle(EV_ABS, ABS_MT_SLOT, slot, self.now)
        self.engine.handle(
            EV_ABS, ABS_MT_TRACKING_ID, tracking_id if tracking_id is not None else slot + 1, self.now
        )
        self.engine.handle(EV_ABS, ABS_MT_POSITION_X, x, self.now)
        self.engine.handle(EV_ABS, ABS_MT_POSITION_Y, y, self.now)
        self._syn()

    def move(self, slot, x, y):
        self.move_many({slot: (x, y)})

    def move_many(self, positions):
        """Update several slots inside one SYN frame, as a real device does."""
        for slot, (x, y) in positions.items():
            self.slots[slot] = (x, y)
            self.engine.handle(EV_ABS, ABS_MT_SLOT, slot, self.now)
            self.engine.handle(EV_ABS, ABS_MT_POSITION_X, x, self.now)
            self.engine.handle(EV_ABS, ABS_MT_POSITION_Y, y, self.now)
        self._syn()

    def up(self, slot):
        self.slots.pop(slot, None)
        self.engine.handle(EV_ABS, ABS_MT_SLOT, slot, self.now)
        self.engine.handle(EV_ABS, ABS_MT_TRACKING_ID, -1, self.now)
        self._syn()

    def glide(self, slot, x, y, steps=6):
        sx, sy = self.slots[slot]
        for index in range(1, steps + 1):
            self.advance(8)
            self.move(slot, sx + (x - sx) * index // steps, sy + (y - sy) * index // steps)


def build(**overrides):
    config = Config(screen_width=1920, screen_height=1080, **overrides)
    out = FakeOutput()
    engine = Engine(config, out, X_RANGE, Y_RANGE)
    return engine, out, Touchscreen(engine)


class SingleFinger(unittest.TestCase):
    def test_quick_tap_is_forwarded_as_a_tap(self):
        engine, out, ts = build()
        ts.down(0, 400, 400)
        self.assertEqual(engine.state, PENDING)
        self.assertEqual(out.names(), [], "a tap must not be forwarded until it lifts")
        ts.advance(80)
        ts.up(0)
        self.assertEqual(out.only("touch_tap"), [(400.0, 400.0)])
        self.assertEqual(engine.state, IDLE)

    def test_drag_is_forwarded_once_it_passes_the_slop(self):
        engine, out, ts = build()
        ts.down(0, 400, 400)
        ts.advance(10)
        ts.move(0, 405, 400)
        self.assertEqual(engine.state, PENDING, "5px is inside the slop")
        ts.advance(10)
        ts.move(0, 440, 400)
        self.assertEqual(engine.state, PASSTHRU)
        self.assertEqual(out.only("touch_down"), [(400.0, 400.0)],
                         "the touch must start where the finger landed")
        ts.glide(0, 600, 400)
        ts.up(0)
        self.assertEqual(out.names()[-1], "touch_up")
        self.assertEqual(engine.state, IDLE)

    def test_stationary_hold_is_handed_to_the_compositor(self):
        engine, out, ts = build(hold_handoff_ms=600)
        ts.down(0, 300, 300)
        ts.advance(500)
        self.assertEqual(engine.state, PENDING)
        self.assertEqual(out.names(), [])
        ts.advance(150)
        self.assertEqual(engine.state, PASSTHRU)
        self.assertEqual(out.only("touch_down"), [(300.0, 300.0)])

    def test_slow_lift_after_the_tap_window_is_not_a_tap(self):
        engine, out, ts = build()
        ts.down(0, 300, 300)
        ts.advance(400)
        ts.up(0)
        # 400ms is past tap_ms but short of hold_handoff_ms: nothing is emitted,
        # which is what the compositor would have done with an idle touch anyway.
        self.assertEqual(out.names(), [])
        self.assertEqual(engine.state, IDLE)


class RightClick(unittest.TestCase):
    def test_hold_then_tap_right_clicks_at_the_holding_finger(self):
        engine, out, ts = build()
        ts.down(0, 800, 500)
        ts.advance(300)
        self.assertEqual(engine.state, PENDING)
        ts.down(1, 1200, 700)
        self.assertEqual(engine.state, ARMED)
        ts.advance(90)
        ts.up(1)
        self.assertEqual(out.only("right_click_at"), [(800.0, 500.0)])
        self.assertEqual(engine.state, DEAD, "the held finger must not also act")

    def test_no_stray_left_click_is_produced(self):
        _, out, ts = build()
        ts.down(0, 800, 500)
        ts.advance(300)
        ts.down(1, 1200, 700)
        ts.advance(90)
        ts.up(1)
        ts.advance(50)
        ts.up(0)
        self.assertNotIn("touch_tap", out.names())
        self.assertNotIn("touch_down", out.names())
        self.assertNotIn("left_click", out.names())
        self.assertEqual(out.names(), ["right_click_at"])

    def test_second_finger_that_lingers_becomes_a_gesture_instead(self):
        engine, out, ts = build()
        ts.down(0, 800, 500)
        ts.advance(200)
        ts.down(1, 1200, 700)
        ts.advance(400)
        self.assertEqual(engine.state, GESTURE)
        ts.up(1)
        self.assertNotIn("right_click_at", out.names())

    def test_second_finger_that_moves_becomes_a_gesture_instead(self):
        engine, out, ts = build()
        ts.down(0, 800, 500)
        ts.advance(200)
        ts.down(1, 1200, 700)
        ts.advance(20)
        ts.move(1, 1260, 700)
        self.assertEqual(engine.state, GESTURE)

    def test_right_click_can_be_disabled(self):
        _, out, ts = build(enable_right_click=False)
        ts.down(0, 800, 500)
        ts.advance(300)
        ts.down(1, 1200, 700)
        ts.advance(90)
        ts.up(1)
        self.assertNotIn("right_click_at", out.names())


class TwoFingerCursor(unittest.TestCase):
    def test_parallel_drag_moves_the_cursor(self):
        engine, out, ts = build(cursor_mode="relative", cursor_speed=1.0)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 220, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        self.assertEqual(engine.state, GESTURE)
        moves = out.only("move_rel")
        self.assertTrue(moves, "expected relative cursor motion")
        # The fingers travelled 200px. All of it should reach the pointer
        # except the ~20px of slop spent recognising this as a gesture at all;
        # in particular the classification window must not swallow any.
        self.assertGreaterEqual(sum(dx for dx, _ in moves), 175)
        self.assertEqual(sum(abs(dy) for _, dy in moves), 0)
        self.assertNotIn("zoom", out.names(), "a parallel drag must not zoom")

    def test_no_touch_events_leak_during_a_two_finger_gesture(self):
        _, out, ts = build(cursor_mode="relative")
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 200, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        ts.up(0)
        ts.up(1)
        for leaked in ("touch_down", "touch_move", "touch_tap"):
            self.assertNotIn(leaked, out.names())

    def test_drag_survives_per_finger_jitter(self):
        # Real digitisers wobble a few pixels per finger per frame. That noise
        # must not accumulate into a bogus "the user is pinching" verdict.
        _, out, ts = build(cursor_mode="relative", cursor_speed=1.0)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        jitter = [3, -4, 2, -3, 5, -2, 4, -5, 1, -1]
        for index, offset in enumerate(range(20, 220, 20)):
            wobble = jitter[index % len(jitter)]
            ts.move_many(
                {0: (600 + offset + wobble, 500), 1: (800 + offset - wobble, 500)}
            )
            ts.advance(10)
        self.assertTrue(out.only("move_rel"), "jitter must not suppress the drag")
        self.assertNotIn("zoom", out.names(), "jitter must not be read as a pinch")

    def test_drag_survives_fingers_reported_in_separate_frames(self):
        # Some panels report each slot in its own SYN frame. Between the two
        # frames the finger separation swings by the full step, which used to
        # mislock the gesture into zoom.
        _, out, ts = build(cursor_mode="relative", cursor_speed=1.0)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 220, 20):
            ts.move(0, 600 + offset, 500)
            ts.move(1, 800 + offset, 500)
            ts.advance(10)
        self.assertTrue(out.only("move_rel"), "expected relative cursor motion")
        self.assertNotIn("zoom", out.names())

    def test_absolute_is_the_default(self):
        self.assertEqual(Config().cursor_mode, "absolute")

    def test_absolute_mode_puts_the_pointer_between_the_fingers(self):
        _, out, ts = build()
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 220, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        placements = out.only("move_abs")
        self.assertTrue(placements, "the pointer must follow the fingers")
        # Last placement should be the midpoint of the two final positions.
        self.assertAlmostEqual(placements[-1][0], (800 + 1000) / 2.0, places=3)
        self.assertAlmostEqual(placements[-1][1], 500.0, places=3)
        self.assertNotIn("move_rel", out.names(), "absolute mode must not also nudge")

    def test_pointer_follows_a_pinch_so_the_magnifier_centres_there(self):
        # The bug this fixes: KWin zooms at the pointer, and a pinch never
        # moved the pointer, so it always magnified the same stale spot.
        _, out, ts = build(zoom_step_px=50)
        ts.down(0, 900, 400)
        ts.down(1, 1000, 400)
        ts.advance(20)
        for step in range(1, 11):
            ts.move_many({0: (900 - step * 30, 400), 1: (1000 + step * 30, 400)})
            ts.advance(10)
        self.assertTrue(out.only("zoom"), "should have zoomed")
        placements = out.only("move_abs")
        self.assertTrue(placements, "the pointer must be placed before zooming")
        for x, y in placements:
            self.assertAlmostEqual(x, 950.0, places=3,
                                   msg="pinch centre stays put; pointer should too")
            self.assertAlmostEqual(y, 400.0, places=3)
        names = out.names()
        self.assertLess(names.index("move_abs"), names.index("zoom"),
                        "the pointer must be placed before the zoom keys")

    def test_relative_mode_still_available(self):
        _, out, ts = build(cursor_mode="relative", cursor_speed=1.0)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 220, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        self.assertTrue(out.only("move_rel"))

    def test_cursor_drag_can_be_disabled(self):
        _, out, ts = build(cursor_mode="relative", enable_cursor_drag=False)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 200, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        self.assertNotIn("move_rel", out.names())


class PinchZoom(unittest.TestCase):
    def test_spreading_fingers_zooms_in(self):
        engine, out, ts = build(zoom_step_px=50)
        ts.down(0, 900, 500)
        ts.down(1, 1000, 500)
        ts.advance(20)
        for step in range(1, 11):
            ts.move_many({0: (900 - step * 30, 500), 1: (1000 + step * 30, 500)})
            ts.advance(10)
        self.assertEqual(engine.state, GESTURE)
        notches = sum(args[0] for args in out.only("zoom"))
        self.assertGreater(notches, 0, "spreading must zoom in")
        self.assertNotIn("move_rel", out.names(), "a symmetric pinch must not pan")

    def test_closing_fingers_zooms_out(self):
        _, out, ts = build(zoom_step_px=50)
        ts.down(0, 600, 500)
        ts.down(1, 1300, 500)
        ts.advance(20)
        for step in range(1, 11):
            ts.move_many({0: (600 + step * 30, 500), 1: (1300 - step * 30, 500)})
            ts.advance(10)
        notches = sum(args[0] for args in out.only("zoom"))
        self.assertLess(notches, 0, "closing must zoom out")

    def test_zoom_is_released_when_the_gesture_ends(self):
        _, out, ts = build(zoom_step_px=50)
        ts.down(0, 900, 500)
        ts.down(1, 1000, 500)
        ts.advance(20)
        for step in range(1, 8):
            ts.move_many({0: (900 - step * 30, 500), 1: (1000 + step * 30, 500)})
            ts.advance(10)
        ts.up(1)
        self.assertIn("zoom_end", out.names(), "Ctrl must not be left held down")

    def test_mode_locks_so_a_wobbly_pinch_does_not_pan(self):
        _, out, ts = build(zoom_step_px=40)
        ts.down(0, 900, 500)
        ts.down(1, 1000, 500)
        ts.advance(20)
        # Spread hard first, then drift both fingers sideways.
        for step in range(1, 8):
            ts.move_many({0: (900 - step * 40, 500), 1: (1000 + step * 40, 500)})
            ts.advance(10)
        for step in range(1, 8):
            ts.move_many({0: (620 + step * 20, 500), 1: (1280 + step * 20, 500)})
            ts.advance(10)
        self.assertNotIn("move_rel", out.names())


class ClickAtCursor(unittest.TestCase):
    """The third finger is the left mouse button: down presses, up releases."""

    def _into_gesture(self, **overrides):
        engine, out, ts = build(**overrides)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(20, 200, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        self.assertEqual(engine.state, GESTURE)
        return engine, out, ts

    def test_third_finger_tap_is_a_click(self):
        engine, out, ts = self._into_gesture()
        ts.down(2, 400, 900)
        ts.advance(60)
        ts.up(2)
        buttons = [n for n in out.names() if n.startswith("button_")]
        self.assertEqual(buttons, ["button_down", "button_up"])
        self.assertEqual(engine.state, GESTURE, "the gesture continues after a click")

    def test_third_finger_held_drags(self):
        # Press, move the cursor while held, release: this is what makes text
        # selection and window dragging possible.
        engine, out, ts = self._into_gesture(cursor_mode="relative", cursor_speed=1.0)
        ts.down(2, 400, 900)
        ts.advance(20)
        pressed_at = len(out.calls)
        for offset in range(200, 400, 20):
            ts.move_many({0: (600 + offset, 500), 1: (800 + offset, 500)})
            ts.advance(10)
        moved_while_held = [
            name for name, _ in out.calls[pressed_at:] if name == "move_rel"
        ]
        self.assertTrue(moved_while_held, "the cursor must move while dragging")
        self.assertNotIn("button_up", out.names(), "button must stay down")
        ts.up(2)
        self.assertEqual(out.names()[-1], "button_up")

    def test_button_is_released_if_the_gesture_ends_first(self):
        # Lifting the two driving fingers while the third is still down must
        # not strand the mouse button in the pressed state.
        engine, out, ts = self._into_gesture()
        ts.down(2, 400, 900)
        ts.advance(20)
        self.assertIn("button_down", out.names())
        ts.up(0)
        ts.up(1)
        self.assertEqual(out.names().count("button_up"), 1)
        self.assertEqual(engine.state, DEAD)

    def test_button_is_released_on_bypass(self):
        engine, out, ts = self._into_gesture(bypass_hold_ms=1000)
        ts.down(2, 400, 900)
        ts.advance(20)
        ts.down(3, 500, 950)
        ts.advance(1100)
        ts.move_many({s: (500 + s * 100, 800) for s in range(4)})
        self.assertEqual(engine.state, BYPASS)
        self.assertEqual(out.names().count("button_up"), 1)

    def test_click_can_be_disabled(self):
        _, out, ts = self._into_gesture(enable_click_at_cursor=False)
        ts.down(2, 400, 900)
        ts.advance(60)
        ts.up(2)
        self.assertNotIn("button_down", out.names())

    def test_losing_a_driving_finger_ends_the_gesture(self):
        # If a primary lifts, the third finger must not silently take its place
        # -- the centroid would jump and the cursor would teleport.
        engine, out, ts = self._into_gesture(cursor_mode="relative", cursor_speed=1.0)
        ts.down(2, 100, 100)
        ts.advance(20)
        before = len(out.only("move_rel"))
        ts.up(0)
        ts.advance(10)
        ts.move_many({1: (900, 500), 2: (150, 150)})
        self.assertEqual(engine.state, DEAD)
        self.assertEqual(len(out.only("move_rel")), before,
                         "no cursor motion after the gesture ends")


class Bypass(unittest.TestCase):
    def test_four_finger_hold_toggles_bypass(self):
        engine, out, ts = build(bypass_hold_ms=1000)
        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        ts.advance(1100)
        self.assertEqual(engine.state, BYPASS)
        self.assertEqual(out.only("set_bypass"), [(True,)])

        for slot in range(4):
            ts.up(slot)
        ts.advance(50)
        # Nothing happens while bypassed.
        ts.down(0, 500, 500)
        ts.advance(100)
        ts.up(0)
        self.assertEqual(out.only("set_bypass"), [(True,)])
        self.assertNotIn("touch_tap", out.names())

        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        ts.advance(1100)
        self.assertEqual(out.only("set_bypass"), [(True,), (False,)])
        self.assertNotEqual(engine.state, BYPASS)

    def test_holding_longer_does_not_toggle_bypass_twice(self):
        # A real panel keeps emitting frames for as long as fingers are down.
        # Bypass must fire once per hold, not once per hold *interval*.
        engine, out, ts = build(bypass_hold_ms=1000)
        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        for index in range(400):
            ts.advance(10)
            ts.move_many({s: (300 + s * 200 + (index % 3), 600) for s in range(4)})
        self.assertEqual(engine.state, BYPASS)
        self.assertEqual(out.only("set_bypass"), [(True,)])

    def test_bypass_re_arms_after_lifting(self):
        engine, out, ts = build(bypass_hold_ms=1000)
        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        ts.advance(1100)
        ts.move_many({s: (300 + s * 200, 600) for s in range(4)})
        for slot in range(4):
            ts.up(slot)
        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        ts.advance(1100)
        ts.move_many({s: (300 + s * 200, 600) for s in range(4)})
        self.assertEqual(out.only("set_bypass"), [(True,), (False,)])

    def test_bypass_releases_a_held_touch(self):
        engine, out, ts = build(bypass_hold_ms=1000, hold_handoff_ms=100)
        ts.down(0, 500, 500)
        ts.advance(150)
        self.assertEqual(engine.state, PASSTHRU)
        for slot in range(1, 4):
            ts.down(slot, 300 + slot * 200, 800)
        ts.advance(1100)
        self.assertEqual(engine.state, BYPASS)
        self.assertIn("touch_up", out.names(), "the forwarded touch must be released")


class Orientation(unittest.TestCase):
    def test_rotation_maps_corners(self):
        config = Config(screen_width=1080, screen_height=1920, rotation=90)
        engine = Engine(config, FakeOutput(), X_RANGE, Y_RANGE)
        # Raw top-left -> rotated top-right.
        x, y = engine.to_screen(0, 0)
        self.assertAlmostEqual(x, 1080.0, places=3)
        self.assertAlmostEqual(y, 0.0, places=3)
        x, y = engine.to_screen(1920, 1080)
        self.assertAlmostEqual(x, 0.0, places=3)
        self.assertAlmostEqual(y, 1920.0, places=3)

    def test_inversion(self):
        config = Config(screen_width=1920, screen_height=1080, invert_x=True)
        engine = Engine(config, FakeOutput(), X_RANGE, Y_RANGE)
        x, y = engine.to_screen(0, 540)
        self.assertAlmostEqual(x, 1920.0, places=3)
        self.assertAlmostEqual(y, 540.0, places=3)

    def test_round_trip_through_the_output_mapping(self):
        # UinputOutput._to_device must invert Engine.to_screen exactly, or the
        # forwarded touches land in the wrong place.
        from stg.outputs import UinputOutput

        for rotation in (0, 90, 180, 270):
            for invert_x, invert_y in ((False, False), (True, False), (False, True)):
                config = Config(
                    screen_width=1920 if rotation in (0, 180) else 1080,
                    screen_height=1080 if rotation in (0, 180) else 1920,
                    rotation=rotation,
                    invert_x=invert_x,
                    invert_y=invert_y,
                )
                engine = Engine(config, FakeOutput(), X_RANGE, Y_RANGE)
                mapper = UinputOutput.__new__(UinputOutput)
                mapper.cfg = config
                mapper._x_min, mapper._x_span = 0, 1920
                mapper._y_min, mapper._y_span = 0, 1080
                for raw in ((0, 0), (1920, 1080), (480, 270), (1440, 810)):
                    screen = engine.to_screen(*raw)
                    back = mapper._to_device(*screen)
                    self.assertEqual(
                        back, raw,
                        "rotation=%d invert=(%s,%s) raw=%s -> %s -> %s"
                        % (rotation, invert_x, invert_y, raw, screen, back),
                    )


class Robustness(unittest.TestCase):
    def test_two_fingers_landing_in_one_frame_starts_a_gesture(self):
        engine, out, ts = build()
        engine.handle(EV_ABS, ABS_MT_SLOT, 0, ts.now)
        engine.handle(EV_ABS, ABS_MT_TRACKING_ID, 1, ts.now)
        engine.handle(EV_ABS, ABS_MT_POSITION_X, 600, ts.now)
        engine.handle(EV_ABS, ABS_MT_POSITION_Y, 500, ts.now)
        engine.handle(EV_ABS, ABS_MT_SLOT, 1, ts.now)
        engine.handle(EV_ABS, ABS_MT_TRACKING_ID, 2, ts.now)
        engine.handle(EV_ABS, ABS_MT_POSITION_X, 800, ts.now)
        engine.handle(EV_ABS, ABS_MT_POSITION_Y, 500, ts.now)
        engine.handle(EV_SYN, SYN_REPORT, 0, ts.now)
        self.assertEqual(engine.state, GESTURE)
        self.assertEqual(out.names(), [])

    def test_passthrough_touch_is_ended_before_gesture_mode(self):
        engine, out, ts = build()
        ts.down(0, 400, 400)
        ts.advance(10)
        ts.move(0, 460, 400)
        self.assertEqual(engine.state, PASSTHRU)
        ts.down(1, 900, 400)
        self.assertEqual(engine.state, GESTURE)
        self.assertEqual(out.names().count("touch_up"), 1)

    def test_session_ends_cleanly_when_all_fingers_lift(self):
        engine, _, ts = build()
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        ts.move(0, 700, 500)
        ts.advance(10)
        ts.up(0)
        self.assertEqual(engine.state, DEAD)
        ts.up(1)
        self.assertEqual(engine.state, IDLE)
        self.assertEqual(engine.fingers, {})

    def test_remaining_finger_after_a_gesture_does_not_start_a_touch(self):
        engine, out, ts = build(hold_handoff_ms=100)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        ts.up(1)
        ts.advance(400)
        self.assertEqual(engine.state, DEAD)
        self.assertNotIn("touch_down", out.names())

    def test_next_deadline_tracks_the_pending_hold(self):
        engine, _, ts = build(hold_handoff_ms=600)
        self.assertIsNone(engine.next_deadline(ts.now))
        ts.down(0, 500, 500)
        self.assertAlmostEqual(engine.next_deadline(ts.now), 0.6, places=3)
        ts.advance(300)
        self.assertAlmostEqual(engine.next_deadline(ts.now), 0.3, places=3)

    def test_degenerate_axis_range_is_rejected(self):
        with self.assertRaises(ValueError):
            Engine(Config(), FakeOutput(), (0, 0), (0, 1080))

    def test_unknown_config_option_is_rejected(self):
        with self.assertRaises(KeyError):
            Config(definitely_not_an_option=1)


class Fuzz(unittest.TestCase):
    """The daemon holds an exclusive grab on the only input device the handheld
    has. It must not be possible to crash it, or to strand a touch in the down
    state, with any sequence of touch events."""

    def test_random_event_streams(self):
        import random

        for seed in range(60):
            rng = random.Random(seed)
            engine, out, ts = build()
            down = set()
            for _ in range(300):
                action = rng.choice(["down", "up", "move", "wait"])
                slot = rng.randrange(5)
                if action == "down" and slot not in down:
                    down.add(slot)
                    ts.down(slot, rng.randrange(0, 1920), rng.randrange(0, 1080))
                elif action == "up" and slot in down:
                    down.discard(slot)
                    ts.up(slot)
                elif action == "move" and slot in down:
                    ts.move(slot, rng.randrange(0, 1920), rng.randrange(0, 1080))
                else:
                    ts.advance(rng.choice([5, 20, 120, 700]))

                touching = 0
                pressed = 0
                for name, _args in out.calls:
                    if name == "touch_down":
                        touching += 1
                    elif name == "touch_up":
                        touching -= 1
                    elif name == "button_down":
                        pressed += 1
                    elif name == "button_up":
                        pressed -= 1
                    self.assertIn(touching, (0, 1),
                                  "seed %d: unbalanced touch state" % seed)
                    self.assertIn(pressed, (0, 1),
                                  "seed %d: unbalanced mouse button state" % seed)

            for slot in sorted(down):
                ts.up(slot)
            ts.advance(50)

            self.assertEqual(engine.fingers, {}, "seed %d: leaked fingers" % seed)
            self.assertIn(engine.state, (IDLE, BYPASS), "seed %d: %s" % (seed, engine.state))
            if engine.state == IDLE:
                names = out.names()
                self.assertEqual(
                    names.count("touch_down"), names.count("touch_up"),
                    "seed %d: a touch was left pressed" % seed,
                )
            # A stranded mouse button is worse than a stranded touch: the
            # desktop would behave as though you were dragging forever.
            names = out.names()
            self.assertEqual(
                names.count("button_down"), names.count("button_up"),
                "seed %d: the mouse button was left held" % seed,
            )


class ConfigFile(unittest.TestCase):
    def _load(self, text):
        import tempfile

        from stg.main import load_config

        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as handle:
            handle.write(text)
            path = handle.name
        try:
            return load_config(path)
        finally:
            os.unlink(path)

    def test_types_are_coerced(self):
        config = self._load(
            "rotation = 90\n"
            "invert_x = true\n"
            "cursor_speed = 2.5\n"
            "enable_zoom = no\n"
        )
        self.assertEqual(config.rotation, 90)
        self.assertIs(config.invert_x, True)
        self.assertEqual(config.cursor_speed, 2.5)
        self.assertIs(config.enable_zoom, False)

    def test_comments_and_blank_lines_are_ignored(self):
        config = self._load("# a comment\n\n  tap_ms = 300  # trailing\n")
        self.assertEqual(config.tap_ms, 300)

    def test_bad_lines_do_not_abort_the_load(self):
        config = self._load(
            "tap_ms = notanumber\nbogus_option = 1\nno equals sign\nmove_slop = 20\n"
        )
        self.assertEqual(config.tap_ms, 250, "a bad value must keep the default")
        self.assertEqual(config.move_slop, 20, "later good lines must still apply")
        self.assertFalse(hasattr(config, "bogus_option"))

    def test_missing_file_yields_defaults(self):
        from stg.main import load_config

        config = load_config("/nonexistent/steamos-touch-gestures.conf")
        self.assertEqual(config.tap_ms, 250)

    def test_zoom_mode_accepts_valid_values(self):
        self.assertEqual(self._load("zoom_mode = app\n").zoom_mode, "app")
        self.assertEqual(self._load("zoom_mode = DESKTOP\n").zoom_mode, "desktop")

    def test_zoom_mode_rejects_nonsense(self):
        config = self._load("zoom_mode = sideways\n")
        self.assertEqual(config.zoom_mode, "desktop", "must fall back to the default")

    def test_zoom_defaults_to_the_desktop_magnifier(self):
        self.assertEqual(Config().zoom_mode, "desktop")


class ZoomOutput(unittest.TestCase):
    """The zoom sink emits key chords, which the engine tests never reach."""

    def _sink(self, mode):
        from stg.outputs import UinputOutput

        class Recorder:
            def __init__(self):
                self.events = []

            def emit(self, events):
                self.events.extend(events)

        out = UinputOutput.__new__(UinputOutput)
        out.cfg = Config(zoom_mode=mode)
        out._ctrl_held = False
        out._meta_held = False
        out.mouse = Recorder()
        return out

    def test_desktop_mode_sends_meta_plus_and_minus(self):
        from stg.constants import EV_KEY, KEY_EQUAL, KEY_LEFTMETA, KEY_MINUS

        out = self._sink("desktop")
        out.zoom(2)
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes[0], (KEY_LEFTMETA, 1), "Meta must be held first")
        self.assertEqual(codes.count((KEY_EQUAL, 1)), 2, "one tap per notch")
        self.assertEqual(codes.count((KEY_EQUAL, 0)), 2, "every tap released")

        out.zoom(-1)
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes.count((KEY_MINUS, 1)), 1)
        self.assertEqual(codes.count((KEY_LEFTMETA, 1)), 1,
                         "Meta stays held across the gesture, not re-pressed")
        self.assertTrue(all(t == EV_KEY for t, _, _ in out.mouse.events),
                        "desktop mode must not emit wheel events")

    def test_meta_is_released_when_the_gesture_ends(self):
        from stg.constants import KEY_LEFTMETA

        out = self._sink("desktop")
        out.zoom(1)
        out.zoom_end()
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes[-1], (KEY_LEFTMETA, 0),
                         "a stuck Meta key would break the whole desktop")
        out.zoom_end()
        self.assertEqual(codes.count((KEY_LEFTMETA, 0)), 1, "release is idempotent")

    def test_meta_is_never_tapped_bare(self):
        # Meta pressed and released with nothing between it opens the
        # application launcher. Every release must follow a real chord.
        from stg.constants import KEY_EQUAL, KEY_LEFTMETA

        out = self._sink("desktop")
        out.zoom(1)
        out.zoom_end()
        codes = [(code, value) for _, code, value in out.mouse.events]
        press = codes.index((KEY_LEFTMETA, 1))
        release = codes.index((KEY_LEFTMETA, 0))
        between = codes[press + 1:release]
        self.assertIn((KEY_EQUAL, 1), between)

    def test_app_mode_still_sends_ctrl_wheel(self):
        from stg.constants import EV_REL, KEY_LEFTCTRL, REL_WHEEL

        out = self._sink("app")
        out.zoom(3)
        self.assertIn((1, KEY_LEFTCTRL, 1), out.mouse.events)
        wheel = [v for t, c, v in out.mouse.events if t == EV_REL and c == REL_WHEEL]
        self.assertEqual(wheel, [1, 1, 1])

    def test_zero_notches_emit_nothing(self):
        out = self._sink("desktop")
        out.zoom(0)
        self.assertEqual(out.mouse.events, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
