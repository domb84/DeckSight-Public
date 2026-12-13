#!/usr/bin/env python3
"""Offline tests for the KDE HDR experiment (no KDE settings are changed).

  python3 tools/hdr/test_hdr.py
"""
import ctypes
import ctypes.util
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import edr_check  # noqa: E402
import hdr_test as tool  # noqa: E402
import make_profile as profile  # noqa: E402
import make_test_media as media  # noqa: E402


def quiet(*_):
    pass


class FakeKde(tool.Kde):
    """KWin's behaviour as read from its source: no HDR without the override,
    and PQ unless an ICC profile is set when HDR is on."""

    def __init__(self, home, original=None):
        super().__init__(home)
        os.makedirs(os.path.dirname(self.config))
        self.capable, self.external, self.calls, self.slept = False, [], [], 0.0
        self.refuse, self.fail, self.pq_seen, self.forgot = set(), None, False, False
        self.ignores_when_incapable = False
        self.panel = {**tool.DEFAULTS, "uuid": "panel-now", "connectorName": "eDP-1",
                      "automaticBrightness": True, "colorProfileSource": "EDID", **(original or {})}
        self.write()

    def write(self):
        old = {"uuid": "old-panel", "connectorName": "eDP-1", "hdrIccProfilePath": "/wrong"}
        with open(self.config, "w") as f:
            json.dump([{"name": "outputs", "data": [old, self.panel]}, {"name": "setups", "data": []}], f)

    def describe(self):
        hdr = "incapable" if not self.capable else "enabled" if self.panel["highDynamicRange"] else "disabled"
        return ("Output: 2 DP-1 other\n\tHDR: enabled\n"
                f"Output: 1 eDP-1 panel-now\n\tenabled\n\tHDR: {hdr}\n\tWide Color Gamut: x\n")

    def change(self, *settings):
        self.calls.append(settings)
        if self.fail and any(s.startswith(self.fail) for s in settings):
            raise tool.HdrError("kscreen-doctor failed: simulated")
        keys = {name: key for key, (name, _) in tool.SETTINGS.items()}
        for setting in settings:
            name, value = setting.split(".", 1)
            if name in self.refuse:
                continue
            if not self.capable and name in ("hdr", "wcg") and self.ignores_when_incapable:
                continue
            if name == "hdr":
                self.panel["highDynamicRange"] = value == "enable" and self.capable
            elif name == "wcg":
                self.panel["wideColorGamut"] = value == "enable" and self.capable
            elif name == "autoBrightness":
                self.panel["automaticBrightness"] = value == "enable"
            elif name == "colorPowerTradeoff":
                self.panel[keys[name]] = value[0].upper() + value[1:]
            else:
                self.panel[keys[name]] = value
            if self.panel["highDynamicRange"] and (self.panel["hdrColorProfileSource"] != "ICC"
                                                  or self.panel["hdrIccProfilePath"] != self.profile
                                                  or self.panel["colorPowerTradeoff"] != "PreferAccuracy"):
                self.pq_seen = True
        self.write()

    def external_displays(self):
        return self.external

    def forget_variable(self):
        self.forgot = True

    def sleep(self, seconds):
        self.slept += seconds


