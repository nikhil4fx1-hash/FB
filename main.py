# -*- coding: utf-8 -*-
"""
കുട്ടേട്ടൻ - Facebook auto news poster bot (Cloudflare AI + Multi-Style)
-----------------------------------------------------------------------
ഒഴുക്ക്:
1. Google News (മലയാളം) RSS -> ട്രെൻഡിങ് തലക്കെട്ടുകൾ
2. Gemini (Google Search ഗ്രൗണ്ടിംഗ്) -> വിഷയം തിരഞ്ഞെടുത്ത് JSON പോസ്റ്റ്
3. ഇമേജ്: Cloudflare Workers AI (Flux-1-Schnell) -> Gemini -> Openverse -> Commons
4. പോസ്റ്റർ: ഓരോ തവണയും 4 വ്യത്യസ്ത സ്റ്റൈലുകളിൽ ഒന്ന് (റിപ്പറ്റേറ്റീവ് ഫീൽ ഒഴിവാക്കാൻ)
5. പോസ്റ്റർ + ക്യാപ്ഷൻ -> Facebook Page

ENV വേരിയബിളുകൾ (GitHub Secrets):
  GEMINI_API_KEY        (നിർബന്ധം)
  FB_PAGE_ACCESS_TOKEN  (നിർബന്ധം)
  CF_ACCOUNT_ID         (Cloudflare AI ഇമേജിന്)
  CF_API_TOKEN          (Cloudflare AI ഇമേജിന്)
  IMAGE_ORDER           ഓപ്ഷണൽ, ഡിഫോൾട്ട്: cloudflare,gemini,openverse,commons
  POSTER_STYLE          ഓപ്ഷണൽ: random / breaking_bottom / magazine_left / center_card / split_top_photo
  ALLOW_WEB_SCRAPE=1    Bing സ്ക്രാപ്പിംഗ് ഓൺ ചെയ്യാൻ
  PEXELS_API_KEY / PIXABAY_API_KEY   ഓപ്ഷണൽ
  GEMINI_MODEL          ഓപ്ഷണൽ
  DRY_RUN=1             ഫേസ്ബുക്കിൽ പോസ്റ്റ് ചെയ്യാതെ fb_post.jpg മാത്രം ഉണ്ടാക്കും
  POSTER_TEST=1         ഡമ്മി ടെക്സ്റ്റ് വെച്ച് പോസ്റ്റർ ടെസ്റ്റ്
"""
import base64
import html
import json
import os
import random
import re
import sys
import traceback
import urllib.parse
from io import BytesIO

import feedparser
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat, features

# ================= കോൺഫിഗറേഷൻ =================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
FB_PAGE_ACCESS_TOKEN = os.environ.get("FB_PAGE_ACCESS_TOKEN")
CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
CF_API_TOKEN = os.environ.get("CF_API_TOKEN")
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL")
FB_API_VERSION = os.environ.get("FB_API_VERSION", "v21.0")
ALLOW_WEB_SCRAPE = os.environ.get("ALLOW_WEB_SCRAPE", "0") == "1"
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
POSTER_TEST = os.environ.get("POSTER_TEST", "0") == "1"
POSTER_STYLE = os.environ.get("POSTER_STYLE", "random").strip().lower()
IMAGE_ORDER = [s.strip() for s in os.environ.get(
    "IMAGE_ORDER", "cloudflare,gemini,openverse,commons").split(",") if s.strip()]

PAGE_NAME = "കുട്ടേട്ടൻ"
POSTED_FILE = "posted.json"
FONT_FILE = "MalayalamFont.ttf"
FONT_PATHS = [
    FONT_FILE,
    "/usr/share/fonts/truetype/noto/NotoSansMalayalam-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMalayalam-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansMalayalam-Bold.ttf",
]
FONT_URLS = [
    "https://github.com/notofonts/malayalam/raw/main/fonts/NotoSansMalayalam/hinted/ttf/NotoSansMalayalam-Bold.ttf",
    "https://github.com/google/fonts/raw/main/ofl/notosansmalayalam/NotoSansMalayalam%5Bwdth%2Cwght%5D.ttf",
]

W, H = 1080, 1350  # 4:5
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
API_HEADERS = {"User-Agent": "KuttettanBot/1.0 (Facebook page news automation)"}
LAST_CREDIT = {"text": ""}
# =================================================


