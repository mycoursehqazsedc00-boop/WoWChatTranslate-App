"""Entry point for WoWChatTranslate Companion App & Overlay."""

from __future__ import annotations

import argparse
import sys

from src import __version__
from src.chatlog_reader import parse_chatlog_line
from src.glossary_engine import GlossaryEngine, detect_source_lang
from src.overlay_ui import WoWChatTranslateOverlay


def _run_test_parse(line: str, target_lang: str) -> int:
    msg = parse_chatlog_line(line)
    if msg is None:
        print("NOT_A_CHAT_LINE")
        return 1
    engine = GlossaryEngine()
    src = detect_source_lang(msg.text, target_lang=target_lang)
    prep = engine.prepare_translation(msg.text, src, target_lang)
    print(f"Channel : {msg.channel_key} ({msg.channel_label})")
    print(f"Sender  : {msg.sender}")
    print(f"Source  : {src} -> {target_lang}")
    print(f"Direct  : {prep.direct_text}")
    print(f"Remote? : {prep.needs_remote} (matched={prep.matched_count})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="WoWChatTranslate-App",
        description="Standalone WoW Classic Era 1.14.2 chat translator companion overlay.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"WoWChatTranslate-App {__version__}",
    )
    parser.add_argument(
        "--test-parse",
        metavar="LINE",
        help="Parse a single WoWChatLog.txt line and print glossary preprocessing output.",
    )
    parser.add_argument(
        "--lang",
        default="en",
        choices=("en", "es", "ko", "zh"),
        help="Target language for --test-parse (default: en).",
    )
    args = parser.parse_args(argv)

    if args.test_parse is not None:
        return _run_test_parse(args.test_parse, args.lang)

    app = WoWChatTranslateOverlay()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
