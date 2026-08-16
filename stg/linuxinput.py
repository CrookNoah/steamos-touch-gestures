"""Thin evdev / uinput bindings built on ctypes-free stdlib calls.

Everything here talks to the kernel directly with ``fcntl.ioctl`` and
``os.read``/``os.write``, so the daemon has no third-party dependencies. That
matters on SteamOS, which ships Python but no compiler to build native wheels
against the immutable system image.
"""

import fcntl
import glob
import os
import struct

from .constants import (
    ABS_CNT,
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABSINFO_FMT,
    ABSINFO_SIZE,
    BUS_VIRTUAL,
    EV_ABS,
    EV_KEY,
    EV_REL,
    EV_SYN,
    EVENT_FMT,
    EVENT_SIZE,
    EVIOCGABS,
    EVIOCGBIT,
    EVIOCGID,
    EVIOCGNAME,
    EVIOCGPROP,
    EVIOCGRAB,
    INPUT_PROP_CNT,
    INPUT_PROP_DIRECT,
    KEY_CNT,
    SYN_REPORT,
    UI_DEV_CREATE,
    UI_DEV_DESTROY,
    UI_SET_ABSBIT,
    UI_SET_EVBIT,
    UI_SET_KEYBIT,
    UI_SET_PROPBIT,
    UI_SET_RELBIT,
    UINPUT_MAX_NAME_SIZE,
    UINPUT_USER_DEV_FMT,
)


