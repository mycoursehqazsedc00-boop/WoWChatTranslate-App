"""Async translation service with RAM-only LRU cache, deduplication, and backoff."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import queue
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .glossary_engine import GlossaryEngine, PreparedTranslation, detect_source_lang

# Single allowed external endpoint (zero telemetry)
GOOGLE_TRANSLATE_ENDPOINT = "https://translate.googleapis.com/translate_a/single"

_BACKOFF_SCHEDULE: Tuple[int, ...] = (15, 30, 60, 120, 300)
_GOOGLE_LANG_MAP: Dict[str, str] = {
    "en": "en",
    "es": "es",
    "ko": "ko",
    "zh": "zh-CN",
}


@dataclass(frozen=True)
class TranslationResult:
    """Structured translation output for UI rendering."""

    raw_text: str
    translated_text: str
    source_lang: str
    target_lang: str
    engine: str  # "glossary" | "google" | "fallback" | "passthrough"
    status: str  # "ok" | "fallback" | "passthrough"
    matched_count: int = 0
    from_cache: bool = False
    error: Optional[str] = None


CallbackType = Callable[[TranslationResult], None]


class TranslationService:
    """Thread-safe async translation service with 0ms glossary fast path and backoff."""

    def __init__(
        self,
        glossary_engine: Optional[GlossaryEngine] = None,
        max_cache_size: int = 4000,
        worker_count: int = 2,
        queue_maxsize: int = 200,
        request_timeout: float = 8.0,
        start_workers: bool = True,
    ) -> None:
        self.glossary = glossary_engine or GlossaryEngine()
        self.max_cache_size = max(100, int(max_cache_size))
        self.request_timeout = float(request_timeout)

        # RAM-only LRU cache: (source_lang, target_lang, translate_items, raw_text) -> TranslationResult
        self._cache: OrderedDict[Tuple[str, str, bool, str], TranslationResult] = OrderedDict()
        self._cache_lock = threading.Lock()
        # Session RAM cache for full Google-translated player names: (raw_name, target_lang) -> translated_name
        self._name_cache: Dict[Tuple[str, str], str] = {}
        self._name_inflight: set[Tuple[str, str]] = set()
        self._name_lock = threading.Lock()
        self._name_queue: queue.Queue[Optional[Tuple[str, str]]] = queue.Queue(maxsize=100)
        self._name_worker: Optional[threading.Thread] = None

        # In-flight deduplication: cache_key -> list of callbacks
        self._inflight: Dict[Tuple[str, str, bool, str], List[CallbackType]] = {}
        self._inflight_lock = threading.Lock()

        # Rate-limit / error backoff state
        self._state_lock = threading.Lock()
        self._consecutive_errors = 0
        self._backoff_level = 0
        self._backoff_until = 0.0

        self._queue: queue.Queue[
            Optional[Tuple[Tuple[str, str, bool, str], str, str, str, PreparedTranslation]]
        ] = queue.Queue(maxsize=max(10, int(queue_maxsize)))
        self._stop_event = threading.Event()
        self._workers: List[threading.Thread] = []

        if start_workers:
            for idx in range(max(1, int(worker_count))):
                worker = threading.Thread(
                    target=self._worker_loop,
                    name=f"TranslateWorker-{idx + 1}",
                    daemon=True,
                )
                worker.start()
                self._workers.append(worker)
            self._name_worker = threading.Thread(
                target=self._name_worker_loop,
                name="NameWarmupWorker",
                daemon=True,
            )
            self._name_worker.start()

    def stop(self) -> None:
        """Signal worker threads to exit cleanly."""
        self._stop_event.set()
        for _ in self._workers:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        try:
            self._name_queue.put_nowait(None)
        except queue.Full:
            pass

    def get_backoff_remaining(self) -> float:
        """Return remaining backoff seconds (0.0 if not in backoff)."""
        with self._state_lock:
            remaining = self._backoff_until - time.monotonic()
            return max(0.0, remaining)

    def get_cache_size(self) -> int:
        with self._cache_lock:
            return len(self._cache)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()
        with self._name_lock:
            self._name_cache.clear()

    def translate_player_name_fast(self, raw_name: str, target_lang: str = "en") -> Optional[str]:
        """0ms non-blocking name lookup (RAM cache -> offline NameDict/names.json). Never blocks on network."""
        clean = (raw_name or "").strip()
        if not clean or clean.lower() == "chat":
            return None
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in clean)
        has_ko = any("\uac00" <= ch <= "\ud7a3" for ch in clean)
        if not has_cjk and not has_ko:
            return None
        src = "zh" if has_cjk else "ko"
        if src == target_lang:
            return None

        key = (clean, target_lang)
        with self._name_lock:
            hit = self._name_cache.get(key)
        if hit:
            return hit

        cand, ok = self.glossary.translate_proper_name(clean)
        return cand if (ok and cand) else None

    def translate_player_name(self, raw_name: str, target_lang: str = "en", allow_network: bool = True) -> Optional[str]:
        """Translate a CJK/Hangul player name via RAM cache + Google Translate (when allow_network=True on worker)."""
        clean = (raw_name or "").strip()
        if not clean or clean.lower() == "chat":
            return None
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in clean)
        has_ko = any("\uac00" <= ch <= "\ud7a3" for ch in clean)
        if not has_cjk and not has_ko:
            return None
        src = "zh" if has_cjk else "ko"
        if src == target_lang:
            return None

        key = (clean, target_lang)
        with self._name_lock:
            hit = self._name_cache.get(key)
        if hit:
            return hit

        translated: Optional[str] = None
        if allow_network and self.get_backoff_remaining() <= 0.0:
            try:
                gt = self._call_google_translate(clean, src, target_lang).strip()
                self._record_api_success()
                if gt and gt.lower() != clean.lower():
                    translated = " ".join(
                        (w[0].upper() + w[1:]) if w and w[0].isascii() and w[0].islower() else w
                        for w in gt.split()
                    )
            except Exception:
                self._record_api_error()
                translated = None

        if not translated:
            cand, ok = self.glossary.translate_proper_name(clean)
            if ok and cand:
                translated = cand

        if translated and allow_network:
            with self._name_lock:
                if len(self._name_cache) > 2000:
                    self._name_cache.clear()
                self._name_cache[key] = translated
        return translated

    def _name_worker_loop(self) -> None:
        """Single bounded daemon worker for async Google player-name warmup (prevents HTTP 429 bursts, NEW-P2-01)."""
        while not self._stop_event.is_set():
            try:
                item = self._name_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            clean, target_lang = item
            try:
                self.translate_player_name(clean, target_lang=target_lang, allow_network=True)
            finally:
                with self._name_lock:
                    self._name_inflight.discard((clean, target_lang))

    def warmup_player_name_async(self, raw_name: str, target_lang: str = "en") -> None:
        """Enqueue a bounded, deduplicated async warmup for a CJK/Hangul player name (NEW-P2-01)."""
        clean = (raw_name or "").strip()
        if not clean or clean.lower() == "chat":
            return
        if not any(("\u4e00" <= ch <= "\u9fff") or ("\uac00" <= ch <= "\ud7a3") for ch in clean):
            return
        if self.get_backoff_remaining() > 0.0:
            return
        key = (clean, target_lang)
        with self._name_lock:
            if key in self._name_cache or key in self._name_inflight:
                return
            self._name_inflight.add(key)
        try:
            self._name_queue.put_nowait(key)
        except queue.Full:
            with self._name_lock:
                self._name_inflight.discard(key)

    def _cache_get(self, key: Tuple[str, str, bool, str]) -> Optional[TranslationResult]:
        with self._cache_lock:
            item = self._cache.get(key)
            if item is None:
                return None
            self._cache.move_to_end(key)
            return TranslationResult(
                raw_text=item.raw_text,
                translated_text=item.translated_text,
                source_lang=item.source_lang,
                target_lang=item.target_lang,
                engine=item.engine,
                status=item.status,
                matched_count=item.matched_count,
                from_cache=True,
                error=item.error,
            )

    def _cache_put(self, key: Tuple[str, str, bool, str], value: TranslationResult) -> None:
        with self._cache_lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_cache_size:
                self._cache.popitem(last=False)

    def _record_api_success(self) -> None:
        with self._state_lock:
            self._consecutive_errors = 0
            self._backoff_level = 0
            self._backoff_until = 0.0

    def _record_api_error(self) -> float:
        with self._state_lock:
            self._consecutive_errors += 1
            if self._consecutive_errors >= 3:
                delay = _BACKOFF_SCHEDULE[min(self._backoff_level, len(_BACKOFF_SCHEDULE) - 1)]
                self._backoff_level = min(self._backoff_level + 1, len(_BACKOFF_SCHEDULE) - 1)
                self._backoff_until = time.monotonic() + delay
                return float(delay)
            return 0.0

    def _call_google_translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Call Google Translate single endpoint using stdlib urllib only."""
        sl = _GOOGLE_LANG_MAP.get(source_lang, source_lang)
        tl = _GOOGLE_LANG_MAP.get(target_lang, target_lang)
        query = urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": sl,
                "tl": tl,
                "dt": "t",
                "q": text,
            }
        )
        url = f"{GOOGLE_TRANSLATE_ENDPOINT}?{query}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.request_timeout) as resp:
            status = getattr(resp, "status", 200)
            if status == 429:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", resp.headers, None)
            raw_bytes = resp.read()

        payload = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
            raise ValueError("Unexpected Google Translate JSON structure")

        segments: List[str] = []
        for seg in payload[0]:
            if isinstance(seg, list) and seg and isinstance(seg[0], str):
                segments.append(seg[0])

        translated = "".join(segments).strip()
        if not translated:
            raise ValueError("Empty translation returned by Google Translate")
        return translated

    def _execute_remote(
        self,
        cache_key: Tuple[str, str, bool, str],
        raw_text: str,
        source_lang: str,
        target_lang: str,
        prep: PreparedTranslation,
    ) -> TranslationResult:
        backoff_rem = self.get_backoff_remaining()
        if backoff_rem > 0.0:
            fallback_text = prep.direct_text if prep.matched_count > 0 else raw_text
            return TranslationResult(
                raw_text=raw_text,
                translated_text=fallback_text,
                source_lang=source_lang,
                target_lang=target_lang,
                engine="fallback",
                status="fallback",
                matched_count=prep.matched_count,
                from_cache=False,
                error=f"Backoff active ({int(backoff_rem)}s)",
            )

        try:
            google_text = self._call_google_translate(prep.protected_text, source_lang, target_lang)
            self._record_api_success()
            restored = self.glossary.restore_placeholders(
                google_text, prep.placeholders, prep.direct_text
            )
            result = TranslationResult(
                raw_text=raw_text,
                translated_text=restored,
                source_lang=source_lang,
                target_lang=target_lang,
                engine="google",
                status="ok",
                matched_count=prep.matched_count,
                from_cache=False,
            )
            self._cache_put(cache_key, result)
            return result
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError, TimeoutError) as exc:
            self._record_api_error()
            fallback_text = prep.direct_text if prep.matched_count > 0 else raw_text
            return TranslationResult(
                raw_text=raw_text,
                translated_text=fallback_text,
                source_lang=source_lang,
                target_lang=target_lang,
                engine="fallback",
                status="fallback",
                matched_count=prep.matched_count,
                from_cache=False,
                error=str(exc),
            )

    def _prepare_or_resolve_local(
        self,
        raw_text: str,
        target_lang: str,
        translate_items: bool = True,
        source_lang: Optional[str] = None,
    ) -> Tuple[
        Optional[TranslationResult],
        Optional[Tuple[Tuple[str, str, bool, str], str, str, str, PreparedTranslation]],
    ]:
        cleaned = raw_text.strip()
        src = source_lang or detect_source_lang(cleaned, target_lang=target_lang)
        if not cleaned or src == target_lang:
            return (
                TranslationResult(
                    raw_text=raw_text,
                    translated_text=raw_text,
                    source_lang=src,
                    target_lang=target_lang,
                    engine="passthrough",
                    status="passthrough",
                    matched_count=0,
                    from_cache=False,
                ),
                None,
            )

        cache_key = (src, target_lang, bool(translate_items), cleaned)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached, None

        prep = self.glossary.prepare_translation(
            cleaned, src, target_lang, translate_items=translate_items
        )

        # 0ms glossary-only fast path!
        if not prep.needs_remote:
            result = TranslationResult(
                raw_text=raw_text,
                translated_text=prep.direct_text,
                source_lang=src,
                target_lang=target_lang,
                engine="glossary" if prep.matched_count > 0 else "passthrough",
                status="ok" if prep.matched_count > 0 else "passthrough",
                matched_count=prep.matched_count,
                from_cache=False,
            )
            self._cache_put(cache_key, result)
            return result, None

        return None, (cache_key, raw_text, src, target_lang, prep)

    def translate_sync(
        self,
        raw_text: str,
        target_lang: str,
        translate_items: bool = True,
        source_lang: Optional[str] = None,
    ) -> TranslationResult:
        """Synchronously translate a chat line (useful for CLI tests and unit tests)."""
        local_result, remote_job = self._prepare_or_resolve_local(
            raw_text, target_lang, translate_items=translate_items, source_lang=source_lang
        )
        if local_result is not None:
            return local_result
        assert remote_job is not None
        return self._execute_remote(*remote_job)

    def submit(
        self,
        raw_text: str,
        target_lang: str,
        callback: CallbackType,
        translate_items: bool = True,
        source_lang: Optional[str] = None,
    ) -> None:
        """Asynchronously translate a chat line and invoke callback(TranslationResult)."""
        local_result, remote_job = self._prepare_or_resolve_local(
            raw_text, target_lang, translate_items=translate_items, source_lang=source_lang
        )
        if local_result is not None:
            callback(local_result)
            return

        assert remote_job is not None
        cache_key = remote_job[0]

        # In-flight deduplication
        with self._inflight_lock:
            waiters = self._inflight.get(cache_key)
            if waiters is not None:
                waiters.append(callback)
                return
            self._inflight[cache_key] = [callback]

        # Bounded queue: drop oldest item if flooded during World chat spikes
        try:
            self._queue.put_nowait(remote_job)
        except queue.Full:
            dropped_job = None
            try:
                dropped_job = self._queue.get_nowait()
            except queue.Empty:
                pass
            if dropped_job is not None:
                dropped_key, d_raw, d_src, d_tgt, d_prep = dropped_job
                with self._inflight_lock:
                    dropped_waiters = self._inflight.pop(dropped_key, [])
                fallback_res = TranslationResult(
                    raw_text=d_raw,
                    translated_text=d_prep.direct_text if d_prep.matched_count > 0 else d_raw,
                    source_lang=d_src,
                    target_lang=d_tgt,
                    engine="fallback",
                    status="fallback",
                    matched_count=d_prep.matched_count,
                    from_cache=False,
                    error="Queue saturated",
                )
                for cb in dropped_waiters:
                    try:
                        cb(fallback_res)
                    except Exception:
                        pass
            try:
                self._queue.put_nowait(remote_job)
            except queue.Full:
                pass

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if job is None:
                break

            cache_key, raw_text, src, tgt, prep = job
            result = self._execute_remote(cache_key, raw_text, src, tgt, prep)

            with self._inflight_lock:
                waiters = self._inflight.pop(cache_key, [])

            for cb in waiters:
                try:
                    cb(result)
                except Exception:
                    pass
