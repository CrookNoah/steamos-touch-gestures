"""Self-diagnosis: walk every link in the chain and report the broken one.

The daemon depends on a chain of things that can each fail silently:
kernel module -> device permissions -> device discovery -> uinput creation ->
the service actually being started by systemd. ``--doctor`` checks them in
order and prints the first thing that is actually wrong, with the fix.
"""

import errno
import glob
import os
import subprocess
import sys

from .constants import (
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    BTN_LEFT,
    INPUT_PROP_DIRECT,
)

PASS = "\033[1;32m  ok  \033[0m"
FAIL = "\033[1;31m FAIL \033[0m"
WARN = "\033[1;33m warn \033[0m"
INFO = "\033[1;34m info \033[0m"

APP = "steamos-touch-gestures"


class Report:
    def __init__(self):
        self.problems = []
        self.first_fix = None

    def line(self, status, text, detail=None):
        print("[%s] %s" % (status, text))
        if detail:
            for part in str(detail).rstrip().split("\n"):
                print("         %s" % part)

    def ok(self, text, detail=None):
        self.line(PASS, text, detail)

    def info(self, text, detail=None):
        self.line(INFO, text, detail)

    def warn(self, text, detail=None):
        self.line(WARN, text, detail)

    def fail(self, text, fix=None, detail=None):
        self.line(FAIL, text, detail)
        self.problems.append(text)
        if fix and self.first_fix is None:
            self.first_fix = fix
        if fix:
            for part in fix.rstrip().split("\n"):
                print("         \033[1m%s\033[0m" % part)


