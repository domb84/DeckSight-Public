#!/usr/bin/env python3
"""DeckSight bridge fix: install it, check it, test it, or go back to stock.

  sudo python3 firmware/tools/decksight.py install           flash Fix v3.8 and the 40-85 Hz Game Mode script
  sudo python3 firmware/tools/decksight.py status            which bridge firmware runs, and whether it works
  sudo python3 firmware/tools/decksight.py backup            save the bridge firmware to ~/decksight-bridge
  sudo python3 firmware/tools/decksight.py restore           put the stock bridge firmware back
  sudo python3 firmware/tools/decksight.py write FILE        flash a bridge firmware image you built
  sudo python3 firmware/tools/decksight.py hdr-uninstall     turn off KDE HDR (undoes install's HDR option)

  sudo python3 firmware/tools/decksight.py test dimming      is the panel's dimming off? (instant brightness jumps)
  sudo python3 firmware/tools/decksight.py test wake [N]     N sleeps and wakes (default 20)
  sudo python3 firmware/tools/decksight.py test refresh      refresh-rate switches across 40-85 Hz
  sudo python3 firmware/tools/decksight.py test adaptive     Steam's adaptive brightness (then: test adaptive-report)
  sudo python3 firmware/tools/decksight.py test touch-diag   log the eDP link and EC panel registers across a
                                                              Game Mode switch (for touchscreen debugging)
  sudo python3 firmware/tools/decksight.py test touch-timing cycle blanking timings in Desktop Mode with a
                                                              touch paint trail (for touchscreen debugging)
  sudo python3 firmware/tools/decksight.py test picture      rate panel settings (53h) by eye on grey ramps,
                                                              A good / X bad (for banding at low brightness)
  sudo python3 firmware/tools/decksight.py test brightness-power  Fix v3.6+ or E32: battery power on full white at
                                                              higher panel levels (charger unplugged)
  sudo python3 firmware/tools/decksight.py test brightness-steps  Fix v3.6+ or E32: step through the brightness by eye
                                                              on a test pattern, bottom to panel maximum
  sudo python3 firmware/tools/decksight.py test brightness-search  Fix v3.6+: find the exact top level with a light meter
  sudo python3 firmware/tools/decksight.py test brightness-floor   every panel level at the bottom, by eye (Fix v3.6+/E35)
  sudo python3 firmware/tools/decksight.py test abm-stats  does the display engine measure each frame's brightness?
                                                              (reads only; --enable switches its statistics on)
  sudo python3 firmware/tools/decksight.py test auto-limit  dropped prototype (E38): dims by picture content
                                                              (--watch only measures, any firmware)
  sudo python3 firmware/tools/decksight.py test auto-limit-speed  how fast auto-limit reacts, at 85 Hz (FLICKERS)
  sudo python3 firmware/tools/decksight.py test auto-limit-check  E38/E39/Fix v3.7+: where do rolling bars start? --max finds the highest safe top
  sudo python3 firmware/tools/decksight.py test bounce           E38/E39/Fix v3.7+: a 26% white box bouncing at full level: how long does it hold?
  sudo python3 firmware/tools/decksight.py test elvss            E38/E39/Fix v3.7+: same light for less load with a smaller ELVSS?
                                                              (--power: on battery)
       python3 firmware/tools/decksight.py test hdr-video    moving HDR10 video vs its SDR twin in KDE (no sudo)
       python3 firmware/tools/decksight.py menu              controller menu of the no-root tests (Game Mode)
       python3 firmware/tools/decksight.py menu --add-to-steam  add that menu to Steam, with an icon (no sudo)
       python3 firmware/tools/decksight.py light-meter PHOTO...  real nits per level from the menu's
                                                              Measure brightness photos (no sudo)
  sudo python3 firmware/tools/decksight.py panel-read ...    read the panel's registers (request / results / allowed)
  sudo python3 firmware/tools/decksight.py panel-write ...   Fix v3.6+: panel register writes in every wake (incl. oscillator trim)
  sudo python3 firmware/tools/decksight.py touch-chip ...    the touch chip's registers (read / noise-mode / report-rate)
  sudo python3 firmware/tools/decksight.py panel-test ...    Fix v3.6+: the built-in DSC and panel-scaler tests (idle until chosen)

Run the tests in Desktop Mode. Writing commands ask you to type FLASH first.
If the internal screen stays dark after a failed write, use SSH or an external
display: restore --recovery. Last resort: bios-restore-request, then reboot.
"""

