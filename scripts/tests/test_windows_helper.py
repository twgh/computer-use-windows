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


def mbcs_units(text: str) -> list[int]:
    """Mirror window_type()'s ANSI path: one MBCS byte per WM_CHAR.

    The helper encodes with errors="replace", so the expectation must too:
    GitHub's en-US runner has an ANSI code page that cannot represent CJK,
    where a bare "中".encode("mbcs") raises UnicodeEncodeError. The byte-per-
    message shape (and therefore the UTF-16-on-ANSI regression) stays covered
    on any code page.
    """
    return [byte for ch in text for byte in ch.encode("mbcs", errors="replace")]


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

    def test_window_title_filter_is_optional_case_insensitive_substring(self):
        self.assertTrue(wh._window_title_matches("CU BG WinForms", None))
        self.assertTrue(wh._window_title_matches("CU BG WinForms", ""))
        self.assertTrue(wh._window_title_matches("CU BG WinForms", "winforms"))
        self.assertTrue(wh._window_title_matches("CU BG WinForms", "  BG  "))
        self.assertFalse(wh._window_title_matches("CU BG WinForms", "wpf"))

    def test_window_key_rejects_empty_sequence(self):
        # "++" / "" used to reach `parts[-1]` and surface as an opaque
        # IndexError; it must be a clear ValueError instead.
        orig = (wh.resolve_target_window, wh._ensure_input_can_reach_window, wh._keyboard_target_window)
        wh.resolve_target_window = lambda bundle_id, *_: {"hwnd": 0x1}
        wh._ensure_input_can_reach_window = lambda hwnd: None
        wh._keyboard_target_window = lambda root: 0x1
        try:
            with self.assertRaises(ValueError) as ctx:
                wh.window_key("app", "++", 1)
        finally:
            (wh.resolve_target_window, wh._ensure_input_can_reach_window, wh._keyboard_target_window) = orig
        self.assertIn("empty", str(ctx.exception).lower())

    def test_click_hover_does_not_carry_unpressed_modifiers(self):
        # The hover WM_MOUSEMOVE is posted BEFORE the modifier keys go down, so
        # it must carry wParam 0. It used to carry the modifiers' MK_* flags.
        posted = []
        orig = (
            wh.resolve_target_window,
            wh._ensure_input_can_reach_window,
            wh._deepest_client_window,
            wh._point_for_child,
            wh._post_message,
        )
        wh.resolve_target_window = lambda bundle_id, *_: {"hwnd": 0x1}
        wh._ensure_input_can_reach_window = lambda hwnd: None
        wh._deepest_client_window = lambda root, x, y: 0x1
        wh._point_for_child = lambda root, child, x, y: ((y & 0xFFFF) << 16) | (x & 0xFFFF)
        wh._post_message = lambda hwnd, msg, wparam, lparam: posted.append((msg, wparam))
        try:
            wh.window_click("app", 5, 6, "left", 1, ["ctrl"])
        finally:
            (
                wh.resolve_target_window,
                wh._ensure_input_can_reach_window,
                wh._deepest_client_window,
                wh._point_for_child,
                wh._post_message,
            ) = orig
        self.assertEqual(posted[0], (wh.win32con.WM_MOUSEMOVE, 0))
        self.assertTrue(
            any(msg == wh.win32con.WM_LBUTTONDOWN and wparam & wh.MK_CONTROL for msg, wparam in posted),
            "the click itself must carry the modifier state",
        )




class TestVirtualizedCapture(unittest.TestCase):
    """A DPI-virtualized window renders its PrintWindow at LOGICAL size into the
    top-left of the physical bitmap. The screenshot frame is physical, so the
    content must be stretched — otherwise the model reads logical pixels and
    _msg_scale scales them a second time (a WinForms click vanished)."""

    def setUp(self):
        self._orig = wh._msg_scale

    def tearDown(self):
        wh._msg_scale = self._orig

    def _virtualized_frame(self):
        from PIL import Image
        image = Image.new("RGB", (930, 570), (0, 0, 0))
        image.paste(Image.new("RGB", (620, 380), (200, 200, 200)), (0, 0))
        return image

    def test_stretches_logical_content_to_physical(self):
        wh._msg_scale = lambda hwnd: 96.0 / 144.0
        out = wh._stretch_virtualized_capture(self._virtualized_frame(), 0x1, 930, 570)
        self.assertEqual(out.size, (930, 570))
        self.assertFalse(
            wh._is_black_region(out.crop((700, 0, 930, 570))),
            "the right margin must be filled with content after stretching",
        )

    def test_leaves_physical_capture_untouched(self):
        from PIL import Image
        image = Image.new("RGB", (930, 570), (200, 200, 200))
        wh._msg_scale = lambda hwnd: 96.0 / 144.0
        self.assertIs(wh._stretch_virtualized_capture(image, 0x1, 930, 570), image)

    def test_per_monitor_window_is_untouched(self):
        image = self._virtualized_frame()
        wh._msg_scale = lambda hwnd: 1.0
        self.assertIs(wh._stretch_virtualized_capture(image, 0x1, 930, 570), image)