class Script(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.kde = FakeKde(self.home)
        self.before = dict(self.kde.panel)

    def prepared(self):
        tool.prepare(self.kde, quiet)
        self.kde.capable = True                          # i.e. after a restart

    def assert_restored(self):
        self.assertEqual(self.kde.panel, self.before)
        self.assertFalse(self.kde.pq_seen)

    def test_prepare_changes_no_display_settings_and_keeps_the_first_copy(self):
        tool.prepare(self.kde, quiet)
        self.assertEqual(self.kde.calls, [])
        with open(self.kde.state) as f:
            first = f.read()
        self.kde.panel["colorPowerTradeoff"] = "PreferAccuracy"
        self.kde.write()
        tool.prepare(self.kde, quiet)
        with open(self.kde.state) as f:
            self.assertEqual(f.read(), first)
        self.assertTrue(os.access(self.kde.script, os.X_OK))
        subprocess.run(["sh", "-n", self.kde.script], check=True)

    def test_uses_this_panels_settings_not_an_old_entry_or_another_screen(self):
        self.assertEqual(tool.saved(self.kde)["hdrIccProfilePath"], "")
        self.assertEqual(tool.hdr_state(self.kde), "incapable")

    def test_timeout_reverts_everything(self):
        self.prepared()
        tool.try_hdr(self.kde, lambda seconds: False, quiet)
        self.assert_restored()

    def test_keep_then_stop(self):
        self.prepared()
        tool.try_hdr(self.kde, lambda seconds: True, quiet)
        self.assertTrue(self.kde.panel["highDynamicRange"] and self.kde.panel["wideColorGamut"])
        self.assertFalse(self.kde.panel["automaticBrightness"])
        self.assertFalse(self.kde.pq_seen)
        with self.assertRaises(tool.HdrError):            # a second try must not touch it
            tool.try_hdr(self.kde, lambda seconds: False, quiet)
        self.assertTrue(self.kde.panel["highDynamicRange"])
        tool.stop(self.kde, quiet)
        self.assert_restored()

    def test_profile_settings_come_before_hdr_and_go_after_it(self):
        self.prepared()
        tool.try_hdr(self.kde, lambda seconds: False, quiet)
        order = [tuple(s.split(".")[0] for s in call) for call in self.kde.calls]
        self.assertEqual(order[1:3], [("wcg", "hdr"), ("hdr", "wcg")])
        self.assertIn("hdrColorProfileSource", order[0])
        self.assertIn("hdrColorProfileSource", order[3])

    def test_hdr_stays_off_if_kde_ignores_any_profile_setting(self):
        for name in ("hdrIccProfile", "hdrColorProfileSource", "colorPowerTradeoff"):
            with self.subTest(name):
                home = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, home)
                kde = FakeKde(home)
                tool.prepare(kde, quiet)
                kde.capable, kde.refuse = True, {name}
                with self.assertRaises(tool.HdrError):
                    tool.try_hdr(kde, lambda seconds: self.fail("asked to keep"), quiet)
                self.assertFalse(kde.panel["highDynamicRange"] or kde.pq_seen)
                self.assertNotIn("hdr.enable", [s for call in kde.calls for s in call])

    def test_errors_and_interrupts_revert(self):
        self.prepared()

        def interrupted(seconds):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            tool.try_hdr(self.kde, interrupted, quiet)
        self.assert_restored()
        self.kde.fail = "wcg.enable"
        with self.assertRaises(tool.HdrError):
            tool.try_hdr(self.kde, lambda seconds: True, quiet)
        self.assert_restored()

    def test_refuses_without_changing_anything(self):
        with self.assertRaises(tool.HdrError):            # not prepared
            tool.try_hdr(self.kde, lambda seconds: True, quiet)
        tool.prepare(self.kde, quiet)
        with self.assertRaises(tool.HdrError):            # not restarted
            tool.try_hdr(self.kde, lambda seconds: True, quiet)
        self.kde.capable, self.kde.external = True, ["DP-1"]
        with self.assertRaises(tool.HdrError):            # external display
            tool.start(self.kde)
        self.kde.external = []
        with open(self.kde.profile, "ab") as f:
            f.write(b"x")
        with self.assertRaises(tool.HdrError):            # damaged profile
            tool.start(self.kde)
        self.assertEqual(self.kde.calls, [])

    def test_undo_with_hdr_on_and_when_not_capable(self):
        for capable in (True, False):
            with self.subTest(capable=capable):
                self.prepared()
                if capable:
                    tool.try_hdr(self.kde, lambda seconds: True, quiet)
                self.kde.capable = capable
                tool.undo(self.kde, quiet)
                self.assert_restored()
                self.assertTrue(self.kde.forgot)
                self.assertFalse(os.path.exists(self.kde.script) or os.path.exists(self.kde.state))
                self.assertTrue(os.path.exists(self.kde.backup))

    def test_leftover_hdr_setting_is_cleared_or_reported_after_the_override_is_gone(self):
        self.prepared()
        tool.try_hdr(self.kde, lambda seconds: True, quiet)
        self.kde.capable = False                          # restarted without the override
        self.kde.ignores_when_incapable = True            # and KDE won't clear it
        with self.assertRaisesRegex(tool.HdrError, "still has HDR saved as on"):
            tool.undo(self.kde, quiet)
        self.assertTrue(os.path.exists(self.kde.state))   # still there for another try
        self.kde.ignores_when_incapable = False
        tool.undo(self.kde, quiet)
        self.assertEqual(self.kde.panel, self.before)

    def test_undo_removes_the_override_even_outside_desktop_mode(self):
        self.prepared()
        self.kde.describe = lambda: ""                    # e.g. Game Mode
        with self.assertRaises(tool.HdrError):
            tool.undo(self.kde, quiet)
        self.assertFalse(os.path.exists(self.kde.script))
        self.assertTrue(os.path.exists(self.kde.state))   # kept, so undo can be run again

    def test_never_touches_a_script_that_is_not_ours(self):
        os.makedirs(os.path.dirname(self.kde.script))
        with open(self.kde.script, "w") as f:
            f.write("mine")
        for command in (tool.prepare, tool.undo):
            with self.assertRaises(tool.HdrError):
                command(self.kde, quiet)
        with open(self.kde.script) as f:
            self.assertEqual(f.read(), "mine")