def _bit_is_set(buf, bit):
    return bool(buf[bit // 8] & (1 << (bit % 8)))


class InputDevice:
    """A read-only handle on /dev/input/eventN."""

    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY)
        self._grabbed = False

    # ------------------------------------------------------------- interrogate
    @property
    def name(self):
        buf = bytearray(256)
        try:
            length = fcntl.ioctl(self.fd, EVIOCGNAME(len(buf)), buf)
        except OSError:
            return ""
        return bytes(buf[: max(0, length)]).rstrip(b"\x00").decode("utf-8", "replace")

    @property
    def ids(self):
        buf = bytearray(8)
        try:
            fcntl.ioctl(self.fd, EVIOCGID, buf)
        except OSError:
            return (0, 0, 0, 0)
        return struct.unpack("<HHHH", bytes(buf))

    def has_property(self, prop):
        buf = bytearray((INPUT_PROP_CNT + 7) // 8)
        try:
            fcntl.ioctl(self.fd, EVIOCGPROP(len(buf)), buf)
        except OSError:
            return False
        return _bit_is_set(buf, prop)

    def has_abs(self, axis):
        buf = bytearray((ABS_CNT + 7) // 8)
        try:
            fcntl.ioctl(self.fd, EVIOCGBIT(EV_ABS, len(buf)), buf)
        except OSError:
            return False
        return _bit_is_set(buf, axis)

    def has_key(self, code):
        buf = bytearray((KEY_CNT + 7) // 8)
        try:
            fcntl.ioctl(self.fd, EVIOCGBIT(EV_KEY, len(buf)), buf)
        except OSError:
            return False
        return _bit_is_set(buf, code)

    def absinfo(self, axis):
        buf = bytearray(ABSINFO_SIZE)
        fcntl.ioctl(self.fd, EVIOCGABS(axis), buf)
        value, minimum, maximum, fuzz, flat, resolution = struct.unpack(
            ABSINFO_FMT, bytes(buf)
        )
        return {
            "value": value,
            "min": minimum,
            "max": maximum,
            "fuzz": fuzz,
            "flat": flat,
            "res": resolution,
        }

    # ------------------------------------------------------------------ control
    def grab(self):
        if not self._grabbed:
            fcntl.ioctl(self.fd, EVIOCGRAB, 1)
            self._grabbed = True

    def ungrab(self):
        if self._grabbed:
            try:
                fcntl.ioctl(self.fd, EVIOCGRAB, 0)
            except OSError:
                pass
            self._grabbed = False

    @property
    def grabbed(self):
        return self._grabbed

    def read_events(self):
        """Read whatever is pending. Returns a list of (type, code, value)."""
        data = os.read(self.fd, EVENT_SIZE * 256)
        events = []
        for offset in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
            _, _, etype, code, value = struct.unpack(
                EVENT_FMT, data[offset : offset + EVENT_SIZE]
            )
            events.append((etype, code, value))
        return events

    def close(self):
        self.ungrab()
        try:
            os.close(self.fd)
        except OSError:
            pass


def find_touchscreen(name_hint=None, path=None):
    """Locate the built-in touch digitiser.

    A touchscreen is an absolute device that reports multi-touch positions and
    carries INPUT_PROP_DIRECT (the finger is on the display, not a pad).
    """
    if path:
        return InputDevice(path)

    candidates = []
    for node in sorted(glob.glob("/dev/input/event*")):
        try:
            device = InputDevice(node)
        except OSError:
            continue
        try:
            direct = device.has_property(INPUT_PROP_DIRECT)
            multitouch = device.has_abs(ABS_MT_POSITION_X) and device.has_abs(
                ABS_MT_POSITION_Y
            )
            device_name = device.name
        except OSError:
            device.close()
            continue

        if not (direct and multitouch):
            device.close()
            continue
        if name_hint and name_hint.lower() not in device_name.lower():
            device.close()
            continue
        # Pen/stylus digitisers share the touchscreen signature; skip them.
        if not name_hint and any(
            word in device_name.lower() for word in ("pen", "stylus", "eraser")
        ):
            device.close()
            continue
        candidates.append(device)

    if not candidates:
        return None
    for extra in candidates[1:]:
        extra.close()
    return candidates[0]


class UinputDevice:
    """A synthetic input device published through /dev/uinput."""

    def __init__(
        self,
        name,
        keys=(),
        rels=(),
        absaxes=(),
        props=(),
        bustype=BUS_VIRTUAL,
        vendor=0x1209,
        product=0x0001,
        version=1,
    ):
        self.name = name
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)

        enabled_types = {EV_SYN}
        if keys:
            enabled_types.add(EV_KEY)
        if rels:
            enabled_types.add(EV_REL)
        if absaxes:
            enabled_types.add(EV_ABS)
        for etype in sorted(enabled_types):
            fcntl.ioctl(self.fd, UI_SET_EVBIT, etype)
        for code in keys:
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        for code in rels:
            fcntl.ioctl(self.fd, UI_SET_RELBIT, code)
        for code, _ in absaxes:
            fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
        for prop in props:
            fcntl.ioctl(self.fd, UI_SET_PROPBIT, prop)

        absmax = [0] * ABS_CNT
        absmin = [0] * ABS_CNT
        absfuzz = [0] * ABS_CNT
        absflat = [0] * ABS_CNT
        for code, info in absaxes:
            absmin[code] = info.get("min", 0)
            absmax[code] = info.get("max", 0)
            absfuzz[code] = info.get("fuzz", 0)
            absflat[code] = info.get("flat", 0)

        payload = struct.pack(
            UINPUT_USER_DEV_FMT,
            name.encode("utf-8")[: UINPUT_MAX_NAME_SIZE - 1],
            bustype,
            vendor,
            product,
            version,
            0,  # ff_effects_max
            *(absmax + absmin + absfuzz + absflat)
        )
        os.write(self.fd, payload)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def emit(self, events):
        """Write a batch of (type, code, value) tuples followed by SYN_REPORT."""
        if not events:
            return
        blob = b"".join(
            struct.pack(EVENT_FMT, 0, 0, etype, code, value)
            for etype, code, value in events
        )
        blob += struct.pack(EVENT_FMT, 0, 0, EV_SYN, SYN_REPORT, 0)
        os.write(self.fd, blob)

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