class TestMsgScale(unittest.TestCase):
    """Regression: posted message coordinates went out in PHYSICAL pixels while
    DPI-virtualized targets (xcgui demo on a 150% display) interpret them in
    their own logical space — every click landed 1.5x off down-right. A
    per-monitor target hides the bug (factor 1.0), which is why it survived."""

    def _stub(self, ctx, dpi, monitor_scale):
        wh.user32.GetWindowDpiAwarenessContext = lambda hwnd: ctx
        wh.user32.AreDpiAwarenessContextsEqual = lambda a, b: ctx in (-3, -4)
        wh.user32.GetDpiForWindow = lambda hwnd: dpi
        wh._window_monitor_scale = lambda hwnd: monitor_scale

    def setUp(self):
        self._orig = (
            wh.user32.GetWindowDpiAwarenessContext,
            wh.user32.AreDpiAwarenessContextsEqual,
            wh.user32.GetDpiForWindow,
            wh._window_monitor_scale,
        )

    def tearDown(self):
        (
            wh.user32.GetWindowDpiAwarenessContext,
            wh.user32.AreDpiAwarenessContextsEqual,
            wh.user32.GetDpiForWindow,
            wh._window_monitor_scale,
        ) = self._orig

    def test_pm_v2_window_uses_physical(self):
        self._stub(-4, 144, 1.5)
        self.assertEqual(wh._msg_scale(0x123456), 1.0)

    def test_pm_v1_window_uses_physical(self):
        self._stub(-3, 144, 1.5)
        self.assertEqual(wh._msg_scale(0x123456), 1.0)

    def test_unaware_window_uses_monitor_scale(self):
        self._stub(-1, 144, 1.5)
        self.assertAlmostEqual(wh._msg_scale(0x123456), 2.0 / 3.0)

    def test_unaware_window_with_system_dpi_96_still_rescales(self):
        # Real WinForms case: the window answers GetDpiForWindow() with the
        # SYSTEM dpi (96) even though its monitor runs at 150%. The old
        # 96/GetDpiForWindow ratio was therefore 1.0 and every click missed.
        self._stub(-1, 96, 1.5)
        self.assertAlmostEqual(wh._msg_scale(0x123456), 2.0 / 3.0)

    def test_system_aware_on_a_100_percent_monitor_is_identity(self):
        self._stub(-2, 96, 1.0)
        self.assertEqual(wh._msg_scale(0x123456), 1.0)


class TestPointForChildDpi(unittest.TestCase):
    """The lParam of a click into a DPI-virtualized child must be the point in
    the child's LOGICAL client space, not physical. Demo numbers: physical
    (253,101) -> logical (169,67) on a 150% display."""

    def setUp(self):
        self._orig = (
            wh._client_point_to_screen,
            wh._screen_point_to_client,
            wh._msg_scale,
        )

    def tearDown(self):
        (
            wh._client_point_to_screen,
            wh._screen_point_to_client,
            wh._msg_scale,
        ) = self._orig

    def test_unaware_child_gets_logical_lparam(self):
        wh._client_point_to_screen = lambda hwnd, cx, cy: (cx + 381, cy + 120)
        wh._screen_point_to_client = lambda hwnd, sx, sy: (sx - 381, sy - 120)
        wh._msg_scale = lambda hwnd: 96.0 / 144.0
        lp = wh._point_for_child(0x1, 0x1, 253, 101)
        self.assertEqual((lp & 0xFFFF, (lp >> 16) & 0xFFFF), (169, 67))

    def test_pm_window_keeps_physical_lparam(self):
        wh._client_point_to_screen = lambda hwnd, cx, cy: (cx + 381, cy + 120)
        wh._screen_point_to_client = lambda hwnd, sx, sy: (sx - 381, sy - 120)
        wh._msg_scale = lambda hwnd: 1.0
        lp = wh._point_for_child(0x1, 0x1, 253, 101)
        self.assertEqual((lp & 0xFFFF, (lp >> 16) & 0xFFFF), (253, 101))

    def test_deepest_client_window_hit_tests_in_physical_space(self):
        # ChildWindowFromPointEx compares child rects in the CALLER's DPI
        # space (this process is per-monitor v2), so the point must stay
        # physical. Scaling it by _msg_scale walked a virtualized WinForms
        # hit-test to the wrong child and the posted click never arrived.
        seen = []
        orig_child = wh.user32.ChildWindowFromPointEx
        wh._client_point_to_screen = lambda hwnd, cx, cy: (cx + 381, cy + 120)
        wh._screen_point_to_client = lambda hwnd, sx, sy: (sx - 381, sy - 120)
        wh._msg_scale = lambda hwnd: 96.0 / 144.0
        wh.user32.ChildWindowFromPointEx = lambda hwnd, pt, flags: (
            seen.append((pt.x, pt.y)),
            0x1,
        )[1]
        try:
            child = wh._deepest_client_window(0x1, 120, 210)
        finally:
            wh.user32.ChildWindowFromPointEx = orig_child
        self.assertEqual(child, 0x1)
        self.assertEqual(seen[0], (120, 210))