# ---------- 0. ഫോണ്ട് ----------
def ensure_font():
    for p in FONT_PATHS:
        if os.path.exists(p):
            return p
    for url in FONT_URLS:
        try:
            print("ഫോണ്ട് ഡൗൺലോഡ് ചെയ്യുന്നു:", url)
            r = requests.get(url, timeout=60)
            if r.status_code == 200 and len(r.content) > 50000:
                with open(FONT_FILE, "wb") as f:
                    f.write(r.content)
                return FONT_FILE
        except Exception as e:
            print(f"[Font Error] {url}: {e}")
    print("!! മലയാളം ഫോണ്ട് കിട്ടിയില്ല.")
    return None


FONT_PATH = None


def load_font(size):
    global FONT_PATH
    if FONT_PATH is None:
        FONT_PATH = ensure_font() or ""
    if FONT_PATH:
        try:
            return ImageFont.truetype(FONT_PATH, size, layout_engine=ImageFont.Layout.RAQM)
        except Exception:
            return ImageFont.truetype(FONT_PATH, size)
    return ImageFont.load_default()


# ---------- 1. ട്രെൻഡിങ് വാർത്തകൾ ----------
def get_trending_topics():
    base = "https://news.google.com/rss"
    feeds = [
        f"{base}?hl=ml&gl=IN&ceid=IN:ml",
        f"{base}/headlines/section/topic/TECHNOLOGY?hl=ml&gl=IN&ceid=IN:ml",
        f"{base}/headlines/section/topic/BUSINESS?hl=ml&gl=IN&ceid=IN:ml",
        f"{base}/headlines/section/topic/SCIENCE?hl=ml&gl=IN&ceid=IN:ml",
        f"{base}/headlines/section/topic/SPORTS?hl=ml&gl=IN&ceid=IN:ml",
    ]
    titles = []
    for f in feeds:
        try:
            r = requests.get(f, headers=HEADERS, timeout=30)
            if r.status_code != 200:
                print(f"[RSS Error] HTTP {r.status_code} for {f}")
                continue
            feed = feedparser.parse(r.content)
            titles += [e.title for e in feed.entries[:6]]
        except Exception as e:
            print(f"[RSS Exception] {f} -> {e}")
    unique_titles = list(dict.fromkeys(titles))
    print(f"ആകെ {len(unique_titles)} വാർത്താ തലക്കെട്ടുകൾ കിട്ടി.")
    return unique_titles