import argparse
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decksight_lib import bridge  # noqa: E402

TESTS = ("dimming", "wake", "refresh", "adaptive", "adaptive-report", "touch-diag", "touch-timing",
         "picture", "brightness-power", "brightness-steps", "brightness-search", "brightness-floor", "hdr-video",
         "abm-stats", "auto-limit", "auto-limit-speed",
         "auto-limit-check", "bounce", "elvss")


def cmd_status(args):
    from decksight_lib import brightness
    bridge.require_root()
    mailbox = aux = None
    try:
        mailbox = bridge.Mailbox()
        bridge.preflight(mailbox)
        aux = brightness.Aux(brightness.find_aux())
        ok = brightness.status(aux, mailbox)
    except (brightness.BrightnessError, bridge.FlashError, OSError) as error:
        sys.exit(f"error: {error}")
    finally:
        if aux:
            aux.close()
        if mailbox:
            mailbox.close()
    print("\nAUX and the bridge agree." if ok else "\nAUX and the bridge DISAGREE. Stop here and share this output.")
    return 0 if ok else 1


def cmd_backup(args):
    args = argparse.Namespace(probe=False, start=bridge.OCM_BASE, length=bridge.OCM_SIZE, verify=False,
                              narrow=False, reference=bridge.stock_backup(), recovery=args.recovery)
    return bridge.cmd_dump(args)