class TestWindowScrollLparam(unittest.TestCase):
    """Regression: WM_MOUSEWHEEL lParam is SCREEN coordinates (GetMessagePos
    space); the helper used to post the CLIENT coordinate of the control."""

    def setUp(self):
        self.posted = []
        self._orig = (
            wh.resolve_target_window,
            wh._ensure_input_can_reach_window,
            wh._deepest_client_window,
            wh._client_point_to_screen,
            wh._msg_scale,
            wh._post_message,
        )

    def tearDown(self):
        (
            wh.resolve_target_window,
            wh._ensure_input_can_reach_window,
            wh._deepest_client_window,
            wh._client_point_to_screen,
            wh._msg_scale,
            wh._post_message,
        ) = self._orig

    def test_wheel_lparam_is_screen_coords(self):
        wh.resolve_target_window = lambda bundle_id, *_: {"hwnd": 0x1}
        wh._ensure_input_can_reach_window = lambda hwnd: None
        wh._deepest_client_window = lambda root, x, y: 0x1
        wh._client_point_to_screen = lambda hwnd, cx, cy: (cx + 381, cy + 120)
        wh._msg_scale = lambda hwnd: 1.0
        wh._post_message = lambda hwnd, msg, wparam, lparam: self.posted.append((msg, wparam, lparam))
        wh.window_scroll("app", 100, 200, 0, -3)  # dy=-3 -> wheel down
        self.assertTrue(self.posted)
        msg, wparam, lparam = self.posted[0]
        self.assertEqual(msg, wh.win32con.WM_MOUSEWHEEL)
        self.assertEqual(lparam & 0xFFFF, 481)        # screen x = 100 + 381
        self.assertEqual((lparam >> 16) & 0xFFFF, 320)  # screen y = 200 + 120
        self.assertEqual(((wparam >> 16) & 0xFFFF), (3 * wh.WHEEL_DELTA))


class TestWindowTypeEncoding(unittest.TestCase):
    """Regression: UTF-16 code units posted to an ANSI (RegisterClassA) window
    arrive as garbage DBCS — the xcgui demo turned a CJK string into '-噢K错'.
    ANSI windows must get MBCS bytes, Unicode windows keep UTF-16 units."""

    def setUp(self):
        self.posted = []
        self._orig = (
            wh.resolve_target_window,
            wh._ensure_input_can_reach_window,
            wh._keyboard_target_window,
            wh._post_message,
            wh.user32.IsWindowUnicode,
        )

    def tearDown(self):
        (
            wh.resolve_target_window,
            wh._ensure_input_can_reach_window,
            wh._keyboard_target_window,
            wh._post_message,
            wh.user32.IsWindowUnicode,
        ) = self._orig

    def _stub(self, unicode_window):
        wh.resolve_target_window = lambda bundle_id, *_: {"hwnd": 0x1}
        wh._ensure_input_can_reach_window = lambda hwnd: None
        wh._keyboard_target_window = lambda root: 0x1
        wh._post_message = lambda hwnd, msg, wparam, lparam: self.posted.append((msg, wparam, lparam))
        wh.user32.IsWindowUnicode = lambda hwnd: 1 if unicode_window else 0

    def _chars(self):
        return [w for (m, w, l) in self.posted if m == wh.win32con.WM_CHAR]

    def test_ansi_window_receives_mbcs_bytes(self):
        self._stub(False)
        wh.window_type("app", "中")
        self.assertEqual(self._chars(), mbcs_units("中"))

    def test_unicode_window_receives_utf16_units(self):
        self._stub(True)
        wh.window_type("app", "中")
        self.assertEqual(self._chars(), [0x4E2D])

    def test_ascii_is_identical_on_both_window_kinds(self):
        self._stub(False)
        wh.window_type("app", "ab")
        ansi = self._chars()
        self.posted.clear()
        self._stub(True)
        wh.window_type("app", "ab")
        self.assertEqual(ansi, self._chars())
        self.assertEqual(ansi, [0x61, 0x62])

    def test_encoding_override_forces_mbcs_on_unicode_window(self):
        # A wrapper that registers a Unicode class around an ANSI core (xcgui)
        # reports IsWindowUnicode() == True but only consumes MBCS bytes — the
        # "auto" probe lies there, so the override must win over the probe.
        self._stub(True)
        wh.window_type("app", "中", "mbcs")
        self.assertEqual(self._chars(), mbcs_units("中"))

    def test_encoding_override_forces_utf16_on_ansi_window(self):
        self._stub(False)
        wh.window_type("app", "中", "utf16")
        self.assertEqual(self._chars(), [0x4E2D])

    def test_cjk_ascii_mix_on_ansi_window(self):
        # The demo editor case that exposed the bug: a CJK+ASCII mix must post
        # the MBCS byte stream for the CJK part plus plain ASCII for "OK".
        self._stub(False)
        wh.window_type("app", "中文OK")
        expected = mbcs_units("中文") + [0x4F, 0x4B]
        self.assertEqual(self._chars(), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
