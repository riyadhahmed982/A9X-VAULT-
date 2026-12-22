# -*- coding: utf-8 -*-
"""
A9X VAULT — সব কোড এই একটাই ফাইলে (main.py)।

আগের আলাদা ফাইলগুলো এখন এখানে ভাগ ভাগ করে আছে:
  CONFIG PART   ← config.py
  TELEGRAM PART ← tg.py
  DATABASE PART ← db.py
  BACKUP PART   ← backup.py
  BOT PART      ← app.py   (বট webhook, Stars পেমেন্ট, Mini App API, অ্যাডমিন প্যানেল)
  STARTUP PART  ← wsgi.py, passenger_wsgi.py, Procfile, railway.json, cron_reminder.py, setup_webhook.py

চালানোর নিয়ম:
  python main.py            → সার্ভার চালু (PORT সেট থাকলে gunicorn, না থাকলে লোকাল 127.0.0.1:8000)
  python main.py setup      → webhook, মেনু বাটন ও কমান্ড সেট (আগের setup_webhook.py)
  python main.py reminder   → দৈনিক রিমাইন্ডার পাঠায়  (আগের cron_reminder.py)
  gunicorn main:app ...     → সরাসরি gunicorn দিয়ে
  cPanel/Passenger          → Startup file = main.py, Entry point = application
"""
import base64
import datetime
import hashlib
import hmac
import json
import json as _json
import os
import random
import re
import secrets
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import uuid
from contextlib import contextmanager
from functools import wraps
from html import escape as html_escape
from urllib.parse import parse_qsl, urlparse

import requests
from flask import (Flask, abort, flash, g, has_request_context, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

# ==========================================================================
# --- CONFIG PART ---
# সব সেটিংস (আগের config.py)
# ==========================================================================
# সব সেটিংস এখানে। গোপন জিনিস (টোকেন, পাসওয়ার্ড) রাখুন `config.env` ফাইলে — এই ফাইলে হাত দিতে হবে না।
# অগ্রাধিকার: সার্ভারের এনভায়রনমেন্ট ভ্যারিয়েবল (Railway Variables ইত্যাদি) > `config.env` (বা পুরনো `.env`) ফাইল > নিচের ডিফল্ট।

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(path):
    """সহজ .env পাঠক (কোনো এক্সট্রা প্যাকেজ লাগে না)। আগে থেকে সেট করা ভ্যারিয়েবল বদলায় না।"""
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


def _load_env():
    """`config.env` (প্রথম পছন্দ) এবং পুরনো `.env` — দুটোই পড়ে; আগে পড়া মান অগ্রাধিকার পায়।
    `ENV_FILE` সেট করা থাকলে শুধু ওই ফাইলটাই পড়ে।"""
    if os.environ.get("ENV_FILE"):
        _load_env_file(os.environ["ENV_FILE"])
    else:
        for name in ("config.env", ".env"):
            _load_env_file(os.path.join(BASE_DIR, name))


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
BOT_USERNAME = _e("BOT_USERNAME", "your_bot_username").strip().lstrip("@")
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

# বিজ্ঞাপন: এখন Admin → Ad sites থেকে একাধিক Short-Link সাইট (VP Link, Air Link ...) যোগ করা হয়; আগের AD_URL আর লাগে না।
AD_REWARD = _i("AD_REWARD", 4)
AD_WAIT_SECONDS = _i("AD_WAIT_SECONDS", 15)               # লিংক বানানো আর ফিরে আসার মধ্যে অন্তত এত সেকেন্ড লাগতে হবে (০ = বন্ধ)
AD_LINK_TTL_MIN = _i("AD_LINK_TTL_MIN", 60)               # জেনারেট করা লিংক এত মিনিট পর্যন্ত চলবে, তারপর মেয়াদ শেষ

SELLER_FEE_STARS = _i("SELLER_FEE_STARS", 50)              # সেলার হওয়ার এককালীন ফি
PACKAGES = [                                               # ক্রেডিট টপ-আপ (Stars দিয়ে)
    {"credits": 100, "bonus": 0, "stars": 154},
    {"credits": 300, "bonus": 30, "stars": 462},
    {"credits": 700, "bonus": 100, "stars": 1077},
    {"credits": 1500, "bonus": 300, "stars": 2308},
]
EXCHANGE_CREDITS_PER_STAR = _i("EXCHANGE_CREDITS_PER_STAR", 50)   # ৫০ ক্রেডিট = ১ Star
# Coin → Star অটো রিওয়ার্ড: সেলার ফাইল বিক্রি করে Coin (credits) জমান। জমা Coin যতবার COIN_STAR_COINS পূর্ণ হয়,
# প্রতিবার অটোমেটিক COIN_STAR_STARS Star ওয়ালেটে যোগ হয় (ডিফল্ট: 100 Coin = 10 Star)।
# বাড়তি Coin পরের রাউন্ডে জমা থাকে। অ্যাডমিন প্যানেল → Coin → Star থেকে বদলানো যায়।
COIN_STAR_COINS = _i("COIN_STAR_COINS", 100)
COIN_STAR_STARS = _i("COIN_STAR_STARS", 10)
WITHDRAW_FEE_PERCENT = _i("WITHDRAW_FEE_PERCENT", 10)
WITHDRAW_MIN_STARS = _i("WITHDRAW_MIN_STARS", 10)

# প্রিমিয়াম VIP: ওয়ালেট পেজের Premium VIP কার্ড — Stars দিয়ে কেনা যায়, মেয়াদ শেষ হলে অটো বন্ধ হয়ে যায়
# (অ্যাডমিন প্যানেল → Settings → VIP থেকে বদলানো যায়)
VIP_30_STARS = _i("VIP_30_STARS", 150)             # 30 দিনের VIP-এর দাম (Stars)
VIP_90_STARS = _i("VIP_90_STARS", 400)             # 90 দিনের VIP-এর দাম (Stars)
VIP_DISCOUNT_PERCENT = _i("VIP_DISCOUNT_PERCENT", 20)       # VIP থাকলে প্রতিটি ফাইলে এই % ছাড়
VIP_DAILY_BONUS_CREDITS = _i("VIP_DAILY_BONUS_CREDITS", 5)  # VIP থাকলে ডেইলি ক্লেইমে বাড়তি এই ক্রেডিট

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

# নোটিফিকেশন চ্যানেল (অ্যাডমিন প্যানেল → Notification Channel থেকে বদলানো যায়)
NC_CHANNEL = _e("NC_CHANNEL", "")                     # @a9xfiles বা -100… চ্যাট আইডি
NC_ENABLED = _b("NC_ENABLED", False)                  # ON হলে প্রতিটা নতুন ফাইল চ্যানেলে অটো পোস্ট হবে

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
    ("AD_REWARD", "int", "Ad reward (credits) — ad sites are added in the Ad sites tab", "Earning"),
    ("AD_WAIT_SECONDS", "int", "Ad minimum time (seconds) — a link finished faster than this is rejected (0 = off)", "Earning"),
    ("STREAK_BONUS", "json", 'Streak bonus — JSON, e.g. {"3": 2, "7": 5}', "Earning"),
    ("SELLER_FEE_STARS", "int", "Seller fee (Stars)", "Money"),
    ("EXCHANGE_CREDITS_PER_STAR", "int", "Credits per 1 Star (exchange)", "Money"),
    ("COIN_STAR_COINS", "int", "Coin → Star: every this many Coins collected from sales…", "Money"),
    ("COIN_STAR_STARS", "int", "Coin → Star: …the seller automatically gets this many Stars", "Money"),
    ("WITHDRAW_FEE_PERCENT", "int", "Withdraw fee (%)", "Money"),
    ("WITHDRAW_MIN_STARS", "int", "Minimum withdraw (Stars)", "Money"),
    ("ENABLE_SELL_STARS", "bool", "“Sell your Stars” enabled", "Money"),
    ("STARS_PER_USD", "int", "Stars per 1 USD", "Money"),
    ("BDT_PER_USD", "int", "BDT per 1 USD", "Money"),
    ("PACKAGES", "json", 'Credit packages — JSON list: [{"credits":100,"bonus":0,"stars":154}]', "Money"),
    ("SELL_STARS_OPTIONS", "json", "Sell-Stars amounts — JSON list: [120, 240, 600]", "Money"),
    ("VIP_30_STARS", "int", "Premium VIP price — 30 days (Stars)", "VIP"),
    ("VIP_90_STARS", "int", "Premium VIP price — 90 days (Stars)", "VIP"),
    ("VIP_DISCOUNT_PERCENT", "int", "VIP discount on every file (%)", "VIP"),
    ("VIP_DAILY_BONUS_CREDITS", "int", "VIP extra credits on daily claim", "VIP"),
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
           "BDT_PER_USD": (1, 10 ** 6), "COIN_STAR_COINS": (1, 10 ** 7), "COIN_STAR_STARS": (1, 10 ** 6), "MAX_FILE_MB": (1, 500), "AD_WAIT_SECONDS": (0, 600),
           "VIP_30_STARS": (1, 10 ** 6), "VIP_90_STARS": (1, 10 ** 6), "VIP_DISCOUNT_PERCENT": (0, 90), "VIP_DAILY_BONUS_CREDITS": (0, 10 ** 6)}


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
    return data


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


# ==========================================================================
# --- TELEGRAM PART ---
# Telegram Bot API হেল্পার (আগের tg.py)
# ==========================================================================
# Telegram Bot API-এর ছোট হেল্পার (শুধু requests লাগে)।

TG_API = "https://api.telegram.org/bot{}/{}"


def tg_call(method, files=None, **params):
    data = {k: (json.dumps(v) if isinstance(v, (dict, list, bool)) else v) for k, v in params.items() if v is not None}
    try:
        r = requests.post(TG_API.format(BOT_TOKEN, method), data=data, files=files, timeout=30)
        return r.json()
    except Exception as e:  # নেটওয়ার্ক সমস্যা হলে অ্যাপ যেন না ভাঙে
        return {"ok": False, "description": str(e)}


BTN_STYLES = ("primary", "success", "danger")   # Bot API 9.4: primary = নীল, success = সবুজ, danger = লাল


def tg_btn(text, style=None, **kw):
    """রঙিন বাটন। style: primary (নীল) / success (সবুজ) / danger (লাল)। পুরনো Telegram অ্যাপে রঙ ছাড়াই দেখায়, কাজ করে।"""
    b = {"text": text, **kw}
    if style in BTN_STYLES:
        b["style"] = style
    return b


def tg_send_message(chat_id, text, kb=None):
    return tg_call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=kb)


def tg_send_photo(chat_id, path, caption, kb=None):
    with open(path, "rb") as f:
        return tg_call("sendPhoto", files={"photo": f}, chat_id=chat_id, caption=caption,
                    parse_mode="HTML", reply_markup=kb)


def tg_send_document(chat_id, path, filename, caption=""):
    with open(path, "rb") as f:
        return tg_call("sendDocument", files={"document": (filename, f)}, chat_id=chat_id,
                    caption=caption, parse_mode="HTML")


def tg_invoice_link(title, description, payload, stars):
    r = tg_call("createInvoiceLink", title=title[:32], description=description[:255], payload=payload,
             currency="XTR", prices=[{"label": title[:32], "amount": int(stars)}])
    return r.get("result") if r.get("ok") else None


def tg_refund(user_id, charge_id):
    r = tg_call("refundStarPayment", user_id=user_id, telegram_payment_charge_id=charge_id)
    return bool(r.get("ok")), r.get("description", "")


def tg_is_member(chat_ref, user_id):
    """(True/False/None) — None মানে যাচাই করা যায়নি (বট চ্যানেলের অ্যাডমিন নয়)।"""
    r = tg_call("getChatMember", chat_id=chat_ref, user_id=user_id)
    if not r.get("ok"):
        return None
    return r["result"].get("status") in ("member", "administrator", "creator", "restricted")


def tg_open_kb(text="Open"):
    return {"inline_keyboard": [[tg_btn(text, "primary", web_app={"url": BASE_URL + "/app"})]]}


def tg_file_kb(fid, text="View Now"):
    """নতুন ফাইলের মেসেজের বাটন: চাপলে Mini App সরাসরি ওই ফাইলে খোলে।"""
    return {"inline_keyboard": [[tg_btn("🔥 " + text, "success", web_app={"url": f"{BASE_URL}/app?file={int(fid)}"})]]}


def tg_send_message_retry(chat_id, text, kb=None):
    """ব্রডকাস্টের জন্য: টেলিগ্রাম 429 (too many requests) দিলে অপেক্ষা করে একবার আবার চেষ্টা।"""
    import time
    r = tg_send_message(chat_id, text, kb)
    if not r.get("ok") and r.get("error_code") == 429:
        time.sleep(min(int((r.get("parameters") or {}).get("retry_after", 2)), 30) + 1)
        r = tg_send_message(chat_id, text, kb)
    return r


def tg_setup_commands():
    """সবার জন্য /start, /help। অ্যাডমিনের চ্যাটে অতিরিক্ত /admin (অন্য কেউ মেনুতে দেখে না)।"""
    base = [{"command": "start", "description": "Open " + BRAND},
            {"command": "help", "description": "How it works"}]
    out = [tg_call("setMyCommands", commands=base)]
    for aid in ADMIN_IDS:
        out.append(tg_call("setMyCommands", commands=base + [{"command": "admin", "description": "Admin panel"}],
                        scope={"type": "chat", "chat_id": aid}))
    return out


def tg_setup():
    """webhook, মেনু বাটন, কমান্ড — একবার চালালেই হয়।"""
    out = []
    out.append(tg_call("setWebhook", url=BASE_URL + "/webhook", secret_token=WEBHOOK_SECRET,
                    allowed_updates=["message", "callback_query", "pre_checkout_query", "chat_join_request"], drop_pending_updates=True))
    out.append(tg_call("setChatMenuButton", menu_button={"type": "web_app", "text": "Open",
                                                      "web_app": {"url": BASE_URL + "/app"}}))
    out += tg_setup_commands()
    return out


# ==========================================================================
# --- DATABASE PART ---
# SQLite ডাটাবেস (আগের db.py)
# ==========================================================================
# SQLite ডাটাবেস: টেবিল + নিরাপদ ওয়ালেট হেল্পার।

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT '', role TEXT DEFAULT 'member',
  credits INTEGER DEFAULT 0, stars INTEGER DEFAULT 0, xp INTEGER DEFAULT 0,
  lang TEXT DEFAULT 'bn', reminder INTEGER DEFAULT 1, banned INTEGER DEFAULT 0, referred_by INTEGER,
  slots INTEGER DEFAULT 0, slots_earned INTEGER DEFAULT 0,
  streak INTEGER DEFAULT 0, best_streak INTEGER DEFAULT 0, last_bonus TEXT DEFAULT '',
  credits_earned INTEGER DEFAULT 0, tasks_done INTEGER DEFAULT 0,
  sales_cr INTEGER DEFAULT 0, stars_earned INTEGER DEFAULT 0,
  hidden_badges TEXT DEFAULT '', ad_started INTEGER DEFAULT 0, last_remind TEXT DEFAULT '',
  vip_until INTEGER DEFAULT 0,
  created_at INTEGER);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY AUTOINCREMENT, seller_id INTEGER, title TEXT, ftype TEXT, filename TEXT, path TEXT,
  size INTEGER DEFAULT 0, price_cr INTEGER DEFAULT 0, price_stars INTEGER DEFAULT 0,
  downloads INTEGER DEFAULT 0, rating_sum INTEGER DEFAULT 0, rating_cnt INTEGER DEFAULT 0,
  status TEXT DEFAULT 'active', created_at INTEGER);
CREATE TABLE IF NOT EXISTS purchases(user_id INTEGER, file_id INTEGER, created_at INTEGER, PRIMARY KEY(user_id,file_id));
CREATE TABLE IF NOT EXISTS saved(user_id INTEGER, file_id INTEGER, PRIMARY KEY(user_id,file_id));
CREATE TABLE IF NOT EXISTS ratings(user_id INTEGER, file_id INTEGER, stars INTEGER, PRIMARY KEY(user_id,file_id));
CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY AUTOINCREMENT, file_id INTEGER, user_id INTEGER,
  reason TEXT, status TEXT DEFAULT 'open', created_at INTEGER);
CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, type TEXT,
  amount INTEGER, unit TEXT DEFAULT 'cr', note TEXT DEFAULT '', created_at INTEGER);
CREATE INDEX IF NOT EXISTS tx_user ON transactions(user_id, id);
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, ref TEXT,
  stars INTEGER, charge_id TEXT UNIQUE, status TEXT DEFAULT 'created', created_at INTEGER);
CREATE TABLE IF NOT EXISTS seller_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, charge_id TEXT,
  status TEXT DEFAULT 'pending', created_at INTEGER);
CREATE TABLE IF NOT EXISTS star_sales(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, stars INTEGER, bdt INTEGER,
  usd REAL, country TEXT, method TEXT, account TEXT, charge_id TEXT, status TEXT DEFAULT 'pending', created_at INTEGER);
CREATE TABLE IF NOT EXISTS withdrawals(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, stars INTEGER, bdt INTEGER,
  method TEXT, account TEXT, status TEXT DEFAULT 'pending', created_at INTEGER);
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_ref TEXT, title TEXT, kind TEXT DEFAULT 'public',
  link TEXT, reward INTEGER DEFAULT 2, spots INTEGER DEFAULT 0, joined INTEGER DEFAULT 0, owner_id INTEGER,
  status TEXT DEFAULT 'active', created_at INTEGER);
CREATE TABLE IF NOT EXISTS channel_joins(user_id INTEGER, channel_id INTEGER, PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS force_channels(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_ref TEXT, title TEXT,
  kind TEXT DEFAULT 'public', link TEXT, status TEXT DEFAULT 'active', created_at INTEGER);
CREATE TABLE IF NOT EXISTS force_requests(user_id INTEGER, force_id INTEGER, created_at INTEGER, PRIMARY KEY(user_id,force_id));
CREATE TABLE IF NOT EXISTS promo(code TEXT PRIMARY KEY, credits INTEGER, max_uses INTEGER DEFAULT 0, used INTEGER DEFAULT 0,
  active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS promo_uses(code TEXT, user_id INTEGER, PRIMARY KEY(code,user_id));
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT,
  read INTEGER DEFAULT 0, created_at INTEGER);
CREATE TABLE IF NOT EXISTS file_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT,
  votes INTEGER DEFAULT 0, status TEXT DEFAULT 'open', created_at INTEGER);
