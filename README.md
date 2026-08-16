# SteamOS Touch Gestures

Turns the touchscreen on a SteamOS handheld into a **trackpad**, the way Chrome
Remote Desktop's trackpad mode works. Your finger moves a pointer instead of
pressing whatever is underneath it, and you click where the pointer is — which
is what makes a desktop usable on a small screen, since you can land on a
16-pixel window control that a fingertip could never hit accurately.

Pointer, click, click-and-drag, scroll, pinch-to-zoom and right click, all
without touching the immutable system image.

Deliberately does **not** run in Gaming Mode / Big Picture, where gamescope and
Steam Input already own the touchscreen.

## Can't type? Read this first

The Steam on-screen keyboard **is touch input**, so a trackpad swallows it:
tapping a key moves the pointer instead of pressing the key. Two ways out, both
without a keyboard:

- **Hold three fingers on the screen for one second.** Normal touch comes back
  immediately and the keyboard works. Three fingers again to return to trackpad
  mode.
- **Tap the "Touch Gestures: On/Off" icon on your desktop.** This one persists
  across reboots. It is also in the launcher menu — the button at the
  bottom-left of the taskbar — under Settings.

The same applies to anything else that wants real touch. The panic switch is
the intended tool, not a workaround.

## Install

**A reboot is part of the install, not an optional extra.** Gestures cannot
work before it. Follow all four steps.

### 1. Download and run the installer

In Desktop Mode, open Konsole. `git` may not be present on SteamOS, so the
short path uses `curl` and `tar`, which are:

```sh
curl -L https://github.com/CrookNoah/steamos-touch-gestures/archive/refs/heads/main.tar.gz | tar xz
cd steamos-touch-gestures-main
./install.sh
```

Or, with git:

```sh
git clone https://github.com/CrookNoah/steamos-touch-gestures
cd steamos-touch-gestures
./install.sh
```

If sudo rejects your password, the `deck` user may not have one yet. Run
`passwd` once to set it, then re-run the installer.

### 2. Reboot

```sh
sudo reboot
```

This is required on a first install and is not something you can skip. The
installer adds a udev rule for `/dev/uinput` and puts your user in the `input`
group; **neither applies to a login session that was already running**. Until
you reboot, the daemon cannot read the touchscreen, and nothing at all will
happen.

### 3. Verify

Back in Desktop Mode, open Konsole and run:

```sh
steamos-touch-gestures --doctor
```

You want `Everything checks out.` at the bottom. If the command is not found,
open a *new* Konsole window (the installer added `~/.local/bin` to your PATH
and that only applies to terminals opened afterwards), or use the full path:

```sh
~/.local/bin/steamos-touch-gestures --doctor
```

Two results are easy to misread, so to be explicit:

- **`the touchscreen is grabbed by this daemon`** — this is **success**. It
  means the daemon is running and has the panel, exactly as intended.
- **`N input devices could not be opened`** — you have not rebooted, or the
  reboot did not apply. Go back to step 2.

### 4. Try the gestures

Open a text editor or Firefox, then:

- **Drag one finger** — the mouse pointer should move with it.
- **Tap once** — it should click wherever the pointer is.
- **Drag two fingers** — the page should scroll.
- **Pinch two fingers apart** — the whole screen should magnify.
- **Tap with two fingers** — a right-click menu should appear.

