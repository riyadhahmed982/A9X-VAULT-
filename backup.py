"""
বটের সব ডাটার ব্যাকআপ (.json) ও রিস্টোর।

ব্যাকআপ ফাইলে থাকে: সব টেবিল (ইউজার, ব্যালেন্স, লেনদেন, ফাইল, চ্যানেল, প্রোমো ...)
এবং (চাইলে) আপলোড করা ফাইলগুলো। `.env` সেটিংস ব্যাকআপে থাকে না — ওটা আলাদা সংরক্ষণ করুন।
"""
import base64
import json
import os
import re
import threading
import time
import datetime

import config
import db
import tg

FORMAT = "a9xbot-backup"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,118}\.json$")
_lock = threading.Lock()
_last_check = 0.0


def backup_dir():
    d = os.path.join(config.DATA_DIR, "backups")
    os.makedirs(d, exist_ok=True)
    return d


def safe_name(name):
    """ফোল্ডার ছেড়ে বেরোনোর চেষ্টা (../) আটকায়।"""
    return name if name and NAME_RE.match(name) and ".." not in name else None


def _tables(c):
    return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def resolve_path(p):
    """ফাইলের আসল জায়গা খোঁজে (হোস্ট বদলালে পুরনো পাথ কাজ করে না, তাই নামটা দিয়ে খোঁজা হয়)।"""
    if not p:
        return None
    if os.path.exists(p):
        return p
    alt = os.path.join(config.UPLOAD_DIR, os.path.basename(p))
    return alt if os.path.exists(alt) else None


def uploads_bytes():
    c = db.connect()
    try:
        total = 0
        for (p,) in c.execute("SELECT path FROM files"):
            rp = resolve_path(p)
            if rp:
                total += os.path.getsize(rp)
        return total
    finally:
        c.close()


def _write_backup(path, include_files):
    c = db.connect()
    try:
        c.execute("BEGIN")  # পুরো পড়াটা একই মুহূর্তের ছবি থেকে
        data = {t: [dict(r) for r in c.execute(f'SELECT * FROM "{t}"')] for t in _tables(c)}
        c.execute("COMMIT")
    finally:
        c.close()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"format":%s,"version":1,"created_at":%d,"brand":%s,"include_files":%s,"tables":' % (
            json.dumps(FORMAT), int(time.time()), json.dumps(config.BRAND, ensure_ascii=False),
            "true" if include_files else "false"))
        json.dump(data, fh, ensure_ascii=False)
        if include_files:
            fh.write(',"files_data":{')
            first = True
            for f in data.get("files", []):
                rp = resolve_path(f.get("path"))
                if not rp:
                    continue
                with open(rp, "rb") as src:  # একবারে একটাই ফাইল মেমোরিতে
                    blob = base64.b64encode(src.read()).decode()
                fh.write(("" if first else ",") + json.dumps(str(f["id"])) + ":" + json.dumps(blob))
                first = False
            fh.write("}")
        fh.write("}")
    return {t: len(v) for t, v in data.items()}


def make_backup(kind="manual", include_files=False):
    """ব্যাকআপ বানিয়ে সার্ভারের backups/ ফোল্ডারে রাখে।"""
    if include_files and uploads_bytes() > config.BACKUP_MAX_FILES_MB * 1024 * 1024:
        raise ValueError(f"আপলোড করা ফাইল {config.BACKUP_MAX_FILES_MB} MB-র বেশি, তাই ফাইলসহ ব্যাকআপ হবে না। "
                         "শুধু ডাটা ব্যাকআপ নিন।")
    stamp = (datetime.datetime.utcnow() + datetime.timedelta(hours=config.TZ_OFFSET_HOURS)).strftime("%Y%m%d-%H%M%S")
    suffix = "-files" if include_files else ""
    name, k = f"{kind}-{stamp}{suffix}.json", 1
    while os.path.exists(os.path.join(backup_dir(), name)):  # একই সেকেন্ডে দুবার হলে ওভাররাইট নয়
        k += 1
        name = f"{kind}-{stamp}-{k}{suffix}.json"
    path = os.path.join(backup_dir(), name)
    counts = _write_backup(path, include_files)
    return {"name": name, "path": path, "size": os.path.getsize(path), "counts": counts}


def _kind(name):
    m = re.match(r"^(pre-restore|auto|manual)-", name)
    return m.group(1) if m else name.split("-", 1)[0]


def list_backups():
    out = []
    for n in os.listdir(backup_dir()):
        if safe_name(n):
            p = os.path.join(backup_dir(), n)
            out.append({"name": n, "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p)),
                        "files": n.endswith("-files.json"), "kind": _kind(n)})
    return sorted(out, key=lambda b: b["mtime"], reverse=True)


def delete_backup(name):
    n = safe_name(name)
    if not n:
        return False
    p = os.path.join(backup_dir(), n)
    if os.path.exists(p):
        os.remove(p)
        return True
    return False


def rotate():
    """শুধু অটো ব্যাকআপ পুরনো হলে মোছে। ম্যানুয়াল ও pre-restore কখনো মোছে না।"""
    autos = [b for b in list_backups() if b["kind"] == "auto"]
    for b in autos[max(config.BACKUP_KEEP, 1):]:
        delete_backup(b["name"])


