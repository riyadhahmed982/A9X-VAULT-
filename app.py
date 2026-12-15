"""
A9X VAULT  bot + Mini App + Admin panel — একটাই Flask অ্যাপ।
WSGI হোস্টিংয়ে `app` অবজেক্টটাই চালু হয় (passenger_wsgi.py / wsgi.py দেখুন)।
"""
import datetime
import hmac
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from functools import wraps
from urllib.parse import parse_qsl

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request, send_file,
                   session, url_for)

import backup
import config
import db
import tg

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = config.SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = max(config.BACKUP_UPLOAD_MB, 520) * 1024 * 1024  # ফাইলের আসল সীমা api_publish-এ (MAX_FILE_MB, অ্যাডমিন থেকে বদলায়)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = config.BASE_URL.startswith("https")
os.makedirs(config.UPLOAD_DIR, exist_ok=True)
db.init()
try:
    backup.boot_restore()  # খালি ডাটাবেস + restore.json থাকলে অটো রিস্টোর
except Exception:
    app.logger.exception("boot restore failed")
app.teardown_appcontext(db.close)

# ---------------------------------------------------------------- অ্যাডমিন-এডিটেবল সেটিংস (ডাটাবেস থেকে)
_settings_v = None


def load_settings(force=False):
    """settings টেবিলের মান config-এ বসায়। অন্য ওয়ার্কারে বদলালেও _v দেখে নতুন করে লোড করে।"""
    global _settings_v
    c = db.get()
    r = c.execute("SELECT value FROM settings WHERE key='_v'").fetchone()
    v = r[0] if r else "0"
    if force or v != _settings_v:
        saved = {k: val for k, val in c.execute("SELECT key,value FROM settings WHERE key!='_v'").fetchall()}
        config.apply_overrides(saved)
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
    c = db.get()
    with db.tx(c):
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
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=config.TZ_OFFSET_HOURS)).date().isoformat()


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
    lv = 1 + xp // config.XP_PER_LEVEL
    return lv, TITLES[min((lv - 1) // 2, len(TITLES) - 1)], xp % config.XP_PER_LEVEL


def add_xp(c, uid, key):
    c.execute("UPDATE users SET xp=xp+? WHERE id=?", (config.XP.get(key, 0), uid))


def alert_admins(text):
    for aid in config.ADMIN_IDS:
        tg.send_message(aid, text)


def bdt_for(stars):
    return round(stars * config.BDT_PER_USD / config.STARS_PER_USD)


def withdraw_bdt(stars):
    return int(bdt_for(stars) * (100 - config.WITHDRAW_FEE_PERCENT) / 100)


# ---------------------------------------------------------------- auth (Telegram initData যাচাই)
def verify_init_data(raw):
    try:
        parsed = dict(parse_qsl(raw, keep_blank_values=True))
        got = parsed.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if now() - int(parsed.get("auth_date", 0)) > 3 * 86400:
            return None
        return json.loads(parsed["user"])
    except Exception:
        return None


def ensure_user(tu):
    c = db.get()
    uid = int(tu["id"])
    name = ((tu.get("first_name") or "") + " " + (tu.get("last_name") or "")).strip() or tu.get("username") or str(uid)
    uname = tu.get("username") or ""
    row = db.one(c, "SELECT id,role FROM users WHERE id=?", (uid,))
    if not row:
        c.execute("INSERT OR IGNORE INTO users(id,username,name,role,created_at) VALUES(?,?,?,?,?)",
                  (uid, uname, name, "admin" if uid in config.ADMIN_IDS else "member", now()))
    else:
        c.execute("UPDATE users SET username=?,name=? WHERE id=?", (uname, name, uid))
        if uid in config.ADMIN_IDS and row["role"] != "admin":
            c.execute("UPDATE users SET role='admin' WHERE id=?", (uid,))
    return db.one(c, "SELECT * FROM users WHERE id=?", (uid,))


def auth_user():
    if config.A9X_MODE and request.headers.get("X-A9X-User"):
        tu = {"id": int(request.headers["X-A9X-User"]), "first_name": "A9X", "username": "a9x"}
    else:
        tu = verify_init_data(request.headers.get("X-Init-Data", ""))
    return ensure_user(tu) if tu else None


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
    c = db.get()
    chans = db.rows(c, "SELECT * FROM force_channels WHERE status='active' ORDER BY id")
    out = []
    for ch in chans:
        key = (u["id"], ch["id"])
        if time.time() - _force_ok.get(key, 0) < 300:
            continue
        ok = None
        if c.execute("SELECT 1 FROM force_requests WHERE user_id=? AND force_id=?", key).fetchone():
            ok = True  # প্রাইভেট চ্যানেলে রিকোয়েস্ট পাঠানো হয়ে গেছে
        else:
            ok = tg.is_member(ch["chat_ref"], u["id"])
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
    c = db.get()
    for ch in db.rows(c, "SELECT * FROM force_channels WHERE status='active'"):
        ref = (ch["chat_ref"] or "").strip().lower()
        if ref == str(chat.get("id")) or (chat.get("username") and ref == "@" + chat["username"].lower()):
            c.execute("INSERT OR IGNORE INTO force_requests(user_id,force_id,created_at) VALUES(?,?,?)", (uid, ch["id"], now()))
            _force_ok[(uid, ch["id"])] = time.time()
            if config.FORCE_AUTO_APPROVE:
                tg.call("approveChatJoinRequest", chat_id=chat["id"], user_id=uid)


@api("/force/check", ("POST",))
def api_force_check(u):
    for k in [k for k in _force_ok if k[0] == u["id"]]:
        _force_ok.pop(k, None)  # নতুন করে যাচাই
    return {"force": force_missing(u)}


def user_view(u):
    c = db.get()
    lv, title, inlv = level_info(u["xp"])
    return {
        "id": u["id"], "name": u["name"], "username": u["username"], "role": u["role"],
        "is_admin": u["role"] == "admin", "can_publish": u["role"] in ("reseller", "admin"), "credits": u["credits"], "stars": u["stars"],
        "stars_bdt": withdraw_bdt(u["stars"]), "lang": u["lang"], "reminder": bool(u["reminder"]),
        "level": lv, "title": title, "xp": inlv, "xp_need": config.XP_PER_LEVEL,
        "credits_earned": u["credits_earned"], "tasks_done": u["tasks_done"],
        "sales_cr": u["sales_cr"], "stars_earned": u["stars_earned"],
        "slots": u["slots"], "slots_earned": u["slots_earned"],
        "referrals": c.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (u["id"],)).fetchone()[0],
        "unread": c.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read=0", (u["id"],)).fetchone()[0],
        "n_sound": bool(u.get("n_sound", 1)), "n_vibe": bool(u.get("n_vibe", 1)), "n_push": bool(u.get("n_push", 1)),
        "notif_on": config.NEW_FILE_NOTIFY,
        "notif_last": c.execute("SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=? AND kind='drop'", (u["id"],)).fetchone()[0],
    }


def hosting_plans():
    out = []
    for line in (config.HOSTING_PLANS or "").splitlines():
        p = [x.strip() for x in line.split("|")]
        if p and p[0]:
            out.append({"name": p[0][:60], "price": (p[1] if len(p) > 1 else "")[:30], "info": (p[2] if len(p) > 2 else "")[:160]})
    return out[:12]


def cfg_view():
    return {
        "brand": config.BRAND, "tagline": config.TAGLINE, "support": config.SUPPORT_USERNAME,
        "packages": config.PACKAGES, "sell_options": config.SELL_STARS_OPTIONS,
        "sell_enabled": config.ENABLE_SELL_STARS, "bdt_per_usd": config.BDT_PER_USD,
        "stars_per_usd": config.STARS_PER_USD, "seller_fee": config.SELLER_FEE_STARS,
        "exchange": config.EXCHANGE_CREDITS_PER_STAR, "fee": config.WITHDRAW_FEE_PERCENT,
        "min_withdraw": config.WITHDRAW_MIN_STARS, "ad": bool(config.AD_URL), "ad_reward": config.AD_REWARD,
        "ad_wait": config.AD_WAIT_SECONDS, "ad_max": config.AD_DAILY_MAX, "max_mb": config.MAX_FILE_MB,
        "ref_credits": config.REFERRAL_CREDITS, "ref_slots": config.REFERRAL_SLOTS,
        "daily": config.DAILY_BONUS, "streak_bonus": config.STREAK_BONUS, "bot": config.BOT_USERNAME,
        "banners": banner_versions(),
        "hosting": {"on": config.HOSTING_ENABLED, "title": config.HOSTING_TITLE, "sub": config.HOSTING_SUB,
                    "url": config.HOSTING_URL, "plans": hosting_plans()},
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
    d = os.path.join(config.DATA_DIR, "banners")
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
    if "WEBHOOK_SECRET" in config.unsafe_settings() or \
            request.headers.get("X-Telegram-Bot-Api-Secret-Token") != config.WEBHOOK_SECRET:
        abort(403)
    upd = request.get_json(silent=True) or {}
    backup.auto_if_due()
    try:
        if "chat_join_request" in upd:
            on_join_request(upd["chat_join_request"])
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
                tg.send_message(m["chat"]["id"], "Credits, Stars আর ফাইল মার্কেট — সব app-এর ভেতরে।\n"
                                "শুরু করতে নিচের button চাপুন।", tg.open_kb("Open " + config.BRAND))
            elif m.get("chat", {}).get("type") == "private":
                tg.send_message(m["chat"]["id"], "App খুলতে নিচের button চাপুন 👇", tg.open_kb("Open " + config.BRAND))
    except Exception:
        app.logger.exception("update failed")
    return "ok"


def admin_kb():
    return {"inline_keyboard": [[{"text": "🛡 Admin Panel", "web_app": {"url": config.BASE_URL + "/admin/tg"}}]]}


def on_admin_cmd(m):
    """শুধু অ্যাডমিনকে প্যানেলের বাটন দেয়; অন্য কেউ লিখলে কিছুই হয় না (যেন কমান্ডটা আছে বোঝাই না যায়)।"""
    u = db.one(db.get(), "SELECT role,banned FROM users WHERE id=?", (m["from"]["id"],))
    if m["from"]["id"] in config.ADMIN_IDS or (u and u["role"] == "admin" and not u["banned"]):
        tg.send_message(m["chat"]["id"], "🛡 <b>Admin Panel</b>\nনিচের বাটনে চাপ দিলে প্যানেল বটের ভেতরেই খুলবে।", admin_kb())


def on_start(m):
    tu = m["from"]
    arg = (m.get("text", "").split(maxsplit=1) + [""])[1].strip()
    c = db.get()
    existed = c.execute("SELECT 1 FROM users WHERE id=?", (tu["id"],)).fetchone()
    u = ensure_user(tu)
    if u["banned"]:
        return
    if not existed and arg.startswith("ref") and arg[3:].isdigit():
        ref = int(arg[3:])
        referrer = db.one(c, "SELECT id,banned FROM users WHERE id=?", (ref,))
        if referrer and ref != u["id"] and not referrer["banned"]:
            with db.tx(c):
                c.execute("UPDATE users SET referred_by=? WHERE id=?", (ref, u["id"]))
                db.adjust(c, ref, config.REFERRAL_CREDITS, "referral", "Invited " + u["name"])
                c.execute("UPDATE users SET slots=slots+?, slots_earned=slots_earned+? WHERE id=?",
                          (config.REFERRAL_SLOTS, config.REFERRAL_SLOTS, ref))
                add_xp(c, ref, "referral")
                db.notify(c, ref, f"New referral: {u['name']} (+{config.REFERRAL_CREDITS} credits, +{config.REFERRAL_SLOTS} slots)")
            tg.send_message(ref, f"🎉 {u['name']} আপনার লিংকে যোগ দিয়েছেন! "
                                 f"+{config.REFERRAL_CREDITS} credits, +{config.REFERRAL_SLOTS} slots")
    kb = {"inline_keyboard": [
        [{"text": "Open " + config.BRAND, "web_app": {"url": config.BASE_URL + "/app"}}],
        [{"text": "Support", "url": "https://t.me/" + config.SUPPORT_USERNAME}]]}
    if u["role"] == "admin":  # অ্যাডমিন ছাড়া কারো কাছে এই বাটন যায় না
        kb["inline_keyboard"].append(admin_kb()["inline_keyboard"][0])
    text = config.WELCOME_TEXT.format(name=u["name"].replace("<", "").replace(">", ""))
    photo = welcome_photo()
    if photo:
        tg.send_photo(m["chat"]["id"], photo, text, kb)
    else:
        tg.send_message(m["chat"]["id"], text, kb)


# ---------------------------------------------------------------- Stars পেমেন্ট
def welcome_photo():
    for p in (os.path.join(config.DATA_DIR, "welcome.jpg"), os.path.join(config.BASE_DIR, "static", "welcome.jpg")):
        if os.path.exists(p):
            return p
    return None


def make_invoice(u, kind, ref, stars, title, desc):
    c = db.get()
    cur = c.execute("INSERT INTO payments(user_id,kind,ref,stars,created_at) VALUES(?,?,?,?,?)",
                    (u["id"], kind, json.dumps(ref), stars, now()))
    link = tg.invoice_link(title, desc, f"p{cur.lastrowid}", stars)
    if not link:
        raise ApiError("Could not create the payment. Please try again.", 502)
    return {"link": link}


def on_precheckout(q):
    ok = False
    pid = q.get("invoice_payload", "")
    if pid.startswith("p") and pid[1:].isdigit():
        c = db.get()
        p = db.one(c, "SELECT * FROM payments WHERE id=?", (int(pid[1:]),))
        usr = db.one(c, "SELECT banned FROM users WHERE id=?", (q["from"]["id"],))
        ok = bool(p and usr and not usr["banned"] and p["status"] == "created"
                  and p["user_id"] == q["from"]["id"] and p["stars"] == q["total_amount"])
    tg.call("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=ok,
            error_message=None if ok else "This payment is no longer valid.")


def on_paid(m):
    sp = m["successful_payment"]
    pid = sp.get("invoice_payload", "")
    if not (pid.startswith("p") and pid[1:].isdigit()):
        return
    charge = sp["telegram_payment_charge_id"]
    c = db.get()
    out = None
    with db.tx(c):
        cur = c.execute("UPDATE payments SET status='paid', charge_id=? WHERE id=? AND status='created'",
                        (charge, int(pid[1:])))
        if cur.rowcount == 0:
            return  # একই পেমেন্ট দ্বিতীয়বার এলে কিছু করা হবে না
        p = db.one(c, "SELECT * FROM payments WHERE id=?", (int(pid[1:]),))
        out = fulfill(c, p, charge)
    if out.get("msg"):
        tg.send_message(p["user_id"], out["msg"], tg.open_kb("Open " + config.BRAND))
    if out.get("file"):
        send_file_to(p["user_id"], out["file"])
    if out.get("alert"):
        alert_admins(out["alert"])


def fulfill(c, p, charge):
    ref = json.loads(p["ref"] or "{}")
    uid = p["user_id"]
    k = p["kind"]
    if k == "topup":
        pk = config.PACKAGES[ref["pkg"]]
        total = pk["credits"] + pk["bonus"]
        db.adjust(c, uid, total, "topup", f"Top up {total} credits ({p['stars']} Stars)")
        db.notify(c, uid, f"+{total} credits added")
        return {"msg": f"✅ পেমেন্ট সফল! আপনার ওয়ালেটে <b>{total}</b> credits যোগ হয়েছে."}
    if k == "seller":
        c.execute("INSERT INTO seller_requests(user_id,charge_id,created_at) VALUES(?,?,?)", (uid, charge, now()))
        db.notify(c, uid, "Seller request received. Admin will review it.")
        return {"msg": "✅ Seller request পাঠানো হয়েছে। Admin রিভিউ করবেন। অনুমোদন না হলে Stars ফেরত পাবেন।",
                "alert": f"🆕 Seller request: user {uid}"}
    if k == "sellstars":
        usd = round(ref["stars"] / config.STARS_PER_USD, 2)
        c.execute("INSERT INTO star_sales(user_id,stars,bdt,usd,country,method,account,charge_id,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?)", (uid, ref["stars"], ref.get("bdt", 0), usd, ref["country"],
                                                ref["method"], ref["account"], charge, now()))
        db.notify(c, uid, "Stars sell request received.")
        return {"msg": "✅ আপনার Stars বিক্রির অনুরোধ জমা হয়েছে। যাচাইয়ের পর টাকা পাঠানো হবে। "
                       "রিজেক্ট হলে Stars অটো ফেরত আসবে।",
                "alert": f"💱 Stars sell: user {uid}, {ref['stars']}⭐ → {ref['method']} {ref['account']}"}
    if k == "filestars":
        f = db.one(c, "SELECT * FROM files WHERE id=?", (ref["file_id"],))
        c.execute("INSERT OR IGNORE INTO purchases(user_id,file_id,created_at) VALUES(?,?,?)", (uid, f["id"], now()))
        c.execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (f["id"],))
        c.execute("INSERT INTO transactions(user_id,type,amount,unit,note,created_at) VALUES(?,?,?,?,?,?)",
                  (uid, "purchase", -p["stars"], "stars", "Bought " + f["title"], now()))
        db.adjust(c, f["seller_id"], p["stars"], "sale", "Sold " + f["title"], unit="stars")
        c.execute("UPDATE users SET stars_earned=stars_earned+? WHERE id=?", (p["stars"], f["seller_id"]))
        add_xp(c, uid, "purchase")
        db.notify(c, f["seller_id"], f"Sale: {f['title']} (+{p['stars']} Stars)")
        return {"msg": f"✅ কেনা হয়েছে: <b>{f['title']}</b>", "file": f["id"]}
    return {}


def send_file_to(uid, fid):
    f = db.one(db.get(), "SELECT * FROM files WHERE id=?", (fid,))
    path = backup.resolve_path(f["path"]) if f else None
    if not path:
        return False
    r = tg.send_document(uid, path, f["filename"], f"📦 <b>{f['title']}</b>")
    return bool(r.get("ok"))


# ---------------------------------------------------------------- Mini App পেজ
@app.get("/")
def index():
    return redirect("https://t.me/" + config.BOT_USERNAME)


@app.get("/app")
def mini_app():
    r = send_file(os.path.join(config.BASE_DIR, "web", "app.html"), mimetype="text/html")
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
    c = db.get()
    sql = f"""SELECT f.id,f.title,f.ftype,f.size,f.price_cr,f.price_stars,f.downloads,f.created_at,f.seller_id,
      f.rating_sum,f.rating_cnt,f.descr,f.demo,f.video,s.name AS seller,
      (SELECT COUNT(*) FROM purchases p WHERE p.file_id=f.id AND p.user_id=:uid) AS owned,
      (SELECT COUNT(*) FROM saved sv WHERE sv.file_id=f.id AND sv.user_id=:uid) AS saved,
      (SELECT stars FROM ratings r WHERE r.file_id=f.id AND r.user_id=:uid) AS my_rating
      FROM files f JOIN users s ON s.id=f.seller_id WHERE f.status='active' {where} ORDER BY {order} LIMIT :lim"""
    a = {"uid": u["id"], "lim": limit}
    a.update(args or {})
    out = db.rows(c, sql, a)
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
    c = db.get()
    cats = {r["ftype"]: r["n"] for r in db.rows(c, "SELECT ftype,COUNT(*) n FROM files WHERE status='active' GROUP BY ftype")}
    alive = u["last_bonus"] in (today(), yesterday())
    return {
        "cats": {k: cats.get(k, 0) for k in CATS},
        "trending": file_list(u, order="f.downloads DESC, f.id DESC", limit=5),
        "daily": {"claimed": u["last_bonus"] == today(), "streak": u["streak"] if alive else 0,
                  "best": u["best_streak"]},
    }


@api("/daily/claim", ("POST",))
def api_daily(u):
    c = db.get()
    streak = u["streak"] + 1 if u["last_bonus"] == yesterday() else 1
    bonus = config.STREAK_BONUS.get(streak, 0)
    with db.tx(c):
        cur = c.execute("UPDATE users SET last_bonus=?, streak=?, best_streak=MAX(best_streak,?) "
                        "WHERE id=? AND last_bonus!=?", (today(), streak, streak, u["id"], today()))
        if cur.rowcount == 0:
            raise ApiError("You already claimed today. Come back tomorrow!")
        db.adjust(c, u["id"], config.DAILY_BONUS, "daily", f"Daily bonus (day {streak})")
        if bonus:
            db.adjust(c, u["id"], bonus, "streak", f"{streak}-day streak bonus")
        add_xp(c, u["id"], "daily")
    return {"ok": True, "got": config.DAILY_BONUS + bonus, "streak": streak}


@api("/reminder", ("POST",))
def api_reminder(u):
    db.get().execute("UPDATE users SET reminder=? WHERE id=?", (1 if body().get("on") else 0, u["id"]))


@api("/lang", ("POST",))
def api_lang(u):
    lang = body().get("lang")
    if lang in ("en", "bn"):
        db.get().execute("UPDATE users SET lang=? WHERE id=?", (lang, u["id"]))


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
    f = db.one(db.get(), "SELECT * FROM files WHERE id=? AND status='active'", (fid,))
    if not f:
        raise ApiError("File not found.", 404)
    return f


def owns(u, f):
    return (u["role"] == "admin" or f["seller_id"] == u["id"] or
            db.get().execute("SELECT 1 FROM purchases WHERE user_id=? AND file_id=?", (u["id"], f["id"])).fetchone())


@api("/files/<int:fid>/save", ("POST",))
def api_save(u, fid):
    c = db.get()
    get_file(fid)
    if c.execute("DELETE FROM saved WHERE user_id=? AND file_id=?", (u["id"], fid)).rowcount:
        return {"saved": False}
    c.execute("INSERT INTO saved(user_id,file_id) VALUES(?,?)", (u["id"], fid))
    return {"saved": True}


@api("/files/<int:fid>/rate", ("POST",))
def api_rate(u, fid):
    c = db.get()
    f = get_file(fid)
    stars = num(body().get("stars"), 1, 5)
    if f["seller_id"] == u["id"] or not owns(u, f):
        raise ApiError("Only buyers can rate a file.")
    with db.tx(c):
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
    c = db.get()
    if c.execute("SELECT 1 FROM reports WHERE user_id=? AND file_id=? AND status='open'", (u["id"], fid)).fetchone():
        raise ApiError("You already reported this file.")
    c.execute("INSERT INTO reports(file_id,user_id,reason,created_at) VALUES(?,?,?,?)", (fid, u["id"], reason, now()))


@api("/files/<int:fid>/buy", ("POST",))
def api_buy(u, fid):
    c = db.get()
    f = get_file(fid)
    method = body().get("method", "cr")
    if owns(u, f):
        raise ApiError("You already own this file.")
    if method == "stars":
        if f["price_stars"] <= 0:
            raise ApiError("This file can't be bought with Stars.")
        return make_invoice(u, "filestars", {"file_id": fid}, f["price_stars"], f["title"], "File purchase")
    price = f["price_cr"]
    if price <= 0 and f["price_stars"] > 0:
        raise ApiError("This file can't be bought with credits.")
    with db.tx(c):
        if price > 0:
            if not db.adjust(c, u["id"], -price, "purchase", "Bought " + f["title"]):
                raise ApiError("Not enough credits. Top up in your wallet.")
            db.adjust(c, f["seller_id"], price, "sale", "Sold " + f["title"])
            c.execute("UPDATE users SET sales_cr=sales_cr+? WHERE id=?", (price, f["seller_id"]))
            db.notify(c, f["seller_id"], f"Sale: {f['title']} (+{price} credits)")
            bonus = config.coin_to_star(price)
            if bonus > 0:
                db.adjust(c, f["seller_id"], bonus, "bonus", f"Coin→Star bonus: {f['title']}", unit="stars")
                c.execute("UPDATE users SET stars_earned=stars_earned+? WHERE id=?", (bonus, f["seller_id"]))
                db.notify(c, f["seller_id"], f"You Earned ⭐ {bonus} Stars")
        c.execute("INSERT INTO purchases(user_id,file_id,created_at) VALUES(?,?,?)", (u["id"], fid, now()))
        c.execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))
        add_xp(c, u["id"], "purchase")
    return {"ok": True, "sent": send_file_to(u["id"], fid)}