def _run(*args):
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=10, check=False
        )
        return result.returncode, (result.stdout or "").strip(), (result.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _systemctl(*args):
    return _run("systemctl", "--user", *args)


def _fd_holders(path):
    """Which processes have this device node open? [(pid, comm, cmdline)].

    EVIOCGRAB returning EBUSY only says *someone* holds the device
    exclusively. Naming them turns a dead end into an answer -- and most often
    the answer is 'this daemon, working correctly'.
    """
    holders = []
    try:
        target = os.path.realpath(path)
    except OSError:
        target = path
    me = str(os.getpid())
    try:
        entries = os.listdir("/proc")
    except OSError:
        return holders
    for entry in entries:
        if not entry.isdigit() or entry == me:
            continue
        fd_dir = "/proc/%s/fd" % entry
        try:
            names = os.listdir(fd_dir)
        except OSError:
            continue  # not ours, or gone
        for name in names:
            try:
                link = os.readlink(os.path.join(fd_dir, name))
            except OSError:
                continue
            if link in (target, path):
                comm, cmdline = "?", ""
                try:
                    with open("/proc/%s/comm" % entry) as handle:
                        comm = handle.read().strip()
                except OSError:
                    pass
                try:
                    with open("/proc/%s/cmdline" % entry) as handle:
                        cmdline = handle.read().replace("\0", " ").strip()
                except OSError:
                    pass
                holders.append((entry, comm, cmdline))
                break
    return holders


def run_doctor(args):
    from .linuxinput import InputDevice, UinputDevice, find_touchscreen
    from .main import CONFIG_PATH, LOCK_PATH, detect_screen, in_gaming_mode, load_config

    report = Report()
    print("=" * 68)
    print(" %s -- diagnostics" % APP)
    print("=" * 68)

    # ---------------------------------------------------------- 1. environment
    print("\n--- session ---")
    report.info("python %s" % sys.version.split()[0])
    session_type = os.environ.get("XDG_SESSION_TYPE", "<unset>")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "<unset>")
    report.info("XDG_SESSION_TYPE=%s  XDG_CURRENT_DESKTOP=%s" % (session_type, desktop))
    if in_gaming_mode():
        report.fail(
            "a gamescope (Gaming Mode) session is detected",
            "Switch to Desktop Mode. This daemon deliberately does not run in\n"
            "Gaming Mode, where Steam Input owns the touchscreen.",
        )
    else:
        report.ok("not a gamescope session")

    # ------------------------------------------------------------- 2. uinput
    print("\n--- /dev/uinput ---")
    _, modules, _ = _run("sh", "-c", "cat /proc/modules 2>/dev/null | grep -c '^uinput'")
    if os.path.exists("/dev/uinput"):
        report.ok("/dev/uinput exists")
    else:
        report.fail(
            "/dev/uinput is missing",
            "sudo modprobe uinput\n"
            "(the installer adds /etc/modules-load.d so this survives reboots)",
        )

    if os.access("/dev/uinput", os.W_OK):
        report.ok("/dev/uinput is writable by this user")
    else:
        report.fail(
            "/dev/uinput is not writable by this user",
            "Reboot. The installer's udev rule and 'input' group membership do\n"
            "not apply to an already-running login session.",
            detail=_run("sh", "-c", "ls -l /dev/uinput")[1],
        )

    groups = _run("id", "-nG")[1]
    if "input" in groups.split():
        report.ok("user is in the 'input' group")
    else:
        report.warn("user is NOT in the 'input' group (a reboot may still be pending)",
                    detail="groups: %s" % groups)

    # --------------------------------------------------- 3. can we create one?
    created = None
    try:
        created = UinputDevice("%s selftest" % APP, keys=(BTN_LEFT,))
        report.ok("successfully created a test uinput device")
    except OSError as exc:
        report.fail(
            "cannot create a uinput device: %s" % exc,
            "Usually the same reboot-pending issue as above.",
        )
    finally:
        if created is not None:
            created.close()

    # ------------------------------------------------------- 4. input devices
    print("\n--- touchscreen ---")
    nodes = sorted(glob.glob("/dev/input/event*"))
    if not nodes:
        report.fail("no /dev/input/event* nodes at all", "Is this really a Linux session?")
    unreadable = []
    rows = []
    for node in nodes:
        try:
            device = InputDevice(node)
        except OSError as exc:
            unreadable.append("%s (%s)" % (node, exc.strerror))
            continue
        try:
            direct = device.has_property(INPUT_PROP_DIRECT)
            multitouch = device.has_abs(ABS_MT_POSITION_X) and device.has_abs(
                ABS_MT_POSITION_Y
            )
            rows.append((node, device.name, direct, multitouch))
        except OSError:
            unreadable.append(node)
        finally:
            device.close()

    if unreadable:
        report.fail(
            "%d input device(s) could not be opened" % len(unreadable),
            "Reboot so 'input' group membership takes effect.",
            detail="\n".join(unreadable[:8]),
        )

    print("         %-18s %-38s %-7s %s" % ("NODE", "NAME", "DIRECT", "MULTITOUCH"))
    for node, name, direct, multitouch in rows:
        print("         %-18s %-38s %-7s %s"
              % (node, name[:38], "yes" if direct else "-", "yes" if multitouch else "-"))

    config = load_config(args.config if hasattr(args, "config") else CONFIG_PATH)
    source = find_touchscreen(getattr(args, "device_name", None), getattr(args, "device", None))
    if source is None:
        candidates = [r for r in rows if r[3]]
        if candidates:
            report.fail(
                "no touchscreen matched, but multi-touch devices exist",
                "One of these is probably it. Force it with:\n"
                "    %s --device %s --doctor\n"
                "then make it permanent (see README, 'Wrong device picked')."
                % (APP, candidates[0][0]),
            )
        else:
            report.fail(
                "no touchscreen found",
                "No device reports multi-touch positions. If the panel is listed\n"
                "above but shows MULTITOUCH '-', this tool cannot drive it.",
            )
    else:
        report.ok("touchscreen: %s (%s)" % (source.name, source.path))
        try:
            x = source.absinfo(ABS_MT_POSITION_X)
            y = source.absinfo(ABS_MT_POSITION_Y)
            report.info("digitiser range: x %d..%d  y %d..%d"
                        % (x["min"], x["max"], y["min"], y["max"]))
        except OSError as exc:
            report.fail("cannot read the digitiser's axis ranges: %s" % exc)
        try:
            source.grab()
            source.ungrab()
            report.ok("can take an exclusive grab on the touchscreen")
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                holders = _fd_holders(source.path)
                detail = "\n".join(
                    "pid %s  %s  %s" % holder for holder in holders
                ) or "(could not identify the holder)"
                ours = any(
                    (APP in holder[2]) or ("stg.main" in holder[2]) for holder in holders
                )
                if ours:
                    report.ok(
                        "the touchscreen is grabbed by this daemon -- expected while "
                        "it is running", detail=detail,
                    )
                    report.info(
                        "so the daemon IS live. To watch it decide, stop it first:\n"
                        "    systemctl --user stop %s\n"
                        "    %s --debug" % (APP, APP)
                    )
                else:
                    report.fail(
                        "another program holds an exclusive grab on the touchscreen",
                        "Close whatever is listed below, then re-run --doctor.",
                        detail=detail,
                    )
            else:
                report.fail("cannot grab the touchscreen: %s" % exc)
        source.close()

    # -------------------------------------------------------------- 5. display
    print("\n--- display ---")
    detected = detect_screen()
    if detected:
        report.ok("detected screen size %dx%d" % detected)
    else:
        report.warn("could not auto-detect screen size; using %dx%d"
                    % (config.screen_width, config.screen_height),
                    detail="Set screen_width / screen_height in %s" % CONFIG_PATH)
    report.info("config in use: %dx%d rotation=%d invert_x=%s invert_y=%s"
                % (config.screen_width, config.screen_height, config.rotation,
                   config.invert_x, config.invert_y))

    # ----------------------------------------------------------------- 6. zoom
    print("\n--- zoom ---")
    report.info("zoom_mode = %s" % config.zoom_mode)
    if config.zoom_mode == "desktop":
        kwinrc = os.path.expanduser("~/.config/kwinrc")
        disabled = False
        if os.path.exists(kwinrc):
            try:
                with open(kwinrc) as handle:
                    for line in handle:
                        if line.strip().replace(" ", "").lower() == "zoomenabled=false":
                            disabled = True
                            break
            except OSError:
                pass
        if disabled:
            report.fail(
                "KWin's Zoom effect is switched off, so pinch-to-zoom cannot work",
                "System Settings -> Display and Monitor -> Desktop Effects,\n"
                "tick 'Zoom' under Accessibility. Or from a terminal:\n"
                "    kwriteconfig6 --file kwinrc --group Plugins --key zoomEnabled true\n"
                "    qdbus org.kde.KWin /KWin reconfigure",
            )
        else:
            report.ok("KWin's Zoom effect is not disabled; pinch sends Meta +/-")
        report.info("if pinch still does not magnify, check the shortcuts at\n"
                    "System Settings -> Shortcuts -> KWin -> Zoom In / Zoom Out;\n"
                    "this daemon sends Meta+= and Meta+-")

    # -------------------------------------------------------------- 7. service
    print("\n--- service ---")
    code, enabled, _ = _systemctl("is-enabled", "%s.service" % APP)
    if code == 0:
        report.ok("service is enabled (%s)" % enabled)
    else:
        report.fail("service is not enabled (%s)" % (enabled or "not installed"),
                    "systemctl --user enable --now %s" % APP)

    code, active, _ = _systemctl("is-active", "%s.service" % APP)
    if code == 0:
        report.ok("service is running")
    else:
        report.fail(
            "service is NOT running (state: %s)" % (active or "unknown"),
            "systemctl --user start %s" % APP,
        )

    # The most common silent failure: bound to a target that never activates.
    unit_path = os.path.join(
        os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
        "systemd", "user", "%s.service" % APP,
    )
    bind_target = None
    if os.path.exists(unit_path):
        with open(unit_path) as handle:
            for line in handle:
                if line.startswith("WantedBy="):
                    bind_target = line.split("=", 1)[1].strip()
    if bind_target:
        code, target_state, _ = _systemctl("is-active", bind_target)
        if code == 0:
            report.ok("bound to %s, which is active" % bind_target)
        else:
            report.fail(
                "bound to %s, but that target is %s -- so the service is never started"
                % (bind_target, target_state or "inactive"),
                "This is the usual cause of 'installed but nothing happens'.\n"
                "Re-bind it to a target this session actually activates:\n"
                "    %s --fix-service" % APP,
            )

    if os.path.exists(LOCK_PATH):
        report.info("lock file present: %s" % LOCK_PATH)

    code, logs, _ = _run(
        "journalctl", "--user", "-u", "%s.service" % APP, "-n", "20", "--no-pager"
    )
    if logs:
        print("\n--- recent logs ---")
        for line in logs.split("\n")[-20:]:
            print("         %s" % line)

    # --------------------------------------------------------------- verdict
    print("\n" + "=" * 68)
    if not report.problems:
        print(" Everything checks out.")
        print(" If gestures still do nothing, watch them live with:")
        print("     systemctl --user stop %s" % APP)
        print("     %s --debug" % APP)
        print(" then touch the screen. That prints every finger and decision.")
    else:
        print(" %d problem(s) found:" % len(report.problems))
        for problem in report.problems:
            print("   - %s" % problem)
        # Permission problems are all one problem wearing several hats, and a
        # reboot fixes every one of them. Say so instead of sending the user
        # chasing each line separately.
        reboot_markers = ("not writable", "could not be opened", "cannot create a uinput")
        if any(marker in problem for problem in report.problems
               for marker in reboot_markers):
            print("")
            print(" Most of these are the same thing: the udev rule and 'input'")
            print(" group membership from the installer do not apply to a login")
            print(" session that was already running.")
            print("")
            print("   >>> Reboot, then run this again. <<<")
    print("=" * 68)
    return 0 if not report.problems else 1