class FakePlayer:
    returncode = None

    def __init__(self, dies=False):
        self.returncode = 1 if dies else None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    kill = terminate

    def wait(self, timeout):
        return self.returncode


class FakeSystem:
    """A screen whose brightness follows KWin's EDR ramp, or doesn't."""

    peak_nits = 400

    def __init__(self, home, edr=True, dies=False, interrupt=False):
        self.kde, self.edr, self.dies, self.interrupt = FakeKde(home), edr, dies, interrupt
        self.player, self.ramp, self.level, self.automatic = None, 1.0, 29, True
        self.history = []
        describe = self.kde.describe
        self.kde.describe = lambda: describe() + (f"\tBrightness control: supported, set to {self.level}% and x\n"
                                                  "\tAllow EDR: always\n")
        self.kde.change = self.change

    def change(self, *settings):
        self.history.append(settings)
        for setting in settings:
            name, value = setting.split(".")
            if name == "brightness":
                self.level = int(value)
            elif name == "autoBrightness":
                self.automatic = value == "enable"

    def maximum(self):
        return 496_000

    def night_light(self):
        return False

    def brightness(self):
        playing = self.player and self.player.poll() is None
        goal = edr_check.expected_peak(self.level / 100, 496_000, self.peak_nits)[1] if self.edr and playing else 1.0
        self.ramp += max(-0.125, min(0.125, goal - self.ramp))
        return round(min((0.04 + self.level / 100) * self.ramp - 0.04, 1) * 496_000)

    def play(self):
        self.player = FakePlayer(self.dies)
        return self.player

    def sleep(self, seconds):
        if self.interrupt and self.player:
            raise KeyboardInterrupt


class EdrCheck(unittest.TestCase):
    def system(self, **options):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        return FakeSystem(home, **options)

    def assert_restored(self, system):
        self.assertEqual((system.level, system.automatic), (29, True))
        self.assertEqual(system.history[0], ("autoBrightness.disable", "brightness.40"))

    def test_detects_edr_starting_and_stopping(self):
        system = self.system()
        started, returned, _ = edr_check.run(system, 40, quiet)
        self.assertTrue(started and returned)
        self.assert_restored(system)

    def test_detects_edr_not_starting(self):
        system = self.system(edr=False)
        started, _, text = edr_check.run(system, 40, quiet)
        self.assertFalse(started)
        self.assertIn("DID NOT START", text)
        self.assert_restored(system)

    def test_a_player_that_fails_is_not_reported_as_no_edr(self):
        system = self.system(dies=True)
        with self.assertRaisesRegex(tool.HdrError, "stopped early"):
            edr_check.run(system, 40, quiet)
        self.assert_restored(system)

    def test_interrupt_restores_and_stops_the_player(self):
        system = self.system(interrupt=True)
        with self.assertRaises(KeyboardInterrupt):
            edr_check.run(system, 40, quiet)
        self.assertIsNotNone(system.player.poll())
        self.assert_restored(system)

    def test_refuses_while_the_hdr_override_is_active(self):
        system = self.system()
        system.kde.capable = True
        with self.assertRaises(tool.HdrError):
            edr_check.run(system, 40, quiet)
        self.assertEqual(system.history, [])

    def test_expected_peak_matches_kwins_formula(self):
        self.assertEqual(edr_check.expected_peak(0.4, 496_000)[0], 496_000)
        self.assertAlmostEqual(edr_check.expected_peak(0.2, 496_000)[0], 0.68 * 496_000, delta=1)
        self.assertEqual(edr_check.expected_peak(1.0, 496_000)[1], 1.0)
        self.assertAlmostEqual(edr_check.expected_peak(0.4, 496_000, 400)[1], 400 / 203)

    def test_each_clip_is_described_correctly(self):
        for name, peak in (edr_check.EXACT, edr_check.FULL):
            self.assertEqual(media.CLIPS[name][1], peak)
            self.assertEqual(edr_check.System((name, peak)).peak_nits, peak)
        # only the exact clip fits in the headroom at 40%, so isn't compressed
        headroom = edr_check.expected_peak(0.4, 496_000, 10_000)[1]
        self.assertLess(edr_check.EXACT[1] / edr_check.REFERENCE, headroom)
        self.assertGreater(edr_check.FULL[1] / edr_check.REFERENCE, headroom)