@api("/files/<int:fid>/send", ("POST",))
def api_send(u, fid):
    f = get_file(fid)
    if not owns(u, f):
        raise ApiError("Buy this file first.", 403)
    if not send_file_to(u["id"], fid):
        raise ApiError("Could not send the file. Make sure you started the bot.")


# ---------------------------------------------------------------- নতুন ফাইল নোটিফিকেশন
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
        c = db.connect()
        f = db.one(c, "SELECT * FROM files WHERE id=? AND status='active'", (fid,))
        if not f:
            c.close()
            return
        free = f["price_cr"] == 0 and f["price_stars"] == 0
        c.execute("INSERT INTO notifications(user_id,text,kind,file_id,created_at) "
                  "SELECT id,?, 'drop', ?, ? FROM users WHERE banned=0 AND id!=?",
                  (drop_headline(fid, free), fid, now(), f["seller_id"]))
        if config.NEW_FILE_TG_PUSH:
            text, kb = drop_message(f), tg.file_kb(fid)
            for r in c.execute("SELECT id FROM users WHERE banned=0 AND n_push=1 AND id!=?", (f["seller_id"],)).fetchall():
                tg.send_message_retry(r["id"], text, kb)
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
    c = db.get()
    after = num(request.args.get("after"), 0, 10 ** 12)
    last = c.execute("SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=? AND kind='drop'", (u["id"],)).fetchone()[0]
    items, total = [], 0
    if config.NEW_FILE_NOTIFY and last > after:
        q = ("FROM notifications n JOIN files f ON f.id=n.file_id WHERE n.user_id=? AND n.kind='drop' "
             "AND n.id>? AND f.status='active'")
        total = c.execute("SELECT COUNT(*) " + q, (u["id"], after)).fetchone()[0]
        items = [drop_item(r) for r in db.rows(c, "SELECT n.id,n.file_id,n.created_at,f.title,f.ftype,f.size,f.price_cr,f.price_stars "
                                                  + q + " ORDER BY n.id DESC LIMIT 3", (u["id"], after))]
    unread = c.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read=0", (u["id"],)).fetchone()[0]
    return {"items": items, "total": total, "last": last, "unread": unread}