If any of these do nothing, go to
[Installed, but nothing happens](#installed-but-nothing-happens) below.

## Update

Re-running the installer over an existing install is safe and keeps your
config:

```sh
cd ~ && rm -rf steamos-touch-gestures-main
curl -L https://github.com/CrookNoah/steamos-touch-gestures/archive/refs/heads/main.tar.gz | tar xz
cd steamos-touch-gestures-main && ./install.sh
```

No reboot needed for an update — only the first install needs one.

## Uninstall

```sh
./uninstall.sh
```

Run it from the folder you installed from. Takes effect immediately — no
reboot. The touchscreen is back to stock the moment it returns.

Keep that folder around, since `uninstall.sh` lives in it. If you deleted it,
re-download with the update command above and run `./uninstall.sh` from there.

## Gestures

| Gesture | Result |
| --- | --- |
| One finger, drag | **Move the pointer** |
| One finger, tap | **Left click** at the pointer |
| Tap, then put the finger back down and drag | **Click and drag** — select text, move windows, drag sliders |
| Two fingers, drag | **Scroll** |
| Two fingers, pinch | **Zoom the whole desktop** (KWin magnifier) |
| Two fingers, tap | **Right click** at the pointer |
| **Three fingers held 1s** | **Panic switch** — hand the touchscreen back to the OS |

**The screen is a trackpad, not a touchscreen.** While the daemon is running,
touches never reach the compositor — tapping a button does not press the button
under your finger, it clicks wherever the pointer is. That is the whole point:
direct touch cannot hit small desktop targets, and a pointer can.

The cost is that anything expecting real touch stops working, and the Steam
on-screen keyboard is the one that will bite you: it is touch input, so you
cannot type on it through a trackpad. Hold three fingers for a second to get
normal touch back, or tap the "Touch Gestures: On/Off" icon on your desktop to
switch off for good.

**Click-and-drag is a tap followed by a press.** Tap once, then put the finger
straight back down and move it: the button stays held until you lift. Without
this you could point and click but never select text, drag a window by its
titlebar, or move a slider.

## Configuration

`~/.config/steamos-touch-gestures.conf`. Apply changes with:

```sh
systemctl --user restart steamos-touch-gestures
```

| Option | Default | Meaning |
| --- | --- | --- |
| `screen_width`, `screen_height` | auto | Display size; auto-detected from DRM |
| `rotation` | `0` | `0`/`90`/`180`/`270` if the digitiser is rotated vs the panel |
| `invert_x`, `invert_y` | `false` | Mirror an axis |
| `cursor_speed` | `1.6` | Finger travel → pointer travel. **The main knob to tune.** |
| `move_slop` | `10` | Pixels of travel before a touch counts as a move |
| `tap_ms` / `tap_slop` | `250` / `16` | What still counts as a tap |
| `double_tap_ms` | `320` | Window to start a drag after a tap |
| `scroll_step_px` | `34` | Two-finger travel per scroll notch |
| `natural_scroll` | `true` | Content follows your fingers |
| `zoom_step_px` | `55` | Finger separation per zoom step; lower zooms faster |
| `zoom_mode` | `desktop` | `desktop` = magnify everything via KWin; `app` = Ctrl+wheel |
| `mode_lock_px` / `mode_lock_ms` | `18` / `60` | Evidence needed to commit to scroll vs zoom |
| `enable_pointer` | `true` | One-finger drag |
| `enable_click` | `true` | One-finger tap |
| `enable_right_click` | `true` | Two-finger tap |
| `enable_scroll` | `true` | Two-finger drag |
| `enable_zoom` | `true` | Two-finger pinch |
| `bypass_fingers` / `bypass_hold_ms` | `3` / `1000` | Panic switch |

If the pointer feels too slow or too fast, `cursor_speed` is the setting to
change; everything else can stay at its default.

## Installed, but nothing happens

Run the diagnostic. It walks the whole chain — kernel module, device
permissions, touchscreen detection, uinput creation, and whether systemd
actually started the service — and tells you which link is broken and how to
fix it:

```sh
~/.local/bin/steamos-touch-gestures --doctor
```

The full path is used here because SteamOS does not put `~/.local/bin` on
`PATH`. The installer appends it to `~/.bashrc`, but that only applies to
terminals opened afterwards — so in the terminal you installed from, the bare
command name gives `command not found` even though the install worked fine.
Every command below works with the full path too.

Causes, most common first:

**1. You haven't rebooted.** By far the most likely. See step 2 of the install.
The doctor reports this as input devices that could not be opened, and says so
in its summary.

**2. The service is enabled but was never started**, because it got bound to a
systemd target this session doesn't activate. The doctor detects this
specifically — it reports the bind target as inactive. One command fixes it:

```sh
steamos-touch-gestures --fix-service
```

**3. Something else holds the touchscreen.** The doctor names the process. Note
that `the touchscreen is grabbed by this daemon` is *not* a problem — that is
the daemon running correctly.

If the doctor says everything is fine but gestures still do nothing, watch the
daemon work in real time:

```sh
systemctl --user stop steamos-touch-gestures
steamos-touch-gestures --debug
```

Then touch the screen. It prints every finger the kernel reports, every state
the gesture machine moves through, and every event it injects. If touching
produces no output at all, the daemon isn't seeing the panel — check which
device `--doctor` picked. If you see fingers and state changes but the desktop
doesn't react, the injection is being ignored rather than the gestures being
misread, which is a different problem entirely.

## If something goes wrong

**The touchscreen is misbehaving.** Hold four fingers on the screen for 1.5
seconds — that releases the digitiser entirely and gives you stock behaviour
back. Four fingers again re-enables gestures. If the daemon is wedged badly
enough to ignore that, `systemctl --user stop steamos-touch-gestures` from a
terminal or SSH does the same thing; so does killing the process, since the
kernel drops the exclusive grab when the process dies. There is no state in
which a crash leaves your touchscreen dead.

**The cursor moves along the wrong axis, or mirrored.** The digitiser is rotated
relative to the panel. Find your numbers with:

```sh
steamos-touch-gestures --calibrate
```

Touch the top-left corner: it should read near `(0, 0)`. Touch the bottom-right:
it should read near your screen size. If the axes are swapped, set `rotation`;
if one is mirrored, set `invert_x` or `invert_y`.

**Zoom does nothing.** In the default `desktop` mode, pinching sends `Meta+=`
and `Meta+-`, which drive KWin's Zoom effect. That effect has to be enabled:
System Settings → Display and Monitor → Desktop Effects → tick **Zoom** under
Accessibility. `--doctor` checks this for you. If it is enabled and pinch still
does nothing, confirm the shortcuts at System Settings → Shortcuts → KWin →
Zoom In / Zoom Out.

In `zoom_mode = app`, zoom is delivered as Ctrl + mouse wheel,
which is what browsers, editors, terminals and file managers use. Apps without a
Ctrl+wheel zoom won't respond, and the bare desktop ignores it entirely. The
default `zoom_mode = desktop` avoids this by magnifying the whole screen
through KWin instead.

**Nothing happens at all.**

```sh
systemctl --user status steamos-touch-gestures
journalctl --user -u steamos-touch-gestures -n 50 --no-pager
steamos-touch-gestures --list      # is the touchscreen detected?
```

**Wrong device picked** (e.g. you have a stylus digitiser too):

```sh
steamos-touch-gestures --list
# then set the device explicitly in the service:
systemctl --user edit steamos-touch-gestures
#   [Service]
#   ExecStart=
#   ExecStart=%h/.local/bin/steamos-touch-gestures --device /dev/input/eventN
```

## How it works

`libinput` deliberately does not synthesise pinch or multi-finger tap gestures
for touchscreens — it forwards raw touch points and lets each application decide.
So these gestures cannot come from a config toggle; something has to interpret
the touch stream. This daemon does that in userspace:

1. Opens the digitiser's `/dev/input/eventN` and takes an exclusive `EVIOCGRAB`,
   so the compositor no longer sees raw touches.
2. Runs the multi-touch slot stream through a gesture state machine.
3. Emits the results through one `/dev/uinput` device:
   - a single **relative pointer**, carrying motion, buttons, wheel and the
     zoom key chords.

Because injection happens at the kernel level, this works under Wayland —
unlike `touchegg` and other X11-era tools that rely on XTest.

### Why it survives SteamOS updates

The daemon is pure Python standard library: no compiled extension, so nothing
needs a toolchain that SteamOS's read-only `/usr` doesn't have, and
`steamos-readonly disable` is never required. Code, config and the systemd user
unit live under `$HOME`. The only files outside it are a udev rule and a
`modules-load.d` entry in `/etc`, which SteamOS preserves across updates.

## Development

The gesture state machine is pure logic with no syscalls, so the whole gesture
vocabulary is testable without a touchscreen:

```sh
python3 test_engine.py
```

- `stg/engine.py` — gesture recognition. No I/O; drives an output sink.
- `stg/outputs.py` — the three uinput devices.
- `stg/linuxinput.py` — evdev/uinput ioctls via `fcntl`, no dependencies.
- `stg/constants.py` — kernel ABI constants and struct layouts.
- `stg/main.py` — config, device discovery, event loop.
