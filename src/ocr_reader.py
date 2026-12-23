"""Real-time Screen OCR chat-box reader powered by RapidOCR (ONNX, 100% offline CPU).

Key features:
- Resolution-independent 16x8 Live Pixel Beacon reader (64-state 3-channel 4-level RGB counter).
- Strict Win32 x64 ctypes signatures & foreground/Z-order WoW guard (never matches browser tabs).
- WoW RGB pixel-color channel classifier sampling message body (never fooled by Rogue #FFF569 names).
- Bracket normalization (doubled ]】, full-width ［］, unbracketed Raid/Guild channels) + EN/ZH/KO/ES speech verbs.
- Sender-scoped occurrence-count + cooldown deduplication with raid-tag isolation & 1-char urgent CJK calls.
- Multiple named OCR chat areas with per-area thumbnail diffing.
"""

from __future__ import annotations

from collections import deque
import ctypes
from datetime import datetime
from difflib import SequenceMatcher
import os
import re
import sys
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Sequence, Set, Tuple

from .chatlog_reader import ChatMessage, strip_realm

try:
    from PIL import Image, ImageChops, ImageGrab
    from rapidocr_onnxruntime import RapidOCR

    OCR_AVAILABLE = True
except Exception:
    Image = None  # type: ignore
    ImageChops = None  # type: ignore
    ImageGrab = None  # type: ignore
    RapidOCR = None  # type: ignore
    OCR_AVAILABLE = False

# Optional timestamp prefix from chat addons (e.g. "12:34 ", "[12:34:56] ")
_OPT_TS_RE = re.compile(r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s+)")

# Normalize RapidOCR bracket artifacts before regex parsing (P1-01 Trap C)
_OPEN_BRACKET_RE = re.compile(r"[\[\［【「]+")
_CLOSE_BRACKET_RE = re.compile(r"[\]\］】」]+")

# Speech verbs across EN / ES / ZH / KO clients (P0-03)
_SPEECH_VERBS = r"yells?|says?|whispers?|grita|dice|susurra|喊道|说|悄悄地说|외쳤습니다|말했습니다|귓속말"

