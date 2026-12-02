"""屏幕文字识别 / UID 提取。

优先使用 Windows 自带 OCR（Windows.Media.Ocr，经 PowerShell 调用），
不需要安装 tesseract 等第三方组件。识别失败时返回空文本，不影响主流程。

UID 提取是纯函数，便于单元测试。
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from . import paths

CREATE_NO_WINDOW = 0x08000000
OCR_SCRIPT = paths.ocr_script_path()


class OcrError(RuntimeError):
    """OCR 调用失败。"""


def windows_ocr(image_path: str | Path, timeout: float = 60.0) -> str:
    """用 Windows 自带 OCR 识别图片文字，返回识别出的文本（按行拼接）。"""
    image_path = Path(image_path)
    if not image_path.exists():
        raise OcrError("图片不存在: %s" % image_path)
    if not OCR_SCRIPT.exists():
        raise OcrError("找不到 OCR 脚本: %s" % OCR_SCRIPT)
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as handle:
        output_path = Path(handle.name)
    try:
        command = [
            "powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(OCR_SCRIPT),
            str(image_path), str(output_path),
        ]
        proc = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        stdout = (proc.stdout or "").strip()
        if proc.returncode != 0 or "OCR_OK" not in stdout:
            raise OcrError("OCR 失败: %s %s" % (stdout[-300:], (proc.stderr or "").strip()[-300:]))
        if not output_path.exists():
            return ""
        return output_path.read_text(encoding="utf-8-sig", errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise OcrError("OCR 超时") from exc
    finally:
        try:
            output_path.unlink()
        except OSError:
            pass


def _compact(text: str) -> str:
    """全角转半角，并去掉所有空白字符。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", "", normalized)


_UID_PATTERNS = (
    r"UID[:：]?(\d{6,12})",
    r"U[Il1]D[:：]?(\d{6,12})",
    r"用户I?D[:：]?(\d{6,12})",
    r"账号I?D[:：]?(\d{6,12})",
)


def extract_uid(text: str) -> str | None:
    """从 OCR 文本中提取 UID。

    游戏里一般显示为 "UID: 123456789"（OCR 可能把 UID 识别成 "U ID"），
    这里先按 UID 标签匹配；找不到时，如果全图只有一个 6~12 位数字也认它。
    """
    compact = _compact(text)
    for pattern in _UID_PATTERNS:
        match = re.search(pattern, compact, re.IGNORECASE)
        if match:
            return match.group(1)

    # 没有 UID 标签时，退回"全图唯一的 6~12 位数字"
    # 注意这里用保留空格的文本，避免把 "等级 60 123456789" 拼成 "60123456789"
    normalized = unicodedata.normalize("NFKC", text or "")
    numbers = re.findall(r"(?<!\d)(\d{6,12})(?!\d)", normalized)
    unique = list(dict.fromkeys(numbers))
    if len(unique) == 1:
        return unique[0]
    return None


def ocr_uid(image_path: str | Path) -> dict:
    """识别一张截图，返回 {text, uid, error}。"""
    try:
        text = windows_ocr(image_path)
        return {"text": text, "uid": extract_uid(text), "error": None}
    except Exception as exc:  # OCR 不可用时不阻塞主流程
        return {"text": "", "uid": None, "error": str(exc)}