def load_posted():
    try:
        with open(POSTED_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_posted(items):
    try:
        with open(POSTED_FILE, "w", encoding="utf-8") as f:
            json.dump(items[-50:], f, ensure_ascii=False)
    except Exception as e:
        print(f"[Save Posted Error] {e}")


# ---------- 2. Gemini (ടെക്സ്റ്റ്) ----------
def get_available_models():
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    names = []
    try:
        r = requests.get(url, timeout=30)
        if r.status_code != 200:
            print(f"[Gemini Model List Error] HTTP {r.status_code}: {r.text}")
            return names
        data = r.json()
        for m in data.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                names.append(m["name"].split("/")[-1])
    except Exception as e:
        print(f"[Gemini Model Fetch Exception] {e}")
    return names


def pick_text_models():
    bad = ("image", "tts", "live", "embedding", "audio", "vision", "robotics", "computer-use", "native")
    good = [m for m in get_available_models()
            if ("flash" in m or "pro" in m) and not any(b in m for b in bad)]
    good.sort(reverse=True)
    if GEMINI_MODEL:
        good = [GEMINI_MODEL] + [m for m in good if m != GEMINI_MODEL]
    print("തിരഞ്ഞെടുത്ത Gemini മോഡലുകൾ:", good[:5])
    return good


PROMPT = """
താഴെ ഇന്നത്തെ വാർത്താ തലക്കെട്ടുകളാണ്:
{topics}

ഇതിനകം പോസ്റ്റ് ചെയ്ത വിഷയങ്ങൾ (ഇവ ഒഴിവാക്കുക):
{posted}

നിർദ്ദേശങ്ങൾ:
1. ഇതിൽ നിന്ന് ഒരു വിഷയം തിരഞ്ഞെടുക്കുക. ആളുകൾക്ക് ഉപകാരപ്പെടുന്നതും കൗതുകമുണർത്തുന്നതും
   ഷെയർ ചെയ്യാൻ തോന്നുന്നതുമായ വിഷയം വേണം (ടെക്നോളജി, ഗാഡ്ജറ്റ്, ജോലി/PSC, പണം/സ്വർണവില,
   ആരോഗ്യം, കേരളം, സ്പോർട്സ്, പുതിയ നിയമങ്ങൾ).
   കൊലപാതകം, പീഡനം, അപകട ദൃശ്യങ്ങൾ, രാഷ്ട്രീയ വിദ്വേഷം, മതപരമായ തർക്കങ്ങൾ എന്നിവ ഒഴിവാക്കുക.
2. ആ വിഷയത്തെക്കുറിച്ച് ഇന്റർനെറ്റിൽ തിരഞ്ഞ് ശരിയായ വസ്തുതകൾ മാത്രം ഉപയോഗിക്കുക. ഊഹം എഴുതരുത്.
3. ഉത്തരം താഴെ പറയുന്ന JSON മാത്രമായിരിക്കണം. മറ്റൊന്നും എഴുതരുത്.

{{
  "topic_title": "വിഷയത്തിന്റെ ചെറിയ മലയാളം തലക്കെട്ട്",
  "tag": "പോസ്റ്ററിന്റെ മുകളിലെ ടാഗ്, 1-2 വാക്ക് (ടെക്, ജോലി, സ്വർണവില, ആരോഗ്യം, കേരളം, സ്പോർട്സ് എന്നിങ്ങനെ)",
  "headline": "പോസ്റ്ററിലെ വലിയ തലക്കെട്ട്, പരമാവധി 8 വാക്ക്, ആകാംക്ഷ ഉണ്ടാക്കുന്നത്",
  "highlight": "പോസ്റ്ററിലെ ഹൈലൈറ്റ് വരി, 2-4 വാക്ക്",
  "image_query_en": "stock photo keywords, 2-3 simple generic English words describing the scene",
  "image_prompt_en": "vivid detailed English prompt for an AI image generator depicting a realistic cinematic editorial photograph matching this exact news topic. No text, no letters, no logos, no watermarks, no recognisable real people",
  "caption": "ക്യാപ്ഷൻ"
}}

caption എഴുതേണ്ട രീതി:
- ആദ്യ വരി: ആളുകളെ പിടിച്ചിരുത്തുന്ന ഒരു ഹുക്ക് വാക്യം (ഒരു ഇമോജി ആകാം).
- പിന്നെ 2-3 പാരഗ്രാഫ്: എന്ത് സംഭവിച്ചു, ആരെ ബാധിക്കും, എപ്പോൾ മുതൽ, സംഖ്യകൾ/തീയതികൾ,
  ഇനി എന്ത് ചെയ്യണം എന്നിവ വ്യക്തമായി.
- പിന്നെ ആളുകളോട് അഭിപ്രായം ചോദിക്കുന്ന ഒരു ചോദ്യം.
- അവസാനം 5-8 ഹാഷ്‌ടാഗുകൾ.
"""


def extract_json(text):
    cleaned = re.sub(r"```json\s*|\s*```", "", text).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception as e:
        print(f"[JSON Parse Error] {e}\nRaw text snippet: {text[:400]}")
        return None


def get_post_content(topics, posted):
    models = pick_text_models()
    if not models:
        print("[ERROR] Gemini മോഡലുകൾ കിട്ടിയില്ല.")
        return None
    prompt = PROMPT.format(topics="\n".join(topics), posted="\n".join(posted[-15:]) or "ഒന്നുമില്ല")

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        for use_search in (True, False):
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.8}}
            if use_search:
                body["tools"] = [{"google_search": {}}]
            try:
                print(f"{model} (search={use_search}) ഉപയോഗിച്ച് പോസ്റ്റ് തയ്യാറാക്കുന്നു...")
                resp = requests.post(url, json=body, timeout=120)
                if resp.status_code != 200:
                    print(f"[Gemini API Error] {model} | HTTP {resp.status_code}: {resp.text[:300]}")
                    continue
                res = resp.json()
                candidates = res.get("candidates")
                if not candidates:
                    continue
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts)
                data = extract_json(text)
                if data and all(data.get(k) for k in ("headline", "caption", "highlight")):
                    return data
            except Exception as e:
                print(f"[Gemini Exception] {model}: {e}")
    return None


# ---------- 3. ഇമേജ് ഉറവിടങ്ങൾ ----------
def valid_image(content, min_side=500):
    try:
        img = Image.open(BytesIO(content)).convert("RGB")
        if min(img.width, img.height) < min_side:
            return None
        ratio = max(img.width, img.height) / min(img.width, img.height)
        if ratio > 3:
            return None
        mean = ImageStat.Stat(img.resize((64, 64)).convert("L")).mean[0]
        if mean < 20 or mean > 240:
            return None
        return img
    except Exception:
        return None


