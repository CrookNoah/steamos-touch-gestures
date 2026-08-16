"""Linux input subsystem constants and ioctl encodings.

Values mirror <linux/input.h>, <linux/input-event-codes.h> and <linux/uinput.h>.
Kept in one place so the rest of the daemon reads like prose.
"""

import struct

# ---------------------------------------------------------------- event types
EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03

SYN_REPORT = 0

# --------------------------------------------------------------- button codes
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_TOUCH = 0x14A

KEY_LEFTCTRL = 29
KEY_LEFTMETA = 125
KEY_MINUS = 12
KEY_EQUAL = 13

# ------------------------------------------------------------ relative axes
REL_X = 0x00
REL_Y = 0x01
REL_HWHEEL = 0x06
REL_WHEEL = 0x08

# ------------------------------------------------------------ absolute axes
ABS_X = 0x00
ABS_Y = 0x01
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TRACKING_ID = 0x39

ABS_MAX = 0x3F
ABS_CNT = ABS_MAX + 1

INPUT_PROP_DIRECT = 0x01
INPUT_PROP_MAX = 0x1F
INPUT_PROP_CNT = INPUT_PROP_MAX + 1

KEY_MAX = 0x2FF
KEY_CNT = KEY_MAX + 1

BUS_VIRTUAL = 0x06

# ------------------------------------------------------------ struct layouts
# struct input_event { struct timeval time; __u16 type; __u16 code; __s32 value; }
# On 64-bit Linux timeval is two longs, so the whole thing is 24 bytes.
EVENT_FMT = "@llHHi"
EVENT_SIZE = struct.calcsize(EVENT_FMT)

# struct input_absinfo { __s32 value, minimum, maximum, fuzz, flat, resolution; }
ABSINFO_FMT = "@iiiiii"
ABSINFO_SIZE = struct.calcsize(ABSINFO_FMT)

# struct uinput_user_dev { char name[80]; struct input_id id; __u32 ff_effects_max;
#                          __s32 absmax[64], absmin[64], absfuzz[64], absflat[64]; }
UINPUT_MAX_NAME_SIZE = 80
UINPUT_USER_DEV_FMT = "<%dsHHHHi%di" % (UINPUT_MAX_NAME_SIZE, 4 * ABS_CNT)
UINPUT_USER_DEV_SIZE = struct.calcsize(UINPUT_USER_DEV_FMT)


# ------------------------------------------------------------ ioctl encoding
_IOC_NONE = 0
_IOC_WRITE = 1
_IOC_READ = 2

_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14


def _IOC(direction, letter, nr, size):
    return (
        (direction << (_IOC_NRBITS + _IOC_TYPEBITS + _IOC_SIZEBITS))
        | (size << (_IOC_NRBITS + _IOC_TYPEBITS))
        | (ord(letter) << _IOC_NRBITS)
        | nr
    )


# evdev ioctls ('E')
EVIOCGID = _IOC(_IOC_READ, "E", 0x02, 8)
EVIOCGNAME = lambda length: _IOC(_IOC_READ, "E", 0x06, length)  # noqa: E731
EVIOCGPROP = lambda length: _IOC(_IOC_READ, "E", 0x09, length)  # noqa: E731
EVIOCGBIT = lambda ev, length: _IOC(_IOC_READ, "E", 0x20 + ev, length)  # noqa: E731
EVIOCGABS = lambda ax: _IOC(_IOC_READ, "E", 0x40 + ax, ABSINFO_SIZE)  # noqa: E731
EVIOCGRAB = _IOC(_IOC_WRITE, "E", 0x90, 4)

# uinput ioctls ('U')
UI_DEV_CREATE = _IOC(_IOC_NONE, "U", 1, 0)
UI_DEV_DESTROY = _IOC(_IOC_NONE, "U", 2, 0)
UI_SET_EVBIT = _IOC(_IOC_WRITE, "U", 100, 4)
UI_SET_KEYBIT = _IOC(_IOC_WRITE, "U", 101, 4)
UI_SET_RELBIT = _IOC(_IOC_WRITE, "U", 102, 4)
UI_SET_ABSBIT = _IOC(_IOC_WRITE, "U", 103, 4)
UI_SET_PROPBIT = _IOC(_IOC_WRITE, "U", 110, 4)

# The virtual absolute pointer reports into this normalised range.
ABS_POINTER_RANGE = 32767
