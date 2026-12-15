"""
সব সেটিংস এখানে। গোপন জিনিস (টোকেন, পাসওয়ার্ড) রাখুন `.env` ফাইলে — এই ফাইলে হাত দিতে হবে না।
অগ্রাধিকার: সার্ভারের এনভায়রনমেন্ট ভ্যারিয়েবল (Railway Variables ইত্যাদি) > `.env` ফাইল > নিচের ডিফল্ট।
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env():
    """সহজ .env পাঠক (কোনো এক্সট্রা প্যাকেজ লাগে না)। আগে থেকে সেট করা ভ্যারিয়েবল বদলায় না।"""
    path = os.environ.get("ENV_FILE") or os.path.join(BASE_DIR, ".env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key, val = key.strip(), val.strip()
                if key.startswith("export "):
                    key = key[7:].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                elif " #" in val:
                    val = val.split(" #", 1)[0].strip()
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_env()


def _e(key, default=""):
    return os.environ.get(key, default)


def _i(key, default):
    try:
        return int(float(_e(key, str(default))))
    except ValueError:
        return default


def _b(key, default):
    v = _e(key, "")
    return default if v == "" else v.strip().lower() in ("1", "true", "yes", "on")


# ============ ১. গোপন সেটিংস (.env থেকে আসে) ============
BOT_TOKEN = _e("BOT_TOKEN", "123456:PUT-YOUR-BOT-TOKEN-HERE")
BOT_USERNAME = _e("BOT_USERNAME", "your_bot_username")
BASE_URL = _e("BASE_URL", "https://yourdomain.com").rstrip("/")
ADMIN_PASSWORD = _e("ADMIN_PASSWORD", "change-this-admin-password")
SECRET_KEY = _e("SECRET_KEY", "change-this-to-a-long-random-text")
WEBHOOK_SECRET = _e("WEBHOOK_SECRET", "ChangeThisWebhookSecret123")
ADMIN_IDS = [int(x) for x in _e("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().isdigit()]
SUPPORT_USERNAME = _e("SUPPORT_USERNAME", "your_support_username").lstrip("@")

_PLACEHOLDERS = {"BOT_TOKEN": "123456:PUT-YOUR-BOT-TOKEN-HERE", "ADMIN_PASSWORD": "change-this-admin-password",
                 "SECRET_KEY": "change-this-to-a-long-random-text", "WEBHOOK_SECRET": "ChangeThisWebhookSecret123"}


def unsafe_settings():
    """যে গোপন সেটিংস এখনো ডিফল্ট (মানে বদলানো হয়নি) তাদের নাম।"""
    g = globals()
    return [k for k, v in _PLACEHOLDERS.items() if g.get(k) == v]


# ============ ২. ব্র্যান্ড ============
BRAND = _e("BRAND", "A9X VAULT")
TAGLINE = _e("TAGLINE", "Share. Build. Trade files.")
WELCOME_TEXT = (
    "<b>A9X VAULT</b>\n"
    "<i>Share · Build · Trade</i>\n\n"
    "স্বাগতম, <b>{name}</b>!\n\n"
    "🛒 <b>MARKET</b> › Developer files কিনুন ও বিক্রি করুন\n"
    "🎁 <b>EARN</b> › Channel join করে free credits নিন\n"
    "🔥 <b>DAILY</b> › Bonus claim করে streak বাড়ান\n"
    "👥 <b>INVITE</b> › বন্ধুকে আনুন, credits ও slots পান\n\n"
    "নিচের button থেকে app খুলে শুরু করুন!"
)

# ============ ৩. অর্থনীতি (.env-তে একই নামে দিলে বদলে যাবে) ============
TZ_OFFSET_HOURS = _i("TZ_OFFSET_HOURS", 6)                 # বাংলাদেশ সময়ে "দিন" গোনা হয়
DAILY_BONUS = _i("DAILY_BONUS", 3)
STREAK_BONUS = {3: 2, 7: 5, 14: 10, 30: 25}                # নির্দিষ্ট দিনে এক্সট্রা
REFERRAL_CREDITS = _i("REFERRAL_CREDITS", 10)
REFERRAL_SLOTS = _i("REFERRAL_SLOTS", 3)
CHANNEL_JOIN_REWARD = _i("CHANNEL_JOIN_REWARD", 2)         # চ্যানেলে জয়েন করলে প্রতিজনের ক্রেডিট

AD_URL = _e("AD_URL", "")                                  # বিজ্ঞাপনের লিংক। খালি = বিজ্ঞাপন টাস্ক বন্ধ
AD_REWARD = _i("AD_REWARD", 4)
AD_DAILY_MAX = _i("AD_DAILY_MAX", 10)
AD_WAIT_SECONDS = _i("AD_WAIT_SECONDS", 15)

SELLER_FEE_STARS = _i("SELLER_FEE_STARS", 50)              # সেলার হওয়ার এককালীন ফি
PACKAGES = [                                               # ক্রেডিট টপ-আপ (Stars দিয়ে)
    {"credits": 100, "bonus": 0, "stars": 154},
    {"credits": 300, "bonus": 30, "stars": 462},
    {"credits": 700, "bonus": 100, "stars": 1077},
    {"credits": 1500, "bonus": 300, "stars": 2308},
]
EXCHANGE_CREDITS_PER_STAR = _i("EXCHANGE_CREDITS_PER_STAR", 50)   # ৫০ ক্রেডিট = ১ Star
# Coin → Star বিক্রয় বোনাস: কেউ ফাইল বিক্রি করে Coin (credits) পেলে, সাথে সাথে Star বোনাস পাবে এই রেট অনুযায়ী।
# লিস্টে যত কম coins-এর ধাপ আছে সবই গণনায় থাকে — বিক্রির দামের জন্য সবচেয়ে বড় যে ধাপ দামের চেয়ে কম/সমান, তার রেট ব্যবহার হয়।
# অ্যাডমিন প্যানেল → Coin → Star থেকে Add/Edit/Delete করা যায় (এখানে শুধু ডিফল্ট)।
COIN_TO_STAR_TIERS = [
    {"coins": 100, "stars": 1},
    {"coins": 500, "stars": 5},
    {"coins": 1000, "stars": 12},
]
WITHDRAW_FEE_PERCENT = _i("WITHDRAW_FEE_PERCENT", 10)
WITHDRAW_MIN_STARS = _i("WITHDRAW_MIN_STARS", 10)

# "Sell your Stars" (ইউজার Stars দেয়, আপনি টাকা পাঠান)
ENABLE_SELL_STARS = _b("ENABLE_SELL_STARS", True)
# হোস্টিং কার্ড (হোমপেজে) ও ফোর্স-জয়েন সেটিং — অ্যাডমিন প্যানেল → Settings থেকে বদলানো যায়
HOSTING_ENABLED = _b("HOSTING_ENABLED", True)
HOSTING_TITLE = _e("HOSTING_TITLE", "Free Hosting")
HOSTING_SUB = _e("HOSTING_SUB", "Host your bots 24/7 · Premium plans")
HOSTING_URL = _e("HOSTING_URL", "")
HOSTING_PLANS = _e("HOSTING_PLANS", "")      # প্রতি লাইনে: নাম | দাম | বিবরণ
FORCE_AUTO_APPROVE = _b("FORCE_AUTO_APPROVE", True)  # প্রাইভেট চ্যানেলে রিকোয়েস্ট এলে বট নিজেই অ্যাপ্রুভ করবে
SELL_STARS_OPTIONS = [120, 240, 600, 1200]
STARS_PER_USD = _i("STARS_PER_USD", 120)
BDT_PER_USD = _i("BDT_PER_USD", 130)

MAX_FILE_MB = _i("MAX_FILE_MB", 20)
ALLOWED_EXT = {"apk", "zip", "rar", "7z", "pdf", "py", "js", "sh", "txt", "json", "php", "html", "lua"}
MAX_CR_PRICE = 100000
MAX_STAR_PRICE = 10000

# নতুন ফাইল নোটিফিকেশন (অ্যাডমিন প্যানেল → Settings → Notifications থেকে বদলানো যায়)
FILE_REVIEW = _b("FILE_REVIEW", False)               # true হলে সেলারের নতুন ফাইল Pending থাকবে, অ্যাডমিন Approve করলে লাইভ হবে
NEW_FILE_NOTIFY = _b("NEW_FILE_NOTIFY", True)        # নতুন ফাইল এলে অ্যাপের ভেতরে স্লাইড-ইন পপআপ + বেল লিস্ট
NEW_FILE_TG_PUSH = _b("NEW_FILE_TG_PUSH", True)      # একই সাথে বট থেকে টেলিগ্রামে মেসেজ পাঠাবে

XP_PER_LEVEL = 120
XP = {"daily": 4, "task": 6, "ad": 1, "purchase": 10, "publish": 15, "referral": 20}

# ============ ৪. ব্যাকআপ ============
AUTO_BACKUP_HOURS = _i("AUTO_BACKUP_HOURS", 24)            # কত ঘণ্টা পরপর অটো ব্যাকআপ (০ = বন্ধ)
BACKUP_KEEP = _i("BACKUP_KEEP", 7)                         # সার্ভারে সর্বশেষ কয়টা অটো ব্যাকআপ রাখবে
BACKUP_INCLUDE_FILES = _b("BACKUP_INCLUDE_FILES", True)    # আপলোড করা ফাইলও ব্যাকআপে ঢুকবে কি না
BACKUP_MAX_FILES_MB = _i("BACKUP_MAX_FILES_MB", 60)        # ফাইলগুলো মোট এর চেয়ে বড় হলে শুধু ডাটা ব্যাকআপ হবে
BACKUP_SEND_TELEGRAM = _b("BACKUP_SEND_TELEGRAM", True)    # অটো ব্যাকআপ অ্যাডমিনদের টেলিগ্রামে পাঠাবে
BACKUP_UPLOAD_MB = _i("BACKUP_UPLOAD_MB", 150)             # রিস্টোরে সর্বোচ্চ কত MB-র ব্যাকআপ আপলোড চলবে

# ============ ৫. টেকনিক্যাল ============
# ডাটা কোথায় থাকবে: Railway-তে Volume লাগালে সেটা অটো ব্যবহার হয় (RAILWAY_VOLUME_MOUNT_PATH)।
DATA_DIR = _e("DATA_DIR", _e("RAILWAY_VOLUME_MOUNT_PATH", BASE_DIR))
DB_PATH = os.path.join(DATA_DIR, "data.sqlite3")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
A9X_MODE = _e("A9X_MODE", "") == "1"                       # শুধু নিজের পিসিতে টেস্টের জন্য। হোস্টিংয়ে কখনো নয়!


# ============ ৬. অ্যাডমিন প্যানেল (বটের ভিতর) থেকে বদলানো যায় এমন সেটিংস ============
# এখানে যেগুলো আছে সেগুলো বটের Admin → Settings থেকে বদলানো যায়। বদলালে সাথে সাথে কাজ করে, রিস্টার্ট লাগে না।
# (টোকেন/পাসওয়ার্ড/ADMIN_IDS নিরাপত্তার জন্য শুধু .env থেকে বদলায়।)
import json as _json

EDITABLE = [
    # (key, type, label, group)
    ("BRAND", "str", "Brand name", "Brand"),
    ("TAGLINE", "str", "Tagline", "Brand"),
    ("SUPPORT_USERNAME", "str", "Support username (no @)", "Brand"),
    ("WELCOME_TEXT", "text", "Welcome message — {name} = user's name, HTML allowed", "Brand"),
    ("DAILY_BONUS", "int", "Daily bonus (credits)", "Earning"),
    ("REFERRAL_CREDITS", "int", "Referral reward (credits)", "Earning"),
    ("REFERRAL_SLOTS", "int", "Referral reward (slots)", "Earning"),
    ("CHANNEL_JOIN_REWARD", "int", "Channel join reward (credits)", "Earning"),
    ("AD_URL", "str", "Ad link (empty = ads off)", "Earning"),
    ("AD_REWARD", "int", "Ad reward (credits)", "Earning"),
    ("AD_DAILY_MAX", "int", "Max ads per user per day", "Earning"),
    ("AD_WAIT_SECONDS", "int", "Ad wait time (seconds)", "Earning"),
    ("STREAK_BONUS", "json", 'Streak bonus — JSON, e.g. {"3": 2, "7": 5}', "Earning"),
    ("SELLER_FEE_STARS", "int", "Seller fee (Stars)", "Money"),
    ("EXCHANGE_CREDITS_PER_STAR", "int", "Credits per 1 Star (exchange)", "Money"),
    ("COIN_TO_STAR_TIERS", "json", 'Coin → Star sale bonus tiers — JSON list: [{"coins":100,"stars":1}] '
                                    '(managed from the Coin → Star page; edit here only for raw JSON access)', "Money"),
    ("WITHDRAW_FEE_PERCENT", "int", "Withdraw fee (%)", "Money"),
    ("WITHDRAW_MIN_STARS", "int", "Minimum withdraw (Stars)", "Money"),
    ("ENABLE_SELL_STARS", "bool", "“Sell your Stars” enabled", "Money"),
    ("STARS_PER_USD", "int", "Stars per 1 USD", "Money"),
    ("BDT_PER_USD", "int", "BDT per 1 USD", "Money"),
    ("PACKAGES", "json", 'Credit packages — JSON list: [{"credits":100,"bonus":0,"stars":154}]', "Money"),
    ("SELL_STARS_OPTIONS", "json", "Sell-Stars amounts — JSON list: [120, 240, 600]", "Money"),
    ("MAX_FILE_MB", "int", "Max upload size (MB)", "Files"),
    ("FILE_REVIEW", "bool", "Seller uploads wait as Pending until an admin approves them", "Files"),
    ("HOSTING_ENABLED", "bool", "Show Hosting card on home", "Hosting"),
    ("HOSTING_TITLE", "str", "Hosting card title", "Hosting"),
    ("HOSTING_SUB", "str", "Hosting card subtitle", "Hosting"),
    ("HOSTING_URL", "str", "Hosting site / bot link (https://… — opens from the Hosting page)", "Hosting"),
    ("HOSTING_PLANS", "text", "Hosting plans — one per line: Name | Price | Details", "Hosting"),
    ("FORCE_AUTO_APPROVE", "bool", "Force-join: auto-approve join requests of private channels", "Force join"),
    ("NEW_FILE_NOTIFY", "bool", "New file alert: in-app popup + bell for all users", "Notifications"),
    ("NEW_FILE_TG_PUSH", "bool", "New file alert: also send a Telegram message from the bot", "Notifications"),
]
EDIT_TYPE = {k: t for k, t, _, _ in EDITABLE}
DEFAULTS = {k: globals()[k] for k, _, _, _ in EDITABLE}
_LIMITS = {"EXCHANGE_CREDITS_PER_STAR": (1, 10 ** 6), "WITHDRAW_FEE_PERCENT": (0, 90), "STARS_PER_USD": (1, 10 ** 6),
           "BDT_PER_USD": (1, 10 ** 6), "MAX_FILE_MB": (1, 500), "AD_WAIT_SECONDS": (0, 600)}


def parse_setting(key, raw):
    """অ্যাডমিনের লেখা মান যাচাই করে সঠিক টাইপে ফেরত দেয়। ভুল হলে ValueError।"""
    typ = EDIT_TYPE[key]
    if typ == "int":
        v = int(float(str(raw).strip()))
        lo, hi = _LIMITS.get(key, (0, 10 ** 9))
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        return v
    if typ == "bool":
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if typ == "str":
        v = str(raw).strip()
        return v.lstrip("@") if key == "SUPPORT_USERNAME" else v
    if typ == "text":
        v = str(raw).strip()
        v.format(name="x")  # {name} ছাড়া অন্য {} থাকলে এখানেই ধরা পড়বে
        return v
    data = _json.loads(raw)
    if key == "PACKAGES":
        if not isinstance(data, list) or not 1 <= len(data) <= 8:
            raise ValueError("PACKAGES must be a list of 1–8 items")
        return [{"credits": int(p["credits"]), "bonus": int(p.get("bonus", 0)), "stars": int(p["stars"])} for p in data]
    if key == "SELL_STARS_OPTIONS":
        if not isinstance(data, list) or not data:
            raise ValueError("SELL_STARS_OPTIONS must be a non-empty list of numbers")
        return [int(x) for x in data]
    if key == "STREAK_BONUS":
        if not isinstance(data, dict):
            raise ValueError("STREAK_BONUS must be an object like {\"3\": 2}")
        return {int(k): int(v) for k, v in data.items()}
    if key == "COIN_TO_STAR_TIERS":
        return normalize_tiers(data)
    return data


def normalize_tiers(data):
    """Coin→Star টিয়ারের লিস্ট যাচাই করে, coins অনুযায়ী বাছাই করে, ডুপ্লিকেট coins বাদ দিয়ে ফেরত দেয়।"""
    if not isinstance(data, list) or not 1 <= len(data) <= 50:
        raise ValueError("Tiers must be a list of 1–50 items")
    seen, out = set(), []
    for t in data:
        coins, stars = int(t["coins"]), int(t["stars"])
        if coins <= 0 or stars <= 0:
            raise ValueError("Coins and Stars must both be greater than 0")
        if coins in seen:
            raise ValueError(f"Duplicate tier for {coins} coins")
        seen.add(coins)
        out.append({"coins": coins, "stars": stars})
    out.sort(key=lambda t: t["coins"])
    return out


def coin_to_star(price_cr):
    """price_cr কয়েনের একটা ফাইল বিক্রি হলে কত Star বোনাস হবে — সবচেয়ে বড় প্রযোজ্য ধাপের রেট অনুযায়ী।"""
    best = None
    for t in COIN_TO_STAR_TIERS:
        if price_cr >= t["coins"] and (best is None or t["coins"] > best["coins"]):
            best = t
    if not best:
        return 0
    return (price_cr * best["stars"]) // best["coins"]


def setting_text(key):
    """ফর্মে দেখানোর জন্য বর্তমান মান (টেক্সট)।"""
    v = globals()[key]
    typ = EDIT_TYPE[key]
    if typ == "bool":
        return "1" if v else "0"
    if typ == "json":
        return _json.dumps(v, ensure_ascii=False)
    return str(v)


def apply_overrides(saved):
    """ডিফল্টে ফিরে গিয়ে ডাটাবেসে সেভ করা মানগুলো বসায়।"""
    g = globals()
    for k, v in DEFAULTS.items():
        g[k] = v
    for k, raw in saved.items():
        if k in EDIT_TYPE:
            try:
                g[k] = parse_setting(k, raw)
            except Exception:
                pass
