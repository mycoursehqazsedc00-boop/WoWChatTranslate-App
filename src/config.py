"""Configuration management and safe WoW SavedVariables parser."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from . import get_app_dir

VALID_LANGS: Tuple[str, ...] = ("en", "es", "ko", "zh")
VALID_MODES: Tuple[str, ...] = ("offline", "online", "both")

CHANNEL_ORDER: Tuple[str, ...] = (
    "CHANNEL",
    "SAY",
    "YELL",
    "PARTY",
    "RAID",
    "GUILD",
    "WHISPER",
    "OFFICER",
    "EMOTE",
)

PRIVATE_CHANNELS = frozenset({"WHISPER", "OFFICER"})

DEFAULT_CHANNELS: Dict[str, bool] = {
    "CHANNEL": True,
    "SAY": True,
    "YELL": True,
    "PARTY": True,
    "RAID": True,
    "GUILD": True,
    "WHISPER": False,
    "OFFICER": False,
    "EMOTE": False,
}


@dataclass
class AppConfig:
    """Local companion app settings (never stores chat history)."""

    wow_dir: str = ""
    chatlog_path: str = ""
    ocr_region: List[int] = field(default_factory=list)
    ocr_region_2: List[int] = field(default_factory=list)
    chat_areas: List[Dict[str, Any]] = field(
        default_factory=lambda: [{"id": "area_1", "name": "Chat 1", "region": []}]
    )
    active_profile: str = "Default"
    profiles: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    target_lang: str = "en"
    outgoing_lang: str = "zh"
    overlay_mode: bool = False
    transparent_bg: bool = False
    only_when_wow_active: bool = True
    ignore_system_messages: bool = True
    show_original: bool = True
    translate_items: bool = True
    translate_names: bool = True
    opacity: float = 0.88
    font_size: int = 10
    geometry: str = "640x440+40+40"
    max_lines: int = 150
    channels: Dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_CHANNELS))
    sync_savedvars: bool = True

    @staticmethod
    def _sanitize_region(val: Any) -> List[int]:
        if isinstance(val, list) and len(val) == 4:
            try:
                x1, y1, x2, y2 = [int(v) for v in val]
                return [x1, y1, x2, y2] if (x2 - x1 >= 40 and y2 - y1 >= 20) else []
            except (TypeError, ValueError):
                return []
        return []

    @classmethod
    def _sanitize_areas(
        cls,
        raw_areas: Any,
        legacy_r1: List[int],
        legacy_r2: List[int],
    ) -> List[Dict[str, Any]]:
        cleaned: List[Dict[str, Any]] = []
        seen_ids = set()
        if isinstance(raw_areas, list):
            for idx, item in enumerate(raw_areas[:8], start=1):
                if not isinstance(item, dict):
                    continue
                aid = str(item.get("id") or f"area_{idx}").strip()
                if not aid or aid in seen_ids or aid == "all":
                    aid = f"area_{idx}"
                    while aid in seen_ids:
                        idx += 1
                        aid = f"area_{idx}"
                seen_ids.add(aid)
                name = str(item.get("name") or f"Chat {len(cleaned) + 1}").strip()[:20]
                if not name:
                    name = f"Chat {len(cleaned) + 1}"
                reg = cls._sanitize_region(item.get("region", []))
                cleaned.append({"id": aid, "name": name, "region": reg})

        if not cleaned:
            cleaned.append({"id": "area_1", "name": "Chat 1", "region": list(legacy_r1)})
            if legacy_r2:
                cleaned.append({"id": "area_2", "name": "Chat 2", "region": list(legacy_r2)})
        return cleaned

    def sanitize(self) -> None:
        """Clamp and validate all fields to safe ranges."""
        if not isinstance(self.wow_dir, str):
            self.wow_dir = ""
        if not isinstance(self.chatlog_path, str):
            self.chatlog_path = ""
        self.ocr_region = self._sanitize_region(self.ocr_region)
        self.ocr_region_2 = self._sanitize_region(self.ocr_region_2)
        self.chat_areas = self._sanitize_areas(self.chat_areas, self.ocr_region, self.ocr_region_2)
        # Keep legacy fields mirrored to area 1 / area 2 for backward compatibility
        self.ocr_region = list(self.chat_areas[0]["region"]) if len(self.chat_areas) >= 1 else []
        self.ocr_region_2 = list(self.chat_areas[1]["region"]) if len(self.chat_areas) >= 2 else []

        if not isinstance(self.active_profile, str) or not self.active_profile.strip():
            self.active_profile = "Default"
        else:
            self.active_profile = self.active_profile.strip()[:32]
        if not isinstance(self.profiles, dict):
            self.profiles = {}
        else:
            valid_profiles: Dict[str, Dict[str, Any]] = {}
            for pname, pdata in self.profiles.items():
                if isinstance(pname, str) and pname.strip() and isinstance(pdata, dict):
                    valid_profiles[pname.strip()[:32]] = pdata
            self.profiles = valid_profiles

        if self.target_lang not in VALID_LANGS:
            self.target_lang = "en"
        if self.outgoing_lang not in VALID_LANGS:
            self.outgoing_lang = "zh"
        self.overlay_mode = bool(self.overlay_mode)
        self.transparent_bg = bool(self.transparent_bg)
        self.only_when_wow_active = bool(self.only_when_wow_active)
        self.ignore_system_messages = bool(self.ignore_system_messages)
        self.show_original = bool(self.show_original)
        self.translate_items = bool(self.translate_items)
        self.translate_names = bool(self.translate_names)
        try:
            self.opacity = max(0.35, min(1.0, float(self.opacity)))
        except (TypeError, ValueError):
            self.opacity = 0.88
        try:
            self.font_size = max(8, min(18, int(self.font_size)))
        except (TypeError, ValueError):
            self.font_size = 10
        if not isinstance(self.geometry, str) or not self.geometry:
            self.geometry = "580x380+40+40"
        else:
            m_geo = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", self.geometry.strip())
            if not m_geo:
                self.geometry = "580x380+40+40"
            else:
                gw, gh, gx, gy = int(m_geo.group(1)), int(m_geo.group(2)), int(m_geo.group(3)), int(m_geo.group(4))
                if gw < 300 or gh < 140 or gx < -12000 or gy < -12000 or gx > 12000 or gy > 12000:
                    self.geometry = "640x440+40+40"
        try:
            self.max_lines = max(20, min(1000, int(self.max_lines)))
        except (TypeError, ValueError):
            self.max_lines = 120
        self.sync_savedvars = bool(self.sync_savedvars)

        cleaned_channels = dict(DEFAULT_CHANNELS)
        if isinstance(self.channels, dict):
            for key in DEFAULT_CHANNELS:
                if key in self.channels:
                    cleaned_channels[key] = bool(self.channels[key])
        self.channels = cleaned_channels

    def get_effective_chatlog_path(self) -> str:
        """Return explicit chatlog_path, or auto-derive from wow_dir."""
        explicit = self.chatlog_path.strip()
        if explicit:
            return explicit
        base = self.wow_dir.strip()
        if not base:
            return ""
        candidate = Path(base) / "Logs" / "WoWChatLog.txt"
        if candidate.parent.exists():
            return str(candidate)
        # Support selecting the parent WoW folder that contains _classic_era_
        era_candidate = Path(base) / "_classic_era_" / "Logs" / "WoWChatLog.txt"
        if era_candidate.parent.exists():
            return str(era_candidate)
        return str(candidate)

    def snapshot_profile(self) -> Dict[str, Any]:
        """Return a JSON-serializable snapshot of all user layout/area/display settings."""
        self.sanitize()
        return {
            "chat_areas": [
                {"id": a["id"], "name": a["name"], "region": list(a["region"])}
                for a in self.chat_areas
            ],
            "target_lang": self.target_lang,
            "outgoing_lang": self.outgoing_lang,
            "overlay_mode": self.overlay_mode,
            "transparent_bg": self.transparent_bg,
            "only_when_wow_active": self.only_when_wow_active,
            "ignore_system_messages": self.ignore_system_messages,
            "show_original": self.show_original,
            "translate_items": self.translate_items,
            "translate_names": self.translate_names,
            "opacity": round(self.opacity, 3),
            "font_size": self.font_size,
            "geometry": self.geometry,
            "channels": dict(self.channels),
        }

    def save_profile(self, name: Optional[str] = None) -> str:
        """Save current setup into the named profile (or active_profile) and return its name."""
        pname = (name or self.active_profile or "Default").strip()[:32] or "Default"
        self.active_profile = pname
        self.profiles[pname] = self.snapshot_profile()
        return pname

    def load_profile(self, name: str) -> bool:
        """Apply a saved profile to the current config."""
        pdata = self.profiles.get(name)
        if not isinstance(pdata, dict):
            return False
        self.active_profile = name
        if "chat_areas" in pdata:
            self.chat_areas = self._sanitize_areas(pdata["chat_areas"], [], [])
        if "target_lang" in pdata:
            self.target_lang = pdata["target_lang"]
        if "outgoing_lang" in pdata:
            self.outgoing_lang = pdata["outgoing_lang"]
        if "overlay_mode" in pdata:
            self.overlay_mode = bool(pdata["overlay_mode"])
        if "transparent_bg" in pdata:
            self.transparent_bg = bool(pdata["transparent_bg"])
        if "only_when_wow_active" in pdata:
            self.only_when_wow_active = bool(pdata["only_when_wow_active"])
        if "ignore_system_messages" in pdata:
            self.ignore_system_messages = bool(pdata["ignore_system_messages"])
        if "show_original" in pdata:
            self.show_original = bool(pdata["show_original"])
        if "translate_items" in pdata:
            self.translate_items = bool(pdata["translate_items"])
        if "translate_names" in pdata:
            self.translate_names = bool(pdata["translate_names"])
        if "opacity" in pdata:
            self.opacity = pdata["opacity"]
        if "font_size" in pdata:
            self.font_size = pdata["font_size"]
        if "geometry" in pdata:
            self.geometry = pdata["geometry"]
        if isinstance(pdata.get("channels"), dict):
            self.channels = dict(pdata["channels"])
        self.sanitize()
        return True

    def delete_profile(self, name: str) -> bool:
        """Delete a saved profile by name."""
        if name in self.profiles:
            del self.profiles[name]
            if self.active_profile == name:
                self.active_profile = next(iter(self.profiles), "Default")
            return True
        return False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize configuration to a plain JSON-compatible dict."""
        self.sanitize()
        return {
            "wow_dir": self.wow_dir,
            "chatlog_path": self.chatlog_path,
            "ocr_region": list(self.ocr_region),
            "ocr_region_2": list(self.ocr_region_2),
            "chat_areas": [
                {"id": a["id"], "name": a["name"], "region": list(a["region"])}
                for a in self.chat_areas
            ],
            "active_profile": self.active_profile,
            "profiles": dict(self.profiles),
            "target_lang": self.target_lang,
            "outgoing_lang": self.outgoing_lang,
            "overlay_mode": self.overlay_mode,
            "transparent_bg": self.transparent_bg,
            "only_when_wow_active": self.only_when_wow_active,
            "ignore_system_messages": self.ignore_system_messages,
            "show_original": self.show_original,
            "translate_items": self.translate_items,
            "translate_names": self.translate_names,
            "opacity": round(self.opacity, 3),
            "font_size": self.font_size,
            "geometry": self.geometry,
            "max_lines": self.max_lines,
            "channels": dict(self.channels),
            "sync_savedvars": self.sync_savedvars,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AppConfig":
        """Create a sanitized AppConfig from a raw dictionary."""
        cfg = cls(
            wow_dir=data.get("wow_dir", ""),
            chatlog_path=data.get("chatlog_path", ""),
            ocr_region=data.get("ocr_region", []),
            ocr_region_2=data.get("ocr_region_2", []),
            chat_areas=data.get("chat_areas", []),
            active_profile=data.get("active_profile", "Default"),
            profiles=data.get("profiles", {}),
            target_lang=data.get("target_lang", "en"),
            outgoing_lang=data.get("outgoing_lang", "zh"),
            overlay_mode=data.get("overlay_mode", False),
            transparent_bg=data.get("transparent_bg", False),
            only_when_wow_active=data.get("only_when_wow_active", True),
            ignore_system_messages=data.get("ignore_system_messages", True),
            show_original=data.get("show_original", True),
            translate_items=data.get("translate_items", True),
            translate_names=data.get("translate_names", True),
            opacity=data.get("opacity", 0.88),
            font_size=data.get("font_size", 10),
            geometry=data.get("geometry", "640x440+40+40"),
            max_lines=data.get("max_lines", 150),
            channels=data.get("channels", dict(DEFAULT_CHANNELS)),
            sync_savedvars=data.get("sync_savedvars", True),
        )
        cfg.sanitize()
        return cfg


def get_config_path() -> Path:
    """Return the default path to config.json."""
    return get_app_dir() / "config.json"


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Load config.json from disk, falling back to defaults on missing or invalid JSON."""
    target = Path(path) if path is not None else get_config_path()
    if not target.is_file():
        cfg = AppConfig()
        cfg.sanitize()
        return cfg
    try:
        with target.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            return AppConfig.from_dict(raw)
    except (OSError, ValueError, TypeError):
        pass
    cfg = AppConfig()
    cfg.sanitize()
    return cfg


def save_config(config: AppConfig, path: Optional[Path] = None) -> bool:
    """Atomically save config.json to disk."""
    target = Path(path) if path is not None else get_config_path()
    payload = config.to_dict()
    tmp_path = target.with_suffix(".json.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, target)
        return True
    except OSError:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False


# ---------------------------------------------------------------------------
# Safe Lua SavedVariables Parser (No exec / eval)
# ---------------------------------------------------------------------------

class _LuaTableParser:
    """Minimal safe recursive-descent parser for WoW SavedVariables Lua tables."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0

    def _skip_ws_and_comments(self) -> None:
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif ch == "-" and self.pos + 1 < self.n and self.text[self.pos + 1] == "-":
                # Line comment
                nl = self.text.find("\n", self.pos + 2)
                if nl == -1:
                    self.pos = self.n
                else:
                    self.pos = nl + 1
            else:
                break

    def _parse_string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 1
                if self.pos >= self.n:
                    break
                esc = self.text[self.pos]
                if esc == "n":
                    out.append("\n")
                elif esc == "r":
                    out.append("\r")
                elif esc == "t":
                    out.append("\t")
                elif esc in ('"', "'", "\\"):
                    out.append(esc)
                else:
                    out.append(esc)
                self.pos += 1
            elif ch == quote:
                self.pos += 1
                break
            else:
                out.append(ch)
                self.pos += 1
        return "".join(out)

    def _parse_ident_or_literal(self) -> Any:
        start = self.pos
        while self.pos < self.n and (self.text[self.pos].isalnum() or self.text[self.pos] in "_.-+"):
            self.pos += 1
        token = self.text[start:self.pos]
        if token == "true":
            return True
        if token == "false":
            return False
        if token == "nil":
            return None
        try:
            if "." in token:
                return float(token)
            return int(token)
        except ValueError:
            return token

    def _parse_value(self) -> Any:
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return None
        ch = self.text[self.pos]
        if ch == "{":
            return self._parse_table()
        if ch in ('"', "'"):
            return self._parse_string()
        return self._parse_ident_or_literal()

    def _parse_table(self) -> Dict[Any, Any]:
        result: Dict[Any, Any] = {}
        if self.pos >= self.n or self.text[self.pos] != "{":
            return result
        self.pos += 1
        array_index = 1

        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                break
            ch = self.text[self.pos]
            if ch == "}":
                self.pos += 1
                break
            if ch in (",", ";"):
                self.pos += 1
                continue

            key: Any = None
            if ch == "[":
                self.pos += 1
                self._skip_ws_and_comments()
                key = self._parse_value()
                self._skip_ws_and_comments()
                if self.pos < self.n and self.text[self.pos] == "]":
                    self.pos += 1
                self._skip_ws_and_comments()
                if self.pos < self.n and self.text[self.pos] == "=":
                    self.pos += 1
                value = self._parse_value()
                if key is not None:
                    result[key] = value
            else:
                saved = self.pos
                token = self._parse_value()
                self._skip_ws_and_comments()
                if self.pos < self.n and self.text[self.pos] == "=":
                    self.pos += 1
                    value = self._parse_value()
                    if token is not None:
                        result[token] = value
                else:
                    # Positional array entry
                    if self.pos == saved:
                        self.pos += 1
                    else:
                        result[array_index] = token
                        array_index += 1
        return result

    def parse_assignment(self, var_name: str) -> Optional[Dict[Any, Any]]:
        """Locate `<var_name> = { ... }` and parse its table value."""
        idx = self.text.find(var_name)
        while idx != -1:
            before_ok = idx == 0 or not (self.text[idx - 1].isalnum() or self.text[idx - 1] == "_")
            after_pos = idx + len(var_name)
            after_ok = after_pos >= self.n or not (self.text[after_pos].isalnum() or self.text[after_pos] == "_")
            if before_ok and after_ok:
                self.pos = after_pos
                self._skip_ws_and_comments()
                if self.pos < self.n and self.text[self.pos] == "=":
                    self.pos += 1
                    val = self._parse_value()
                    if isinstance(val, dict):
                        return val
            idx = self.text.find(var_name, idx + len(var_name))
        return None


def parse_savedvars(path: str | Path) -> Optional[Dict[str, Any]]:
    """Safely parse WoWChatTranslateDB from a SavedVariables Lua file.

    Extracts only the fields shared with the companion app:
    `enabled`, `mode`, `targetLang`, `translateItems`, and `channels`.
    """
    file_path = Path(path)
    if not file_path.is_file():
        return None
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    parser = _LuaTableParser(content)
    table = parser.parse_assignment("WoWChatTranslateDB")
    if not isinstance(table, dict):
        return None

    extracted: Dict[str, Any] = {}
    if isinstance(table.get("enabled"), bool):
        extracted["enabled"] = table["enabled"]
    if isinstance(table.get("mode"), str) and table["mode"] in VALID_MODES:
        extracted["mode"] = table["mode"]
    if isinstance(table.get("targetLang"), str) and table["targetLang"] in VALID_LANGS:
        extracted["targetLang"] = table["targetLang"]
    if isinstance(table.get("translateItems"), bool):
        extracted["translateItems"] = table["translateItems"]

    return extracted if extracted else None


def find_latest_savedvars(wow_dir: str | Path) -> Optional[Path]:
    """Find the most recently modified WoWChatTranslate.lua SavedVariables file."""
    base_str = str(wow_dir).strip()
    if not base_str:
        return None
    base = Path(base_str)

    search_roots = [base / "WTF" / "Account"]
    era_root = base / "_classic_era_" / "WTF" / "Account"
    if era_root.is_dir():
        search_roots.append(era_root)

    latest_path: Optional[Path] = None
    latest_mtime = -1.0

    for root in search_roots:
        if not root.is_dir():
            continue
        try:
            for account_entry in root.iterdir():
                if not account_entry.is_dir():
                    continue
                sv_file = account_entry / "SavedVariables" / "WoWChatTranslate.lua"
                if sv_file.is_file():
                    mtime = sv_file.stat().st_mtime
                    if mtime > latest_mtime:
                        latest_mtime = mtime
                        latest_path = sv_file
        except OSError:
            continue

    return latest_path


class SavedVarsWatcher:
    """Polls SavedVariables mtime so `/reload` in WoW updates companion settings."""

    def __init__(self) -> None:
        self._last_path: Optional[Path] = None
        self._last_mtime: float = -1.0

    def reset(self) -> None:
        self._last_path = None
        self._last_mtime = -1.0

    def poll(self, wow_dir: str) -> Optional[Dict[str, Any]]:
        """Return parsed SavedVariables dict only when the file changes on disk."""
        sv_path = find_latest_savedvars(wow_dir)
        if sv_path is None:
            return None
        try:
            mtime = sv_path.stat().st_mtime
        except OSError:
            return None

        if self._last_path == sv_path and mtime == self._last_mtime:
            return None

        parsed = parse_savedvars(sv_path)
        if parsed is not None:
            self._last_path = sv_path
            self._last_mtime = mtime
        return parsed