def cmd_test(args):
    """Turn `test NAME [ARGS]` into the test suite's own options."""
    from decksight_lib import refresh
    name, rest = args.name, args.rest
    if name == "hdr-video":
        from decksight_lib import hdr_video
        return hdr_video.desktop_main(rest)
    if name == "brightness-steps":
        from decksight_lib import brightness_steps
        return brightness_steps.main(rest)
    if name == "abm-stats":
        from decksight_lib import abm_stats
        return abm_stats.main(rest)
    if name == "auto-limit":
        from decksight_lib import auto_limit
        return auto_limit.main(rest)
    if name == "elvss":
        from decksight_lib import elvss_test
        return elvss_test.main(rest)
    if name == "bounce":
        from decksight_lib import bounce_test
        return bounce_test.main(rest)
    if name == "auto-limit-check":
        from decksight_lib import auto_limit_check
        return auto_limit_check.main(rest)
    if name == "auto-limit-speed":
        from decksight_lib import auto_limit_speed
        return auto_limit_speed.main(rest)
    if name == "brightness-floor":
        from decksight_lib import brightness_floor
        return brightness_floor.main(rest)
    if name == "brightness-search":
        from decksight_lib import brightness_search
        return brightness_search.main(rest)
    if name == "brightness-power":
        from decksight_lib import brightness_power
        return brightness_power.main(rest)
    if name == "picture":
        from decksight_lib import picture_test
        return picture_test.main(rest)
    if name == "wake":
        count = rest.pop(0) if rest and rest[0].isdigit() else "20"
        rest = ["--wake-test", count, *rest]
    elif name == "dimming":
        rest = ["--dimming-test", *rest]
    elif name == "adaptive":
        rest = ["--adaptive-test", *rest]
    elif name == "adaptive-report":
        rest = ["--adaptive-report", *rest]
    elif name == "touch-diag":
        rest = ["--touch-diag-test", *rest]
    elif name == "touch-timing":
        rest = ["--touch-timing-test", *rest]
    elif name != "refresh":
        rest = [name, *rest]                 # plain options (the background logger uses these)
    return refresh.main(rest)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    install = sub.add_parser("install", help="flash Fix v3.8, remove the old services, install the Game Mode script")
    install.add_argument("--build", action="store_true",
                         help="build the image here from your stock backup instead of using firmware/ "
                              "(the SHA-256 must match either way)")
    install.set_defaults(func=bridge.cmd_install_v3)

    sub.add_parser("status", help="read-only: firmware name, brightness, link and wake checks").set_defaults(
        func=cmd_status)

    backup = sub.add_parser("backup", help="read-only: save the bridge firmware to ~/decksight-bridge")
    backup.set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="write the stock bridge firmware back")
    restore.add_argument("--image", help="stock image to write (default: your newest stock backup)")
    restore.set_defaults(func=bridge.cmd_restore)

    write = sub.add_parser("write", help="flash a bridge firmware image")
    write.add_argument("image")
    write.set_defaults(func=bridge.cmd_write, simulate_from=None)

    request = sub.add_parser("bios-restore-request",
                             help="last resort: ask the BIOS to re-flash the stock bridge firmware at the next boot")
    request.set_defaults(func=bridge.cmd_bios_restore_request)

    hdr_uninstall = sub.add_parser("hdr-uninstall",
                                   help="turn off KDE's HDR mode (undoes install's HDR option); doesn't touch the bridge")
    hdr_uninstall.set_defaults(func=bridge.cmd_hdr_uninstall)

    for command in (install, backup, restore, write):
        command.add_argument("--recovery", action="store_true",
                             help="the bridge firmware is broken (screen dark): force the EC idle first")
    for command in (install, restore, write):
        command.add_argument("--no-backup", action="store_true",
                             help="don't save the current firmware first (it is still read, to compare)")
        command.add_argument("--simulate", action="store_true", help="run on a simulated bridge; changes nothing")

    test = sub.add_parser("test", help="release tests (Desktop Mode): " + ", ".join(TESTS),
                          description="Options after the test name go to the test suite; "
                                      "see: decksight.py test refresh --help")
    test.add_argument("name", metavar="TEST", help=" | ".join(TESTS))
    test.add_argument("rest", nargs=argparse.REMAINDER)
    test.set_defaults(func=cmd_test)

    panel = sub.add_parser("panel-read", help="read the panel's registers: request, results, allowed",
                           add_help=False)
    panel.add_argument("rest", nargs=argparse.REMAINDER)
    panel.set_defaults(func=lambda a: __import__("decksight_lib.panel_read").panel_read.main(a.rest))

    writes = sub.add_parser("panel-write", help="Fix v3.6+: panel register writes in every wake "
                                                "(presets / status / select / list)", add_help=False)
    writes.add_argument("rest", nargs=argparse.REMAINDER)
    writes.set_defaults(func=lambda a: __import__("decksight_lib.panel_write").panel_write.main(a.rest))

    ptest = sub.add_parser("panel-test", help="Fix v3.6+: the built-in DSC and panel-scaler tests (status / mode / "
                                              "dsc / scaler)", add_help=False)
    ptest.add_argument("rest", nargs=argparse.REMAINDER)
    ptest.set_defaults(func=lambda a: __import__("decksight_lib.panel_test").panel_test.main(a.rest))

    chip = sub.add_parser("touch-chip", help="the touchscreen chip's registers (read / noise-mode)", add_help=False)
    chip.add_argument("rest", nargs=argparse.REMAINDER)
    chip.set_defaults(func=lambda a: __import__("decksight_lib.touch_chip").touch_chip.main(a.rest))

    menu = sub.add_parser("menu", help="controller menu of the no-root tests, for Game Mode "
                                       "(--add-to-steam adds it to Steam; no sudo)", add_help=False)
    menu.add_argument("rest", nargs=argparse.REMAINDER)
    menu.set_defaults(func=lambda a: __import__("decksight_lib.menu").menu.main(a.rest))
    meter = sub.add_parser("light-meter", help="real nits per brightness level from the menu's Measure "
                                               "brightness photos (RAW; no sudo)", add_help=False)
    meter.add_argument("rest", nargs=argparse.REMAINDER)
    meter.set_defaults(func=lambda a: __import__("decksight_lib.light_meter").light_meter.main(a.rest))

    # pass-through commands get their options untouched (argparse's REMAINDER drops a leading --option)
    argv = sys.argv[1:] if argv is None else list(argv)
    passthrough = {"panel-read": "panel_read", "panel-write": "panel_write", "panel-test": "panel_test",
                   "touch-chip": "touch_chip", "menu": "menu", "light-meter": "light_meter"}
    if argv and argv[0] in passthrough:
        module = passthrough[argv[0]]
        return getattr(__import__("decksight_lib." + module), module).main(argv[1:])
    args = parser.parse_args(argv)
    if args.command in ("install", "backup", "restore", "write", "bios-restore-request"):
        bridge.install_signal_handlers()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