class Profile(unittest.TestCase):
    def tags(self, data):
        count = struct.unpack(">I", data[128:132])[0]
        return {name: data[o:o + n] for name, o, n in
                (struct.unpack(">4sII", data[132 + 12 * i:144 + 12 * i]) for i in range(count))}

    def test_only_the_tags_kwins_gamma_path_needs(self):
        data = profile.build()
        self.assertEqual(struct.unpack(">I", data[:4])[0], len(data))
        tags = self.tags(data)
        self.assertEqual(set(tags), {b"desc", b"cprt", b"wtpt", b"chad", b"lumi", b"rXYZ", b"gXYZ", b"bXYZ",
                                     b"rTRC", b"gTRC", b"bTRC"})
        self.assertEqual(struct.unpack(">i", tags[b"lumi"][12:16])[0] / 65536, 496)
        total = [sum(struct.unpack(">3i", tags[t][8:20])[k] for t in (b"rXYZ", b"gXYZ", b"bXYZ")) / 65536
                 for k in range(3)]
        for got, want in zip(total, profile.D50):
            self.assertAlmostEqual(got, want, delta=0.0002)

    def test_primaries_and_white_survive_as_kwin_reads_them(self):
        tags = self.tags(profile.build())
        v = [x / 65536 for x in struct.unpack(">9i", tags[b"chad"][8:44])]
        back = profile.inverse([v[0:3], v[3:6], v[6:9]])
        for name, (x, y) in ((b"rXYZ", profile.PRIMARIES[0]), (b"gXYZ", profile.PRIMARIES[1]),
                             (b"bXYZ", profile.PRIMARIES[2]), (None, profile.WHITE)):
            source = profile.D50 if name is None else [c / 65536 for c in struct.unpack(">3i", tags[name][8:20])]
            X = profile.mul(back, source)
            self.assertAlmostEqual(X[0] / sum(X), x, delta=0.0005)
            self.assertAlmostEqual(X[1] / sum(X), y, delta=0.0005)

    def test_lcms_reads_it_the_way_kwin_does(self):
        name = ctypes.util.find_library("lcms2")
        if not name:
            self.skipTest("lcms2 not found")
        lcms = ctypes.CDLL(name)
        lcms.cmsOpenProfileFromMem.restype = ctypes.c_void_p
        lcms.cmsOpenProfileFromMem.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
        lcms.cmsReadTag.restype = ctypes.c_void_p
        lcms.cmsReadTag.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lcms.cmsIsTag.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        for f in ("cmsGetDeviceClass", "cmsGetPCS", "cmsGetColorSpace"):
            getattr(lcms, f).argtypes = [ctypes.c_void_p]
            getattr(lcms, f).restype = ctypes.c_uint32
        lcms.cmsIsToneCurveMonotonic.argtypes = [ctypes.c_void_p]
        lcms.cmsIsToneCurveDescending.argtypes = [ctypes.c_void_p]
        lcms.cmsEvalToneCurveFloat.argtypes = [ctypes.c_void_p, ctypes.c_float]
        lcms.cmsEvalToneCurveFloat.restype = ctypes.c_float
        lcms.cmsCloseProfile.argtypes = [ctypes.c_void_p]
        sig = lambda s: int.from_bytes(s, "big")
        data = profile.build()
        handle = lcms.cmsOpenProfileFromMem(data, len(data))
        self.assertTrue(handle)
        try:
            self.assertEqual(lcms.cmsGetDeviceClass(handle), sig(b"mntr"))
            self.assertEqual(lcms.cmsGetPCS(handle), sig(b"XYZ "))
            self.assertEqual(lcms.cmsGetColorSpace(handle), sig(b"RGB "))
            for tag in (b"MHC2", b"B2A0", b"B2A1", b"B2D1", b"vcgt", b"chrm"):
                self.assertFalse(lcms.cmsIsTag(handle, sig(tag)), tag)
            luminance = ctypes.cast(lcms.cmsReadTag(handle, sig(b"lumi")), ctypes.POINTER(ctypes.c_double))
            self.assertAlmostEqual(luminance[1], 496, places=3)
            self.assertTrue(lcms.cmsReadTag(handle, sig(b"wtpt")))
            for tag in (b"rTRC", b"gTRC", b"bTRC"):
                curve = lcms.cmsReadTag(handle, sig(tag))
                self.assertTrue(curve)
                self.assertTrue(lcms.cmsIsToneCurveMonotonic(curve))
                self.assertFalse(lcms.cmsIsToneCurveDescending(curve))
                for value in (0.1, 0.25, 0.5, 0.75, 1.0):
                    self.assertAlmostEqual(lcms.cmsEvalToneCurveFloat(curve, value), value ** 2.2, delta=0.0005)
        finally:
            lcms.cmsCloseProfile(handle)