CREATE TABLE IF NOT EXISTS request_votes(request_id INTEGER, user_id INTEGER, PRIMARY KEY(request_id,user_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ad_views(user_id INTEGER, day TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(user_id,day));
CREATE TABLE IF NOT EXISTS ad_sites(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, domain TEXT, host TEXT, api_key TEXT,
  enabled INTEGER DEFAULT 1, created_at INTEGER);
CREATE TABLE IF NOT EXISTS ad_links(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, link_token TEXT UNIQUE,
  site_id INTEGER, site_name TEXT, site_host TEXT, short_url TEXT DEFAULT '', status TEXT DEFAULT 'pending',
  created_at INTEGER, visited_at INTEGER, completed_at INTEGER);
CREATE INDEX IF NOT EXISTS adl_user ON ad_links(user_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS adl_once ON ad_links(user_id, site_host) WHERE status='completed';
CREATE TABLE IF NOT EXISTS referrals(referred_id INTEGER PRIMARY KEY, referrer_id INTEGER, status TEXT DEFAULT 'pending',
  created_at INTEGER, paid_at INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ref_referrer ON referrals(referrer_id, status);
CREATE TABLE IF NOT EXISTS channel_posts(file_id INTEGER PRIMARY KEY, chat_ref TEXT, message_id INTEGER DEFAULT 0, created_at INTEGER);
CREATE TABLE IF NOT EXISTS notify_channels(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_ref TEXT UNIQUE COLLATE NOCASE,
  title TEXT DEFAULT '', enabled INTEGER DEFAULT 1, error TEXT DEFAULT '', error_at INTEGER DEFAULT 0, created_at INTEGER);
CREATE TABLE IF NOT EXISTS channel_sends(file_id INTEGER, channel_id INTEGER, message_id INTEGER DEFAULT 0, created_at INTEGER,
  PRIMARY KEY(file_id, channel_id));
CREATE TABLE IF NOT EXISTS sales_channels(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_ref TEXT UNIQUE COLLATE NOCASE,
  title TEXT DEFAULT '', enabled INTEGER DEFAULT 1, error TEXT DEFAULT '', error_at INTEGER DEFAULT 0, created_at INTEGER);
CREATE TABLE IF NOT EXISTS sales_sends(user_id INTEGER, file_id INTEGER, channel_id INTEGER, message_id INTEGER DEFAULT 0,
  created_at INTEGER, PRIMARY KEY(user_id, file_id, channel_id));
"""


def db_connect():
    c = sqlite3.connect(DB_PATH, timeout=20, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=20000")
    return c


def nc_migrate(c):
    """আগের একটাই চ্যানেল (NC_CHANNEL) নতুন তালিকায় আনে।"""
    saved = {r[0]: r[1] for r in c.execute("SELECT key,value FROM settings WHERE key IN ('NC_CHANNEL','NC_ENABLED')")}
    ref = (saved.get("NC_CHANNEL", NC_CHANNEL) or "").strip()
    if not ref:
        return
    on = str(saved.get("NC_ENABLED", "1" if NC_ENABLED else "0")).lower() in ("1", "true", "yes", "on")
    c.execute("INSERT OR IGNORE INTO notify_channels(chat_ref,enabled,created_at) VALUES(?,?,?)",
              (ref, int(on), int(time.time())))


def db_init():
    c = db_connect()
    first_run = not c.execute("SELECT 1 FROM sqlite_master WHERE name='notify_channels'").fetchone()
    c.executescript(DB_SCHEMA)
    if first_run:
        nc_migrate(c)
    # পুরনো ডাটাবেসে নতুন কলাম যোগ (ডেসক্রিপশন, লাইভ ডেমো, টিউটোরিয়াল ভিডিও)
    have = {r[1] for r in c.execute("PRAGMA table_info(files)").fetchall()}
    for col in ("descr", "demo", "video"):
        if col not in have:
            c.execute(f"ALTER TABLE files ADD COLUMN {col} TEXT DEFAULT ''")
    # নোটিফিকেশন: ধরন (drop = নতুন ফাইল) + ফাইল আইডি; ইউজারের সাউন্ড/ভাইব্রেশন/টেলিগ্রাম-পুশ পছন্দ
    nh = {r[1] for r in c.execute("PRAGMA table_info(notifications)").fetchall()}
    if "kind" not in nh:
        c.execute("ALTER TABLE notifications ADD COLUMN kind TEXT DEFAULT ''")
    if "file_id" not in nh:
        c.execute("ALTER TABLE notifications ADD COLUMN file_id INTEGER DEFAULT 0")
    uh = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
    for col in ("n_sound", "n_vibe", "n_push"):
        if col not in uh:
            c.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER DEFAULT 1")
    if "first_name" not in uh:
        c.execute("ALTER TABLE users ADD COLUMN first_name TEXT DEFAULT ''")
    # Coin → Star: পরের Star-এর জন্য জমা হওয়া Coin (০ থেকে COIN_STAR_COINS-1)
    if "coin_pool" not in uh:
        c.execute("ALTER TABLE users ADD COLUMN coin_pool INTEGER DEFAULT 0")
    # প্রিমিয়াম VIP: মেয়াদ শেষের unix timestamp (০ বা অতীত = VIP নয়)
    if "vip_until" not in uh:
        c.execute("ALTER TABLE users ADD COLUMN vip_until INTEGER DEFAULT 0")
    if "badge_mode" not in uh:  # ব্যাজ: 'auto' (সিস্টেম সেরা ৩টি বাছে) বা 'manual' (ইউজার নিজে বাছে)
        c.execute("ALTER TABLE users ADD COLUMN badge_mode TEXT DEFAULT 'auto'")
    # পুরনো সিস্টেমে 'review'-এ আটকে থাকা রেফার এখন সাধারণ pending: বন্ধু ডেইলি বোনাস ক্লেম করলেই অ্যাপ্রুভ হবে
    c.execute("UPDATE referrals SET status='pending' WHERE status='review'")
    c.execute("CREATE INDEX IF NOT EXISTS notif_user ON notifications(user_id, id)")
    c.close()


def db_get():
    if has_request_context():
        if "db" not in g:
            g.db = db_connect()
        return g.db
    return db_connect()


def db_close(_=None):
    c = g.pop("db", None)
    if c:
        c.close()


@contextmanager
def db_tx(c):
    """সব বা কিছুই না: মাঝখানে এরর হলে পুরো লেনদেন বাতিল।"""
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def db_one(c, sql, args=()):
    r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def db_rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


DB_EARN_TYPES = {"daily", "streak", "referral", "task", "ad", "promo"}


def db_adjust(c, uid, delta, ttype, note="", unit="cr"):
    """ব্যালেন্স বদলায় ও লেনদেন লিখে। ব্যালেন্স মাইনাসে যাবে এমন হলে False দেয়।"""
    col = "credits" if unit == "cr" else "stars"
    cur = c.execute(f"UPDATE users SET {col}={col}+? WHERE id=? AND {col}+?>=0", (delta, uid, delta))
    if cur.rowcount == 0:
        return False
    if unit == "cr" and delta > 0 and ttype in DB_EARN_TYPES:
        c.execute("UPDATE users SET credits_earned=credits_earned+? WHERE id=?", (delta, uid))
    c.execute("INSERT INTO transactions(user_id,type,amount,unit,note,created_at) VALUES(?,?,?,?,?,?)",
              (uid, ttype, delta, unit, note, int(time.time())))
    return True


def db_notify(c, uid, text):
    c.execute("INSERT INTO notifications(user_id,text,created_at) VALUES(?,?,?)", (uid, text, int(time.time())))


def db_add_sale_coins(c, uid, coins):
    """সেলারের বিক্রির Coin জমা করে। জমা Coin COIN_STAR_COINS পূর্ণ হলেই অটো COIN_STAR_STARS Star ওয়ালেটে যোগ হয়
    (বাড়তি Coin পরের রাউন্ডে থেকে যায়)। চলমান tx-এর ভেতরে ডাকতে হবে। যত Star যোগ হলো তা ফেরত দেয় (০ হলে কিছু না)।"""
    unit, reward = max(1, int(COIN_STAR_COINS)), max(1, int(COIN_STAR_STARS))
    if coins <= 0:
        return 0
    row = c.execute("SELECT COALESCE(coin_pool,0) FROM users WHERE id=?", (uid,)).fetchone()
    if row is None:
        return 0
    total = row[0] + coins
    rounds, pool = divmod(total, unit)
    c.execute("UPDATE users SET coin_pool=? WHERE id=?", (pool, uid))
    stars = rounds * reward
    if stars > 0:
        db_adjust(c, uid, stars, "bonus", f"Coin→Star reward: {rounds}×{unit} coins", unit="stars")
        c.execute("UPDATE users SET stars_earned=stars_earned+? WHERE id=?", (stars, uid))
        c.execute("INSERT INTO notifications(user_id,text,kind,created_at) VALUES(?,?,?,?)",
                  (uid, f"🎉 You Earned {stars} Stars!", "reward", int(time.time())))
    return stars


# ==========================================================================
# --- BACKUP PART ---
# ব্যাকআপ ও রিস্টোর (আগের backup.py)
# ==========================================================================
# বটের সব ডাটার ব্যাকআপ (.json) ও রিস্টোর।
#
# ব্যাকআপ ফাইলে থাকে: সব টেবিল (ইউজার, ব্যালেন্স, লেনদেন, ফাইল, চ্যানেল, প্রোমো ...)
# এবং (চাইলে) আপলোড করা ফাইলগুলো। `.env` সেটিংস ব্যাকআপে থাকে না — ওটা আলাদা সংরক্ষণ করুন।

BACKUP_FORMAT = "a9xbot-backup"
BACKUP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,118}\.json$")
_backup_lock = threading.Lock()
_backup_last_check = 0.0


def backup_dir():
    d = os.path.join(DATA_DIR, "backups")
    os.makedirs(d, exist_ok=True)
    return d


def backup_safe_name(name):
    """ফোল্ডার ছেড়ে বেরোনোর চেষ্টা (../) আটকায়।"""
    return name if name and BACKUP_NAME_RE.match(name) and ".." not in name else None


def _backup_tables(c):
    return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def backup_resolve_path(p):
    """ফাইলের আসল জায়গা খোঁজে (হোস্ট বদলালে পুরনো পাথ কাজ করে না, তাই নামটা দিয়ে খোঁজা হয়)।"""
    if not p:
        return None
    if os.path.exists(p):
        return p
    alt = os.path.join(UPLOAD_DIR, os.path.basename(p))
    return alt if os.path.exists(alt) else None


# ছবি (লোগো, ব্যানার, ওয়েলকাম পিকচার) ডাটাবেসে নয়, ফোল্ডারে থাকে — তাই আলাদা করে ব্যাকআপে নিতে হয়।
# boot restore অ্যাপের বাকি অংশ লোড হওয়ার আগেই চলে, তাই এখানে BANNER_* ব্যবহার করা হয়নি।
BACKUP_MEDIA_RE = re.compile(r"^(welcome\.jpg|banners/[A-Za-z0-9_-]{1,40}\.(png|jpg|jpeg|webp|gif))$")


def backup_media():
    """{"banners/logo.png": base64, "welcome.jpg": base64}"""
    paths = {}
    bdir = os.path.join(DATA_DIR, "banners")
    if os.path.isdir(bdir):
        for n in sorted(os.listdir(bdir)):
            paths["banners/" + n] = os.path.join(bdir, n)
    for p in (os.path.join(DATA_DIR, "welcome.jpg"), os.path.join(BASE_DIR, "static", "welcome.jpg")):
        if os.path.exists(p):
            paths["welcome.jpg"] = p
            break
    out = {}
    for name, p in paths.items():
        if BACKUP_MEDIA_RE.match(name) and os.path.isfile(p):
            with open(p, "rb") as fh:
                out[name] = base64.b64encode(fh.read()).decode()
    return out


def backup_restore_media(media):
    """ছবিগুলো ব্যাকআপের অবস্থায় ফিরিয়ে আনে। কয়টা ছবি বসানো হলো তা ফেরত দেয়।"""
    blobs = {n: base64.b64decode(b) for n, b in media.items() if BACKUP_MEDIA_RE.match(n)}
    bdir = os.path.join(DATA_DIR, "banners")
    os.makedirs(bdir, exist_ok=True)
    old = ["banners/" + n for n in os.listdir(bdir)] + ["welcome.jpg"]
    for name, data in blobs.items():
        with open(os.path.join(DATA_DIR, name), "wb") as fh:
            fh.write(data)
    for name in old:  # ব্যাকআপে ছিল না এমন ছবি সরানো হয় (restore-এর আগের কপি pre-restore ফাইলে থাকে)
        p = os.path.join(DATA_DIR, name)
        if name not in blobs and BACKUP_MEDIA_RE.match(name) and os.path.isfile(p):
            os.remove(p)
    return len(blobs)


def backup_uploads_bytes():
    c = db_connect()
    try:
        total = 0
        for (p,) in c.execute("SELECT path FROM files"):
            rp = backup_resolve_path(p)
            if rp:
                total += os.path.getsize(rp)
        return total
    finally:
        c.close()


def _backup_write(path, include_files):
    c = db_connect()
    try:
        c.execute("BEGIN")  # পুরো পড়াটা একই মুহূর্তের ছবি থেকে
        data = {t: [dict(r) for r in c.execute(f'SELECT * FROM "{t}"')] for t in _backup_tables(c)}
        c.execute("COMMIT")
    finally:
        c.close()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"format":%s,"version":1,"created_at":%d,"brand":%s,"include_files":%s,"tables":' % (
            json.dumps(BACKUP_FORMAT), int(time.time()), json.dumps(BRAND, ensure_ascii=False),
            "true" if include_files else "false"))
        json.dump(data, fh, ensure_ascii=False)
        fh.write(',"media":')
        json.dump(backup_media(), fh)
        if include_files:
            fh.write(',"files_data":{')
            first = True
            for f in data.get("files", []):
                rp = backup_resolve_path(f.get("path"))
                if not rp:
                    continue
                with open(rp, "rb") as src:  # একবারে একটাই ফাইল মেমোরিতে
                    blob = base64.b64encode(src.read()).decode()
                fh.write(("" if first else ",") + json.dumps(str(f["id"])) + ":" + json.dumps(blob))
                first = False
            fh.write("}")
        fh.write("}")
    return {t: len(v) for t, v in data.items()}


def backup_make(kind="manual", include_files=False):
    """ব্যাকআপ বানিয়ে সার্ভারের backups/ ফোল্ডারে রাখে।"""
    if include_files and backup_uploads_bytes() > BACKUP_MAX_FILES_MB * 1024 * 1024:
        raise ValueError(f"আপলোড করা ফাইল {BACKUP_MAX_FILES_MB} MB-র বেশি, তাই ফাইলসহ ব্যাকআপ হবে না। "
                         "শুধু ডাটা ব্যাকআপ নিন।")
    stamp = (datetime.datetime.utcnow() + datetime.timedelta(hours=TZ_OFFSET_HOURS)).strftime("%Y%m%d-%H%M%S")
    suffix = "-files" if include_files else ""
    name, k = f"{kind}-{stamp}{suffix}.json", 1
    while os.path.exists(os.path.join(backup_dir(), name)):  # একই সেকেন্ডে দুবার হলে ওভাররাইট নয়
        k += 1
        name = f"{kind}-{stamp}-{k}{suffix}.json"
    path = os.path.join(backup_dir(), name)
    counts = _backup_write(path, include_files)
    return {"name": name, "path": path, "size": os.path.getsize(path), "counts": counts}


def _backup_kind(name):
    m = re.match(r"^(pre-restore|auto|manual)-", name)
    return m.group(1) if m else name.split("-", 1)[0]


def backup_list():
    out = []
    for n in os.listdir(backup_dir()):
        if backup_safe_name(n):
            p = os.path.join(backup_dir(), n)
            out.append({"name": n, "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p)),
                        "files": n.endswith("-files.json"), "kind": _backup_kind(n)})
    return sorted(out, key=lambda b: b["mtime"], reverse=True)


def backup_delete(name):
    n = backup_safe_name(name)
    if not n:
        return False
    p = os.path.join(backup_dir(), n)
    if os.path.exists(p):
        os.remove(p)
        return True
    return False


def backup_rotate():
    """শুধু অটো ব্যাকআপ পুরনো হলে মোছে। ম্যানুয়াল ও pre-restore কখনো মোছে না।"""
    autos = [b for b in backup_list() if b["kind"] == "auto"]
    for b in autos[max(BACKUP_KEEP, 1):]:
        backup_delete(b["name"])


# ---------------------------------------------------------------- রিস্টোর
def backup_restore_data(obj):
    """ব্যাকআপ থেকে সব ডাটা ফিরিয়ে আনে (বর্তমান ডাটা মুছে)। এরর হলে কিছুই বদলায় না।"""
    if not isinstance(obj, dict) or obj.get("format") != BACKUP_FORMAT or not isinstance(obj.get("tables"), dict):
        raise ValueError("এটা এই বটের বৈধ ব্যাকআপ ফাইল নয়।")
    snap = backup_make("pre-restore", include_files=False)["name"]  # ভুল হলে ফেরত যাওয়ার জন্য
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    c = db_connect()
    counts = {}
    try:
        current = _backup_tables(c)
        c.execute("BEGIN IMMEDIATE")
        try:
            for t in current:
                if t in ("notify_channels", "channel_sends", "sales_channels", "sales_sends") and t not in obj["tables"]:
                    continue  # পুরনো ব্যাকআপে এই টেবিল নেই, তাই এখনকার চ্যানেল তালিকা মুছব না
                c.execute(f'DELETE FROM "{t}"')
            for t, rows in obj["tables"].items():
                if t not in current or not isinstance(rows, list):
                    continue
                cols = {r[1] for r in c.execute(f'PRAGMA table_info("{t}")')}
                n = 0
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    row = dict(row)
                    if t == "files":  # নতুন হোস্টে পাথ আলাদা, তাই এখানকার আপলোড ফোল্ডারে বসানো হয়
                        row["path"] = os.path.join(UPLOAD_DIR, os.path.basename(str(row.get("path") or "")))
                    keys = [k for k in row if k in cols]
                    if not keys:
                        continue
                    c.execute('INSERT OR REPLACE INTO "%s"(%s) VALUES(%s)' % (
                        t, ",".join('"%s"' % k for k in keys), ",".join("?" * len(keys))), [row[k] for k in keys])
                    n += 1
                counts[t] = n
            if "notify_channels" not in obj["tables"]:
                nc_migrate(c)
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        file_rows = [dict(r) for r in c.execute("SELECT id,path FROM files")]
    finally:
        c.close()
    if isinstance(obj.get("media"), dict):  # পুরনো ব্যাকআপে ছবি নেই, তখন এখনকার ছবিই থাকবে
        backup_restore_media(obj["media"])
    blobs = obj.get("files_data") or {}
    restored = missing = 0
    for f in file_rows:
        base = os.path.basename(f["path"] or "")
        if not base or base in (".", ".."):
            missing += 1
            continue
        dest = os.path.join(UPLOAD_DIR, base)
        blob = blobs.get(str(f["id"]))
        if blob:
            with open(dest, "wb") as out:
                out.write(base64.b64decode(blob))
            restored += 1
        elif not os.path.exists(dest):
            missing += 1
    return {"counts": counts, "files_restored": restored, "files_missing": missing, "snapshot": snap}


def backup_restore_file(path):
    with open(path, encoding="utf-8") as fh:
        return backup_restore_data(json.load(fh))


def backup_boot_restore():
    """ডাটাবেস একদম খালি থাকলে এবং restore.json ফাইল পাশে থাকলে চালু হওয়ার সময়ই অটো রিস্টোর।
    (ফাইল ম্যানেজারে `restore.json` নামে ব্যাকআপটা রেখে অ্যাপ রিস্টার্ট দিলেই হয়।)"""
    c = db_connect()
    try:
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return None
    finally:
        c.close()
    for base in (DATA_DIR, BASE_DIR):
        p = os.path.join(base, "restore.json")
        if os.path.exists(p):
            res = backup_restore_file(p)
            os.replace(p, p + ".done")
            return res
    return None


# ---------------------------------------------------------------- টেলিগ্রামে পাঠানো ও অটো ব্যাকআপ
def backup_send_to_telegram(name):
    """ব্যাকআপ ফাইলটা সব অ্যাডমিনের টেলিগ্রামে পাঠায় (সার্ভার হারালেও কপি থাকে)। কতজনকে গেল তা ফেরত দেয়।"""
    n = backup_safe_name(name)
    if not n:
        return 0
    p = os.path.join(backup_dir(), n)
    sent = 0
    for aid in ADMIN_IDS:
        if os.path.getsize(p) > 49 * 1024 * 1024:
            tg_send_message(aid, f"⚠️ ব্যাকআপ <b>{n}</b> টেলিগ্রামে পাঠানোর জন্য বেশি বড়। অ্যাডমিন প্যানেল থেকে ডাউনলোড করুন।")
            continue
        r = tg_send_document(aid, p, n, f"💾 {BRAND} backup\n<code>{n}</code>")
        sent += 1 if r.get("ok") else 0
    return sent


def backup_run_auto():
    """অটো ব্যাকআপ: বানায়, পুরনো মোছে, অ্যাডমিনদের পাঠায়।"""
    with _backup_lock:
        files = BACKUP_INCLUDE_FILES
        try:
            b = backup_make("auto", include_files=files)
        except ValueError:  # ফাইল বেশি বড় হলে শুধু ডাটা
            b = backup_make("auto", include_files=False)
        backup_rotate()
        sent = backup_send_to_telegram(b["name"]) if BACKUP_SEND_TELEGRAM else 0
        return {"name": b["name"], "size": b["size"], "sent": sent}


def backup_auto_if_due():
    """webhook-এ প্রতিবার ডাকা হয়। সময় হয়ে থাকলে ব্যাকআপ ব্যাকগ্রাউন্ডে চলে (আলাদা cron ছাড়াই)।"""
    global _backup_last_check
    if not AUTO_BACKUP_HOURS or time.time() - _backup_last_check < 600:
        return
    _backup_last_check = time.time()
    newest = max((b["mtime"] for b in backup_list() if b["kind"] == "auto"), default=0)
    if time.time() - newest >= AUTO_BACKUP_HOURS * 3600:
        threading.Thread(target=lambda: backup_run_auto(), daemon=True).start()


# ==========================================================================
# --- BOT PART ---
# বট webhook, Mini App API, অ্যাডমিন প্যানেল (আগের app.py)
# ==========================================================================
# A9X VAULT  bot + Mini App + Admin panel — একটাই Flask অ্যাপ।
# WSGI হোস্টিংয়ে `app` অবজেক্টটাই চালু হয় (নিচের STARTUP PART-এ `application` দেখুন)।

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = max(BACKUP_UPLOAD_MB, 520) * 1024 * 1024  # ফাইলের আসল সীমা api_publish-এ (MAX_FILE_MB, অ্যাডমিন থেকে বদলায়)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = BASE_URL.startswith("https")
os.makedirs(UPLOAD_DIR, exist_ok=True)
db_init()
try:
    backup_boot_restore()  # খালি ডাটাবেস + restore.json থাকলে অটো রিস্টোর
except Exception:
    app.logger.exception("boot restore failed")
app.teardown_appcontext(db_close)

# ---------------------------------------------------------------- অ্যাডমিন-এডিটেবল সেটিংস (ডাটাবেস থেকে)
_settings_v = None


def load_settings(force=False):
    """settings টেবিলের মান config-এ বসায়। অন্য ওয়ার্কারে বদলালেও _v দেখে নতুন করে লোড করে।"""
    global _settings_v
    c = db_get()
    r = c.execute("SELECT value FROM settings WHERE key='_v'").fetchone()
    v = r[0] if r else "0"
    if force or v != _settings_v:
        saved = {k: val for k, val in c.execute("SELECT key,value FROM settings WHERE key!='_v'").fetchall()}
        apply_overrides(saved)
        _settings_v = v


@app.before_request
def _sync_settings():
    if request.path.startswith("/static") or request.path == "/health":
        return
    try:
        load_settings()
    except Exception:
        app.logger.exception("settings load failed")


def save_settings(values):
    """values: {KEY: যাচাই-করা কাঁচা টেক্সট}। সব বা কিছুই না।"""
    c = db_get()
    with db_tx(c):
        for k, raw in values.items():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, raw))
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('_v',?)", (str(time.time_ns()),))
    load_settings(force=True)

CATS = ["APK", "ZIP", "SCRIPT", "PDF"]
EXT_TYPE = {"apk": "APK", "zip": "ZIP", "rar": "ZIP", "7z": "ZIP", "pdf": "PDF"}
TITLES = ["Rookie", "Explorer", "Builder", "Hacker", "Master", "Legend"]


# ---------------------------------------------------------------- helpers
def now():
    return int(time.time())


def today():
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=TZ_OFFSET_HOURS)).date().isoformat()


def yesterday():
    return (datetime.date.fromisoformat(today()) - datetime.timedelta(days=1)).isoformat()


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def num(v, lo=0, hi=10 ** 9, default=0):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def body():
    return request.get_json(silent=True) or {}


def level_info(xp):
    lv = 1 + xp // XP_PER_LEVEL
    return lv, TITLES[min((lv - 1) // 2, len(TITLES) - 1)], xp % XP_PER_LEVEL


def add_xp(c, uid, key):
    c.execute("UPDATE users SET xp=xp+? WHERE id=?", (XP.get(key, 0), uid))


def alert_admins(text):
    for aid in ADMIN_IDS:
        tg_send_message(aid, text)


def bdt_for(stars):
    return round(stars * BDT_PER_USD / STARS_PER_USD)


def withdraw_bdt(stars):
    return int(bdt_for(stars) * (100 - WITHDRAW_FEE_PERCENT) / 100)


def vip_active(u):
    return (u.get("vip_until") or 0) > now()


def apply_vip_discount(u, amount):
    """VIP ইউজারের জন্য ফাইলের দামে ছাড় (credits অথবা Stars, দুই ক্ষেত্রেই)।"""
    if amount > 0 and vip_active(u):
        return max(1, amount - (amount * VIP_DISCOUNT_PERCENT) // 100)
    return amount


# ---------------------------------------------------------------- auth (Telegram initData যাচাই)
def verify_init_data(raw):
    try:
        parsed = dict(parse_qsl(raw, keep_blank_values=True))
        got = parsed.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if now() - int(parsed.get("auth_date", 0)) > 3 * 86400:
            return None
        return json.loads(parsed["user"])
    except Exception:
        return None


def ensure_user(tu):
    c = db_get()
    uid = int(tu["id"])
    name = ((tu.get("first_name") or "") + " " + (tu.get("last_name") or "")).strip() or tu.get("username") or str(uid)
    uname = tu.get("username") or ""
    row = db_one(c, "SELECT id,role FROM users WHERE id=?", (uid,))
    if not row:
        c.execute("INSERT OR IGNORE INTO users(id,username,name,role,created_at) VALUES(?,?,?,?,?)",
                  (uid, uname, name, "admin" if uid in ADMIN_IDS else "member", now()))
    else:
        c.execute("UPDATE users SET username=?,name=? WHERE id=?", (uname, name, uid))
        if uid in ADMIN_IDS and row["role"] != "admin":
            c.execute("UPDATE users SET role='admin' WHERE id=?", (uid,))
    c.execute("UPDATE users SET first_name=? WHERE id=?", ((tu.get("first_name") or "").strip(), uid))
    return db_one(c, "SELECT * FROM users WHERE id=?", (uid,))


def auth_user():
    if A9X_MODE and request.headers.get("X-A9X-User"):
        tu = {"id": int(request.headers["X-A9X-User"]), "first_name": "A9X", "username": "a9x"}
    else:
        tu = verify_init_data(request.headers.get("X-Init-Data", ""))
    return ensure_user(tu) if tu else None


# ---------------------------------------------------------------- রেফারেল
# নিয়ম: নতুন ইউজার রেফার-লিংকে এলে রেফারেল "pending" থাকে। সেই ইউজার প্রথমবার Daily bonus ক্লেম করলেই রেফারেল
# অ্যাপ্রুভ হয় এবং রেফারার রিওয়ার্ড পায়। আর কোনো শর্ত নেই।
def ref_payout_tx(c, ref, u):
    """রেফারারকে রিওয়ার্ড দেয় (db_tx-এর ভেতরে চালাতে হবে)।"""
    c.execute("UPDATE users SET referred_by=? WHERE id=?", (ref, u["id"]))
    db_adjust(c, ref, REFERRAL_CREDITS, "referral", "Invited " + u["name"])
    c.execute("UPDATE users SET slots=slots+?, slots_earned=slots_earned+? WHERE id=?",
              (REFERRAL_SLOTS, REFERRAL_SLOTS, ref))
    add_xp(c, ref, "referral")
    db_notify(c, ref, f"New referral: {u['name']} (+{REFERRAL_CREDITS} credits, +{REFERRAL_SLOTS} slots)")


def ref_tell_referrer(ref, u):
    tg_send_message(ref, f"🎉 {html_escape(u['name'])} আপনার লিংকে যোগ দিয়ে প্রথম Daily bonus ক্লেম করেছেন! "
                         f"+{REFERRAL_CREDITS} credits, +{REFERRAL_SLOTS} slots")


def ref_register(c, ref, u):
    """নতুন রেফার 'pending' হিসেবে লেখা হয়; রিওয়ার্ড তখনই নয়, বন্ধু ডেইলি বোনাস ক্লেম করলে।"""
    c.execute("INSERT OR IGNORE INTO referrals(referred_id,referrer_id,status,created_at) VALUES(?,?,'pending',?)",
              (u["id"], ref, now()))


def ref_approve(uid):
    """বন্ধু ডেইলি বোনাস ক্লেম করার পর ডাকা হয়: pending রেফারেল থাকলে অ্যাপ্রুভ করে রেফারারকে রিওয়ার্ড দেয়।"""
    c = db_get()
    r = db_one(c, "SELECT * FROM referrals WHERE referred_id=? AND status='pending'", (uid,))
    if not r:
        return
    u = db_one(c, "SELECT * FROM users WHERE id=?", (uid,))
    referrer = db_one(c, "SELECT id,banned FROM users WHERE id=?", (r["referrer_id"],))
    if not u or not referrer or referrer["banned"]:
        c.execute("UPDATE referrals SET status='rejected' WHERE referred_id=? AND status='pending'", (uid,))
        return
    for k in [k for k in _force_ok if k[0] == uid]:  # ক্যাশ ফেলে নতুন করে দেখি: ফোর্স চ্যানেলে এখনো আছে কি না
        _force_ok.pop(k, None)
    if force_missing(u):
        return  # চ্যানেল ছেড়ে দিয়ে থাকলে রেফারেল pending-ই থাকে; আবার জয়েন করে পরের ক্লেমে অ্যাপ্রুভ হবে
    with db_tx(c):
        if not c.execute("UPDATE referrals SET status='paid', paid_at=? WHERE referred_id=? AND status='pending'",
                         (now(), uid)).rowcount:
            return
        ref_payout_tx(c, r["referrer_id"], u)
    ref_tell_referrer(r["referrer_id"], u)


def api(rule, methods=("GET",)):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = auth_user()
            if not u:
                return jsonify(error="Open this app from Telegram."), 401
            if u["banned"]:
                return jsonify(error="Your account is blocked."), 403
            if rule not in FORCE_EXEMPT:
                miss = force_missing(u)
                if miss:
                    return jsonify(error="Join our channels to continue.", force=miss), 403
            try:
                res = fn(u, *a, **kw)
            except ApiError as e:
                return jsonify(error=str(e)), e.code
            return jsonify(res if res is not None else {"ok": True})
        app.add_url_rule("/api" + rule, fn.__name__, wrapper, methods=list(methods))
        return wrapper
    return deco



# ---------------------------------------------------------------- ফোর্স-জয়েন চ্যানেল
_force_ok = {}  # (user_id, force_id) -> যাচাইয়ের সময়; ৫ মিনিট ক্যাশ যেন প্রতি রিকোয়েস্টে টেলিগ্রামে না যেতে হয়
FORCE_EXEMPT = ("/me", "/force/check")


def force_link(ch):
    if ch["link"]:
        return ch["link"]
    ref = (ch["chat_ref"] or "").lstrip("@")
    return "https://t.me/" + ref if ref and not ref.startswith("-") else ""


def force_view(ch):
    return {"id": ch["id"], "title": ch["title"], "kind": ch["kind"], "link": force_link(ch)}


def force_missing(u):
    """ইউজার যে ফোর্স চ্যানেলগুলোতে এখনো ঢোকেনি সেগুলোর তালিকা। অ্যাডমিন সবসময় পার।"""
    if u["role"] == "admin":
        return []
    c = db_get()
    chans = db_rows(c, "SELECT * FROM force_channels WHERE status='active' ORDER BY id")
    out = []
    for ch in chans:
        key = (u["id"], ch["id"])
        if time.time() - _force_ok.get(key, 0) < 300:
            continue
        ok = None
        if c.execute("SELECT 1 FROM force_requests WHERE user_id=? AND force_id=?", key).fetchone():
            ok = True  # প্রাইভেট চ্যানেলে রিকোয়েস্ট পাঠানো হয়ে গেছে
        else:
            ok = tg_is_member(ch["chat_ref"], u["id"])
            if ok is None:
                ok = True  # বট অ্যাডমিন না হলে যাচাই করা যায় না — ইউজারকে আটকে না রেখে ছেড়ে দিই
        if ok:
            _force_ok[key] = time.time()
        else:
            out.append(force_view(ch))
    return out


def on_join_request(jr):
    """প্রাইভেট চ্যানেলে কেউ জয়েন রিকোয়েস্ট পাঠালে — মনে রাখি, চাইলে নিজেই অ্যাপ্রুভ করি।"""
    chat, uid = jr.get("chat", {}), jr.get("from", {}).get("id")
    if not uid:
        return
    c = db_get()
    for ch in db_rows(c, "SELECT * FROM force_channels WHERE status='active'"):
        ref = (ch["chat_ref"] or "").strip().lower()
        if ref == str(chat.get("id")) or (chat.get("username") and ref == "@" + chat["username"].lower()):
            c.execute("INSERT OR IGNORE INTO force_requests(user_id,force_id,created_at) VALUES(?,?,?)", (uid, ch["id"], now()))
            _force_ok[(uid, ch["id"])] = time.time()
            if FORCE_AUTO_APPROVE:
                tg_call("approveChatJoinRequest", chat_id=chat["id"], user_id=uid)


@api("/force/check", ("POST",))
def api_force_check(u):
    for k in [k for k in _force_ok if k[0] == u["id"]]:
        _force_ok.pop(k, None)  # নতুন করে যাচাই
    return {"force": force_missing(u)}


def user_view(u):
    c = db_get()
    lv, title, inlv = level_info(u["xp"])
    return {
        "id": u["id"], "name": u["name"], "username": u["username"], "role": u["role"],
        "is_admin": u["role"] == "admin", "can_publish": u["role"] in ("reseller", "admin"), "credits": u["credits"], "stars": u["stars"],
        "stars_bdt": withdraw_bdt(u["stars"]), "lang": u["lang"], "reminder": bool(u["reminder"]),
        "level": lv, "title": title, "xp": inlv, "xp_need": XP_PER_LEVEL,
        "credits_earned": u["credits_earned"], "tasks_done": u["tasks_done"],
        "sales_cr": u["sales_cr"], "stars_earned": u["stars_earned"],
        "coin_pool": min(u.get("coin_pool") or 0, max(1, COIN_STAR_COINS) - 1),
        "coin_unit": max(1, COIN_STAR_COINS), "coin_reward": max(1, COIN_STAR_STARS),
        "slots": u["slots"], "slots_earned": u["slots_earned"],
        "is_vip": vip_active(u), "vip_until": u.get("vip_until") or 0,
        "vip_days_left": max(0, -(-(max(0, (u.get("vip_until") or 0) - now())) // 86400)),
        "referrals": c.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (u["id"],)).fetchone()[0],
        "ref_pending": c.execute("SELECT COUNT(*) FROM referrals WHERE referrer_id=? AND status='pending'",
                                 (u["id"],)).fetchone()[0],
        "unread": c.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read=0", (u["id"],)).fetchone()[0],
        "n_sound": bool(u.get("n_sound", 1)), "n_vibe": bool(u.get("n_vibe", 1)), "n_push": bool(u.get("n_push", 1)),
        "notif_on": NEW_FILE_NOTIFY,
        "notif_last": c.execute("SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=? AND kind='drop'", (u["id"],)).fetchone()[0],
        "reward_last": c.execute("SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=? AND kind='reward'", (u["id"],)).fetchone()[0],
        "shown_badges": sorted(badge_shown_set(u)[1], key=lambda i: BADGE_AUTO_PRIORITY.index(i) if i in BADGE_AUTO_PRIORITY else 99),
    }


def hosting_plans():
    out = []
    for line in (HOSTING_PLANS or "").splitlines():
        p = [x.strip() for x in line.split("|")]
        if p and p[0]:
            out.append({"name": p[0][:60], "price": (p[1] if len(p) > 1 else "")[:30], "info": (p[2] if len(p) > 2 else "")[:160]})
    return out[:12]


def cfg_view():
    return {
        "brand": BRAND, "tagline": TAGLINE, "support": SUPPORT_USERNAME,
        "packages": PACKAGES, "sell_options": SELL_STARS_OPTIONS,
        "sell_enabled": ENABLE_SELL_STARS, "bdt_per_usd": BDT_PER_USD,
        "stars_per_usd": STARS_PER_USD, "seller_fee": SELLER_FEE_STARS,
        "exchange": EXCHANGE_CREDITS_PER_STAR, "fee": WITHDRAW_FEE_PERCENT,
        "min_withdraw": WITHDRAW_MIN_STARS, "ad": True, "ad_reward": AD_REWARD,
        "ad_wait": AD_WAIT_SECONDS, "max_mb": MAX_FILE_MB,
        "ref_credits": REFERRAL_CREDITS, "ref_slots": REFERRAL_SLOTS,
        "daily": DAILY_BONUS, "streak_bonus": STREAK_BONUS, "bot": BOT_USERNAME,
        "banners": banner_versions(),
        "hosting": {"on": HOSTING_ENABLED, "title": HOSTING_TITLE, "sub": HOSTING_SUB,
                    "url": HOSTING_URL, "plans": hosting_plans()},
        "vip": {"stars_30": VIP_30_STARS, "stars_90": VIP_90_STARS,
                "discount": VIP_DISCOUNT_PERCENT, "daily_bonus": VIP_DAILY_BONUS_CREDITS},
    }



# ---------------------------------------------------------------- ব্যানার (অ্যাডমিন প্যানেল থেকে বদলানো যায়)
BANNER_SLOTS = [
    ("logo", "App logo · top-left icon (square picture, e.g. 256×256)"),
    ("hosting", "Home · Hosting card"),
    ("wallet", "Home · Pay with Stars card"),
    ("publish", "Home · Publish / Sell files card"),
    ("sellstars", "Home · Sell your Stars card"),
    ("earn", "Home · Earn credits box"),
    ("invite", "Home · Invite friends box"),
    ("daily", "Home · Daily bonus card"),
    ("balance", "Wallet · Balance card"),
    ("profile", "Profile · Top card"),
]
BANNER_EXT = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}


def banner_dir():
    d = os.path.join(DATA_DIR, "banners")
    os.makedirs(d, exist_ok=True)
    return d


def banner_path(slot):
    for ext in BANNER_EXT:
        p = os.path.join(banner_dir(), f"{slot}.{ext}")
        if os.path.exists(p):
            return p
    return None


def banner_versions():
    """{slot: ফাইলের সময়} — অ্যাপ এটা দেখেই জানে কোন কার্ডে ব্যানার আছে।"""
    out = {}
    for slot, _ in BANNER_SLOTS:
        p = banner_path(slot)
        if p:
            out[slot] = int(os.path.getmtime(p))
    return out


def sniff_image(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


@app.get("/banner/<slot>")
def banner_file(slot):
    if slot not in dict(BANNER_SLOTS):
        abort(404)
    p = banner_path(slot)
    if not p:
        abort(404)
    r = send_file(p, mimetype=BANNER_EXT[p.rsplit(".", 1)[-1]])
    r.headers["Cache-Control"] = "public, max-age=31536000, immutable"  # ?v=সময় বদলালেই নতুন ছবি
    return r


# ---------------------------------------------------------------- বট: webhook
@app.post("/webhook")
def webhook():
    if "WEBHOOK_SECRET" in unsafe_settings() or \
            request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        abort(403)
    upd = request.get_json(silent=True) or {}
    backup_auto_if_due()
    try:
        if "chat_join_request" in upd:
            on_join_request(upd["chat_join_request"])
        elif "callback_query" in upd:
            on_callback(upd["callback_query"])
        elif "pre_checkout_query" in upd:
            on_precheckout(upd["pre_checkout_query"])
        elif "message" in upd:
            m = upd["message"]
            if m.get("successful_payment"):
                on_paid(m)
            elif m.get("text", "").startswith("/start"):
                on_start(m)
            elif m.get("text", "").split("@")[0].strip() == "/admin":
                on_admin_cmd(m)
            elif m.get("text", "").startswith("/help"):
                tg_send_message(m["chat"]["id"], "Credits, Stars আর ফাইল মার্কেট — সব app-এর ভেতরে।\n"
                                "শুরু করতে নিচের button চাপুন।", tg_open_kb("Open " + BRAND))
            elif m.get("chat", {}).get("type") == "private":
                tg_send_message(m["chat"]["id"], "App খুলতে নিচের button চাপুন 👇", tg_open_kb("Open " + BRAND))
    except Exception:
        app.logger.exception("update failed")
    return "ok"


def admin_kb():
    return {"inline_keyboard": [[tg_btn("🛡 Admin Panel", "danger", web_app={"url": BASE_URL + "/admin/tg"})]]}


def on_admin_cmd(m):
    """শুধু অ্যাডমিনকে প্যানেলের বাটন দেয়; অন্য কেউ লিখলে কিছুই হয় না (যেন কমান্ডটা আছে বোঝাই না যায়)।"""
    u = db_one(db_get(), "SELECT role,banned FROM users WHERE id=?", (m["from"]["id"],))
    if m["from"]["id"] in ADMIN_IDS or (u and u["role"] == "admin" and not u["banned"]):
        tg_send_message(m["chat"]["id"], "🛡 <b>Admin Panel</b>\nনিচের বাটনে চাপ দিলে প্যানেল বটের ভেতরেই খুলবে।", admin_kb())


def on_start_file(chat_id, kind, fid):
    """/start buy_<id> বা file_<id> → ওই ফাইলের পেজ খোলার বাটন। এখানে নিজে থেকে কোনো ক্রেডিট কাটে না।"""
    from html import escape
    f = db_one(db_get(), "SELECT id,title FROM files WHERE id=? AND status='active'", (fid,))
    if not f:
        tg_send_message(chat_id, "❌ This file is no longer available", tg_open_kb("Open " + BRAND))
        return
    label = "🛒 Buy Now" if kind == "buy" else "👀 View Details"
    tg_send_message(chat_id, f"📁 <b>{escape(f['title'])}</b>", {"inline_keyboard": [[
        tg_btn(label, "success", web_app={"url": f"{BASE_URL}/app?file={fid}"})]]})


def on_start(m):
    tu = m["from"]
    arg = (m.get("text", "").split(maxsplit=1) + [""])[1].strip()
    c = db_get()
    existed = c.execute("SELECT 1 FROM users WHERE id=?", (tu["id"],)).fetchone()
    u = ensure_user(tu)
    if u["banned"]:
        return
    if arg.startswith("adv_") and not tu.get("is_bot"):  # বিজ্ঞাপন ভেরিফাই লিংক
        on_ad_verify(m, u, arg[4:])
        return
    if not existed and arg.startswith("ref") and arg[3:].isdigit() and not tu.get("is_bot"):
        ref = int(arg[3:])
        referrer = db_one(c, "SELECT id,banned FROM users WHERE id=?", (ref,))
        if referrer and ref != u["id"] and not referrer["banned"]:
            ref_register(c, ref, u)  # রিওয়ার্ড এখনই নয়: বন্ধু প্রথম Daily bonus ক্লেম করলে ref_approve() দেবে
    deep = re.fullmatch(r"(buy|file)_(\d{1,12})", arg)
    if deep:
        on_start_file(m["chat"]["id"], deep.group(1), int(deep.group(2)))
        return
    kb = {"inline_keyboard": [
        [tg_btn("Open " + BRAND, "primary", web_app={"url": BASE_URL + "/app"})],
        [tg_btn("Support", "success", url="https://t.me/" + SUPPORT_USERNAME)]]}
    if u["role"] == "admin":  # অ্যাডমিন ছাড়া কারো কাছে এই বাটন যায় না
        kb["inline_keyboard"].append(admin_kb()["inline_keyboard"][0])
    text = WELCOME_TEXT.format(name=u["name"].replace("<", "").replace(">", ""))
    photo = welcome_photo()
    if photo:
        tg_send_photo(m["chat"]["id"], photo, text, kb)
    else:
        tg_send_message(m["chat"]["id"], text, kb)


# ---------------------------------------------------------------- Stars পেমেন্ট
def welcome_photo():
    for p in (os.path.join(DATA_DIR, "welcome.jpg"), os.path.join(BASE_DIR, "static", "welcome.jpg")):
        if os.path.exists(p):
            return p
    return None


def make_invoice(u, kind, ref, stars, title, desc):
    c = db_get()
    cur = c.execute("INSERT INTO payments(user_id,kind,ref,stars,created_at) VALUES(?,?,?,?,?)",
                    (u["id"], kind, json.dumps(ref), stars, now()))
    link = tg_invoice_link(title, desc, f"p{cur.lastrowid}", stars)
    if not link:
        raise ApiError("Could not create the payment. Please try again.", 502)
    return {"link": link}


def on_precheckout(q):
    ok = False
    pid = q.get("invoice_payload", "")
    if pid.startswith("p") and pid[1:].isdigit():
        c = db_get()
        p = db_one(c, "SELECT * FROM payments WHERE id=?", (int(pid[1:]),))
        usr = db_one(c, "SELECT banned FROM users WHERE id=?", (q["from"]["id"],))
        ok = bool(p and usr and not usr["banned"] and p["status"] == "created"
                  and p["user_id"] == q["from"]["id"] and p["stars"] == q["total_amount"])
    tg_call("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=ok,
            error_message=None if ok else "This payment is no longer valid.")


def on_paid(m):
    sp = m["successful_payment"]
    pid = sp.get("invoice_payload", "")
    if not (pid.startswith("p") and pid[1:].isdigit()):
        return
    charge = sp["telegram_payment_charge_id"]
    c = db_get()
    out = None
    with db_tx(c):
        cur = c.execute("UPDATE payments SET status='paid', charge_id=? WHERE id=? AND status='created'",
                        (charge, int(pid[1:])))
        if cur.rowcount == 0:
            return  # একই পেমেন্ট দ্বিতীয়বার এলে কিছু করা হবে না
        p = db_one(c, "SELECT * FROM payments WHERE id=?", (int(pid[1:]),))
        out = fulfill(c, p, charge)
    if p["kind"] == "filestars":
        sale_hook(p["user_id"], out["file"], "stars", p["stars"])
    if out.get("msg"):
        tg_send_message(p["user_id"], out["msg"], tg_open_kb("Open " + BRAND))
    if out.get("file"):
        send_file_to(p["user_id"], out["file"])
    if out.get("alert"):
        alert_admins(out["alert"])


def fulfill(c, p, charge):
    ref = json.loads(p["ref"] or "{}")
    uid = p["user_id"]
    k = p["kind"]
    if k == "topup":
        pk = PACKAGES[ref["pkg"]]
        total = pk["credits"] + pk["bonus"]
        db_adjust(c, uid, total, "topup", f"Top up {total} credits ({p['stars']} Stars)")
        db_notify(c, uid, f"+{total} credits added")
        return {"msg": f"✅ পেমেন্ট সফল! আপনার ওয়ালেটে <b>{total}</b> credits যোগ হয়েছে."}
    if k == "seller":
        c.execute("INSERT INTO seller_requests(user_id,charge_id,created_at) VALUES(?,?,?)", (uid, charge, now()))
        db_notify(c, uid, "Seller request received. Admin will review it.")
        return {"msg": "✅ Seller request পাঠানো হয়েছে। Admin রিভিউ করবেন। অনুমোদন না হলে Stars ফেরত পাবেন।",
                "alert": f"🆕 Seller request: user {uid}"}
    if k == "sellstars":
        usd = round(ref["stars"] / STARS_PER_USD, 2)
        c.execute("INSERT INTO star_sales(user_id,stars,bdt,usd,country,method,account,charge_id,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?)", (uid, ref["stars"], ref.get("bdt", 0), usd, ref["country"],
                                                ref["method"], ref["account"], charge, now()))
        db_notify(c, uid, "Stars sell request received.")
        return {"msg": "✅ আপনার Stars বিক্রির অনুরোধ জমা হয়েছে। যাচাইয়ের পর টাকা পাঠানো হবে। "
                       "রিজেক্ট হলে Stars অটো ফেরত আসবে।",
                "alert": f"💱 Stars sell: user {uid}, {ref['stars']}⭐ → {ref['method']} {ref['account']}"}
    if k == "filestars":
        f = db_one(c, "SELECT * FROM files WHERE id=?", (ref["file_id"],))
        c.execute("INSERT OR IGNORE INTO purchases(user_id,file_id,created_at) VALUES(?,?,?)", (uid, f["id"], now()))
        c.execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (f["id"],))
        c.execute("INSERT INTO transactions(user_id,type,amount,unit,note,created_at) VALUES(?,?,?,?,?,?)",
                  (uid, "purchase", -p["stars"], "stars", "Bought " + f["title"], now()))
        db_adjust(c, f["seller_id"], p["stars"], "sale", "Sold " + f["title"], unit="stars")
        c.execute("UPDATE users SET stars_earned=stars_earned+? WHERE id=?", (p["stars"], f["seller_id"]))
        add_xp(c, uid, "purchase")
        db_notify(c, f["seller_id"], f"Sale: {f['title']} (+{p['stars']} Stars)")
        return {"msg": f"✅ কেনা হয়েছে: <b>{f['title']}</b>", "file": f["id"]}
    if k == "vip":
        days = int(ref.get("days", 30))
        row = db_one(c, "SELECT vip_until FROM users WHERE id=?", (uid,))
        base = max(now(), row["vip_until"] or 0) if row else now()
        new_until = base + days * 86400
        c.execute("UPDATE users SET vip_until=? WHERE id=?", (new_until, uid))
        db_notify(c, uid, f"👑 Premium VIP activated for {days} days!")
        return {"msg": f"👑 <b>Premium VIP activated!</b> Valid for <b>{days} days</b> — "
                       f"enjoy your VIP badge, {VIP_DISCOUNT_PERCENT}% off every file, "
                       f"and +{VIP_DAILY_BONUS_CREDITS} credits on your daily claim."}
    return {}


def send_file_to(uid, fid):
    f = db_one(db_get(), "SELECT * FROM files WHERE id=?", (fid,))
    path = backup_resolve_path(f["path"]) if f else None
    if not path:
        return False
    r = tg_send_document(uid, path, f["filename"], f"📦 <b>{f['title']}</b>")
    return bool(r.get("ok"))


# ---------------------------------------------------------------- Mini App পেজ
@app.get("/")
def index():
    return redirect("https://t.me/" + BOT_USERNAME)


@app.get("/app")
def mini_app():
    r = send_file(os.path.join(BASE_DIR, "web", "app.html"), mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/health")
def health():
    return "ok"


# ---------------------------------------------------------------- API: প্রোফাইল / হোম
@api("/me")
def api_me(u):
    return {"user": user_view(u), "cfg": cfg_view(), "force": force_missing(u)}


def file_list(u, where="", args=None, order="f.id DESC", limit=60):
    c = db_get()
    sql = f"""SELECT f.id,f.title,f.ftype,f.size,f.price_cr,f.price_stars,f.downloads,f.created_at,f.seller_id,
      f.rating_sum,f.rating_cnt,f.descr,f.demo,f.video,s.name AS seller,
      (SELECT COUNT(*) FROM purchases p WHERE p.file_id=f.id AND p.user_id=:uid) AS owned,
      (SELECT COUNT(*) FROM saved sv WHERE sv.file_id=f.id AND sv.user_id=:uid) AS saved,
      (SELECT stars FROM ratings r WHERE r.file_id=f.id AND r.user_id=:uid) AS my_rating
      FROM files f JOIN users s ON s.id=f.seller_id WHERE f.status='active' {where} ORDER BY {order} LIMIT :lim"""
    a = {"uid": u["id"], "lim": limit}
    a.update(args or {})
    out = db_rows(c, sql, a)
    for f in out:
        f["mine"] = f["seller_id"] == u["id"]
        f["owned"] = bool(f["owned"]) or f["mine"] or u["role"] == "admin"
        f["saved"] = bool(f["saved"])
        f["free"] = f["price_cr"] == 0 and f["price_stars"] == 0
        f["rating"] = round(f["rating_sum"] / f["rating_cnt"], 1) if f["rating_cnt"] else None
        del f["rating_sum"]
    return out


@api("/home")
def api_home(u):
    c = db_get()
    cats = {r["ftype"]: r["n"] for r in db_rows(c, "SELECT ftype,COUNT(*) n FROM files WHERE status='active' GROUP BY ftype")}
    alive = u["last_bonus"] in (today(), yesterday())
    return {
        "cats": {k: cats.get(k, 0) for k in CATS},
        "trending": file_list(u, order="f.downloads DESC, f.id DESC", limit=5),
        "daily": {"claimed": u["last_bonus"] == today(), "streak": u["streak"] if alive else 0,
                  "best": u["best_streak"]},
    }


@api("/daily/claim", ("POST",))
def api_daily(u):
    c = db_get()
    streak = u["streak"] + 1 if u["last_bonus"] == yesterday() else 1
    bonus = STREAK_BONUS.get(streak, 0)
    vip_bonus = VIP_DAILY_BONUS_CREDITS if vip_active(u) else 0
    with db_tx(c):
        cur = c.execute("UPDATE users SET last_bonus=?, streak=?, best_streak=MAX(best_streak,?) "
                        "WHERE id=? AND last_bonus!=?", (today(), streak, streak, u["id"], today()))
        if cur.rowcount == 0:
            raise ApiError("You already claimed today. Come back tomorrow!")
        db_adjust(c, u["id"], DAILY_BONUS, "daily", f"Daily bonus (day {streak})")
        if bonus:
            db_adjust(c, u["id"], bonus, "streak", f"{streak}-day streak bonus")
        if vip_bonus:
            db_adjust(c, u["id"], vip_bonus, "daily", "VIP daily bonus")
        add_xp(c, u["id"], "daily")
    try:  # এই ইউজার কারো লিংকে এসে থাকলে এখনই তার রেফারেল অ্যাপ্রুভ (ব্যর্থ হলেও বোনাস ক্লেম আটকায় না)
        ref_approve(u["id"])
    except Exception:
        app.logger.exception("ref_approve failed")
    return {"ok": True, "got": DAILY_BONUS + bonus + vip_bonus, "streak": streak}


@api("/reminder", ("POST",))
def api_reminder(u):
    db_get().execute("UPDATE users SET reminder=? WHERE id=?", (1 if body().get("on") else 0, u["id"]))


@api("/lang", ("POST",))
def api_lang(u):
    lang = body().get("lang")
    if lang in ("en", "bn"):
        db_get().execute("UPDATE users SET lang=? WHERE id=?", (lang, u["id"]))


# ---------------------------------------------------------------- API: ফাইল
@api("/files")
def api_files(u):
    tab = request.args.get("tab", "market")
    typ = request.args.get("type", "")
    q = request.args.get("q", "").strip()
    where, args = "", {}
    if typ in CATS:
        where += " AND f.ftype=:typ"
        args["typ"] = typ
    if q:
        where += " AND f.title LIKE :q"
        args["q"] = "%" + q.replace("%", "").replace("_", "")[:40] + "%"
    if tab == "library":
        where += " AND (f.id IN (SELECT file_id FROM purchases WHERE user_id=:uid) OR f.seller_id=:uid)"
    elif tab == "saved":
        where += " AND f.id IN (SELECT file_id FROM saved WHERE user_id=:uid)"
    return {"files": file_list(u, where, args)}


def get_file(fid):
    f = db_one(db_get(), "SELECT * FROM files WHERE id=? AND status='active'", (fid,))
    if not f:
        raise ApiError("File not found.", 404)
    return f


def owns(u, f):
    return (u["role"] == "admin" or f["seller_id"] == u["id"] or
            db_get().execute("SELECT 1 FROM purchases WHERE user_id=? AND file_id=?", (u["id"], f["id"])).fetchone())


@api("/files/<int:fid>/save", ("POST",))
def api_save(u, fid):
    c = db_get()
    get_file(fid)
    if c.execute("DELETE FROM saved WHERE user_id=? AND file_id=?", (u["id"], fid)).rowcount:
        return {"saved": False}
    c.execute("INSERT INTO saved(user_id,file_id) VALUES(?,?)", (u["id"], fid))
    return {"saved": True}


@api("/files/<int:fid>/rate", ("POST",))
def api_rate(u, fid):
    c = db_get()
    f = get_file(fid)
    stars = num(body().get("stars"), 1, 5)
    if f["seller_id"] == u["id"] or not owns(u, f):
        raise ApiError("Only buyers can rate a file.")
    with db_tx(c):
        old = c.execute("SELECT stars FROM ratings WHERE user_id=? AND file_id=?", (u["id"], fid)).fetchone()
        if old:
            c.execute("UPDATE files SET rating_sum=rating_sum+? WHERE id=?", (stars - old[0], fid))
        else:
            c.execute("UPDATE files SET rating_sum=rating_sum+?, rating_cnt=rating_cnt+1 WHERE id=?", (stars, fid))
        c.execute("INSERT OR REPLACE INTO ratings(user_id,file_id,stars) VALUES(?,?,?)", (u["id"], fid, stars))


@api("/files/<int:fid>/report", ("POST",))
def api_report(u, fid):
    get_file(fid)
    reason = str(body().get("reason", "")).strip()[:300]
    if len(reason) < 3:
        raise ApiError("Please write a short reason.")
    c = db_get()
    if c.execute("SELECT 1 FROM reports WHERE user_id=? AND file_id=? AND status='open'", (u["id"], fid)).fetchone():
        raise ApiError("You already reported this file.")
    c.execute("INSERT INTO reports(file_id,user_id,reason,created_at) VALUES(?,?,?,?)", (fid, u["id"], reason, now()))


@api("/files/<int:fid>/buy", ("POST",))
def api_buy(u, fid):
    c = db_get()
    f = get_file(fid)
    method = body().get("method", "cr")
    if owns(u, f):
        raise ApiError("You already own this file.")
    if method == "stars":
        if f["price_stars"] <= 0:
            raise ApiError("This file can't be bought with Stars.")
        stars = apply_vip_discount(u, f["price_stars"])
        return make_invoice(u, "filestars", {"file_id": fid}, stars, f["title"], "File purchase")
    buy_with_credits(u, f)
    return {"ok": True, "sent": send_file_to(u["id"], fid)}


def buy_with_credits(u, f):
    """ক্রেডিট দিয়ে ফাইল কেনা (অ্যাপ ও চ্যানেলের Buy Now বাটন — দুই জায়গার একই নিয়ম)। সমস্যা হলে ApiError।"""
    c = db_get()
    fid = f["id"]
    price = f["price_cr"]
    if price <= 0 and f["price_stars"] > 0:
        raise ApiError("This file can't be bought with credits.")
    price = apply_vip_discount(u, price)
    bonus = 0
    with db_tx(c):
        if price > 0:
            if not db_adjust(c, u["id"], -price, "purchase", "Bought " + f["title"]):
                raise ApiError("Not enough credits. Top up in your wallet.")
            db_adjust(c, f["seller_id"], price, "sale", "Sold " + f["title"])
            c.execute("UPDATE users SET sales_cr=sales_cr+? WHERE id=?", (price, f["seller_id"]))
            db_notify(c, f["seller_id"], f"Sale: {f['title']} (+{price} credits)")
            bonus = db_add_sale_coins(c, f["seller_id"], price)   # 100 Coin পূর্ণ হলে অটো 10 Star
        c.execute("INSERT INTO purchases(user_id,file_id,created_at) VALUES(?,?,?)", (u["id"], fid, now()))
        c.execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))
        add_xp(c, u["id"], "purchase")
    free = f["price_cr"] <= 0 and f["price_stars"] <= 0
    sale_hook(u["id"], fid, "free" if free else "credits", price)
    if bonus:  # কমিট হয়ে যাওয়ার পর সেলারকে টেলিগ্রামেও জানানো (ব্যর্থ হলে বিক্রি আটকাবে না)
        try:
            tg_send_message(f["seller_id"], f"🎉 <b>You Earned {bonus} Stars!</b>")
        except Exception:
            app.logger.exception("star reward push failed")


@api("/files/<int:fid>/send", ("POST",))
def api_send(u, fid):
    f = get_file(fid)
    if not owns(u, f):
        raise ApiError("Buy this file first.", 403)
    if not send_file_to(u["id"], fid):
        raise ApiError("Could not send the file. Make sure you started the bot.")


# ---------------------------------------------------------------- নতুন ফাইল নোটিফিকেশন
# ---------------------------------------------------------------- নোটিফিকেশন চ্যানেল (নতুন ফাইল অটো পোস্ট)
_bot_id = None


def nc_norm_ref(raw):
    """@username, t.me লিংক বা চ্যাট আইডি → টেলিগ্রামের বোঝার মতো রূপ। ভুল ফরম্যাট হলে ValueError।"""
    s = (raw or "").strip()
    m = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{4,31})/?$", s)
    if m:
        s = "@" + m.group(1)
    if re.fullmatch(r"-\d{5,20}", s):
        return s
    if re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{4,31}", s):
        return s if s.startswith("@") else "@" + s
    raise ValueError("Channel must look like @a9xfiles or -1001234567890")


def nc_error_text(desc):
    """টেলিগ্রামের এরর → অ্যাডমিনের জন্য সহজ বার্তা।"""
    d = (desc or "").lower()
    if any(x in d for x in ("chat not found", "not a member", "not enough rights", "forbidden", "administrator",
                            "have no rights", "kicked", "peer_id_invalid", "chat_write_forbidden", "channel_private",
                            "can't post", "cannot post")):
        return "Channel Not Found / Bot is not Admin"
    return "Telegram error: " + (desc or "unknown error")


def nc_check(ref):
    """(ok, শিরোনাম বা এরর)। চ্যানেল আছে কি না, আর বট সেখানে অ্যাডমিন (পোস্ট করার অধিকারসহ) কি না দেখে।"""
    global _bot_id
    r = tg_call("getChat", chat_id=ref)
    if not r.get("ok"):
        return False, nc_error_text(r.get("description"))
    title = r["result"].get("title") or ref
    if _bot_id is None:
        me = tg_call("getMe")
        _bot_id = (me.get("result") or {}).get("id")
    m = tg_call("getChatMember", chat_id=ref, user_id=_bot_id)
    if not m.get("ok"):
        return False, nc_error_text(m.get("description"))
    mem = m["result"]
    if mem.get("status") == "creator":
        return True, title
    if mem.get("status") != "administrator":
        return False, "Channel Not Found / Bot is not Admin"
    if r["result"].get("type") == "channel" and not mem.get("can_post_messages"):
        return False, "Channel Not Found / Bot is not Admin (the bot needs the “Post messages” right)"
    return True, title


def nc_price(f):
    if f["price_cr"] > 0:
        return f"{f['price_cr']:,} Credits"
    if f["price_stars"] > 0:
        return f"{f['price_stars']:,} Stars"
    return "FREE"


def nc_rating_line(f):
    cnt = f.get("rating_cnt") or 0
    if not cnt:
        return "⭐ <b>New Drop • Be First To Rate!</b>"
    avg = f["rating_sum"] / cnt
    stars = "⭐" * max(1, min(5, int(avg + 0.5)))
    return f"⭐ <b>Rating:</b> {stars} {avg:.1f} ({cnt} review{'s' if cnt != 1 else ''})"


def nc_text(f):
    from html import escape
    d = (f.get("descr") or "").strip()[:600]
    d = escape(d) if d else "Premium file from " + escape(BRAND) + "."
    links = ""
    if (f.get("demo") or "").strip():
        links += f"🎬 <b>Live Demo:</b> {escape(f['demo'].strip())}\n"
    if (f.get("video") or "").strip():
        links += f"📺 <b>Tutorial:</b> {escape(f['video'].strip())}\n"
    return (f"<b>👑 {escape(BRAND)} 👑</b>\n"
            f"<b>🔥 NEW FILE DROPPED! 🔥</b>\n"
            f"<i>Premium Collection • Limited Drop</i>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📁 <b>File Name:</b> {escape(f['title'])}\n"
            f"📂 <b>Category:</b> {escape(f['ftype'] or 'FILE')}\n"
            f"💰 <b>Price:</b> {nc_price(f)}\n"
            f"{nc_rating_line(f)}\n"
            f"📥 <b>Downloads:</b> {f.get('downloads') or 0:,}\n"
            f"👤 <b>Seller:</b> {escape(f.get('seller_name') or BRAND)}\n\n"
            f"📝 <b>Description:</b>\n{d}\n\n"
            + (links + "\n" if links else "")
            + "━━━━━━━━━━━━━━━━")


def nc_kb(f):
    """চ্যানেল পোস্টের ২টা URL বাটন। দুটোই Mini App-কে সরাসরি ওই ফাইলে খোলে (startapp)।"""
    fid = int(f["id"])
    link = f"https://t.me/{BOT_USERNAME}?startapp="
    buy = "🛒 Get Now - FREE" if nc_price(f) == "FREE" else f"🛒 Buy Now - {nc_price(f)}"
    return {"inline_keyboard": [
        [tg_btn(buy, "success", url=f"{link}buy_{fid}")],
        [tg_btn("👀 View Details", "primary", url=f"{link}file_{fid}")]]}


def nc_send(ref, text, kb=None):
    """একটা চ্যানেলে পাঠায়। ফেরত: (ok, message_id, শিরোনাম, এরর)।"""
    try:
        ok, info = nc_check(ref)
        if not ok:
            return False, 0, "", info
        r = tg_send_message_retry(ref, text, kb)
        if r.get("ok"):
            return True, r["result"]["message_id"], info, ""
        return False, 0, info, nc_error_text(r.get("description"))
    except Exception as e:
        app.logger.exception("channel send failed: %s", ref)
        return False, 0, "", f"Send failed: {type(e).__name__}"


def nc_record(c, chid, ok, title, err, table="notify_channels"):
    """চ্যানেলের শেষ ফলাফল অ্যাডমিন প্যানেলে দেখানোর জন্য রাখে।"""
    c.execute(f"UPDATE {table} SET title=CASE WHEN ?!='' THEN ? ELSE title END, error=?, error_at=? WHERE id=?",
              (title, title, "" if ok else err, 0 if ok else now(), chid))


def channel_post_file(fid):
    """ফাইল লাইভ হলে ON থাকা সব চ্যানেলে একসাথে পোস্ট। যেটায় সমস্যা, সেটা বাদ পড়ে ও প্যানেলে এরর দেখায়।
    channel_sends টেবিলের কারণে একই ফাইল একই চ্যানেলে দুইবার যায় না।"""
    try:
        c = db_connect()
        try:
            f = db_one(c, "SELECT f.*, u.name AS seller_name FROM files f LEFT JOIN users u ON u.id=f.seller_id "
                          "WHERE f.id=? AND f.status='active'", (fid,))
            if not f:
                return
            todo = [ch for ch in db_rows(c, "SELECT id,chat_ref FROM notify_channels WHERE enabled=1 ORDER BY id")
                    if c.execute("INSERT OR IGNORE INTO channel_sends(file_id,channel_id,message_id,created_at) "
                                 "VALUES(?,?,0,?)", (fid, ch["id"], now())).rowcount]
            if not todo:
                return
            text, kb = nc_text(f), nc_kb(f)
            with ThreadPoolExecutor(max_workers=8) as pool:
                jobs = {pool.submit(nc_send, ch["chat_ref"], text, kb): ch["id"] for ch in todo}
                for job in as_completed(jobs):
                    chid, (ok, mid, title, err) = jobs[job], job.result()
                    if ok:
                        c.execute("UPDATE channel_sends SET message_id=? WHERE file_id=? AND channel_id=?", (mid, fid, chid))
                    else:
                        c.execute("DELETE FROM channel_sends WHERE file_id=? AND channel_id=?", (fid, chid))
                    nc_record(c, chid, ok, title, err)
        finally:
            c.close()
    except Exception:
        app.logger.exception("channel_post_file failed")


# ---------------------------------------------------------------- Purchase / Sales Log Channel
PAY_METHODS = {
    "credits": ("💰", "Credits", "এই User Credit দিয়ে File কিনেছে"),
    "stars": ("⭐", "Telegram Stars", "এই User Stars দিয়ে File কিনেছে"),
    "free": ("🎁", "Free Claim", "এই User Free তে File নিয়েছে"),
}


def sale_text(f, u, method, paid, ts):
    from html import escape
    icon, label, note = PAY_METHODS[method]
    first = escape(((u.get("first_name") or u.get("name") or "User").strip())[:64])
    uname = "@" + escape(u["username"]) if u.get("username") else "No Username"
    amount = "FREE" if method == "free" else f"{paid:,} {'Stars' if method == 'stars' else 'Credits'}"
    when = datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=6))).strftime("%d %b %Y, %I:%M %p")
    return (f"<b>💰 NEW PURCHASE! 💰</b>\n"
            f"<b>👑 {escape(BRAND)} 👑</b>\n"
            f"<i>Someone Just Unlocked Premium!</i>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📁 <b>File Name:</b> {escape(f['title'])}\n"
            f"📂 <b>Category:</b> {escape(f['ftype'] or 'FILE')}\n\n"
            f"👤 <b>Buyer Name:</b> {first}\n"
            f"🆔 <b>Username:</b> {uname}\n"
            f"🔢 <b>User ID:</b> <code>{int(u['id'])}</code>\n\n"
            f"{icon} <b>Payment Method:</b> {label}\n"
            f"💰 <b>Paid:</b> {amount}\n"
            f"⏰ <b>Time:</b> {when} (Dhaka Time)\n"
            f"{icon} {note}\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🔥 <b>{first} এই File টা কিনে ফেলছে!</b>\n"
            f"তুমি এখনো কিনো নাই? 👇")


def sale_kb(f):
    fid = int(f["id"])
    link = f"https://t.me/{BOT_USERNAME}?startapp="
    price = nc_price(f)
    buy = "🛒 Get This File - FREE" if price == "FREE" else f"🛒 Buy This File - {price}"
    return {"inline_keyboard": [
        [tg_btn(buy, "success", url=f"{link}buy_{fid}")],
        [tg_btn("👀 View File", "primary", url=f"{link}file_{fid}")]]}


def sale_post(uid, fid, method, paid):
    """কেনা সম্পন্ন হলে ON থাকা সব Sales Channel-এ পোস্ট। একই কেনা একই চ্যানেলে দুইবার যায় না।"""
    try:
        c = db_connect()
        try:
            f = db_one(c, "SELECT * FROM files WHERE id=?", (fid,))
            u = db_one(c, "SELECT * FROM users WHERE id=?", (uid,))
            bought = db_one(c, "SELECT created_at FROM purchases WHERE user_id=? AND file_id=?", (uid, fid))
            if not f or not u or not bought:
                return
            todo = [ch for ch in db_rows(c, "SELECT id,chat_ref FROM sales_channels WHERE enabled=1 ORDER BY id")
                    if c.execute("INSERT OR IGNORE INTO sales_sends(user_id,file_id,channel_id,created_at) "
                                 "VALUES(?,?,?,?)", (uid, fid, ch["id"], now())).rowcount]
            if not todo:
                return
            text, kb = sale_text(f, u, method, paid, bought["created_at"]), sale_kb(f)
            with ThreadPoolExecutor(max_workers=8) as pool:
                jobs = {pool.submit(nc_send, ch["chat_ref"], text, kb): ch["id"] for ch in todo}
                for job in as_completed(jobs):
                    chid, (ok, mid, title, err) = jobs[job], job.result()
                    if ok:
                        c.execute("UPDATE sales_sends SET message_id=? WHERE user_id=? AND file_id=? AND channel_id=?",
                                  (mid, uid, fid, chid))
                    else:
                        c.execute("DELETE FROM sales_sends WHERE user_id=? AND file_id=? AND channel_id=?", (uid, fid, chid))
                    nc_record(c, chid, ok, title, err, "sales_channels")
        finally:
            c.close()
    except Exception:
        app.logger.exception("sale_post failed")


def sale_hook(uid, fid, method, paid):
    """আলাদা থ্রেডে, যাতে কেনা বা ফাইল পাঠানো দেরি না হয়।"""
    threading.Thread(target=sale_post, args=(uid, fid, method, paid), daemon=True).start()


def new_file_hooks(fid):
    """ফাইল লাইভ হলে যা যা হবে: (১) চ্যানেলে পোস্ট, (২) অ্যাপ/বট নোটিফিকেশন — আলাদা থ্রেডে, একটা আরেকটাকে দেরি করায় না।"""
    threading.Thread(target=channel_post_file, args=(fid,), daemon=True).start()
    if NEW_FILE_NOTIFY:
        threading.Thread(target=announce_file, args=(fid,), daemon=True).start()


def on_callback(cq):
    """চ্যানেলের পোস্টের "Buy Now" (callback: buy_<file_id>)।"""
    qid, data, tu = cq["id"], cq.get("data", ""), cq.get("from") or {}

    def answer(text="", alert=True, url=None):
        tg_call("answerCallbackQuery", callback_query_id=qid, text=text[:200] or None,
                show_alert=alert if text else None, url=url)

    m = re.fullmatch(r"buy_(\d{1,12})", data)
    if not m or tu.get("is_bot"):
        return answer()
    fid = int(m.group(1))
    c = db_get()
    if not c.execute("SELECT 1 FROM users WHERE id=?", (tu["id"],)).fetchone():
        # বটকে কখনো /start করেনি → ফাইল পাঠানো যাবে না। বট খোলার লিংক দিই
        return answer(url=f"https://t.me/{BOT_USERNAME}?start=file_{fid}")
    u = ensure_user(tu)
    if u["banned"]:
        return answer("Your account is blocked.")
    f = db_one(c, "SELECT * FROM files WHERE id=? AND status='active'", (fid,))
    if not f:
        return answer("This file is no longer available.")
    if force_missing(u):
        return answer("Open the app and join the required channels first, then try again.")
    if owns(u, f):
        return answer("📩 You already own this file — sending it to your chat." if send_file_to(u["id"], fid)
                      else "You already own this file. Open the bot and press /start, then get it from the app.")
    if f["price_cr"] <= 0 and f["price_stars"] > 0:
        return answer("⭐ This file is sold for Stars. Tap “View Details” to buy it in the app.")
    try:
        buy_with_credits(u, f)
    except ApiError as e:
        return answer(str(e))
    sent = send_file_to(u["id"], fid)
    answer("✅ Purchased! The file is in your chat with the bot." if sent
           else "✅ Purchased! Open the bot, press /start, then get the file from the app.")


DROP_HEADLINES = ["🔥 NEW FILE DROPPED!", "✨ New Premium File Added!", "🚀 FRESH DROP IN THE VAULT!", "💎 New Premium File Unlocked!"]
TYPE_EMOJI = {"APK": "🤖", "ZIP": "🗜️", "SCRIPT": "💻", "PDF": "📄"}


def drop_headline(fid, free=False):
    """একই ফাইলের জন্য অ্যাপ ও টেলিগ্রামে একই টাইটেল দেখানোর জন্য ফাইল আইডি থেকে ঠিক হয়।"""
    return "🎁 FREE FILE DROPPED!" if free else DROP_HEADLINES[int(fid) % len(DROP_HEADLINES)]


def _price_text(f):
    if f["price_cr"] == 0 and f["price_stars"] == 0:
        return "🆓 FREE"
    parts = []
    if f["price_cr"]:
        parts.append(f"🪙 {f['price_cr']:,} credits")
    if f["price_stars"]:
        parts.append(f"⭐ {f['price_stars']:,} Stars")
    return " · ".join(parts)


def _fsize_text(b):
    return f"{b / 1048576:.1f} MB" if b > 1048576 else f"{max(1, round(b / 1024))} KB"


def drop_message(f):
    from html import escape
    free = f["price_cr"] == 0 and f["price_stars"] == 0
    return (f"<b>{drop_headline(f['id'], free)}</b>\n\n"
            f"<blockquote>{TYPE_EMOJI.get(f['ftype'], '📦')} <b>{escape(f['title'])}</b>\n\n"
            f"🗂 {f['ftype']} · {_fsize_text(f['size'])}\n{_price_text(f)}</blockquote>\n\n"
            f"🚀 <i>Be the first to grab it!</i>")


def announce_file(fid):
    """নতুন ফাইলের নোটিফিকেশন: (১) সব ইউজারের বেল লিস্টে এন্ট্রি → অ্যাপ খোলা থাকলে স্লাইড-ইন পপআপ,
    (২) যাদের টেলিগ্রাম-অ্যালার্ট চালু তাদের বট থেকে মেসেজ + View Now বাটন। বিক্রেতা নিজে পান না।"""
    try:
        c = db_connect()
        f = db_one(c, "SELECT * FROM files WHERE id=? AND status='active'", (fid,))
        if not f:
            c.close()
            return
        free = f["price_cr"] == 0 and f["price_stars"] == 0
        c.execute("INSERT INTO notifications(user_id,text,kind,file_id,created_at) "
                  "SELECT id,?, 'drop', ?, ? FROM users WHERE banned=0 AND id!=?",
                  (drop_headline(fid, free), fid, now(), f["seller_id"]))
        if NEW_FILE_TG_PUSH:
            text, kb = drop_message(f), tg_file_kb(fid)
            for r in c.execute("SELECT id FROM users WHERE banned=0 AND n_push=1 AND id!=?", (f["seller_id"],)).fetchall():
                tg_send_message_retry(r["id"], text, kb)
                time.sleep(0.04)  # টেলিগ্রামের সীমা (সেকেন্ডে ~৩০) মেনে
        c.close()
    except Exception:
        app.logger.exception("announce_file failed")


def drop_item(r):
    free = r["price_cr"] == 0 and r["price_stars"] == 0
    return {"id": r["id"], "file_id": r["file_id"], "title": r["title"], "ftype": r["ftype"], "size": r["size"],
            "price_cr": r["price_cr"], "price_stars": r["price_stars"], "free": free,
            "headline": drop_headline(r["file_id"], free), "created_at": r["created_at"]}


@api("/notify/poll")
def api_notify_poll(u):
    """অ্যাপ খোলা থাকলে ক্লায়েন্ট কিছুক্ষণ পরপর এটা ডাকে; `after` এর পরের নতুন ড্রপগুলো ফেরত দেয়।"""
    c = db_get()
    after = num(request.args.get("after"), 0, 10 ** 12)
    last = c.execute("SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=? AND kind='drop'", (u["id"],)).fetchone()[0]
    items, total = [], 0
    if NEW_FILE_NOTIFY and last > after:
        q = ("FROM notifications n JOIN files f ON f.id=n.file_id WHERE n.user_id=? AND n.kind='drop' "
             "AND n.id>? AND f.status='active'")
        total = c.execute("SELECT COUNT(*) " + q, (u["id"], after)).fetchone()[0]
        items = [drop_item(r) for r in db_rows(c, "SELECT n.id,n.file_id,n.created_at,f.title,f.ftype,f.size,f.price_cr,f.price_stars "
                                                  + q + " ORDER BY n.id DESC LIMIT 3", (u["id"], after))]
    unread = c.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read=0", (u["id"],)).fetchone()[0]
    # Coin → Star রিওয়ার্ড পপআপ (নতুন ফাইল অ্যালার্ট বন্ধ থাকলেও আসবে)
    rafter = num(request.args.get("rafter"), 0, 10 ** 12)
    rewards = db_rows(c, "SELECT id,text FROM notifications WHERE user_id=? AND kind='reward' AND id>? ORDER BY id DESC LIMIT 3",
                      (u["id"], rafter))
    return {"items": items, "total": total, "last": last, "unread": unread,
            "rewards": rewards, "rlast": rewards[0]["id"] if rewards else rafter}


@api("/notify/settings", ("POST",))
def api_notify_settings(u):
    b = body()
    col = {"sound": "n_sound", "vibe": "n_vibe", "push": "n_push"}
    sets = [(col[k], 1 if b.get(k) else 0) for k in col if k in b]
    if not sets:
        raise ApiError("Nothing to change.")
    c = db_get()
    for name, val in sets:  # name এখানে শুধু ওপরের হোয়াইটলিস্ট থেকে আসে
        c.execute(f"UPDATE users SET {name}=? WHERE id=?", (val, u["id"]))


@api("/file/<int:fid>")
def api_file_one(u, fid):
    r = file_list(u, " AND f.id=:fid", {"fid": fid}, limit=1)
    if not r:
        raise ApiError("❌ This file is no longer available", 404)
    return {"file": r[0]}


@api("/files/publish", ("POST",))
def api_publish(u):
    if u["role"] not in ("reseller", "admin"):
        raise ApiError("Seller access is required.", 403)
    if request.content_length and request.content_length > (MAX_FILE_MB + 2) * 1024 * 1024:
        raise ApiError(f"File is too large (max {MAX_FILE_MB} MB).", 413)
    title = request.form.get("title", "").strip()[:80]
    pc = num(request.form.get("price_cr"), 0, MAX_CR_PRICE)
    ps = num(request.form.get("price_stars"), 0, MAX_STAR_PRICE)
    up = request.files.get("file")
    descr = request.form.get("descr", "").strip()[:600]
    demo = request.form.get("demo", "").strip()[:200]
    video = request.form.get("video", "").strip()[:200]
    if demo:
        if demo.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{3,40}", demo):
            demo = "https://t.me/" + demo[1:]
        elif not re.match(r"https?://[^\s]+$", demo, re.I):
            raise ApiError("Live demo must be a website link (https://…) or a bot like @my_demo_bot.")
    if video and not re.match(r"https?://[^\s]+$", video, re.I):
        raise ApiError("Tutorial video must be a link starting with https://")
    if len(title) < 3:
        raise ApiError("Add a title (at least 3 characters).")
    if not up or not up.filename:
        raise ApiError("Choose a file to upload.")
    ext = up.filename.rsplit(".", 1)[-1].lower() if "." in up.filename else ""
    if ext not in ALLOWED_EXT:
        raise ApiError("File type not allowed. Allowed: " + ", ".join(sorted(ALLOWED_EXT)))
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)[-80:]
    path = os.path.join(UPLOAD_DIR, uuid.uuid4().hex + "_" + safe)
    up.save(path)
    size = os.path.getsize(path)
    if size > MAX_FILE_MB * 1024 * 1024:
        os.remove(path)
        raise ApiError(f"File is too large (max {MAX_FILE_MB} MB).")
    c = db_get()
    with db_tx(c):
        status = "pending" if (FILE_REVIEW and u["role"] != "admin") else "active"
        cur = c.execute("INSERT INTO files(seller_id,title,ftype,filename,path,size,price_cr,price_stars,created_at,descr,demo,video,status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (u["id"], title, EXT_TYPE.get(ext, "SCRIPT"), safe, path, size, pc, ps, now(), descr, demo, video, status))
        new_fid = cur.lastrowid
        add_xp(c, u["id"], "publish")
    if status == "pending":  # অ্যাডমিন রিভিউ না করা পর্যন্ত কেউ দেখবে না
        from html import escape
        alert_admins(f"🕓 <b>New file waiting for review</b>\n#{new_fid} {escape(title)} — by {escape(u['name'])}\nAdmin → File manager → Pending")
    else:  # নোটিফিকেশন চ্যানেলে পোস্ট + সবাইকে নতুন ফাইলের নোটিফিকেশন (ব্যাকগ্রাউন্ডে, পাবলিশ আটকায় না)
        new_file_hooks(new_fid)
    return {"ok": True, "id": new_fid, "status": status}


@api("/my/uploads")
def api_uploads(u):
    return {"files": db_rows(db_get(), "SELECT id,title,ftype,size,price_cr,price_stars,downloads,created_at,status,descr,demo,video "
                                       "FROM files WHERE seller_id=? ORDER BY id DESC LIMIT 50", (u["id"],))}


@api("/my/uploads/<int:fid>/edit", ("POST",))
def api_edit_upload(u, fid):
    b = body()
    c = db_get()
    row = c.execute("SELECT id FROM files WHERE id=? AND seller_id=? AND status!='removed'", (fid, u["id"])).fetchone()
    if not row:
        raise ApiError("File not found.", 404)
    sets, vals = [], []
    if "title" in b:
        title = (b.get("title") or "").strip()[:80]
        if len(title) < 3:
            raise ApiError("Add a title (at least 3 characters).")
        sets.append("title=?"); vals.append(title)
    if "price_cr" in b:
        sets.append("price_cr=?"); vals.append(num(b.get("price_cr"), 0, MAX_CR_PRICE))
    if "price_stars" in b:
        sets.append("price_stars=?"); vals.append(num(b.get("price_stars"), 0, MAX_STAR_PRICE))
    if "descr" in b:
        sets.append("descr=?"); vals.append((b.get("descr") or "").strip()[:600])
    if "demo" in b:
        demo = (b.get("demo") or "").strip()[:200]
        if demo:
            if demo.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{3,40}", demo):
                demo = "https://t.me/" + demo[1:]
            elif not re.match(r"https?://[^\s]+$", demo, re.I):
                raise ApiError("Live demo must be a website link (https://…) or a bot like @my_demo_bot.")
        sets.append("demo=?"); vals.append(demo)
    if "video" in b:
        video = (b.get("video") or "").strip()[:200]
        if video and not re.match(r"https?://[^\s]+$", video, re.I):
            raise ApiError("Tutorial video must be a link starting with https://")
        sets.append("video=?"); vals.append(video)
    if not sets:
        raise ApiError("Nothing to change.")
    vals.append(fid)
    c.execute(f"UPDATE files SET {','.join(sets)} WHERE id=?", vals)
    return {"ok": True}


@api("/my/uploads/<int:fid>/delete", ("POST",))
def api_delete_upload(u, fid):
    cur = db_get().execute("UPDATE files SET status='removed' WHERE id=? AND seller_id=?", (fid, u["id"]))
    if not cur.rowcount:
        raise ApiError("File not found.", 404)


# ---------------------------------------------------------------- API: টাস্ক
def chan_link(ch):
    return ch["link"] or "https://t.me/" + ch["chat_ref"].lstrip("@")


@api("/tasks")
def api_tasks(u):
    c = db_get()
    chans = db_rows(c, "SELECT * FROM channels WHERE status='active' AND (spots>0 OR id IN "
                       "(SELECT channel_id FROM channel_joins WHERE user_id=?)) ORDER BY id DESC", (u["id"],))
    joined = {r[0] for r in c.execute("SELECT channel_id FROM channel_joins WHERE user_id=?", (u["id"],))}
    view = [{"id": ch["id"], "title": ch["title"], "kind": ch["kind"], "reward": ch["reward"], "spots": ch["spots"],
             "joined": ch["id"] in joined, "link": chan_link(ch)} for ch in chans if ch["owner_id"] != u["id"]]
    mine = db_rows(c, "SELECT id,title,spots,joined,status FROM channels WHERE owner_id=? ORDER BY id DESC", (u["id"],))
    ad_left = len(ad_available_sites(c, u["id"]))
    ad_total = c.execute("SELECT COUNT(*) FROM ad_sites WHERE enabled=1 AND api_key!=''").fetchone()[0]
    earned = c.execute("SELECT COALESCE(SUM(amount),0) FROM transactions WHERE user_id=? AND type IN ('task','ad')",
                       (u["id"],)).fetchone()[0]
    done = sum(1 for v in view if v["joined"])
    return {"channels": view, "mine": mine, "slots": u["slots"], "earned": earned,
            "progress": round(100 * done / len(view)) if view else 0,
            "ad": {"enabled": ad_left > 0, "left": ad_left, "reward": AD_REWARD, "max": max(ad_total, ad_left)}}


@api("/tasks/join", ("POST",))
def api_join(u):
    c = db_get()
    ch = db_one(c, "SELECT * FROM channels WHERE id=? AND status='active'", (num(body().get("channel_id")),))
    if not ch:
        raise ApiError("Channel not found.", 404)
    if c.execute("SELECT 1 FROM channel_joins WHERE user_id=? AND channel_id=?", (u["id"], ch["id"])).fetchone():
        raise ApiError("You already completed this task.")
    if ch["spots"] <= 0:
        raise ApiError("No spots left on this channel.")
    st = tg_is_member(ch["chat_ref"], u["id"])
    if st is None:
        raise ApiError("Can't verify this channel right now. Please contact support.", 503)
    if not st:
        raise ApiError("Join the channel first, then tap Verify.")
    try:
        with db_tx(c):
            if not c.execute("UPDATE channels SET spots=spots-1, joined=joined+1 WHERE id=? AND spots>0", (ch["id"],)).rowcount:
                raise ApiError("No spots left on this channel.")
            c.execute("INSERT INTO channel_joins(user_id,channel_id) VALUES(?,?)", (u["id"], ch["id"]))
            db_adjust(c, u["id"], ch["reward"], "task", "Joined " + ch["title"])
            c.execute("UPDATE users SET tasks_done=tasks_done+1 WHERE id=?", (u["id"],))
            add_xp(c, u["id"], "task")
    except sqlite3.IntegrityError:
        raise ApiError("You already completed this task.")
    return {"ok": True, "reward": ch["reward"]}


# ---------------------------------------------------------------- বিজ্ঞাপন (Short-Link সাইট: VP Link / Air Link ...)
# ফ্লো: Watch Ad চাপলে ON থাকা সাইটগুলোর একটা র‍্যান্ডম বাছা হয় → ওই সাইটের API দিয়ে ইউজারের জন্য আলাদা ওয়ান-টাইম লিংক →
# ইউজার বিজ্ঞাপন দেখে শেষ করলে সাইট তাকে আমাদের /ad/v/<token>-এ পাঠায় → সেখান থেকে বটে (start=adv_<token>) →
# বট টেলিগ্রামের নিজের user id দিয়ে মিলিয়ে ভেরিফাই করে ও রিওয়ার্ড দেয়। লিংক শুধু যে ইউজার বানিয়েছে তার, আর একবারই চলে।
def ad_norm_site(domain):
    """ইউজারের লেখা ডোমেইন/URL থেকে (https://host, host) বানায়। ভুল হলে ValueError।"""
    d = (domain or "").strip()
    if not d:
        raise ValueError("Enter the website URL / domain.")
    if "://" not in d:
        d = "https://" + d
    pu = urlparse(d)
    host = (pu.hostname or "").lower()
    if pu.scheme not in ("http", "https") or not host or "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("That website URL / domain does not look right.")
    origin = f"{pu.scheme}://{pu.netloc.lower()}"
    return origin, re.sub(r"^www\.", "", host)


def ad_available_sites(c, uid):
    """ON থাকা সাইট, যেগুলো এই ইউজার আগে কমপ্লিট করেনি (কমপ্লিট করা সাইট তার সামনে আর আসে না)।"""
    return db_rows(c, "SELECT * FROM ad_sites WHERE enabled=1 AND api_key!='' AND host NOT IN "
                      "(SELECT site_host FROM ad_links WHERE user_id=? AND status='completed') ORDER BY id", (uid,))


def ad_shorten(site, dest):
    """সাইটের API (VP Link / Air Link ... সবই একই adlinkfly-ধরনের /api?api=KEY&url=URL) দিয়ে ছোট লিংক বানায়।"""
    try:
        r = requests.get(site["domain"].rstrip("/") + "/api", params={"api": site["api_key"], "url": dest},
                         timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        txt = (r.text or "").strip()
        link = ""
        try:
            j = r.json()
            if isinstance(j, dict) and str(j.get("status", "")).lower() not in ("error", "fail", "failed"):
                link = str(j.get("shortenedUrl") or j.get("shortened_url") or j.get("short_url") or j.get("url") or "")
            elif isinstance(j, dict):
                app.logger.warning("ad site %s refused: %s", site["name"], j.get("message") or j.get("msg"))
        except ValueError:
            if txt.startswith("http") and "\n" not in txt and " " not in txt:
                link = txt
        link = link.replace("\\/", "/").strip()
        if link.startswith(("http://", "https://")) and urlparse(link).hostname:
            return link
    except requests.RequestException:
        app.logger.warning("ad site %s unreachable", site["name"])
    return None


def ad_bot_link(token):
    return f"https://t.me/{BOT_USERNAME}?start=adv_{token}"


@api("/ad/start", ("POST",))
def api_ad_start(u):
    c = db_get()
    uid = u["id"]
    avail = ad_available_sites(c, uid)
    if not avail:
        raise ApiError("No ads are available for you right now.")
    ttl = AD_LINK_TTL_MIN * 60
    for row in db_rows(c, "SELECT * FROM ad_links WHERE user_id=? AND status='pending' ORDER BY id DESC", (uid,)):
        alive = now() - row["created_at"] < ttl and row["site_host"] in {a["host"] for a in avail}
        if alive and row["visited_at"]:  # বিজ্ঞাপন শেষ করেছে, শুধু বটে ভেরিফাই বাকি
            return {"url": ad_bot_link(row["link_token"]), "wait": 0, "resume": True}
        if alive and row["short_url"] and now() - row["created_at"] < 600:  # একই লিংক আবার দিই, নতুন লিংক নষ্ট করি না
            return {"url": row["short_url"], "wait": AD_WAIT_SECONDS}
    c.execute("UPDATE ad_links SET status='expired' WHERE user_id=? AND status='pending'", (uid,))
    random.shuffle(avail)
    for site in avail[:3]:
        token = secrets.token_urlsafe(24)
        short = ad_shorten(site, f"{BASE_URL}/ad/v/{token}")
        if short:
            c.execute("INSERT INTO ad_links(user_id,link_token,site_id,site_name,site_host,short_url,status,created_at) "
                      "VALUES(?,?,?,?,?,?,'pending',?)", (uid, token, site["id"], site["name"], site["host"], short, now()))
            return {"url": short, "wait": AD_WAIT_SECONDS}
    raise ApiError("Ads are not available right now. Please try again in a moment.", 503)


@api("/ad/check", ("POST",))
def api_ad_check(u):
    r = db_one(db_get(), "SELECT status FROM ad_links WHERE user_id=? ORDER BY id DESC LIMIT 1", (u["id"],))
    return {"status": r["status"] if r else "none", "reward": AD_REWARD}


def ad_complete(uid, token):
    """টেলিগ্রামে যাচাই হওয়া user id দিয়ে লিংক ভেরিফাই। ফেরত: (ok, কোড, সাইটের নাম)।"""
    c = db_get()
    token = re.sub(r"[^A-Za-z0-9_-]", "", token or "")[:64]
    with db_tx(c):
        row = db_one(c, "SELECT * FROM ad_links WHERE link_token=?", (token,))
        if not row:
            return False, "invalid", ""
        if row["user_id"] != uid:  # লিংক অন্য ইউজারের
            return False, "foreign", ""
        if row["status"] == "completed":
            return False, "used", row["site_name"]
        if row["status"] != "pending":
            return False, "expired", row["site_name"]
        if now() - row["created_at"] > AD_LINK_TTL_MIN * 60:
            c.execute("UPDATE ad_links SET status='expired' WHERE id=?", (row["id"],))
            return False, "expired", row["site_name"]
        if not row["visited_at"]:  # সাইটের বিজ্ঞাপন পেজ পেরিয়ে আসেনি
            return False, "notvisited", row["site_name"]
        try:
            if c.execute("SELECT 1 FROM ad_links WHERE user_id=? AND site_host=? AND status='completed'",
                         (uid, row["site_host"])).fetchone():
                c.execute("UPDATE ad_links SET status='expired' WHERE id=?", (row["id"],))
                return False, "dup", row["site_name"]
            if not c.execute("UPDATE ad_links SET status='completed', completed_at=? WHERE id=? AND status='pending'",
                             (now(), row["id"])).rowcount:
                return False, "used", row["site_name"]
        except sqlite3.IntegrityError:
            return False, "dup", row["site_name"]
        db_adjust(c, uid, AD_REWARD, "ad", "Watched an ad · " + row["site_name"])
        add_xp(c, uid, "ad")
        db_notify(c, uid, f"✅ বিজ্ঞাপন ভেরিফাই হয়েছে! +{AD_REWARD} credits")
    return True, "ok", row["site_name"]


AD_FAIL_TEXT = {
    "invalid": "❌ এই লিংকটা ঠিক নেই।",
    "foreign": "⛔ এই লিংকটা আপনার অ্যাকাউন্টের জন্য বানানো নয়। অ্যাপ থেকে নিজের লিংক নিন।",
    "used": "⚠️ এই লিংক আগেই ব্যবহার হয়ে গেছে।",
    "expired": "⌛ এই লিংকের মেয়াদ শেষ। অ্যাপে গিয়ে আবার Watch an ad চাপুন।",
    "notvisited": "⚠️ বিজ্ঞাপন সম্পূর্ণ করা হয়নি। অ্যাপ থেকে আবার চেষ্টা করুন।",
    "dup": "⚠️ এই সাইটের বিজ্ঞাপন আপনি আগেই করেছেন।",
}


def on_ad_verify(m, u, token):
    ok, code, site = ad_complete(u["id"], token)
    kb = tg_open_kb("Open " + BRAND)
    if ok:
        tg_send_message(m["chat"]["id"], f"✅ <b>ভেরিফাই সফল!</b>\n+{AD_REWARD} credits আপনার ব্যালেন্সে যোগ হয়েছে।", kb)
    else:
        tg_send_message(m["chat"]["id"], AD_FAIL_TEXT.get(code, "❌ ভেরিফাই করা যায়নি।"), kb)


AD_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>{refresh}<style>html,body{{margin:0;height:100%;background:#0a0907;color:#b9ab86;font:16px system-ui,sans-serif}}
body{{display:grid;place-items:center;text-align:center;padding:24px}}h1{{color:#f6f0e0;font-size:22px;margin:0 0 10px}}
a.b{{display:inline-block;margin-top:18px;padding:13px 26px;border-radius:14px;background:linear-gradient(90deg,#f6e3a1,#d4a93f);color:#1a1405;font-weight:700;text-decoration:none}}</style>
</head><body><div><h1>{head}</h1><p>{msg}</p>{btn}</div></body></html>"""


def ad_page(head, msg, link="", label="", code=200):
    refresh = f'<meta http-equiv="refresh" content="0;url={html_escape(link)}">' if link else ""
    btn = f'<a class="b" href="{html_escape(link)}">{html_escape(label)}</a>' if link else ""
    r = app.response_class(AD_PAGE.format(title=html_escape(head), refresh=refresh, head=html_escape(head),
                                          msg=html_escape(msg), btn=btn), status=code, mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    r.headers["Referrer-Policy"] = "no-referrer"
    return r


@app.get("/ad/v/<token>")
def ad_visit(token):
    """Short-Link সাইট বিজ্ঞাপনের পর ইউজারকে এখানে পাঠায়। এখানে শুধু 'পেরিয়ে এসেছে' চিহ্ন বসে; রিওয়ার্ড বটে ভেরিফাইয়ের সময় (ইউজার id মিলিয়ে)।"""
    token = re.sub(r"[^A-Za-z0-9_-]", "", token)[:64]
    c = db_get()
    row = db_one(c, "SELECT * FROM ad_links WHERE link_token=?", (token,))
    if not row or row["status"] != "pending" or now() - row["created_at"] > AD_LINK_TTL_MIN * 60:
        return ad_page("Link not valid", "This link was already used or has expired. Go back to the app and tap Watch an ad again.", code=410)
    if AD_WAIT_SECONDS and now() - row["created_at"] < AD_WAIT_SECONDS:
        c.execute("UPDATE ad_links SET status='expired' WHERE id=? AND status='pending'", (row["id"],))
        return ad_page("Too fast", "The ad was not completed. Go back to the app and try again.", code=403)
    c.execute("UPDATE ad_links SET visited_at=? WHERE id=? AND visited_at IS NULL", (now(), row["id"]))
    return ad_page("Almost done…", "Opening Telegram to verify your reward.", ad_bot_link(token), "Open Telegram")


@api("/channels/add", ("POST",))
def api_add_channel(u):
    b = body()
    uname = str(b.get("username", "")).strip().lstrip("@")
    slots = num(b.get("slots"), 1, 10 ** 6)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", uname):
        raise ApiError("Enter a public channel username, like @mychannel.")
    c = db_get()
    with db_tx(c):
        if not c.execute("UPDATE users SET slots=slots-? WHERE id=? AND slots>=?", (slots, u["id"], slots)).rowcount:
            raise ApiError("Not enough slots. Invite friends to earn more.")
        c.execute("INSERT INTO channels(chat_ref,title,kind,reward,spots,owner_id,status,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?)", ("@" + uname, "@" + uname, "public", CHANNEL_JOIN_REWARD, slots,
                                              u["id"], "pending", now()))
    alert_admins(f"📣 New channel request: @{uname} ({slots} slots) from user {u['id']}.\n"
                 "Add the bot as an admin of that channel, then approve it in the admin panel.")


# ---------------------------------------------------------------- API: ওয়ালেট
@api("/wallet")
def api_wallet(u):
    c = db_get()
    txs = db_rows(c, "SELECT type,amount,unit,note,created_at FROM transactions WHERE user_id=? "
                     "ORDER BY id DESC LIMIT 30", (u["id"],))
    top = db_rows(c, "SELECT u.id,u.name,COUNT(*) n FROM users r JOIN users u ON u.id=r.referred_by "
                     "GROUP BY u.id ORDER BY n DESC LIMIT 5")
    return {"user": user_view(u), "txs": txs, "top": top,
            "ref_link": f"https://t.me/{BOT_USERNAME}?start=ref{u['id']}",
            "stars_paid": c.execute("SELECT COALESCE(SUM(stars),0) FROM payments WHERE user_id=? AND status='paid' "
                                    "AND kind='topup'", (u["id"],)).fetchone()[0]}


@api("/invoice", ("POST",))
def api_invoice(u):
    b = body()
    kind = b.get("kind")
    c = db_get()
    if kind == "topup":
        i = num(b.get("pkg"), 0, len(PACKAGES) - 1)
        pk = PACKAGES[i]
        return make_invoice(u, "topup", {"pkg": i}, pk["stars"], f"{pk['credits'] + pk['bonus']} credits", "Wallet top-up")
    if kind == "seller":
        if u["role"] in ("reseller", "admin"):
            raise ApiError("You are already a seller.")
        if c.execute("SELECT 1 FROM seller_requests WHERE user_id=? AND status='pending'", (u["id"],)).fetchone():
            raise ApiError("Your seller request is already waiting for review.")
        return make_invoice(u, "seller", {}, SELLER_FEE_STARS, "Seller access", "One-time seller fee")
    if kind == "sellstars":
        if not ENABLE_SELL_STARS:
            raise ApiError("This feature is turned off.")
        stars = num(b.get("stars"))
        country, method, acct = b.get("country"), b.get("method"), str(b.get("account", "")).strip()
        if stars not in SELL_STARS_OPTIONS:
            raise ApiError("Choose an amount.")
        if country == "BD":
            if method not in ("bKash", "Nagad", "Rocket") or not re.fullmatch(r"01[3-9]\d{8}", acct):
                raise ApiError("Enter a valid 11-digit mobile number (01XXXXXXXXX).")
        elif country == "OTHER":
            method = "Binance"
            if not 3 <= len(acct) <= 60:
                raise ApiError("Enter your Binance Pay ID or email.")
        else:
            raise ApiError("Choose your country.")
        return make_invoice(u, "sellstars", {"stars": stars, "country": country, "method": method, "account": acct,
                                             "bdt": bdt_for(stars)}, stars, f"Sell {stars} Stars", "Stars cash-out")
    if kind == "filestars":
        return _file_invoice(u, num(b.get("file_id")))
    if kind == "vip":
        plan = str(b.get("plan", ""))
        if plan not in ("30", "90"):
            raise ApiError("Choose a VIP plan.")
        days = int(plan)
        stars = VIP_30_STARS if days == 30 else VIP_90_STARS
        return make_invoice(u, "vip", {"days": days}, stars, f"Premium VIP · {days} days",
                            "VIP badge, file discount & daily bonus")
    raise ApiError("Unknown payment type.")


def _file_invoice(u, fid):
    f = get_file(fid)
    if owns(u, f):
        raise ApiError("You already own this file.")
    if f["price_stars"] <= 0:
        raise ApiError("This file can't be bought with Stars.")
    stars = apply_vip_discount(u, f["price_stars"])
    return make_invoice(u, "filestars", {"file_id": fid}, stars, f["title"], "File purchase")


@api("/exchange", ("POST",))
def api_exchange(u):
    rate = EXCHANGE_CREDITS_PER_STAR
    cr = num(body().get("credits"))
    stars = cr // rate
    if stars < 1:
        raise ApiError(f"Minimum is {rate} credits.")
    cr = stars * rate
    c = db_get()
    with db_tx(c):
        if not db_adjust(c, u["id"], -cr, "exchange", f"Exchanged to {stars} Stars"):
            raise ApiError("Not enough credits.")
        db_adjust(c, u["id"], stars, "exchange", f"From {cr} credits", unit="stars")
    return {"ok": True, "stars": stars}


@api("/withdraw", ("POST",))
def api_withdraw(u):
    b = body()
    stars = num(b.get("stars"))
    method, acct = b.get("method"), str(b.get("account", "")).strip()
    if stars < WITHDRAW_MIN_STARS:
        raise ApiError(f"Minimum withdrawal is {WITHDRAW_MIN_STARS} Stars.")
    if method not in ("bKash", "Nagad", "Rocket") or not re.fullmatch(r"01[3-9]\d{8}", acct):
        raise ApiError("Enter a valid 11-digit mobile number (01XXXXXXXXX).")
    c = db_get()
    with db_tx(c):
        if not db_adjust(c, u["id"], -stars, "withdraw", f"Withdraw {stars} Stars", unit="stars"):
            raise ApiError("Not enough Stars.")
        c.execute("INSERT INTO withdrawals(user_id,stars,bdt,method,account,created_at) VALUES(?,?,?,?,?,?)",
                  (u["id"], stars, withdraw_bdt(stars), method, acct, now()))
    alert_admins(f"💸 Withdraw request: user {u['id']}, {stars}⭐ → {withdraw_bdt(stars)}৳ ({method} {acct})")
    return {"ok": True, "bdt": withdraw_bdt(stars)}


@api("/promo", ("POST",))
def api_promo(u):
    code = str(body().get("code", "")).strip().upper()[:30]
    c = db_get()
    with db_tx(c):
        p = db_one(c, "SELECT * FROM promo WHERE code=? AND active=1", (code,))
        if not p or (p["max_uses"] and p["used"] >= p["max_uses"]):
            raise ApiError("This promo code is invalid or has expired.")
        if c.execute("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (code, u["id"])).fetchone():
            raise ApiError("You already used this code.")
        c.execute("INSERT INTO promo_uses(code,user_id) VALUES(?,?)", (code, u["id"]))
        c.execute("UPDATE promo SET used=used+1 WHERE code=?", (code,))
        db_adjust(c, u["id"], p["credits"], "promo", "Promo " + code)
    return {"ok": True, "credits": p["credits"]}


# ---------------------------------------------------------------- API: প্রোফাইল মেনু
@api("/leaderboard")
def api_leaderboard(u):
    c = db_get()
    return {
        "referrers": db_rows(c, "SELECT u.id,u.name,COUNT(*) n FROM users r JOIN users u ON u.id=r.referred_by "
                                "GROUP BY u.id ORDER BY n DESC LIMIT 10"),
        "sellers": db_rows(c, "SELECT u.id,u.name,COUNT(*) n FROM purchases p JOIN files f ON f.id=p.file_id "
                              "JOIN users u ON u.id=f.seller_id WHERE p.user_id!=f.seller_id "
                              "GROUP BY u.id ORDER BY n DESC LIMIT 10")}


MAX_SHOWN_BADGES = 3
# অটো মোডে সবচেয়ে দামি ব্যাজ আগে দেখানো হয় (সর্বোচ্চ ৩টি)
BADGE_AUTO_PRIORITY = ["champion", "legend", "elite_seller", "premium_vip", "streak_legend",
                       "diamond_ref", "gold_ref", "pro_seller", "silver_ref", "streak_fire",
                       "power_user", "bronze_ref", "seller"]


def badge_earn_flags(u):
    c = db_get()
    buys = c.execute("SELECT COUNT(*) FROM purchases WHERE user_id=?", (u["id"],)).fetchone()[0]
    refs = c.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (u["id"],)).fetchone()[0]
    dl_mine = c.execute("SELECT COUNT(*) FROM purchases p JOIN files f ON f.id=p.file_id "
                         "WHERE f.seller_id=? AND p.user_id!=f.seller_id", (u["id"],)).fetchone()[0]
    top3 = c.execute("SELECT u.id FROM users r JOIN users u ON u.id=r.referred_by "
                      "GROUP BY u.id HAVING COUNT(*)>=10 ORDER BY COUNT(*) DESC LIMIT 3").fetchall()
    is_champion = any(r["id"] == u["id"] for r in top3)
    days_member = (now() - (u["created_at"] or now())) // 86400
    return [
        ("bronze_ref", refs >= 5),
        ("silver_ref", refs >= 25),
        ("gold_ref", refs >= 100),
        ("diamond_ref", refs >= 250),
        ("seller", u["role"] in ("reseller", "admin")),
        ("pro_seller", dl_mine >= 50),
        ("elite_seller", dl_mine >= 250),
        ("streak_fire", u["best_streak"] >= 7),
        ("streak_legend", u["best_streak"] >= 30),
        ("premium_vip", vip_active(u)),
        ("champion", is_champion),
        ("power_user", buys >= 30),
        ("legend", days_member >= 180),
    ]


def badge_shown_set(u, defs=None):
    defs = defs if defs is not None else badge_earn_flags(u)
    earned = [i for i, e in defs if e]
    mode = u["badge_mode"] or "auto"
    if mode == "auto":
        shown = [i for i in BADGE_AUTO_PRIORITY if i in earned][:MAX_SHOWN_BADGES]
    else:
        hidden = set(filter(None, u["hidden_badges"].split(",")))
        shown = [i for i in earned if i not in hidden][:MAX_SHOWN_BADGES]
    return mode, set(shown)


def badge_list(u):
    defs = badge_earn_flags(u)
    mode, shown = badge_shown_set(u, defs)
    return [{"id": i, "earned": e, "shown": e and i in shown} for i, e in defs], mode, len(shown)


@api("/badges")
def api_badges(u):
    badges, mode, n_shown = badge_list(u)
    return {"badges": badges, "mode": mode, "shown": n_shown, "max_shown": MAX_SHOWN_BADGES}


@api("/badges/toggle", ("POST",))
def api_badge_toggle(u):
    bid = str(body().get("id", ""))
    c = db_get()
    with db_tx(c):
        defs = badge_earn_flags(u)
        earned = {i for i, e in defs if e}
        if bid not in earned:
            raise ApiError("This badge isn't earned yet.")
        _, shown_before = badge_shown_set(u, defs)
        hidden = set(filter(None, u["hidden_badges"].split(",")))
        showing_now = bid in shown_before
        if not showing_now and len(shown_before) >= MAX_SHOWN_BADGES:
            raise ApiError(f"You can only show {MAX_SHOWN_BADGES} badges at a time. Hide one first.")
        hidden.symmetric_difference_update({bid})
        # প্রথমবার কোনো ব্যাজ ম্যানুয়ালি ট্যাপ করলেই মোড ম্যানুয়ালে চলে যায়
        c.execute("UPDATE users SET hidden_badges=?, badge_mode='manual' WHERE id=?",
                  (",".join(sorted(hidden)), u["id"]))


@api("/badges/mode", ("POST",))
def api_badge_mode(u):
    action = str(body().get("action", ""))
    c = db_get()
    with db_tx(c):
        if action == "auto":
            c.execute("UPDATE users SET badge_mode='auto' WHERE id=?", (u["id"],))
        elif action == "hideall":
            earned = {i for i, e in badge_earn_flags(u) if e}
            c.execute("UPDATE users SET badge_mode='manual', hidden_badges=? WHERE id=?",
                      (",".join(sorted(earned)), u["id"]))
        else:
            raise ApiError("Unknown action.")


@api("/requests")
def api_requests(u):
    c = db_get()
    rs = db_rows(c, "SELECT r.id,r.text,r.votes,r.status,u.name,"
                    "(SELECT COUNT(*) FROM request_votes v WHERE v.request_id=r.id AND v.user_id=?) AS voted "
                    "FROM file_requests r JOIN users u ON u.id=r.user_id ORDER BY r.status='open' DESC, r.votes DESC, r.id DESC LIMIT 40",
                 (u["id"],))
    return {"requests": rs}


@api("/requests/new", ("POST",))
def api_request_new(u):
    text = str(body().get("text", "")).strip()[:200]
    if len(text) < 5:
        raise ApiError("Describe the file you need (at least 5 characters).")
    c = db_get()
    if c.execute("SELECT COUNT(*) FROM file_requests WHERE user_id=? AND created_at>?", (u["id"], now() - 86400)).fetchone()[0] >= 3:
        raise ApiError("You can post 3 requests per day.")
    c.execute("INSERT INTO file_requests(user_id,text,created_at) VALUES(?,?,?)", (u["id"], text, now()))


@api("/requests/<int:rid>/vote", ("POST",))
def api_request_vote(u, rid):
    c = db_get()
    with db_tx(c):
        if c.execute("INSERT OR IGNORE INTO request_votes(request_id,user_id) VALUES(?,?)", (rid, u["id"])).rowcount:
            c.execute("UPDATE file_requests SET votes=votes+1 WHERE id=?", (rid,))


@api("/notifications")
def api_notifications(u):
    c = db_get()
    items = db_rows(c, "SELECT n.text,n.read,n.created_at,n.kind,n.file_id,f.title,f.ftype,f.size,f.price_cr,f.price_stars,f.status "
                       "FROM notifications n LEFT JOIN files f ON f.id=n.file_id AND n.kind='drop' "
                       "WHERE n.user_id=? ORDER BY n.id DESC LIMIT 30", (u["id"],))
    for x in items:
        x["drop"] = x["kind"] == "drop" and x["status"] == "active"
        x["free"] = bool(x["drop"]) and x["price_cr"] == 0 and x["price_stars"] == 0
    c.execute("UPDATE notifications SET read=1 WHERE user_id=?", (u["id"],))
    return {"items": items}


# ---------------------------------------------------------------- রিমাইন্ডার (cron)
def run_reminders(limit_seconds=25):
    c = db_connect()
    t0, sent = time.time(), 0
    text = "🔥 আজকের Daily bonus নিতে ভুলবেন না! Streak ভাঙার আগেই claim করুন।"
    for r in c.execute("SELECT id FROM users WHERE reminder=1 AND banned=0 AND last_bonus!=? AND last_remind!=?",
                       (today(), today())).fetchall():
        if time.time() - t0 > limit_seconds:
            break
        tg_send_message(r["id"], text, tg_open_kb("Claim bonus"))
        c.execute("UPDATE users SET last_remind=? WHERE id=?", (today(), r["id"]))
        sent += 1
        time.sleep(0.05)
    c.close()
    return sent


@app.get("/cron/remind")
def cron_remind():
    if "WEBHOOK_SECRET" in unsafe_settings() or request.args.get("key") != WEBHOOK_SECRET:
        abort(403)
    return f"sent {run_reminders()}"


@app.get("/cron/backup")
def cron_backup():
    if "WEBHOOK_SECRET" in unsafe_settings() or request.args.get("key") != WEBHOOK_SECRET:
        abort(403)
    r = backup_run_auto()
    return f"ok {r['name']} ({r['size']} bytes), sent to {r['sent']} admin(s)"


@app.get("/setup")
def setup_page():
    if request.args.get("key") != ADMIN_PASSWORD:
        abort(403)
    bad = unsafe_settings()
    if bad:
        return jsonify(error="Change these in your .env file first: " + ", ".join(bad)), 400
    return jsonify(tg_setup())


# ================================================================ ADMIN প্যানেল
def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        uid = session.get("admin_uid")
        if uid:  # টেলিগ্রাম দিয়ে ঢুকলে: অ্যাডমিন রোল সরে গেলে সাথে সাথে প্যানেল বন্ধ
            r = db_one(db_get(), "SELECT role,banned FROM users WHERE id=?", (uid,))
            if not r or r["role"] != "admin" or r["banned"]:
                session.clear()
                return redirect(url_for("admin_login"))
        return fn(*a, **kw)
    return wrapper


TG_ADMIN_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0a0907"><title>Admin</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>html,body{margin:0;height:100%;background:#0a0907;color:#b9ab86;font:15px system-ui,sans-serif}
body{display:grid;place-items:center;text-align:center}
a{color:#e5c15d}.s{width:34px;height:34px;border-radius:50%;border:3px solid #ffffff22;border-top-color:#e5c15d;animation:r .8s linear infinite;margin:0 auto 14px}
@keyframes r{to{transform:rotate(360deg)}}</style></head><body><div id="m"><div class="s"></div>Opening admin panel…</div>
<script>
const tg=window.Telegram&&Telegram.WebApp;if(tg){tg.ready();tg.expand();try{tg.setHeaderColor("#0a0907");tg.setBackgroundColor("#0a0907")}catch(e){}}
(async()=>{const m=document.getElementById("m");
 if(!tg||!tg.initData){m.innerHTML="Open this from the bot with the Admin Panel button.";return}
 try{const r=await fetch("/admin/tg-login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({initData:tg.initData})});
  const j=await r.json();if(!r.ok)throw new Error(j.error||"Not allowed");location.replace(j.url||"/admin")}
 catch(e){m.innerHTML="⛔ "+e.message+'<br><br><a href="/app">Back to app</a>'}})();
</script></body></html>"""


@app.get("/admin/tg")
def admin_tg():
    r = app.response_class(TG_ADMIN_HTML, mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/admin/tg-login")
def admin_tg_login():
    """Telegram initData যাচাই করে শুধু আসল অ্যাডমিনকে সেশন দেয়। বাকিরা 403 পায়।"""
    tu = verify_init_data((request.get_json(silent=True) or {}).get("initData", ""))
    r = db_one(db_get(), "SELECT id,role,banned FROM users WHERE id=?", (int(tu["id"]),)) if tu else None
    is_adm = bool(tu) and (int(tu["id"]) in ADMIN_IDS or (r and r["role"] == "admin"))
    if not tu or not is_adm or (r and r["banned"]):
        return jsonify(error="This area is for admins only."), 403
    ensure_user(tu)  # ADMIN_IDS-এর কেউ প্রথমবার ঢুকলে রোল 'admin' হয়ে যায়
    session.clear()
    session["admin"] = True
    session["admin_uid"] = int(tu["id"])
    session["csrf"] = secrets.token_hex(16)
    session.permanent = False
    return jsonify(url=url_for("admin"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    err = ""
    if request.method == "POST":
        bad = [k for k in unsafe_settings() if k in ("ADMIN_PASSWORD", "SECRET_KEY", "WEBHOOK_SECRET")]
        if bad:
            return render_template("login.html", brand=BRAND,
                                   err="Change these in your .env file first: " + ", ".join(bad))
        if hmac.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            session["admin"] = True
            session["csrf"] = secrets.token_hex(16)
            return redirect(url_for("admin"))
        err = "Wrong password"
        time.sleep(1)
    return render_template("login.html", err=err, brand=BRAND)


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.template_filter("dt")
def _dt(ts):
    if not ts:
        return ""
    return (datetime.datetime.utcfromtimestamp(ts) + datetime.timedelta(hours=TZ_OFFSET_HOURS)).strftime("%d %b, %H:%M")



# কন্ট্রোল সেন্টার: প্রতিটা কাজের আলাদা বাটন (আইকন, নাম, ছোট বিবরণ, কোথায় যাবে, ব্যাজ-কী)
CONTROL = [
    ("Look & design", [
        ("🖼", "Banners", "Pictures behind the home cards", "/admin?tab=banners", None),
        ("🔰", "App logo", "Change the top-left logo", "/admin?tab=banners#slot-logo", None),
        ("✍️", "Brand & welcome", "Name, tagline, welcome message", "/admin?tab=settings&g=Brand", None),
    ]),
    ("Money", [
        ("💳", "Packages & prices", "Credit packs, Stars rates, fees", "/admin?tab=settings&g=Money", None),
        ("⭐", "Stars sales", "Approve users selling Stars", "/admin?tab=sales", "sales"),
        ("💸", "Withdrawals", "Pay out seller earnings", "/admin?tab=wd", "wd"),
        ("🎟", "Promo codes", "Create and stop codes", "/admin?tab=promos", None),
        ("🔁", "Coin → Star rewards", "Auto Stars for every Coins collected", "/admin?tab=coinstar", None),
    ]),
    ("Growth", [
        ("🔒", "Force join", "Channels users must join first", "/admin?tab=force", None),
        ("📣", "Channel tasks", "Join-for-credits channels", "/admin?tab=channels", "channels"),
        ("🔗", "Ad sites", "VP Link, Air Link… add sites, API keys, ON/OFF", "/admin?tab=adsites", None),
        ("🎁", "Rewards & ads", "Daily bonus, referral, ad reward", "/admin?tab=settings&g=Earning", None),
        ("📢", "Broadcast", "Send a message to everyone", "/admin?tab=cast", None),
        ("📡", "Notification channel", "Auto-post every new file to your channel", "/admin?tab=nchannel", None),
    ]),
    ("Files & hosting", [
        ("🗂", "File manager", "Search, edit, hide, approve every file", "/admin?tab=fm", None),
        ("🕓", "Pending files", "Approve or reject new uploads", "/admin?tab=fm&status=pending", "pendingfiles"),
        ("🚩", "File reports", "Reports from users", "/admin?tab=files", "reports"),
        ("🖥", "Hosting card", "Title, link and plans", "/admin?tab=settings&g=Hosting", None),
        ("📦", "Upload limits", "Maximum file size", "/admin?tab=settings&g=Files", None),
        ("🙋", "File requests", "What users ask for", "/admin?tab=reqs", None),
    ]),
    ("People & safety", [
        ("👥", "Users", "Search, balance, block", "/admin?tab=users", None),
        ("🧑‍💼", "Seller requests", "Approve new resellers", "/admin?tab=sellers", "sellers"),
        ("✅", "Join auto-approve", "Private channel requests", "/admin?tab=settings&g=Force join", None),
        ("💾", "Backup & restore", "Download or restore all data", "/admin?tab=backup", None),
    ]),
]

TABS = [("dash", "Control center"), ("settings", "Settings"), ("banners", "Banners"), ("users", "Users"), ("sellers", "Seller requests"), ("sales", "Stars sales"),
        ("wd", "Withdrawals"), ("fm", "File manager"), ("files", "Reports"), ("channels", "Channels"), ("force", "Force join"), ("nchannel", "Notification Channel"), ("promos", "Promo codes"),
        ("coinstar", "Coin → Star"), ("adsites", "Ad sites"), ("reqs", "File requests"), ("cast", "Broadcast"),
        ("backup", "Backup & restore")]


@app.get("/admin")
@admin_required
def admin():
    tab = request.args.get("tab", "dash")
    c = db_get()
    ctx = {"tab": tab, "tabs": TABS, "csrf": session.get("csrf", ""), "brand": BRAND,
           "cfg_coins": COIN_STAR_COINS, "cfg_stars": COIN_STAR_STARS}
    q = lambda s, a=(): db_rows(c, s, a)
    one = lambda s, a=(): c.execute(s, a).fetchone()[0]
    if tab == "dash":
        ctx["control"] = CONTROL
        ctx["badges"] = {
            "sellers": one("SELECT COUNT(*) FROM seller_requests WHERE status='pending'"),
            "sales": one("SELECT COUNT(*) FROM star_sales WHERE status='pending'"),
            "wd": one("SELECT COUNT(*) FROM withdrawals WHERE status='pending'"),
            "reports": one("SELECT COUNT(*) FROM reports WHERE status='open'"),
            "pendingfiles": one("SELECT COUNT(*) FROM files WHERE status='pending'"),
            "channels": one("SELECT COUNT(*) FROM channels WHERE status='pending'"),
        }
        ctx["hero"] = [
            ("📁", "Total Files", one("SELECT COUNT(*) FROM files"), "h1"),
            ("👥", "Total Users", one("SELECT COUNT(*) FROM users"), "h2"),
            ("🪙", "Total Coins", one("SELECT COALESCE(SUM(credits),0) FROM users"), "h3"),
            ("⭐", "Total Stars", one("SELECT COALESCE(SUM(stars),0) FROM payments WHERE status='paid'"), "h4"),
        ]
        ctx["stats"] = [
            ("Users", one("SELECT COUNT(*) FROM users")),
            ("New today", one("SELECT COUNT(*) FROM users WHERE created_at>?", (now() - 86400,))),
            ("Active files", one("SELECT COUNT(*) FROM files WHERE status='active'")),
            ("Pending files", one("SELECT COUNT(*) FROM files WHERE status='pending'")),
            ("Stars received", one("SELECT COALESCE(SUM(stars),0) FROM payments WHERE status='paid'")),
            ("Seller requests waiting", one("SELECT COUNT(*) FROM seller_requests WHERE status='pending'")),
            ("Stars sales waiting", one("SELECT COUNT(*) FROM star_sales WHERE status='pending'")),
            ("Withdrawals waiting", one("SELECT COUNT(*) FROM withdrawals WHERE status='pending'")),
            ("Open reports", one("SELECT COUNT(*) FROM reports WHERE status='open'")),
            ("Channels waiting", one("SELECT COUNT(*) FROM channels WHERE status='pending'")),
            ("Credits in circulation", one("SELECT COALESCE(SUM(credits),0) FROM users")),
            ("Stars owed to sellers", one("SELECT COALESCE(SUM(stars),0) FROM users")),
        ]
    elif tab == "users":
        s = request.args.get("q", "").strip()
        if s:
            ctx["users"] = q("SELECT * FROM users WHERE CAST(id AS TEXT)=? OR username LIKE ? OR name LIKE ? LIMIT 50",
                             (s, "%" + s.lstrip("@") + "%", "%" + s + "%"))
        else:
            ctx["users"] = q("SELECT * FROM users ORDER BY created_at DESC LIMIT 50")
        ctx["q"] = s
        ctx["now_ts"] = now()
    elif tab == "coinstar":
        ctx["rewards"] = {"given": one("SELECT COALESCE(SUM(amount),0) FROM transactions WHERE type='bonus' AND unit='stars'"),
                          "users": one("SELECT COUNT(DISTINCT user_id) FROM transactions WHERE type='bonus' AND unit='stars'")}
    elif tab == "sellers":
        ctx["rows"] = q("SELECT r.*,u.name,u.username FROM seller_requests r JOIN users u ON u.id=r.user_id ORDER BY r.status='pending' DESC, r.id DESC LIMIT 60")
    elif tab == "sales":
        ctx["rows"] = q("SELECT s.*,u.name,u.username FROM star_sales s JOIN users u ON u.id=s.user_id ORDER BY s.status='pending' DESC, s.id DESC LIMIT 60")
    elif tab == "wd":
        ctx["rows"] = q("SELECT w.*,u.name,u.username FROM withdrawals w JOIN users u ON u.id=w.user_id ORDER BY w.status='pending' DESC, w.id DESC LIMIT 60")
    elif tab == "fm":
        ctx.update(file_manager_ctx(c))
    elif tab == "files":
        ctx["rows"] = q("SELECT f.id,f.title,f.ftype,f.size,f.price_cr,f.price_stars,f.downloads,f.status,u.name FROM files f JOIN users u ON u.id=f.seller_id ORDER BY f.id DESC LIMIT 80")
        ctx["reports"] = q("SELECT r.*,f.title,u.name FROM reports r JOIN files f ON f.id=r.file_id JOIN users u ON u.id=r.user_id WHERE r.status='open' ORDER BY r.id DESC")
    elif tab == "channels":
        ctx["rows"] = q("SELECT * FROM channels ORDER BY status='pending' DESC, id DESC LIMIT 80")
        ctx["reward"] = CHANNEL_JOIN_REWARD
    elif tab == "promos":
        ctx["rows"] = q("SELECT * FROM promo ORDER BY rowid DESC LIMIT 80")
    elif tab == "adsites":
        rows = q("SELECT s.*,(SELECT COUNT(*) FROM ad_links l WHERE l.site_host=s.host AND l.status='completed') AS done,"
                 "(SELECT COUNT(*) FROM ad_links l WHERE l.site_host=s.host AND l.status='pending') AS pend "
                 "FROM ad_sites s ORDER BY s.id")
        for r in rows:
            k = r["api_key"] or ""
            r["key_mask"] = (k[:4] + "••••" + k[-3:]) if len(k) > 8 else "••••"
        ctx["rows"] = rows
        ctx["adstat"] = {"on": sum(1 for r in rows if r["enabled"]), "done": one("SELECT COUNT(*) FROM ad_links WHERE status='completed'"),
                         "pend": one("SELECT COUNT(*) FROM ad_links WHERE status='pending'"), "reward": AD_REWARD}
        ctx["recent"] = q("SELECT l.*,u.name FROM ad_links l LEFT JOIN users u ON u.id=l.user_id ORDER BY l.id DESC LIMIT 30")
    elif tab == "backup":
        ctx["backups"] = backup_list()
        ctx["upload_mb"] = round(backup_uploads_bytes() / 1048576, 1)
        ctx["cfg"] = {"hours": AUTO_BACKUP_HOURS, "keep": BACKUP_KEEP, "files": BACKUP_INCLUDE_FILES,
                      "tg": BACKUP_SEND_TELEGRAM, "max_mb": BACKUP_MAX_FILES_MB,
                      "admins": len(ADMIN_IDS), "base": BASE_URL}
    elif tab == "settings":
        saved = {r[0] for r in c.execute("SELECT key FROM settings WHERE key!='_v'").fetchall()}
        groups = {}
        for key, typ, label, grp in EDITABLE:
            groups.setdefault(grp, []).append({"key": key, "type": typ, "label": label, "value": setting_text(key),
                                               "edited": key in saved})
        ctx["groups"] = groups
        g = request.args.get("g", "")
        ctx["group"] = g if g in groups else ""
        ctx["has_photo"] = bool(welcome_photo())
        ctx["admin_ids"] = ADMIN_IDS
    elif tab == "force":
        ctx["rows"] = q("SELECT f.*,(SELECT COUNT(*) FROM force_requests r WHERE r.force_id=f.id) AS reqs FROM force_channels f ORDER BY id DESC")
    elif tab == "nchannel":
        ctx["nc"] = {"bot": BOT_USERNAME,
                     "channels": q("SELECT n.*,(SELECT COUNT(*) FROM channel_sends s WHERE s.channel_id=n.id AND s.message_id>0) AS posts "
                                   "FROM notify_channels n ORDER BY n.id"),
                     "recent": q("SELECT s.file_id, MAX(s.created_at) AS created_at, COUNT(*) AS n, f.title FROM channel_sends s "
                                 "LEFT JOIN files f ON f.id=s.file_id WHERE s.message_id>0 GROUP BY s.file_id "
                                 "ORDER BY created_at DESC LIMIT 10"),
                     "sales": q("SELECT n.*,(SELECT COUNT(*) FROM sales_sends s WHERE s.channel_id=n.id AND s.message_id>0) AS posts "
                                "FROM sales_channels n ORDER BY n.id")}
    elif tab == "banners":
        vers = banner_versions()
        ctx["slots"] = [{"slot": s, "label": l, "v": vers.get(s)} for s, l in BANNER_SLOTS]
    elif tab == "reqs":
        ctx["rows"] = q("SELECT r.*,u.name FROM file_requests r JOIN users u ON u.id=r.user_id ORDER BY r.status='open' DESC, r.votes DESC LIMIT 80")
    return render_template("admin.html", **ctx)


# ---------------------------------------------------------------- অ্যাডমিন: ফাইল ম্যানেজার
FILE_STATUSES = ("active", "pending", "hidden", "rejected", "removed")
FM_SORTS = {"new": "f.id DESC", "old": "f.id ASC", "dl": "f.downloads DESC, f.id DESC", "buyers": "buyers DESC, f.id DESC",
            "price": "f.price_cr DESC, f.id DESC", "size": "f.size DESC, f.id DESC", "title": "f.title COLLATE NOCASE ASC"}
FM_PER_PAGE = 25


def file_manager_ctx(c):
    from urllib.parse import urlencode
    a = request.args
    s, st, ty, sort = a.get("q", "").strip(), a.get("status", ""), a.get("type", ""), a.get("sort", "new")
    seller = a.get("seller", "").strip()
    page = num(a.get("page"), 1, 10 ** 6, 1)
    out = {"statuses": FILE_STATUSES, "cats": CATS, "sorts": list(FM_SORTS), "f_q": s, "f_status": st, "f_type": ty,
           "f_sort": sort if sort in FM_SORTS else "new", "f_seller": seller}
    where, args = [], {}
    if s:
        where.append("(CAST(f.id AS TEXT)=:s OR f.title LIKE :l OR f.filename LIKE :l OR u.name LIKE :l OR u.username LIKE :l OR CAST(u.id AS TEXT)=:s)")
        args.update(s=s.lstrip("#"), l="%" + s.lstrip("@") + "%")
    if st in FILE_STATUSES:
        where.append("f.status=:st"); args["st"] = st
    if ty in CATS:
        where.append("f.ftype=:ty"); args["ty"] = ty
    if seller.isdigit():
        where.append("f.seller_id=:sel"); args["sel"] = int(seller)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    out["counts"] = {r["status"]: r["n"] for r in db_rows(c, "SELECT status,COUNT(*) n FROM files GROUP BY status")}
    total = c.execute("SELECT COUNT(*) FROM files f JOIN users u ON u.id=f.seller_id" + w, args).fetchone()[0]
    out["total"], out["page"], out["pages"] = total, page, max(1, -(-total // FM_PER_PAGE))
    args.update(lim=FM_PER_PAGE, off=(page - 1) * FM_PER_PAGE)
    out["files"] = db_rows(c, """SELECT f.id,f.title,f.ftype,f.filename,f.size,f.price_cr,f.price_stars,f.downloads,f.status,f.created_at,
        u.id AS uid,u.name,u.username,
        (SELECT COUNT(*) FROM purchases p WHERE p.file_id=f.id) AS buyers,
        (SELECT COUNT(*) FROM reports r WHERE r.file_id=f.id AND r.status='open') AS reps
        FROM files f JOIN users u ON u.id=f.seller_id""" + w + f" ORDER BY {FM_SORTS[out['f_sort']]} LIMIT :lim OFFSET :off", args)
    out["qs"] = urlencode({k: v for k, v in (("q", s), ("status", st), ("type", ty), ("sort", out["f_sort"] if out["f_sort"] != "new" else ""), ("seller", seller)) if v})
    out["back"] = "/admin?tab=fm&" + out["qs"] + (f"&page={page}" if page > 1 else "")
    vid = num(a.get("view"), 0, 10 ** 9)
    if vid:
        out["back"] += f"&view={vid}"
        f = db_one(c, "SELECT f.*,u.name,u.username,u.role AS urole FROM files f JOIN users u ON u.id=f.seller_id WHERE f.id=?", (vid,))
        if f:
            f["on_disk"] = bool(backup_resolve_path(f["path"]))
            f["rating"] = round(f["rating_sum"] / f["rating_cnt"], 1) if f["rating_cnt"] else None
            f["saved_n"] = c.execute("SELECT COUNT(*) FROM saved WHERE file_id=?", (vid,)).fetchone()[0]
            f["buyers"] = db_rows(c, "SELECT u.id,u.name,u.username,p.created_at FROM purchases p JOIN users u ON u.id=p.user_id WHERE p.file_id=? ORDER BY p.created_at DESC LIMIT 100", (vid,))
            f["reports"] = db_rows(c, "SELECT r.*,u.name FROM reports r JOIN users u ON u.id=r.user_id WHERE r.file_id=? ORDER BY r.id DESC LIMIT 30", (vid,))
            out["fv"] = f
    return out


def set_file_status(c, fid, new, note=""):
    """স্ট্যাটাস বদলায়। Pending→Active হলে সবাইকে নতুন-ফাইল নোটিফিকেশন যায়; Reject/Approve হলে সেলার জানতে পারেন।"""
    from html import escape
    f = db_one(c, "SELECT id,title,seller_id,status FROM files WHERE id=?", (fid,))
    if not f or new not in FILE_STATUSES or f["status"] == new:
        return False
    c.execute("UPDATE files SET status=? WHERE id=?", (new, fid))
    t = escape(f["title"])
    if new == "rejected":
        _push(f["seller_id"], f"❌ আপনার ফাইল “{t}” রিজেক্ট হয়েছে।" + (f"\nকারণ: {escape(note)}" if note else ""))
    elif new == "active" and f["status"] in ("pending", "rejected"):
        _push(f["seller_id"], f"✅ আপনার ফাইল “{t}” অ্যাপ্রুভ হয়েছে, এখন লাইভ।")
        if f["status"] == "pending":
            new_file_hooks(fid)
    return True


def delete_file_forever(c, fid):
    f = db_one(c, "SELECT path FROM files WHERE id=?", (fid,))
    if not f:
        return False
    with db_tx(c):
        for tbl in ("purchases", "saved", "ratings", "reports"):
            c.execute(f"DELETE FROM {tbl} WHERE file_id=?", (fid,))
        c.execute("DELETE FROM notifications WHERE file_id=?", (fid,))
        c.execute("DELETE FROM channel_sends WHERE file_id=?", (fid,))
        c.execute("DELETE FROM channel_posts WHERE file_id=?", (fid,))
        c.execute("DELETE FROM sales_sends WHERE file_id=?", (fid,))
        c.execute("DELETE FROM files WHERE id=?", (fid,))
    p = backup_resolve_path(f["path"])
    if p and os.path.abspath(p).startswith(os.path.abspath(UPLOAD_DIR)):
        try:
            os.remove(p)
        except OSError:
            pass
    return True


@app.get("/admin/file/<int:fid>/download")
@admin_required
def admin_file_download(fid):
    f = db_one(db_get(), "SELECT filename,path FROM files WHERE id=?", (fid,))
    p = backup_resolve_path(f["path"]) if f else None
    if not p:
        abort(404)
    return send_file(p, as_attachment=True, download_name=f["filename"])


@app.get("/admin/backup")
@admin_required
def admin_backup():
    return redirect(url_for("admin", tab="backup"))


@app.get("/admin/backup/download/<name>")
@admin_required
def admin_backup_download(name):
    n = backup_safe_name(name)
    p = os.path.join(backup_dir(), n) if n else None
    if not p or not os.path.exists(p):
        abort(404)
    return send_file(p, as_attachment=True, download_name=n, mimetype="application/json")


@app.post("/admin/restore")
@admin_required
def admin_restore():
    """নিজের কম্পিউটার থেকে .json ব্যাকআপ আপলোড করে রিস্টোর।"""
    if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)
    up = request.files.get("file")
    if request.form.get("confirm", "").strip() != "RESTORE":
        flash('Type RESTORE in the box to confirm. Nothing was changed.', "err")
    elif not up or not up.filename:
        flash("Choose a backup (.json) file first.", "err")
    else:
        try:
            _flash_restore(backup_restore_data(json.load(up.stream)))
        except Exception as e:
            flash(f"Restore failed, nothing was changed: {e}", "err")
    return redirect(url_for("admin", tab="backup"))


def _flash_restore(r):
    total = sum(r["counts"].values())
    msg = f"Restored {total} records from {len(r['counts'])} tables. Files restored: {r['files_restored']}."
    if r["files_missing"]:
        msg += f" {r['files_missing']} file(s) are missing (the backup didn't include files)."
    flash(msg + f" A safety copy of your previous data was saved as {r['snapshot']}.", "ok" if not r["files_missing"] else "err")


def _refund_or_flash(user_id, charge_id):
    ok, err = tg_refund(user_id, charge_id)
    if not ok:
        flash("Refund failed: " + (err or "unknown error") + " — nothing was changed.", "err")
    return ok


def _push(uid, text):
    c = db_get()
    db_notify(c, uid, text)
    tg_send_message(uid, text)


def admin_action(act, f):
    c = db_get()
    rid = num(f.get("id"))
    if act == "user_adjust":
        uid, cr, st = num(f.get("uid"), hi=10**15), int(f.get("credits") or 0), int(f.get("stars") or 0)
        with db_tx(c):
            ok = True
            if cr:
                ok = db_adjust(c, uid, cr, "admin", "Admin credit added" if cr > 0 else "Admin credit removed") and ok
            if st:
                ok = db_adjust(c, uid, st, "admin", "Admin Stars adjustment", unit="stars") and ok
            if not ok:
                raise ValueError("balance would go below zero")
        flash("Balance updated.", "ok")
    elif act == "user_role":
        if f.get("role") in ("member", "reseller", "admin"):
            c.execute("UPDATE users SET role=? WHERE id=?", (f["role"], num(f.get("uid"), hi=10**15)))
            flash("Role updated.", "ok")
    elif act in ("vip_give", "vip_remove"):
        uid = num(f.get("uid"), hi=10**15)
        row = db_one(c, "SELECT vip_until FROM users WHERE id=?", (uid,))
        if not row:
            raise ValueError("User not found.")
        if act == "vip_remove":
            c.execute("UPDATE users SET vip_until=0 WHERE id=?", (uid,))
            _push(uid, "আপনার Premium VIP বন্ধ করা হয়েছে।")
            flash("VIP removed.", "ok")
        else:
            raw = (f.get("days") or "").strip()
            if not raw.isdigit() or not 1 <= int(raw) <= 3650:
                raise ValueError("VIP days must be between 1 and 3650.")
            days = int(raw)
            # আগের VIP বাকি থাকলে তার সাথে দিন যোগ হয়
            c.execute("UPDATE users SET vip_until=MAX(COALESCE(vip_until,0),?)+? WHERE id=?", (now(), days * 86400, uid))
            _push(uid, f"👑 অভিনন্দন! অ্যাডমিন আপনাকে {days} দিনের Premium VIP দিয়েছেন।")
            flash(f"VIP given for {days} days ✅", "ok")
    elif act == "user_ban":
        c.execute("UPDATE users SET banned=? WHERE id=?", (1 if f.get("flag") == "1" else 0, num(f.get("uid"), hi=10**15)))
        flash("Done.", "ok")
    elif act in ("seller_ok", "seller_no"):
        r = db_one(c, "SELECT * FROM seller_requests WHERE id=? AND status='pending'", (rid,))
        if r:
            if act == "seller_ok":
                c.execute("UPDATE seller_requests SET status='approved' WHERE id=?", (rid,))
                c.execute("UPDATE users SET role='reseller' WHERE id=? AND role='member'", (r["user_id"],))
                _push(r["user_id"], "🎉 আপনার Seller request অনুমোদিত হয়েছে! এখন ফাইল পাবলিশ করতে পারবেন।")
            elif _refund_or_flash(r["user_id"], r["charge_id"]):
                c.execute("UPDATE seller_requests SET status='rejected' WHERE id=?", (rid,))
                _push(r["user_id"], "❌ আপনার Seller request অনুমোদিত হয়নি। Stars ফেরত দেওয়া হয়েছে।")
            flash("Done.", "ok")
    elif act in ("sale_paid", "sale_no"):
        r = db_one(c, "SELECT * FROM star_sales WHERE id=? AND status='pending'", (rid,))
        if r:
            if act == "sale_paid":
                c.execute("UPDATE star_sales SET status='paid' WHERE id=?", (rid,))
                _push(r["user_id"], f"✅ আপনার {r['stars']}⭐ বিক্রির টাকা পাঠানো হয়েছে ({r['method']}).")
            elif _refund_or_flash(r["user_id"], r["charge_id"]):
                c.execute("UPDATE star_sales SET status='rejected' WHERE id=?", (rid,))
                _push(r["user_id"], f"❌ আপনার {r['stars']}⭐ বিক্রির অনুরোধ রিজেক্ট হয়েছে। Stars ফেরত দেওয়া হয়েছে।")
            flash("Done.", "ok")
    elif act in ("wd_paid", "wd_no"):
        r = db_one(c, "SELECT * FROM withdrawals WHERE id=? AND status='pending'", (rid,))
        if r:
            if act == "wd_paid":
                c.execute("UPDATE withdrawals SET status='paid' WHERE id=?", (rid,))
                _push(r["user_id"], f"✅ Withdraw সম্পন্ন: {r['bdt']}৳ পাঠানো হয়েছে ({r['method']}).")
            else:
                with db_tx(c):
                    c.execute("UPDATE withdrawals SET status='rejected' WHERE id=?", (rid,))
                    db_adjust(c, r["user_id"], r["stars"], "withdraw_refund", "Withdrawal rejected", unit="stars")
                _push(r["user_id"], f"❌ Withdraw রিজেক্ট হয়েছে। {r['stars']}⭐ আপনার ব্যালেন্সে ফেরত গেছে।")
            flash("Done.", "ok")
    elif act in ("file_remove", "file_restore"):
        c.execute("UPDATE files SET status=? WHERE id=?", ("removed" if act == "file_remove" else "active", rid))
        flash("Done.", "ok")
    elif act == "report_done":
        c.execute("UPDATE reports SET status='closed' WHERE id=?", (rid,))
    elif act == "force_add":
        ref = f.get("chat_ref", "").strip()
        kind = "private" if f.get("kind") == "private" else "public"
        link = f.get("link", "").strip()
        if not ref:
            flash("Enter the channel username or chat ID.", "err")
        else:
            if kind == "private" and not link:  # বট অ্যাডমিন হলে রিকোয়েস্ট-লিংক নিজেই বানাই
                r = tg_call("createChatInviteLink", chat_id=ref, creates_join_request=True, name="Force join")
                if r.get("ok"):
                    link = r["result"]["invite_link"]
                else:
                    flash("Could not create an invite link: " + r.get("description", "unknown error") +
                          ". Make the bot an admin (with invite permission), or paste a link made with 'Request admin approval'.", "err")
            if kind == "public" or link:
                title = f.get("title", "").strip() or ref
                c.execute("INSERT INTO force_channels(chat_ref,title,kind,link,status,created_at) VALUES(?,?,?,?,?,?)",
                          (ref, title, kind, link or None, "active", now()))
                _force_ok.clear()
                flash("Force-join channel added.", "ok")
    elif act == "nc_add":
        ref = nc_norm_ref(f.get("channel", ""))  # ভুল ফরম্যাট হলে ValueError → প্যানেলে লাল এরর
        cur = c.execute("INSERT OR IGNORE INTO notify_channels(chat_ref,created_at) VALUES(?,?)", (ref, now()))
        if not cur.rowcount:
            raise ValueError(ref + " is already in the list.")
        ok, info = nc_check(ref)
        nc_record(c, cur.lastrowid, ok, info if ok else "", "" if ok else info)
        flash(f"Channel added ✅ — {info}" if ok else f"Channel added, but: {info}", "ok" if ok else "err")
    elif act in ("nc_on", "nc_off"):
        c.execute("UPDATE notify_channels SET enabled=? WHERE id=?", (int(act == "nc_on"), rid))
        flash("Channel is now " + ("ON." if act == "nc_on" else "OFF."), "ok")
    elif act == "nc_del":
        c.execute("DELETE FROM notify_channels WHERE id=?", (rid,))
        c.execute("DELETE FROM channel_sends WHERE channel_id=?", (rid,))
        flash("Channel removed.", "ok")
    elif act == "nc_test":
        ch = db_one(c, "SELECT * FROM notify_channels WHERE id=?", (rid,))
        if not ch:
            raise ValueError("Channel not found.")
        ok, _, title, err = nc_send(ch["chat_ref"], f"✅ <b>TEST NOTIFICATION</b>\n<i>{html_escape(BRAND)} - Premium Collection</i>\n\n"
                                                    "Channel connected successfully. New files will be posted here automatically.")
        nc_record(c, rid, ok, title, err)
        flash("Test notification sent ✅ — check your channel." if ok else f"{ch['chat_ref']}: {err}", "ok" if ok else "err")
    elif act == "sc_add":
        ref = nc_norm_ref(f.get("channel", ""))
        cur = c.execute("INSERT OR IGNORE INTO sales_channels(chat_ref,created_at) VALUES(?,?)", (ref, now()))
        if not cur.rowcount:
            raise ValueError(ref + " is already in the sales list.")
        ok, info = nc_check(ref)
        nc_record(c, cur.lastrowid, ok, info if ok else "", "" if ok else info, "sales_channels")
        flash(f"Sales channel added ✅ — {info}" if ok else f"Sales channel added, but: {info}", "ok" if ok else "err")
    elif act in ("sc_on", "sc_off"):
        c.execute("UPDATE sales_channels SET enabled=? WHERE id=?", (int(act == "sc_on"), rid))
        flash("Sales channel is now " + ("ON." if act == "sc_on" else "OFF."), "ok")
    elif act == "sc_del":
        c.execute("DELETE FROM sales_channels WHERE id=?", (rid,))
        c.execute("DELETE FROM sales_sends WHERE channel_id=?", (rid,))
        flash("Sales channel removed.", "ok")
    elif act == "sc_test":
        ch = db_one(c, "SELECT * FROM sales_channels WHERE id=?", (rid,))
        if not ch:
            raise ValueError("Channel not found.")
        ok, _, title, err = nc_send(ch["chat_ref"], f"✅ <b>TEST — SALES LOG</b>\n<i>{html_escape(BRAND)}</i>\n\n"
                                                    "Channel connected successfully. New purchases will be posted here.")
        nc_record(c, rid, ok, title, err, "sales_channels")
        flash("Test message sent ✅ — check your channel." if ok else f"{ch['chat_ref']}: {err}", "ok" if ok else "err")
    elif act in ("force_on", "force_off"):
        c.execute("UPDATE force_channels SET status=? WHERE id=?", ("active" if act == "force_on" else "off", rid))
        _force_ok.clear()
    elif act == "force_del":
        c.execute("DELETE FROM force_channels WHERE id=?", (rid,))
        c.execute("DELETE FROM force_requests WHERE force_id=?", (rid,))
        _force_ok.clear()
        flash("Removed.", "ok")
    elif act == "chan_add":
        ref = f.get("chat_ref", "").strip()
        title = f.get("title", "").strip() or ref
        if ref:
            link = f.get("link", "").strip() or None
            c.execute("INSERT INTO channels(chat_ref,title,kind,link,reward,spots,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (ref, title, "private" if link else "public", link, num(f.get("reward"), 1, 1000, CHANNEL_JOIN_REWARD),
                       num(f.get("spots"), 1, 10 ** 6, 100), "active", now()))
            flash("Channel added. Make sure the bot is an admin there.", "ok")
    elif act == "chan_set":
        c.execute("UPDATE channels SET status=? WHERE id=?", (f.get("status") if f.get("status") in ("active", "off") else "off", rid))
    elif act in ("chan_ok", "chan_no"):
        ch = db_one(c, "SELECT * FROM channels WHERE id=? AND status='pending'", (rid,))
        if ch and act == "chan_ok":
            c.execute("UPDATE channels SET status='active' WHERE id=?", (rid,))
            _push(ch["owner_id"], f"✅ আপনার চ্যানেল {ch['title']} অনুমোদিত হয়েছে। এখন মেম্বার আসা শুরু হবে।")
        elif ch:
            with db_tx(c):
                c.execute("UPDATE channels SET status='rejected' WHERE id=?", (rid,))
                c.execute("UPDATE users SET slots=slots+? WHERE id=?", (ch["spots"], ch["owner_id"]))
            _push(ch["owner_id"], f"❌ আপনার চ্যানেল {ch['title']} অনুমোদিত হয়নি। Slots ফেরত দেওয়া হয়েছে।")
        flash("Done.", "ok")
    elif act == "promo_add":
        code = re.sub(r"[^A-Z0-9_-]", "", f.get("code", "").upper())[:30]
        if code and num(f.get("credits")) > 0:
            c.execute("INSERT OR REPLACE INTO promo(code,credits,max_uses,used,active) VALUES(?,?,?,"
                      "COALESCE((SELECT used FROM promo WHERE code=?),0),1)",
                      (code, num(f.get("credits")), num(f.get("max_uses")), code))
            flash("Promo saved.", "ok")
    elif act in ("adsite_add", "adsite_edit"):
        name = re.sub(r"\s+", " ", f.get("name", "")).strip()[:40]
        origin, host = ad_norm_site(f.get("domain", ""))
        key = f.get("api_key", "").strip()
        if act == "adsite_add":
            if not key:
                raise ValueError("Enter the API key.")
            if c.execute("SELECT 1 FROM ad_sites WHERE host=?", (host,)).fetchone():
                raise ValueError("This site is already added.")
            c.execute("INSERT INTO ad_sites(name,domain,host,api_key,enabled,created_at) VALUES(?,?,?,?,1,?)",
                      (name or host, origin, host, key, now()))
            flash("Ad site added and turned ON.", "ok")
        else:
            old = db_one(c, "SELECT * FROM ad_sites WHERE id=?", (rid,))
            if not old:
                raise ValueError("Site not found.")
            if host != old["host"] and c.execute("SELECT 1 FROM ad_sites WHERE host=? AND id!=?", (host, rid)).fetchone():
                raise ValueError("Another site already uses this domain.")
            c.execute("UPDATE ad_sites SET name=?,domain=?,host=?,api_key=? WHERE id=?",
                      (name or host, origin, host, key or old["api_key"], rid))
            flash("Ad site updated.", "ok")
    elif act in ("adsite_on", "adsite_off"):
        c.execute("UPDATE ad_sites SET enabled=? WHERE id=?", (1 if act == "adsite_on" else 0, rid))
    elif act == "adsite_del":
        c.execute("DELETE FROM ad_sites WHERE id=?", (rid,))
        flash("Site removed. (Users who already completed it will not see it again if you re-add it.)", "ok")
    elif act == "promo_toggle":
        c.execute("UPDATE promo SET active=1-active WHERE code=?", (f.get("code", ""),))
    elif act == "coinstar_save":
        coins, stars = num(f.get("coins"), 0, 10 ** 7), num(f.get("stars"), 0, 10 ** 6)
        if coins <= 0 or stars <= 0:
            raise ValueError("Coins and Stars must both be greater than 0")
        save_settings({"COIN_STAR_COINS": str(coins), "COIN_STAR_STARS": str(stars)})
        flash(f"Saved: every {coins} coins collected = {stars} ⭐ automatically.", "ok")
    elif act == "backup_now":
        try:
            b = backup_make("manual", include_files=f.get("files") == "1")
            flash(f"Backup saved: {b['name']} ({round(b['size'] / 1024)} KB)", "ok")
        except Exception as e:
            flash(f"Backup failed: {e}", "err")
    elif act == "backup_delete":
        flash("Backup deleted." if backup_delete(f.get("name", "")) else "Backup not found.", "ok")
    elif act == "backup_send":
        n = backup_safe_name(f.get("name", ""))
        if not ADMIN_IDS:
            flash("Set ADMIN_IDS in .env first, then the backup can be sent to your Telegram.", "err")
        elif n and os.path.exists(os.path.join(backup_dir(), n)):
            flash(f"Sent to {backup_send_to_telegram(n)} admin(s) on Telegram. (Open the bot once if you did not receive it.)", "ok")
    elif act == "backup_restore":
        n = backup_safe_name(f.get("name", ""))
        if f.get("confirm", "").strip() != "RESTORE":
            flash("Type RESTORE in the box to confirm. Nothing was changed.", "err")
        elif n and os.path.exists(os.path.join(backup_dir(), n)):
            try:
                _flash_restore(backup_restore_file(os.path.join(backup_dir(), n)))
            except Exception as e:
                flash(f"Restore failed, nothing was changed: {e}", "err")
    elif act == "settings_save":
        new, errs = {}, []
        for key in EDIT_TYPE:
            if "s_" + key not in f:
                continue
            try:
                val = parse_setting(key, f.get("s_" + key, ""))
            except Exception as e:
                errs.append(f"{key}: {e}")
                continue
            if val != globals()[key]:  # শুধু যেগুলো সত্যিই বদলেছে সেগুলো সেভ হয়
                typ = EDIT_TYPE[key]
                new[key] = ("1" if val else "0") if typ == "bool" else (json.dumps(val, ensure_ascii=False) if typ == "json" else str(val))
        if errs:
            flash("Nothing was saved. Fix this first → " + " · ".join(errs), "err")
        elif not new:
            flash("No changes to save.", "ok")
        else:
            save_settings(new)
            flash(f"Saved {len(new)} setting(s). Live right now — no restart needed.", "ok")
    elif act == "settings_reset":
        with db_tx(c):
            c.execute("DELETE FROM settings WHERE key!='_v'")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('_v',?)", (str(time.time_ns()),))
        load_settings(force=True)
        flash("All settings are back to the .env / default values.", "ok")
    elif act == "bot_commands":
        tg_setup_commands()
        flash("Bot commands refreshed.", "ok")
    elif act == "fm_status":
        if set_file_status(c, rid, f.get("status", ""), f.get("note", "").strip()[:200]):
            flash(f"File #{rid} → {f.get('status')}.", "ok")
    elif act == "fm_bulk":
        ids = [int(x) for x in f.getlist("ids") if x.isdigit()][:200]
        op = f.get("op", "")
        if not ids or not op:
            raise ValueError("Select files and an action first.")
        n = 0
        for fid in ids:
            if op == "delete_forever":
                n += bool(delete_file_forever(c, fid))
            elif op in FILE_STATUSES:
                n += bool(set_file_status(c, fid, op, f.get("note", "").strip()[:200]))
            elif op in ("hide", "unhide"):
                row = db_one(c, "SELECT status FROM files WHERE id=?", (fid,))
                if row and ((op == "hide" and row["status"] == "active") or (op == "unhide" and row["status"] == "hidden")):
                    n += bool(set_file_status(c, fid, "hidden" if op == "hide" else "active"))
        flash(f"{n} file(s) updated.", "ok")
    elif act == "fm_delete":
        flash("File deleted permanently." if delete_file_forever(c, rid) else "File not found.", "ok")
    elif act == "fm_edit":
        row = db_one(c, "SELECT * FROM files WHERE id=?", (rid,))
        title = f.get("title", "").strip()[:120]
        if not row or len(title) < 3:
            raise ValueError("Title must be at least 3 characters.")
        ftype = f.get("ftype") if f.get("ftype") in CATS else row["ftype"]
        demo, video = f.get("demo", "").strip()[:200], f.get("video", "").strip()[:200]
        if demo and not (re.fullmatch(r"@[A-Za-z0-9_]{3,40}", demo) or re.match(r"https?://[^\s]+$", demo, re.I)):
            raise ValueError("Live demo must be https://… or @bot")
        if demo.startswith("@"):
            demo = "https://t.me/" + demo[1:]
        if video and not re.match(r"https?://[^\s]+$", video, re.I):
            raise ValueError("Tutorial video must start with https://")
        path, filename, size = row["path"], row["filename"], row["size"]
        up = request.files.get("file")
        if up and up.filename:  # ফাইল বদলানো
            ext = up.filename.rsplit(".", 1)[-1].lower() if "." in up.filename else ""
            if ext not in ALLOWED_EXT:
                raise ValueError("File type not allowed: ." + ext)
            filename = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)[-80:]
            newp = os.path.join(UPLOAD_DIR, uuid.uuid4().hex + "_" + filename)
            up.save(newp)
            size = os.path.getsize(newp)
            if size > MAX_FILE_MB * 1024 * 1024:
                os.remove(newp)
                raise ValueError(f"File is too large (max {MAX_FILE_MB} MB).")
            old_p = backup_resolve_path(path)
            path = newp
            if old_p and os.path.abspath(old_p).startswith(os.path.abspath(UPLOAD_DIR)):
                try:
                    os.remove(old_p)
                except OSError:
                    pass
        c.execute("UPDATE files SET title=?,ftype=?,price_cr=?,price_stars=?,descr=?,demo=?,video=?,path=?,filename=?,size=? WHERE id=?",
                  (title, ftype, num(f.get("price_cr"), 0, MAX_CR_PRICE), num(f.get("price_stars"), 0, MAX_STAR_PRICE),
                   f.get("descr", "").strip()[:600], demo, video, path, filename, size, rid))
        if f.get("status") in FILE_STATUSES:
            set_file_status(c, rid, f["status"], f.get("note", "").strip()[:200])
        flash("File saved.", "ok")
    elif act == "file_edit":
        title = f.get("title", "").strip()[:120]
        if title:
            c.execute("UPDATE files SET title=?,price_cr=?,price_stars=? WHERE id=?",
                      (title, num(f.get("price_cr"), 0, MAX_CR_PRICE), num(f.get("price_stars"), 0, MAX_STAR_PRICE), rid))
            flash("File updated.", "ok")
    elif act == "chan_edit":
        title = f.get("title", "").strip()[:80]
        if title:
            c.execute("UPDATE channels SET title=?,reward=?,spots=? WHERE id=?",
                      (title, num(f.get("reward"), 1, 1000, 1), num(f.get("spots"), 0, 10 ** 6), rid))
            flash("Channel updated.", "ok")
    elif act == "user_msg":
        text, uid = f.get("text", "").strip(), num(f.get("uid"), hi=10**15)
        if text and db_one(c, "SELECT 1 AS x FROM users WHERE id=?", (uid,)):
            _push(uid, text)
            flash("Message sent.", "ok")
    elif act == "req_done":
        c.execute("UPDATE file_requests SET status='done' WHERE id=?", (rid,))
    elif act == "cast":
        text = f.get("text", "").strip()
        if text:
            threading.Thread(target=_broadcast, args=(text,), daemon=True).start()
            flash("Broadcast started in the background.", "ok")


def _broadcast(text):
    c = db_connect()
    for r in c.execute("SELECT id FROM users WHERE banned=0").fetchall():
        tg_send_message(r["id"], text, tg_open_kb("Open " + BRAND))
        time.sleep(0.05)
    c.close()


@app.post("/admin/welcome")
@admin_required
def admin_welcome():
    """স্বাগত-বার্তার ছবি বদলান/সরান (সেটিংস → Brand)।"""
    if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)
    path = os.path.join(DATA_DIR, "welcome.jpg")
    up = request.files.get("photo")
    if request.form.get("remove") == "1":
        for p in (path, os.path.join(BASE_DIR, "static", "welcome.jpg")):
            if os.path.exists(p):
                os.remove(p)
        flash("Welcome picture removed.", "ok")
    elif up and up.filename:
        data = up.read(5 * 1048576 + 1)
        if len(data) > 5 * 1048576:
            flash("Picture is too big (max 5 MB).", "err")
        elif not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
            flash("Please upload a JPG or PNG picture.", "err")
        else:
            with open(path, "wb") as fh:
                fh.write(data)
            flash("Welcome picture saved.", "ok")
    return redirect(url_for("admin", tab="settings"))


@app.post("/admin/banner")
@admin_required
def admin_banner():
    if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)
    slot = request.form.get("slot", "")
    if slot not in dict(BANNER_SLOTS):
        abort(400)
    up = request.files.get("photo")
    if request.form.get("remove") == "1":
        for ext in BANNER_EXT:
            p = os.path.join(banner_dir(), f"{slot}.{ext}")
            if os.path.exists(p):
                os.remove(p)
        flash("Banner removed.", "ok")
    elif up and up.filename:
        data = up.read(4 * 1048576 + 1)
        ext = sniff_image(data)
        if len(data) > 4 * 1048576:
            flash("Banner is too big (max 4 MB).", "err")
        elif not ext:
            flash("Please upload a JPG, PNG, WEBP or GIF picture.", "err")
        else:
            for e in BANNER_EXT:  # পুরনো ব্যানার মুছে নতুনটা বসান
                p = os.path.join(banner_dir(), f"{slot}.{e}")
                if os.path.exists(p):
                    os.remove(p)
            with open(os.path.join(banner_dir(), f"{slot}.{ext}"), "wb") as fh:
                fh.write(data)
            flash("Banner saved. It shows in the app right away.", "ok")
    else:
        flash("Choose a picture first.", "err")
    return redirect(url_for("admin", tab="banners"))


@app.post("/admin/do")
@admin_required
def admin_do():
    if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)
    try:
        admin_action(request.form.get("action", ""), request.form)
    except Exception as e:  # যেন প্যানেল না ভাঙে
        flash(f"Error: {e}", "err")
    back = request.form.get("back", "")
    if request.form.get("tab") == "fm" and back.startswith("/admin?tab=fm") and "//" not in back and "\\" not in back:
        return redirect(back)
    return redirect(url_for("admin", tab=request.form.get("tab", "dash"), q=request.form.get("q", ""), g=request.form.get("g") or None))


# ==========================================================================
# --- STARTUP PART ---
# আগের wsgi.py, passenger_wsgi.py, Procfile, railway.json, cron_reminder.py, setup_webhook.py
# ==========================================================================

# cPanel "Setup Python App" / Passenger / অন্য WSGI হোস্ট এই নামটাই খোঁজে
# (আগের passenger_wsgi.py ও wsgi.py-এর কাজ)।
# cPanel-এ: Application startup file = main.py, Application entry point = application
# PythonAnywhere-এর WSGI ফাইলে: from main import app as application
application = app

# Railway/Heroku-ধরনের হোস্টের স্টার্ট কমান্ড (আগের Procfile ও railway.json-এর startCommand) — একই সেটিংস।
# Railway-তে `python main.py` চললেই এটা gunicorn চালু করে।
GUNICORN_ARGS = ["--workers", "1", "--threads", "8", "--timeout", "120"]


def run_server():
    """PORT সেট থাকলে (হোস্টিং) gunicorn, নইলে (নিজের পিসি) আগের মতোই 127.0.0.1:8000।"""
    port = os.environ.get("PORT")
    if not port:
        app.run(host="127.0.0.1", port=8000, debug=False)
        return
    try:
        import gunicorn  # noqa: F401
    except ImportError:  # যেমন Windows — gunicorn চলে না
        app.run(host="0.0.0.0", port=int(port), debug=False)
        return
    here = os.path.dirname(os.path.abspath(__file__))
    cmd = [sys.executable, "-m", "gunicorn", "main:app", "--chdir", here, "--bind", "0.0.0.0:" + port] + GUNICORN_ARGS
    os.execv(sys.executable, cmd)


def cli(argv):
    cmd = argv[1] if len(argv) > 1 else "serve"
    if cmd == "serve":
        run_server()
    elif cmd == "setup":  # আগের setup_webhook.py
        print(json.dumps(tg_setup(), indent=2, ensure_ascii=False))
    elif cmd == "reminder":  # আগের cron_reminder.py
        print("sent", run_reminders(limit_seconds=240))
    else:
        print("ব্যবহার: python main.py [serve | setup | reminder]")
        sys.exit(2)


if __name__ == "__main__":
    cli(sys.argv)