def download(url, timeout=20, headers=None):
    try:
        r = requests.get(url, headers=headers or HEADERS, timeout=timeout)
        if r.status_code == 200:
            return r.content
    except Exception:
        pass
    return None


def src_cloudflare(data):
    """Cloudflare Workers AI (Flux-1-Schnell) ഉപയോഗിച്ച് വാർത്തയ്ക്ക് കൃത്യമായ ഫോട്ടോ."""
    if not (CF_ACCOUNT_ID and CF_API_TOKEN):
        print("[Cloudflare Skip] CF_ACCOUNT_ID അല്ലെങ്കിൽ CF_API_TOKEN സെറ്റ് ചെയ്തിട്ടില്ല.")
        return None
    desc = data.get("image_prompt_en") or data.get("image_query_en") or data.get("topic_title")
    prompt = (f"Editorial news photography, dramatic natural lighting, ultra detailed, realistic: {desc}. "
              f"No text, no words, no letters, no watermark, no logos.")
    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    headers = {"Authorization": f"Bearer {CF_API_TOKEN}", "Content-Type": "application/json"}
    try:
        print("Cloudflare Flux AI ഇമേജ് ഉണ്ടാക്കുന്നു...")
        r = requests.post(url, headers=headers, json={"prompt": prompt, "num_steps": 6}, timeout=60)
        if r.status_code != 200:
            print(f"[Cloudflare Error] HTTP {r.status_code}: {r.text[:400]}")
            return None
        ctype = r.headers.get("Content-Type", "")
        if "application/json" in ctype:
            b64 = (r.json().get("result") or {}).get("image")
            if b64:
                img = valid_image(base64.b64decode(b64), 400)
                if img:
                    LAST_CREDIT["text"] = ""
                    return img
            print(f"[Cloudflare JSON Error] {r.text[:300]}")
        else:
            img = valid_image(r.content, 400)
            if img:
                LAST_CREDIT["text"] = ""
                return img
    except Exception as e:
        print(f"[Cloudflare Exception] {e}")
    return None


def src_gemini(data):
    if not GEMINI_API_KEY:
        return None
    desc = data.get("image_prompt_en") or data.get("image_query_en") or data.get("topic_title")
    prompt = (f"Create a realistic, high quality, vivid news-style photograph: {desc}. "
              f"No text, no letters, no logos, no watermarks, no recognisable real people.")
    names = [m for m in get_available_models() if "image" in m and "tts" not in m]
    names.sort(reverse=True)
    for model in names[:3]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        try:
            print("Gemini ഇമേജ്:", model)
            resp = requests.post(url, timeout=120, json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}})
            if resp.status_code != 200:
                continue
            res = resp.json()
            for part in res["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline:
                    img = valid_image(base64.b64decode(inline["data"]), 500)
                    if img:
                        LAST_CREDIT["text"] = ""
                        return img
        except Exception as e:
            print(f"[Gemini Image Exception] {model}: {e}")
    return None


def src_openverse(data):
    q = data.get("image_query_en")
    if not q:
        return None
    try:
        r = requests.get("https://api.openverse.org/v1/images/", headers=API_HEADERS, timeout=25,
                         params={"q": q, "license_type": "commercial", "page_size": 20, "mature": "false"})
        if r.status_code != 200:
            return None
        results = r.json().get("results", [])
        random.shuffle(results)
        for item in results[:10]:
            content = download(item.get("url"), timeout=15)
            img = valid_image(content, 600) if content else None
            if img:
                lic = (item.get("license") or "").lower()
                LAST_CREDIT["text"] = "" if lic in ("cc0", "pdm") else f"\n\n📷 {item.get('creator') or 'Unknown'} / CC {lic.upper()}"
                return img
    except Exception as e:
        print(f"[Openverse Exception] {e}")
    return None


def src_commons(data):
    q = data.get("image_query_en")
    if not q:
        return None
    try:
        r = requests.get("https://commons.wikimedia.org/w/api.php", headers=API_HEADERS, timeout=25, params={
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
            "gsrsearch": q + " filetype:bitmap", "gsrlimit": 15, "prop": "imageinfo",
            "iiprop": "url|mime|extmetadata", "iiurlwidth": 1400})
        pages = list(((r.json().get("query") or {}).get("pages") or {}).values())
        random.shuffle(pages)
        for p in pages:
            info = (p.get("imageinfo") or [{}])[0]
            if info.get("mime") not in ("image/jpeg", "image/png"):
                continue
            content = download(info.get("thumburl") or info.get("url"), headers=API_HEADERS)
            img = valid_image(content, 600) if content else None
            if img:
                meta = info.get("extmetadata", {})
                lic = meta.get("LicenseShortName", {}).get("value", "")
                artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", "")).strip()
                LAST_CREDIT["text"] = f"\n\n📷 {artist or 'Wikimedia Commons'} / {lic}"
                return img
    except Exception as e:
        print(f"[Commons Exception] {e}")
    return None


def src_pexels(data):
    q = data.get("image_query_en")
    if not (PEXELS_API_KEY and q):
        return None
    try:
        r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": PEXELS_API_KEY},
                         params={"query": q, "per_page": 15}, timeout=20)
        photos = r.json().get("photos", []) if r.status_code == 200 else []
        random.shuffle(photos)
        for p in photos[:8]:
            content = download(p["src"]["large2x"])
            img = valid_image(content, 600) if content else None
            if img:
                LAST_CREDIT["text"] = ""
                return img
    except Exception:
        pass
    return None


