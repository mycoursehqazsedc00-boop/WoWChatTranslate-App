"""Glossary engine, language detection, item pivot, and URL placeholder protection."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from . import get_resource_path

_URL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|discord\.gg/\S+|discord\.com/invite/\S+)",
    re.IGNORECASE,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u3131-\u318e]")
_SPANISH_ACCENT_RE = re.compile(r"[áéíóúüñÁÉÍÓÚÜÑ¡¿]")

# WoW markup cleanup for plain-text translation (F-05)
_WOW_LINK_COLORED_RE = re.compile(r"\|c[0-9A-Fa-f]{8}\|H[^|]+\|h(\[[^\]]*\]|[^|]+)\|h\|r")
_WOW_LINK_PLAIN_RE = re.compile(r"\|H[^|]+\|h(\[[^\]]*\]|[^|]+)\|h")
_WOW_TEXTURE_RE = re.compile(r"\|[TA][^|]*\|[ta]")
_WOW_COLOR_RE = re.compile(r"\|c[0-9A-Fa-f]{8}|\|r")

# Strictly Spanish WoW / chat keywords (synced with Lua Matcher.lua, F-06)
_SPANISH_KEYWORDS_RE = re.compile(
    r"(?<![A-Za-zÀ-ÿ0-9])("
    r"busco|se\s+busca|falta|faltan|vendo|compro|hermandad|mazmorra|mazmorras|"
    r"tanque|sanador|curador|curandero|hechicero|cazador|guerrero|picaro|pícaro|"
    r"brujo|chaman|chamán|sacerdote|druida|paladin|paladín|mago|susurrame|susúrrame|"
    r"invocar|necesito|alguien|somos|buenas|buenos|estoy|tengo|quiero|puedo|"
    r"para\s+ir|grupo\s+para|banda\s+para|subasta|sin\s+mana|sin\s+maná|"
    r"vamos|gracias|ayuda|nivel|oro"
    r")(?![A-Za-zÀ-ÿ0-9])",
    re.IGNORECASE,
)

_ENGLISH_HINTS_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"lfm|lfg|lf1m|lf2m|lf3m|wts|wtb|wtt|need|pst|pls|please|tank|healer|"
    r"mage|warlock|priest|rogue|hunter|warrior|shaman|druid|paladin"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Pure-ASCII shorthands exclusive to Chinese Classic/Turtle WoW servers (F-06)
_CN_ASCII_SHORTHAND_RE = re.compile(
    r"(?<![A-Za-z0-9=])("
    r"4=1t?|3=2|2=3|1=4|4=1n|4=1d|fq|fz|cjq|nd|nq|ns|dz|lr|fs|kbz|zst|"
    r"3q|886|233|666|gzs|klz|stsm|zug|taq"
    r")(?![A-Za-z0-9=])",
    re.IGNORECASE,
)

# Allowed CJK prefix characters immediately before a 1-char WoW role/currency token (F-03)
_CJK_SINGLE_ALLOWED_LEFT = frozenset("来缺差求要和与带找招别全")


# Full-width ASCII normalization table (e.g. ４＝１Ｔ -> 4=1T, ６０Ｙ -> 60Y)
_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ＝＋／",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz=+/",
)

# Chinese WoW currency & LFM slot preprocessors (matching WoWTranslate 1.12 quality)
_CN_CURRENCY_SILVER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*[Yy](?![A-Za-z0-9])")
_CN_CURRENCY_GOLD_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*[Gg](?![A-Za-z0-9])")
_CN_CURRENCY_COPPER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+)\s*[Tt](?=[/个组])")
_CN_LFM_SLOT_ROLE_RE = re.compile(
    r"(?<![A-Za-z0-9=])(\d{1,2})\s*=\s*(\d{1,2})\s*([TtNnHhDd]{1,3})(?![A-Za-z0-9])"
)
_CN_LFM_SLOT_PLAIN_RE = re.compile(r"(?<![A-Za-z0-9=])(\d{1,2})\s*=\s*(\d{1,2})(?![A-Za-z0-9=])")

_ROLE_LABELS = {
    "en": {"t": "Tank", "n": "Healer", "h": "Healer", "d": "DPS"},
    "es": {"t": "Tanque", "n": "Sanador", "h": "Sanador", "d": "DPS"},
    "ko": {"t": "탱커", "n": "힐러", "h": "힐러", "d": "딜러"},
}


def preprocess_cn_patterns(text: str, target_lang: str) -> str:
    """Normalize full-width ASCII, CN currency (60Y->60s, 1.2G->1.2g), and X=Y LFM slots."""
    s = text.translate(_FULLWIDTH_TRANS)
    if target_lang == "zh":
        return s

    # Currency: 60Y -> 60s (silver), 1.2G -> 1.2g (gold), 50T/个 -> 50c/个 (copper)
    s = _CN_CURRENCY_SILVER_RE.sub(r"\1s", s)
    s = _CN_CURRENCY_GOLD_RE.sub(r"\1g", s)
    s = _CN_CURRENCY_COPPER_RE.sub(r"\1c", s)

    role_map = _ROLE_LABELS.get(target_lang, _ROLE_LABELS["en"])

    def _fmt_slot_role(m: re.Match) -> str:
        cur, need, roles_raw = int(m.group(1)), int(m.group(2)), m.group(3).lower()
        if not (1 <= cur <= 39 and 1 <= need <= 39):
            return m.group(0)
        roles: List[str] = []
        for ch in roles_raw:
            lbl = role_map.get(ch)
            if lbl and lbl not in roles:
                roles.append(lbl)
        role_str = "/".join(roles)
        if target_lang == "es":
            return f"Faltan {need} {role_str}"
        if target_lang == "ko":
            return f"{need}명 구함 ({role_str})"
        return f"LF{need}M {role_str}"

    def _fmt_slot_plain(m: re.Match) -> str:
        cur, need = int(m.group(1)), int(m.group(2))
        if not (1 <= cur <= 39 and 1 <= need <= 39):
            return m.group(0)
        if target_lang == "es":
            return f"Faltan {need}"
        if target_lang == "ko":
            return f"{need}명 구함"
        return f"LF{need}M"

    s = _CN_LFM_SLOT_ROLE_RE.sub(_fmt_slot_role, s)
    s = _CN_LFM_SLOT_PLAIN_RE.sub(_fmt_slot_plain, s)
    return s


def strip_wow_markup(text: str) -> str:
    """Convert raw WoW hyperlink/color/texture markup into clean readable text (F-05)."""
    if "|" not in text:
        return text
    s = _WOW_LINK_COLORED_RE.sub(r"\1", text)
    s = _WOW_LINK_PLAIN_RE.sub(r"\1", s)
    s = _WOW_TEXTURE_RE.sub("", s)
    s = _WOW_COLOR_RE.sub("", s)
    return s

# Placeholder restoration regex:
# Tolerates:
#   - Case changes: Http://gl.wt/1, HTTP://GL.WT/1
#   - Inserted spaces: http:// gl.wt / 1, http: //gl.wt/ 1
#   - Dropped protocol: gl.wt/1, gl.wt / 1
#   - Inverted noun: http://gl.wt/Team 3, http://gl.wt/group 2
_PLACEHOLDER_RESTORE_RE = re.compile(
    r"(?:https?\s*:\s*/\s*/\s*)?gl\s*\.\s*wt\s*/\s*(?:([^\s\d/.,!?;:()\[\]]+)\s+)?(\d+)",
    re.IGNORECASE,
)

_PLACEHOLDER_TOKEN_RE = re.compile(r"http://gl\.wt/\d+", re.IGNORECASE)
_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ]{2,}")


def _is_ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _is_hangul(ch: str) -> bool:
    code = ord(ch)
    return (0xAC00 <= code <= 0xD7A3) or (0x3131 <= code <= 0x318E)


def _is_latin_word_char(ch: str) -> bool:
    if ch.isdigit():
        return True
    if ch.isalpha() and not _is_hangul(ch) and not (0x4E00 <= ord(ch) <= 0x9FFF):
        return True
    return False


class PreparedTranslation(NamedTuple):
    """Result of glossary preprocessing before optional remote translation."""

    direct_text: str
    protected_text: str
    placeholders: Dict[int, str]
    needs_remote: bool
    matched_count: int


def detect_source_lang(text: str, target_lang: str = "en") -> str:
    """Detect the dominant source language of a chat line (`zh`, `ko`, `es`, or `en`)."""
    if not text:
        return target_lang
    stripped = _URL_RE.sub(" ", strip_wow_markup(text))
    if _CJK_RE.search(stripped):
        return "zh"
    if _HANGUL_RE.search(stripped):
        return "ko"
    if _SPANISH_ACCENT_RE.search(stripped):
        return "es"
    es_hits = len(_SPANISH_KEYWORDS_RE.findall(stripped))
    en_hits = len(_ENGLISH_HINTS_RE.findall(stripped))
    if es_hits > 0 and es_hits >= en_hits:
        return "es"
    if target_lang != "zh" and _CN_ASCII_SHORTHAND_RE.search(stripped):
        return "zh"
    return "en"


class GlossaryEngine:
    """Fast prefix-bucket glossary engine with CN item pivot and placeholder protection."""

    def __init__(
        self,
        glossary_path: Optional[Path] = None,
        items_path: Optional[Path] = None,
        names_path: Optional[Path] = None,
    ) -> None:
        self.glossary_path = Path(glossary_path) if glossary_path else get_resource_path("data/glossary.json")
        self.items_path = Path(items_path) if items_path else get_resource_path("data/items_zh_en.json")
        self.names_path = Path(names_path) if names_path else get_resource_path("data/names.json")

        # table_name -> {lead_char_lower: [(key, key_lower, replacement, is_ascii_key), ...]}
        self._buckets: Dict[str, Dict[str, List[Tuple[str, str, str, bool]]]] = {}
        self._raw_tables: Dict[str, Dict[str, str]] = {}
        self._item_buckets: Dict[str, List[Tuple[str, str, str]]] = {}
        self._name_zh_compounds: Dict[str, List[Tuple[str, str]]] = {}
        self._name_zh_chars: Dict[str, str] = {}
        self._name_ko_morphemes: Dict[str, List[Tuple[str, str]]] = {}
        self._ko_particles_1: Set[str] = set()
        self._ko_particles_2: Set[str] = set()

        self._load_data()

    def _build_pivot_table(self, first_dir: str, second_dir: str) -> Optional[Dict[str, str]]:
        """Build a zero-storage runtime pivot table (ko->en->es or es->en->ko, F-09)."""
        t1 = self._raw_tables.get(first_dir)
        t2 = self._raw_tables.get(second_dir)
        if not t1 or not t2:
            return None
        second_lower: Dict[str, str] = {}
        for k, v in t2.items():
            kl = k.lower()
            if kl not in second_lower:
                second_lower[kl] = v
        pivoted: Dict[str, str] = {}
        for k, mid in t1.items():
            mapped = second_lower.get(mid.lower())
            if mapped:
                pivoted[k] = mapped
        return pivoted

    def _load_data(self) -> None:
        if self.glossary_path.is_file():
            with self.glossary_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            self._ko_particles_1 = set(data.get("ko_particles_1", []))
            self._ko_particles_2 = set(data.get("ko_particles_2", []))
            tables = data.get("tables", {})
            for table_name, mapping in tables.items():
                if not isinstance(mapping, dict):
                    continue
                self._raw_tables[table_name] = mapping
                self._buckets[table_name] = self._build_table_buckets(table_name, mapping)

            # Build runtime KO <-> ES pivot tables if not explicitly present (F-09)
            for pivot_name, d1, d2 in (("ko_es", "ko_en", "en_es"), ("es_ko", "es_en", "en_ko")):
                if pivot_name not in self._buckets:
                    pivoted = self._build_pivot_table(d1, d2)
                    if pivoted:
                        self._raw_tables[pivot_name] = pivoted
                        self._buckets[pivot_name] = self._build_table_buckets(pivot_name, pivoted)

        if self.items_path.is_file():
            with self.items_path.open("r", encoding="utf-8") as fh:
                items = json.load(fh)
            if isinstance(items, dict):
                self._item_buckets = self._build_item_buckets(items)

        if self.names_path.is_file():
            with self.names_path.open("r", encoding="utf-8") as fh:
                names = json.load(fh)
            if isinstance(names, dict):
                zh_comp = names.get("zh_compounds", {})
                for k, v in zh_comp.items():
                    if k and v:
                        self._name_zh_compounds.setdefault(k[0], []).append((k, v))
                for entries in self._name_zh_compounds.values():
                    entries.sort(key=lambda it: (-len(it[0]), it[0]))
                self._name_zh_chars = dict(names.get("zh_chars", {}))
                ko_morph = names.get("ko_morphemes", {})
                for k, v in ko_morph.items():
                    if k and v:
                        self._name_ko_morphemes.setdefault(k[0], []).append((k, v))
                for entries in self._name_ko_morphemes.values():
                    entries.sort(key=lambda it: (-len(it[0]), it[0]))

    def translate_proper_name(self, name: str) -> Tuple[str, bool]:
        """Translate a CJK/Hangul player name into readable English using offline morphemes."""
        if not name:
            return name, False
        has_cjk = bool(_CJK_RE.search(name))
        has_ko = bool(_HANGUL_RE.search(name))
        if not has_cjk and not has_ko:
            return name, False

        parts: List[str] = []
        changed = False
        i = 0
        n = len(name)
        while i < n:
            ch = name[i]
            matched = False
            if has_cjk and "\u4e00" <= ch <= "\u9fff":
                for key, val in self._name_zh_compounds.get(ch, ()):
                    end = i + len(key)
                    if end <= n and name[i:end] == key:
                        parts.append(val)
                        i = end
                        changed = True
                        matched = True
                        break
                if not matched and ch in self._name_zh_chars:
                    parts.append(self._name_zh_chars[ch])
                    i += 1
                    changed = True
                    matched = True
            elif has_ko and _is_hangul(ch):
                for key, val in self._name_ko_morphemes.get(ch, ()):
                    end = i + len(key)
                    if end <= n and name[i:end] == key:
                        parts.append(val)
                        i = end
                        changed = True
                        matched = True
                        break
            if not matched:
                parts.append(ch)
                i += 1

        if not changed:
            return name, False
        out = " ".join(p.strip() for p in parts if p.strip())
        out = re.sub(r"\s+", " ", out).strip()
        return out, True

    @staticmethod
    def _build_table_buckets(
        table_name: str, mapping: Dict[str, str]
    ) -> Dict[str, List[Tuple[str, str, str, bool]]]:
        buckets: Dict[str, List[Tuple[str, str, str, bool]]] = {}
        for key, value in mapping.items():
            if not key or not value:
                continue
            is_ascii = key.isascii()
            key_lower = key.lower()
            # Always index by lowercased lead character so mixed ASCII+CJK/Hangul keys
            # like "M我", "DM贡品", "KLZ下", "GDKP 경매" are 100% reachable (F-01).
            lead = key_lower[0]
            buckets.setdefault(lead, []).append((key, key_lower, value, is_ascii))

        for entries in buckets.values():
            # Longest keys first; exact-case keys sorted deterministically
            entries.sort(key=lambda item: (-len(item[0]), item[0]))
        return buckets

    @staticmethod
    def _build_item_buckets(items: Dict[str, str]) -> Dict[str, List[Tuple[str, str, str]]]:
        buckets: Dict[str, List[Tuple[str, str, str]]] = {}
        for key, value in items.items():
            if not key or not value:
                continue
            key_lower = key.lower()
            buckets.setdefault(key_lower[0], []).append((key, key_lower, value))
        for entries in buckets.values():
            entries.sort(key=lambda item: (-len(item[0]), item[0]))
        return buckets

    @staticmethod
    def _find_url_spans(text: str) -> List[Tuple[int, int]]:
        return [(m.start(), m.end()) for m in _URL_RE.finditer(text)]

    @staticmethod
    def _overlaps_spans(start: int, end: int, spans: List[Tuple[int, int]]) -> bool:
        for s, e in spans:
            if start < e and end > s:
                return True
        return False

    def _check_boundary(self, text: str, start: int, end: int, key: str, source_lang: str) -> bool:
        first_ch = key[0]
        last_ch = key[-1]
        prev_ch = text[start - 1] if start > 0 else ""
        next_ch = text[end] if end < len(text) else ""

        if source_lang == "zh":
            if len(key) == 1 and ("\u4e00" <= first_ch <= "\u9fff"):
                if next_ch and ("\u4e00" <= next_ch <= "\u9fff"):
                    return False
                if prev_ch and ("\u4e00" <= prev_ch <= "\u9fff") and prev_ch not in _CJK_SINGLE_ALLOWED_LEFT:
                    return False
                return True
            if _is_ascii_alnum(first_ch) and prev_ch and _is_ascii_alnum(prev_ch):
                return False
            if _is_ascii_alnum(last_ch) and next_ch and _is_ascii_alnum(next_ch):
                return False
            return True

        if source_lang == "ko":
            if _is_hangul(first_ch) and prev_ch and _is_hangul(prev_ch):
                return False
            if _is_ascii_alnum(first_ch) and prev_ch and _is_ascii_alnum(prev_ch):
                return False
            if _is_ascii_alnum(last_ch) and next_ch and _is_ascii_alnum(next_ch):
                return False
            if _is_hangul(last_ch) and next_ch and _is_hangul(next_ch):
                # Allow 2-char Korean particle followed by non-Hangul or end of string
                if end + 2 <= len(text) and text[end : end + 2] in self._ko_particles_2:
                    after_p2 = text[end + 2] if end + 2 < len(text) else ""
                    if not after_p2 or not _is_hangul(after_p2):
                        return True
                # Allow 1-char Korean particle (or stacked 1+1 particle like 님들, 님도, 님이 — F-07)
                if text[end : end + 1] in self._ko_particles_1:
                    after_p1 = text[end + 1] if end + 1 < len(text) else ""
                    if not after_p1 or not _is_hangul(after_p1):
                        return True
                    if after_p1 in self._ko_particles_1:
                        after_p1_2 = text[end + 2] if end + 2 < len(text) else ""
                        if not after_p1_2 or not _is_hangul(after_p1_2):
                            return True
                return False
            return True

        # EN / ES Latin word boundaries
        if _is_latin_word_char(first_ch) and prev_ch and _is_latin_word_char(prev_ch):
            return False
        if _is_latin_word_char(last_ch) and next_ch and _is_latin_word_char(next_ch):
            return False
        return True

    def _match_glossary_at(
        self,
        text: str,
        text_lower: str,
        pos: int,
        source_lang: str,
        buckets: Dict[str, List[Tuple[str, str, str, bool]]],
    ) -> Optional[Tuple[int, str]]:
        candidates = buckets.get(text_lower[pos], [])
        if not candidates:
            return None

        text_len = len(text)
        for key, key_lower, replacement, _is_ascii in candidates:
            klen = len(key)
            end = pos + klen
            if end > text_len:
                continue
            if text_lower[pos:end] != key_lower:
                continue
            if self._check_boundary(text, pos, end, key, source_lang):
                return (klen, replacement)
        return None

    def _match_item_at(self, text_lower: str, pos: int, target_lang: str) -> Optional[Tuple[int, str]]:
        candidates = self._item_buckets.get(text_lower[pos])
        if not candidates:
            return None
        text_len = len(text_lower)
        en_to_target = self._raw_tables.get(f"en_{target_lang}") if target_lang != "en" else None
        for key, key_lower, en_name in candidates:
            klen = len(key)
            end = pos + klen
            if end <= text_len and text_lower[pos:end] == key_lower:
                if en_to_target and en_name in en_to_target:
                    return (klen, en_to_target[en_name])
                return (klen, en_name)
        return None

    @staticmethod
    def _needs_space_between(left: str, right: str) -> bool:
        if not left or not right:
            return False
        lch = left[-1]
        rch = right[0]
        if lch.isspace() or rch.isspace():
            return False
        if lch in "([{/+-=:" or rch in ")]},.!?;:/+-=:":
            return False
        # Add spacing when joining Latin/ASCII tokens directly (e.g. "Molten Core" + "LF Healer")
        if (_is_latin_word_char(lch) or lch == "%") and _is_latin_word_char(rch):
            return True
        return False

    @staticmethod
    def _check_needs_remote(protected_text: str, source_lang: str, target_lang: str) -> bool:
        if source_lang == target_lang:
            return False
        residual = _PLACEHOLDER_TOKEN_RE.sub(" ", protected_text)
        residual = _URL_RE.sub(" ", residual)
        if source_lang == "zh":
            return bool(_CJK_RE.search(residual))
        if source_lang == "ko":
            return bool(_HANGUL_RE.search(residual))
        # EN / ES: check if any alphabetic word of length >= 2 remains untranslated
        return bool(_LATIN_WORD_RE.search(residual))

    def prepare_translation(
        self,
        text: str,
        source_lang: str,
        target_lang: str,
        translate_items: bool = True,
    ) -> PreparedTranslation:
        """Apply glossary + optional CN item pivot and build placeholder-protected text."""
        if not text or source_lang == target_lang:
            return PreparedTranslation(
                direct_text=text,
                protected_text=text,
                placeholders={},
                needs_remote=False,
                matched_count=0,
            )

        text = strip_wow_markup(text)
        if source_lang == "zh" and target_lang != "zh":
            text = preprocess_cn_patterns(text, target_lang)
        table_name = f"{source_lang}_{target_lang}"
        buckets = self._buckets.get(table_name)
        use_items = source_lang == "zh" and translate_items and bool(self._item_buckets)

        if not buckets and not use_items:
            needs_remote = self._check_needs_remote(text, source_lang, target_lang)
            return PreparedTranslation(
                direct_text=text,
                protected_text=text,
                placeholders={},
                needs_remote=needs_remote,
                matched_count=0,
            )

        url_spans = self._find_url_spans(text)
        text_lower = text.lower()
        n = len(text)
        pos = 0

        direct_parts: List[str] = []
        protected_parts: List[str] = []
        placeholders: Dict[int, str] = {}
        next_id = 1
        matched_count = 0
        prev_was_replacement = False

        while pos < n:
            # Skip over entire URL spans untouched
            url_end = None
            for s, e in url_spans:
                if pos == s:
                    url_end = e
                    break
            if url_end is not None:
                chunk = text[pos:url_end]
                if prev_was_replacement and direct_parts and self._needs_space_between(direct_parts[-1], chunk):
                    direct_parts.append(" ")
                direct_parts.append(chunk)
                protected_parts.append(chunk)
                prev_was_replacement = False
                pos = url_end
                continue

            g_match = (
                self._match_glossary_at(text, text_lower, pos, source_lang, buckets)
                if buckets
                else None
            )
            i_match = self._match_item_at(text_lower, pos, target_lang) if use_items else None

            chosen: Optional[Tuple[int, str]] = None
            if g_match and i_match:
                # Prefer longer match; on tie prefer curated glossary
                chosen = i_match if i_match[0] > g_match[0] else g_match
            else:
                chosen = g_match or i_match

            if chosen is not None:
                match_len, replacement = chosen
                if not self._overlaps_spans(pos, pos + match_len, url_spans):
                    if direct_parts and self._needs_space_between(direct_parts[-1], replacement):
                        direct_parts.append(" ")
                    direct_parts.append(replacement)

                    placeholders[next_id] = replacement
                    protected_parts.append(f" http://gl.wt/{next_id} ")
                    next_id += 1
                    matched_count += 1
                    prev_was_replacement = True
                    pos += match_len
                    continue

            ch = text[pos]
            if prev_was_replacement and direct_parts and self._needs_space_between(direct_parts[-1], ch):
                direct_parts.append(" ")
            direct_parts.append(ch)
            protected_parts.append(ch)
            prev_was_replacement = False
            pos += 1

        direct_text = re.sub(r"\s{2,}", " ", "".join(direct_parts)).strip()
        protected_text = re.sub(r"\s{2,}", " ", "".join(protected_parts)).strip()
        needs_remote = self._check_needs_remote(protected_text, source_lang, target_lang)

        return PreparedTranslation(
            direct_text=direct_text,
            protected_text=protected_text,
            placeholders=placeholders,
            needs_remote=needs_remote,
            matched_count=matched_count,
        )

    @staticmethod
    def restore_placeholders(
        google_text: str,
        placeholders: Dict[int, str],
        fallback_direct_text: str,
    ) -> str:
        """Restore `http://gl.wt/N` placeholders from Google Translate output with guardrails."""
        if not google_text:
            return fallback_direct_text
        if not placeholders:
            return google_text.strip()

        restored_ids: Set[int] = set()

        def _replace(match: re.Match[str]) -> str:
            stray_word = match.group(1)
            idx_str = match.group(2)
            try:
                idx = int(idx_str)
            except ValueError:
                return match.group(0)
            if idx not in placeholders:
                return match.group(0)
            restored_ids.add(idx)
            val = placeholders[idx]
            if stray_word:
                return f"{val} {stray_word}"
            return val

        restored = _PLACEHOLDER_RESTORE_RE.sub(_replace, google_text)

        # Dropped-placeholder guard: if >= 2 placeholders and Google dropped >= half, fall back
        total = len(placeholders)
        dropped = total - len(restored_ids)
        if total >= 2 and dropped * 2 >= total:
            return fallback_direct_text

        # Clean up spacing artifacts
        restored = re.sub(r"\s{2,}", " ", restored).strip()
        restored = re.sub(r"\s+([,.;:!?])", r"\1", restored)
        return restored
