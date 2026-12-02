"""模板匹配测试：精度、场景、后端一致性。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from autolaunch import vision


def make_image(width=900, height=600, seed=0):
    rng = np.random.default_rng(seed)
    return (rng.random((height, width, 3)) * 80 + 60).astype(np.uint8)


def make_pattern(width=90, height=40, seed=1):
    rng = np.random.default_rng(seed)
    return (rng.random((height, width, 3)) * 255).astype(np.uint8)


def paste(image, patch, x, y):
    result = image.copy()
    h, w = patch.shape[:2]
    result[y:y + h, x:x + w] = patch
    return result


class TemplateFileTest(unittest.TestCase):
    def test_load_and_roles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pattern = make_pattern()
            Image.fromarray(pattern).save(root / "start.png")
            templates = vision.load_role_templates(
                root, {"start_button": ["start.png", "missing.png"], "success": []},
                warn=lambda msg: warnings.append(msg))
            self.assertEqual(len(templates), 1)
            self.assertEqual(templates[0].role, "start_button")
            self.assertEqual(templates[0].w, 90)
            self.assertEqual(templates[0].h, 40)

    def test_missing_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            templates = vision.load_role_templates(Path(tmp) / "nope",
                                                   {"start_button": ["a.png"]})
            self.assertEqual(templates, [])


warnings: list[str] = []


class FlatTemplateTest(unittest.TestCase):
    def test_load_rejects_flat_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flat.png"
            Image.fromarray(np.full((30, 30, 3), 120, dtype=np.uint8)).save(path)
            with self.assertRaises(ValueError):
                vision.load_template(path, "start_button")

    def test_matcher_ignores_flat_template_array(self):
        flat = vision.Template(role="start_button", path=Path("flat.png"),
                               gray=np.full((20, 20), 128.0, dtype=np.float32), w=20, h=20)
        image = make_image(seed=3)
        for backend in ("numpy", "cv2"):
            try:
                matcher = vision.Matcher(threshold=0.8, backend=backend)
            except Exception:
                continue
            with self.subTest(backend=backend):
                self.assertEqual(matcher.find(image, [flat]), [])


class NccTest(unittest.TestCase):
    def test_matches_brute_force(self):
        rng = np.random.default_rng(7)
        img = (rng.random((40, 55)) * 255).astype(np.float32)
        tpl = (rng.random((9, 11)) * 255).astype(np.float32)
        response = vision._ncc_response(img, tpl)
        self.assertIsNotNone(response)
        self.assertEqual(response.shape, (40 - 9 + 1, 55 - 11 + 1))

        windows = np.lib.stride_tricks.sliding_window_view(img.astype(np.float64), (9, 11))
        t = tpl.astype(np.float64)
        t -= t.mean()
        tnorm = np.sqrt((t * t).sum())
        means = windows.mean(axis=(2, 3))
        centered = windows - means[..., None, None]
        num = (centered * t).sum(axis=(2, 3))
        den = np.sqrt((centered * centered).sum(axis=(2, 3))) * tnorm
        brute = num / np.maximum(den, 1e-9)
        np.testing.assert_allclose(response, brute, atol=1e-5)

    def test_flat_template_returns_none(self):
        img = np.full((30, 30), 100.0, dtype=np.float32)
        tpl = np.full((5, 5), 50.0, dtype=np.float32)
        self.assertIsNone(vision._ncc_response(img, tpl))


class MatcherTest(unittest.TestCase):
    def setUp(self):
        self.backends = ["numpy"]
        try:
            import cv2  # noqa: F401
            self.backends.insert(0, "cv2")
        except Exception:
            pass
        self.template_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.template_dir.name)
        self.pattern = make_pattern(seed=11)
        self.tpl_path = self.root / "button.png"
        Image.fromarray(self.pattern).save(self.tpl_path)
        self.template = vision.load_template(self.tpl_path, "start_button")

    def tearDown(self):
        self.template_dir.cleanup()

    def _image_with_template(self, x, y):
        base = make_image(seed=21)
        return paste(base, self.pattern, x, y)

    def test_exact_match_all_backends(self):
        image = self._image_with_template(123, 456)
        for backend in self.backends:
            with self.subTest(backend=backend):
                matcher = vision.Matcher(threshold=0.8, backend=backend)
                matches = matcher.find(image, [self.template])
                self.assertEqual(len(matches), 1, matches)
                self.assertEqual((matches[0].x, matches[0].y), (123, 456))
                self.assertGreater(matches[0].score, 0.999)

    def test_brightness_change(self):
        image = self._image_with_template(200, 300)
        brighter = np.clip(image.astype(np.int16) * 0.8 + 40, 0, 255).astype(np.uint8)
        for backend in self.backends:
            with self.subTest(backend=backend):
                matcher = vision.Matcher(threshold=0.8, backend=backend)
                matches = matcher.find(brighter, [self.template])
                self.assertEqual(len(matches), 1, matches)
                self.assertGreater(matches[0].score, 0.95)

    def test_no_match(self):
        image = make_image(seed=99)
        for backend in self.backends:
            with self.subTest(backend=backend):
                matcher = vision.Matcher(threshold=0.8, backend=backend)
                self.assertEqual(matcher.find(image, [self.template]), [])

    def test_region(self):
        image = self._image_with_template(500, 350)
        matcher = vision.Matcher(threshold=0.8, backend="cv2" if "cv2" in self.backends else "numpy")
        found = matcher.find(image, [self.template], region=(450, 300, 300, 200))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].x, found[0].y), (500, 350))
        empty = matcher.find(image, [self.template], region=(0, 0, 200, 100))
        self.assertEqual(empty, [])

    def test_region_outside_screen_falls_back(self):
        # 窗口被移到屏幕外时，识别区域可能完全在画面外；此时应该退回全图搜索
        image = self._image_with_template(123, 456)
        backend = "cv2" if "cv2" in self.backends else "numpy"
        matcher = vision.Matcher(threshold=0.8, backend=backend)
        found = matcher.find(image, [self.template], region=(-5000, -5000, 200, 200))
        self.assertEqual(len(found), 1, found)
        self.assertEqual((found[0].x, found[0].y), (123, 456))

    def test_multi_scale(self):
        scaled = np.asarray(Image.fromarray(self.pattern).resize((99, 44), Image.LANCZOS))
        image = paste(make_image(seed=5), scaled, 300, 200)
        backend = "cv2" if "cv2" in self.backends else "numpy"
        matcher = vision.Matcher(threshold=0.7, scales=[0.8, 0.9, 1.0, 1.1, 1.2],
                                 backend=backend)
        matches = matcher.find(image, [self.template])
        self.assertTrue(matches, "多尺度应该能找到缩放后的模板")
        self.assertAlmostEqual(matches[0].scale, 1.1, places=1)
        self.assertLessEqual(abs(matches[0].x - 300), 4)
        self.assertLessEqual(abs(matches[0].y - 200), 4)

    def test_backends_agree(self):
        if "cv2" not in self.backends:
            self.skipTest("没有 OpenCV")
        image = self._image_with_template(400, 200)
        result = {}
        for backend in ("cv2", "numpy"):
            matcher = vision.Matcher(threshold=0.8, backend=backend)
            match = matcher.find(image, [self.template])
            self.assertTrue(match, backend)
            result[backend] = match[0]
        self.assertEqual((result["cv2"].x, result["cv2"].y),
                         (result["numpy"].x, result["numpy"].y))
        self.assertAlmostEqual(result["cv2"].score, result["numpy"].score, places=3)


if __name__ == "__main__":
    unittest.main()