def src_pixabay(data):
    q = data.get("image_query_en")
    if not (PIXABAY_API_KEY and q):
        return None
    try:
        r = requests.get("https://pixabay.com/api/", timeout=20, params={
            "key": PIXABAY_API_KEY, "q": q, "image_type": "photo", "safesearch": "true",
            "per_page": 20, "min_width": 800})
        hits = r.json().get("hits", []) if r.status_code == 200 else []
        random.shuffle(hits)
        for h in hits[:8]:
            content = download(h["largeImageURL"])
            img = valid_image(content, 600) if content else None
            if img:
                LAST_CREDIT["text"] = ""
                return img
    except Exception:
        pass
    return None


SOURCES = {
    "cloudflare": src_cloudflare,
    "gemini": src_gemini,
    "openverse": src_openverse,
    "commons": src_commons,
    "pexels": src_pexels,
    "pixabay": src_pixabay,
}


def fetch_image(data):
    LAST_CREDIT["text"] = ""
    for name in IMAGE_ORDER:
        fn = SOURCES.get(name)
        if not fn:
            continue
        print(f"ഇമേജ് ഉറവിടം പരീക്ഷിക്കുന്നു: {name}")
        img = fn(data)
        if img:
            print("✅ ഇമേജ് കിട്ടി:", name)
            return img
    print("ഒരു ഉറവിടത്തിൽ നിന്നും ഫോട്ടോ കിട്ടിയില്ല - ഡിസൈൻ ബാക്ക്ഗ്രൗണ്ട് ഉപയോഗിക്കുന്നു")
    return None


# ---------- 4. മൾട്ടി-സ്റ്റൈൽ പോസ്റ്റർ ഡിസൈൻ ----------
COLOR_THEMES = [
    {"primary": (210, 20, 45),  "accent": (255, 214, 0),  "dark": (10, 18, 40)},   # Red/Gold/Navy
    {"primary": (0, 145, 115),  "accent": (255, 220, 70), "dark": (8, 32, 36)},    # Teal/Gold/Dark
    {"primary": (235, 95, 20),  "accent": (255, 240, 190),"dark": (25, 15, 18)},   # Orange/Cream/Charcoal
    {"primary": (95, 35, 185),  "accent": (0, 230, 195),  "dark": (18, 10, 38)},   # Purple/Cyan/Night
    {"primary": (20, 100, 220), "accent": (255, 210, 0),  "dark": (8, 22, 52)},    # Blue/Yellow/Midnight
]


def designed_background(theme):
    c1, c2, accent = theme["dark"], theme["primary"], theme["accent"]
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    img = img.convert("RGBA")
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    for _ in range(6):
        r = random.randint(140, 360)
        cx, cy = random.randint(-80, W + 80), random.randint(-80, H + 80)
        ld.ellipse([cx - r, cy - r, cx + r, cy + r], fill=accent + (random.randint(15, 35),))
    layer = layer.filter(ImageFilter.GaussianBlur(3))
    return Image.alpha_composite(img, layer).convert("RGB")


def cover_crop(img, w, h):
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.Resampling.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def wrap(draw, text, font, max_w):
    lines, cur = [], []
    for word in text.split():
        test = " ".join(cur + [word])
        if draw.textlength(test, font=font) <= max_w or not cur:
            cur.append(word)
        else:
            lines.append(" ".join(cur))
            cur = [word]
    if cur:
        lines.append(" ".join(cur))
    return lines


