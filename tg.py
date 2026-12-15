"""Telegram Bot API-এর ছোট হেল্পার (শুধু requests লাগে)।"""
import json
import requests
import config

API = "https://api.telegram.org/bot{}/{}"


def call(method, files=None, **params):
    data = {k: (json.dumps(v) if isinstance(v, (dict, list, bool)) else v) for k, v in params.items() if v is not None}
    try:
        r = requests.post(API.format(config.BOT_TOKEN, method), data=data, files=files, timeout=30)
        return r.json()
    except Exception as e:  # নেটওয়ার্ক সমস্যা হলে অ্যাপ যেন না ভাঙে
        return {"ok": False, "description": str(e)}


def send_message(chat_id, text, kb=None):
    return call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=kb)


def send_photo(chat_id, path, caption, kb=None):
    with open(path, "rb") as f:
        return call("sendPhoto", files={"photo": f}, chat_id=chat_id, caption=caption,
                    parse_mode="HTML", reply_markup=kb)


def send_document(chat_id, path, filename, caption=""):
    with open(path, "rb") as f:
        return call("sendDocument", files={"document": (filename, f)}, chat_id=chat_id,
                    caption=caption, parse_mode="HTML")


def invoice_link(title, description, payload, stars):
    r = call("createInvoiceLink", title=title[:32], description=description[:255], payload=payload,
             currency="XTR", prices=[{"label": title[:32], "amount": int(stars)}])
    return r.get("result") if r.get("ok") else None


def refund(user_id, charge_id):
    r = call("refundStarPayment", user_id=user_id, telegram_payment_charge_id=charge_id)
    return bool(r.get("ok")), r.get("description", "")


def is_member(chat_ref, user_id):
    """(True/False/None) — None মানে যাচাই করা যায়নি (বট চ্যানেলের অ্যাডমিন নয়)।"""
    r = call("getChatMember", chat_id=chat_ref, user_id=user_id)
    if not r.get("ok"):
        return None
    return r["result"].get("status") in ("member", "administrator", "creator", "restricted")


def open_kb(text="Open"):
    return {"inline_keyboard": [[{"text": text, "web_app": {"url": config.BASE_URL + "/app"}}]]}


def file_kb(fid, text="View Now"):
    """নতুন ফাইলের মেসেজের বাটন: চাপলে Mini App সরাসরি ওই ফাইলে খোলে।"""
    return {"inline_keyboard": [[{"text": "🔥 " + text, "web_app": {"url": f"{config.BASE_URL}/app?file={int(fid)}"}}]]}


def send_message_retry(chat_id, text, kb=None):
    """ব্রডকাস্টের জন্য: টেলিগ্রাম 429 (too many requests) দিলে অপেক্ষা করে একবার আবার চেষ্টা।"""
    import time
    r = send_message(chat_id, text, kb)
    if not r.get("ok") and r.get("error_code") == 429:
        time.sleep(min(int((r.get("parameters") or {}).get("retry_after", 2)), 30) + 1)
        r = send_message(chat_id, text, kb)
    return r


def setup_commands():
    """সবার জন্য /start, /help। অ্যাডমিনের চ্যাটে অতিরিক্ত /admin (অন্য কেউ মেনুতে দেখে না)।"""
    base = [{"command": "start", "description": "Open " + config.BRAND},
            {"command": "help", "description": "How it works"}]
    out = [call("setMyCommands", commands=base)]
    for aid in config.ADMIN_IDS:
        out.append(call("setMyCommands", commands=base + [{"command": "admin", "description": "Admin panel"}],
                        scope={"type": "chat", "chat_id": aid}))
    return out


def setup():
    """webhook, মেনু বাটন, কমান্ড — একবার চালালেই হয়।"""
    out = []
    out.append(call("setWebhook", url=config.BASE_URL + "/webhook", secret_token=config.WEBHOOK_SECRET,
                    allowed_updates=["message", "pre_checkout_query", "chat_join_request"], drop_pending_updates=True))
    out.append(call("setChatMenuButton", menu_button={"type": "web_app", "text": "Open",
                                                      "web_app": {"url": config.BASE_URL + "/app"}}))
    out += setup_commands()
    return out