# ---------------------------------------------------------------- রিস্টোর
def restore_data(obj):
    """ব্যাকআপ থেকে সব ডাটা ফিরিয়ে আনে (বর্তমান ডাটা মুছে)। এরর হলে কিছুই বদলায় না।"""
    if not isinstance(obj, dict) or obj.get("format") != FORMAT or not isinstance(obj.get("tables"), dict):
        raise ValueError("এটা এই বটের বৈধ ব্যাকআপ ফাইল নয়।")
    snap = make_backup("pre-restore", include_files=False)["name"]  # ভুল হলে ফেরত যাওয়ার জন্য
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    c = db.connect()
    counts = {}
    try:
        current = _tables(c)
        c.execute("BEGIN IMMEDIATE")
        try:
            for t in current:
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
                        row["path"] = os.path.join(config.UPLOAD_DIR, os.path.basename(str(row.get("path") or "")))
                    keys = [k for k in row if k in cols]
                    if not keys:
                        continue
                    c.execute('INSERT OR REPLACE INTO "%s"(%s) VALUES(%s)' % (
                        t, ",".join('"%s"' % k for k in keys), ",".join("?" * len(keys))), [row[k] for k in keys])
                    n += 1
                counts[t] = n
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        file_rows = [dict(r) for r in c.execute("SELECT id,path FROM files")]
    finally:
        c.close()
    blobs = obj.get("files_data") or {}
    restored = missing = 0
    for f in file_rows:
        base = os.path.basename(f["path"] or "")
        if not base or base in (".", ".."):
            missing += 1
            continue
        dest = os.path.join(config.UPLOAD_DIR, base)
        blob = blobs.get(str(f["id"]))
        if blob:
            with open(dest, "wb") as out:
                out.write(base64.b64decode(blob))
            restored += 1
        elif not os.path.exists(dest):
            missing += 1
    return {"counts": counts, "files_restored": restored, "files_missing": missing, "snapshot": snap}


def restore_file(path):
    with open(path, encoding="utf-8") as fh:
        return restore_data(json.load(fh))


def boot_restore():
    """ডাটাবেস একদম খালি থাকলে এবং restore.json ফাইল পাশে থাকলে চালু হওয়ার সময়ই অটো রিস্টোর।
    (ফাইল ম্যানেজারে `restore.json` নামে ব্যাকআপটা রেখে অ্যাপ রিস্টার্ট দিলেই হয়।)"""
    c = db.connect()
    try:
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return None
    finally:
        c.close()
    for base in (config.DATA_DIR, config.BASE_DIR):
        p = os.path.join(base, "restore.json")
        if os.path.exists(p):
            res = restore_file(p)
            os.replace(p, p + ".done")
            return res
    return None


# ---------------------------------------------------------------- টেলিগ্রামে পাঠানো ও অটো ব্যাকআপ
def send_to_telegram(name):
    """ব্যাকআপ ফাইলটা সব অ্যাডমিনের টেলিগ্রামে পাঠায় (সার্ভার হারালেও কপি থাকে)। কতজনকে গেল তা ফেরত দেয়।"""
    n = safe_name(name)
    if not n:
        return 0
    p = os.path.join(backup_dir(), n)
    sent = 0
    for aid in config.ADMIN_IDS:
        if os.path.getsize(p) > 49 * 1024 * 1024:
            tg.send_message(aid, f"⚠️ ব্যাকআপ <b>{n}</b> টেলিগ্রামে পাঠানোর জন্য বেশি বড়। অ্যাডমিন প্যানেল থেকে ডাউনলোড করুন।")
            continue
        r = tg.send_document(aid, p, n, f"💾 {config.BRAND} backup\n<code>{n}</code>")
        sent += 1 if r.get("ok") else 0
    return sent


def run_auto():
    """অটো ব্যাকআপ: বানায়, পুরনো মোছে, অ্যাডমিনদের পাঠায়।"""
    with _lock:
        files = config.BACKUP_INCLUDE_FILES
        try:
            b = make_backup("auto", include_files=files)
        except ValueError:  # ফাইল বেশি বড় হলে শুধু ডাটা
            b = make_backup("auto", include_files=False)
        rotate()
        sent = send_to_telegram(b["name"]) if config.BACKUP_SEND_TELEGRAM else 0
        return {"name": b["name"], "size": b["size"], "sent": sent}


def auto_if_due():
    """webhook-এ প্রতিবার ডাকা হয়। সময় হয়ে থাকলে ব্যাকআপ ব্যাকগ্রাউন্ডে চলে (আলাদা cron ছাড়াই)।"""
    global _last_check
    if not config.AUTO_BACKUP_HOURS or time.time() - _last_check < 600:
        return
    _last_check = time.time()
    newest = max((b["mtime"] for b in list_backups() if b["kind"] == "auto"), default=0)
    if time.time() - newest >= config.AUTO_BACKUP_HOURS * 3600:
        threading.Thread(target=lambda: run_auto(), daemon=True).start()
