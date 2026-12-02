"""Win32 结构体 / 坐标换算的纯结构测试（不需要真实点击）。"""

from __future__ import annotations

import ctypes
import sys
import unittest

if sys.platform != "win32":  # pragma: no cover
    raise unittest.SkipTest("仅 Windows")

from autolaunch import win32


class Win32StructTest(unittest.TestCase):
    def test_input_struct_sizes(self):
        pointer_size = ctypes.sizeof(ctypes.c_void_p)
        if pointer_size == 8:
            self.assertEqual(ctypes.sizeof(win32.MOUSEINPUT), 32)
            self.assertEqual(ctypes.sizeof(win32.INPUT), 40)
        else:  # pragma: no cover - 32 位 Python
            self.assertEqual(ctypes.sizeof(win32.INPUT), 28)
        self.assertEqual(ctypes.sizeof(win32.RECT), 16)
        self.assertEqual(ctypes.sizeof(win32.PROCESSENTRY32W), 568)

    def test_absolute_coords_endpoints(self):
        vx, vy, vw, vh = win32.virtual_screen_rect()
        self.assertEqual(win32._absolute_coords(vx, vy), (0, 0))
        self.assertEqual(win32._absolute_coords(vx + vw - 1, vy + vh - 1), (65535, 65535))
        middle = win32._absolute_coords(vx + vw // 2, vy + vh // 2)
        self.assertTrue(0 < middle[0] < 65535)
        self.assertTrue(0 < middle[1] < 65535)

    def test_vk_table(self):
        self.assertEqual(win32.VK["esc"], 0x1B)
        self.assertEqual(win32.VK["enter"], 0x0D)
        self.assertEqual(win32.VK["f9"], 0x78)
        self.assertEqual(win32.VK["a"], 0x41)
        self.assertEqual(win32.VK["0"], 0x30)

    def test_extended_key_flag(self):
        up = win32._key_input(win32.VK["up"])
        self.assertTrue(up.ki.dwFlags & win32.KEYEVENTF_EXTENDEDKEY)
        letter = win32._key_input(win32.VK["a"])
        self.assertFalse(letter.ki.dwFlags & win32.KEYEVENTF_EXTENDEDKEY)


if __name__ == "__main__":
    unittest.main()