def fit_lines(draw, text, max_w, max_lines, start, end):
    for size in range(start, end - 1, -4):
        font = load_font(size)
        lines = wrap(draw, text, font, max_w)
        if len(lines) <= max_lines and all(draw.textlength(l, font=font) <= max_w for l in lines):
            return font, lines
    font = load_font(end)
    return font, wrap(draw, text, font, max_w)[:max_lines]


def draw_header(draw, tag, theme, align_tag="left"):
    tag_text = (tag or "ട്രെൻഡിംഗ്").strip()
    tag_font = load_font(38)
    tw = draw.textlength(tag_text, font=tag_font)
    asc, desc = tag_font.getmetrics()
    th = asc + desc + 24

    tx = 44 if align_tag == "left" else W - tw - 104
    draw.rounded_rectangle([tx, 42, tx + tw + 60, 42 + th], radius=12, fill=theme["primary"])
    draw.text((tx + 30, 52), tag_text, font=tag_font, fill=(255, 255, 255))

    pn_font = load_font(36)
    pw = draw.textlength(PAGE_NAME, font=pn_font)
    px = W - pw - 48 if align_tag == "left" else 48
    draw.text((px, 54), PAGE_NAME, font=pn_font, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))


def style_breaking_bottom(photo, headline, highlight, tag, theme):
    img = cover_crop(photo, W, H) if photo else designed_background(theme)
    img = ImageEnhance.Brightness(img).enhance(0.85).convert("RGBA")

    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        a = 0
        if y > H * 0.35:
            a = int(235 * ((y - H * 0.35) / (H * 0.65)))
        if y < H * 0.14:
            a = max(a, int(150 * (1 - y / (H * 0.14))))
        sd.line([(0, y), (W, y)], fill=(0, 0, 0, a))
    img = Image.alpha_composite(img, shade).convert("RGB")
    draw = ImageDraw.Draw(img)

    draw_header(draw, tag, theme)

    max_w = W - 120
    h_font, h_lines = fit_lines(draw, headline, max_w, 4, 98, 52)
    hl_font, hl_lines = fit_lines(draw, highlight, max_w - 40, 2, 66, 40)

    asc_h, desc_h = h_font.getmetrics()
    lh_h = asc_h + desc_h + 14
    asc_hl, desc_hl = hl_font.getmetrics()
    lh_hl = asc_hl + desc_hl + 20

    total_h = len(h_lines) * lh_h + 36 + len(hl_lines) * lh_hl
    y = H - 110 - total_h

    for line in h_lines:
        tw = draw.textlength(line, font=h_font)
        draw.text(((W - tw) / 2, y), line, font=h_font, fill=(255, 255, 255), stroke_width=4, stroke_fill=(0, 0, 0))
        y += lh_h

    y += 22
    for line in hl_lines:
        tw = draw.textlength(line, font=hl_font)
        x = (W - tw) / 2
        draw.rounded_rectangle([x - 28, y - 6, x + tw + 28, y + asc_hl + desc_hl + 10], radius=14, fill=theme["accent"])
        draw.text((x, y), line, font=hl_font, fill=(0, 0, 0))
        y += lh_hl

    # താഴെ ചെറിയ ലൈൻ
    draw.rectangle([0, H - 18, W, H], fill=theme["primary"])
    return img


def style_magazine_left(photo, headline, highlight, tag, theme):
    img = cover_crop(photo, W, H) if photo else designed_background(theme)
    img = ImageEnhance.Brightness(img).enhance(0.80).convert("RGBA")

    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        if y > H * 0.25:
            a = int(225 * ((y - H * 0.25) / (H * 0.75)))
            sd.line([(0, y), (W, y)], fill=theme["dark"] + (a,))
    img = Image.alpha_composite(img, shade).convert("RGB")
    draw = ImageDraw.Draw(img)

    draw_header(draw, tag, theme)

    x_start = 86
    max_w = W - 150
    h_font, h_lines = fit_lines(draw, headline, max_w, 4, 102, 54)
    hl_font, hl_lines = fit_lines(draw, highlight, max_w, 2, 58, 38)

    asc_h, desc_h = h_font.getmetrics()
    lh_h = asc_h + desc_h + 16
    asc_hl, desc_hl = hl_font.getmetrics()
    lh_hl = asc_hl + desc_hl + 14

    block_h = len(h_lines) * lh_h + 26 + len(hl_lines) * lh_hl
    y_top = H - 120 - block_h

    # ഇടതുവശത്തെ സ്റ്റൈലിഷ് ആക്സന്റ് ബാർ
    draw.rectangle([52, y_top, 66, y_top + block_h], fill=theme["accent"])

    y = y_top
    for line in h_lines:
        draw.text((x_start, y), line, font=h_font, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))
        y += lh_h
    y += 18
    for line in hl_lines:
        draw.text((x_start, y), line, font=hl_font, fill=theme["accent"])
        y += lh_hl
    return img


