"""WoW Classic Era 1.14.2 WoWChatLog.txt parser and background file tailer."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import time
from typing import Callable, Optional

# WoWChatLog.txt timestamp prefix: "12/20 15:11:29.123  <body...>"
_TIMESTAMP_RE = re.compile(r"^(\d{1,2}/\d{1,2}\s+\d{2}:\d{2}:\d{2}(?:\.\d{3})?)\s+(.*)$")

# Strip WoW 1.14.2 hyperlink & color escapes written raw into WoWChatLog.txt
# e.g. "|Hchannel:GUILD|h[Guild]|h Ishval: 你好" -> "[Guild] Ishval: 你好"
#      "|Hchannel:channel:4|h[4. World]|h User: LFM" -> "[4. World] User: LFM"
_WOW_COLOR_RE = re.compile(r"\|c[0-9A-Fa-f]{8}")
_WOW_HYPERLINK_RE = re.compile(r"\|H[^|]*\|h(.*?)\|h")
_WOW_TEXTURE_RE = re.compile(r"\|[TA][^|]*\|[ta]")

# Bracketed channel messages:
#   [4. World] Player: msg
#   [1. General - Orgrimmar] Player-Realm: msg
#   [Hardcore] Player: msg
#   [4. World] [Player]: msg
#   [Party Leader] Player-Realm: msg
_BRACKET_CHAN_RE = re.compile(r"^\[([^\]]+)\]\s+\[?([^\]:\r\n]+?)\]?:\s+(.+)$")

# Direct speech formats (EN + zhCN / koKR / esES client locales, F-08):
_SAY_RE = re.compile(r"^\[?([^:\]\r\n]+?)\]?(?:\s+says:|\s+dice:|\s+말했습니다:|说：)\s*(.+)$")
_YELL_RE = re.compile(r"^\[?([^:\]\r\n]+?)\]?(?:\s+yells:|\s+grita:|\s+외쳤습니다:|喊道：)\s*(.+)$")
_WHISPER_IN_RE = re.compile(r"^\[?([^:\]\r\n]+?)\]?(?:\s+whispers:|\s+susurra:|\s+귓속말:|悄悄地说：)\s*(.+)$")
_WHISPER_OUT_RE = re.compile(r"^(?:To\s+|Para\s+|发送给)\[?([^:\]\r\n]+?)\]?[:：]\s*(.+)$")

# Custom /me emote line (excludes system/loot/combat/login notices)
_EMOTE_RE = re.compile(r"^([A-Za-zÀ-ÿ\u4e00-\u9fff\uac00-\ud7a3][A-Za-zÀ-ÿ0-9_\-\u4e00-\u9fff\uac00-\ud7a3]{1,30})\s+(.+)$")
_SYSTEM_LINE_PREFIXES = (
    "you ", "your ", "chat is ", "chat logging", "logging ", "total time", "server ", "system ",
    "interface ", "loot:", "auction ", "friend ", "guild ", "party ", "raid ",
    "the next streak", "the streak ", "death counter:", "xp gain ", "has been added to your ",
    "你", "系统", "聊天记录", "玩家", "获得",
)

_NAMED_CHANNEL_MAP = {
    "party": "PARTY",
    "party leader": "PARTY",
    "party guide": "PARTY",
    "小队": "PARTY",
    "小队队长": "PARTY",
    "파티": "PARTY",
    "파티장": "PARTY",
    "grupo": "PARTY",
    "líder de grupo": "PARTY",
    "raid": "RAID",
    "raid leader": "RAID",
    "raid warning": "RAID",
    "battleground": "RAID",
    "battleground leader": "RAID",
    "instance": "RAID",
    "instance leader": "RAID",
    "团队": "RAID",
    "团队领袖": "RAID",
    "团队警报": "RAID",
    "战场": "RAID",
    "副本": "RAID",
    "공격대": "RAID",
    "공격대장": "RAID",
    "전장": "RAID",
    "banda": "RAID",
    "líder de banda": "RAID",
    "guild": "GUILD",
    "公会": "GUILD",
    "길드": "GUILD",
    "hermandad": "GUILD",
    "officer": "OFFICER",
    "官员": "OFFICER",
    "관리자": "OFFICER",
    "oficial": "OFFICER",
}


@dataclass(frozen=True)
class ChatMessage:
    """Parsed chat message from Live OCR or WoWChatLog.txt."""

    timestamp: str
    channel_key: str  # CHANNEL, SAY, YELL, PARTY, RAID, GUILD, WHISPER, OFFICER, EMOTE
    channel_label: str  # Display label (e.g. "World", "Guild", "Party", "Say")
    sender: str  # Realm-stripped player name
    text: str
    raw_line: str = ""
    area_id: str = "area_1"  # Dynamic named chat area ID
    area_name: str = ""  # Human-readable area name (e.g. "World", "Guild")


def strip_realm(sender: str) -> str:
    """Remove trailing `-Realm` suffix (including multi-word realms like `-Capybara Paradise`, F-08)."""
    cleaned = sender.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1].strip()
    return cleaned.split("-", 1)[0].strip()


def parse_chatlog_line(line: str) -> Optional[ChatMessage]:
    """Parse a single WoWChatLog.txt line into a ChatMessage, or None for non-chat lines."""
    if not line:
        return None
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return None

    ts_match = _TIMESTAMP_RE.match(raw)
    if not ts_match:
        return None

    timestamp = ts_match.group(1)
    body = ts_match.group(2).strip()
    if not body:
        return None

    # Normalize WoW 1.14.2 channel/player/item hyperlinks written directly into WoWChatLog.txt
    if "|" in body:
        body = _WOW_COLOR_RE.sub("", body)
        body = _WOW_HYPERLINK_RE.sub(r"\1", body)
        body = _WOW_TEXTURE_RE.sub("", body)
        body = body.replace("|r", "").strip()
        if not body:
            return None

    # 1. Bracketed channels ([4. World], [Party], [Raid], [Guild], [Officer], [Hardcore], etc.)
    m = _BRACKET_CHAN_RE.match(body)
    if m:
        label = m.group(1).strip()
        sender = strip_realm(m.group(2))
        text = m.group(3).strip()
        if not sender or not text:
            return None
        channel_key = _NAMED_CHANNEL_MAP.get(label.lower(), "CHANNEL")
        return ChatMessage(
            timestamp=timestamp,
            channel_key=channel_key,
            channel_label=label,
            sender=sender,
            text=text,
            raw_line=raw,
        )

    # 2. Outgoing whisper: "To Player: msg"
    m = _WHISPER_OUT_RE.match(body)
    if m:
        target = strip_realm(m.group(1))
        text = m.group(2).strip()
        if not target or not text:
            return None
        return ChatMessage(
            timestamp=timestamp,
            channel_key="WHISPER",
            channel_label="Whisper (To)",
            sender=target,
            text=text,
            raw_line=raw,
        )

    # 3. Incoming whisper: "Player whispers: msg"
    m = _WHISPER_IN_RE.match(body)
    if m:
        sender = strip_realm(m.group(1))
        text = m.group(2).strip()
        if not sender or not text:
            return None
        return ChatMessage(
            timestamp=timestamp,
            channel_key="WHISPER",
            channel_label="Whisper",
            sender=sender,
            text=text,
            raw_line=raw,
        )

    # 4. Say: "Player says: msg"
    m = _SAY_RE.match(body)
    if m:
        sender = strip_realm(m.group(1))
        text = m.group(2).strip()
        if not sender or not text:
            return None
        return ChatMessage(
            timestamp=timestamp,
            channel_key="SAY",
            channel_label="Say",
            sender=sender,
            text=text,
            raw_line=raw,
        )

    # 5. Yell: "Player yells: msg"
    m = _YELL_RE.match(body)
    if m:
        sender = strip_realm(m.group(1))
        text = m.group(2).strip()
        if not sender or not text:
            return None
        return ChatMessage(
            timestamp=timestamp,
            channel_key="YELL",
            channel_label="Yell",
            sender=sender,
            text=text,
            raw_line=raw,
        )

    # 6. Custom /me emote (excludes system/loot/combat/status lines, F-08)
    lower_body = body.lower()
    if not body.startswith("[") and not any(lower_body.startswith(p) for p in _SYSTEM_LINE_PREFIXES):
        # Skip system lines like "Player has come online.", "Player has gone offline.", "Player dies, ..."
        if not any(
            marker in lower_body
            for marker in (
                " has come online", " has gone offline", " receives loot", " receives item",
                " creates:", " dies,", " has joined ", " has left ", " is now ", " rolled ",
                "上线了", "下线了", "获得了物品", "制造了",
            )
        ):
            m = _EMOTE_RE.match(body)
            if m:
                sender = strip_realm(m.group(1))
                text = m.group(2).strip()
                if sender and text:
                    return ChatMessage(
                        timestamp=timestamp,
                        channel_key="EMOTE",
                        channel_label="Emote",
                        sender=sender,
                        text=text,
                        raw_line=raw,
                    )

    # All other lines (loot, XP, combat, online/offline status, system notices) are ignored
    return None


class ChatLogTailer:
    """Background daemon thread tailing WoWChatLog.txt with rotation/truncation handling."""

    def __init__(
        self,
        path: str,
        on_message: Callable[[ChatMessage], None],
        poll_interval: float = 0.15,
        start_at_eof: bool = True,
    ) -> None:
        self._on_message = on_message
        self._poll_interval = max(0.05, float(poll_interval))
        self._start_at_eof = bool(start_at_eof)

        self._lock = threading.Lock()
        self._path: str = path or ""
        self._path_changed = False
        self._file_found = False

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="ChatLogTailer",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def set_path(self, new_path: str) -> None:
        """Update the tailed file path safely at runtime."""
        with self._lock:
            cleaned = (new_path or "").strip()
            if cleaned != self._path:
                self._path = cleaned
                self._path_changed = True
                self._file_found = False

    def is_file_found(self) -> bool:
        with self._lock:
            return self._file_found

    def _run_loop(self) -> None:
        fh = None
        current_path = ""
        current_ino: Optional[int] = None
        current_pos = 0
        initial_seek_eof = self._start_at_eof

        try:
            while not self._stop_event.is_set():
                with self._lock:
                    target_path = self._path
                    changed = self._path_changed
                    self._path_changed = False

                if changed or target_path != current_path:
                    if fh is not None:
                        try:
                            fh.close()
                        except OSError:
                            pass
                        fh = None
                    current_path = target_path
                    current_ino = None
                    current_pos = 0
                    initial_seek_eof = self._start_at_eof

                if not current_path:
                    with self._lock:
                        self._file_found = False
                    time.sleep(self._poll_interval)
                    continue

                path_obj = Path(current_path)
                try:
                    st = path_obj.stat()
                except OSError:
                    with self._lock:
                        self._file_found = False
                    if fh is not None:
                        try:
                            fh.close()
                        except OSError:
                            pass
                        fh = None
                        current_ino = None
                        current_pos = 0
                    # If file didn't exist yet, read from byte 0 once it appears
                    initial_seek_eof = False
                    time.sleep(self._poll_interval)
                    continue

                with self._lock:
                    self._file_found = True

                # Open file if needed, or reopen on rotation (inode change)
                if fh is None or (current_ino is not None and st.st_ino != current_ino):
                    if fh is not None:
                        try:
                            fh.close()
                        except OSError:
                            pass
                    try:
                        fh = path_obj.open("r", encoding="utf-8", errors="replace")
                        current_ino = st.st_ino
                        if initial_seek_eof:
                            fh.seek(0, os.SEEK_END)
                            current_pos = fh.tell()
                        else:
                            fh.seek(0)
                            current_pos = 0
                        initial_seek_eof = False
                    except OSError:
                        fh = None
                        time.sleep(self._poll_interval)
                        continue

                # Handle file truncation (e.g. WoW cleared or rotated WoWChatLog.txt)
                if st.st_size < current_pos:
                    try:
                        fh.seek(0)
                        current_pos = 0
                    except OSError:
                        pass

                # Read any newly appended complete lines
                try:
                    while not self._stop_event.is_set():
                        line_start = fh.tell()
                        line = fh.readline()
                        if not line:
                            break
                        if not line.endswith("\n"):
                            # Partial line still being flushed by WoW; rewind and retry next tick
                            fh.seek(line_start)
                            break
                        current_pos = fh.tell()
                        msg = parse_chatlog_line(line)
                        if msg is not None:
                            try:
                                self._on_message(msg)
                            except Exception:
                                pass
                except OSError:
                    try:
                        fh.close()
                    except OSError:
                        pass
                    fh = None

                time.sleep(self._poll_interval)
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