# 1. Direct speech FIRST (supports 0 or more spaces after ']', e.g. "[一抹微凉]yells:" or "[빛의기사] 외쳤습니다:")
_OCR_SPEECH_RE = re.compile(
    rf"^(?:<[^>]+>)?\s*\[?([^\]:：]{{1,36}}?)\]\s*(?:[a-z]\s+)?({_SPEECH_VERBS})\s*[:：]\s*(.+)$"
    rf"|^(?:<[^>]+>)?\s*([^\]:：]{{1,36}}?)\s+(?:[a-z]\s+)?({_SPEECH_VERBS})\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
# 2. [Channel] [Sender]: msg
_OCR_BRACKET_RE = re.compile(
    r"^\[([^\]]{1,26})\]\s*(?:<[^>]+>)?\s*\[?([^\]:：]{1,28})\]?\s*[:：]\s*(.+)$"
)
# 3. Missing opening bracket on numbered channel: "4. World] [Sender]: msg" or "4. World [Sender]: msg"
_OCR_NUM_CHAN_RE = re.compile(
    r"^(\d+\.\s*[A-Za-z\u4e00-\u9fff\uac00-\ud7a3][^\[\]:：]{0,20})[\]\)]?\s*(?:<[^>]+>)?\s*\[?([^\]:：]{1,28})\]?\s*[:：]\s*(.+)$"
)
# 4. Unbracketed named channel: "Raid [Player]: msg", "Guild [Player]: msg" (P1-01 Trap C)
_OCR_UNBRACKETED_CHAN_RE = re.compile(
    r"^(Guild|Party|Party Leader|Raid|Raid Leader|Raid Warning|Officer|World|General|Trade|Hardcore|"
    r"公会|小队|团队|官员|世界|综合|交易|길드|파티|공격대|관리자)[\]\)]?\s*(?:<[^>]+>)?\s*\[([^\]:：]{1,28})\]\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
# 5. Whisper outgoing: "To [Sender]: msg" / "发送给[Sender]: msg" / "귓속말 대상 [Sender]: msg"
_OCR_WHISPER_TO_RE = re.compile(
    r"^(?:To\s+|Para\s+|发送给|귓속말\s*대상\s*)\s*\[?([^\]:：]{1,28})\]?\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
# 6. Bracketed sender without channel tag (e.g. "[Sender]: msg")
_OCR_SENDER_COLON_RE = re.compile(
    r"^(?:<[^>]+>)?\s*\[([^\]:：]{1,26})\]\s*[:：]\s*(.+)$"
)

# Inline split marker when an NPC or another player's speech appears mid-line
_INLINE_SPEECH_FIND_RE = re.compile(
    rf"(?<=\s)(?:(?:[A-Z][A-Za-z'\-]+\s+){{1,3}}(?:yells?|says?|whispers?)\s*[:：]|\[[^\]]{{1,24}}\]\s*(?:{_SPEECH_VERBS})\s*[:：])"
)

_OCR_START_RE = re.compile(
    r"^(?:"
    r"\d{1,2}:\d{2}"
    r"|[\[\［【「]"
    r"|<[A-Za-z]+>"
    r"|\d+\.\s*[A-Za-z\u4e00-\u9fff]"
    r"|(?:Guild|Party|Raid|Officer|World|General|Trade|Hardcore|公会|小队|团队|官员|世界)\s*[\[\［【]"
    r"|(?:To|Para|发送给|귓속말\s*대상)\s*[\[\［【「]?"
    rf"|(?:[A-Za-z0-9\u4e00-\u9fff\uac00-\ud7a3'\-]+\s+){{1,4}}(?:{_SPEECH_VERBS})\s*[:：]"
    rf"|[^\s:：]{{1,22}}\s*(?:{_SPEECH_VERBS})\s*[:：]"
    r"|(?:System|Notice|Server|You\s|Your\s|The\s+next\s+streak|Interface\s+action|Auction\s|Experience\s|Honor\s|Total\s+time|系统|通知|当前荣誉|军衔)"
    r")",
    re.IGNORECASE,
)

_NOISE_STRIP_RE = re.compile(r"[\s\[\]\［\］【】「」()<>:：.,!?，。！？;；'\"`~_\-—|/\\]+")

# Distinct raid/dungeon tags that must NEVER be merged across different ads (P1-02)
_RAID_TAGS_RE = re.compile(
    r"(?:mc|bwl|taq|aq40|aq20|fx|naxx|klz|zug|zg|ony|stsm|tl|黑龙|熔火|黑翼|安其拉|废墟|纳克萨玛斯|卡拉赞|祖格|斯坦索姆|通灵)",
    re.IGNORECASE,
)

_CHANNEL_MAP: Dict[str, Tuple[str, str]] = {
    "guild": ("GUILD", "Guild"),
    "g": ("GUILD", "Guild"),
    "公会": ("GUILD", "Guild"),
    "길드": ("GUILD", "Guild"),
    "hermandad": ("GUILD", "Guild"),
    "party": ("PARTY", "Party"),
    "party leader": ("PARTY", "Party"),
    "p": ("PARTY", "Party"),
    "pl": ("PARTY", "Party"),
    "小队": ("PARTY", "Party"),
    "小队队长": ("PARTY", "Party"),
    "파티": ("PARTY", "Party"),
    "파티장": ("PARTY", "Party"),
    "grupo": ("PARTY", "Party"),
    "raid": ("RAID", "Raid"),
    "raid leader": ("RAID", "Raid"),
    "raid warning": ("RAID", "Raid"),
    "r": ("RAID", "Raid"),
    "rl": ("RAID", "Raid"),
    "rw": ("RAID", "Raid"),
    "团队": ("RAID", "Raid"),
    "团队领袖": ("RAID", "Raid"),
    "团队警报": ("RAID", "Raid"),
    "공격대": ("RAID", "Raid"),
    "banda": ("RAID", "Raid"),
    "officer": ("OFFICER", "Officer"),
    "o": ("OFFICER", "Officer"),
    "oficial": ("OFFICER", "Officer"),
    "官员": ("OFFICER", "Officer"),
    "관리자": ("OFFICER", "Officer"),
    "battleground": ("RAID", "BG"),
    "battleground leader": ("RAID", "BG"),
    "bg": ("RAID", "BG"),
    "instance": ("RAID", "Instance"),
    "i": ("RAID", "Instance"),
    "il": ("RAID", "Instance"),
    "hardcore": ("CHANNEL", "Hardcore"),
    "hc": ("CHANNEL", "Hardcore"),
    "world": ("CHANNEL", "World"),
    "w": ("CHANNEL", "World"),
    "世界": ("CHANNEL", "World"),
    "general": ("CHANNEL", "General"),
    "综合": ("CHANNEL", "General"),
    "trade": ("CHANNEL", "Trade"),
    "交易": ("CHANNEL", "Trade"),
    "lookingforgroup": ("CHANNEL", "LFG"),
    "lfg": ("CHANNEL", "LFG"),
    "china": ("CHANNEL", "China"),
    "english": ("CHANNEL", "English"),
}

_COLOR_TO_DEFAULT_LABEL: Dict[str, Tuple[str, str]] = {
    "GUILD": ("GUILD", "Guild"),
    "OFFICER": ("OFFICER", "Officer"),
    "PARTY": ("PARTY", "Party"),
    "RAID": ("RAID", "Raid"),
    "YELL": ("YELL", "Yell"),
    "WHISPER": ("WHISPER", "Whisper"),
    "CHANNEL": ("CHANNEL", "World"),
    "SAY": ("SAY", "Say"),
    "SYSTEM": ("SYSTEM", "System"),
}

# Known WoW NPC town-criers (matched specifically on sender name, never blocking real player chat!)
_NPC_SENDER_BLACKLIST = frozenset({
    "thomas miller",
    "reginald windsor",
    "lady katrana prestor",
    "lady katranal prestor",
    "tansy sparkpen",
    "investment broker",
    "fanatical investor",
})

# System-only announcements (only applied to unstructured lines or explicit NPC/system text, P1-01 Trap B)
_SYSTEM_NOISE_PATTERNS = (
    "has come online",
    "hascomeonline",
    "has gone offline",
    "hasgoneoffline",
    "a tragedy has occurred",
    "may this sacrifice not be forgotten",
    "you receive loot",
    "you create:",
    "experience gained",
    "rested bonus",
    "is now afk",
    "is no longer afk",
    "total time played",
    "auction won:",
    "auction expired:",
    "the next streak day",
    "interface action failed",
    "gadgetzan times",
    "fresh bread for sale",
    "freshly baked bread",
    "well that's fantastic",
    "money market mutual",
    "aaaaand it's gone",
    "欢迎来到《艾泽拉斯",
    "当前荣誉进度",
    "军衔经验",
)

# Win32 foreground window helpers (Windows x64-safe explicit ctypes signatures, P2-03)
_WOW_EXE_NAMES = frozenset({"wowclassic.exe", "wow.exe", "wow-64.exe", "wowt.exe"})
_OWN_PID = os.getpid()
_WIN32_READY = False


def _init_win32_sigs() -> None:
    global _WIN32_READY
    if _WIN32_READY or sys.platform != "win32":
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetWindow.restype = wintypes.HWND
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        _WIN32_READY = True
    except Exception:
        pass


def _get_window_process_name(hwnd: int) -> str:
    """Return lowercase executable basename for a Win32 HWND, or '' on failure."""
    if sys.platform != "win32" or not hwnd:
        return ""
    _init_win32_sigs()
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return ""
        if pid.value == _OWN_PID:
            return "__self__"
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def _get_window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    _init_win32_sigs()
    try:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(wintypes.HWND(hwnd), buf, 256)
        return buf.value or ""
    except Exception:
        return ""


def _is_wow_hwnd(hwnd: int) -> bool:
    """Return True iff hwnd belongs to WoW (never spoofed by Chrome/Edge/Discord window titles, P2-03)."""
    if not hwnd:
        return False
    proc = _get_window_process_name(hwnd)
    if proc in _WOW_EXE_NAMES:
        return True
    if proc:
        # Process name is known and NOT WoW (e.g. chrome.exe, discord.exe) -> NEVER match title!
        return False
    # Only fall back to title when OpenProcess failed (e.g. elevated process)
    return "world of warcraft" in _get_window_title(hwnd).lower()


def _find_all_wow_hwnds() -> List[int]:
    """Return HWNDs of all visible, non-minimized World of Warcraft windows (supports multi-client/multi-monitor)."""
    if sys.platform != "win32":
        return []
    _init_win32_sigs()
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnds: List[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                if _is_wow_hwnd(int(hwnd)):
                    hwnds.append(int(hwnd))
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        hwnds.sort()
        return hwnds
    except Exception:
        return []


def _find_wow_hwnd() -> int:
    """Return the HWND of the active/visible World of Warcraft window, or 0."""
    if sys.platform != "win32":
        return 0
    _init_win32_sigs()
    try:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        if fg and _is_wow_hwnd(int(fg)):
            return int(fg)
        all_w = _find_all_wow_hwnds()
        return all_w[0] if all_w else 0
    except Exception:
        return 0


def _get_hwnd_client_origin(hwnd: int) -> Optional[Tuple[int, int]]:
    if sys.platform != "win32" or not hwnd:
        return None
    _init_win32_sigs()
    try:
        from ctypes import wintypes

        pt = wintypes.POINT(0, 0)
        if ctypes.windll.user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return None


def get_wow_client_origin() -> Optional[Tuple[int, int]]:
    """Return the physical screen (x, y) of WoW's TOPLEFT client viewport via Win32 ClientToScreen."""
    hwnd = _find_wow_hwnd()
    return _get_hwnd_client_origin(hwnd) if hwnd else None


def decode_beacon_patch(patch) -> Tuple[bool, Optional[Tuple[int, int, int]]]:
    """Resolution-independent decoder for the 16x8+ Live Pixel Beacon patch (P0-01 / P2-01).

    Verifies Left Signature Magenta at (2, 2), scans horizontally to find exact transition x_edge,
    and samples the Right 64-state 4-level RGB counter block cleanly across 1080p / 1440p / 4K.
    """
    if patch is None:
        return (False, None)
    try:
        rgb = patch.convert("RGB")
        w, h = rgb.size
        if w < 12 or h < 4:
            return (False, None)
        y_row = min(3, h - 1)
        sr, sg, sb = rgb.getpixel((2, y_row))
        if not (sr >= 200 and sg <= 60 and sb >= 200):
            return (False, None)

        # Scan horizontally to find exact right edge of the Left Magenta signature block
        x_edge = None
        for x in range(3, min(w - 2, 40)):
            r, g, b = rgb.getpixel((x, y_row))
            if not (r >= 180 and g <= 80 and b >= 180):
                x_edge = x
                break
        if x_edge is None:
            return (False, None)

        # Sample center of Right pulse block (quantized to 4 levels: 0, 1, 2, 3 -> 64 states)
        sample_x = min(w - 1, x_edge + max(2, x_edge // 2))
        pr, pg, pb = rgb.getpixel((sample_x, y_row))
        state = (
            min(3, max(0, int(round(pr / 85.0)))),
            min(3, max(0, int(round(pg / 85.0)))),
            min(3, max(0, int(round(pb / 85.0)))),
        )
        return (True, state)
    except Exception:
        return (False, None)


def read_beacon_state() -> Tuple[bool, Optional[Tuple[int, int, int]]]:
    """Grab a 48x12 patch at the primary WoW window's TOPLEFT (0, 0) and decode the Live Pixel Beacon."""
    if ImageGrab is None:
        return (False, None)
    origin = get_wow_client_origin()
    if origin is None:
        return (False, None)
    ox, oy = origin
    try:
        patch = ImageGrab.grab(bbox=(ox, oy, ox + 48, oy + 12), all_screens=True)
        return decode_beacon_patch(patch)
    except Exception:
        return (False, None)


def read_all_beacon_states() -> Tuple[bool, Optional[Tuple[Tuple[int, int, int], ...]]]:
    """Read Live Pixel Beacons across ALL visible WoW clients (multi-client & multi-monitor safe).

    Returns (True, tuple_of_states) only when EVERY visible WoW client has a valid beacon,
    so a second client without the addon is never starved by the first client's idle beacon.
    """
    if ImageGrab is None:
        return (False, None)
    hwnds = _find_all_wow_hwnds()
    if not hwnds:
        return (False, None)
    states: List[Tuple[int, int, int]] = []
    for hwnd in hwnds:
        origin = _get_hwnd_client_origin(hwnd)
        if origin is None:
            return (False, None)
        ox, oy = origin
        try:
            patch = ImageGrab.grab(bbox=(ox, oy, ox + 48, oy + 12), all_screens=True)
            ok, st = decode_beacon_patch(patch)
            if not ok or st is None:
                return (False, None)
            states.append(st)
        except Exception:
            return (False, None)
    return (True, tuple(states))


def is_wow_foreground_or_visible() -> bool:
    """Return True when WoW is active, or when our own overlay is focused while WoW is visible on screen."""
    if sys.platform != "win32":
        return True
    _init_win32_sigs()
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        if _is_wow_hwnd(int(hwnd)):
            return True
        proc = _get_window_process_name(int(hwnd))
        if proc == "__self__":
            # If our own app is focused (e.g. right after double-clicking the .exe or clicking UI controls),
            # allow scanning whenever a non-minimized WoW window exists (strict chat parser rejects non-chat).
            return _find_wow_hwnd() != 0
        return False
    except Exception:
        return True


def _clean_ocr_sender(raw: str) -> str:
    """Strip OCR bracket/bar artifacts from player names (e.g. '「祖国必须统一I' -> '祖国必须统一')."""
    s = strip_realm(raw).strip("[]［］【】「」|()<> ")
    if len(s) >= 3 and re.search(r"[\u4e00-\u9fff\uac00-\ud7a3]$", s[:-1]) and s[-1] in ("I", "l", "1", "J"):
        s = s[:-1]
    if len(s) >= 3 and re.search(r"^[\u4e00-\u9fff\uac00-\ud7a3]", s[1:]) and s[0] in ("I", "l", "|", "「"):
        s = s[1:]
    return s.strip()


def _split_inline_speeches(text: str) -> List[str]:
    """Split glued inline NPC/player speeches without over-splitting multi-word NPC names."""
    starts = [m.start() for m in _INLINE_SPEECH_FIND_RE.finditer(text) if m.start() > 0]
    if not starts:
        return [text]
    out: List[str] = []
    prev = 0
    for st in starts:
        seg = text[prev:st].strip()
        if seg:
            out.append(seg)
        prev = st
    tail = text[prev:].strip()
    if tail:
        out.append(tail)
    return out


def _norm_for_dedup(text: str) -> str:
    return _NOISE_STRIP_RE.sub("", text.lower())


def _is_meaningful_short_text(norm_text: str) -> bool:
    """Allow urgent 1-char CJK/Hangul raid calls ('撤', '羊', '奶', '走', '1', '2', '+') (P1-01 Trap D)."""
    if len(norm_text) >= 2:
        return True
    if len(norm_text) == 1:
        ch = norm_text[0]
        return ("\u4e00" <= ch <= "\u9fff") or ("\uac00" <= ch <= "\ud7a3") or (ch in ("1", "2", "+"))
    return False


def _extract_raid_tags(norm_text: str) -> Set[str]:
    return {m.group(0).lower() for m in _RAID_TAGS_RE.finditer(norm_text)}


def _classify_rgb_channel(r: float, g: float, b: float) -> str:
    """Classify a bright WoW chat foreground RGB color into a channel key (distinguishing OFFICER vs GUILD, P1-03)."""
    # Yellow -> WoW System messages (#FFFF00)
    if r >= 185 and g >= 175 and b <= 95 and (r - b) >= 85 and (g - b) >= 75:
        return "SYSTEM"
    # Orange -> Raid / Raid Warning (#FF7F00) — check BEFORE red Yell!
    if r >= 185 and 95 <= g <= 170 and b <= 85 and (r - g) >= 35:
        return "RAID"
    # Green -> Bright Guild (#40FF40, g >= 215) vs Dark Officer (#40C040, 155 <= g < 215) (P1-03)
    if g >= 155 and (g - r) >= 45 and (g - b) >= 45:
        return "GUILD" if g >= 215 else "OFFICER"
    # Bright Red -> Yell (#FF4040)
    if r >= 175 and g <= 105 and b <= 105 and (r - g) >= 65 and (r - b) >= 65:
        return "YELL"
    # Pink / Magenta -> Whisper (#FF80FF)
    if r >= 165 and b >= 165 and (r - g) >= 35 and (b - g) >= 35:
        return "WHISPER"
    # Light Blue / Lavender -> Party (#AAAAFF)
    if b >= 180 and (b - r) >= 25 and (b - g) >= 20:
        return "PARTY"
    # Peach / Salmon -> World / General / Trade (#FFC0C0)
    if r >= 185 and g >= 130 and b >= 120 and (r - g) >= 18 and (r - b) >= 18:
        return "CHANNEL"
    # Near White -> Say (#FFFFFF)
    if r >= 180 and g >= 180 and b >= 180 and max(r, g, b) - min(r, g, b) <= 32:
        return "SAY"
    return ""


def detect_box_color_channel(img, box) -> str:
    """Sample brightest text pixels from the RIGHTMOST 50% (message body) of a box.

    Avoids class-colored Rogue yellow (#FFF569) player names on the left from mis-classifying
    Guild/Raid/Yell messages as SYSTEM (P1-01 Trap A)!
    """
    if img is None or not box:
        return ""
    try:
        xs = [int(pt[0]) for pt in box]
        ys = [int(pt[1]) for pt in box]
        w, h = img.size
        x1 = max(0, min(xs))
        y1 = max(0, min(ys))
        x2 = min(w, max(xs))
        y2 = min(h, max(ys))
        if x2 - x1 < 4 or y2 - y1 < 4:
            return ""
        # If box is wide enough to contain [Channel] [Sender]: body, sample the body half on the right
        box_w = x2 - x1
        sample_x1 = x1 + (box_w // 2) if box_w >= 80 else x1
        crop = img.crop((sample_x1, y1, x2, y2)).convert("RGB")
        pixels = list(crop.getdata())
        if not pixels:
            return ""
        pixels.sort(key=lambda p: p[0] + p[1] + p[2], reverse=True)
        top_n = max(8, min(60, len(pixels) // 8))
        top = pixels[:top_n]
        avg_r = sum(p[0] for p in top) / top_n
        avg_g = sum(p[1] for p in top) / top_n
        avg_b = sum(p[2] for p in top) / top_n
        return _classify_rgb_channel(avg_r, avg_g, avg_b)
    except Exception:
        return ""


def _is_system_noise(line: str, color_ch: str) -> bool:
    """Return True if an unstructured line is WoW yellow system text or known system spam."""
    if color_ch == "SYSTEM":
        return True
    low = line.lower()
    for pat in _SYSTEM_NOISE_PATTERNS:
        if pat in low:
            return True
    return False


def _normalize_channel_label(raw_label: str) -> Tuple[str, str]:
    """Map raw bracketed label (e.g. '4. World', 'Guild', 'O', '世界') to (channel_key, clean_label)."""
    clean = raw_label.strip()
    m_num = re.match(r"^\d+\.\s*(.+)$", clean)
    if m_num:
        clean = m_num.group(1).strip()
    base = clean.split(" - ", 1)[0].strip()
    mapped = _CHANNEL_MAP.get(base.lower())
    if mapped:
        return mapped
    return ("CHANNEL", base or clean)


def group_ocr_boxes_to_messages(
    ocr_results: Sequence,
    img=None,
    min_score: float = 0.50,
) -> List[Tuple[str, str]]:
    """Group raw RapidOCR [box, text, score] items into logical (message_text, color_channel) pairs."""
    if not ocr_results:
        return []

    # (y_center, x_left, height, text, color_ch)
    items: List[Tuple[float, float, float, str, str]] = []
    for entry in ocr_results:
        if not entry or len(entry) < 3:
            continue
        box, text, score = entry[0], str(entry[1] or "").strip(), float(entry[2])
        if not text or score < min_score:
            continue
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        x_left = float(min(xs))
        y_center = float(sum(ys)) / len(ys)
        height = max(8.0, float(max(ys) - min(ys)))
        color_ch = detect_box_color_channel(img, box) if img is not None else ""
        items.append((y_center, x_left, height, text, color_ch))

    if not items:
        return []

    items.sort(key=lambda it: it[0])

    # Cluster into visual rows
    rows: List[List[Tuple[float, float, float, str, str]]] = []
    for it in items:
        y_c, _x_l, h, _t, _c = it
        placed = False
        for row in reversed(rows[-3:]):
            avg_y = sum(r[0] for r in row) / len(row)
            avg_h = sum(r[2] for r in row) / len(row)
            if abs(y_c - avg_y) <= max(avg_h, h) * 0.58:
                row.append(it)
                placed = True
                break
        if not placed:
            rows.append([it])

    # Build (y_center, height, line_text, dominant_color) per row
    # Prefer the RIGHTMOST non-empty color (message body) to avoid class-colored sender names (P1-01 Trap A)
    visual_rows: List[Tuple[float, float, str, str]] = []
    for row in rows:
        row.sort(key=lambda r: r[1])
        joined = " ".join(r[3] for r in row).strip()
        if not joined:
            continue
        avg_y = sum(r[0] for r in row) / len(row)
        avg_h = sum(r[2] for r in row) / len(row)
        dom_color = ""
        for r in reversed(row):
            if r[4]:
                dom_color = r[4]
                break
        visual_rows.append((avg_y, avg_h, joined, dom_color))

    # Merge wrapped continuation lines carefully
    merged: List[Tuple[str, str]] = []
    prev_y = 0.0
    prev_h = 14.0
    prev_color = ""

    for avg_y, avg_h, line, color_ch in visual_rows:
        y_gap = (avg_y - prev_y) if merged else 0.0
        sys_switch = bool(merged and (color_ch == "SYSTEM" or prev_color == "SYSTEM") and color_ch != prev_color)
        big_gap = bool(merged and y_gap > max(avg_h, prev_h) * 1.55)

        if not merged or _OCR_START_RE.match(line) or sys_switch or big_gap:
            merged.append((line, color_ch))
            prev_color = color_ch
        else:
            prev_text, prev_c = merged[-1]
            merged[-1] = (prev_text + " " + line, prev_c or color_ch)
        prev_y = avg_y
        prev_h = avg_h

    # Safety net: split any accidentally glued inline NPC/player speech
    final_msgs: List[Tuple[str, str]] = []
    for text, color_ch in merged:
        for p in _split_inline_speeches(text):
            if p:
                final_msgs.append((p, color_ch))

    return final_msgs


def _normalize_ocr_brackets(line: str) -> str:
    """Normalize full-width/Chinese brackets and collapse doubled OCR brackets like ']】' (P1-01 Trap C)."""
    s = _OPEN_BRACKET_RE.sub("[", line)
    s = _CLOSE_BRACKET_RE.sub("]", s)
    return s


def parse_ocr_chat_line(
    line: str,
    color_ch: str = "",
    area_id: str = "area_1",
    area_name: str = "",
    ignore_system: bool = True,
) -> Optional[ChatMessage]:
    """Convert an OCR'd WoW chat line + optional RGB color hint into a ChatMessage."""
    cleaned = _OPT_TS_RE.sub("", (line or "").strip()).strip()
    if len(cleaned) < 2:
        return None
    cleaned = _normalize_ocr_brackets(cleaned)
    ts = datetime.now().strftime("%m/%d %H:%M:%S")

    # 1. Direct speech FIRST: [Sender] yells/says/whispers: msg (never mis-parse "[Name]yells:" as channel!)
    m = _OCR_SPEECH_RE.match(cleaned)
    if m:
        raw_sender = m.group(1) if m.group(1) is not None else m.group(4)
        raw_verb = m.group(2) if m.group(2) is not None else m.group(5)
        raw_text = m.group(3) if m.group(3) is not None else m.group(6)
        sender = _clean_ocr_sender(raw_sender or "")
        verb = (raw_verb or "").lower()
        text = (raw_text or "").strip()
        if ignore_system and sender.lower() in _NPC_SENDER_BLACKLIST:
            return None
        if sender and text:
            if "yell" in verb or "喊" in verb or "grita" in verb or "외쳤" in verb:
                ch_key, label = "YELL", "Yell"
            elif "whisper" in verb or "悄" in verb or "susurra" in verb or "귓속말" in verb:
                ch_key, label = "WHISPER", "Whisper"
            else:
                ch_key, label = "SAY", "Say"
            return ChatMessage(
                timestamp=ts,
                channel_key=ch_key,
                channel_label=label,
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 2. [Channel] [Sender]: msg (explicit player chat -> NEVER discarded by Rogue yellow or "拍卖行"!)
    m = _OCR_BRACKET_RE.match(cleaned)
    if m:
        raw_lbl = m.group(1).strip()
        sender = _clean_ocr_sender(m.group(2))
        text = m.group(3).strip()
        low_s = sender.lower()
        if low_s in (
            "yell", "yells", "say", "says", "whisper", "whispers",
            "喊道", "说", "悄悄地说", "외쳤습니다", "말했습니다", "귓속말",
        ):
            real_sender = _clean_ocr_sender(raw_lbl)
            if ignore_system and real_sender.lower() in _NPC_SENDER_BLACKLIST:
                return None
            if "yell" in low_s or "喊" in low_s or "외쳤" in low_s:
                ch_key, ch_label = "YELL", "Yell"
            elif "whisper" in low_s or "悄" in low_s or "귓속말" in low_s:
                ch_key, ch_label = "WHISPER", "Whisper"
            else:
                ch_key, ch_label = "SAY", "Say"
            if real_sender and text:
                return ChatMessage(
                    timestamp=ts,
                    channel_key=ch_key,
                    channel_label=ch_label,
                    sender=real_sender,
                    text=text,
                    raw_line=cleaned,
                    area_id=area_id,
                    area_name=area_name,
                )
        if sender and text:
            ch_key, ch_label = _normalize_channel_label(raw_lbl)
            return ChatMessage(
                timestamp=ts,
                channel_key=ch_key,
                channel_label=ch_label,
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 3. "4. World [Sender]: msg" (OCR dropped opening '[')
    m = _OCR_NUM_CHAN_RE.match(cleaned)
    if m:
        raw_lbl = m.group(1).strip()
        sender = _clean_ocr_sender(m.group(2))
        text = m.group(3).strip()
        if sender and text:
            ch_key, ch_label = _normalize_channel_label(raw_lbl)
            return ChatMessage(
                timestamp=ts,
                channel_key=ch_key,
                channel_label=ch_label,
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 4. Unbracketed named channel: "Raid [Player]: msg", "Guild [Player]: msg" (P1-01 Trap C)
    m = _OCR_UNBRACKETED_CHAN_RE.match(cleaned)
    if m:
        raw_lbl = m.group(1).strip()
        sender = _clean_ocr_sender(m.group(2))
        text = m.group(3).strip()
        if sender and text:
            ch_key, ch_label = _normalize_channel_label(raw_lbl)
            return ChatMessage(
                timestamp=ts,
                channel_key=ch_key,
                channel_label=ch_label,
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 5. Outgoing whisper: "To [Sender]: msg" / "귓속말 대상 [Sender]: msg"
    m = _OCR_WHISPER_TO_RE.match(cleaned)
    if m:
        sender = _clean_ocr_sender(m.group(1))
        text = m.group(2).strip()
        if sender and text:
            return ChatMessage(
                timestamp=ts,
                channel_key="WHISPER",
                channel_label="Whisper",
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 6. Bracketed sender without explicit channel tag: "[Sender]: msg" -> infer channel from RGB color!
    m = _OCR_SENDER_COLON_RE.match(cleaned)
    if m:
        sender = _clean_ocr_sender(m.group(1))
        text = m.group(2).strip()
        if sender and text:
            if ignore_system and sender.lower() in _NPC_SENDER_BLACKLIST:
                return None
            ch_key, ch_label = _COLOR_TO_DEFAULT_LABEL.get(color_ch, ("CHANNEL", "World"))
            if ch_key == "SYSTEM":
                # Could be a Rogue's class-colored name on an unbracketed line; only drop if system noise
                if ignore_system and _is_system_noise(cleaned, ""):
                    return None
                ch_key, ch_label = "CHANNEL", "World"
            return ChatMessage(
                timestamp=ts,
                channel_key=ch_key,
                channel_label=ch_label,
                sender=sender,
                text=text,
                raw_line=cleaned,
                area_id=area_id,
                area_name=area_name,
            )

    # 7. Strict guard: do NOT emit unstructured non-chat screen text (Login screen, Explorer, System notices)
    return None


class OcrChatWatcher:
    """Real-time background screen OCR watcher supporting multiple named chat areas & Pixel Beacon."""

    def __init__(
        self,
        areas: Optional[List[Dict[str, object]]] = None,
        on_message: Optional[Callable[[ChatMessage], None]] = None,
        region: Optional[List[int]] = None,
        region_2: Optional[List[int]] = None,
        only_when_wow_active: bool = True,
        ignore_system_messages: bool = True,
        poll_interval: float = 0.45,
    ) -> None:
        self._on_message = on_message or (lambda _m: None)
        self._poll_interval = max(0.30, float(poll_interval))

        self._lock = threading.Lock()
        self._areas: Dict[str, Tuple[str, Optional[Tuple[int, int, int, int]]]] = {}
        self._areas_dirty: Set[str] = set()
        self._paused = False
        self._only_when_wow_active = bool(only_when_wow_active)
        self._ignore_system = bool(ignore_system_messages)
        self._waiting_for_wow = False
        self._beacon_synced = False

        self._engine = None
        self._engine_error: Optional[str] = None
        self._ready = False

        # Canonical dedup state per area_id:
        #   _canon_records[aid] = deque of [canon_norm, norm_sender, raid_tags_set, last_emitted_ts]
        #   _prev_frame_counts[aid] = { canon_key: visible_count_in_last_frame }
        self._canon_records: Dict[str, Deque[List[object]]] = {}
        self._prev_frame_counts: Dict[str, Dict[str, int]] = {}
        self._reemit_cooldown_sec: float = 3.0

        if areas is not None:
            self.set_areas(areas)
        else:
            legacy: List[Dict[str, object]] = []
            if region:
                legacy.append({"id": "area_1", "name": "Chat 1", "region": region})
            if region_2:
                legacy.append({"id": "area_2", "name": "Chat 2", "region": region_2})
            self.set_areas(legacy)

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _normalize_region(region: Optional[Sequence[int]]) -> Optional[Tuple[int, int, int, int]]:
        if not region or len(region) != 4:
            return None
        x1, y1, x2, y2 = (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
        if x2 - x1 < 40 or y2 - y1 < 20:
            return None
        return (x1, y1, x2, y2)

    def start(self) -> None:
        if not OCR_AVAILABLE:
            self._engine_error = "RapidOCR not installed"
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="OcrChatWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _ensure_area_buffers(self, area_id: str) -> None:
        if area_id not in self._canon_records:
            self._canon_records[area_id] = deque(maxlen=250)
        if area_id not in self._prev_frame_counts:
            self._prev_frame_counts[area_id] = {}

    def set_areas(self, areas: List[Dict[str, object]]) -> None:
        """Replace active named chat areas atomically (preserves dedup for unchanged regions)."""
        with self._lock:
            new_map: Dict[str, Tuple[str, Optional[Tuple[int, int, int, int]]]] = {}
            for item in areas:
                aid = str(item.get("id") or "").strip()
                if not aid:
                    continue
                aname = str(item.get("name") or aid).strip()
                reg = self._normalize_region(item.get("region"))  # type: ignore[arg-type]
                old = self._areas.get(aid)
                new_map[aid] = (aname, reg)
                self._ensure_area_buffers(aid)
                if old is None or old[1] != reg:
                    self._areas_dirty.add(aid)
                    self._canon_records[aid].clear()
                    self._prev_frame_counts[aid].clear()

            for old_id in list(self._areas.keys()):
                if old_id not in new_map:
                    self._canon_records.pop(old_id, None)
                    self._prev_frame_counts.pop(old_id, None)
            self._areas = new_map

    def set_region(self, region: Optional[Sequence[int]], area_id: str = "area_1", area_name: str = "") -> None:
        aid = str(area_id)
        with self._lock:
            old_name = self._areas[aid][0] if aid in self._areas else (area_name or aid)
            reg = self._normalize_region(region)
            self._areas[aid] = (area_name or old_name, reg)
            self._ensure_area_buffers(aid)
            self._areas_dirty.add(aid)
            self._canon_records[aid].clear()
            self._prev_frame_counts[aid].clear()

    def set_options(
        self,
        only_when_wow_active: Optional[bool] = None,
        ignore_system_messages: Optional[bool] = None,
    ) -> None:
        with self._lock:
            if only_when_wow_active is not None:
                self._only_when_wow_active = bool(only_when_wow_active)
            if ignore_system_messages is not None:
                self._ignore_system = bool(ignore_system_messages)

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)

    def is_live(self) -> bool:
        with self._lock:
            has_any = any(reg is not None for _, reg in self._areas.values())
            return OCR_AVAILABLE and has_any and self._engine_error is None

    def is_waiting_for_wow(self) -> bool:
        with self._lock:
            return self._waiting_for_wow

    def is_beacon_synced(self) -> bool:
        with self._lock:
            return self._beacon_synced

    def get_error(self) -> Optional[str]:
        with self._lock:
            return self._engine_error

    def _find_canonical_record(
        self, area_id: str, norm_sender: str, norm_text: str, raid_tags: Set[str]
    ) -> Optional[List[object]]:
        """Sender-scoped canonical matching (P1-02):
        - Requires same sender (exact or >= 0.75 similarity for 1-char OCR sender jitter).
        - Never merges distinct raid/dungeon tags (e.g. MC vs BWL).
        - Compares full text with tight threshold (>= 0.86), never using a 10-char prefix shortcut!
        """
        self._ensure_area_buffers(area_id)
        for rec in reversed(self._canon_records[area_id]):
            prev_norm = str(rec[0])
            prev_s = str(rec[1])
            prev_tags: Set[str] = rec[2]  # type: ignore[assignment]

            # Must match sender (prevents PlayerB's BWL ad from being suppressed by PlayerA's MC ad!)
            same_sender = (norm_sender == prev_s) or (
                bool(norm_sender)
                and bool(prev_s)
                and SequenceMatcher(None, norm_sender, prev_s).ratio() >= 0.75
            )
            if not same_sender:
                continue

            # Never merge messages mentioning different raid/dungeon tags
            if raid_tags and prev_tags and raid_tags != prev_tags:
                continue

            if norm_text == prev_norm:
                return rec
            if len(norm_text) >= 6 and len(prev_norm) >= 6:
                if SequenceMatcher(None, norm_text, prev_norm).ratio() >= 0.86:
                    return rec
        return None

    def _process_frame_messages(
        self, area_id: str, msgs: List[ChatMessage], now: Optional[float] = None
    ) -> List[ChatMessage]:
        """Filter a frame's OCR messages:
        - Allows urgent 1-char CJK/Hangul raid calls ('撤', '羊', '奶', '1').
        - NEVER repeats static lines sitting unchanged in the chat box.
        - DOES re-emit when a player posts the same ad/LFG again (count increases or scrolled off > cooldown).
        """
        self._ensure_area_buffers(area_id)
        ts_now = time.monotonic() if now is None else float(now)
        prev_counts = self._prev_frame_counts[area_id]
        frame_counts: Dict[str, int] = {}
        to_emit: List[ChatMessage] = []

        for msg in msgs:
            norm_text = _norm_for_dedup(msg.text)
            if not _is_meaningful_short_text(norm_text):
                continue
            norm_s = _norm_for_dedup(msg.sender)
            raid_tags = _extract_raid_tags(norm_text)
            rec = self._find_canonical_record(area_id, norm_s, norm_text, raid_tags)
            if rec is None:
                canon_key = f"{norm_s}:{norm_text}"
                rec = [norm_text, norm_s, raid_tags, ts_now, canon_key]
                self._canon_records[area_id].append(rec)
                frame_counts[canon_key] = 1
                to_emit.append(msg)
            else:
                canon_key = str(rec[4])
                new_count = frame_counts.get(canon_key, 0) + 1
                frame_counts[canon_key] = new_count
                old_count = prev_counts.get(canon_key, 0)
                last_emitted = float(rec[3])

                if new_count > old_count and old_count > 0:
                    rec[3] = ts_now
                    to_emit.append(msg)
                elif old_count == 0 and (ts_now - last_emitted) >= self._reemit_cooldown_sec:
                    rec[3] = ts_now
                    to_emit.append(msg)

        self._prev_frame_counts[area_id] = frame_counts
        return to_emit

    def _ensure_engine(self) -> bool:
        if self._engine is not None:
            return True
        try:
            # WoW chat is never rotated 180 deg -> disable angle classifier for faster CPU (P2-01)
            self._engine = RapidOCR(use_angle_cls=False)
            with self._lock:
                self._ready = True
            return True
        except Exception as exc:
            with self._lock:
                self._engine_error = str(exc)
            return False

    def scan_image(
        self,
        img,
        area_id: str = "area_1",
        area_name: str = "",
        ignore_system: Optional[bool] = None,
    ) -> List[ChatMessage]:
        """Run RapidOCR on a PIL Image and return parsed ChatMessages (also used in tests)."""
        if not self._ensure_engine():
            return []
        import numpy as np

        rgb_img = img.convert("RGB")
        arr = np.array(rgb_img)
        result, _elapse = self._engine(arr)
        grouped = group_ocr_boxes_to_messages(result or [], img=rgb_img)
        ign_sys = self._ignore_system if ignore_system is None else ignore_system

        msgs: List[ChatMessage] = []
        for line, color_ch in grouped:
            msg = parse_ocr_chat_line(
                line,
                color_ch=color_ch,
                area_id=area_id,
                area_name=area_name,
                ignore_system=ign_sys,
            )
            if msg is not None:
                msgs.append(msg)
        return msgs

    def _run_loop(self) -> None:
        prev_thumbs: Dict[str, Optional[object]] = {}
        last_beacon_state: Optional[Tuple[Tuple[int, int, int], ...]] = None
        beacon_had_initial_scan = False

        while not self._stop_event.is_set():
            with self._lock:
                areas_snap = dict(self._areas)
                paused = self._paused
                only_wow = self._only_when_wow_active
                ignore_sys = self._ignore_system
                for dirty_id in self._areas_dirty:
                    prev_thumbs.pop(dirty_id, None)
                    beacon_had_initial_scan = False
                self._areas_dirty.clear()

            active_areas = [(aid, aname, reg) for aid, (aname, reg) in areas_snap.items() if reg is not None]
            if paused or not active_areas:
                with self._lock:
                    self._waiting_for_wow = False
                    self._beacon_synced = False
                time.sleep(0.35)
                continue

            if only_wow and not is_wow_foreground_or_visible():
                with self._lock:
                    self._waiting_for_wow = True
                time.sleep(0.45)
                continue

            with self._lock:
                self._waiting_for_wow = False

            if not self._ensure_engine():
                time.sleep(2.0)
                continue

            # Check WoWChatTranslate addon's Live Pixel Beacon across ALL visible WoW clients
            beacon_ok, beacon_state = read_all_beacon_states()
            with self._lock:
                self._beacon_synced = beacon_ok

            if beacon_ok:
                if beacon_had_initial_scan and beacon_state == last_beacon_state:
                    time.sleep(0.20)
                    continue
                if beacon_had_initial_scan and beacon_state != last_beacon_state:
                    time.sleep(0.08)
                last_beacon_state = beacon_state
                beacon_had_initial_scan = True

            for aid, aname, region in active_areas:
                try:
                    img = ImageGrab.grab(bbox=region, all_screens=True)
                    # Localized strong-pixel thumbnail diff (NEW-P0-01):
                    # Catches short 1-char raid calls ('撤！', '1') that dilute below mean_diff < 1.6
                    # while still skipping completely static areas in 0.2ms!
                    thumb = img.convert("L").resize((120, 48))
                    if prev_thumbs.get(aid) is not None:
                        diff = ImageChops.difference(thumb, prev_thumbs[aid])
                        if diff.getbbox() is None:
                            continue
                        hist = diff.histogram()
                        strong_changed_px = sum(hist[24:])
                        min_strong = 3 if (beacon_ok and len(active_areas) == 1) else 8
                        if strong_changed_px < min_strong:
                            continue
                    prev_thumbs[aid] = thumb

                    msgs = self.scan_image(img, area_id=aid, area_name=aname, ignore_system=ignore_sys)
                    for msg in self._process_frame_messages(aid, msgs):
                        try:
                            self._on_message(msg)
                        except Exception:
                            pass
                except Exception:
                    pass

            time.sleep(0.20 if beacon_ok else self._poll_interval)