def style_center_card(photo, headline, highlight, tag, theme):
    img = cover_crop(photo, W, H) if photo else designed_background(theme)
    img = img.filter(ImageFilter.GaussianBlur(4))
    img = ImageEnhance.Brightness(img).enhance(0.75).convert("RGBA")

    card_w, card_margin = W - 120, 60
    tmp_draw = ImageDraw.Draw(img)
    h_font, h_lines = fit_lines(tmp_draw, headline, card_w - 100, 4, 92, 50)
    hl_font, hl_lines = fit_lines(tmp_draw, highlight, card_w - 100, 2, 60, 38)

    asc_h, desc_h = h_font.getmetrics()
    lh_h = asc_h + desc_h + 18
    asc_hl, desc_hl = hl_font.getmetrics()
    lh_hl = asc_hl + desc_hl + 18

    card_h = 110 + len(h_lines) * lh_h + 40 + len(hl_lines) * lh_hl + 60
    cy1 = (H - card_h) // 2 + 40
    cy2 = cy1 + card_h

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle([card_margin, cy1, W - card_margin, cy2], radius=36, fill=theme["dark"] + (210,),
                         outline=theme["accent"] + (230,), width=6)
    img = Image.alpha_composite(img, overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    draw_header(draw, tag, theme)

    y = cy1 + 65
    for line in h_lines:
        tw = draw.textlength(line, font=h_font)
        draw.text(((W - tw) / 2, y), line, font=h_font, fill=(255, 255, 255))
        y += lh_h

    y += 26
    draw.line([(W // 2 - 140, y), (W // 2 + 140, y)], fill=theme["accent"], width=6)
    y += 28
    for line in hl_lines:
        tw = draw.textlength(line, font=hl_font)
        draw.text(((W - tw) / 2, y), line, font=hl_font, fill=theme["accent"])
        y += lh_hl
    return img


def style_split_top_photo(photo, headline, highlight, tag, theme):
    img = Image.new("RGB", (W, H), theme["dark"])
    photo_h = 680
    top_img = cover_crop(photo, W, photo_h) if photo else cover_crop(designed_background(theme), W, photo_h)
    img.paste(top_img, (0, 0))

    draw = ImageDraw.Draw(img)
    # വേർതിരിക്കുന്ന ആക്സന്റ് സ്ട്രിപ്പ്
    draw.rectangle([0, photo_h - 10, W, photo_h + 10], fill=theme["accent"])
    draw_header(draw, tag, theme, align_tag="right")

    max_w = W - 120
    h_font, h_lines = fit_lines(draw, headline, max_w, 4, 92, 50)
    hl_font, hl_lines = fit_lines(draw, highlight, max_w, 2, 62, 38)

    asc_h, desc_h = h_font.getmetrics()
    lh_h = asc_h + desc_h + 14
    asc_hl, desc_hl = hl_font.getmetrics()
    lh_hl = asc_hl + desc_hl + 14

    y = photo_h + 75
    for line in h_lines:
        tw = draw.textlength(line, font=h_font)
        draw.text(((W - tw) / 2, y), line, font=h_font, fill=(255, 255, 255))
        y += lh_h

    y += 28
    for line in hl_lines:
        tw = draw.textlength(line, font=hl_font)
        x = (W - tw) / 2
        draw.rounded_rectangle([x - 24, y - 6, x + tw + 24, y + asc_hl + desc_hl + 8], radius=12, fill=theme["primary"])
        draw.text((x, y), line, font=hl_font, fill=(255, 255, 255))
        y += lh_hl
    return img


STYLES = {
    "breaking_bottom": style_breaking_bottom,
    "magazine_left": style_magazine_left,
    "center_card": style_center_card,
    "split_top_photo": style_split_top_photo,
}


def make_poster(photo, headline, highlight, tag):
    theme = random.choice(COLOR_THEMES)
    style_name = POSTER_STYLE if POSTER_STYLE in STYLES else random.choice(list(STYLES.keys()))
    print(f"പോസ്റ്റർ സ്റ്റൈൽ: {style_name}")
    img = STYLES[style_name](photo, headline, highlight, tag, theme)

    path = "fb_post.jpg"
    img.save(path, quality=95)
    print(f"പോസ്റ്റർ സേവ് ചെയ്തു: {path}")
    return path


# ---------- 5. ഫേസ്ബുക്ക് ----------
def post_to_facebook(image_path, caption):
    print(f"\nഫേസ്ബുക്കിലേക്ക് പോസ്റ്റ് ചെയ്യുന്നു (Graph API {FB_API_VERSION})...")
    url = f"https://graph.facebook.com/{FB_API_VERSION}/me/photos"
    try:
        with open(image_path, "rb") as f:
            r = requests.post(
                url,
                data={"caption": caption, "access_token": FB_PAGE_ACCESS_TOKEN},
                files={"source": f},
                timeout=120,
            )
        print(f"[FB HTTP Status]: {r.status_code}")
        try:
            data = r.json()
        except Exception:
            data = {"error": f"Non-JSON response from Facebook: {r.text}"}
        return r.status_code, data
    except Exception as e:
        traceback.print_exc()
        return 0, {"error": f"Connection error: {e}"}


def main():
    print("========================================")
    print("കുട്ടേട്ടൻ Facebook Auto Poster തുടങ്ങി...")
    print(f"DRY_RUN={DRY_RUN} | POSTER_TEST={POSTER_TEST} | IMAGE_ORDER={IMAGE_ORDER}")
    print("========================================")

    if not features.check("raqm"):
        print("!! libraqm ഇല്ല - മലയാളം കൂട്ടക്ഷരങ്ങൾ പൊട്ടിപ്പോകും.")

    if POSTER_TEST:
        data = {"headline": "ആൻഡ്രോയിഡിൽ APK ഇൻസ്റ്റാൾ ഇനി എളുപ്പമല്ല!",
                "highlight": "ഇത് അറിയാതെ പോകരുത്!", "tag": "ടെക് ന്യൂസ്",
                "caption": "ടെസ്റ്റ്"}
        path = make_poster(None, data["headline"], data["highlight"], data["tag"])
        print("ടെസ്റ്റ് പോസ്റ്റർ സേവ് ചെയ്തു:", path)
        return

    if not GEMINI_API_KEY:
        print("[FATAL ERROR] GEMINI_API_KEY സെറ്റ് ചെയ്തിട്ടില്ല!")
        sys.exit(1)
    if not DRY_RUN and not FB_PAGE_ACCESS_TOKEN:
        print("[FATAL ERROR] FB_PAGE_ACCESS_TOKEN സെറ്റ് ചെയ്തിട്ടില്ല!")
        sys.exit(1)

    topics = get_trending_topics()
    if not topics:
        print("[FATAL ERROR] Google News RSS-ൽ നിന്ന് വാർത്തകൾ കിട്ടിയില്ല.")
        sys.exit(1)

    posted = load_posted()
    data = get_post_content(topics, posted)
    if not data:
        print("[FATAL ERROR] Gemini-യിൽ നിന്ന് പോസ്റ്റ് തയ്യാറാക്കാൻ കഴിഞ്ഞില്ല.")
        sys.exit(1)

    print("\nഹെഡ്‌ലൈൻ:", data["headline"])
    print("ഹൈലൈറ്റ്:", data["highlight"])

    photo = fetch_image(data)
    path = make_poster(photo, data["headline"], data["highlight"], data.get("tag"))
    caption = data["caption"] + LAST_CREDIT["text"]

    if DRY_RUN:
        print("DRY_RUN=1: ഫേസ്ബുക്കിൽ പോസ്റ്റ് ചെയ്തില്ല. fb_post.jpg പരിശോധിക്കുക.")
        return

    status_code, res = post_to_facebook(path, caption)
    print("\nഫേസ്ബുക്ക് പൂർണ്ണ മറുപടി:")
    print(json.dumps(res, indent=2, ensure_ascii=False))

    if status_code == 200 and ("id" in res or "post_id" in res):
        print("\n✅ SUCCESS: ഫേസ്ബുക്കിൽ പോസ്റ്റ് ചെയ്തു!")
        posted.append(data.get("topic_title", data["headline"]))
        save_posted(posted)
    else:
        print("\n❌ FAILED: ഫേസ്ബുക്കിൽ പോസ്റ്റ് ചെയ്യാൻ സാധിച്ചില്ല!")
        err = res.get("error", {}) if isinstance(res, dict) else {}
        if isinstance(err, dict):
            print(f"   Error Code    : {err.get('code')}")
            print(f"   Error Message : {err.get('message')}")
        sys.exit(1)


if __name__ == "__main__":
    main()
