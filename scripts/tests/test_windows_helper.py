"""Desktop-free unit tests for the Windows Python helper.

Run with the runtime venv (the helper imports pywin32 / pyautogui / mss at
module load):

    project/.runtime/venv/Scripts/python.exe scripts/tests/test_windows_helper.py

Nothing here moves the cursor or injects input: `move_pointer` is stubbed and
`win32api.mouse_event` is captured, so the suite is safe to run while the user
is working and needs no desktop lock.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "project" / "runtime" / "windows_helper.py"


def load_helper():
    spec = importlib.util.spec_from_file_location("windows_helper_under_test", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wh = load_helper()

MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000


class TestRegistryPathExpansion(unittest.TestCase):
    """A grant is matched against the live process image path, which is always
    fully expanded — an unexpanded registry value can never equal it."""

    def test_expands_systemroot(self):
        out = wh.expand_registry_path(
            r"%systemroot%\system32\WindowsPowerShell\v1.0\powershell.exe"
        )
        self.assertFalse(out.lower().startswith("%"), out)
        self.assertTrue(out.lower().endswith(r"\powershell.exe"), out)
        self.assertIn("windowspowershell", out.lower())

    def test_unknown_variable_left_intact(self):
        raw = r"%not_a_real_var_xyz%\app.exe"
        self.assertEqual(wh.expand_registry_path(raw), raw)

    def test_extract_from_quoted_display_icon(self):
        got = wh.extract_exe_from_command(r'"%systemroot%\system32\cmd.exe,0"')
        self.assertTrue(got.lower().endswith(r"\cmd.exe"), got)

    def test_extract_strips_icon_index_unquoted(self):
        got = wh.extract_exe_from_command(r"C:\app\icon.exe,-123")
        self.assertEqual(got, r"C:\app\icon.exe")

    def test_extract_strips_positive_icon_index(self):
        got = wh.extract_exe_from_command(r"C:\app\icon.exe,0")
        self.assertEqual(got, r"C:\app\icon.exe")

    def test_quoted_path_with_negative_index(self):
        # The usual real-world shape: "C:\app\app.exe",-101
        got = wh.extract_exe_from_command(r'"C:\app\app.exe",-101')
        self.assertEqual(got, r"C:\app\app.exe")

    def test_comma_inside_a_real_path_is_not_stripped(self):
        # Guard against over-stripping: a comma followed by non-digits is part of
        # the path, not an icon index.
        raw = r"C:\Program Files\My App, Inc\app.exe"
        self.assertEqual(wh.extract_exe_from_command(raw), raw)

    def test_trailing_arguments_are_dropped(self):
        got = wh.extract_exe_from_command(r"C:\app\app.exe /silent --foo")
        self.assertEqual(got, r"C:\app\app.exe")

    def test_spaced_path_with_arguments(self):
        got = wh.extract_exe_from_command(r"C:\Program Files\App\app.exe -run")
        self.assertEqual(got, r"C:\Program Files\App\app.exe")


class TestScrollDelta(unittest.TestCase):
    """The regression that made `scroll` a silent no-op on self-drawn toolkits.

    pyautogui's win32 `_scroll` forwards its "clicks" argument into
    mouse_event's dwData unscaled, so 3 notches arrived as a wheel delta of 3 —
    1/40 of a notch, which apps floor to zero lines. The helper must scale by
    WHEEL_DELTA itself, and the sign must follow the executor's screen-coordinate
    dy (positive dy = scroll down = negative wheel delta).
    """

    def setUp(self):
        self.calls = []
        self._real = wh.win32api.mouse_event
        self._move = wh.move_pointer
        wh.win32api.mouse_event = lambda flags, dx, dy, data, extra: self.calls.append(
            (flags, dx, dy, data)
        )
        wh.move_pointer = lambda *a, **k: None  # never touch the real cursor

    def tearDown(self):
        wh.win32api.mouse_event = self._real
        wh.move_pointer = self._move

    def test_down_scales_by_wheel_delta_and_is_negative(self):
        wh.scroll(10, 10, 0, 3)
        self.assertEqual(self.calls, [(MOUSEEVENTF_WHEEL, 0, 0, -360)])

    def test_up_is_positive(self):
        wh.scroll(10, 10, 0, -3)
        self.assertEqual(self.calls, [(MOUSEEVENTF_WHEEL, 0, 0, 360)])

    def test_one_notch_is_exactly_120(self):
        wh.scroll(10, 10, 0, 1)
        self.assertEqual(self.calls[0][3], -wh.WHEEL_DELTA)
        self.assertEqual(abs(self.calls[0][3]), 120)

    def test_horizontal_scales_and_is_positive_right(self):
        wh.scroll(10, 10, 2, 0)
        self.assertEqual(self.calls, [(MOUSEEVENTF_HWHEEL, 0, 0, 240)])

    def test_zero_axes_inject_nothing(self):
        wh.scroll(10, 10, 0, 0)
        self.assertEqual(self.calls, [])

    def test_both_axes_emit_two_events(self):
        wh.scroll(10, 10, 1, 1)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual({c[0] for c in self.calls}, {MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL})


class TestForegroundGuard(unittest.TestCase):
    """A focus-steal refusal is the normal outcome for a background process.
    Escaping it as a raw pywin32 tuple made every input action look like a
    broken tool."""

    def test_invalid_handle_returns_false_without_raising(self):
        for bogus in (0, 1, 999_999):
            with self.subTest(hwnd=bogus):
                self.assertIs(wh._force_foreground(bogus), False)


class TestFocusTriState(unittest.TestCase):
    def test_unknown_app_is_absent(self):
        got = wh.focus_existing_window(r"c:\definitely\not\here\nope.exe")
        self.assertEqual(got, "absent")

    def test_returns_only_documented_tokens(self):
        # Notepad++ / explorer are the realistic "a window exists" case on a
        # developer machine; whichever way it resolves it must be a token, not a
        # bool — the old bool is what let `present` fall through to launching.
        got = wh.focus_existing_window(r"c:\windows\explorer.exe")
        self.assertIn(got, {"focused", "present", "absent"})
        self.assertNotIn(got, (True, False))

    def test_console_host_detection_does_not_raise(self):
        # Returns None or an hwnd; must never throw when no terminal is open.
        self.assertTrue(wh._console_host_window() is None or isinstance(wh._console_host_window(), int))

    def test_process_running_false_for_nonexistent(self):
        self.assertFalse(wh._process_running(r"c:\nope\nope\x.exe"))


class TestWheelConstant(unittest.TestCase):
    def test_wheel_delta_is_120(self):
        self.assertEqual(wh.WHEEL_DELTA, 120)


class TestCoordinateGrid(unittest.TestCase):
    """The grid must be drawn on the RESIZED image without changing its size:
    ScreenshotResult.width/height is what scaleCoord divides by."""

    def test_grid_keeps_dimensions_and_leaves_non_grid_pixels_alone(self):
        from PIL import Image

        image = Image.new("RGB", (600, 400), (30, 60, 90))
        out = wh.draw_coordinate_grid(image)
        self.assertEqual(out.size, image.size)
        self.assertEqual(out.getpixel((150, 150)), image.getpixel((150, 150)))
        self.assertNotEqual(out.getpixel((100, 200)), image.getpixel((100, 200)))
        # Outlined labels cover only glyph strokes, so scan past the x=0/y=0
        # grid lines instead of asserting on one fixed pixel.
        self.assertTrue(
            any(
                out.getpixel((x, y)) != image.getpixel((x, y))
                for x in range(2, 30)
                for y in range(2, 16)
            ),
            "top-edge coordinate label must be drawn",
        )

    def test_tiny_captures_are_left_untouched(self):
        from PIL import Image

        image = Image.new("RGB", (120, 80), (1, 2, 3))
        self.assertIs(wh.draw_coordinate_grid(image), image)

    def test_capture_monitor_honours_the_flag(self):
        from unittest import mock

        class Shot:
            size = (300, 200)
            rgb = bytes((30, 60, 90)) * (300 * 200)

        class FakeMSS:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def grab(self, monitor):
                return Shot()

        calls = []
        original = wh.draw_coordinate_grid

        def spy(image):
            calls.append(image.size)
            return image

        wh.draw_coordinate_grid = spy
        try:
            with mock.patch.object(wh.mss, "MSS", return_value=FakeMSS()):
                monitor = {"left": 0, "top": 0, "width": 300, "height": 200}
                off = wh.capture_monitor(monitor, None, False)
                on = wh.capture_monitor(monitor, None, True)
        finally:
            wh.draw_coordinate_grid = original

        self.assertEqual(calls, [(300, 200)])
        for shot in (off, on):
            self.assertEqual(shot["width"], 300)
            self.assertEqual(shot["height"], 200)

    def test_capture_display_forwards_the_flag(self):
        from unittest import mock

        display = {
            "originX": 0,
            "originY": 0,
            "width": 300,
            "height": 200,
            "displayId": 1,
            "id": 1,
            "isPrimary": True,
        }
        seen = []

        def fake_capture(monitor, resize, coord_grid=False):
            seen.append(coord_grid)
            return {"base64": "", "width": 300, "height": 200}

        with mock.patch.object(wh, "choose_display", return_value=display), mock.patch.object(
            wh, "capture_monitor", side_effect=fake_capture
        ):
            wh.capture_display(1, None, True)
        self.assertEqual(seen, [True])


class TestBackgroundMode(unittest.TestCase):
    """Pure logic of the background-window mode (PostMessage input +
    per-window capture). No window is touched, no message is posted: the
    message builders and the frame detector are deterministic functions."""

    def test_key_lparam_carries_scancode(self):
        # bits 0-15 = repeat(1), 16-23 = scan code.
        lp = wh._key_lparam(0x41, False)  # 'A'
        self.assertEqual(lp & 0xFFFF, 1)
        scancode = (lp >> 16) & 0xFF
        self.assertTrue(0 < scancode < 0x80, f"scancode bits: {lp:#x}")
        # Down: previous-state (bit 30) and transition (bit 31) clear.
        self.assertEqual(lp & (1 << 30), 0)
        self.assertEqual(lp & (1 << 31), 0)

    def test_key_lparam_keyup_bits(self):
        lp = wh._key_lparam(0x41, True)
        self.assertNotEqual(lp & (1 << 30), 0, "key-up must set previous-state")
        self.assertNotEqual(lp & (1 << 31), 0, "key-up must set transition")

    def test_key_lparam_extended_flag_for_arrows(self):
        # MapVirtualKeyW answers the numpad scan code for arrows; without the
        # extended bit an app that distinguishes arrows from numpad keys sees
        # the wrong one.
        lp = wh._key_lparam(0x26, False)  # VK_UP
        self.assertNotEqual(lp & (wh.KF_EXTENDED << 16), 0)
        plain = wh._key_lparam(0x41, False)  # 'A' is not extended
        self.assertEqual(plain & (wh.KF_EXTENDED << 16), 0)

    def test_mouse_mk_flags(self):
        self.assertEqual(wh._mouse_mk_flags([]), 0)
        self.assertEqual(wh._mouse_mk_flags(["ctrl"]), wh.MK_CONTROL)
        self.assertEqual(wh._mouse_mk_flags(["ctrl", "shift"]), wh.MK_CONTROL | wh.MK_SHIFT)
        self.assertEqual(wh._mouse_mk_flags(["alt"]), 0, "alt carries no MK flag")

    def test_vk_map_covers_every_key_map_value(self):
        # window_key/window_type accept the SAME key names as the foreground
        # `key` tool. A KEY_MAP entry missing from VK_MAP would turn a chord
        # that works in foreground mode into a hard error in background mode.
        missing = sorted(set(wh.KEY_MAP.values()) - set(wh.VK_MAP))
        self.assertEqual(missing, [])

    def test_window_buttons_cover_three_buttons(self):
        for button in ("left", "right", "middle"):
            down, up, dbl, mk = wh._WINDOW_BUTTONS[button]
            self.assertNotEqual(down, up)
            self.assertNotEqual(dbl, down)
            self.assertTrue(mk)

    def test_near_uniform_dark_rejects_white_and_noisy(self):
        from PIL import Image
        white = Image.new("RGB", (64, 64), (255, 255, 255))
        self.assertFalse(wh._near_uniform_dark(white), "an empty white client (notepad) is legit")
        black = Image.new("RGB", (64, 64), (0, 0, 0))
        self.assertTrue(wh._near_uniform_dark(black))
        noisy = Image.new("RGB", (64, 64), (0, 0, 0))
        noisy.putpixel((10, 10), (255, 255, 255))
        self.assertFalse(wh._near_uniform_dark(noisy), "content exists → not a dead frame")

    def test_resolve_target_window_rejects_unknown_app(self):
        with self.assertRaises(RuntimeError) as ctx:
            wh.resolve_target_window(r"c:\definitely\not\running\nope.exe")
        self.assertIn("no visible window", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
