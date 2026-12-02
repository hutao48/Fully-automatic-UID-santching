"""时间解析（自动识别设备时区）、倒计时等待、NTP 校时。

设计原则：
- 用户只写"2026-12-04 10:00:00"这种本地墙上时间，脚本自动使用设备时区。
- 也支持显式时区："2026-12-04T10:00:00+08:00"、"2026-12-04 10:00 Asia/Shanghai"。
- 支持相对时间："in 30s" / "in 2m" / "in 1h30m"，方便测试。
"""

from __future__ import annotations

import re
import socket
import struct
import time
from datetime import datetime, timedelta, tzinfo

from typing import Optional


class Clock:
    """真实时钟。测试里可以替换成假时钟。"""

    def now(self) -> datetime:
        return datetime.now().astimezone()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


def local_now() -> datetime:
    return datetime.now().astimezone()


def format_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def describe_tz(dt: Optional[datetime] = None) -> str:
    """返回类似 'China Standard Time (UTC+08:00)' 的描述。"""
    dt = dt or local_now()
    offset = dt.utcoffset() or timedelta(0)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    name = dt.tzname() or ""
    text = "UTC%s%02d:%02d" % (sign, hours, minutes)
    return ("%s (%s)" % (name, text)) if name else text


def human_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return "%.1f 秒" % seconds
    minutes, sec = divmod(int(round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return "%d 小时 %d 分 %d 秒" % (hours, minutes, sec)
    return "%d 分 %d 秒" % (minutes, sec)


# ---------------------------------------------------------------- 时区/格式解析

_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "秒": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "分": 60, "分钟": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "小时": 3600, "时": 3600,
    "d": 86400, "day": 86400, "days": 86400, "天": 86400,
}

_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?([+-]\d{2}:?\d{2}|Z)?$"
)
_ZONE_SUFFIX_RE = re.compile(r"^(.+?)\s+([A-Za-z][A-Za-z0-9_+\-]*/[A-Za-z0-9_+\-]+)$")
_UTC_OFFSET_SUFFIX_RE = re.compile(r"^(.+?)\s+(UTC|GMT)\s*([+-]\d{1,2}(?::?\d{2})?)$", re.I)

_NAIVE_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
]
_SHORT_TIME_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]
_TIME_FORMATS = ["%H:%M:%S", "%H:%M"]