class Media(unittest.TestCase):
    def test_known_pq_values(self):
        for nits, expected in ((0, 0.0), (100, 0.5081), (203, 0.5807), (1000, 0.7518), (10000, 1.0)):
            self.assertAlmostEqual(media.pq(nits), expected, delta=0.0002)

    def test_white_and_grey_patches_are_neutral_at_reference_white(self):
        self.assertEqual(media.srgb_patch((255, 255, 255)), media.ycbcr([203] * 3))
        self.assertEqual(media.srgb_patch((128, 128, 128))[1:], (512, 512))

    def test_frames_are_the_right_size(self):
        for make, _ in media.CLIPS.values():
            self.assertEqual(len(make()), media.WIDTH * media.HEIGHT * 3)     # 1.5 samples x 2 bytes

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not available")
    def test_clips_decode_to_the_right_codes_and_are_tagged_as_hdr(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, (make, peak) in media.CLIPS.items():
                path = os.path.join(folder, name)
                media.encode(make(), path, peak)
                # KWin assumes 10,000 nits if this doesn't reach the player
                side = json.loads(subprocess.run(
                    ["ffprobe", "-v", "error", "-show_frames", "-read_intervals", "%+#1", "-of", "json", path],
                    capture_output=True, check=True).stdout)["frames"][0].get("side_data_list", [])
                light = [s for s in side if s["side_data_type"] == "Content light level metadata"]
                master = [s for s in side if s["side_data_type"] == "Mastering display metadata"]
                self.assertEqual([s["max_content"] for s in light], [peak], name)
                self.assertEqual(len(master), 1, name)
                top, bottom = master[0]["max_luminance"].split("/")
                self.assertAlmostEqual(int(top) / int(bottom), peak, delta=0.5)
            path = os.path.join(folder, "levels.mp4")
            info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
                                             capture_output=True, check=True).stdout)["streams"][0]
            self.assertEqual([info.get(k) for k in ("pix_fmt", "color_range", "color_primaries",
                                                    "color_transfer", "color_space")],
                             ["yuv420p10le", "tv", "bt2020", "smpte2084", "bt2020nc"])
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-f", "rawvideo",
                                  "-pix_fmt", "yuv420p10le", "-"], capture_output=True, check=True).stdout
            row = media.HEIGHT // 2 * media.WIDTH * 2
            band = media.WIDTH // len(media.LEVELS)
            for i, nits in enumerate(media.LEVELS):
                offset = row + (i * band + band // 2) * 2
                code = int.from_bytes(raw[offset:offset + 2], "little")
                self.assertAlmostEqual(code, media.ycbcr([nits] * 3)[0], delta=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
