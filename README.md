# WoWChatTranslate-App

Real-time **on-screen chat translator & floating overlay** for **World of Warcraft Classic Era (`1.14.2`)** — built for multilingual realms (`EN` / `ZH` / `KO` / `ES`).

No DLL injection. No memory reading. No packet sniffing. No telemetry.  
100% open-source, reads pixels only from the chat box area you draw on screen using bundled offline **RapidOCR (ONNX)**, and sends only visible public chat text you allow to Google Translate.

---

## Step 1 — Download the Companion Addon First!

For the best experience, install the **WoWChatTranslate** companion addon before running the app:

> **Download from the Releases tab:**  
> **[https://github.com/mycoursehqazsedc00-boop/WoWChatTranslate/releases/latest](https://github.com/mycoursehqazsedc00-boop/WoWChatTranslate/releases/latest)**  
> *(Repository: [mycoursehqazsedc00-boop/WoWChatTranslate](https://github.com/mycoursehqazsedc00-boop/WoWChatTranslate))*

What the companion addon gives you inside WoW:
- **Live Pixel Beacon (`Live Sync`)** — Tells this app the exact moment a new chat message arrives, cutting CPU usage to near zero when chat is quiet.
- **Automatic OCR Dark Chat Backdrop** — Adds a clean dark background behind your chat window so OCR reads text with much higher accuracy (auto-yields if you already use `ElvUI`, `pfUI`, `Prat-3.0`, etc.).
- **In-Game Tooltip Name Translator** — Translates Chinese/Korean player names, Guild names, and Guild Ranks on mouseover, plus `Ctrl + Right-Click` to copy names.

---

## Step 2 — Download & Start the App (Easy 5-Minute Setup)

1. Go to this repository's **[Releases tab](https://github.com/mycoursehqazsedc00-boop/WoWChatTranslate-App/releases/latest)**.
2. Download **`WoWChatTranslate.exe`** (and optionally `SHA256SUMS.txt` to verify the file).
3. Double-click **`WoWChatTranslate.exe`** — no Python or extra installs required!
   - If Windows SmartScreen pops up (because it is an unsigned community `.exe`), click **More info → Run anyway**.
4. Log into World of Warcraft (`Windowed` or `Windowed Fullscreen` mode is required so the overlay can stay on top).

---

## Step 3 — How to Use the App (Visual Guide)

### Main Interface Overview

![WoWChatTranslate-App Main Interface Guide](docs/images/overview_guide.png)

| # | Area / Button | What It Does |
|---|---|---|
| **1** | **`EN` / `ES` / `KO` / `ZH`** | Choose the language you want to **read** translations in. |
| **2** | **Status Dot** | **`Live Sync`** = connected to companion addon; **`Live OCR`** = scanning without beacon; **`Alt-Tabbed`** = paused while outside WoW; **`Paused`** = manually paused. |
| **3** | **Top Controls** | **`Pause`** stops scanning; **`Top:ON`** keeps the window floating over WoW; **`Lock`** makes it click-through (shows a small `Unlock` pill); **`Settings`** opens options; **`Clear`** empties the active tab. |
| **4** | **Profile Bar** | Click **`Save Profile`** after setting up your chat boxes so everything loads automatically next time. Use **`Save As...`** for different layouts (e.g. Solo, Raid, Dual Monitor). |
| **5** | **Area Controls** | Click **`Set Box`** and drag a rectangle around your WoW chat box **(7)**. Click **`+ Area`** to track additional chat boxes (up to 8). Already-taken boxes appear with matching colored outlines labeled `(Taken)` so you never overlap them by mistake. |
| **6** | **Color-Coded Tabs** | Each chat area gets its own color-matched tab (`● Chat 1 ✓`), plus a combined **`All`** tab with unread counters. Double-click any area tab to rename it. |
| **7** | **In-Game Chat Box** | Place your dragged OCR box cleanly over the text inside your WoW chat window. The companion addon adds the dark backing automatically. |
| **8** | **Outgoing Translator** | Pick a target language (`ZH`, `EN`, `KO`, `ES`), type your message, press **Enter** or **`Translate & Copy`**, then press **`Ctrl + V`** in WoW to send it. |

---

### Settings Window

![Settings Window Explained](docs/images/settings_guide.png)

| # | Section | Recommendation |
|---|---|---|
| **1** | **Channels to Translate** | Check the channels you want translated. `OFFICER (Private)` is **unchecked by default** for privacy. `EMOTE (ChatLog)` requires `/chatlog` in WoW. |
| **2** | **Live OCR & Display Options** | Keep **Only scan when WoW is active** ON to save CPU when Alt-Tabbed. Turn ON **Transparent BG with crisp subtitle text** (with `Top:ON`) if you want floating subtitle-style text with no dark box background. |
| **3** | **Overlay Opacity & Font Size** | Adjust transparency (for normal overlay mode) and text size (`8–18`). |
| **4** | **Optional: WoW Folder** | Not required for Live OCR! Only browse to your `_classic_era_` folder if you want the app to auto-sync your target language from the addon after `/reload`. |

---

### Reading Translations & Instant Click-to-Whisper

![Reading Translations & Quick Whisper](docs/images/reading_whisper_guide.png)

- **Paired Lines (1):** Original chat appears on top, and the full translation appears directly underneath with a `↳` arrow so you never lose track of which line belongs to which message.
- **Click-to-Whisper (2):** Click **either the original player name OR the translated English name** (for example `芋泥奶油` or `Taro Cream`) — the app instantly copies **`/whisper <OriginalName> `** to your clipboard! Press **`Enter` → `Ctrl + V`** in WoW to reply immediately.
- **Engine Badges (3):**
  - `[G]` — Instant **offline WoW Glossary** match (`0 ms`)
  - `[GT]` — **Google Translate** with WoW slang pre-protection
  - `[FB]` — Offline **fallback** (used when Google is unreachable or rate-limited)
- **Alt-Tab Protection (4):** Automatically pauses scanning when you switch to another app (saves CPU and prevents wasted network calls).
- **Sticky Auto-Scroll:** Scroll up anytime to read older chat — fast incoming messages will **never** pull you back down. A floating **`↓ N new — Jump to Bottom`** button appears in the bottom-right corner whenever you want to return to live chat.

---

## Features & Built-In Protections

- **Privacy-First:** Runs 100% locally via bundled RapidOCR ONNX (`use_angle_cls=False`). Only sends text from your selected channels to Google Translate (`https://translate.googleapis.com/translate_a/single`). No accounts, no analytics, no logs written to disk.
- **Long-Session Safe (4h+ Playtime):** Bounded RAM across every buffer (`max_lines` text trim with deferred scroll cap, bounded UI queue `maxsize=500`, LRU translation cache `4,000` entries, sender-scoped dedup ring `deque(maxlen=250)`).
- **Rate-Limit Safe:** Dedicated bounded worker queues with automatic exponential backoff (`15s → 30s → 60s → 120s → 300s`) and instant offline glossary fallback.
- **Multi-Client & Multi-Monitor Ready:** Supports negative virtual-desktop coordinates (`all_screens=True`) and reads Live Pixel Beacons across **all** visible WoW windows so a second client never gets starved.

---

## Running from Source (Developers)

```bash
python main.py
```

Requirements: Windows 10/11, Python 3.10–3.14, `Pillow`, `rapidocr-onnxruntime`, `numpy`, `opencv-python`.  
To build the standalone `.exe`:

```bat
build.bat
```

Output: `dist\WoWChatTranslate.exe` + `dist\SHA256SUMS.txt`.

---

## License

MIT License — see [LICENSE](LICENSE).