@api("/notify/settings", ("POST",))
def api_notify_settings(u):
    b = body()
    col = {"sound": "n_sound", "vibe": "n_vibe", "push": "n_push"}
    sets = [(col[k], 1 if b.get(k) else 0) for k in col if k in b]
    if not sets:
        raise ApiError("Nothing to change.")
    c = db.get()
    for name, val in sets:  # name এখানে শুধু ওপরের হোয়াইটলিস্ট থেকে আসে
        c.execute(f"UPDATE users SET {name}=? WHERE id=?", (val, u["id"]))


@api("/file/<int:fid>")
def api_file_one(u, fid):
    r = file_list(u, " AND f.id=:fid", {"fid": fid}, limit=1)
    if not r:
        raise ApiError("This file is no longer available.", 404)
    return {"file": r[0]}


@api("/files/publish", ("POST",))
def api_publish(u):
    if u["role"] not in ("reseller", "admin"):
        raise ApiError("Seller access is required.", 403)
    if request.content_length and request.content_length > (config.MAX_FILE_MB + 2) * 1024 * 1024:
        raise ApiError(f"File is too large (max {config.MAX_FILE_MB} MB).", 413)
    title = request.form.get("title", "").strip()[:80]
    pc = num(request.form.get("price_cr"), 0, config.MAX_CR_PRICE)
    ps = num(request.form.get("price_stars"), 0, config.MAX_STAR_PRICE)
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
    if ext not in config.ALLOWED_EXT:
        raise ApiError("File type not allowed. Allowed: " + ", ".join(sorted(config.ALLOWED_EXT)))
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)[-80:]
    path = os.path.join(config.UPLOAD_DIR, uuid.uuid4().hex + "_" + safe)
    up.save(path)
    size = os.path.getsize(path)
    if size > config.MAX_FILE_MB * 1024 * 1024:
        os.remove(path)
        raise ApiError(f"File is too large (max {config.MAX_FILE_MB} MB).")
    c = db.get()
    with db.tx(c):
        status = "pending" if (config.FILE_REVIEW and u["role"] != "admin") else "active"
        cur = c.execute("INSERT INTO files(seller_id,title,ftype,filename,path,size,price_cr,price_stars,created_at,descr,demo,video,status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (u["id"], title, EXT_TYPE.get(ext, "SCRIPT"), safe, path, size, pc, ps, now(), descr, demo, video, status))
        new_fid = cur.lastrowid
        add_xp(c, u["id"], "publish")
    if status == "pending":  # অ্যাডমিন রিভিউ না করা পর্যন্ত কেউ দেখবে না
        from html import escape
        alert_admins(f"🕓 <b>New file waiting for review</b>\n#{new_fid} {escape(title)} — by {escape(u['name'])}\nAdmin → File manager → Pending")
    elif config.NEW_FILE_NOTIFY:  # সবাইকে নতুন ফাইলের নোটিফিকেশন (ব্যাকগ্রাউন্ডে, পাবলিশ আটকায় না)
        threading.Thread(target=announce_file, args=(new_fid,), daemon=True).start()
    return {"ok": True, "id": new_fid, "status": status}


@api("/my/uploads")
def api_uploads(u):
    return {"files": db.rows(db.get(), "SELECT id,title,ftype,size,price_cr,price_stars,downloads,created_at,status,descr,demo,video "
                                       "FROM files WHERE seller_id=? ORDER BY id DESC LIMIT 50", (u["id"],))}


@api("/my/uploads/<int:fid>/edit", ("POST",))
def api_edit_upload(u, fid):
    b = body()
    c = db.get()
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
        sets.append("price_cr=?"); vals.append(num(b.get("price_cr"), 0, config.MAX_CR_PRICE))
    if "price_stars" in b:
        sets.append("price_stars=?"); vals.append(num(b.get("price_stars"), 0, config.MAX_STAR_PRICE))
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
    cur = db.get().execute("UPDATE files SET status='removed' WHERE id=? AND seller_id=?", (fid, u["id"]))
    if not cur.rowcount:
        raise ApiError("File not found.", 404)


# ---------------------------------------------------------------- API: টাস্ক
def chan_link(ch):
    return ch["link"] or "https://t.me/" + ch["chat_ref"].lstrip("@")


@api("/tasks")
def api_tasks(u):
    c = db.get()
    chans = db.rows(c, "SELECT * FROM channels WHERE status='active' AND (spots>0 OR id IN "
                       "(SELECT channel_id FROM channel_joins WHERE user_id=?)) ORDER BY id DESC", (u["id"],))
    joined = {r[0] for r in c.execute("SELECT channel_id FROM channel_joins WHERE user_id=?", (u["id"],))}
    view = [{"id": ch["id"], "title": ch["title"], "kind": ch["kind"], "reward": ch["reward"], "spots": ch["spots"],
             "joined": ch["id"] in joined, "link": chan_link(ch)} for ch in chans if ch["owner_id"] != u["id"]]
    mine = db.rows(c, "SELECT id,title,spots,joined,status FROM channels WHERE owner_id=? ORDER BY id DESC", (u["id"],))
    day = c.execute("SELECT n FROM ad_views WHERE user_id=? AND day=?", (u["id"], today())).fetchone()
    earned = c.execute("SELECT COALESCE(SUM(amount),0) FROM transactions WHERE user_id=? AND type IN ('task','ad')",
                       (u["id"],)).fetchone()[0]
    done = sum(1 for v in view if v["joined"])
    return {"channels": view, "mine": mine, "slots": u["slots"], "earned": earned,
            "progress": round(100 * done / len(view)) if view else 0,
            "ad": {"enabled": bool(config.AD_URL), "left": config.AD_DAILY_MAX - (day[0] if day else 0),
                   "reward": config.AD_REWARD, "max": config.AD_DAILY_MAX}}


@api("/tasks/join", ("POST",))
def api_join(u):
    c = db.get()
    ch = db.one(c, "SELECT * FROM channels WHERE id=? AND status='active'", (num(body().get("channel_id")),))
    if not ch:
        raise ApiError("Channel not found.", 404)
    if c.execute("SELECT 1 FROM channel_joins WHERE user_id=? AND channel_id=?", (u["id"], ch["id"])).fetchone():
        raise ApiError("You already completed this task.")
    if ch["spots"] <= 0:
        raise ApiError("No spots left on this channel.")
    st = tg.is_member(ch["chat_ref"], u["id"])
    if st is None:
        raise ApiError("Can't verify this channel right now. Please contact support.", 503)
    if not st:
        raise ApiError("Join the channel first, then tap Verify.")
    try:
        with db.tx(c):
            if not c.execute("UPDATE channels SET spots=spots-1, joined=joined+1 WHERE id=? AND spots>0", (ch["id"],)).rowcount:
                raise ApiError("No spots left on this channel.")
            c.execute("INSERT INTO channel_joins(user_id,channel_id) VALUES(?,?)", (u["id"], ch["id"]))
            db.adjust(c, u["id"], ch["reward"], "task", "Joined " + ch["title"])
            c.execute("UPDATE users SET tasks_done=tasks_done+1 WHERE id=?", (u["id"],))
            add_xp(c, u["id"], "task")
    except sqlite3.IntegrityError:
        raise ApiError("You already completed this task.")
    return {"ok": True, "reward": ch["reward"]}


@api("/ad/start", ("POST",))
def api_ad_start(u):
    if not config.AD_URL:
        raise ApiError("Ads are not available right now.")
    db.get().execute("UPDATE users SET ad_started=? WHERE id=?", (now(), u["id"]))
    return {"url": config.AD_URL, "wait": config.AD_WAIT_SECONDS}


@api("/ad/claim", ("POST",))
def api_ad_claim(u):
    c = db.get()
    if not config.AD_URL or not u["ad_started"] or now() - u["ad_started"] < config.AD_WAIT_SECONDS:
        raise ApiError("Watch the ad until the timer ends.")
    with db.tx(c):
        c.execute("INSERT OR IGNORE INTO ad_views(user_id,day,n) VALUES(?,?,0)", (u["id"], today()))
        if not c.execute("UPDATE ad_views SET n=n+1 WHERE user_id=? AND day=? AND n<?",
                         (u["id"], today(), config.AD_DAILY_MAX)).rowcount:
            raise ApiError("Daily ad limit reached. Come back tomorrow.")
        c.execute("UPDATE users SET ad_started=0 WHERE id=?", (u["id"],))
        db.adjust(c, u["id"], config.AD_REWARD, "ad", "Watched an ad")
        add_xp(c, u["id"], "ad")


@api("/channels/add", ("POST",))
def api_add_channel(u):
    b = body()
    uname = str(b.get("username", "")).strip().lstrip("@")
    slots = num(b.get("slots"), 1, 10 ** 6)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", uname):
        raise ApiError("Enter a public channel username, like @mychannel.")
    c = db.get()
    with db.tx(c):
        if not c.execute("UPDATE users SET slots=slots-? WHERE id=? AND slots>=?", (slots, u["id"], slots)).rowcount:
            raise ApiError("Not enough slots. Invite friends to earn more.")
        c.execute("INSERT INTO channels(chat_ref,title,kind,reward,spots,owner_id,status,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?)", ("@" + uname, "@" + uname, "public", config.CHANNEL_JOIN_REWARD, slots,
                                              u["id"], "pending", now()))
    alert_admins(f"📣 New channel request: @{uname} ({slots} slots) from user {u['id']}.\n"
                 "Add the bot as an admin of that channel, then approve it in the admin panel.")


# ---------------------------------------------------------------- API: ওয়ালেট
@api("/wallet")
def api_wallet(u):
    c = db.get()
    txs = db.rows(c, "SELECT type,amount,unit,note,created_at FROM transactions WHERE user_id=? "
                     "ORDER BY id DESC LIMIT 30", (u["id"],))
    top = db.rows(c, "SELECT u.id,u.name,COUNT(*) n FROM users r JOIN users u ON u.id=r.referred_by "
                     "GROUP BY u.id ORDER BY n DESC LIMIT 5")
    return {"user": user_view(u), "txs": txs, "top": top,
            "ref_link": f"https://t.me/{config.BOT_USERNAME}?start=ref{u['id']}",
            "stars_paid": c.execute("SELECT COALESCE(SUM(stars),0) FROM payments WHERE user_id=? AND status='paid' "
                                    "AND kind='topup'", (u["id"],)).fetchone()[0]}


@api("/invoice", ("POST",))
def api_invoice(u):
    b = body()
    kind = b.get("kind")
    c = db.get()
    if kind == "topup":
        i = num(b.get("pkg"), 0, len(config.PACKAGES) - 1)
        pk = config.PACKAGES[i]
        return make_invoice(u, "topup", {"pkg": i}, pk["stars"], f"{pk['credits'] + pk['bonus']} credits", "Wallet top-up")
    if kind == "seller":
        if u["role"] in ("reseller", "admin"):
            raise ApiError("You are already a seller.")
        if c.execute("SELECT 1 FROM seller_requests WHERE user_id=? AND status='pending'", (u["id"],)).fetchone():
            raise ApiError("Your seller request is already waiting for review.")
        return make_invoice(u, "seller", {}, config.SELLER_FEE_STARS, "Seller access", "One-time seller fee")
    if kind == "sellstars":
        if not config.ENABLE_SELL_STARS:
            raise ApiError("This feature is turned off.")
        stars = num(b.get("stars"))
        country, method, acct = b.get("country"), b.get("method"), str(b.get("account", "")).strip()
        if stars not in config.SELL_STARS_OPTIONS:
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
    raise ApiError("Unknown payment type.")


def _file_invoice(u, fid):
    f = get_file(fid)
    if owns(u, f):
        raise ApiError("You already own this file.")
    if f["price_stars"] <= 0:
        raise ApiError("This file can't be bought with Stars.")
    return make_invoice(u, "filestars", {"file_id": fid}, f["price_stars"], f["title"], "File purchase")


@api("/exchange", ("POST",))
def api_exchange(u):
    rate = config.EXCHANGE_CREDITS_PER_STAR
    cr = num(body().get("credits"))
    stars = cr // rate
    if stars < 1:
        raise ApiError(f"Minimum is {rate} credits.")
    cr = stars * rate
    c = db.get()
    with db.tx(c):
        if not db.adjust(c, u["id"], -cr, "exchange", f"Exchanged to {stars} Stars"):
            raise ApiError("Not enough credits.")
        db.adjust(c, u["id"], stars, "exchange", f"From {cr} credits", unit="stars")
    return {"ok": True, "stars": stars}


@api("/withdraw", ("POST",))
def api_withdraw(u):
    b = body()
    stars = num(b.get("stars"))
    method, acct = b.get("method"), str(b.get("account", "")).strip()
    if stars < config.WITHDRAW_MIN_STARS:
        raise ApiError(f"Minimum withdrawal is {config.WITHDRAW_MIN_STARS} Stars.")
    if method not in ("bKash", "Nagad", "Rocket") or not re.fullmatch(r"01[3-9]\d{8}", acct):
        raise ApiError("Enter a valid 11-digit mobile number (01XXXXXXXXX).")
    c = db.get()
    with db.tx(c):
        if not db.adjust(c, u["id"], -stars, "withdraw", f"Withdraw {stars} Stars", unit="stars"):
            raise ApiError("Not enough Stars.")
        c.execute("INSERT INTO withdrawals(user_id,stars,bdt,method,account,created_at) VALUES(?,?,?,?,?,?)",
                  (u["id"], stars, withdraw_bdt(stars), method, acct, now()))
    alert_admins(f"💸 Withdraw request: user {u['id']}, {stars}⭐ → {withdraw_bdt(stars)}৳ ({method} {acct})")
    return {"ok": True, "bdt": withdraw_bdt(stars)}


@api("/promo", ("POST",))
def api_promo(u):
    code = str(body().get("code", "")).strip().upper()[:30]
    c = db.get()
    with db.tx(c):
        p = db.one(c, "SELECT * FROM promo WHERE code=? AND active=1", (code,))
        if not p or (p["max_uses"] and p["used"] >= p["max_uses"]):
            raise ApiError("This promo code is invalid or has expired.")
        if c.execute("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (code, u["id"])).fetchone():
            raise ApiError("You already used this code.")
        c.execute("INSERT INTO promo_uses(code,user_id) VALUES(?,?)", (code, u["id"]))
        c.execute("UPDATE promo SET used=used+1 WHERE code=?", (code,))
        db.adjust(c, u["id"], p["credits"], "promo", "Promo " + code)
    return {"ok": True, "credits": p["credits"]}


# ---------------------------------------------------------------- API: প্রোফাইল মেনু
@api("/leaderboard")
def api_leaderboard(u):
    c = db.get()
    return {
        "referrers": db.rows(c, "SELECT u.id,u.name,COUNT(*) n FROM users r JOIN users u ON u.id=r.referred_by "
                                "GROUP BY u.id ORDER BY n DESC LIMIT 10"),
        "sellers": db.rows(c, "SELECT u.id,u.name,COUNT(*) n FROM purchases p JOIN files f ON f.id=p.file_id "
                              "JOIN users u ON u.id=f.seller_id WHERE p.user_id!=f.seller_id "
                              "GROUP BY u.id ORDER BY n DESC LIMIT 10")}


def badge_list(u):
    c = db.get()
    buys = c.execute("SELECT COUNT(*) FROM purchases WHERE user_id=?", (u["id"],)).fetchone()[0]
    ups = c.execute("SELECT COUNT(*) FROM files WHERE seller_id=?", (u["id"],)).fetchone()[0]
    refs = c.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (u["id"],)).fetchone()[0]
    defs = [("welcome", "Welcome", "Join the Community", True),
            ("buyer", "First purchase", "Buy your first file", buys >= 1),
            ("collector", "Collector", "Own 10 files", buys >= 10),
            ("seller", "Seller", "Become a seller", u["role"] in ("reseller", "admin")),
            ("publisher", "Publisher", "Publish a file", ups >= 1),
            ("inviter", "Inviter", "Invite a friend", refs >= 1),
            ("ambassador", "Ambassador", "Invite 10 friends", refs >= 10),
            ("fire", "On fire", "Reach a 7-day streak", u["best_streak"] >= 7),
            ("worker", "Task master", "Finish 10 tasks", u["tasks_done"] >= 10)]
    hidden = set(filter(None, u["hidden_badges"].split(",")))
    return [{"id": i, "name": n, "how": h, "earned": e, "hidden": i in hidden} for i, n, h, e in defs]


@api("/badges")
def api_badges(u):
    return {"badges": badge_list(u)}


@api("/badges/toggle", ("POST",))
def api_badge_toggle(u):
    bid = str(body().get("id", ""))
    hidden = set(filter(None, u["hidden_badges"].split(",")))
    hidden.symmetric_difference_update({bid})
    db.get().execute("UPDATE users SET hidden_badges=? WHERE id=?", (",".join(sorted(hidden)), u["id"]))


@api("/requests")
def api_requests(u):
    c = db.get()
    rs = db.rows(c, "SELECT r.id,r.text,r.votes,r.status,u.name,"
                    "(SELECT COUNT(*) FROM request_votes v WHERE v.request_id=r.id AND v.user_id=?) AS voted "
                    "FROM file_requests r JOIN users u ON u.id=r.user_id ORDER BY r.status='open' DESC, r.votes DESC, r.id DESC LIMIT 40",
                 (u["id"],))
    return {"requests": rs}


@api("/requests/new", ("POST",))
def api_request_new(u):
    text = str(body().get("text", "")).strip()[:200]
    if len(text) < 5:
        raise ApiError("Describe the file you need (at least 5 characters).")
    c = db.get()
    if c.execute("SELECT COUNT(*) FROM file_requests WHERE user_id=? AND created_at>?", (u["id"], now() - 86400)).fetchone()[0] >= 3:
        raise ApiError("You can post 3 requests per day.")
    c.execute("INSERT INTO file_requests(user_id,text,created_at) VALUES(?,?,?)", (u["id"], text, now()))


@api("/requests/<int:rid>/vote", ("POST",))
def api_request_vote(u, rid):
    c = db.get()
    with db.tx(c):
        if c.execute("INSERT OR IGNORE INTO request_votes(request_id,user_id) VALUES(?,?)", (rid, u["id"])).rowcount:
            c.execute("UPDATE file_requests SET votes=votes+1 WHERE id=?", (rid,))


@api("/notifications")
def api_notifications(u):
    c = db.get()
    items = db.rows(c, "SELECT n.text,n.read,n.created_at,n.kind,n.file_id,f.title,f.ftype,f.size,f.price_cr,f.price_stars,f.status "
                       "FROM notifications n LEFT JOIN files f ON f.id=n.file_id AND n.kind='drop' "
                       "WHERE n.user_id=? ORDER BY n.id DESC LIMIT 30", (u["id"],))
    for x in items:
        x["drop"] = x["kind"] == "drop" and x["status"] == "active"
        x["free"] = bool(x["drop"]) and x["price_cr"] == 0 and x["price_stars"] == 0
    c.execute("UPDATE notifications SET read=1 WHERE user_id=?", (u["id"],))
    return {"items": items}


# ---------------------------------------------------------------- রিমাইন্ডার (cron)
def run_reminders(limit_seconds=25):
    c = db.connect()
    t0, sent = time.time(), 0
    text = "🔥 আজকের Daily bonus নিতে ভুলবেন না! Streak ভাঙার আগেই claim করুন।"
    for r in c.execute("SELECT id FROM users WHERE reminder=1 AND banned=0 AND last_bonus!=? AND last_remind!=?",
                       (today(), today())).fetchall():
        if time.time() - t0 > limit_seconds:
            break
        tg.send_message(r["id"], text, tg.open_kb("Claim bonus"))
        c.execute("UPDATE users SET last_remind=? WHERE id=?", (today(), r["id"]))
        sent += 1
        time.sleep(0.05)
    c.close()
    return sent


@app.get("/cron/remind")
def cron_remind():
    if "WEBHOOK_SECRET" in config.unsafe_settings() or request.args.get("key") != config.WEBHOOK_SECRET:
        abort(403)
    return f"sent {run_reminders()}"


@app.get("/cron/backup")
def cron_backup():
    if "WEBHOOK_SECRET" in config.unsafe_settings() or request.args.get("key") != config.WEBHOOK_SECRET:
        abort(403)
    r = backup.run_auto()
    return f"ok {r['name']} ({r['size']} bytes), sent to {r['sent']} admin(s)"


@app.get("/setup")
def setup_page():
    if request.args.get("key") != config.ADMIN_PASSWORD:
        abort(403)
    bad = config.unsafe_settings()
    if bad:
        return jsonify(error="Change these in your .env file first: " + ", ".join(bad)), 400
    return jsonify(tg.setup())


# ================================================================ ADMIN প্যানেল
def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        uid = session.get("admin_uid")
        if uid:  # টেলিগ্রাম দিয়ে ঢুকলে: অ্যাডমিন রোল সরে গেলে সাথে সাথে প্যানেল বন্ধ
            r = db.one(db.get(), "SELECT role,banned FROM users WHERE id=?", (uid,))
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
    r = db.one(db.get(), "SELECT id,role,banned FROM users WHERE id=?", (int(tu["id"]),)) if tu else None
    is_adm = bool(tu) and (int(tu["id"]) in config.ADMIN_IDS or (r and r["role"] == "admin"))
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
        bad = [k for k in config.unsafe_settings() if k in ("ADMIN_PASSWORD", "SECRET_KEY", "WEBHOOK_SECRET")]
        if bad:
            return render_template("login.html", brand=config.BRAND,
                                   err="Change these in your .env file first: " + ", ".join(bad))
        if hmac.compare_digest(request.form.get("password", ""), config.ADMIN_PASSWORD):
            session["admin"] = True
            session["csrf"] = secrets.token_hex(16)
            return redirect(url_for("admin"))
        err = "Wrong password"
        time.sleep(1)
    return render_template("login.html", err=err, brand=config.BRAND)


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.template_filter("dt")
def _dt(ts):
    if not ts:
        return ""
    return (datetime.datetime.utcfromtimestamp(ts) + datetime.timedelta(hours=config.TZ_OFFSET_HOURS)).strftime("%d %b, %H:%M")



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
        ("🔁", "Coin → Star rewards", "Sale bonus tiers for sellers", "/admin?tab=coinstar", None),
    ]),
    ("Growth", [
        ("🔒", "Force join", "Channels users must join first", "/admin?tab=force", None),
        ("📣", "Channel tasks", "Join-for-credits channels", "/admin?tab=channels", "channels"),
        ("🎁", "Rewards & ads", "Daily bonus, referral, ad reward", "/admin?tab=settings&g=Earning", None),
        ("📢", "Broadcast", "Send a message to everyone", "/admin?tab=cast", None),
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
        ("wd", "Withdrawals"), ("fm", "File manager"), ("files", "Reports"), ("channels", "Channels"), ("force", "Force join"), ("promos", "Promo codes"),
        ("coinstar", "Coin → Star"), ("reqs", "File requests"), ("cast", "Broadcast"),
        ("backup", "Backup & restore")]


@app.get("/admin")
@admin_required
def admin():
    tab = request.args.get("tab", "dash")
    c = db.get()
    ctx = {"tab": tab, "tabs": TABS, "csrf": session.get("csrf", ""), "brand": config.BRAND}
    q = lambda s, a=(): db.rows(c, s, a)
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
    elif tab == "coinstar":
        ctx["tiers"] = sorted(config.COIN_TO_STAR_TIERS, key=lambda t: t["coins"])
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
        ctx["reward"] = config.CHANNEL_JOIN_REWARD
    elif tab == "promos":
        ctx["rows"] = q("SELECT * FROM promo ORDER BY rowid DESC LIMIT 80")
    elif tab == "backup":
        ctx["backups"] = backup.list_backups()
        ctx["upload_mb"] = round(backup.uploads_bytes() / 1048576, 1)
        ctx["cfg"] = {"hours": config.AUTO_BACKUP_HOURS, "keep": config.BACKUP_KEEP, "files": config.BACKUP_INCLUDE_FILES,
                      "tg": config.BACKUP_SEND_TELEGRAM, "max_mb": config.BACKUP_MAX_FILES_MB,
                      "admins": len(config.ADMIN_IDS), "base": config.BASE_URL}
    elif tab == "settings":
        saved = {r[0] for r in c.execute("SELECT key FROM settings WHERE key!='_v'").fetchall()}
        groups = {}
        for key, typ, label, grp in config.EDITABLE:
            groups.setdefault(grp, []).append({"key": key, "type": typ, "label": label, "value": config.setting_text(key),
                                               "edited": key in saved})
        ctx["groups"] = groups
        g = request.args.get("g", "")
        ctx["group"] = g if g in groups else ""
        ctx["has_photo"] = bool(welcome_photo())
        ctx["admin_ids"] = config.ADMIN_IDS
    elif tab == "force":
        ctx["rows"] = q("SELECT f.*,(SELECT COUNT(*) FROM force_requests r WHERE r.force_id=f.id) AS reqs FROM force_channels f ORDER BY id DESC")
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
    out["counts"] = {r["status"]: r["n"] for r in db.rows(c, "SELECT status,COUNT(*) n FROM files GROUP BY status")}
    total = c.execute("SELECT COUNT(*) FROM files f JOIN users u ON u.id=f.seller_id" + w, args).fetchone()[0]
    out["total"], out["page"], out["pages"] = total, page, max(1, -(-total // FM_PER_PAGE))
    args.update(lim=FM_PER_PAGE, off=(page - 1) * FM_PER_PAGE)
    out["files"] = db.rows(c, """SELECT f.id,f.title,f.ftype,f.filename,f.size,f.price_cr,f.price_stars,f.downloads,f.status,f.created_at,
        u.id AS uid,u.name,u.username,
        (SELECT COUNT(*) FROM purchases p WHERE p.file_id=f.id) AS buyers,
        (SELECT COUNT(*) FROM reports r WHERE r.file_id=f.id AND r.status='open') AS reps
        FROM files f JOIN users u ON u.id=f.seller_id""" + w + f" ORDER BY {FM_SORTS[out['f_sort']]} LIMIT :lim OFFSET :off", args)
    out["qs"] = urlencode({k: v for k, v in (("q", s), ("status", st), ("type", ty), ("sort", out["f_sort"] if out["f_sort"] != "new" else ""), ("seller", seller)) if v})
    out["back"] = "/admin?tab=fm&" + out["qs"] + (f"&page={page}" if page > 1 else "")
    vid = num(a.get("view"), 0, 10 ** 9)
    if vid:
        out["back"] += f"&view={vid}"
        f = db.one(c, "SELECT f.*,u.name,u.username,u.role AS urole FROM files f JOIN users u ON u.id=f.seller_id WHERE f.id=?", (vid,))
        if f:
            f["on_disk"] = bool(backup.resolve_path(f["path"]))
            f["rating"] = round(f["rating_sum"] / f["rating_cnt"], 1) if f["rating_cnt"] else None
            f["saved_n"] = c.execute("SELECT COUNT(*) FROM saved WHERE file_id=?", (vid,)).fetchone()[0]
            f["buyers"] = db.rows(c, "SELECT u.id,u.name,u.username,p.created_at FROM purchases p JOIN users u ON u.id=p.user_id WHERE p.file_id=? ORDER BY p.created_at DESC LIMIT 100", (vid,))
            f["reports"] = db.rows(c, "SELECT r.*,u.name FROM reports r JOIN users u ON u.id=r.user_id WHERE r.file_id=? ORDER BY r.id DESC LIMIT 30", (vid,))
            out["fv"] = f
    return out


def set_file_status(c, fid, new, note=""):
    """স্ট্যাটাস বদলায়। Pending→Active হলে সবাইকে নতুন-ফাইল নোটিফিকেশন যায়; Reject/Approve হলে সেলার জানতে পারেন।"""
    from html import escape
    f = db.one(c, "SELECT id,title,seller_id,status FROM files WHERE id=?", (fid,))
    if not f or new not in FILE_STATUSES or f["status"] == new:
        return False
    c.execute("UPDATE files SET status=? WHERE id=?", (new, fid))
    t = escape(f["title"])
    if new == "rejected":
        _push(f["seller_id"], f"❌ আপনার ফাইল “{t}” রিজেক্ট হয়েছে।" + (f"\nকারণ: {escape(note)}" if note else ""))
    elif new == "active" and f["status"] in ("pending", "rejected"):
        _push(f["seller_id"], f"✅ আপনার ফাইল “{t}” অ্যাপ্রুভ হয়েছে, এখন লাইভ।")
        if f["status"] == "pending" and config.NEW_FILE_NOTIFY:
            threading.Thread(target=announce_file, args=(fid,), daemon=True).start()
    return True


def delete_file_forever(c, fid):
    f = db.one(c, "SELECT path FROM files WHERE id=?", (fid,))
    if not f:
        return False
    with db.tx(c):
        for tbl in ("purchases", "saved", "ratings", "reports"):
            c.execute(f"DELETE FROM {tbl} WHERE file_id=?", (fid,))
        c.execute("DELETE FROM notifications WHERE file_id=?", (fid,))
        c.execute("DELETE FROM files WHERE id=?", (fid,))
    p = backup.resolve_path(f["path"])
    if p and os.path.abspath(p).startswith(os.path.abspath(config.UPLOAD_DIR)):
        try:
            os.remove(p)
        except OSError:
            pass
    return True


@app.get("/admin/file/<int:fid>/download")
@admin_required
def admin_file_download(fid):
    f = db.one(db.get(), "SELECT filename,path FROM files WHERE id=?", (fid,))
    p = backup.resolve_path(f["path"]) if f else None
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
    n = backup.safe_name(name)
    p = os.path.join(backup.backup_dir(), n) if n else None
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
            _flash_restore(backup.restore_data(json.load(up.stream)))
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
    ok, err = tg.refund(user_id, charge_id)
    if not ok:
        flash("Refund failed: " + (err or "unknown error") + " — nothing was changed.", "err")
    return ok


def _push(uid, text):
    c = db.get()
    db.notify(c, uid, text)
    tg.send_message(uid, text)


def admin_action(act, f):
    c = db.get()
    rid = num(f.get("id"))
    if act == "user_adjust":
        uid, cr, st = num(f.get("uid")), int(f.get("credits") or 0), int(f.get("stars") or 0)
        with db.tx(c):
            ok = True
            if cr:
                ok = db.adjust(c, uid, cr, "admin", "Admin credit added" if cr > 0 else "Admin credit removed") and ok
            if st:
                ok = db.adjust(c, uid, st, "admin", "Admin Stars adjustment", unit="stars") and ok
            if not ok:
                raise ValueError("balance would go below zero")
        flash("Balance updated.", "ok")
    elif act == "user_role":
        if f.get("role") in ("member", "reseller", "admin"):
            c.execute("UPDATE users SET role=? WHERE id=?", (f["role"], num(f.get("uid"))))
            flash("Role updated.", "ok")
    elif act == "user_ban":
        c.execute("UPDATE users SET banned=? WHERE id=?", (1 if f.get("flag") == "1" else 0, num(f.get("uid"))))
        flash("Done.", "ok")
    elif act in ("seller_ok", "seller_no"):
        r = db.one(c, "SELECT * FROM seller_requests WHERE id=? AND status='pending'", (rid,))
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
        r = db.one(c, "SELECT * FROM star_sales WHERE id=? AND status='pending'", (rid,))
        if r:
            if act == "sale_paid":
                c.execute("UPDATE star_sales SET status='paid' WHERE id=?", (rid,))
                _push(r["user_id"], f"✅ আপনার {r['stars']}⭐ বিক্রির টাকা পাঠানো হয়েছে ({r['method']}).")
            elif _refund_or_flash(r["user_id"], r["charge_id"]):
                c.execute("UPDATE star_sales SET status='rejected' WHERE id=?", (rid,))
                _push(r["user_id"], f"❌ আপনার {r['stars']}⭐ বিক্রির অনুরোধ রিজেক্ট হয়েছে। Stars ফেরত দেওয়া হয়েছে।")
            flash("Done.", "ok")
    elif act in ("wd_paid", "wd_no"):
        r = db.one(c, "SELECT * FROM withdrawals WHERE id=? AND status='pending'", (rid,))
        if r:
            if act == "wd_paid":
                c.execute("UPDATE withdrawals SET status='paid' WHERE id=?", (rid,))
                _push(r["user_id"], f"✅ Withdraw সম্পন্ন: {r['bdt']}৳ পাঠানো হয়েছে ({r['method']}).")
            else:
                with db.tx(c):
                    c.execute("UPDATE withdrawals SET status='rejected' WHERE id=?", (rid,))
                    db.adjust(c, r["user_id"], r["stars"], "withdraw_refund", "Withdrawal rejected", unit="stars")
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
                r = tg.call("createChatInviteLink", chat_id=ref, creates_join_request=True, name="Force join")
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
                      (ref, title, "private" if link else "public", link, num(f.get("reward"), 1, 1000, config.CHANNEL_JOIN_REWARD),
                       num(f.get("spots"), 1, 10 ** 6, 100), "active", now()))
            flash("Channel added. Make sure the bot is an admin there.", "ok")
    elif act == "chan_set":
        c.execute("UPDATE channels SET status=? WHERE id=?", (f.get("status") if f.get("status") in ("active", "off") else "off", rid))
    elif act in ("chan_ok", "chan_no"):
        ch = db.one(c, "SELECT * FROM channels WHERE id=? AND status='pending'", (rid,))
        if ch and act == "chan_ok":
            c.execute("UPDATE channels SET status='active' WHERE id=?", (rid,))
            _push(ch["owner_id"], f"✅ আপনার চ্যানেল {ch['title']} অনুমোদিত হয়েছে। এখন মেম্বার আসা শুরু হবে।")
        elif ch:
            with db.tx(c):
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
    elif act == "promo_toggle":
        c.execute("UPDATE promo SET active=1-active WHERE code=?", (f.get("code", ""),))
    elif act == "tier_add":
        coins, stars = num(f.get("coins")), num(f.get("stars"))
        if coins <= 0 or stars <= 0:
            raise ValueError("Coins and Stars must both be greater than 0")
        tiers = list(config.COIN_TO_STAR_TIERS)
        if any(t["coins"] == coins for t in tiers):
            raise ValueError(f"A tier for {coins} coins already exists — edit it instead")
        tiers.append({"coins": coins, "stars": stars})
        save_settings({"COIN_TO_STAR_TIERS": json.dumps(config.normalize_tiers(tiers), ensure_ascii=False)})
        flash(f"Tier added: {coins} coins = {stars} ⭐.", "ok")
    elif act == "tier_edit":
        old_coins, coins, stars = num(f.get("old_coins")), num(f.get("coins")), num(f.get("stars"))
        if coins <= 0 or stars <= 0:
            raise ValueError("Coins and Stars must both be greater than 0")
        tiers = [t for t in config.COIN_TO_STAR_TIERS if t["coins"] != old_coins]
        if any(t["coins"] == coins for t in tiers):
            raise ValueError(f"A tier for {coins} coins already exists")
        tiers.append({"coins": coins, "stars": stars})
        save_settings({"COIN_TO_STAR_TIERS": json.dumps(config.normalize_tiers(tiers), ensure_ascii=False)})
        flash(f"Tier updated: {coins} coins = {stars} ⭐.", "ok")
    elif act == "tier_del":
        coins = num(f.get("coins"))
        tiers = [t for t in config.COIN_TO_STAR_TIERS if t["coins"] != coins]
        if len(tiers) == len(config.COIN_TO_STAR_TIERS):
            raise ValueError("Tier not found.")
        if not tiers:
            raise ValueError("Keep at least one tier — edit it instead of deleting the last one.")
        save_settings({"COIN_TO_STAR_TIERS": json.dumps(config.normalize_tiers(tiers), ensure_ascii=False)})
        flash(f"Tier removed: {coins} coins.", "ok")
    elif act == "backup_now":
        try:
            b = backup.make_backup("manual", include_files=f.get("files") == "1")
            flash(f"Backup saved: {b['name']} ({round(b['size'] / 1024)} KB)", "ok")
        except Exception as e:
            flash(f"Backup failed: {e}", "err")
    elif act == "backup_delete":
        flash("Backup deleted." if backup.delete_backup(f.get("name", "")) else "Backup not found.", "ok")
    elif act == "backup_send":
        n = backup.safe_name(f.get("name", ""))
        if not config.ADMIN_IDS:
            flash("Set ADMIN_IDS in .env first, then the backup can be sent to your Telegram.", "err")
        elif n and os.path.exists(os.path.join(backup.backup_dir(), n)):
            flash(f"Sent to {backup.send_to_telegram(n)} admin(s) on Telegram. (Open the bot once if you did not receive it.)", "ok")
    elif act == "backup_restore":
        n = backup.safe_name(f.get("name", ""))
        if f.get("confirm", "").strip() != "RESTORE":
            flash("Type RESTORE in the box to confirm. Nothing was changed.", "err")
        elif n and os.path.exists(os.path.join(backup.backup_dir(), n)):
            try:
                _flash_restore(backup.restore_file(os.path.join(backup.backup_dir(), n)))
            except Exception as e:
                flash(f"Restore failed, nothing was changed: {e}", "err")
    elif act == "settings_save":
        new, errs = {}, []
        for key in config.EDIT_TYPE:
            if "s_" + key not in f:
                continue
            try:
                val = config.parse_setting(key, f.get("s_" + key, ""))
            except Exception as e:
                errs.append(f"{key}: {e}")
                continue
            if val != getattr(config, key):  # শুধু যেগুলো সত্যিই বদলেছে সেগুলো সেভ হয়
                typ = config.EDIT_TYPE[key]
                new[key] = ("1" if val else "0") if typ == "bool" else (json.dumps(val, ensure_ascii=False) if typ == "json" else str(val))
        if errs:
            flash("Nothing was saved. Fix this first → " + " · ".join(errs), "err")
        elif not new:
            flash("No changes to save.", "ok")
        else:
            save_settings(new)
            flash(f"Saved {len(new)} setting(s). Live right now — no restart needed.", "ok")
    elif act == "settings_reset":
        with db.tx(c):
            c.execute("DELETE FROM settings WHERE key!='_v'")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('_v',?)", (str(time.time_ns()),))
        load_settings(force=True)
        flash("All settings are back to the .env / default values.", "ok")
    elif act == "bot_commands":
        tg.setup_commands()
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
                row = db.one(c, "SELECT status FROM files WHERE id=?", (fid,))
                if row and ((op == "hide" and row["status"] == "active") or (op == "unhide" and row["status"] == "hidden")):
                    n += bool(set_file_status(c, fid, "hidden" if op == "hide" else "active"))
        flash(f"{n} file(s) updated.", "ok")
    elif act == "fm_delete":
        flash("File deleted permanently." if delete_file_forever(c, rid) else "File not found.", "ok")
    elif act == "fm_edit":
        row = db.one(c, "SELECT * FROM files WHERE id=?", (rid,))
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
            if ext not in config.ALLOWED_EXT:
                raise ValueError("File type not allowed: ." + ext)
            filename = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)[-80:]
            newp = os.path.join(config.UPLOAD_DIR, uuid.uuid4().hex + "_" + filename)
            up.save(newp)
            size = os.path.getsize(newp)
            if size > config.MAX_FILE_MB * 1024 * 1024:
                os.remove(newp)
                raise ValueError(f"File is too large (max {config.MAX_FILE_MB} MB).")
            old_p = backup.resolve_path(path)
            path = newp
            if old_p and os.path.abspath(old_p).startswith(os.path.abspath(config.UPLOAD_DIR)):
                try:
                    os.remove(old_p)
                except OSError:
                    pass
        c.execute("UPDATE files SET title=?,ftype=?,price_cr=?,price_stars=?,descr=?,demo=?,video=?,path=?,filename=?,size=? WHERE id=?",
                  (title, ftype, num(f.get("price_cr"), 0, config.MAX_CR_PRICE), num(f.get("price_stars"), 0, config.MAX_STAR_PRICE),
                   f.get("descr", "").strip()[:600], demo, video, path, filename, size, rid))
        if f.get("status") in FILE_STATUSES:
            set_file_status(c, rid, f["status"], f.get("note", "").strip()[:200])
        flash("File saved.", "ok")
    elif act == "file_edit":
        title = f.get("title", "").strip()[:120]
        if title:
            c.execute("UPDATE files SET title=?,price_cr=?,price_stars=? WHERE id=?",
                      (title, num(f.get("price_cr"), 0, config.MAX_CR_PRICE), num(f.get("price_stars"), 0, config.MAX_STAR_PRICE), rid))
            flash("File updated.", "ok")
    elif act == "chan_edit":
        title = f.get("title", "").strip()[:80]
        if title:
            c.execute("UPDATE channels SET title=?,reward=?,spots=? WHERE id=?",
                      (title, num(f.get("reward"), 1, 1000, 1), num(f.get("spots"), 0, 10 ** 6), rid))
            flash("Channel updated.", "ok")
    elif act == "user_msg":
        text, uid = f.get("text", "").strip(), num(f.get("uid"))
        if text and db.one(c, "SELECT 1 AS x FROM users WHERE id=?", (uid,)):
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
    c = db.connect()
    for r in c.execute("SELECT id FROM users WHERE banned=0").fetchall():
        tg.send_message(r["id"], text, tg.open_kb("Open " + config.BRAND))
        time.sleep(0.05)
    c.close()


@app.post("/admin/welcome")
@admin_required
def admin_welcome():
    """স্বাগত-বার্তার ছবি বদলান/সরান (সেটিংস → Brand)।"""
    if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)
    path = os.path.join(config.DATA_DIR, "welcome.jpg")
    up = request.files.get("photo")
    if request.form.get("remove") == "1":
        for p in (path, os.path.join(config.BASE_DIR, "static", "welcome.jpg")):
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


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=False)