def _normalize(text: str) -> str:
    text = text.strip()
    text = text.replace("：", ":").replace("／", "/")
    # 中文日期："12月4日 10:00" -> "12-4 10:00"
    text = re.sub(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", r"\1-\2", text)
    return text


def _localize(naive: datetime) -> datetime:
    """把"本地墙上时间"转成带时区的 datetime（自动识别设备时区，含夏令时规则）。"""
    return naive.astimezone()


def _zone_from_suffix(name: str) -> tzinfo:
    if name.upper() in ("UTC", "GMT", "Z"):
        from datetime import timezone
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        raise ValueError(
            "无法识别的时区 %r。Windows 可能缺少 IANA 时区数据库，"
            "可以改用 +08:00 这种偏移写法（例如 2026-12-04T10:00:00+08:00）" % name
        )


def _parse_relative(text: str) -> Optional[timedelta]:
    body = re.sub(r"^(in|after|过)\s*", "", text, flags=re.I)
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*([A-Za-z\u4e00-\u9fff]+)", body)
    if not matches:
        return None
    consumed = "".join(a + b for a, b in matches)
    if not re.fullmatch(r"[\d.\sA-Za-z\u4e00-\u9fff]*", body):
        return None
    if re.sub(r"[\s,，]", "", consumed) != re.sub(r"[\s,，]", "", body):
        return None
    seconds = 0.0
    for amount, unit in matches:
        factor = _UNIT_SECONDS.get(unit.lower())
        if factor is None:
            return None
        seconds += float(amount) * factor
    return timedelta(seconds=seconds)


def parse_when(text: str, now: Optional[datetime] = None) -> datetime:
    """把用户输入的时间字符串解析成带时区的 datetime。

    支持：
      2026-12-04 10:00:00      本地时区
      2026-12-04T10:00:00+08:00 / ...Z
      2026-12-04 10:00 Asia/Shanghai
      2026/12/4 10:00
      12-04 10:00（默认当年）
      10:00 / 10:00:30（今天，已过则明天）
      in 90s / in 2m / in 1h30m
    """
    if not text or not str(text).strip():
        raise ValueError("时间不能为空")
    now = now or local_now()
    raw = _normalize(str(text))

    if raw.lower() in ("now", "现在", "立刻"):
        return now

    relative = _parse_relative(raw)
    if relative is not None:
        return now + relative

    # 显式 IANA 时区后缀
    m = _ZONE_SUFFIX_RE.match(raw)
    if m:
        base, zone_name = m.group(1), m.group(2)
        naive = _parse_naive(base, now, allow_time_only=False)
        # 这个时间就是目标时区的"墙上时间"，直接打上该时区
        return naive.replace(tzinfo=_zone_from_suffix(zone_name))

    m = _UTC_OFFSET_SUFFIX_RE.match(raw)
    if m:
        base, _, offset_text = m.group(1), m.group(2), m.group(3)
        naive = _parse_naive(base, now, allow_time_only=False)
        sign = 1 if offset_text.startswith("+") else -1
        body = offset_text[1:].replace(":", "")
        hours = int(body[:2]) if len(body) >= 2 else int(body)
        minutes = int(body[2:4]) if len(body) > 2 else 0
        from datetime import timezone
        tz = timezone(sign * timedelta(hours=hours, minutes=minutes))
        return naive.replace(tzinfo=tz)

    if _ISO_RE.match(raw):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            dt = None
        if dt is not None:
            return dt if dt.tzinfo else _localize(dt)

    return _localize(_parse_naive(raw, now, allow_time_only=True))


def _parse_naive(text: str, now: datetime, allow_time_only: bool) -> datetime:
    text = text.strip()
    for fmt in _NAIVE_FORMATS:
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            dt = dt.replace(hour=0, minute=0, second=0)
        return dt

    # "12-04 10:00" 这种没有年份的写法：先补上当前年份再解析（避免 3.15 的歧义警告）
    normalized = text.replace("/", "-")
    for fmt in _SHORT_TIME_FORMATS:
        try:
            dt = datetime.strptime("%d-%s" % (now.year, normalized), fmt)
        except ValueError:
            continue
        if dt < now.replace(tzinfo=None) - timedelta(days=1):
            dt = dt.replace(year=now.year + 1)
        return dt

    if allow_time_only:
        for fmt in _TIME_FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
            except ValueError:
                continue
            dt = now.replace(hour=parsed.hour, minute=parsed.minute,
                             second=parsed.second, microsecond=0, tzinfo=None)
            if dt <= now.replace(tzinfo=None):
                dt += timedelta(days=1)
            return dt

    raise ValueError(
        "无法解析时间 %r。示例：\"2026-12-04 10:00:00\"、\"10:00\"、\"in 30m\"、"
        "\"2026-12-04T10:00:00+08:00\"" % text
    )


# ---------------------------------------------------------------- 倒计时

def wait_until(target: datetime, clock: Clock, logger, stop_event=None,
               label: str = "目标时间", precision: bool = True, check=None) -> None:
    """阻塞等待到 target。日志按 60s/10s/3s/1s 的节奏输出，不刷屏。

    check: 可选的检查函数，每次循环调用一次；用于响应急停（可以抛异常中断等待）。
    """
    last_logged = None
    logged_points = set()
    while True:
        if check is not None:
            check()
        if stop_event is not None and stop_event.is_set():
            raise KeyboardInterrupt
        remaining = (target - clock.now()).total_seconds()
        if remaining <= 0:
            break
        if remaining > 120:
            step = 2.0
        elif remaining > 30:
            step = 0.5
        else:
            step = 0.05 if precision else 0.25

        if remaining > 60:
            key = int(remaining // 60)
            if key != last_logged:
                last_logged = key
                logger.info("等待%s：还有 %s（%s）", label, human_duration(remaining),
                            format_dt(target))
        elif remaining > 10:
            key = int(remaining)
            if key != last_logged:
                last_logged = key
                logger.info("等待%s：还有 %d 秒", label, key)
        else:
            key = int(remaining)
            if key != last_logged or (key <= 3 and key not in logged_points):
                last_logged = key
                if key not in logged_points:
                    logged_points.add(key)
                    logger.info("等待%s：还有 %d 秒", label, key)
        clock.sleep(min(step, remaining))
    logger.info("到达%s：%s", label, format_dt(clock.now()))


# ---------------------------------------------------------------- NTP 校时

DEFAULT_NTP_SERVERS = [
    "ntp.aliyun.com",
    "time.windows.com",
    "cn.pool.ntp.org",
    "pool.ntp.org",
]

_NTP_EPOCH_DELTA = 2208988800  # 1900-01-01 到 1970-01-01


def _query_ntp(host: str, timeout: float) -> tuple[float, float]:
    """返回 (本机时钟偏差秒数, 往返时延秒数)。偏差 = 服务器时间 - 本机时间。"""
    packet = b"\x1b" + 47 * b"\x00"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        t1 = time.time()
        sock.sendto(packet, (host, 123))
        data, _addr = sock.recvfrom(1024)
        t4 = time.time()
    if len(data) < 48:
        raise OSError("NTP 响应过短")
    mode = data[0] & 0x07
    stratum = data[1]
    if mode != 4:
        raise OSError("NTP 响应模式异常（mode=%d）" % mode)
    if not 1 <= stratum <= 15:
        raise OSError("NTP 响应层级异常（stratum=%d）" % stratum)
    receive_seconds = struct.unpack("!I", data[32:36])[0]
    receive_frac = struct.unpack("!I", data[36:40])[0]
    transmit_seconds = struct.unpack("!I", data[40:44])[0]
    transmit_frac = struct.unpack("!I", data[44:48])[0]
    t2 = receive_seconds - _NTP_EPOCH_DELTA + receive_frac / 2**32
    t3 = transmit_seconds - _NTP_EPOCH_DELTA + transmit_frac / 2**32
    offset = ((t2 - t1) + (t3 - t4)) / 2.0
    rtt = (t4 - t1) - (t3 - t2)
    return offset, max(0.0, rtt)


def measure_clock_offset(servers: Optional[list[str]] = None,
                         timeout: float = 1.0) -> Optional[dict]:
    """测量本机时钟偏差。成功返回 {offset, rtt, server}，否则 None。"""
    for host in (servers or DEFAULT_NTP_SERVERS):
        try:
            offset, rtt = _query_ntp(host, timeout)
        except Exception:
            continue
        # 合理性校验：偏差超过 60 秒或往返超过 5 秒都视为不可信（防止伪造/异常响应）
        if abs(offset) > 60.0 or rtt > 5.0:
            continue
        return {"offset": offset, "rtt": rtt, "server": host}
    return None


def apply_clock_offset(target: datetime, offset_seconds: float) -> datetime:
    """把"本机时钟该在何时触发"换算成目标墙上时间。

    offset = 服务器时间 - 本机时间。本机慢 0.5s（offset=+0.5）时，
    要在本机时间 target-0.5s 触发，才对应真实时间 target。
    """
    return target - timedelta(seconds=offset_seconds)
