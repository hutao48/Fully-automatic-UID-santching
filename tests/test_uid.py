"""UID 提取 / Windows OCR 测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from autolaunch import ocr


class ExtractUidTest(unittest.TestCase):
    def test_common_formats(self):
        self.assertEqual(ocr.extract_uid("UID: 123456789"), "123456789")
        self.assertEqual(ocr.extract_uid("U ID: 123456789"), "123456789")
        self.assertEqual(ocr.extract_uid("UID：987654321"), "987654321")
        self.assertEqual(ocr.extract_uid("uid 100000001"), "100000001")
        self.assertEqual(ocr.extract_uid("用户ID: 100000001"), "100000001")

    def test_whitespace_and_fullwidth(self):
        self.assertEqual(ocr.extract_uid("ＵＩＤ：１２３４５６７８９"), "123456789")
        self.assertEqual(ocr.extract_uid("UID\n : \n123 456 789"), "123456789")

    def test_not_found(self):
        self.assertIsNone(ocr.extract_uid(""))
        self.assertIsNone(ocr.extract_uid("no number at all"))
        self.assertIsNone(ocr.extract_uid("UID 123"))          # 位数太短
        self.assertIsNone(ocr.extract_uid("1 2 3 4 5"))        # 太短

    def test_unique_number_fallback(self):
        self.assertEqual(ocr.extract_uid("等级 60  123456789"), "123456789")
        self.assertIsNone(ocr.extract_uid("123456789 987654321"))


@unittest.skipUnless(sys.platform == "win32", "仅 Windows")
class WindowsOcrTest(unittest.TestCase):
    def test_ocr_synthetic_image(self):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:  # pragma: no cover
            self.skipTest("没有 Pillow")
        font_path = Path(r"C:\Windows\Fonts\arial.ttf")
        if not font_path.exists():
            self.skipTest("没有测试字体")
        image = Image.new("RGB", (720, 140), (20, 24, 34))
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(font_path), 56)
        draw.text((30, 36), "UID: 123456789", font=font, fill=(240, 240, 240))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uid.png"
            image.save(path)
            result = ocr.ocr_uid(path)
        if result["error"]:
            self.skipTest("Windows OCR 不可用：%s" % result["error"])
        self.assertEqual(result["uid"], "123456789", result["text"])


if __name__ == "__main__":
    unittest.main()
