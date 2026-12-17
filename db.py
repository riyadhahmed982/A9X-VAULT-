"""SQLite ডাটাবেস: টেবিল + নিরাপদ ওয়ালেট হেল্পার।"""
import sqlite3
import time
from contextlib import contextmanager
from flask import g, has_request_context
import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT '', role TEXT DEFAULT 'member',
  credits INTEGER DEFAULT 0, stars INTEGER DEFAULT 0, xp INTEGER DEFAULT 0,
  lang TEXT DEFAULT 'bn', reminder INTEGER DEFAULT 1, banned INTEGER DEFAULT 0, referred_by INTEGER,
  slots INTEGER DEFAULT 0, slots_earned INTEGER DEFAULT 0,
  streak INTEGER DEFAULT 0, best_streak INTEGER DEFAULT 0, last_bonus TEXT DEFAULT '',
  credits_earned INTEGER DEFAULT 0, tasks_done INTEGER DEFAULT 0,
  sales_cr INTEGER DEFAULT 0, stars_earned INTEGER DEFAULT 0,
  hidden_badges TEXT DEFAULT '', ad_started INTEGER DEFAULT 0, last_remind TEXT DEFAULT '',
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
"""


def connect():
    c = sqlite3.connect(config.DB_PATH, timeout=20, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=20000")
    return c


def init():
    c = connect()
    c.executescript(SCHEMA)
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
    # Coin → Star: পরের Star-এর জন্য জমা হওয়া Coin (০ থেকে COIN_STAR_COINS-1)
    if "coin_pool" not in uh:
        c.execute("ALTER TABLE users ADD COLUMN coin_pool INTEGER DEFAULT 0")
    c.execute("CREATE INDEX IF NOT EXISTS notif_user ON notifications(user_id, id)")
    c.close()


def get():
    if has_request_context():
        if "db" not in g:
            g.db = connect()
        return g.db
    return connect()


def close(_=None):
    c = g.pop("db", None)
    if c:
        c.close()


@contextmanager
def tx(c):
    """সব বা কিছুই না: মাঝখানে এরর হলে পুরো লেনদেন বাতিল।"""
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def one(c, sql, args=()):
    r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


EARN_TYPES = {"daily", "streak", "referral", "task", "ad", "promo"}


def adjust(c, uid, delta, ttype, note="", unit="cr"):
    """ব্যালেন্স বদলায় ও লেনদেন লিখে। ব্যালেন্স মাইনাসে যাবে এমন হলে False দেয়।"""
    col = "credits" if unit == "cr" else "stars"
    cur = c.execute(f"UPDATE users SET {col}={col}+? WHERE id=? AND {col}+?>=0", (delta, uid, delta))
    if cur.rowcount == 0:
        return False
    if unit == "cr" and delta > 0 and ttype in EARN_TYPES:
        c.execute("UPDATE users SET credits_earned=credits_earned+? WHERE id=?", (delta, uid))
    c.execute("INSERT INTO transactions(user_id,type,amount,unit,note,created_at) VALUES(?,?,?,?,?,?)",
              (uid, ttype, delta, unit, note, int(time.time())))
    return True


def notify(c, uid, text):
    c.execute("INSERT INTO notifications(user_id,text,created_at) VALUES(?,?,?)", (uid, text, int(time.time())))


def add_sale_coins(c, uid, coins):
    """সেলারের বিক্রির Coin জমা করে। জমা Coin COIN_STAR_COINS পূর্ণ হলেই অটো COIN_STAR_STARS Star ওয়ালেটে যোগ হয়
    (বাড়তি Coin পরের রাউন্ডে থেকে যায়)। চলমান tx-এর ভেতরে ডাকতে হবে। যত Star যোগ হলো তা ফেরত দেয় (০ হলে কিছু না)।"""
    unit, reward = max(1, int(config.COIN_STAR_COINS)), max(1, int(config.COIN_STAR_STARS))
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
        adjust(c, uid, stars, "bonus", f"Coin→Star reward: {rounds}×{unit} coins", unit="stars")
        c.execute("UPDATE users SET stars_earned=stars_earned+? WHERE id=?", (stars, uid))
        c.execute("INSERT INTO notifications(user_id,text,kind,created_at) VALUES(?,?,?,?)",
                  (uid, f"🎉 You Earned {stars} Stars!", "reward", int(time.time())))
    return stars

    nh = {r[1] for r in c.execute("PRAGMA table_info(notifications)").fetchall()}
    if "kind" not in nh:
        c.execute("ALTER TABLE notifications ADD COLUMN kind TEXT DEFAULT ''")
    if "file_id" not in nh:
        c.execute("ALTER TABLE notifications ADD COLUMN file_id INTEGER DEFAULT 0")
    uh = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
    for col in ("n_sound", "n_vibe", "n_push"):
        if col not in uh:
            c.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER DEFAULT 1")
    c.execute("CREATE INDEX IF NOT EXISTS notif_user ON notifications(user_id, id)")
    c.close()


def get():
    if has_request_context():
        if "db" not in g:
            g.db = connect()
        return g.db
    return connect()


def close(_=None):
    c = g.pop("db", None)
    if c:
        c.close()


@contextmanager
def tx(c):
    """সব বা কিছুই না: মাঝখানে এরর হলে পুরো লেনদেন বাতিল।"""
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def one(c, sql, args=()):
    r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


EARN_TYPES = {"daily", "streak", "referral", "task", "ad", "promo"}


def adjust(c, uid, delta, ttype, note="", unit="cr"):
    """ব্যালেন্স বদলায় ও লেনদেন লিখে। ব্যালেন্স মাইনাসে যাবে এমন হলে False দেয়।"""
    col = "credits" if unit == "cr" else "stars"
    cur = c.execute(f"UPDATE users SET {col}={col}+? WHERE id=? AND {col}+?>=0", (delta, uid, delta))
    if cur.rowcount == 0:
        return False
    if unit == "cr" and delta > 0 and ttype in EARN_TYPES:
        c.execute("UPDATE users SET credits_earned=credits_earned+? WHERE id=?", (delta, uid))
    c.execute("INSERT INTO transactions(user_id,type,amount,unit,note,created_at) VALUES(?,?,?,?,?,?)",
              (uid, ttype, delta, unit, note, int(time.time())))
    return True


def notify(c, uid, text):
    c.execute("INSERT INTO notifications(user_id,text,created_at) VALUES(?,?,?)", (uid, text, int(time.time())))
