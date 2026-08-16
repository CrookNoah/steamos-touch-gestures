#!/usr/bin/env python3
"""Gesture engine tests.

The engine is pure logic, so the full gesture vocabulary can be exercised
without a touchscreen: we synthesise the same multi-touch event frames the
kernel would produce and assert on what the output sink was asked to do.

Run with:  python3 test_engine.py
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
    BYPASS,
    Config,
    DEAD,
    DRAG,
    Engine,
    IDLE,
    ONE,
    TWO,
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

    def down(self, slot, x, y):
        self.slots[slot] = (x, y)
        self.engine.handle(EV_ABS, ABS_MT_SLOT, slot, self.now)
        self.engine.handle(EV_ABS, ABS_MT_TRACKING_ID, slot + 1, self.now)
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

    def stroke(self, slot, x0, y0, x1, y1, steps=10, ms=10):
        """One finger dragged in a straight line."""
        self.down(slot, x0, y0)
        for index in range(1, steps + 1):
            self.advance(ms)
            self.move(slot, x0 + (x1 - x0) * index // steps,
                      y0 + (y1 - y0) * index // steps)


def build(**overrides):
    config = Config(screen_width=1920, screen_height=1080, **overrides)
    out = FakeOutput()
    engine = Engine(config, out, X_RANGE, Y_RANGE)
    return engine, out, Touchscreen(engine)


class OneFingerPointer(unittest.TestCase):
    def test_one_finger_drag_moves_the_pointer(self):
        engine, out, ts = build(cursor_speed=1.0)
        ts.stroke(0, 400, 400, 700, 400)
        self.assertEqual(engine.state, ONE)
        moves = out.only("move_rel")
        self.assertTrue(moves, "a single finger must move the pointer")
        self.assertAlmostEqual(sum(dx for dx, _ in moves), 300, delta=2)
        self.assertEqual(sum(abs(dy) for _, dy in moves), 0)

    def test_no_movement_inside_the_slop(self):
        _, out, ts = build(move_slop=10)
        ts.down(0, 400, 400)
        ts.advance(10)
        ts.move(0, 405, 402)
        self.assertEqual(out.names(), [])

    def test_slop_is_replayed_so_the_pointer_does_not_lag(self):
        _, out, ts = build(cursor_speed=1.0, move_slop=10)
        ts.stroke(0, 400, 400, 500, 400)
        # The full 100px of finger travel should reach the pointer, including
        # the first 10px spent deciding this was a move at all.
        self.assertAlmostEqual(sum(dx for dx, _ in out.only("move_rel")), 100, delta=2)

    def test_cursor_speed_scales_motion(self):
        _, out, ts = build(cursor_speed=2.0)
        ts.stroke(0, 400, 400, 500, 400)
        self.assertAlmostEqual(sum(dx for dx, _ in out.only("move_rel")), 200, delta=4)

    def test_diagonal_drag_moves_both_axes(self):
        _, out, ts = build(cursor_speed=1.0)
        ts.stroke(0, 300, 300, 500, 500)
        moves = out.only("move_rel")
        self.assertAlmostEqual(sum(dx for dx, _ in moves), 200, delta=2)
        self.assertAlmostEqual(sum(dy for _, dy in moves), 200, delta=2)

    def test_pointer_can_be_disabled(self):
        _, out, ts = build(enable_pointer=False)
        ts.stroke(0, 400, 400, 700, 400)
        self.assertNotIn("move_rel", out.names())


class Tap(unittest.TestCase):
    def test_quick_tap_clicks(self):
        engine, out, ts = build()
        ts.down(0, 400, 400)
        ts.advance(80)
        ts.up(0)
        self.assertEqual(out.only("click"), [()])
        self.assertEqual(engine.state, IDLE)

    def test_a_drag_is_not_a_click(self):
        _, out, ts = build()
        ts.stroke(0, 400, 400, 700, 400)
        ts.up(0)
        self.assertNotIn("click", out.names())

    def test_slow_press_is_not_a_click(self):
        _, out, ts = build(tap_ms=250)
        ts.down(0, 400, 400)
        ts.advance(600)
        ts.up(0)
        self.assertNotIn("click", out.names())

    def test_click_can_be_disabled(self):
        _, out, ts = build(enable_click=False)
        ts.down(0, 400, 400)
        ts.advance(80)
        ts.up(0)
        self.assertNotIn("click", out.names())


class TapAndDrag(unittest.TestCase):
    """Tap, then put the finger straight back down and move: click-and-drag."""

    def test_tap_then_hold_drags(self):
        engine, out, ts = build(cursor_speed=1.0, double_tap_ms=320)
        ts.down(0, 400, 400)
        ts.advance(60)
        ts.up(0)
        ts.advance(80)  # well inside the double-tap window
        ts.down(0, 400, 400)
        self.assertEqual(engine.state, DRAG)
        self.assertIn("button_down", out.names())

        for index in range(1, 11):
            ts.advance(10)
            ts.move(0, 400 + index * 20, 400)
        held = out.names()
        self.assertNotIn("button_up", held, "the button must stay down while dragging")
        self.assertTrue(out.only("move_rel"), "the pointer must move while dragging")

        ts.up(0)
        self.assertEqual(out.names()[-1], "button_up")
        self.assertEqual(engine.state, IDLE)

    def test_drag_tracks_from_the_first_pixel(self):
        # No movement slop when dragging: the button is already down, so any
        # hesitation would be visible as the selection not following the finger.
        _, out, ts = build(cursor_speed=1.0)
        ts.down(0, 400, 400)
        ts.advance(60)
        ts.up(0)
        ts.advance(80)
        ts.down(0, 400, 400)
        ts.advance(10)
        ts.move(0, 405, 400)
        self.assertEqual(out.only("move_rel"), [(5, 0)])

    def test_late_second_tap_is_just_another_tap(self):
        engine, out, ts = build(double_tap_ms=320)
        ts.down(0, 400, 400)
        ts.advance(60)
        ts.up(0)
        ts.advance(600)  # outside the window
        ts.down(0, 400, 400)
        self.assertEqual(engine.state, ONE)
        self.assertNotIn("button_down", out.names())


class TwoFingerScroll(unittest.TestCase):
    def _drag(self, out, ts, dx, dy, steps=10):
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for index in range(1, steps + 1):
            ts.move_many({
                0: (600 + dx * index // steps, 500 + dy * index // steps),
                1: (800 + dx * index // steps, 500 + dy * index // steps),
            })
            ts.advance(10)

    def test_two_finger_drag_scrolls(self):
        engine, out, ts = build(scroll_step_px=30)
        self._drag(out, ts, 0, 300)
        self.assertEqual(engine.state, TWO)
        self.assertTrue(out.only("scroll"), "two fingers must scroll")
        self.assertNotIn("move_rel", out.names(), "two fingers must not move the pointer")
        self.assertNotIn("zoom", out.names(), "a parallel drag must not zoom")

    def test_natural_scrolling_follows_the_fingers(self):
        _, out, ts = build(scroll_step_px=30, natural_scroll=True)
        self._drag(out, ts, 0, 300)
        vertical = sum(v for _, v in out.only("scroll"))
        self.assertGreater(vertical, 0, "dragging down should bring content down")

    def test_natural_scrolling_can_be_inverted(self):
        _, out, ts = build(scroll_step_px=30, natural_scroll=False)
        self._drag(out, ts, 0, 300)
        vertical = sum(v for _, v in out.only("scroll"))
        self.assertLess(vertical, 0)

    def test_horizontal_scrolling(self):
        _, out, ts = build(scroll_step_px=30)
        self._drag(out, ts, 300, 0)
        horizontal = sum(h for h, _ in out.only("scroll"))
        self.assertNotEqual(horizontal, 0)

    def test_scroll_can_be_disabled(self):
        _, out, ts = build(enable_scroll=False)
        self._drag(out, ts, 0, 300)
        self.assertNotIn("scroll", out.names())

    def test_scroll_survives_per_finger_jitter(self):
        # Real digitisers wobble per finger per frame; that noise must not
        # accumulate into a bogus "the user is pinching" verdict.
        _, out, ts = build(scroll_step_px=30)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        jitter = [3, -4, 2, -3, 5, -2, 4, -5]
        for index, offset in enumerate(range(30, 330, 30)):
            wobble = jitter[index % len(jitter)]
            ts.move_many({0: (600 + wobble, 500 + offset),
                          1: (800 - wobble, 500 + offset)})
            ts.advance(10)
        self.assertTrue(out.only("scroll"))
        self.assertNotIn("zoom", out.names())

    def test_scroll_survives_fingers_reported_in_separate_frames(self):
        _, out, ts = build(scroll_step_px=30)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(30, 330, 30):
            ts.move(0, 600, 500 + offset)
            ts.move(1, 800, 500 + offset)
            ts.advance(10)
        self.assertTrue(out.only("scroll"))
        self.assertNotIn("zoom", out.names())


class PinchZoom(unittest.TestCase):
    def _pinch(self, ts, inward, steps=10):
        ts.down(0, 900, 500)
        ts.down(1, 1000, 500)
        ts.advance(20)
        for step in range(1, steps + 1):
            delta = step * 30 * (-1 if inward else 1)
            ts.move_many({0: (900 - delta, 500), 1: (1000 + delta, 500)})
            ts.advance(10)

    def test_spreading_zooms_in(self):
        _, out, ts = build(zoom_step_px=50)
        self._pinch(ts, inward=False)
        self.assertGreater(sum(args[0] for args in out.only("zoom")), 0)
        self.assertNotIn("scroll", out.names(), "a symmetric pinch must not scroll")

    def test_closing_zooms_out(self):
        _, out, ts = build(zoom_step_px=50)
        ts.down(0, 500, 500)
        ts.down(1, 1400, 500)
        ts.advance(20)
        for step in range(1, 11):
            ts.move_many({0: (500 + step * 40, 500), 1: (1400 - step * 40, 500)})
            ts.advance(10)
        self.assertLess(sum(args[0] for args in out.only("zoom")), 0)

    def test_zoom_is_released_when_the_gesture_ends(self):
        _, out, ts = build(zoom_step_px=50)
        self._pinch(ts, inward=False)
        ts.up(1)
        self.assertIn("zoom_end", out.names(), "a modifier must not be left held")

    def test_zoom_can_be_disabled(self):
        _, out, ts = build(enable_zoom=False)
        self._pinch(ts, inward=False)
        self.assertNotIn("zoom", out.names())


class TwoFingerTap(unittest.TestCase):
    def test_two_finger_tap_right_clicks(self):
        engine, out, ts = build()
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(90)
        ts.up(0)
        ts.up(1)
        self.assertEqual(out.only("right_click"), [()])
        self.assertEqual(engine.state, IDLE)

    def test_a_scroll_is_not_a_right_click(self):
        _, out, ts = build(scroll_step_px=30)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(30, 300, 30):
            ts.move_many({0: (600, 500 + offset), 1: (800, 500 + offset)})
            ts.advance(10)
        ts.up(0)
        ts.up(1)
        self.assertNotIn("right_click", out.names())

    def test_a_slow_two_finger_rest_is_not_a_right_click(self):
        _, out, ts = build(tap_ms=250)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(600)
        ts.up(0)
        ts.up(1)
        self.assertNotIn("right_click", out.names())

    def test_right_click_can_be_disabled(self):
        _, out, ts = build(enable_right_click=False)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(90)
        ts.up(0)
        ts.up(1)
        self.assertNotIn("right_click", out.names())


class Transitions(unittest.TestCase):
    def test_second_finger_cancels_a_pointer_move(self):
        engine, out, ts = build()
        ts.stroke(0, 400, 400, 600, 400)
        before = len(out.only("move_rel"))
        ts.down(1, 900, 400)
        self.assertEqual(engine.state, TWO)
        ts.advance(10)
        ts.move_many({0: (700, 500), 1: (1000, 500)})
        self.assertEqual(len(out.only("move_rel")), before,
                         "two fingers must stop moving the pointer")

    def test_second_finger_releases_a_held_drag_button(self):
        engine, out, ts = build()
        ts.down(0, 400, 400)
        ts.advance(60)
        ts.up(0)
        ts.advance(80)
        ts.down(0, 400, 400)
        self.assertEqual(engine.state, DRAG)
        ts.down(1, 900, 400)
        self.assertEqual(engine.state, TWO)
        self.assertEqual(out.names().count("button_up"), 1)

    def test_losing_a_driving_finger_ends_the_two_finger_gesture(self):
        engine, out, ts = build(scroll_step_px=30)
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        for offset in range(30, 200, 30):
            ts.move_many({0: (600, 500 + offset), 1: (800, 500 + offset)})
            ts.advance(10)
        before = len(out.only("scroll"))
        ts.up(0)
        self.assertEqual(engine.state, DEAD)
        ts.advance(10)
        ts.move(1, 800, 900)
        self.assertEqual(len(out.only("scroll")), before,
                         "the remaining finger must not keep scrolling")

    def test_remaining_finger_does_not_become_a_pointer(self):
        engine, out, ts = build()
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        ts.up(1)
        before = len(out.only("move_rel"))
        for offset in range(20, 200, 20):
            ts.advance(10)
            ts.move(0, 600 + offset, 500)
        self.assertEqual(engine.state, DEAD)
        self.assertEqual(len(out.only("move_rel")), before)

    def test_session_ends_cleanly(self):
        engine, _, ts = build()
        ts.down(0, 600, 500)
        ts.down(1, 800, 500)
        ts.advance(20)
        ts.up(0)
        ts.up(1)
        self.assertEqual(engine.state, IDLE)
        self.assertEqual(engine.fingers, {})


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
        ts.down(0, 500, 500)
        ts.advance(100)
        ts.up(0)
        self.assertNotIn("click", out.names(), "bypassed means hands off")

        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        ts.advance(1100)
        self.assertEqual(out.only("set_bypass"), [(True,), (False,)])

    def test_holding_longer_does_not_toggle_twice(self):
        engine, out, ts = build(bypass_hold_ms=1000)
        for slot in range(4):
            ts.down(slot, 300 + slot * 200, 600)
        for index in range(400):
            ts.advance(10)
            ts.move_many({s: (300 + s * 200 + (index % 3), 600) for s in range(4)})
        self.assertEqual(engine.state, BYPASS)
        self.assertEqual(out.only("set_bypass"), [(True,)])

    def test_bypass_releases_a_held_button(self):
        engine, out, ts = build(bypass_hold_ms=1000)
        ts.down(0, 400, 400)
        ts.advance(60)
        ts.up(0)
        ts.advance(80)
        ts.down(0, 400, 400)
        self.assertEqual(engine.state, DRAG)
        for slot in range(1, 4):
            ts.down(slot, 300 + slot * 200, 800)
        ts.advance(1100)
        ts.move_many({s: (300 + s * 200, 800) for s in range(4)})
        self.assertEqual(engine.state, BYPASS)
        self.assertEqual(out.names().count("button_up"), 1)


class Orientation(unittest.TestCase):
    def test_rotation_maps_corners(self):
        config = Config(screen_width=1080, screen_height=1920, rotation=90)
        engine = Engine(config, FakeOutput(), X_RANGE, Y_RANGE)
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

    def test_rotation_changes_which_way_the_pointer_goes(self):
        config = Config(screen_width=1080, screen_height=1920, rotation=90,
                        cursor_speed=1.0)
        out = FakeOutput()
        engine = Engine(config, out, X_RANGE, Y_RANGE)
        ts = Touchscreen(engine)
        ts.stroke(0, 400, 400, 700, 400)  # raw +x
        moves = out.only("move_rel")
        self.assertTrue(moves)
        # Under 90 degrees, raw +x becomes screen +y.
        self.assertEqual(sum(dx for dx, _ in moves), 0)
        self.assertNotEqual(sum(dy for _, dy in moves), 0)


class Robustness(unittest.TestCase):
    def test_degenerate_axis_range_is_rejected(self):
        with self.assertRaises(ValueError):
            Engine(Config(), FakeOutput(), (0, 0), (0, 1080))

    def test_unknown_config_option_is_rejected(self):
        with self.assertRaises(KeyError):
            Config(definitely_not_an_option=1)

    def test_two_fingers_landing_in_one_frame_starts_a_two_finger_gesture(self):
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
        self.assertEqual(engine.state, TWO)
        self.assertEqual(out.names(), [])


class Fuzz(unittest.TestCase):
    """The daemon holds an exclusive grab on the only input device the handheld
    has. No sequence of touch events may crash it or strand the mouse button."""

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

                pressed = 0
                for name, _args in out.calls:
                    if name == "button_down":
                        pressed += 1
                    elif name == "button_up":
                        pressed -= 1
                    self.assertIn(pressed, (0, 1),
                                  "seed %d: unbalanced mouse button state" % seed)

            for slot in sorted(down):
                ts.up(slot)
            ts.advance(50)

            self.assertEqual(engine.fingers, {}, "seed %d: leaked fingers" % seed)
            self.assertIn(engine.state, (IDLE, BYPASS), "seed %d: %s" % (seed, engine.state))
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
            "rotation = 90\ninvert_x = true\ncursor_speed = 2.5\nenable_zoom = no\n"
        )
        self.assertEqual(config.rotation, 90)
        self.assertIs(config.invert_x, True)
        self.assertEqual(config.cursor_speed, 2.5)
        self.assertIs(config.enable_zoom, False)

    def test_natural_scroll_is_a_boolean(self):
        self.assertIs(self._load("natural_scroll = false\n").natural_scroll, False)

    def test_comments_and_blank_lines_are_ignored(self):
        self.assertEqual(self._load("# c\n\n  tap_ms = 300  # t\n").tap_ms, 300)

    def test_bad_lines_do_not_abort_the_load(self):
        config = self._load(
            "tap_ms = notanumber\nbogus = 1\nno equals sign\nmove_slop = 20\n"
        )
        self.assertEqual(config.tap_ms, 250, "a bad value must keep the default")
        self.assertEqual(config.move_slop, 20, "later good lines must still apply")

    def test_zoom_mode_rejects_nonsense(self):
        self.assertEqual(self._load("zoom_mode = sideways\n").zoom_mode, "desktop")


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
        out._pressed = False
        out.mouse = Recorder()
        return out

    def test_desktop_mode_sends_meta_plus_and_minus(self):
        from stg.constants import EV_KEY, KEY_EQUAL, KEY_LEFTMETA, KEY_MINUS

        out = self._sink("desktop")
        out.zoom(2)
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes[0], (KEY_LEFTMETA, 1), "Meta must be held first")
        self.assertEqual(codes.count((KEY_EQUAL, 1)), 2, "one tap per notch")
        out.zoom(-1)
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes.count((KEY_MINUS, 1)), 1)
        self.assertEqual(codes.count((KEY_LEFTMETA, 1)), 1, "Meta stays held")
        self.assertTrue(all(t == EV_KEY for t, _, _ in out.mouse.events))

    def test_meta_is_released_and_never_tapped_bare(self):
        from stg.constants import KEY_EQUAL, KEY_LEFTMETA

        out = self._sink("desktop")
        out.zoom(1)
        out.zoom_end()
        codes = [(code, value) for _, code, value in out.mouse.events]
        self.assertEqual(codes[-1], (KEY_LEFTMETA, 0),
                         "a stuck Meta key would break the whole desktop")
        press = codes.index((KEY_LEFTMETA, 1))
        release = codes.index((KEY_LEFTMETA, 0))
        self.assertIn((KEY_EQUAL, 1), codes[press + 1:release],
                      "a bare Meta tap opens the application launcher")
        out.zoom_end()
        self.assertEqual(codes.count((KEY_LEFTMETA, 0)), 1, "release is idempotent")

    def test_app_mode_sends_ctrl_wheel(self):
        from stg.constants import EV_REL, KEY_LEFTCTRL, REL_WHEEL

        out = self._sink("app")
        out.zoom(3)
        self.assertIn((1, KEY_LEFTCTRL, 1), out.mouse.events)
        wheel = [v for t, c, v in out.mouse.events if t == EV_REL and c == REL_WHEEL]
        self.assertEqual(wheel, [1, 1, 1])

    def test_button_press_is_idempotent(self):
        from stg.constants import BTN_LEFT

        out = self._sink("desktop")
        out.button_down()
        out.button_down()
        out.button_up()
        out.button_up()
        presses = [(c, v) for _, c, v in out.mouse.events if c == BTN_LEFT]
        self.assertEqual(presses, [(BTN_LEFT, 1), (BTN_LEFT, 0)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
