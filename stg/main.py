"""Daemon entry point."""

import argparse
import errno
import fcntl
import glob
import os
import re
import select
import signal
import sys
import time

from .constants import (
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    EV_ABS,
    EV_SYN,
    SYN_REPORT,
)
from .engine import Config, Engine
from .linuxinput import find_touchscreen
from .outputs import UinputOutput

CONFIG_PATH = os.path.expanduser("~/.config/steamos-touch-gestures.conf")
LOCK_PATH = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "steamos-touch-gestures.lock"
)

BOOL_OPTIONS = {
    "invert_x",
    "invert_y",
    "enable_right_click",
    "enable_cursor_drag",
    "enable_zoom",
    "enable_click_at_cursor",
}
FLOAT_OPTIONS = {"cursor_speed"}


def log(message):
    sys.stderr.write("%s\n" % message)
    sys.stderr.flush()


# --------------------------------------------------------------------- config
def detect_screen():
    """Best-effort primary display size from the DRM connectors in sysfs."""
    for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
        try:
            with open(status_path) as handle:
                if handle.read().strip() != "connected":
                    continue
            with open(os.path.join(os.path.dirname(status_path), "modes")) as handle:
                first = handle.readline().strip()
        except OSError:
            continue
        match = re.match(r"^(\d+)x(\d+)", first)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def load_config(path=CONFIG_PATH):
    config = Config()
    detected = detect_screen()
    if detected:
        config.screen_width, config.screen_height = detected

    if not os.path.exists(path):
        return config

    with open(path) as handle:
        for lineno, raw in enumerate(handle, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if "=" not in line:
                log("config line %d ignored: %r" % (lineno, raw.strip()))
                continue
            key, value = (part.strip() for part in line.split("=", 1))
            if not hasattr(config, key):
                log("config line %d: unknown option %r" % (lineno, key))
                continue
            try:
                if key in BOOL_OPTIONS:
                    parsed = value.lower() in ("1", "true", "yes", "on")
                elif key in FLOAT_OPTIONS:
                    parsed = float(value)
                else:
                    parsed = int(value)
            except ValueError:
                log("config line %d: bad value %r for %s" % (lineno, value, key))
                continue
            setattr(config, key, parsed)
    return config


# ------------------------------------------------------------------- guards
def in_gaming_mode():
    """True when running under the gamescope (Big Picture) session."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    session = os.environ.get("XDG_SESSION_DESKTOP", "").lower()
    return "gamescope" in desktop or "gamescope" in session


def acquire_lock():
    handle = open(LOCK_PATH, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


# ------------------------------------------------------------------ sub-modes
def cmd_list():
    import glob as _glob

    from .constants import INPUT_PROP_DIRECT
    from .linuxinput import InputDevice

    for node in sorted(_glob.glob("/dev/input/event*")):
        try:
            device = InputDevice(node)
        except OSError as exc:
            print("%-20s <unreadable: %s>" % (node, exc.strerror))
            continue
        try:
            touch = device.has_property(INPUT_PROP_DIRECT) and device.has_abs(
                ABS_MT_POSITION_X
            )
            print("%-20s %-45s %s" % (node, device.name, "TOUCHSCREEN" if touch else ""))
        finally:
            device.close()
    return 0


def cmd_calibrate(args):
    source = find_touchscreen(args.device_name, args.device)
    if source is None:
        log("no touchscreen found; try --list")
        return 1
    config = load_config(args.config)
    engine = Engine(
        config,
        None,
        (source.absinfo(ABS_MT_POSITION_X)["min"], source.absinfo(ABS_MT_POSITION_X)["max"]),
        (source.absinfo(ABS_MT_POSITION_Y)["min"], source.absinfo(ABS_MT_POSITION_Y)["max"]),
    )
    print("Device : %s (%s)" % (source.name, source.path))
    print("Screen : %dx%d  rotation=%d invert_x=%s invert_y=%s"
          % (config.screen_width, config.screen_height, config.rotation,
             config.invert_x, config.invert_y))
    print("Touch the four corners of the screen. Ctrl-C to stop.\n")
    print("Top-left should read near (0, 0) and bottom-right near (%d, %d)."
          % (config.screen_width, config.screen_height))
    print("If they are swapped or mirrored, set rotation / invert_x / invert_y")
    print("in %s\n" % args.config)

    raw = {"x": 0, "y": 0}
    try:
        while True:
            for etype, code, value in source.read_events():
                if etype == EV_ABS and code == ABS_MT_POSITION_X:
                    raw["x"] = value
                elif etype == EV_ABS and code == ABS_MT_POSITION_Y:
                    raw["y"] = value
                elif etype == EV_SYN and code == SYN_REPORT:
                    sx, sy = engine.to_screen(raw["x"], raw["y"])
                    sys.stdout.write(
                        "\rraw=(%6d,%6d)   screen=(%7.1f,%7.1f)   "
                        % (raw["x"], raw["y"], sx, sy)
                    )
                    sys.stdout.flush()
    except KeyboardInterrupt:
        print()
    finally:
        source.close()
    return 0


# ----------------------------------------------------------------------- main
def run(args):
    if in_gaming_mode() and not args.force:
        log("gamescope session detected; this daemon is Desktop Mode only. Exiting.")
        return 0

    lock = acquire_lock()
    if lock is None:
        log("another instance is already running (%s)" % LOCK_PATH)
        return 1

    source = find_touchscreen(args.device_name, args.device)
    if source is None:
        log("no touchscreen found. Run with --list to see input devices.")
        return 1

    config = load_config(args.config)
    x_axis = source.absinfo(ABS_MT_POSITION_X)
    y_axis = source.absinfo(ABS_MT_POSITION_Y)

    try:
        out = UinputOutput(source, config, on_bypass=None)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            log("cannot open /dev/uinput (%s). Is the install's udev rule in place "
                "and have you rebooted?" % exc.strerror)
        elif exc.errno == errno.ENOENT:
            log("/dev/uinput is missing. Load the module: sudo modprobe uinput")
        else:
            log("cannot create virtual devices: %s" % exc)
        source.close()
        return 1

    def on_bypass(enabled):
        if enabled:
            source.ungrab()
            log("bypass ON  - touchscreen released, gestures disabled")
        else:
            source.grab()
            log("bypass OFF - gestures active")

    out.on_bypass = on_bypass

    engine = Engine(config, out, (x_axis["min"], x_axis["max"]), (y_axis["min"], y_axis["max"]))

    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)
    os.set_blocking(wake_r, False)
    signal.set_wakeup_fd(wake_w)
    stopping = {"flag": False}

    def stop(_signum, _frame):
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        source.grab()
    except OSError as exc:
        log("cannot grab the touchscreen: %s" % exc)
        out.close()
        source.close()
        return 1

    log("watching %s (%s) at %dx%d"
        % (source.name, source.path, config.screen_width, config.screen_height))

    exit_code = 0
    try:
        while not stopping["flag"]:
            timeout = engine.next_deadline(time.monotonic())
            if timeout is None:
                timeout = 1.0
            try:
                ready, _, _ = select.select([source.fd, wake_r], [], [], timeout)
            except (OSError, select.error) as exc:
                if getattr(exc, "errno", None) == errno.EINTR:
                    continue
                raise

            if wake_r in ready:
                try:
                    os.read(wake_r, 64)
                except BlockingIOError:
                    pass

            if source.fd in ready:
                try:
                    events = source.read_events()
                except OSError as exc:
                    if exc.errno == errno.ENODEV:
                        log("touchscreen disappeared; exiting so systemd can restart us")
                        exit_code = 1
                        break
                    if exc.errno in (errno.EAGAIN, errno.EINTR):
                        events = []
                    else:
                        raise
                # While bypassed the device is ungrabbed, so the compositor sees
                # these events too; the engine only watches for the four-finger
                # hold that re-enables gestures.
                now = time.monotonic()
                for etype, code, value in events:
                    engine.handle(etype, code, value, now)

            engine.tick(time.monotonic())
    finally:
        signal.set_wakeup_fd(-1)
        os.close(wake_r)
        os.close(wake_w)
        out.close()
        source.close()
        lock.close()
    return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="steamos-touch-gestures",
        description="Touchscreen gestures for SteamOS Desktop Mode.",
    )
    parser.add_argument("--list", action="store_true", help="list input devices and exit")
    parser.add_argument("--calibrate", action="store_true",
                        help="print live touch coordinates to check orientation")
    parser.add_argument("--device", help="explicit /dev/input/eventN to use")
    parser.add_argument("--device-name", help="substring of the touchscreen's name")
    parser.add_argument("--config", default=CONFIG_PATH, help="config file path")
    parser.add_argument("--force", action="store_true",
                        help="run even if a gamescope session is detected")
    args = parser.parse_args(argv)

    if args.list:
        return cmd_list()
    if args.calibrate:
        return cmd_calibrate(args)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
