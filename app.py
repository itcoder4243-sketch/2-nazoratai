"""NazoratAI: onlayn nazorat ishi tizimi. FastAPI + SQLite, yengil, bitta fayl.

Copyright (c) 2026 SoliyevNurbek (Nurbek Soliyev). Barcha huquqlar himoyalangan.
Ruxsatsiz nusxalash, tarqatish yoki tijoriy foydalanish taqiqlanadi (LICENSE ga qarang).
"""
import base64
import csv
import gzip
import hashlib
import hmac
import ipaddress
import io
import json
import os
import re
import secrets
import shutil
import queue
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Body, Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE = Path(__file__).parent


def _load_dotenv(path):
    """.env faylidan KEY=VALUE qatorlarini o`qiydi (mavjud muhit o`zgaruvchilarini bosmaydi)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(BASE / ".env")
DB_PATH = os.environ.get("NAZORAT_DB") or str(BASE / "data" / "nazorat.db")
# HTTPS (domen) orqali ishlaganda 1: sessiya cookie faqat shifrlangan ulanishda yuboriladi
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
# server (Railway) UTC da ishlaydi: sahifa, Excel va jadvalda O'zbekiston vaqti (yozgi vaqt yo'q, +5)
TZ = timezone(timedelta(hours=float(os.environ.get("APP_TZ_OFFSET", "5"))))
BACKUP_DIR = Path(DB_PATH).parent / "backups"
# Bitta saytda bir nechta ustoz: har biriga alohida baza fayli (asosiy + t_<nom>.db). O'quvchi, savol,
# sozlama va natijalar shu faylda; kirishda login/parol qaysi bazada to'g'ri kelsa, foydalanuvchi o'sha bazada ishlaydi.
TENANTS = {"": DB_PATH}
for _f in sorted(Path(DB_PATH).parent.glob("t_*.db")):
    if re.fullmatch(r"t_[a-z0-9]{2,30}\.db", _f.name):
        TENANTS[_f.stem[2:]] = str(_f)
BACKUP_KEEP = 7  # kunlik zaxiralardan nechtasi saqlanadi (siqilgan, har bazaga)
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Nazorat ishi", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
app.add_middleware(GZipMiddleware, minimum_size=1200)  # tunnel/internet orqali sahifalar 5-10 barobar kichik


class StaticCache:
    """css fayllar ?v=N bilan versiyalangan: brauzer har sahifada qayta so`ramaydi.
    Toza ASGI (BaseHTTPMiddleware har so`rovga sezilarli kechikish qo`shadi)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/static/"):
            return await self.app(scope, receive, send)

        async def send2(msg):
            if msg["type"] == "http.response.start":
                msg["headers"] = list(msg.get("headers", [])) + [(b"cache-control", b"public, max-age=86400")]
            await send(msg)
        await self.app(scope, receive, send2)


app.add_middleware(StaticCache)

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SEC_HEADERS = [(b"x-frame-options", b"DENY"), (b"x-content-type-options", b"nosniff"),
               (b"referrer-policy", b"same-origin"), (b"content-security-policy", CSP.encode()),
               (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
               (b"cross-origin-opener-policy", b"same-origin")]
if COOKIE_SECURE:  # faqat HTTPS orqali ishlaganda
    SEC_HEADERS.append((b"strict-transport-security", b"max-age=31536000"))


def body_limit(path):
    """So'rov tanasining eng katta hajmi (bayt): javob saqlash ~100 KB, savol/talaba ro'yxati yuklash ~1 MB."""
    if path in ("/login", "/register", "/admin/login"):
        return 16 * 1024
    if path.startswith("/api/"):
        return 256 * 1024
    return 2 * 1024 * 1024


class Security:
    """Xavfsizlik sarlavhalari, so'rov hajmi cheklovi va texnik *.up.railway.app domenidan asosiy domenga yo'naltirish."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        hdrs = dict(scope.get("headers") or [])
        host = hdrs.get(b"host", b"").decode("latin-1").split(":")[0]
        canon = os.environ.get("CANONICAL_HOST")
        if canon and host.endswith(".up.railway.app"):
            q = scope.get("query_string", b"").decode("latin-1")
            await Response(status_code=308, headers={"location": f"https://{canon}{path}" + (f"?{q}" if q else "")})(scope, receive, send)
            return
        method = scope.get("method", "GET")
        if method not in ("GET", "HEAD", "OPTIONS") and cross_origin(hdrs, host):
            # SameSite=lax *.kodx.uz subdomenlaridan kelgan formani to'smaydi: manba shu sayt bo'lishi shart
            await Response("Boshqa saytdan yuborilgan so'rov rad etildi", status_code=403)(scope, receive, send)
            return
        head = method == "HEAD"
        if head:  # monitorlar va qidiruv tizimlari: GET javobining sarlavhalari, tanasiz
            scope = dict(scope, method="GET")
        limit = body_limit(path)
        try:
            clen = int(hdrs.get(b"content-length", b"0") or 0)
        except ValueError:
            clen = limit + 1
        if clen > limit:
            await Response("So'rov juda katta", status_code=413, headers={"connection": "close"})(scope, receive, send)
            return
        got = 0

        async def receive2():  # Content-Length ko'rsatilmagan (chunked) so'rovlar uchun ham
            nonlocal got
            msg = await receive()
            if msg["type"] == "http.request":
                got += len(msg.get("body", b""))
                if got > limit:
                    raise TooLarge()
            return msg

        started = False

        async def send2(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                h = list(msg.get("headers", []))
                names = {k.lower() for k, _ in h}
                h += [x for x in SEC_HEADERS if x[0] not in names]
                if not path.startswith("/static/") and b"cache-control" not in names:
                    h.append((b"cache-control", b"no-store"))  # umumiy kompyuterda parol/natija keshda qolmasin
                msg["headers"] = h
            elif head and msg["type"] == "http.response.body":
                msg = dict(msg, body=b"")
            await send(msg)
        try:
            await self.app(scope, receive2, send2)
        except TooLarge:
            if not started:
                await Response("So'rov juda katta", status_code=413, headers={"connection": "close"})(scope, receive, send)


class TooLarge(Exception):
    pass


def cross_origin(hdrs, host):
    """Brauzer aytgan manba boshqa sayt bo'lsa True. Origin yo'q bo'lsa (eski brauzer, curl, testlar) Sec-Fetch-Site'ga qaraladi."""
    o = hdrs.get(b"origin", b"").decode("latin-1").strip()
    if o and o != "null":
        return urlparse(o).hostname != host
    return hdrs.get(b"sec-fetch-site", b"").decode("latin-1") in ("cross-site", "same-site")


app.add_middleware(Security)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, role TEXT NOT NULL, name TEXT NOT NULL,
  login TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, pw_hash TEXT NOT NULL, pw_plain TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created INTEGER);
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY, text TEXT NOT NULL, used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE NOT NULL, started_at INTEGER, deadline INTEGER,
  submitted_at INTEGER, total REAL, comment TEXT, graded INTEGER DEFAULT 0, graded_at INTEGER);
CREATE TABLE IF NOT EXISTS attempt_q(
  id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL, question_id INTEGER NOT NULL, pos INTEGER,
  answer TEXT DEFAULT '', score REAL, comment TEXT);
CREATE TABLE IF NOT EXISTS violations(id INTEGER PRIMARY KEY, attempt_id INTEGER, ts INTEGER, kind TEXT);
"""
DEFAULTS = {"duration_min": "60", "q_count": "5", "max_per_q": "20", "penalty_points": "10", "max_strikes": "3",
            # natijalar ustoz e'lon qilgandan keyin ko'rinadi; imtihon oynasi: 0 = cheklovsiz (unix vaqt)
            "results_published": "0", "open_at": "0", "close_at": "0",
            # ustoz imtihonni to'xtatgan vaqt (0 = to'xtatilmagan)
            "stopped_at": "0"}
# oynadan chiqish/skrinshot urinishlari jarima oladi; nusxa olish urinishlari faqat jurnalga yoziladi
PENALTY_KINDS = {"tab_hidden", "window_blur", "exit_fullscreen", "printscreen", "screenshot_key", "print"}
STRIKE_GAP = 5  # soniya: bitta chiqish bir necha hodisa bersa, bitta jarima
# halollik belgilari: jarima emas, ustozga ko'rsatiladi (internet uzilishi ham shunday ko'rinishi mumkin)
FLAG_KINDS = {"no_signal": "Signal kelmadi", "hidden_unreported": "Yashirin, lekin chiqish xabari kelmadi",
              "fast_text": "Juda tez paydo bo'lgan matn",
              "relogin": "Imtihon paytida qayta kirildi (oldingi sessiya yopildi)"}
SIGNAL_GAP = 45      # soniya: sahifadan shuncha vaqt signal kelmasa belgilanadi (normal: har 10 s)
FAST_MIN, FAST_RATE = 200, 12  # shuncha belgidan ko'p va soniyasiga shundan tez paydo bo'lsa (inson yozishi ~1-6 belgi/s)
FLAG_SQL = ",".join(f"'{k}'" for k in FLAG_KINDS)
SIM_MIN, SIM_FLAG = 80, 0.6  # o'xshashlik: shundan uzun javoblar solishtiriladi, shundan yuqorisi belgilanadi
KIND_LABELS = {"tab_hidden": "Boshqa oyna/ilovaga o'tdi", "window_blur": "Oynadan chiqdi", "exit_fullscreen": "To'liq ekrandan chiqdi",
               "printscreen": "Skrinshot tugmasi", "screenshot_key": "Skrinshot tugmalari", "print": "Chop etishga urindi",
               "copy": "Nusxa olishga urindi", "cut": "Kesishga urindi", "paste": "Qo'yishga urindi", "paste_big": "Katta matn qo'yildi",
               "drop": "Matn sudrab tashlandi", "contextmenu": "Kontekst menyu", **FLAG_KINDS}


class TConn(sqlite3.Connection):
    tenant = ""  # qaysi ustoz bazasi (TENANTS kaliti)


def connect(tenant="", create=False):
    """Ustoz bazasiga ulanish. Mavjud ustoz bazasi faqat "rw" rejimida ochiladi: fayl o'chirilgan bo'lsa,
    o'rniga bo'sh fayl yaratilmaydi (xato chiqadi)."""
    path = TENANTS[tenant]
    if tenant and not create:
        path = Path(path).resolve().as_uri() + "?mode=rw"
    conn = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False, factory=TConn, uri=bool(tenant and not create))
    conn.tenant = tenant
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")  # WAL bilan xavfsiz; har yozuvda diskni kutmaydi (HDD da juda muhim)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-8000")
    # checkpoint (WAL -> asosiy fayl, diskka fsync) so`rov ichida emas, fon oqimida bajariladi
    conn.execute("PRAGMA wal_autocheckpoint=0")
    return conn


_pools = {t: queue.LifoQueue() for t in TENANTS}


_scan = {"t": 0.0}


def refresh_tenants(force=False):
    """Boshqa worker (super admin paneli) yaratgan yangi ustoz bazalarini qayta ishga tushirmasdan topadi."""
    if not force and time.time() - _scan["t"] < 3:
        return
    _scan["t"] = time.time()
    for f in sorted(Path(DB_PATH).parent.glob("t_*.db")):
        k = f.stem[2:]
        if k not in TENANTS and re.fullmatch(r"t_[a-z0-9]{2,30}\.db", f.name):
            _pools.setdefault(k, queue.LifoQueue())
            TENANTS[k] = str(f)
    for k in [k for k, v in TENANTS.items() if k and not os.path.exists(v)]:  # boshqa worker o'chirgan baza
        TENANTS.pop(k, None)
        _pools.pop(k, None)


def live(t):
    """Baza hali bormi (boshqa worker uni o'chirgan bo'lishi mumkin: ro'yxat hali yangilanmagan)."""
    return t in TENANTS and (not t or os.path.exists(TENANTS[t]))


def tenant_of(request):
    t = request.cookies.get("db", "")
    if t and not live(t):
        refresh_tenants(force=True)
    return t if live(t) else ""


def checkpointer():
    """Fon oqimi: har 2 soniyada PASSIVE checkpoint. Yozuvchilarni bloklamaydi, so`rovlar diskni kutmaydi."""
    conns = {}
    while True:
        time.sleep(2)
        for t, p in list(TENANTS.items()):
            if os.path.basename(p).startswith("new_"):  # hali yaratilayotgan baza (nomi o'zgarishi kerak)
                continue
            try:
                if t not in conns:
                    conns[t] = connect(t)  # o'chirilgan baza qayta yaratilmaydi
                conns[t].execute("PRAGMA wal_checkpoint(PASSIVE)")
            except Exception:
                conns.pop(t, None)


def init_db():
    for t in TENANTS:
        migrate(t)
    platform_init()
    threading.Thread(target=checkpointer, daemon=True).start()
    threading.Thread(target=backup_loop, daemon=True).start()


def new_key():
    refresh_tenants(force=True)
    key = "u" + secrets.token_hex(4)
    while key in TENANTS or (Path(DB_PATH).parent / f"t_{key}.db").exists():
        key = "u" + secrets.token_hex(4)
    return key


def build_tenant(key, fill):
    """Yangi baza (t_<key>.db): `fill(conn)` to'ldiradi. Fayl to'liq tayyor bo'lgach o'z nomini oladi:
    boshqa worker'lar uni yarim tayyor holda ko'rmaydi."""
    refresh_tenants(force=True)
    assert re.fullmatch(r"[a-z0-9]{2,30}", key) and key not in TENANTS
    final = Path(DB_PATH).parent / f"t_{key}.db"
    assert not final.exists()
    tmp = Path(DB_PATH).parent / f"new_{key}.db"
    TENANTS[key] = str(tmp)
    _pools[key] = queue.LifoQueue()
    try:
        migrate(key)
        conn = connect(key)
        try:
            fill(conn)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        os.replace(tmp, final)
    except Exception:
        TENANTS.pop(key, None)
        for f in (tmp, Path(f"{tmp}-wal"), Path(f"{tmp}-shm")):
            f.unlink(missing_ok=True)
        raise
    TENANTS[key] = str(final)


def add_tenant(key, teacher_login, teacher_pw, teacher_name="Ustoz"):
    """Yangi ustoz uchun alohida baza."""
    build_tenant(key, lambda c: add_user(c, "teacher", teacher_name, teacher_login, teacher_pw, keep_plain=False))


def add_linked_tenant(key, grp, title, src=""):
    """Shu ustozning yangi nazorat ishi (alohida baza): ustoz va `grp` guruh talabalari xuddi shu login va parollar
    bilan nusxalanadi, shuning uchun bir marta kirib ikkala ishga o'tadi. Natija: nusxalangan talabalar soni."""
    assert re.fullmatch(r"[a-z0-9]{2,30}", key) and key not in TENANTS
    TENANTS[key] = str(Path(DB_PATH).parent / f"t_{key}.db")
    _pools[key] = queue.LifoQueue()
    migrate(key)
    s, d = connect(src), connect(key)
    try:
        d.execute("BEGIN IMMEDIATE")
        n = 0
        for r in s.execute("SELECT * FROM users WHERE role='teacher' OR (role='student' AND grp=?) ORDER BY id", (grp,)):
            d.execute("INSERT INTO users(role,name,login,salt,pw_hash,pw_plain,grp) VALUES(?,?,?,?,?,?,?)",
                      (r["role"], r["name"], r["login"], r["salt"], r["pw_hash"], r["pw_plain"], r["grp"]))
            n += r["role"] == "student"
        for k in ("duration_min", "max_per_q", "penalty_points", "max_strikes"):  # baholash qoidalari bir xil
            d.execute("UPDATE settings SET value=? WHERE key=?", (str(setting(s, k)), k))
        d.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exam_title',?)", (title,))
        d.execute("COMMIT")
        return n
    finally:
        s.close()
        d.close()


# ---------------- platforma: ustoz akkauntlari, oylik obuna va chegaralar ----------------
# Har ustoz akkaunti bir yoki bir nechta bazaga (fanga) ega. Chegara 0 = cheklovsiz, expires_at 0 = muddatsiz:
# platformadan oldin bor bo'lgan ustozlar shunday ro'yxatga olinadi va hech narsa o'zgarmaydi.
PLATFORM_DB = str(Path(DB_PATH).parent / "platform.db")
PLATFORM_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT, subject TEXT, note TEXT,
  max_students INTEGER DEFAULT 0, max_subjects INTEGER DEFAULT 0, expires_at INTEGER DEFAULT 0,
  blocked INTEGER DEFAULT 0, source TEXT DEFAULT 'admin', created INTEGER);
CREATE TABLE IF NOT EXISTS tenants(key TEXT PRIMARY KEY, account_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, ts INTEGER, action TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS admin_sessions(token TEXT PRIMARY KEY, created INTEGER);
CREATE INDEX IF NOT EXISTS ix_tenants_acc ON tenants(account_id);
CREATE TABLE IF NOT EXISTS signups(ip TEXT, ts INTEGER, ok INTEGER, account_id INTEGER);
CREATE TABLE IF NOT EXISTS psettings(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS ix_signups ON signups(ip, ts);
CREATE TABLE IF NOT EXISTS admin_log(id INTEGER PRIMARY KEY, ts INTEGER, ip TEXT, action TEXT, info TEXT);
CREATE INDEX IF NOT EXISTS ix_admin_log ON admin_log(ts);
"""
DAY = 86400


def pconn():
    c = sqlite3.connect(PLATFORM_DB, timeout=15, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA synchronous=NORMAL")
    return c


def teacher_of(tenant):
    c = pooled(tenant)
    try:
        return c.execute("SELECT * FROM users WHERE role='teacher' ORDER BY id LIMIT 1").fetchone()
    finally:
        unpool(c)


def platform_init():
    """Ro'yxatda yo'q bazalarni akkauntga biriktiradi. Ustozi boshqa bazadagi ustozning nusxasi bo'lsa (bog'langan
    nazorat ishi), o'sha akkauntga qo'shiladi; aks holda yangi, cheklovsiz va muddatsiz akkaunt."""
    c = pconn()
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(PLATFORM_SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        known = {r["key"]: r["account_id"] for r in c.execute("SELECT key, account_id FROM tenants")}
        for t in list(TENANTS):
            if t in known:
                continue
            tr, acc = teacher_of(t), None
            if tr:
                for k, a in known.items():
                    kt = teacher_of(k) if k in TENANTS else None
                    if kt and (kt["login"], kt["salt"], kt["pw_hash"]) == (tr["login"], tr["salt"], tr["pw_hash"]):
                        acc = a
                        break
            if acc is None:
                c2 = pooled(t)
                try:
                    subj = setting_s(c2, "exam_title", "")
                finally:
                    unpool(c2)
                acc = c.execute("INSERT INTO accounts(name, subject, source, created) VALUES(?,?,'mavjud',?)",
                                (tr["name"] if tr else "Ustoz", subj, int(time.time()))).lastrowid
            c.execute("INSERT INTO tenants(key, account_id) VALUES(?,?)", (t, acc))
            known[t] = acc
        c.execute("COMMIT")
    except Exception:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise
    finally:
        c.close()


_acct = {}


def drop_account(keys=None):
    for k in (keys if keys is not None else list(_acct)):
        _acct.pop(k, None)


def sub_info(r, keys):
    now = time.time()
    if not r:  # ro'yxatda yo'q (masalan sinov bazasi): cheklovsiz
        return {"id": None, "name": "", "active": True, "reason": None, "expires_at": 0, "days_left": None,
                "max_students": 0, "max_subjects": 0, "keys": keys, "blocked": 0}
    exp = r["expires_at"] or 0
    reason = "blocked" if r["blocked"] else "expired" if exp and now >= exp else None
    return {**dict(r), "active": reason is None, "reason": reason,
            "days_left": max(0, -int(-(exp - now) // DAY)) if exp else None, "keys": keys}


def account(tenant):
    """Shu baza egasining akkaunti va obuna holati (har worker'da 5 soniya xotirada)."""
    c = _acct.get(tenant)
    if c and time.time() - c[0] < 5:
        return c[1]
    p = pconn()
    try:
        r = p.execute("SELECT a.* FROM tenants t JOIN accounts a ON a.id=t.account_id WHERE t.key=?", (tenant,)).fetchone()
        keys = [x[0] for x in p.execute("SELECT key FROM tenants WHERE account_id=? ORDER BY key", (r["id"],))] if r else [tenant]
    finally:
        p.close()
    d = sub_info(r, keys)
    _acct[tenant] = (time.time(), d)
    return d


def students_used(keys):
    """Akkauntdagi o'quvchilar soni (bog'langan fanlardagi nusxalar bitta odam sanaladi)."""
    logins = set()
    for k in keys:
        if live(k):
            c = pooled(k)
            try:
                logins |= {r[0] for r in c.execute("SELECT login FROM users WHERE role='student'")}
            finally:
                unpool(c)
    return len(logins)


def login_taken(login, skip=None):
    """Login biror ustoz bazasida bormi (skip = (baza, id): o'zini hisobga olmaslik). Loginlar platforma bo'yicha
    yagona bo'lsa, kirishda kim ekanligi parolga qarab taxmin qilinmaydi."""
    refresh_tenants()
    for t in [t for t in TENANTS if live(t)]:
        c = pooled(t)
        try:
            r = c.execute("SELECT id FROM users WHERE login=?", (login,)).fetchone()
        finally:
            unpool(c)
        if r and (t, r["id"]) != skip:
            return True
    return False


def gen_teacher_pw(name):
    """Ustoz paroli: o'qish oson, lekin taxmin qilib bo'lmaydi (masalan Karim-hwtp-482)."""
    w = (slug(name.split()[0]) if name.split() else "")[:6].capitalize() or "Ustoz"
    return f"{w}-{''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz') for _ in range(4))}-{secrets.randbelow(900) + 100}"


def migrate(tenant=""):
    conn = connect(tenant, create=True)
    conn.execute("PRAGMA journal_mode=WAL")  # bir marta: bazaga yoziladi va saqlanib qoladi
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.executescript(SCHEMA)
    for ddl in ("ALTER TABLE violations ADD COLUMN penalty INTEGER DEFAULT 0",
                "ALTER TABLE attempts ADD COLUMN disq INTEGER DEFAULT 0",
                "ALTER TABLE attempts ADD COLUMN deduct REAL DEFAULT 0",
                "ALTER TABLE users ADD COLUMN grp TEXT",
                "CREATE TABLE IF NOT EXISTS assigned(user_id INTEGER NOT NULL, question_id INTEGER NOT NULL, pos INTEGER NOT NULL, PRIMARY KEY(user_id, question_id))",
                # qayta topshirish: keyingi urinishdan ayriladigan chegirma va eski urinishlar tarixi
                "ALTER TABLE users ADD COLUMN carry REAL DEFAULT 0",
                "ALTER TABLE users ADD COLUMN retakes INTEGER DEFAULT 0",
                "ALTER TABLE attempts ADD COLUMN carry REAL DEFAULT 0",
                "ALTER TABLE attempts ADD COLUMN try_no INTEGER DEFAULT 1",
                "CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, ts INTEGER, carry REAL, data TEXT)",
                # imtihon to'xtatilganda yozilayotgan ish qabul qilinmaydi; ustoz qayta ruxsat bersa, talaba yopiq vaqtda ham boshlaydi
                "ALTER TABLE attempts ADD COLUMN rejected INTEGER DEFAULT 0",
                "ALTER TABLE users ADD COLUMN reopen INTEGER DEFAULT 0",
                # noto'g'ri kirishlar jurnali: barcha worker'lar uchun umumiy (login+IP va IP bo'yicha cheklov)
                "CREATE TABLE IF NOT EXISTS login_fails(k TEXT NOT NULL, ts INTEGER NOT NULL)",
                "CREATE INDEX IF NOT EXISTS ix_fails ON login_fails(k, ts)",
                "CREATE INDEX IF NOT EXISTS ix_sess_created ON sessions(created)",
                # halollik: buzilish ikkinchi kanal (saqlash) orqali ham keladi (cid = takrorlanmasin), server signalni kuzatadi,
                # javoblar yozilish tarixi (snaps) saqlanadi
                "ALTER TABLE violations ADD COLUMN cid TEXT",
                "ALTER TABLE violations ADD COLUMN info TEXT",
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_viol_cid ON violations(attempt_id, cid) WHERE cid IS NOT NULL",
                "ALTER TABLE attempts ADD COLUMN last_seen INTEGER",
                # mavzular: har talabaga har mavzudan bittadan savol (mavzusiz bazada eski tartib)
                "ALTER TABLE questions ADD COLUMN topic TEXT",
                # test savollari: variantlar (JSON), to'g'ri javob indeksi; har talabaga variantlar o'z tartibida
                "ALTER TABLE questions ADD COLUMN qtype TEXT DEFAULT 'text'",
                "ALTER TABLE questions ADD COLUMN options TEXT",
                "ALTER TABLE questions ADD COLUMN correct INTEGER",
                "ALTER TABLE attempt_q ADD COLUMN opt_order TEXT",
                "CREATE TABLE IF NOT EXISTS snaps(attempt_id INTEGER NOT NULL, ts INTEGER NOT NULL, chars INTEGER NOT NULL)",
                "CREATE INDEX IF NOT EXISTS ix_snaps ON snaps(attempt_id, ts)",
                # indekslar: har saqlash/panel so`rovi butun jadvalni ko`rib chiqmasligi uchun
                "CREATE INDEX IF NOT EXISTS ix_aq_attempt ON attempt_q(attempt_id)",
                "CREATE INDEX IF NOT EXISTS ix_aq_question ON attempt_q(question_id)",
                "CREATE INDEX IF NOT EXISTS ix_viol_attempt ON violations(attempt_id, penalty, ts)",
                "CREATE INDEX IF NOT EXISTS ix_assigned_q ON assigned(question_id)",
                "CREATE INDEX IF NOT EXISTS ix_hist_user ON history(user_id)",
                "CREATE INDEX IF NOT EXISTS ix_sess_user ON sessions(user_id)",
                "CREATE INDEX IF NOT EXISTS ix_att_sub ON attempts(submitted_at)",
                "CREATE INDEX IF NOT EXISTS ix_att_start ON attempts(started_at)"):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    for k, v in DEFAULTS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    if not tenant and not conn.execute("SELECT 1 FROM users WHERE role='teacher'").fetchone():
        pw = os.environ.get("TEACHER_PASSWORD") or secrets.token_urlsafe(8)
        add_user(conn, "teacher", "Ustoz", "ustoz", pw, keep_plain=False)
        if not os.environ.get("TEACHER_PASSWORD"):
            print(f"\n[!] Ustoz paroli yaratildi: login=ustoz parol={pw}\n")
    # eski bazalar: ochiq saqlangan o'quvchi parollari shifrlanadi (bir martalik)
    for r in conn.execute("SELECT id, pw_plain FROM users WHERE pw_plain IS NOT NULL AND pw_plain NOT LIKE 'enc1:%'").fetchall():
        conn.execute("UPDATE users SET pw_plain=? WHERE id=?", (seal_pw(r["pw_plain"]), r["id"]))
    conn.execute("ANALYZE")
    conn.close()


PBKDF2_ITERS = 10_000  # 100k bu kompyuterda ~200 ms/kirish edi: 200 kishi bir vaqtda kirsa 20+ soniya kutadi


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), PBKDF2_ITERS).hex()


DUMMY_SALT = secrets.token_hex(16)  # mavjud bo'lmagan login uchun ham xesh hisoblanadi: javob vaqti bir xil


def _pw_key():
    """O'quvchi parollarini shifrlash kaliti: PW_KEY muhit o'zgaruvchisi yoki baza yonidagi .pw_key fayli.
    Zaxira (.db) fayli kalitsiz qo'lga tushsa, parollar o'qilmaydi."""
    if os.environ.get("PW_KEY"):
        return hashlib.sha256(os.environ["PW_KEY"].encode()).digest()
    p = Path(DB_PATH).parent / ".pw_key"
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_hex(32).encode())
        os.close(fd)
    except FileExistsError:
        pass
    for _ in range(50):  # boshqa worker endigina yaratayotgan bo'lsa
        v = p.read_text().strip()
        if len(v) == 64:
            return bytes.fromhex(v)
        time.sleep(0.05)
    raise RuntimeError(".pw_key fayli buzilgan")


_PWK = _pw_key()


def _stream(nonce, n):
    out = b""
    for i in range(0, n, 32):
        out += hmac.new(_PWK, b"s" + nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
    return out[:n]


def seal_pw(pw):
    """Parolni shifrlaydi (HMAC-SHA256 oqimi + yaxlitlik belgisi)."""
    if pw is None:
        return None
    data, nonce = pw.encode(), secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _stream(nonce, len(data))))
    tag = hmac.new(_PWK, b"t" + nonce + ct, hashlib.sha256).digest()[:16]
    return "enc1:" + base64.urlsafe_b64encode(nonce + tag + ct).decode()


def reveal_pw(v):
    if not v or not v.startswith("enc1:"):
        return v
    try:
        raw = base64.urlsafe_b64decode(v[5:])
        nonce, tag, ct = raw[:16], raw[16:32], raw[32:]
        if not hmac.compare_digest(tag, hmac.new(_PWK, b"t" + nonce + ct, hashlib.sha256).digest()[:16]):
            return None
        return bytes(a ^ b for a, b in zip(ct, _stream(nonce, len(ct)))).decode()
    except Exception:
        return None


def add_user(conn, role, name, login, pw, keep_plain=True):
    salt = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO users(role,name,login,salt,pw_hash,pw_plain) VALUES(?,?,?,?,?,?)",
        (role, name, login, salt, hash_pw(pw, salt), seal_pw(pw) if keep_plain else None),
    )


def pooled(tenant):
    try:
        return _pools[tenant].get_nowait()
    except queue.Empty:
        return connect(tenant)


def unpool(conn):
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if _pools[conn.tenant].qsize() < 64:
            _pools[conn.tenant].put(conn)
        else:
            conn.close()
    except sqlite3.Error:
        conn.close()


def get_db(request: Request):
    # ulanishlar qayta ishlatiladi (har so`rovda yangi ulanish + PRAGMA ochilmaydi); baza = foydalanuvchining ustozi
    conn = pooled(tenant_of(request))
    try:
        yield conn
    finally:
        unpool(conn)


_settings = {}


def drop_settings(conn):
    _settings.pop(conn.tenant, None)


def _all_settings(conn):
    # sozlamalar har so`rovda 5-10 marta o`qiladi: xotirada 2 soniya saqlanadi (har worker o`zida), o`zgartirilganda darhol yangilanadi
    c = _settings.get(conn.tenant)
    if not c or time.time() - c["t"] > 2:
        c = _settings[conn.tenant] = {"t": time.time(), "v": {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}}
    return c["v"]


def setting(conn, key):
    v = _all_settings(conn).get(key)
    return int(v) if v not in (None, "") else int(DEFAULTS[key])


def setting_s(conn, key, default=""):
    return _all_settings(conn).get(key) or default


def login_page(request, conn, error=None):
    if len(TENANTS) > 1:  # platforma: reklama sahifasi, kirish oynasi birinchi ekranda
        return render(request, "landing.html", error=error, signup=SIGNUP_ON, site=site_cfg(), stats=platform_stats())
    return render(request, "login.html", error=error, title=setting_s(conn, "exam_title", "Nazorat ishi"), signup=SIGNUP_ON,
                  minutes=setting(conn, "duration_min"), q_count=setting(conn, "q_count"),
                  penalty=setting(conn, "penalty_points"), max_strikes=setting(conn, "max_strikes"))


class Redir(Exception):
    pass


@app.exception_handler(Redir)
async def _redir(request, exc):
    return RedirectResponse("/", status_code=303)


SESSION_TTL = 12 * 3600  # cookie bilan bir xil: muddati o'tgan token serverda ham ishlamaydi


def current_user(request, conn):
    tok = request.cookies.get("sid")
    if not tok:
        return None
    return conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.created>?",
        (tok, int(time.time()) - SESSION_TTL)).fetchone()


class SubRedir(Exception):
    pass


@app.exception_handler(SubRedir)
async def _sub_redir(request, exc):
    return RedirectResponse("/t/obuna", status_code=303)


# obuna tugagan yoki bloklangan ustoz faqat shu sahifalarni ochadi: holat va o'z ma'lumotini yuklab olish
SUB_FREE = {"/t/obuna", "/t/export.xlsx", "/t/export.csv", "/t/students.csv", "/t/students.xlsx", "/t/cards"}


def require(role):
    def dep(request: Request, conn=Depends(get_db)):
        u = current_user(request, conn)
        if not u or u["role"] != role:
            raise Redir()
        if role == "teacher" and request.url.path not in SUB_FREE and not account(conn.tenant)["active"]:
            raise SubRedir()
        return u

    return dep


import starlette

_NEW_TR = tuple(int(x) for x in starlette.__version__.split(".")[:2]) >= (0, 29)


def nav_todo(tenant=""):
    conn = pooled(tenant)
    try:
        auto_grade(conn)
        return conn.execute("SELECT COUNT(*) FROM attempts WHERE graded=0 AND rejected=0 AND "
                            "(submitted_at IS NOT NULL OR deadline < ?)", (int(time.time()),)).fetchone()[0]
    finally:
        unpool(conn)


def render(request, name, **ctx):
    u = ctx.get("user")
    if u is not None and u["role"] == "teacher" and "nav_todo" not in ctx:
        ctx["nav_todo"] = nav_todo(tenant_of(request))
        ctx["exams"] = exam_menu(tenant_of(request), u)
        ctx["sub"] = account(tenant_of(request))
    # Starlette >=0.29: (request, name, ctx); eski versiya (Windows 8.1 uchun): (name, ctx+request)
    if _NEW_TR:
        return templates.TemplateResponse(request, name, ctx)
    ctx["request"] = request
    return templates.TemplateResponse(name, ctx)


def grade_of(total, max_total):
    if not max_total:
        return "-"
    p = total / max_total * 100
    return 5 if p >= 86 else 4 if p >= 71 else 3 if p >= 56 else 2


templates.env.globals["grade_of"] = grade_of
templates.env.globals["year"] = lambda: datetime.now(TZ).year
def fmt_ts(t, f="%d.%m %H:%M"):
    return datetime.fromtimestamp(t, TZ).strftime(f) if t else "-"


def parse_local(v):
    """<input type=datetime-local> qiymati (Toshkent vaqti) -> unix vaqt; bo'sh bo'lsa 0."""
    v = (v or "").strip()
    if not v:
        return 0
    return int(datetime.strptime(v[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=TZ).timestamp())


templates.env.filters["dt"] = lambda t: fmt_ts(t)
templates.env.filters["tm"] = lambda t: fmt_ts(t, "%H:%M")
templates.env.filters["dtl"] = lambda t: fmt_ts(t, "%Y-%m-%dT%H:%M") if t else ""
templates.env.filters["dtf"] = lambda t: fmt_ts(t, "%d.%m.%Y %H:%M")
templates.env.filters["pw"] = lambda v: reveal_pw(v) or ""
templates.env.filters["num"] =lambda x: ("%g" % round(x or 0, 1))


def back(url, msg=None):
    # xabar so'rov qismiga, "#bo'lim" esa oxiriga: /t/settings?msg=...#window
    path, _, frag = url.partition("#")
    if msg:
        path += ("&" if "?" in path else "?") + "msg=" + quote(msg)
    return RedirectResponse(path + ("#" + frag if frag else ""), status_code=303)


def slug(s):
    for ch in "‘’ʻʼ'`":
        s = s.replace(ch, "")
    s = s.replace("Ǵ", "G").replace("ǵ", "g")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "".join(c for c in s.lower() if c.isalnum())


def gen_pw(name):
    parts = name.split()
    first = slug(parts[1]) if len(parts) > 1 else slug(parts[0]) if parts else ""
    return f"{first or 'talaba'}{secrets.randbelow(900) + 100}"


TOPIC_RE = re.compile(r"^\s*(\d+)\s*-\s*mavzu\s*[.:]", re.I)


def topics_of(conn):
    """Bazadagi mavzular tartib bilan ("1-mavzu. ...", "2-mavzu. ..."); mavzu yo'q bo'lsa bo'sh."""
    ts = [r["topic"] for r in conn.execute("SELECT DISTINCT topic FROM questions WHERE topic IS NOT NULL AND topic<>''")]
    return sorted(ts, key=lambda t: (int(TOPIC_RE.match(t).group(1)) if TOPIC_RE.match(t) else 999, t))


def pick_questions(conn, n, avoid=(), hard=(), topic=None):
    """Eng kam ishlatilgan savollardan n ta: avval `avoid` va `hard` dan tashqari, yetmasa `avoid` dan ham.
    Mavzular bo'lsa: har mavzudan bittadan, avval `hard` da hali yo'q mavzulardan (savol tartibi = mavzu tartibi)."""
    ts = [topic] if topic else topics_of(conn)
    if ts:
        have = set(hard)
        got = {r["topic"] for r in conn.execute(
            f"SELECT topic FROM questions WHERE id IN ({','.join('?' * len(have))})", tuple(have))} if have else set()
        order = [t for t in ts if t not in got] + [t for t in ts if t in got]
        out = []
        while len(out) < n and order:
            for t in order:
                if len(out) >= n:
                    break
                for excl in (set(avoid) | have | set(out), have | set(out)):
                    cond = f" AND id NOT IN ({','.join('?' * len(excl))})" if excl else ""
                    r = conn.execute(f"SELECT id FROM questions WHERE topic=?{cond} ORDER BY used ASC, RANDOM() LIMIT 1",
                                     (t, *excl)).fetchone()
                    if r:
                        out.append(r["id"]); break
                else:
                    order = [x for x in order if x != t]
            if topic:
                break
        return out
    out = []
    for excl in (set(avoid) | set(hard), set(hard)):
        if len(out) >= n:
            break
        ex = excl | set(out)
        where = f"WHERE id NOT IN ({','.join('?' * len(ex))})" if ex else ""
        out += [r["id"] for r in conn.execute(
            f"SELECT id FROM questions {where} ORDER BY used ASC, RANDOM() LIMIT ?",
            (*ex, n - len(out)))]
    return out

# ---------------- test savollari (A/B/C/D): avtomatik baholanadi ----------------
LETTERS = "ABCDEF"


def _col(it, k):
    try:
        return it[k]
    except (IndexError, KeyError):
        return None


def mcq_view(it):
    """Test savoli talabaning ko'zi bilan: variantlar uning tartibida, qaysini tanlagani va qaysi to'g'ri."""
    opts = json.loads(_col(it, "options") or "[]")
    order = json.loads(_col(it, "opt_order") or "null") or list(range(len(opts)))
    ans = str(_col(it, "answer") or "")
    chosen = int(ans) if ans.isdigit() else None
    return [{"letter": LETTERS[i], "text": opts[o], "idx": o, "chosen": o == chosen, "correct": o == _col(it, "correct")}
            for i, o in enumerate(order) if o < len(opts)]


def is_mcq(it):
    return _col(it, "qtype") == "mcq"


def answer_text(it):
    """Javob matn ko'rinishida: yozma savolda o'zi, test savolida tanlangan variant ("B) ...")."""
    if not is_mcq(it):
        return _col(it, "answer") or ""
    ch = next((v for v in mcq_view(it) if v["chosen"]), None)
    return f"{ch['letter']}) {ch['text']}" if ch else ""


def add_question(conn, text, topic=None, options=None, correct=None):
    if options:
        conn.execute("INSERT INTO questions(text, topic, qtype, options, correct) VALUES(?,?,'mcq',?,?)",
                     (text[:2000], topic, json.dumps([o[:500] for o in options], ensure_ascii=False), correct))
    else:
        conn.execute("INSERT INTO questions(text, topic) VALUES(?,?)", (text[:2000], topic))


def auto_grade(conn, aid=None):
    """Yuborilgan ishlardagi test savollariga ball qo'yadi. Ishda faqat test savollari bo'lsa (chetlatilmagan),
    ish to'liq baholanadi: jarima va qayta topshirish chegirmasi ham hisobga olinadi. Yozma savollarni ustoz baholaydi."""
    where, args = ("a.id=? AND ", (aid,)) if aid else ("", ())
    ids = [r[0] for r in conn.execute(
        "SELECT DISTINCT a.id FROM attempts a JOIN attempt_q aq ON aq.attempt_id=a.id JOIN questions q ON q.id=aq.question_id "
        f"WHERE {where}a.submitted_at IS NOT NULL AND a.rejected=0 AND a.graded=0 AND q.qtype='mcq' AND aq.score IS NULL", args)]
    if not ids:
        return
    mx = setting(conn, "max_per_q")
    for i in ids:
        att = conn.execute("SELECT * FROM attempts WHERE id=?", (i,)).fetchone()
        rows = conn.execute("SELECT aq.id, aq.answer, aq.score, q.qtype, q.correct FROM attempt_q aq "
                            "JOIN questions q ON q.id=aq.question_id WHERE aq.attempt_id=?", (i,)).fetchall()
        total, only_mcq = 0.0, True
        for r in rows:
            if r["qtype"] == "mcq":
                sc = float(mx) if str(r["answer"] or "").isdigit() and int(r["answer"]) == r["correct"] else 0.0
                conn.execute("UPDATE attempt_q SET score=? WHERE id=?", (sc, r["id"]))
                total += sc
            else:
                only_mcq = False
        if only_mcq and not att["disq"]:
            deduct = calc_deduct(conn, att, strike_count(conn, i))
            conn.execute("UPDATE attempts SET total=?, deduct=?, graded=1, graded_at=? WHERE id=? AND graded=0",
                         (max(0.0, total - deduct - (att["carry"] or 0)), deduct, int(time.time()), i))


templates.env.globals["mcq_view"] = mcq_view
templates.env.globals["is_mcq"] = is_mcq
templates.env.globals["answer_text"] = answer_text


# ---------------- umumiy ----------------
FAIL_WINDOW = 300     # soniya
FAIL_PER_LOGIN = 8    # bitta IP dan bitta loginga: shundan keyin shu IP uchun 5 daqiqa blok
FAIL_PER_IP = 100     # bitta IP dan barcha loginlarga (sinf bitta Wi-Fi'da bo'lishi mumkin)


# Cloudflare manzillari (https://www.cloudflare.com/ips/): sayt Cloudflare orqali ishlaganda so'rov shulardan keladi
CF_NETS = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22", "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32",
    "2405:b500::/32", "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32")]


def client_ip(request):
    # Railway edge haqiqiy IP ni o'zi qo'yadi (mijoz yuborgan X-Forwarded-For almashtiriladi).
    # Cloudflare orqali kelganda u Cloudflare manzili bo'ladi: haqiqiy IP CF-Connecting-IP sarlavhasida.
    # Sarlavhaga faqat so'rov haqiqatan Cloudflare'dan kelganda ishoniladi (aks holda uni soxtalashtirish mumkin).
    ip = request.client.host if request.client else "?"
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        try:
            if any(ipaddress.ip_address(ip) in n for n in CF_NETS):
                return ipaddress.ip_address(cf.strip()).compressed
        except ValueError:
            pass
    return ip


def login_blocked(conn, ip, key):
    since = int(time.time()) - FAIL_WINDOW
    n_login = conn.execute("SELECT COUNT(*) FROM login_fails WHERE k=? AND ts>?", (f"{ip}|{key}", since)).fetchone()[0]
    n_ip = conn.execute("SELECT COUNT(*) FROM login_fails WHERE k=? AND ts>?", (f"{ip}|*", since)).fetchone()[0]
    return n_login >= FAIL_PER_LOGIN or n_ip >= FAIL_PER_IP


def login_failed(conn, ip, key):
    now = int(time.time())
    conn.executemany("INSERT INTO login_fails(k,ts) VALUES(?,?)", [(f"{ip}|{key}", now), (f"{ip}|*", now)])
    if secrets.randbelow(50) == 0:  # eski yozuvlar vaqti-vaqti bilan tozalanadi
        conn.execute("DELETE FROM login_fails WHERE ts<?", (now - 3600,))


def clear_fails(conn, key):
    conn.execute("DELETE FROM login_fails WHERE k LIKE ? ESCAPE '\\'",
                 ("%|" + key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"),))


@app.get("/")
def index(request: Request, conn=Depends(get_db)):
    u = current_user(request, conn)
    if u:
        return RedirectResponse("/t" if u["role"] == "teacher" else "/s/tests" if len(TENANTS) > 1 else "/s", status_code=303)
    return login_page(request, conn)


@app.post("/login")
def login(request: Request, login: str = Form(...), password: str = Form(...), conn=Depends(get_db)):
    # cheklov login+IP bo'yicha: begona odam noto'g'ri parol terib, haqiqiy egasini (boshqa IP dan) bloklay olmaydi
    ip = client_ip(request)
    now = time.time()
    key = login.strip().lower()[:80]
    main = pooled("") if conn.tenant else conn  # urinishlar cheklovi asosiy bazada (barcha ustozlar uchun bitta)
    try:
        if login_blocked(main, ip, key):
            alog("Kirish bloklandi", f"login: {key}", ip, dedup=300)
            return login_page(request, main, "Juda ko'p urinish. 5 daqiqadan keyin qayta urining.")
        u, tconn, tried = None, None, False
        refresh_tenants()
        for t in list(TENANTS):
            try:
                c = main if t == "" else pooled(t)
                r = c.execute("SELECT * FROM users WHERE login=?", (key,)).fetchone()
            except (sqlite3.Error, KeyError):  # endigina o'chirilgan baza: qolganlar ishlayveradi
                continue
            if r:
                tried = True
                if secrets.compare_digest(r["pw_hash"], hash_pw(password, r["salt"])):
                    u, tconn = r, c
                    break
            if c is not main:
                unpool(c)
        if not tried:
            hash_pw(password, DUMMY_SALT)  # login yo'q bo'lsa ham xesh: javob vaqti bir xil
        if not u:
            login_failed(main, ip, key)
            return login_page(request, main, "Login yoki parol noto'g'ri")
        main.execute("DELETE FROM login_fails WHERE k=?", (f"{ip}|{key}",))
        try:
            return start_session(tconn, u, now, "/s/tests" if u["role"] == "student" and len(TENANTS) > 1 else None, relog=True)
        finally:
            if tconn is not main:
                unpool(tconn)
    finally:
        if main is not conn:
            unpool(main)


def start_session(conn, u, now, dest=None, relog=False):
    tok = secrets.token_urlsafe(32)
    conn.execute("BEGIN IMMEDIATE")
    # imtihon ketayotganda yana login qilindi (boshqa qurilma yoki brauzer bo'lishi mumkin): ustozga belgi, jarima emas
    if relog and u["role"] == "student" and conn.execute(
            "SELECT 1 FROM sessions WHERE user_id=? AND created>=?", (u["id"], int(now) - SESSION_TTL)).fetchone():
        att = conn.execute("SELECT id FROM attempts WHERE user_id=? AND submitted_at IS NULL AND deadline>?",
                           (u["id"], int(now))).fetchone()
        if att:
            add_flag(conn, att["id"], int(now), "relogin", "oldingi qurilmadagi sessiya yopildi")
    conn.execute("DELETE FROM sessions WHERE user_id=? OR created<?", (u["id"], int(now) - SESSION_TTL))  # bitta qurilma
    conn.execute("INSERT INTO sessions(token,user_id,created) VALUES(?,?,?)", (tok, u["id"], int(now)))
    conn.execute("COMMIT")
    r = RedirectResponse(dest or ("/t" if u["role"] == "teacher" else "/s"), status_code=303)  # "/" orqali ortiqcha aylanmasiz
    r.set_cookie("sid", tok, httponly=True, samesite="lax", max_age=60 * 60 * 12, secure=COOKIE_SECURE)
    if conn.tenant:
        r.set_cookie("db", conn.tenant, httponly=True, samesite="lax", max_age=60 * 60 * 12, secure=COOKIE_SECURE)
    else:
        r.delete_cookie("db")
    return r


@app.get("/logout")
def logout_get():
    # chiqish faqat POST orqali (boshqa sayt havola/rasm bilan chiqarib yubora olmaydi)
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
def logout(request: Request, conn=Depends(get_db)):
    tok = request.cookies.get("sid")
    if tok:
        conn.execute("DELETE FROM sessions WHERE token=?", (tok,))
    r = RedirectResponse("/", status_code=303)
    r.delete_cookie("sid")
    r.delete_cookie("db")
    return r


# ---------------- bir odamning bir nechta nazorat ishi ----------------
# Ustoz o'quvchini (yoki o'zini) boshqa bazaga xuddi shu login, tuz va parol xeshi bilan nusxalasa, ular bog'lanadi:
# bir marta kirib, nazorat ishlari orasida o'tadi. Har bir ishning natijalari o'z bazasida, aralashmaydi.
def linked(conn, u):
    """[(baza, foydalanuvchi qatori)] TENANTS tartibida, joriy baza ham kiradi."""
    out = []
    for t in [t for t in TENANTS if live(t)]:
        if t == conn.tenant:
            out.append((t, u))
            continue
        c = pooled(t)
        try:
            r = c.execute("SELECT * FROM users WHERE login=? AND role=? AND salt=? AND pw_hash=?",
                          (u["login"], u["role"], u["salt"], u["pw_hash"])).fetchone()
        finally:
            unpool(c)
        if r:
            out.append((t, r))
    return out


def exam_title(t):
    c = pooled(t)
    try:
        return setting_s(c, "exam_title", "Nazorat ishi")
    finally:
        unpool(c)


def exam_card(t, r):
    """Talabaning shu bazadagi nazorat ishi holati (Testlar oynasi uchun)."""
    c = pooled(t)
    try:
        att = get_attempt(c, r["id"])
        if att and att["submitted_at"] is not None and not att["graded"]:
            auto_grade(c, att["id"])
            att = c.execute("SELECT * FROM attempts WHERE id=?", (att["id"],)).fetchone()
        d = {"key": t, "title": setting_s(c, "exam_title", "Nazorat ishi"), "q_count": setting(c, "q_count"),
             "minutes": setting(c, "duration_min"), "score": None}
        if not att:
            st = exam_window(c)["state"]
            d["state"], d["btn"] = (("stopped", "Ochish") if st == "off" else
                                    ("open", "Boshlash") if r["reopen"] or st == "open" else
                                    ("stopped", "Ochish") if st in ("stopped", "closed") else ("before", "Ochish"))
        elif att["submitted_at"] is None:
            d["state"], d["btn"] = "going", "Ishga qaytish"
        elif att["rejected"]:
            d["state"], d["btn"] = "rejected", "Ko'rish"
        elif att["disq"] and not att["graded"]:
            d["state"], d["btn"] = "disq", "Ko'rish"
        elif not att["graded"] or not setting(c, "results_published"):
            d["state"], d["btn"] = "sent", "Ko'rish"
        else:
            mx = setting(c, "max_per_q") * c.execute("SELECT COUNT(*) FROM attempt_q WHERE attempt_id=?", (att["id"],)).fetchone()[0]
            d["state"], d["btn"] = "graded", "Batafsil"
            d["score"], d["max"], d["grade"] = att["total"] or 0, mx, grade_of(att["total"] or 0, mx)
        return d
    finally:
        unpool(c)


def exam_menu(tenant, u):
    """Ustoz menyusi: bog'langan nazorat ishlari [(baza, nomi, joriymi)]; bitta bo'lsa bo'sh."""
    if len(TENANTS) < 2:
        return []
    c = pooled(tenant)
    try:
        ls = linked(c, u)
    finally:
        unpool(c)
    return [(t, exam_title(t), t == tenant) for t, _ in ls] if len(ls) > 1 else []


def switch_exam(request, conn, u, t):
    """Joriy sessiyani yopib, boshqa bazadagi o'sha odam nomidan yangi sessiya ochadi."""
    for key, r in linked(conn, u):
        if key == t and key != conn.tenant:
            conn.execute("DELETE FROM sessions WHERE token=?", (request.cookies.get("sid", ""),))
            c = pooled(t)
            try:
                return start_session(c, r, time.time())
            finally:
                unpool(c)
    return RedirectResponse("/t" if u["role"] == "teacher" else "/s", status_code=303)


@app.get("/s/tests")
def student_tests(request: Request, u=Depends(require("student")), conn=Depends(get_db)):
    ls = linked(conn, u)
    if len(ls) < 2:
        return RedirectResponse("/s", status_code=303)
    return render(request, "s_tests.html", user=u, cards=[exam_card(t, r) for t, r in ls])


@app.post("/s/go")
def student_go(request: Request, u=Depends(require("student")), conn=Depends(get_db), t: str = Form("")):
    return switch_exam(request, conn, u, t)


@app.post("/t/go")
def teacher_go(request: Request, u=Depends(require("teacher")), conn=Depends(get_db), t: str = Form("")):
    return switch_exam(request, conn, u, t)


def sync_pw(conn, u, salt, pw_hash, pw_plain):
    """Parol o'zgarsa, bog'langan bazalardagi nusxasi ham o'zgaradi (aks holda bog'lanish uziladi)."""
    for t, r in linked(conn, u):
        if t != conn.tenant:
            c = pooled(t)
            try:
                c.execute("UPDATE users SET salt=?, pw_hash=?, pw_plain=? WHERE id=?", (salt, pw_hash, pw_plain, r["id"]))
                c.execute("DELETE FROM sessions WHERE user_id=?", (r["id"],))
            finally:
                unpool(c)


# ---------------- talaba ----------------
def exam_window(conn, now=None):
    """Imtihon oynasi holati: ('stopped'|'before'|'open'|'closed', open_at, close_at, stopped_at). 0 = chegara yo'q."""
    now = now or time.time()
    o, c, s = setting(conn, "open_at"), setting(conn, "close_at"), setting(conn, "stopped_at")
    st = "stopped" if s else "before" if o and now < o else "closed" if c and now >= c else "open"
    if not account(conn.tenant)["active"]:  # ustoz obunasi tugagan yoki bloklangan: yangi ish boshlanmaydi
        st = "off"
    return {"state": st, "open_at": o, "close_at": c, "stopped_at": s}


def finalize_if_expired(conn, att):
    if att and att["submitted_at"] is None and time.time() > att["deadline"]:
        conn.execute("UPDATE attempts SET submitted_at=? WHERE id=?", (att["deadline"], att["id"]))
        return conn.execute("SELECT * FROM attempts WHERE id=?", (att["id"],)).fetchone()
    return att


def get_attempt(conn, uid):
    att = conn.execute("SELECT * FROM attempts WHERE user_id=?", (uid,)).fetchone()
    return finalize_if_expired(conn, att)


@app.get("/s")
def student_home(request: Request, u=Depends(require("student")), conn=Depends(get_db)):
    att = get_attempt(conn, u["id"])
    if att and att["submitted_at"] is not None and not att["graded"]:
        auto_grade(conn, att["id"])
        att = conn.execute("SELECT * FROM attempts WHERE id=?", (att["id"],)).fetchone()
    items, mx = [], setting(conn, "max_per_q")
    if att and att["graded"] and setting(conn, "results_published"):
        items = conn.execute(
            "SELECT aq.*, q.text, q.qtype, q.options, q.correct FROM attempt_q aq JOIN questions q ON q.id=aq.question_id "
            "WHERE attempt_id=? ORDER BY pos", (att["id"],)).fetchall()
    return render(request, "s_home.html", user=u, att=att, items=items, mx=mx,
                  multi=len(TENANTS) > 1 and len(linked(conn, u)) > 1, title=setting_s(conn, "exam_title", "Nazorat ishi"),
                  q_count=setting(conn, "q_count"), minutes=setting(conn, "duration_min"),
                  now=int(time.time()), win=exam_window(conn), published=setting(conn, "results_published"))


@app.post("/s/start")
def student_start(u=Depends(require("student")), conn=Depends(get_db)):
    win = exam_window(conn)
    if win["state"] == "off" or win["state"] != "open" and not u["reopen"] and \
            not conn.execute("SELECT 1 FROM attempts WHERE user_id=?", (u["id"],)).fetchone():
        return RedirectResponse("/s", status_code=303)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not conn.execute("SELECT 1 FROM attempts WHERE user_id=?", (u["id"],)).fetchone():
            n = setting(conn, "q_count")
            # oldindan biriktirilganlar; savollar soni o`zgargan bo`lsa kesiladi yoki eng kam ishlatilganlar bilan to`ldiriladi
            ids = [r["question_id"] for r in conn.execute(
                "SELECT question_id FROM assigned WHERE user_id=? ORDER BY pos", (u["id"],))][:n]
            if len(ids) < n:
                ids += pick_questions(conn, n - len(ids), hard=ids)
            if len(ids) < n:
                conn.execute("ROLLBACK")
                return RedirectResponse("/s", status_code=303)
            now = int(time.time())
            deadline = now + setting(conn, "duration_min") * 60
            if win["close_at"] > now:  # yopilish vaqtidan oshmaydi (ustoz yopilgandan keyin ruxsat bergan bo'lsa, to'liq vaqt)
                deadline = min(deadline, win["close_at"])
            cur = conn.execute(
                "INSERT INTO attempts(user_id,started_at,deadline,carry,try_no) VALUES(?,?,?,?,?)",
                (u["id"], now, deadline, u["carry"] or 0, (u["retakes"] or 0) + 1))
            conn.execute("UPDATE users SET reopen=0 WHERE id=?", (u["id"],))
            aid = cur.lastrowid
            for i, qid in enumerate(ids, 1):
                q = conn.execute("SELECT qtype, options FROM questions WHERE id=?", (qid,)).fetchone()
                order = None
                if q["qtype"] == "mcq":  # variantlar har talabada boshqa tartibda (qo'shnisinikidan ko'chirib bo'lmaydi)
                    order = list(range(len(json.loads(q["options"] or "[]"))))
                    secrets.SystemRandom().shuffle(order)
                    order = json.dumps(order)
                conn.execute("INSERT INTO attempt_q(attempt_id,question_id,pos,opt_order) VALUES(?,?,?,?)", (aid, qid, i, order))
                conn.execute("UPDATE questions SET used=used+1 WHERE id=?", (qid,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return RedirectResponse("/s/exam", status_code=303)


@app.get("/s/exam")
def student_exam(request: Request, u=Depends(require("student")), conn=Depends(get_db)):
    att = get_attempt(conn, u["id"])
    if not att or att["submitted_at"] is not None:
        return RedirectResponse("/s", status_code=303)
    items = conn.execute(
        "SELECT aq.id, aq.pos, aq.answer, aq.opt_order, q.text, q.qtype, q.options FROM attempt_q aq JOIN questions q ON q.id=aq.question_id "
        "WHERE attempt_id=? ORDER BY pos", (att["id"],)).fetchall()
    return render(request, "s_exam.html", user=u, att=att, items=items,
                  remaining=max(0, att["deadline"] - int(time.time())), total=att["deadline"] - att["started_at"],
                  strikes=strike_count(conn, att["id"]), max_strikes=setting(conn, "max_strikes"),
                  penalty=setting(conn, "penalty_points"))


@app.post("/api/save")
def api_save(data: dict = Body(...), u=Depends(require("student")), conn=Depends(get_db)):
    # sync def: bloklovchi SQLite ishi hodisalar sikli (event loop) emas, thread pool da bajariladi
    att = get_attempt(conn, u["id"])
    if not att or att["submitted_at"] is not None:
        return JSONResponse({"ok": False, "submitted": True})
    answers = [(str(v)[:6000], int(k)) for k, v in (data.get("answers") or {}).items() if str(k).isdigit()]
    if answers:  # test savoliga faqat mavjud variant raqami (yoki bo'sh) qabul qilinadi
        nopt = {r["id"]: len(json.loads(r["options"] or "[]")) for r in conn.execute(
            "SELECT aq.id, q.options FROM attempt_q aq JOIN questions q ON q.id=aq.question_id "
            "WHERE aq.attempt_id=? AND q.qtype='mcq'", (att["id"],))}
        answers = [(a, i) for a, i in answers if i not in nopt or a == "" or (a.isdigit() and int(a) < nopt[i])]
    events = [e for e in (data.get("v") or [])[:20] if isinstance(e, dict)]
    now = int(time.time())
    disq = False
    conn.execute("BEGIN IMMEDIATE")
    try:
        # signal: sahifa har 10 s da saqlash yuboradi; uzoq tanaffus ustozga belgilanadi
        if att["last_seen"] and now - att["last_seen"] > SIGNAL_GAP:
            add_flag(conn, att["id"], now, "no_signal", f"{now - att['last_seen']} soniya signal yo'q")
        conn.execute("UPDATE attempts SET last_seen=? WHERE id=?", (now, att["id"]))
        # buzilishlar ikkinchi kanal orqali ham keladi: /api/violation to'sib qo'yilsa ham yetib boradi
        for e in events:
            disq = record_violation(conn, att, e.get("kind"), str(e.get("id", ""))[:40] or None)["disq"] or disq
        # sahifa "yashirin" deyapti, lekin so'nggi daqiqada chiqish xabari yo'q: buzilish kodi o'chirilgan bo'lishi mumkin
        if data.get("vis") == "h" and data.get("a") and not conn.execute(
                "SELECT 1 FROM violations WHERE attempt_id=? AND ts>=? AND kind IN ('tab_hidden','window_blur','exit_fullscreen','hidden_unreported')",
                (att["id"], now - 60)).fetchone():
            add_flag(conn, att["id"], now, "hidden_unreported", "sahifa yashirin holatda yozildi")
        if answers and not disq:
            old = {r["id"]: (r["pos"], r["n"]) for r in conn.execute(
                "SELECT id, pos, LENGTH(answer) n FROM attempt_q WHERE attempt_id=?", (att["id"],))}
            # bir xil matn qayta yozilmaydi (IS NOT): diskka yozuv faqat haqiqiy o`zgarishda
            changed = sum(conn.execute("UPDATE attempt_q SET answer=? WHERE id=? AND attempt_id=? AND answer IS NOT ?",
                                       (a, i, att["id"], a)).rowcount for a, i in answers)
            if changed:
                last = conn.execute("SELECT MAX(ts) FROM snaps WHERE attempt_id=?", (att["id"],)).fetchone()[0] or att["started_at"]
                dt = max(1, now - last)
                for a, i in answers:
                    if i in old and len(a) - (old[i][1] or 0) > FAST_MIN and (len(a) - (old[i][1] or 0)) / dt > FAST_RATE:
                        add_flag(conn, att["id"], now, "fast_text", f"{old[i][0]}-savol: +{len(a) - (old[i][1] or 0)} belgi {dt} soniyada")
                total = conn.execute("SELECT SUM(LENGTH(answer)) FROM attempt_q WHERE attempt_id=?", (att["id"],)).fetchone()[0] or 0
                conn.execute("INSERT INTO snaps(attempt_id,ts,chars) VALUES(?,?,?)", (att["id"], now, total))
        # taymer tugadi deb kelgan avtomatik yuborish: ustoz vaqt qo`shgan bo`lsa yubormaymiz
        final = not disq and bool(data.get("final")) and not (data.get("auto") and att["deadline"] > time.time() + 3)
        if final:
            # ustoz shu orada imtihonni to'xtatgan bo'lsa, ish qabul qilinmagan holicha qoladi
            conn.execute("UPDATE attempts SET submitted_at=? WHERE id=? AND submitted_at IS NULL", (now, att["id"]))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    if final or disq:
        if final:
            auto_grade(conn, att["id"])
        return JSONResponse({"ok": True, "submitted": True, "vdone": [str(e.get("id")) for e in events]})
    return JSONResponse({"ok": True, "submitted": False, "remaining": max(0, att["deadline"] - now),
                         "strikes": strike_count(conn, att["id"]), "vdone": [str(e.get("id")) for e in events]})


def add_flag(conn, aid, ts, kind, info):
    conn.execute("INSERT INTO violations(attempt_id,ts,kind,penalty,info) VALUES(?,?,?,0,?)", (aid, ts, kind, info))


def record_violation(conn, att, kind, cid=None):
    """Talaba sahifasidan kelgan buzilish (ikki kanaldan biri orqali, cid bilan takrorlanmaydi)."""
    kind = re.sub(r"[^a-z_]", "", str(kind or "")[:30]) or "other"
    if kind in FLAG_KINDS:  # bu belgilarni faqat server qo'yadi
        kind = "other"
    if cid and conn.execute("SELECT 1 FROM violations WHERE attempt_id=? AND cid=?", (att["id"], cid)).fetchone():
        return {"strike": False, "disq": False, "dup": True}
    now = int(time.time())
    pen = 0
    if kind in PENALTY_KINDS:
        last = conn.execute("SELECT MAX(ts) m FROM violations WHERE attempt_id=? AND penalty=1",
                            (att["id"],)).fetchone()["m"]
        pen = 1 if (last is None or now - last >= STRIKE_GAP) else 0
    conn.execute("INSERT OR IGNORE INTO violations(attempt_id,ts,kind,penalty,cid) VALUES(?,?,?,?,?)", (att["id"], now, kind, pen, cid))
    disq = bool(pen and strike_count(conn, att["id"]) >= setting(conn, "max_strikes"))
    if disq:
        conn.execute("UPDATE attempts SET submitted_at=?, disq=1 WHERE id=? AND submitted_at IS NULL", (now, att["id"]))
    return {"strike": bool(pen), "disq": disq}


@app.post("/api/violation")
def api_violation(data: dict = Body(...), u=Depends(require("student")), conn=Depends(get_db)):
    att = get_attempt(conn, u["id"])
    if not att or att["submitted_at"] is not None:
        return JSONResponse({"submitted": True})
    r = record_violation(conn, att, data.get("kind"), str(data.get("id", ""))[:40] or None)
    strikes = strike_count(conn, att["id"])
    return JSONResponse({"strike": r["strike"], "strikes": strikes, "max": setting(conn, "max_strikes"),
                         "penalty": setting(conn, "penalty_points"), "disq": r["disq"], "submitted": r["disq"]})


def strike_count(conn, aid):
    return conn.execute("SELECT COUNT(*) c FROM violations WHERE attempt_id=? AND penalty=1", (aid,)).fetchone()["c"]


# ---------------- ustoz ----------------
def state_of(r):
    return ("Kirmagan" if not r["aid"] else "Yozmoqda" if r["submitted_at"] is None
            else "Qabul qilinmagan" if r["rejected"] else "Baholangan" if r["graded"]
            else "Chetlatilgan" if r["disq"] else "Tekshirilmagan")


STATES = ("Kirmagan", "Yozmoqda", "Tekshirilmagan", "Chetlatilgan", "Baholangan", "Qabul qilinmagan")
SUBMITTED = ("Tekshirilmagan", "Chetlatilgan", "Baholangan")  # qabul qilingan ishlar


def load_cfg(conn):
    cfg = {k: setting(conn, k) for k in DEFAULTS}
    cfg["exam_title"] = setting_s(conn, "exam_title")
    return cfg


def results_data(conn):
    """Har bir talabaning joriy holati (vaqti o'tgan ishlar yopiladi), holatlar soni va umumiy statistika."""
    rows = conn.execute(
        "SELECT u.id uid, u.name, u.login, u.grp, u.carry ucarry, a.id aid, a.started_at, a.deadline, a.submitted_at, "
        "a.total, a.graded, a.graded_at, a.disq, a.carry, a.try_no, a.rejected, "
        "(SELECT COUNT(*) FROM violations v WHERE v.attempt_id=a.id AND v.penalty=1) viol, "
        f"(SELECT COUNT(*) FROM violations v WHERE v.attempt_id=a.id AND v.kind IN ({FLAG_SQL})) flags "
        "FROM users u LEFT JOIN attempts a ON a.user_id=u.id WHERE u.role='student' ORDER BY u.grp, u.name").fetchall()
    rows = [dict(r) for r in rows]
    now = time.time()
    for r in rows:
        if r["aid"] and r["submitted_at"] is None and now > r["deadline"]:
            conn.execute("UPDATE attempts SET submitted_at=? WHERE id=?", (r["deadline"], r["aid"]))
            r["submitted_at"] = r["deadline"]
        r["state"] = state_of(r)
        r["left"] = max(0, int((r["deadline"] - now) // 60)) if r["state"] == "Yozmoqda" else None
    if any(r["aid"] and r["submitted_at"] is not None and not r["graded"] and not r["rejected"] for r in rows):
        auto_grade(conn)  # faqat test savollaridan iborat ishlar shu zahoti baholanadi
        for r in rows:
            if r["aid"] and not r["graded"]:
                a = conn.execute("SELECT total, graded, graded_at FROM attempts WHERE id=?", (r["aid"],)).fetchone()
                r.update(total=a["total"], graded=a["graded"], graded_at=a["graded_at"])
                r["state"] = state_of(r)
    cnt = {s: sum(1 for r in rows if r["state"] == s) for s in STATES}
    graded = [r["total"] for r in rows if r["graded"]]
    stats = {
        "students": len(rows),
        "questions": conn.execute("SELECT COUNT(*) c FROM questions").fetchone()["c"],
        "pending": cnt["Tekshirilmagan"] + cnt["Chetlatilgan"],
        "graded": cnt["Baholangan"], "cnt": cnt, "rejected": cnt["Qabul qilinmagan"],
        "submitted": cnt["Tekshirilmagan"] + cnt["Chetlatilgan"] + cnt["Baholangan"],
        "avg": sum(graded) / len(graded) if graded else None,
    }
    return rows, stats


@app.get("/t")
def teacher_dashboard(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    rows, stats = results_data(conn)
    cfg = load_cfg(conn)
    mx = cfg["max_per_q"] * cfg["q_count"]
    graded = [r for r in rows if r["graded"]]
    for r in graded:
        r["grade"] = grade_of(r["total"], mx)
    top = sorted(graded, key=lambda r: (-r["total"], r["name"]))[:10]
    low = sorted(graded, key=lambda r: (r["total"], r["name"]))[:10]
    # gistogramma: 10 ta teng oraliq, oxirgisi maksimal ballni ham o'z ichiga oladi
    step = mx / 10 if mx else 10
    hist = []
    for i in range(10):
        lo, hi = i * step, (i + 1) * step
        n = sum(1 for r in graded if lo <= r["total"] < hi or (i == 9 and r["total"] >= hi))
        hist.append({"lo": lo, "hi": hi, "n": n})
    # y o'qi uchun butun, teng qadamli belgilar (masalan 0, 4, 8, 12, 16)
    ystep = max(1, -(-max([h["n"] for h in hist] + [1]) // 4))
    hmax = ystep * 4
    grades = {g: sum(1 for r in graded if r["grade"] == g) for g in (5, 4, 3, 2)}
    totals = sorted(r["total"] for r in graded)
    k = len(totals)
    summary = {
        "median": (totals[k // 2] if k % 2 else (totals[k // 2 - 1] + totals[k // 2]) / 2) if k else None,
        "max": totals[-1] if k else None, "min": totals[0] if k else None,
        "pass": round(sum(1 for r in graded if r["grade"] >= 3) / k * 100) if k else None,
    }
    groups = []
    for g in sorted({r["grp"] or "—" for r in rows}, key=lambda g: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", g)]):
        gr = [r for r in rows if (r["grp"] or "—") == g]
        gg = [r["total"] for r in gr if r["graded"]]
        groups.append({"grp": g, "n": len(gr), "sub": sum(1 for r in gr if r["state"] in SUBMITTED),
                       "graded": len(gg), "avg": sum(gg) / len(gg) if gg else None, "max": max(gg) if gg else None})
    return render(request, "t_dash.html", user=u, stats=stats, cfg=cfg, mx_total=mx, top=top, low=low,
                  hist=hist, hmax=hmax, grades=grades, summary=summary, groups=groups,
                  qbank=conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0],
                  events=recent_events(conn), now_s=fmt_ts(time.time(), "%H:%M:%S"), win=exam_window(conn))


@app.get("/t/results")
def teacher_results(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    rows, stats = results_data(conn)
    cfg = load_cfg(conn)
    disq_n = conn.execute("SELECT COUNT(*) c FROM attempts WHERE disq=1 AND rejected=0").fetchone()["c"]
    groups = sorted({r["grp"] for r in rows if r["grp"]})
    rejected = [r for r in rows if r["state"] == "Qabul qilinmagan"]
    return render(request, "t_results.html", user=u, rows=rows, stats=stats, cfg=cfg, groups=groups,
                  mx_total=cfg["max_per_q"] * cfg["q_count"], disq_n=disq_n, rejected=rejected,
                  states=STATES, win=exam_window(conn))


@app.get("/t/review")
def teacher_review(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    rows, stats = results_data(conn)
    cfg = load_cfg(conn)
    queue_ = sorted((r for r in rows if r["state"] in ("Tekshirilmagan", "Chetlatilgan")),
                    key=lambda r: (r["grp"] or "", r["name"]))
    done = sorted((r for r in rows if r["graded"]), key=lambda r: -(r["graded_at"] or 0))[:10]
    writing = [r for r in rows if r["state"] == "Yozmoqda"]
    groups = sorted({r["grp"] for r in queue_ if r["grp"]})
    return render(request, "t_review.html", user=u, queue=queue_, done=done, writing=writing, stats=stats,
                  groups=groups, mx_total=cfg["max_per_q"] * cfg["q_count"], first=next_ungraded(conn))


def recent_events(conn, limit=12):
    """So`nggi hodisalar: jarimali chiqishlar, chetlatish, yuborish, boshlash."""
    ms = setting(conn, "max_strikes")
    ev = []
    for r in conn.execute(
            "SELECT v.ts, v.kind, a.id aid, u.name, (SELECT COUNT(*) FROM violations w WHERE w.attempt_id=v.attempt_id "
            "AND w.penalty=1 AND w.ts<=v.ts) n FROM violations v JOIN attempts a ON a.id=v.attempt_id "
            "JOIN users u ON u.id=a.user_id WHERE v.penalty=1 ORDER BY v.ts DESC LIMIT ?", (limit,)):
        ev.append((r["ts"], "ban" if r["n"] >= ms else "warn", r["aid"],
                   f"{r['name']} " + (f"chetlatildi ({r['n']}/{ms})" if r["n"] >= ms else f"oynadan chiqdi ({r['n']}/{ms})")))
    for r in conn.execute("SELECT a.id aid, a.submitted_at ts, u.name FROM attempts a JOIN users u ON u.id=a.user_id "
                          "WHERE a.submitted_at IS NOT NULL AND a.disq=0 AND a.rejected=0 ORDER BY a.submitted_at DESC LIMIT ?", (limit,)):
        ev.append((r["ts"], "sent", r["aid"], f"{r['name']} ishni yubordi"))
    for r in conn.execute("SELECT a.id aid, a.submitted_at ts, u.name FROM attempts a JOIN users u ON u.id=a.user_id "
                          "WHERE a.rejected=1 ORDER BY a.submitted_at DESC LIMIT ?", (limit,)):
        ev.append((r["ts"] + 0.5, "ban", r["aid"], f"{r['name']}: ish qabul qilinmadi (imtihon to'xtatildi)"))
    for r in conn.execute("SELECT a.id aid, a.started_at ts, u.name FROM attempts a JOIN users u ON u.id=a.user_id "
                          "ORDER BY a.started_at DESC LIMIT ?", (limit,)):
        ev.append((r["ts"], "start", r["aid"], f"{r['name']} boshladi"))
    ev.sort(key=lambda e: e[0], reverse=True)
    return [dict(ts=e[0], kind=e[1], aid=e[2], text=e[3]) for e in ev[:limit]]


@app.get("/t/settings")
def teacher_settings_page(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    cfg = load_cfg(conn)
    return render(request, "t_settings.html", user=u, cfg=cfg, win=exam_window(conn), backups=list_backups(conn.tenant),
                  now_dtl=fmt_ts(time.time(), "%Y-%m-%dT%H:%M"),
                  writing_n=conn.execute("SELECT COUNT(*) c FROM attempts WHERE submitted_at IS NULL AND deadline>?",
                                         (int(time.time()),)).fetchone()["c"])


@app.post("/t/settings")
def teacher_settings(u=Depends(require("teacher")), conn=Depends(get_db),
                     duration_min: int = Form(60), q_count: int = Form(5),
                     max_per_q: int = Form(20), penalty_points: int = Form(10),
                     max_strikes: int = Form(3), exam_title: str = Form("")):
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exam_title',?)", (" ".join(exam_title.split())[:120],))
    for k, v in dict(duration_min=max(1, duration_min), q_count=max(1, q_count), max_per_q=max(1, max_per_q),
                     penalty_points=penalty_points, max_strikes=max(1, max_strikes)).items():
        conn.execute("UPDATE settings SET value=? WHERE key=?", (str(max(0, v)), k))
    drop_settings(conn)
    return back("/t/settings", "Sozlamalar saqlandi")


# ---- savollar ----
@app.get("/t/questions")
def teacher_questions(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    qs = conn.execute(
        "SELECT q.*, (SELECT COUNT(*) FROM assigned a WHERE a.question_id=q.id) asg, "
        "(SELECT COUNT(*) FROM attempt_q aq WHERE aq.question_id=q.id) given FROM questions q ORDER BY q.id").fetchall()
    return render(request, "t_questions.html", user=u, qs=qs)


OPT_RE = re.compile(r"^\s*([*+]?)\s*([A-Fa-f])\s*[\)\.]\s*([*+]?)\s*(.+)$")
ANS_RE = re.compile(r"^\s*(?:to.?g.?ri\s+)?javob\s*[:\-]\s*([A-Fa-f])\s*\.?\s*$", re.I)


def parse_questions(text):
    """Matndan savollar. Oddiy qator = yozma savol. Ortidan «A) ...», «B) ...» qatorlari kelsa = test savoli;
    to'g'ri javob: variant oldida * yoki +, yoki alohida «Javob: B» qatori. «1-mavzu.» qatori mavzuni belgilaydi.
    Natija: ([(matn, mavzu, variantlar|None, to'g'ri|None)], [xato])."""
    out, errs, topic, cur = [], [], None, None

    def close():
        if not cur:
            return
        if not cur["opts"]:
            out.append((cur["text"], cur["topic"], None, None))
        elif len(cur["opts"]) == 1:  # bitta "variant" = aslida harf bilan boshlangan alohida savol
            out.append((cur["text"], cur["topic"], None, None))
            out.append((cur["raw"][0], cur["topic"], None, None))
        elif cur["correct"] is None:
            errs.append(f"«{cur['text'][:60]}»: to'g'ri javob belgilanmagan (variant oldiga * qo'ying yoki «Javob: B» yozing)")
        else:
            out.append((cur["text"], cur["topic"], cur["opts"], cur["correct"]))

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if TOPIC_RE.match(line):
            close()
            cur, topic = None, " ".join(line.split())[:300]
            continue
        m, a = OPT_RE.match(line), ANS_RE.match(line)
        if cur and a and cur["opts"]:
            i = LETTERS.index(a.group(1).upper())
            if i < len(cur["opts"]):
                cur["correct"] = i
            continue
        if cur and m and LETTERS.index(m.group(2).upper()) == len(cur["opts"]):
            if m.group(1) or m.group(3):
                cur["correct"] = len(cur["opts"])
            cur["opts"].append(" ".join(m.group(4).split())[:500])
            cur["raw"].append(line)
            continue
        close()
        cur = {"text": line[:2000], "topic": topic, "opts": [], "raw": [], "correct": None}
    close()
    return out, errs


def save_questions(conn, items):
    """Bazada bor (bir xil matnli) savollar qayta qo'shilmaydi. Natija: (qo'shildi, takror)."""
    have = {" ".join(r["text"].split()).lower() for r in conn.execute("SELECT text FROM questions")}
    added = dup = 0
    for text, topic, opts, correct in items:
        key = " ".join(text.split()).lower()
        if key in have:
            dup += 1
            continue
        have.add(key)
        add_question(conn, text, topic, opts, correct)
        added += 1
    return added, dup


@app.post("/t/questions/import")
def teacher_q_import(u=Depends(require("teacher")), conn=Depends(get_db), text: str = Form(...)):
    items, errs = parse_questions(text)
    added, dup = save_questions(conn, items)
    n_mcq = sum(1 for i in items if i[2])
    return back("/t/questions", f"{added} ta savol qo'shildi" + (f" ({n_mcq} tasi test)" if n_mcq else "")
                + (f", {dup} ta takror o'tkazib yuborildi" if dup else "") + (f"; {len(errs)} ta xato: " + "; ".join(errs[:3]) if errs else ""))


def form_options(form):
    """Formadagi variantlar (opt_0..opt_5) va to'g'ri javob harfi -> ((variantlar, indeks), None) yoki (None, xato)."""
    raw = [(LETTERS[i], " ".join(str(form.get(f"opt_{i}", "")).split())[:500]) for i in range(len(LETTERS))]
    filled = [(l, t) for l, t in raw if t]
    letter = str(form.get("correct", "")).strip().upper()
    if len(filled) < 2:
        return None, "Test savolida kamida 2 ta variant bo'lsin"
    if letter not in [l for l, _ in filled]:
        return None, "To'g'ri javobni belgilang (to'ldirilgan variantlardan biri)"
    return ([t for _, t in filled], [l for l, _ in filled].index(letter)), None


@app.post("/t/questions/one")
async def teacher_q_one(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    form = await request.form()
    text = str(form.get("text", "")).strip()
    topic = " ".join(str(form.get("topic", "")).split())[:300] or None
    if not text:
        return back("/t/questions", "Savol matnini yozing")
    opts = correct = None
    if form.get("qtype") == "mcq":
        res, err = form_options(form)
        if err:
            return back("/t/questions", err)
        opts, correct = res
    added, _dup = save_questions(conn, [(text, topic, opts, correct)])
    return back("/t/questions", ("Test savoli qo'shildi" if opts else "Savol qo'shildi") if added else "Bu savol bazada bor")


@app.post("/t/questions/edit/{qid}")
async def teacher_q_edit(qid: int, request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    form = await request.form()
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    text = str(form.get("text", "")).strip()
    if not q or not text:
        return back("/t/questions")
    if q["qtype"] == "mcq":
        res, err = form_options(form)
        if err:
            return back(f"/t/questions#q{qid}", err)
        opts, correct = res
        if len(opts) != len(json.loads(q["options"] or "[]")) and conn.execute(
                "SELECT 1 FROM attempt_q WHERE question_id=?", (qid,)).fetchone():
            return back(f"/t/questions#q{qid}", "Bu savolni talabalar ochgan: variantlar sonini o'zgartirib bo'lmaydi "
                                                "(matni va to'g'ri javobini o'zgartirsa bo'ladi)")
        conn.execute("UPDATE questions SET text=?, options=?, correct=? WHERE id=?",
                     (text[:2000], json.dumps(opts, ensure_ascii=False), correct, qid))
        # hali baholanmagan ishlarda shu savol bali qayta hisoblanadi (to'g'ri javob o'zgargan bo'lishi mumkin)
        conn.execute("UPDATE attempt_q SET score=NULL WHERE question_id=? AND attempt_id IN (SELECT id FROM attempts WHERE graded=0)", (qid,))
    else:
        conn.execute("UPDATE questions SET text=? WHERE id=?", (text[:2000], qid))
    return RedirectResponse(f"/t/questions?msg={quote(f'{qid}-savol yangilandi')}#q{qid}", status_code=303)


QTEMPLATE_HEAD = ["Savol", "A", "B", "C", "D", "E (ixtiyoriy)", "F (ixtiyoriy)", "To'g'ri javob (A-F)", "Mavzu (ixtiyoriy)"]
MAX_Q_IMPORT = 5000


@app.get("/t/qtemplate.xlsx")
def teacher_q_template(u=Depends(require("teacher"))):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Savollar"
    xl_head(ws, 1, QTEMPLATE_HEAD, [60, 22, 22, 22, 22, 16, 16, 18, 22])
    ws.append(["NAMUNA: O'zbekiston poytaxti qaysi shahar?", "Samarqand", "Toshkent", "Buxoro", "Xiva", "", "", "B", ""])
    ws.append(["NAMUNA: Mustaqillik kuni haqida yozing (yozma savol: variantlar bo'sh)", "", "", "", "", "", "", "", ""])
    for row in ws.iter_rows(min_row=2, max_row=3):
        for c in row:
            c.font = Font(italic=True, color="888888")
    ws.freeze_panes = "A2"
    wi = wb.create_sheet("Yo'riqnoma")
    wi.column_dimensions["A"].width = 110
    for line in ["Qanday to'ldiriladi", "",
                 "1. Har qatorga bitta savol. «Savol» ustuniga savol matni.",
                 "2. TEST savoli: A, B, C, D ustunlariga variantlar (kerak bo'lsa E, F ham), «To'g'ri javob» ustuniga harf (masalan B).",
                 "   Test savollari avtomatik baholanadi. Har o'quvchida variantlar tartibi boshqacha bo'ladi.",
                 "3. YOZMA savol: variantlar va «To'g'ri javob» bo'sh qoladi. Uni o'quvchi yozadi, siz baholaysiz.",
                 "4. «Mavzu» ustunini to'ldirsangiz, har o'quvchiga har mavzudan bittadan savol tushadi (masalan: 1-mavzu. Kirish).",
                 "5. «NAMUNA:» bilan boshlanadigan qatorlar yuklanmaydi. Bazada bor savol qayta qo'shilmaydi.",
                 f"6. Bir faylda ko'pi bilan {MAX_Q_IMPORT} ta savol. Saqlab, «Savollar» sahifasidagi «Excel orqali yuklash» bo'limidan yuklang."]:
        wi.append([line])
    wi["A1"].font = Font(bold=True, size=14)
    return xlsx_response(wb, "savollar_shablon.xlsx")


@app.post("/t/questions/upload")
def teacher_q_upload(request: Request, u=Depends(require("teacher")), conn=Depends(get_db), file: UploadFile = File(...)):
    data = file.file.read(2 * 1024 * 1024 + 1)
    try:
        if not data:
            raise ValueError("Fayl bo'sh")
        rows = read_table(data, file.filename or "", ncols=9)
    except ValueError as e:
        return back("/t/questions", str(e))
    if rows and rows[0] and rows[0][0].strip().lower() == "savol":
        rows = rows[1:]
    items, errs = [], []
    for line, r in enumerate(rows, 2):
        r = (r + [""] * 9)[:9]
        if not r[0] or r[0].upper().startswith("NAMUNA"):
            continue
        filled = [(LETTERS[i], r[1 + i]) for i in range(6) if r[1 + i]]
        letter = r[7].strip().upper().rstrip(")").strip()
        if not filled:
            if letter:
                errs.append((line, r[0], "To'g'ri javob yozilgan, lekin variantlar yo'q"))
                continue
            items.append((r[0], r[8] or None, None, None))
        elif len(filled) < 2:
            errs.append((line, r[0], "Test savolida kamida 2 ta variant bo'lsin"))
        elif letter not in [l for l, _ in filled]:
            errs.append((line, r[0], f"To'g'ri javob noto'g'ri: «{r[7]}» (to'ldirilgan variant harfi bo'lsin)"))
        else:
            items.append((r[0], r[8] or None, [t for _, t in filled], [l for l, _ in filled].index(letter)))
    if len(items) > MAX_Q_IMPORT:
        return back("/t/questions", f"Bir faylda ko'pi bilan {MAX_Q_IMPORT} ta savol bo'lsin")
    added, dup = save_questions(conn, items)
    return render(request, "t_qimport.html", user=u, added=added, dup=dup, errs=errs,
                  n_mcq=sum(1 for i in items if i[2]), n_text=sum(1 for i in items if not i[2]))


@app.post("/t/questions/delete/{qid}")
def teacher_q_delete(qid: int, u=Depends(require("teacher")), conn=Depends(get_db)):
    if conn.execute("SELECT 1 FROM attempt_q WHERE question_id=?", (qid,)).fetchone():
        return back("/t/questions", "Bu savolga talaba javob yozgan, o'chirib bo'lmaydi (tahrirlash mumkin)")
    conn.execute("BEGIN IMMEDIATE")
    try:
        moved = 0
        qtopic = (conn.execute("SELECT topic FROM questions WHERE id=?", (qid,)).fetchone() or {"topic": None})["topic"]
        # biriktirilgan talabalarga o`rniga boshqa (ularda yo`q) savol
        for a in conn.execute("SELECT user_id, pos FROM assigned WHERE question_id=?", (qid,)).fetchall():
            mine = [r["question_id"] for r in conn.execute("SELECT question_id FROM assigned WHERE user_id=?", (a["user_id"],))]
            new = pick_questions(conn, 1, hard=set(mine) | {qid}, topic=qtopic)
            conn.execute("DELETE FROM assigned WHERE user_id=? AND question_id=?", (a["user_id"], qid))
            if new:
                conn.execute("INSERT INTO assigned(user_id,question_id,pos) VALUES(?,?,?)", (a["user_id"], new[0], a["pos"]))
                conn.execute("UPDATE questions SET used=used+1 WHERE id=?", (new[0],))
                moved += 1
        conn.execute("DELETE FROM questions WHERE id=?", (qid,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return back("/t/questions", f"Savol o'chirildi" + (f"; {moved} talabaga o'rniga boshqa savol berildi" if moved else ""))


# ---- talabalar ----
def make_login(conn, name):
    parts = name.split()
    base = ".".join(p for p in (slug(parts[0]) if parts else "", slug(parts[1]) if len(parts) > 1 else "") if p) or "talaba"
    login, i = base, 1
    while login_taken(login):
        i += 1
        login = f"{base}{i}"
    return login


def create_student(conn, name, grp=None, login=None, pw=None):
    name = " ".join(name.split())
    acc = account(conn.tenant)
    if acc["max_students"] and students_used(acc["keys"]) >= acc["max_students"]:
        return None, f"Obuna chegarasi: ko'pi bilan {acc['max_students']} ta o'quvchi. Chegarani oshirish uchun administratorga murojaat qiling"
    login = (login or "").strip().lower() or make_login(conn, name)
    if not re.fullmatch(r"[a-z0-9._-]{2,60}", login):
        return None, f"Login noto'g'ri: {login} (faqat lotin harf, raqam, . _ -)"
    if login_taken(login):
        return None, f"Login band: {login}"
    pw = (pw or "").strip() or gen_pw(name)
    add_user(conn, "student", name, login, pw)
    conn.execute("UPDATE users SET grp=? WHERE login=?", ((grp or "").strip() or None, login))
    return login, None


@app.get("/t/students")
def teacher_students(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    st = conn.execute(
        "SELECT u.*, a.id aid, a.submitted_at, a.graded, a.disq, a.rejected FROM users u LEFT JOIN attempts a ON a.user_id=u.id "
        "WHERE u.role='student' ORDER BY u.grp, u.name").fetchall()
    st = [dict(s, state=state_of(s)) for s in st]
    groups = sorted({s["grp"] for s in st if s["grp"]})
    acc = account(conn.tenant)
    others = [subject_stats(k) for k, _ in linked(conn, u) if k != conn.tenant]
    return render(request, "t_students.html", user=u, st=st, groups=groups, acc=acc, others=others,
                  used=students_used(acc["keys"]) if acc["max_students"] else len(st))


@app.post("/t/students/one")
def teacher_student_one(u=Depends(require("teacher")), conn=Depends(get_db), name: str = Form(...),
                        grp: str = Form(""), login: str = Form(""), password: str = Form("")):
    lg, err = create_student(conn, name, grp, login, password)
    return back("/t/students", err or f"Qo'shildi: {name} — login {lg}")


@app.post("/t/students/add")
def teacher_students_add(u=Depends(require("teacher")), conn=Depends(get_db), text: str = Form(...), grp: str = Form("")):
    """Har qator: Ism; login; parol; guruh  (Excel'dan nusxa bo`lsa tab bilan ham bo`ladi). Faqat ism ham yetadi."""
    added, errs = 0, []
    for line in text.splitlines():
        parts = [p.strip() for p in re.split(r"[;\t]", line)]
        if not parts or not parts[0]:
            continue
        g = parts[3] if len(parts) > 3 and parts[3] else grp
        lg, err = create_student(conn, parts[0], g, parts[1] if len(parts) > 1 else "", parts[2] if len(parts) > 2 else "")
        if err:
            errs.append(err)
        else:
            added += 1
    return back("/t/students", f"{added} ta talaba qo'shildi" + (f"; {len(errs)} ta xato: " + "; ".join(errs[:5]) if errs else ""))


@app.get("/t/students/{uid}")
def teacher_student(uid: int, request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    s = conn.execute("SELECT * FROM users WHERE id=? AND role='student'", (uid,)).fetchone()
    if not s:
        return back("/t/students")
    att = conn.execute("SELECT * FROM attempts WHERE user_id=?", (uid,)).fetchone()
    asg = conn.execute("SELECT a.pos, q.id, q.text FROM assigned a JOIN questions q ON q.id=a.question_id "
                       "WHERE a.user_id=? ORDER BY a.pos", (uid,)).fetchall()
    hist = [dict(h, d=json.loads(h["data"])) for h in
            conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY ts", (uid,))]
    return render(request, "t_student.html", user=u, s=s, att=att, asg=asg, hist=hist)


@app.post("/t/students/{uid}/edit")
def teacher_student_edit(uid: int, u=Depends(require("teacher")), conn=Depends(get_db), name: str = Form(...),
                         grp: str = Form(""), login: str = Form(...)):
    login = login.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{2,60}", login):
        return back(f"/t/students/{uid}", "Login noto'g'ri (faqat lotin harf, raqam, . _ -)")
    if login_taken(login, skip=(conn.tenant, uid)):
        return back(f"/t/students/{uid}", f"Login band: {login}")
    conn.execute("UPDATE users SET name=?, grp=?, login=? WHERE id=? AND role='student'",
                 (" ".join(name.split()), grp.strip() or None, login, uid))
    return back(f"/t/students/{uid}", "Saqlandi")


@app.post("/t/students/{uid}/password")
def teacher_student_pw(uid: int, u=Depends(require("teacher")), conn=Depends(get_db), password: str = Form("")):
    s = conn.execute("SELECT * FROM users WHERE id=? AND role='student'", (uid,)).fetchone()
    if not s:
        return back("/t/students")
    pw = password.strip() or gen_pw(s["name"])
    salt = secrets.token_hex(16)
    sync_pw(conn, s, salt, hash_pw(pw, salt), seal_pw(pw))
    conn.execute("UPDATE users SET salt=?, pw_hash=?, pw_plain=? WHERE id=?", (salt, hash_pw(pw, salt), seal_pw(pw), uid))
    conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    clear_fails(conn, s["login"])
    return back(f"/t/students/{uid}", f"Yangi parol: {pw}")


@app.post("/t/students/delete/{uid}")
def teacher_student_delete(uid: int, u=Depends(require("teacher")), conn=Depends(get_db)):
    conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    att = conn.execute("SELECT id FROM attempts WHERE user_id=?", (uid,)).fetchone()
    if att:
        conn.execute("DELETE FROM violations WHERE attempt_id=?", (att["id"],))
        conn.execute("DELETE FROM snaps WHERE attempt_id=?", (att["id"],))
        conn.execute("DELETE FROM attempt_q WHERE attempt_id=?", (att["id"],))
        conn.execute("DELETE FROM attempts WHERE id=?", (att["id"],))
    conn.execute("DELETE FROM assigned WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM history WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=? AND role='student'", (uid,))
    return back("/t/students", "Talaba o'chirildi")


@app.get("/t/students.csv")
def teacher_students_csv(grp: str = "", u=Depends(require("teacher")), conn=Depends(get_db)):
    q = "SELECT grp, name, login, pw_plain FROM users WHERE role='student'" + (" AND grp=?" if grp else "") + " ORDER BY grp, name"
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Guruh", "F.I.Sh.", "Login", "Parol"])
    for r in conn.execute(q, (grp,) if grp else ()):
        w.writerow([r["grp"] or "", r["name"], r["login"], reveal_pw(r["pw_plain"]) or ""])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=login_parollar{('_' + slug(grp)) if grp else ''}.csv"})


# ---- o'quvchilarni Excel shablon bilan yuklash, login-parollarni chiqarish ----
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATE_EXAMPLE = "NAMUNA: KARIMOVA NILUFAR IXTIYOR QIZI"  # shablondagi namuna qatori: yuklashda o'tkazib yuboriladi
MAX_IMPORT = 2000


def site_url(request):
    canon = os.environ.get("CANONICAL_HOST")
    return f"https://{canon}" if canon else str(request.base_url).rstrip("/")


def xlsx_response(wb, fname):
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={fname}"})


def xl_head(ws, row, values, widths=None):
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    thin = Side(style="thin", color="999999")
    for i, v in enumerate(values, 1):
        c = ws.cell(row=row, column=i, value=v)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
        c.border, c.alignment = Border(left=thin, right=thin, top=thin, bottom=thin), Alignment(horizontal="center", vertical="center")
    for i, w in enumerate(widths or [], 1):
        ws.column_dimensions[chr(64 + i)].width = w


@app.get("/t/template.xlsx")
def teacher_students_template(u=Depends(require("teacher"))):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "O'quvchilar"
    xl_head(ws, 1, ["F.I.Sh.", "Guruh", "Login (ixtiyoriy)", "Parol (ixtiyoriy)"], [46, 12, 24, 20])
    ws.append([TEMPLATE_EXAMPLE, "9A", "", ""])
    for c in ws[2]:
        c.font = Font(italic=True, color="888888")
    ws.freeze_panes = "A2"
    wi = wb.create_sheet("Yo'riqnoma")
    wi.column_dimensions["A"].width = 100
    for line in ["Qanday to'ldiriladi", "",
                 "1. «O'quvchilar» varag'ida har qatorga bitta o'quvchi yozing: F.I.Sh. va guruh.",
                 "2. Login va parol ustunlarini bo'sh qoldiring: platforma har o'quvchiga oddiy, takrorlanmaydigan login va parol yaratadi.",
                 "3. O'zingiz login yoki parol bermoqchi bo'lsangiz, ustunga yozing (login: lotin harf, raqam, nuqta).",
                 "4. «NAMUNA:» bilan boshlanadigan qatorni o'chirish shart emas: u yuklanmaydi.",
                 f"5. Bir faylda ko'pi bilan {MAX_IMPORT} ta o'quvchi. Obunangizdagi chegaradan ortig'i qo'shilmaydi.",
                 "6. Faylni saqlab, «Talabalar» sahifasidagi «Excel orqali yuklash» bo'limidan yuklang.",
                 "7. Yuklagandan keyin «Login-parollar (Excel)» yoki «Kartochkalar» orqali chop etib, o'quvchilarga tarqating."]:
        wi.append([line])
    wi["A1"].font = Font(bold=True, size=14)
    return xlsx_response(wb, "oquvchilar_shablon.xlsx")


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)  # Excel parolni (123456) songa aylantirgan bo'lishi mumkin
    return " ".join(str(v).split())


def read_table(data, filename, ncols=6):
    """Excel (.xlsx) yoki CSV fayldan qatorlar. Buzilgan yoki haddan katta fayl uchun ValueError."""
    if filename.lower().endswith(".xlsx") or data[:2] == b"PK":
        import zipfile
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            if sum(i.file_size for i in z.infolist()) > 40 * 1024 * 1024:  # siqilgan "bomba" fayllar
                raise ValueError("Fayl juda katta")
        except zipfile.BadZipFile:
            raise ValueError("Excel fayli buzilgan yoki .xlsx emas")
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise ValueError("Excel fayli o'qilmadi. Shablonni yuklab olib, o'shanga yozing")
        rows = []
        try:
            for r in wb.worksheets[0].iter_rows(values_only=True):
                rows.append([_cell(v) for v in r[:ncols]])
                if len(rows) > 5002:
                    break
        finally:
            wb.close()
        return rows
    if filename.lower().endswith(".xls"):
        raise ValueError("Eski .xls formati qo'llanmaydi: Excel'da «Saqlash → .xlsx» qiling yoki shablondan foydalaning")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251", errors="replace")
    first = text.split("\n", 1)[0]
    delim = max(";,\t", key=first.count)
    return [[_cell(c) for c in r[:ncols]] for r in csv.reader(io.StringIO(text), delimiter=delim)][:5003]


@app.post("/t/students/import")
def teacher_students_import(request: Request, u=Depends(require("teacher")), conn=Depends(get_db), file: UploadFile = File(...)):
    data = file.file.read(2 * 1024 * 1024 + 1)
    try:
        if not data:
            raise ValueError("Fayl bo'sh")
        rows = read_table(data, file.filename or "")
    except ValueError as e:
        return back("/t/students", str(e))
    if rows and re.search(r"f\.?\s*i\.?\s*sh|ism|familiya|name", (rows[0][0] if rows[0] else "").lower()):
        rows = rows[1:]  # sarlavha qatori
    rows = [(i, r) for i, r in enumerate(rows, 2) if r and r[0] and not r[0].upper().startswith("NAMUNA")]
    if len(rows) > MAX_IMPORT:
        return back("/t/students", f"Bir faylda ko'pi bilan {MAX_IMPORT} ta o'quvchi bo'lsin")
    added, errs, left = [], [], 0
    for n, (line, r) in enumerate(rows):
        r = r + [""] * 4
        lg, err = create_student(conn, r[0], r[1], r[2], r[3])
        if err and err.startswith("Obuna chegarasi"):
            errs.append((line, r[0], err))
            left = len(rows) - n - 1
            break
        if err:
            errs.append((line, r[0], err))
            continue
        pw = reveal_pw(conn.execute("SELECT pw_plain FROM users WHERE login=?", (lg,)).fetchone()[0])
        added.append({"name": " ".join(r[0].split()), "grp": r[1], "login": lg, "pw": pw})
    groups = sorted({a["grp"] for a in added if a["grp"]})
    return render(request, "t_import.html", user=u, added=added, errs=errs, left=left, groups=groups, kind="students")


def my_subjects(conn, u):
    """Ustozning fanlari [(baza, nomi)]: joriy baza va bog'langanlar (bir login va parol bilan)."""
    return [(k, exam_title(k)) for k, _ in linked(conn, u)]


@app.post("/t/students/copy")
def teacher_students_copy(u=Depends(require("teacher")), conn=Depends(get_db), src: str = Form(...), grp: str = Form("")):
    """Boshqa fandagi guruhni shu fanga qo'shish: o'quvchilar o'sha login va parol bilan, Testlar oynasida ikkala fan ko'rinadi."""
    subs = dict(my_subjects(conn, u))
    if src not in subs or src == conn.tenant:
        return back("/t/students", "Fan topilmadi")
    c = pooled(src)
    try:
        rows = c.execute("SELECT * FROM users WHERE role='student'" + (" AND grp=?" if grp else "") + " ORDER BY id",
                         (grp,) if grp else ()).fetchall()
    finally:
        unpool(c)
    have = {r[0] for r in conn.execute("SELECT login FROM users")}
    n = 0
    conn.execute("BEGIN IMMEDIATE")
    for r in rows:
        if r["login"] in have:
            continue
        conn.execute("INSERT INTO users(role,name,login,salt,pw_hash,pw_plain,grp) VALUES('student',?,?,?,?,?,?)",
                     (r["name"], r["login"], r["salt"], r["pw_hash"], r["pw_plain"], r["grp"]))
        n += 1
    conn.execute("COMMIT")
    return back("/t/students", f"«{subs[src]}» fanidan {n} ta o'quvchi qo'shildi" + (f" ({grp}-guruh)" if grp else "")
                + (f", {len(rows) - n} tasi oldindan bor edi" if len(rows) - n else ""))


def students_by_group(conn, grp=""):
    rows = conn.execute("SELECT grp, name, login, pw_plain FROM users WHERE role='student'" + (" AND grp=?" if grp else "")
                        + " ORDER BY grp, name", (grp,) if grp else ()).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["grp"] or "", []).append({"name": r["name"], "grp": r["grp"] or "", "login": r["login"],
                                                   "pw": reveal_pw(r["pw_plain"]) or "(ustozdan so'rang)"})
    return out


@app.get("/t/students.xlsx")
def teacher_students_xlsx(request: Request, grp: str = "", u=Depends(require("teacher")), conn=Depends(get_db)):
    """Login-parollar: har guruh alohida varaqda, chop etishga tayyor."""
    from openpyxl import Workbook
    from openpyxl.styles import Border, Font, Side
    title, site = setting_s(conn, "exam_title", "Nazorat ishi"), site_url(request)
    groups = students_by_group(conn, grp)
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="999999")
    for g, st in (groups or {"": []}).items():
        name = (re.sub(r"[\[\]:*?/\\]", "", f"{g}-guruh" if g else "Guruhsiz"))[:31]
        ws = wb.create_sheet(name)
        ws["A1"] = f"{title} — {g + '-guruh' if g else 'guruhsiz'}"
        ws["A1"].font = Font(bold=True, size=14)
        ws["A2"] = f"Sayt: {site}    (login va parolni kichik harflarda, bo'sh joysiz yozing)"
        xl_head(ws, 4, ["№", "F.I.Sh.", "Guruh", "Login", "Parol"], [5, 44, 10, 26, 16])
        for i, s in enumerate(st, 1):
            for j, v in enumerate([i, s["name"], s["grp"], s["login"], s["pw"]], 1):
                c = ws.cell(row=4 + i, column=j, value=v)
                c.border = Border(left=thin, right=thin, top=thin, bottom=thin)
                if j >= 4:
                    c.font = Font(name="Consolas", bold=True, size=12)
        ws.freeze_panes, ws.print_title_rows = "A5", "4:4"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    return xlsx_response(wb, f"login_parollar{('_' + slug(grp)) if grp else ''}.xlsx")


@app.get("/t/cards")
def teacher_students_cards(request: Request, grp: str = "", u=Depends(require("teacher")), conn=Depends(get_db)):
    """Kesib tarqatiladigan kartochkalar (har o'quvchiga bittadan)."""
    groups = students_by_group(conn, grp)
    return render(request, "t_cards.html", groups=groups, title=setting_s(conn, "exam_title", "Nazorat ishi"), site=site_url(request))


# ---- fanlar: har fan alohida baza, ustoz bir login bilan hammasiga kiradi ----
def subject_stats(k):
    c = pooled(k)
    try:
        q = lambda s: c.execute(s).fetchone()[0]
        return {"key": k, "title": setting_s(c, "exam_title", "Nazorat ishi"),
                "students": q("SELECT COUNT(*) FROM users WHERE role='student'"), "questions": q("SELECT COUNT(*) FROM questions"),
                "done": q("SELECT COUNT(*) FROM attempts WHERE submitted_at IS NOT NULL"),
                "groups": [r[0] for r in c.execute("SELECT DISTINCT grp FROM users WHERE role='student' AND grp IS NOT NULL ORDER BY grp")]}
    finally:
        unpool(c)


def add_subject(src, teacher, title, groups=()):
    """Ustozning yangi fani: alohida baza; ustoz o'sha login va parol bilan, tanlangan guruhlar nusxasi bilan."""
    key = new_key()
    groups = [g for g in groups if g]

    def fill(d):
        d.execute("BEGIN IMMEDIATE")
        d.execute("INSERT INTO users(role,name,login,salt,pw_hash,pw_plain) VALUES('teacher',?,?,?,?,NULL)",
                  (teacher["name"], teacher["login"], teacher["salt"], teacher["pw_hash"]))
        if groups:
            for r in src.execute(f"SELECT * FROM users WHERE role='student' AND grp IN ({','.join('?' * len(groups))}) ORDER BY id", groups):
                d.execute("INSERT INTO users(role,name,login,salt,pw_hash,pw_plain,grp) VALUES('student',?,?,?,?,?,?)",
                          (r["name"], r["login"], r["salt"], r["pw_hash"], r["pw_plain"], r["grp"]))
        for k in ("duration_min", "max_per_q", "penalty_points", "max_strikes"):  # baholash qoidalari bir xil
            d.execute("UPDATE settings SET value=? WHERE key=?", (str(setting(src, k)), k))
        d.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exam_title',?)", (title,))
        d.execute("COMMIT")
    build_tenant(key, fill)
    acc = account(src.tenant)
    if acc["id"]:
        p = pconn()
        try:
            p.execute("INSERT INTO tenants(key, account_id) VALUES(?,?)", (key, acc["id"]))
            log_action(p, acc["id"], "Fan qo'shildi", title)
        finally:
            p.close()
    drop_account()
    return key


@app.get("/t/subjects")
def teacher_subjects(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    subs = [dict(subject_stats(k), cur=k == conn.tenant) for k, _ in linked(conn, u)]
    acc = account(conn.tenant)
    cur = next(s for s in subs if s["cur"])
    return render(request, "t_subjects.html", user=u, subs=subs, acc=acc, groups=cur["groups"],
                  can_add=not acc["max_subjects"] or len(subs) < acc["max_subjects"])


@app.post("/t/subjects/add")
def teacher_subject_add(u=Depends(require("teacher")), conn=Depends(get_db), title: str = Form(...), groups: list[str] = Form([])):
    title = " ".join(title.split())[:120]
    if not title:
        return back("/t/subjects", "Fan nomini yozing")
    acc, n = account(conn.tenant), len(linked(conn, u))
    if acc["max_subjects"] and n >= acc["max_subjects"]:
        return back("/t/subjects", f"Obuna chegarasi: ko'pi bilan {acc['max_subjects']} ta fan. Oshirish uchun administratorga murojaat qiling")
    if any(t.lower() == title.lower() for _, t in my_subjects(conn, u)):
        return back("/t/subjects", f"Bu nomli fan bor: {title}")
    add_subject(conn, u, title, groups)
    return back("/t/subjects", f"Fan qo'shildi: {title}. Unga o'tish uchun «O'tish» tugmasini bosing")


# ---- urinish: tekshirish, qayta topshirish, vaqt ----
@app.get("/t/attempt/{aid}")
def teacher_attempt(aid: int, request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    q = "SELECT a.*, u.name, u.login, u.grp FROM attempts a JOIN users u ON u.id=a.user_id WHERE a.id=?"
    att = conn.execute(q, (aid,)).fetchone()
    if not att:
        return back("/t/review", "Urinish topilmadi (qayta topshirishga ruxsat berilgan bo'lishi mumkin)")
    finalize_if_expired(conn, att)
    auto_grade(conn, aid)
    att = conn.execute(q, (aid,)).fetchone()
    items = conn.execute(
        "SELECT aq.*, q.text, q.qtype, q.options, q.correct FROM attempt_q aq JOIN questions q ON q.id=aq.question_id "
        "WHERE attempt_id=? ORDER BY pos", (aid,)).fetchall()
    viol = conn.execute("SELECT * FROM violations WHERE attempt_id=? ORDER BY ts", (aid,)).fetchall()
    strikes = strike_count(conn, aid)
    sims = {it["id"]: similar_answers(conn, it) for it in items}
    hist = [dict(h, d=json.loads(h["data"])) for h in
            conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY ts", (att["user_id"],))]
    return render(request, "t_attempt.html", user=u, att=att, items=items, viol=viol, mx=setting(conn, "max_per_q"),
                  strikes=strikes, deduct=calc_deduct(conn, att, strikes), hist=hist,
                  suggest=default_carry(conn, att), left=max(0, int((att["deadline"] - time.time()) // 60)),
                  todo=conn.execute("SELECT COUNT(*) c FROM attempts WHERE graded=0 AND rejected=0 AND submitted_at IS NOT NULL").fetchone()["c"],
                  carry=att["carry"] or 0, dur=setting(conn, "duration_min"), labels=KIND_LABELS,
                  flags=[v for v in viol if v["kind"] in FLAG_KINDS], sims=sims, chart=typing_chart(conn, att, viol))


def shingles(text):
    w = re.findall(r"\w+", (text or "").lower())
    return {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}


def similar_answers(conn, it):
    """Shu savolga boshqa talabalar yozgan javoblardan eng o'xshashlari (so'z 3-gramma Jaccard)."""
    if len((it["answer"] or "").strip()) < SIM_MIN:
        return []
    mine, out = shingles(it["answer"]), []
    for r in conn.execute("SELECT aq.answer, u.name, a.id aid FROM attempt_q aq JOIN attempts a ON a.id=aq.attempt_id "
                          "JOIN users u ON u.id=a.user_id WHERE aq.question_id=? AND aq.attempt_id<>? AND LENGTH(aq.answer)>=?",
                          (it["question_id"], it["attempt_id"], SIM_MIN)):
        other = shingles(r["answer"])
        if mine and other:
            j = len(mine & other) / len(mine | other)
            if j >= SIM_FLAG:
                out.append({"name": r["name"], "aid": r["aid"], "pct": round(j * 100)})
    return sorted(out, key=lambda x: -x["pct"])[:5]


def typing_chart(conn, att, viol):
    """Javoblar hajmi vaqt bo'yicha (SVG nuqtalari): tabiiy yozish asta o'sadi, ko'chirilgan matn sakraydi."""
    snaps = conn.execute("SELECT ts, chars FROM snaps WHERE attempt_id=? ORDER BY ts", (att["id"],)).fetchall()
    if not snaps:
        return None
    t0 = att["started_at"]
    t1 = max(att["submitted_at"] or att["deadline"], snaps[-1]["ts"], t0 + 60)
    top = max(max(r["chars"] for r in snaps), 1)
    W, H = 600, 120
    X = lambda t: round(min(max(t - t0, 0), t1 - t0) / (t1 - t0) * W, 1)
    Y = lambda c: round(H - c / top * (H - 6), 1)
    pts = [(0, H)] + [(X(r["ts"]), Y(r["chars"])) for r in snaps]
    marks = [{"x": X(v["ts"]), "fast": v["kind"] == "fast_text"} for v in viol
             if v["penalty"] == 1 or v["kind"] == "fast_text"]
    return {"W": W, "H": H, "pts": " ".join(f"{x},{y}" for x, y in pts), "marks": marks, "top": top,
            "mins": round((t1 - t0) / 60)}


def calc_deduct(conn, att, strikes):
    """Jarima: har bir ogohlantirish uchun penalty_points; chetlatilsa jami 0 (alohida qayd etiladi)."""
    ms, pp = setting(conn, "max_strikes"), setting(conn, "penalty_points")
    return pp * min(strikes, ms - 1)


def default_carry(conn, att):
    """Qayta topshirishda taklif qilinadigan chegirma: oldingi chegirma + jarima x ogohlantirishlar."""
    return (att["carry"] or 0) + setting(conn, "penalty_points") * strike_count(conn, att["id"])


@app.post("/t/attempt/{aid}/grade")
async def teacher_grade(aid: int, request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    form = await request.form()
    att = conn.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not att:
        return back("/t/results", "Urinish topilmadi")
    if att["rejected"]:
        return back(f"/t/attempt/{aid}", "Bu ish qabul qilinmagan: baholab bo'lmaydi. Qayta topshirishga ruxsat bering yoki ishni qayta oching.")
    mx = setting(conn, "max_per_q")
    total = 0.0
    for r in conn.execute("SELECT aq.id, aq.answer, q.qtype, q.correct FROM attempt_q aq JOIN questions q ON q.id=aq.question_id "
                          "WHERE aq.attempt_id=?", (aid,)).fetchall():
        if r["qtype"] == "mcq":  # test savoli: ball javobga qarab, qo'lda o'zgarmaydi
            sc = float(mx) if str(r["answer"] or "").isdigit() and int(r["answer"]) == r["correct"] else 0.0
        else:
            try:
                sc = float(str(form.get(f"score_{r['id']}", "0")).replace(",", "."))
            except ValueError:
                sc = 0.0
        sc = max(0.0, min(float(mx), sc))
        total += sc
        conn.execute("UPDATE attempt_q SET score=?, comment=? WHERE id=?",
                     (sc, str(form.get(f"comment_{r['id']}", ""))[:1500], r["id"]))
    deduct = calc_deduct(conn, att, strike_count(conn, aid))
    final = 0.0 if att["disq"] else max(0.0, total - deduct - (att["carry"] or 0))
    conn.execute("UPDATE attempts SET total=?, deduct=?, comment=?, graded=1, graded_at=? WHERE id=?",
                 (final, deduct, str(form.get("comment", ""))[:2000], int(time.time()), aid))
    if form.get("next"):
        nxt = next_ungraded(conn, aid)
        if nxt:
            return back(f"/t/attempt/{nxt}", "Baholandi. Keyingi ish ochildi")
        return back("/t/review", "Baholandi. Tekshirilmagan ish qolmadi")
    return back("/t/review", "Baholandi")


def next_ungraded(conn, aid=None):
    """Tekshirilmagan (yuborilgan, baholanmagan) keyingi ish: guruh va ism tartibida, joriydan keyin."""
    rows = [r["id"] for r in conn.execute(
        "SELECT a.id FROM attempts a JOIN users u ON u.id=a.user_id WHERE a.graded=0 AND a.rejected=0 AND "
        "(a.submitted_at IS NOT NULL OR a.deadline < ?) ORDER BY u.grp, u.name", (int(time.time()),))]
    if aid in rows:
        i = rows.index(aid)
        rows = rows[i + 1:] + rows[:i]
    return rows[0] if rows else None


def do_retake(conn, aid, carry=None, new_q=True):
    """Eski urinishni tarixga ko`chiradi va talabaga qayta topshirishga ruxsat beradi.
    carry: keyingi natijadan ayriladigan ball (None = default_carry)."""
    att = conn.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not att:
        return None
    uid = att["user_id"]
    items = [dict(r, answer=answer_text(r)) for r in conn.execute(
        "SELECT aq.question_id, aq.pos, aq.answer, aq.score, aq.comment, aq.opt_order, q.text, q.qtype, q.options, q.correct "
        "FROM attempt_q aq JOIN questions q ON q.id=aq.question_id WHERE attempt_id=? ORDER BY pos", (aid,))]
    for i in items:
        for k in ("opt_order", "options", "correct", "qtype"):
            i.pop(k, None)
    snap = dict(att, strikes=strike_count(conn, aid), items=items,
                violations=[dict(r) for r in conn.execute("SELECT ts, kind, penalty FROM violations WHERE attempt_id=? ORDER BY ts", (aid,))])
    carry = default_carry(conn, att) if carry is None else max(0.0, carry)
    conn.execute("INSERT INTO history(user_id,ts,carry,data) VALUES(?,?,?,?)",
                 (uid, int(time.time()), carry, json.dumps(snap, ensure_ascii=False)))
    if new_q:
        seen = {i["question_id"] for i in items}
        for h in conn.execute("SELECT data FROM history WHERE user_id=?", (uid,)):
            seen |= {i["question_id"] for i in json.loads(h["data"]).get("items", [])}
        new = pick_questions(conn, setting(conn, "q_count"), avoid=seen)
        conn.execute("DELETE FROM assigned WHERE user_id=?", (uid,))
        for pos, qid in enumerate(new, 1):
            conn.execute("INSERT INTO assigned(user_id,question_id,pos) VALUES(?,?,?)", (uid, qid, pos))
    elif not conn.execute("SELECT 1 FROM assigned WHERE user_id=?", (uid,)).fetchone():
        for i in items:
            conn.execute("INSERT INTO assigned(user_id,question_id,pos) VALUES(?,?,?)", (uid, i["question_id"], i["pos"]))
    conn.execute("DELETE FROM violations WHERE attempt_id=?", (aid,))
    conn.execute("DELETE FROM snaps WHERE attempt_id=?", (aid,))
    conn.execute("DELETE FROM attempt_q WHERE attempt_id=?", (aid,))
    conn.execute("DELETE FROM attempts WHERE id=?", (aid,))
    # ustoz ruxsati: imtihon to'xtatilgan yoki yopilgan bo'lsa ham shu talaba boshlay oladi
    conn.execute("UPDATE users SET carry=?, retakes=COALESCE(retakes,0)+1, reopen=1 WHERE id=?", (carry, uid))
    return uid


def parse_carry(v):
    v = str(v or "").strip().replace(",", ".")
    try:
        return float(v) if v else None
    except ValueError:
        return None


@app.post("/t/attempt/{aid}/retake")
def teacher_retake(aid: int, u=Depends(require("teacher")), conn=Depends(get_db),
                   carry: str = Form(""), new_q: str = Form("")):
    conn.execute("BEGIN IMMEDIATE")
    try:
        uid = do_retake(conn, aid, parse_carry(carry), bool(new_q))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    if not uid:
        return back("/t/results", "Urinish topilmadi")
    c = conn.execute("SELECT name, carry FROM users WHERE id=?", (uid,)).fetchone()
    return back("/t/results", f"{c['name']}: qayta topshirishga ruxsat berildi, chegirma -{c['carry']:g} ball")


@app.post("/t/attempt/{aid}/reset")
def teacher_reset(aid: int, u=Depends(require("teacher")), conn=Depends(get_db)):
    """Eski tugma: chegirmasiz, o'sha savollar bilan qayta topshirish."""
    return teacher_retake(aid, u, conn, carry="0", new_q="")


def retake_many(conn, where, grp, carry, new_q):
    conn.execute("BEGIN IMMEDIATE")
    try:
        ids = [r["id"] for r in conn.execute(
            "SELECT a.id FROM attempts a JOIN users u ON u.id=a.user_id WHERE " + where + (" AND u.grp=?" if grp else ""),
            (grp,) if grp else ())]
        for aid in ids:
            do_retake(conn, aid, carry, new_q)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(ids)


@app.post("/t/retake-disq")
def teacher_retake_disq(u=Depends(require("teacher")), conn=Depends(get_db),
                        carry: str = Form(""), new_q: str = Form(""), grp: str = Form("")):
    n = retake_many(conn, "a.disq=1 AND a.rejected=0", grp, parse_carry(carry), bool(new_q))
    return back("/t/results", f"{n} ta chetlatilgan talabaga qayta topshirishga ruxsat berildi")


@app.post("/t/retake-rejected")
def teacher_retake_rejected(u=Depends(require("teacher")), conn=Depends(get_db),
                            carry: str = Form("0"), new_q: str = Form(""), grp: str = Form("")):
    """Imtihon to'xtatilganda qabul qilinmagan ishlar: talabalar qaytadan topshiradi (sukut bo'yicha chegirmasiz)."""
    n = retake_many(conn, "a.rejected=1", grp, parse_carry(carry) or 0.0, bool(new_q))
    return back("/t/results#rejected", f"{n} ta talabaga nazorat ishi qayta berildi: ular «Boshlash» ni bosib qaytadan yozadi")


@app.post("/t/stop")
def teacher_stop(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    """Imtihonni to'xtatish: shu paytgacha yuborilgan ishlar qabul qilinadi, hali yozayotganlarniki qabul qilinmaydi."""
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        # vaqti allaqachon tugagan ishlar o'z vaqtida yuborilgan hisoblanadi
        conn.execute("UPDATE attempts SET submitted_at=deadline WHERE submitted_at IS NULL AND deadline<=?", (now,))
        n = conn.execute("UPDATE attempts SET submitted_at=?, rejected=1 WHERE submitted_at IS NULL", (now,)).rowcount
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('stopped_at',?)", (str(now),))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    drop_settings(conn)
    to = urlparse(request.headers.get("referer") or "").path
    return back(to if to.startswith("/t") else "/t",
                f"Imtihon to'xtatildi. {n} ta yozilayotgan ish qabul qilinmadi" if n else
                "Imtihon to'xtatildi. Yozilayotgan ish yo'q edi")


@app.post("/t/resume")
def teacher_resume(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('stopped_at','0')")
    drop_settings(conn)
    to = urlparse(request.headers.get("referer") or "").path
    return back(to if to.startswith("/t") else "/t", "Imtihon qayta ochildi: kirmagan talabalar boshlay oladi")


@app.post("/t/attempt/{aid}/extend")
def teacher_extend(aid: int, u=Depends(require("teacher")), conn=Depends(get_db), minutes: int = Form(10)):
    """Vaqt qo`shish; yuborilgan yoki chetlatilgan (baholanmagan) ishni qayta ochish."""
    att = conn.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not att:
        return back("/t/results", "Urinish topilmadi")
    if att["graded"]:
        return back(f"/t/attempt/{aid}", "Baholangan ishni qayta ochib bo'lmaydi. Qayta topshirishdan foydalaning.")
    minutes = max(1, min(600, minutes))
    now = int(time.time())
    deadline = max(att["deadline"], now) + minutes * 60
    if att["disq"]:
        # chetlatishni bekor qilish: oxirgi jarimalar "kechirildi" (penalty=2), keyingi chiqishda yana chetlatiladi
        extra = strike_count(conn, aid) - (setting(conn, "max_strikes") - 1)
        if extra > 0:
            conn.execute("UPDATE violations SET penalty=2 WHERE id IN (SELECT id FROM violations WHERE attempt_id=? "
                         "AND penalty=1 ORDER BY ts DESC LIMIT ?)", (aid, extra))
    conn.execute("UPDATE attempts SET deadline=?, submitted_at=NULL, disq=0, rejected=0 WHERE id=?", (deadline, aid))
    msg = f"+{minutes} daqiqa qo'shildi" + (" va ish qayta ochildi" if att["submitted_at"] is not None else "")
    return back(f"/t/attempt/{aid}", msg)


@app.get("/t/export.csv")
def teacher_export(u=Depends(require("teacher")), conn=Depends(get_db)):
    rows = conn.execute(
        "SELECT u.grp, u.name, u.login, a.submitted_at, a.total, a.comment, a.graded, a.disq, a.deduct, a.carry, a.try_no, a.rejected, "
        "(SELECT COUNT(*) FROM violations v WHERE v.attempt_id=a.id AND v.penalty=1) viol "
        "FROM users u LEFT JOIN attempts a ON a.user_id=u.id WHERE u.role='student' ORDER BY u.grp, u.name").fetchall()
    mx = setting(conn, "max_per_q") * setting(conn, "q_count")
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Guruh", "Ism", "Login", "Holat", "Urinish", "Ball", f"Maks({mx})", "Baho", "Ogohlantirish",
                "Jarima", "Qayta topshirish chegirmasi", "Izoh"])
    for r in rows:
        st = ("Kirmagan" if r["try_no"] is None else "Yozmoqda" if r["submitted_at"] is None else
              "Qabul qilinmagan" if r["rejected"] else "Chetlatilgan" if r["disq"] else
              "Baholangan" if r["graded"] else "Tekshirilmagan")
        w.writerow([r["grp"] or "", r["name"], r["login"], st, r["try_no"] or "",
                    ("%g" % r["total"]) if r["graded"] else "", mx,
                    grade_of(r["total"], mx) if r["graded"] else "", r["viol"] if r["try_no"] else "",
                    ("%g" % r["deduct"]) if r["graded"] and r["deduct"] else "",
                    ("%g" % r["carry"]) if r["carry"] else "", r["comment"] or ""])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=natijalar.csv"})



@app.post("/t/publish")
def teacher_publish(request: Request, u=Depends(require("teacher")), conn=Depends(get_db), on: int = Form(...)):
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('results_published',?)", ("1" if on else "0",))
    drop_settings(conn)
    to = urlparse(request.headers.get("referer") or "").path  # tugma bosilgan sahifaga qaytadi
    return back(to if to.startswith("/t") else "/t",
                "Natijalar e'lon qilindi: o'quvchilar ball va izohlarni ko'radi" if on else "Natijalar o'quvchilardan yashirildi")


@app.post("/t/window")
def teacher_window(u=Depends(require("teacher")), conn=Depends(get_db),
                   open_at: str = Form(""), close_at: str = Form(""), clear: str = Form("")):
    try:
        o, c = (0, 0) if clear else (parse_local(open_at), parse_local(close_at))
    except ValueError:
        return back("/t/settings#window", "Sana yoki vaqt noto'g'ri kiritildi")
    if o and c and c <= o:
        return back("/t/settings#window", "Yopilish vaqti ochilish vaqtidan keyin bo'lishi kerak")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('open_at',?)", (str(o),))
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('close_at',?)", (str(c),))
    cut = 0
    if c:  # yozayotganlarning vaqti ham yopilish vaqtidan oshmaydi
        cut = conn.execute("UPDATE attempts SET deadline=? WHERE submitted_at IS NULL AND deadline>?", (c, c)).rowcount
    conn.execute("COMMIT")
    drop_settings(conn)
    if clear:
        return back("/t/settings#window", "Vaqt cheklovi olib tashlandi: imtihon doim ochiq")
    msg = "Imtihon vaqti saqlandi" + (f": {fmt_ts(o, '%d.%m %H:%M')} da ochiladi" if o else "") + \
          (f", {fmt_ts(c, '%d.%m %H:%M')} da yopiladi" if c else "") + (f". {cut} ta yozayotgan talaba vaqti qisqardi" if cut else "")
    return back("/t/settings#window", msg)


@app.post("/t/password")
def teacher_password(request: Request, u=Depends(require("teacher")), conn=Depends(get_db),
                     current: str = Form(...), new: str = Form(...), confirm: str = Form(...)):
    if not secrets.compare_digest(u["pw_hash"], hash_pw(current, u["salt"])):
        return back("/t/settings#security", "Joriy parol noto'g'ri")
    if new != confirm:
        return back("/t/settings#security", "Yangi parol va takrori mos emas")
    if len(new) < 8 or new.isdigit() or new.isalpha():
        return back("/t/settings#security", "Parol kamida 8 belgi bo'lsin va harf hamda raqamdan iborat bo'lsin")
    salt = secrets.token_hex(16)
    sync_pw(conn, u, salt, hash_pw(new, salt), None)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE users SET salt=?, pw_hash=?, pw_plain=NULL WHERE id=?", (salt, hash_pw(new, salt), u["id"]))
    # boshqa qurilmalardagi ustoz sessiyalari yopiladi, joriy sessiya qoladi
    conn.execute("DELETE FROM sessions WHERE user_id=? AND token<>?", (u["id"], request.cookies.get("sid", "")))
    conn.execute("COMMIT")
    return back("/t/settings#security", "Parol o'zgartirildi. Boshqa qurilmalardagi ustoz sessiyalari yopildi")


# ---- zaxira ----
# nusxalar gzip bilan siqiladi (.db.gz, ~5-10 barobar kichik); eski siqilmagan .db nusxalar ham taniladi
_BK_NAME = re.compile(r"^nazorat_(kunlik|qolda)_[0-9_-]+\.db(\.gz)?$")


def backup_dir(tenant=""):
    return BACKUP_DIR / tenant if tenant else BACKUP_DIR


def gzip_db(src, dst):
    """Tekshirilgan SQLite nusxani siqadi: avval vaqtinchalik faylga, ochib solishtirib, keyin joyiga. src o'chiriladi."""
    tmp = dst.with_name(dst.name + ".tmp")
    with open(src, "rb") as fi, gzip.open(tmp, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
    with gzip.open(tmp, "rb") as fz, open(src, "rb") as fi:  # siqilgan nusxa aslidan bayt-bayt farq qilmasin
        while True:
            a, b = fz.read(1 << 20), fi.read(1 << 20)
            if a != b:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"siqilgan nusxa mos kelmadi: {dst.name}")
            if not a:
                break
    os.replace(tmp, dst)
    Path(src).unlink(missing_ok=True)


def prune(bdir, prefix, keep):
    """Eng yangi `keep` tasi qoladi (siqilgan va siqilmaganlar birga sanaladi, sana bo'yicha). Vaqtinchalik fayllarga tegmaydi."""
    rx = re.compile(re.escape(prefix) + r"[0-9_-]+\.db(\.gz)?")
    files = sorted((f for f in bdir.glob(prefix + "*") if rx.fullmatch(f.name)), key=lambda f: f.name.removesuffix(".gz"))
    for old in files[:-keep] if keep else []:
        old.unlink(missing_ok=True)


def make_backup(kind="qolda", tenant=""):
    """SQLite backup API: ishlayotgan bazaning izchil nusxasi (yozuvchilarni to'xtatmaydi), yaxlitligi tekshirilib siqiladi."""
    bdir = backup_dir(tenant)
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = fmt_ts(time.time(), "%Y-%m-%d" if kind == "kunlik" else "%Y-%m-%d_%H-%M-%S")
    dst = bdir / f"nazorat_{kind}_{stamp}.db.gz"
    tmp = bdir / f"nazorat_{kind}_{stamp}.tmp"
    src = connect(tenant)
    out = sqlite3.connect(str(tmp))
    try:
        src.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")
        ok = out.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        out.close()
        src.close()
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"zaxira yaxlitligi buzilgan: {tenant or 'asosiy'}")
    gzip_db(tmp, dst)
    for k, keep in (("kunlik", BACKUP_KEEP), ("qolda", 10)):
        prune(bdir, f"nazorat_{k}_", keep)
    return dst.name


def platform_copy(dst):
    """Akkauntlar bazasining izchil nusxasi, yaxlitligi tekshirilib siqiladi (dst: ....db.gz)."""
    tmp = dst.with_name(dst.name.removesuffix(".gz").removesuffix(".db") + ".tmp")
    src, out = sqlite3.connect(PLATFORM_DB, timeout=30), sqlite3.connect(str(tmp))
    try:
        src.backup(out)
        ok = out.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        out.close()
        src.close()
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("platform zaxirasi yaxlitligi buzilgan")
    gzip_db(tmp, dst)


def compress_old_backups():
    """Bir martalik: oldin siqilmasdan saqlangan .db nusxalarni siqadi (mazmuni o'zgarmaydi)."""
    n = 0
    for f in list(BACKUP_DIR.rglob("*.db")):
        if _BK_NAME.match(f.name) or re.fullmatch(r"platform_(qolda_)?[0-9_-]+\.db", f.name):
            gz = f.with_name(f.name + ".gz")
            if not gz.exists():
                gzip_db(f, gz)
                n += 1
    return n


def list_backups(tenant=""):
    bdir = backup_dir(tenant)
    if not bdir.is_dir():
        return []
    files = [f for f in bdir.iterdir() if _BK_NAME.match(f.name)]
    return [{"name": f.name, "kb": max(1, f.stat().st_size // 1024), "ts": int(f.stat().st_mtime),
             "kind": "Kunlik" if "_kunlik_" in f.name else "Qo'lda"}
            for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)]


def backup_loop():
    """Har kuni bitta avtomatik zaxira. Bir nechta worker bo'lsa fayl qulfi bilan faqat bittasi yozadi."""
    try:
        import fcntl
    except ImportError:
        fcntl = None
    time.sleep(20)
    old_done = False
    while True:
        try:
            refresh_tenants()
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            if not old_done:  # ilova ishga tushganda bir marta: eski siqilmagan nusxalar
                with open(BACKUP_DIR / ".lock", "w") as lock:
                    if fcntl:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    n = compress_old_backups()
                    for t in list(TENANTS):
                        for k, keep in (("kunlik", BACKUP_KEEP), ("qolda", 10)):
                            prune(backup_dir(t), f"nazorat_{k}_", keep)
                    prune(BACKUP_DIR / "_platform", "platform_", BACKUP_KEEP)
                    if n:
                        print(f"[nazorat] eski zaxiralar siqildi: {n} ta", flush=True)
                old_done = True
            day = fmt_ts(time.time(), '%Y-%m-%d')
            for t in list(TENANTS):
                today = backup_dir(t) / f"nazorat_kunlik_{day}.db"
                if not (today.exists() or today.with_name(today.name + ".gz").exists()):
                    with open(BACKUP_DIR / ".lock", "w") as lock:
                        if fcntl:
                            fcntl.flock(lock, fcntl.LOCK_EX)
                        if not (today.exists() or today.with_name(today.name + ".gz").exists()):
                            print("[nazorat] kunlik zaxira:", t or "asosiy", make_backup("kunlik", t), flush=True)
            pdir = BACKUP_DIR / "_platform"  # akkauntlar va obunalar ro'yxati
            pday = pdir / f"platform_{day}.db.gz"
            if not (pday.exists() or (pdir / f"platform_{day}.db").exists()):
                pdir.mkdir(parents=True, exist_ok=True)
                with open(BACKUP_DIR / ".lock", "w") as lock:
                    if fcntl:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    if not (pday.exists() or (pdir / f"platform_{day}.db").exists()):
                        platform_copy(pday)
                        prune(pdir, "platform_", BACKUP_KEEP)
                        clean_trials()  # kuniga bir marta, zaxiradan keyin
        except Exception as e:  # zaxira xatosi ilovani to'xtatmasin
            print("[nazorat] zaxira xatosi:", e, flush=True)
        time.sleep(600)


@app.post("/t/backup")
def teacher_backup(request: Request, u=Depends(require("teacher"))):
    name = make_backup("qolda", tenant_of(request))
    return back("/t/settings#backup", f"Zaxira olindi: {name}")


@app.get("/t/backup/{name}")
def teacher_backup_file(name: str, request: Request, u=Depends(require("teacher"))):
    f = backup_dir(tenant_of(request)) / name
    if not _BK_NAME.match(name) or not f.is_file():
        return back("/t/settings#backup", "Zaxira fayli topilmadi")
    if name.endswith(".gz"):  # ustoz odatdagidek ochiladigan .db faylni oladi
        def stream():
            with gzip.open(f, "rb") as z:
                while chunk := z.read(1 << 20):
                    yield chunk
        return StreamingResponse(stream(), media_type="application/octet-stream",
                                 headers={"content-disposition": f'attachment; filename="{name[:-3]}"'})
    return FileResponse(f, media_type="application/octet-stream", filename=name)


# ---- Excel hisobot ----
@app.get("/t/export.xlsx")
def teacher_export_xlsx(u=Depends(require("teacher")), conn=Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    rows, stats = results_data(conn)
    cfg = load_cfg(conn)
    qn, mq = cfg["q_count"], cfg["max_per_q"]
    mx = qn * mq
    scores = {}
    for r in conn.execute("SELECT attempt_id, pos, score FROM attempt_q"):
        scores.setdefault(r["attempt_id"], {})[r["pos"]] = r["score"]
    extra = {r["id"]: r for r in conn.execute("SELECT id, deduct, comment FROM attempts")}

    title = cfg["exam_title"] or "Nazorat ishi"
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(bold=True, color="FFFFFF")
    thin = Side(style="thin", color="C9D1DD")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    gfill = {5: "D1FAE5", 4: "DBEAFE", 3: "FEF3C7", 2: "FEE2E2"}
    sfill = {"Baholangan": "D1FAE5", "Tekshirilmagan": "FEF3C7", "Chetlatilgan": "FEE2E2", "Yozmoqda": "E0E7FF",
             "Qabul qilinmagan": "FECACA"}

    def table(ws, top, headers, data, widths):
        ws.cell(row=1, column=1, value=title).font = Font(bold=True, size=14)
        ws.cell(row=2, column=1, value=f"Hisobot: {fmt_ts(time.time(), '%d.%m.%Y %H:%M')} · maks. ball {mx}").font = Font(color="6B7280")
        for j, h in enumerate(headers, 1):
            c = ws.cell(row=top, column=j, value=h)
            c.fill, c.font, c.border = head_fill, head_font, box
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[top].height = 32
        for i, row in enumerate(data, top + 1):
            for j, v in enumerate(row, 1):
                c = ws.cell(row=i, column=j, value=v)
                c.border = box
                c.alignment = Alignment(vertical="center", wrap_text=isinstance(v, str) and len(v) > 40)
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = ws.cell(row=top + 1, column=1)
        if data:
            ws.auto_filter.ref = f"A{top}:{get_column_letter(len(headers))}{top + len(data)}"

    wb = Workbook()
    ws = wb.active
    ws.title = "Natijalar"
    heads = ["№", "Guruh", "F.I.Sh.", "Login", "Holat", "Urinish"] + [f"{k}-savol" for k in range(1, qn + 1)] + \
            ["Jarima", "Chegirma", f"Yakuniy ball ({mx})", "Baho", "Ogohlantirish", "Boshladi", "Yubordi", "Ustoz izohi"]
    data = []
    for n, r in enumerate(rows, 1):
        sc = scores.get(r["aid"], {})
        ex = extra.get(r["aid"])
        g = grade_of(r["total"], mx) if r["graded"] else None
        data.append([n, r["grp"] or "", r["name"], r["login"], r["state"], r["try_no"] or None]
                    + [sc.get(k) if r["graded"] else None for k in range(1, qn + 1)]
                    + [(ex["deduct"] or None) if ex and r["graded"] else None, r["carry"] or None,
                       r["total"] if r["graded"] else None, g, r["viol"] if r["aid"] else None,
                       fmt_ts(r["started_at"], "%d.%m.%Y %H:%M") if r["started_at"] else None,
                       fmt_ts(r["submitted_at"], "%d.%m.%Y %H:%M") if r["submitted_at"] else None,
                       (ex["comment"] or None) if ex else None])
    table(ws, 4, heads, data, [5, 9, 34, 22, 15, 8] + [8] * qn + [8, 9, 12, 7, 12, 16, 16, 40])
    gcol, tcol, scol = 6 + qn + 4, 6 + qn + 3, 5
    for i, row in enumerate(data, 5):
        st = row[4]
        if st in sfill:
            ws.cell(row=i, column=scol).fill = PatternFill("solid", fgColor=sfill[st])
        g = row[gcol - 1]
        if g:
            c = ws.cell(row=i, column=gcol)
            c.fill, c.font = PatternFill("solid", fgColor=gfill[g]), Font(bold=True)
            c.alignment = Alignment(horizontal="center")
        ws.cell(row=i, column=tcol).font = Font(bold=True)
        for j in range(7, 7 + qn + 3):
            ws.cell(row=i, column=j).number_format = "0.##"

    # guruhlar
    wg = wb.create_sheet("Guruhlar")
    gdata = []
    for grp in sorted({r["grp"] or "—" for r in rows}, key=lambda g: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", g)]):
        gr = [r for r in rows if (r["grp"] or "—") == grp]
        tt = [r["total"] for r in gr if r["graded"]]
        gg = [grade_of(t, mx) for t in tt]
        gdata.append([grp, len(gr), sum(1 for r in gr if r["state"] in SUBMITTED), len(tt),
                      round(sum(tt) / len(tt), 1) if tt else None, max(tt) if tt else None, min(tt) if tt else None,
                      gg.count(5), gg.count(4), gg.count(3), gg.count(2),
                      round(sum(1 for g in gg if g >= 3) / len(gg) * 100) if gg else None])
    table(wg, 4, ["Guruh", "Talabalar", "Topshirdi", "Baholandi", "O'rtacha", "Eng yuqori", "Eng past",
                  "5", "4", "3", "2", "O'zlashtirish %"], gdata, [12, 11, 11, 11, 10, 11, 10, 6, 6, 6, 6, 15])

    # baholar va taqsimot (diagramma bilan)
    wd = wb.create_sheet("Taqsimot")
    tt = [r["total"] for r in rows if r["graded"]]
    step = mx / 10 if mx else 10
    bins = []
    for i in range(10):
        lo, hi = i * step, (i + 1) * step
        bins.append([f"{lo:g}–{hi:g}", sum(1 for t in tt if lo <= t < hi or (i == 9 and t >= hi))])
    table(wd, 4, ["Ball oralig'i", "Talabalar soni"], bins, [16, 16])
    gl = [["5 (a'lo)", 0], ["4 (yaxshi)", 0], ["3 (qoniqarli)", 0], ["2 (qoniqarsiz)", 0]]
    for t in tt:
        gl[5 - grade_of(t, mx)][1] += 1
    for j, h in enumerate(["Baho", "Soni"], 4):
        c = wd.cell(row=4, column=j, value=h)
        c.fill, c.font, c.border = head_fill, head_font, box
    for i, (k, v) in enumerate(gl, 5):
        wd.cell(row=i, column=4, value=k).border = box
        wd.cell(row=i, column=5, value=v).border = box
    wd.column_dimensions["D"].width, wd.column_dimensions["E"].width = 16, 10
    if tt:
        ch = BarChart()
        ch.title, ch.y_axis.title, ch.x_axis.title = "Ballar taqsimoti", "Talabalar", "Ball"
        ch.add_data(Reference(wd, min_col=2, min_row=4, max_row=14), titles_from_data=True)
        ch.set_categories(Reference(wd, min_col=1, min_row=5, max_row=14))
        ch.legend = None
        ch.height, ch.width = 8, 16
        wd.add_chart(ch, "G4")

    buf = io.BytesIO()
    wb.save(buf)
    fname = f"natijalar_{fmt_ts(time.time(), '%Y-%m-%d_%H-%M')}.xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename={fname}"})


# ---------------- ustoz: obuna holati ----------------
ADMIN_CONTACT = os.environ.get("ADMIN_CONTACT", "")  # obuna uchun bog'lanish (telefon yoki Telegram), sahifada ko'rinadi


@app.get("/t/obuna")
def teacher_subscription(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    acc = account(conn.tenant)
    return render(request, "t_obuna.html", user=u, acc=acc, used=students_used(acc["keys"]),
                  subjects=len(acc["keys"]), contact=ADMIN_CONTACT)


# ---------------- super admin paneli ----------------
# Login va parol faqat muhit o'zgaruvchisida (Railway Variables): SUPERADMIN_LOGIN, SUPERADMIN_PASSWORD (kamida 12 belgi).
# Ular berilmagan bo'lsa /admin umuman yo'q (404).
from fastapi import HTTPException

ADMIN_LOGIN = os.environ.get("SUPERADMIN_LOGIN", "").strip().lower()
_ADMIN_SALT = secrets.token_hex(16)
_ADMIN_HASH = (hash_pw(os.environ.get("SUPERADMIN_PASSWORD", ""), _ADMIN_SALT)
               if ADMIN_LOGIN and len(os.environ.get("SUPERADMIN_PASSWORD", "")) >= 12 else None)
if ADMIN_LOGIN and not _ADMIN_HASH:
    print("[nazorat] SUPERADMIN_PASSWORD kamida 12 belgi bo'lishi kerak: super admin paneli o'chiq", flush=True)
ADMIN_TTL = 8 * 3600
ADMIN_FAILS = 5  # 15 daqiqada bitta IP dan shuncha xato: keyin blok


class AdminRedir(Exception):
    pass


@app.exception_handler(AdminRedir)
async def _admin_redir(request, exc):
    return RedirectResponse("/admin/login", status_code=303)


def _tok_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()  # bazada token emas, uning xeshi: zaxira qo'lga tushsa ham kirib bo'lmaydi


def same_origin(request):
    """Boshqa saytdan yuborilgan forma (CSRF) rad etiladi."""
    o = request.headers.get("origin")
    if o and urlparse(o).netloc != request.headers.get("host"):
        raise HTTPException(403)


def require_admin(request: Request):
    if not _ADMIN_HASH:
        raise HTTPException(404)
    tok = request.cookies.get("adm")
    p = pconn()
    try:
        ok = tok and p.execute("SELECT 1 FROM admin_sessions WHERE token=? AND created>?",
                               (_tok_hash(tok), int(time.time()) - ADMIN_TTL)).fetchone()
    finally:
        p.close()
    if not ok:
        raise AdminRedir()
    if request.method == "POST":
        same_origin(request)
    return ADMIN_LOGIN


def last_activity(keys):
    t = 0
    for k in keys:
        if live(k):
            c = pooled(k)
            try:
                t = max(t, c.execute("SELECT MAX(x) FROM (SELECT MAX(created) x FROM sessions UNION ALL "
                                     "SELECT MAX(started_at) FROM attempts)").fetchone()[0] or 0)
            finally:
                unpool(c)
    return t


def account_rows(aid=None):
    p = pconn()
    try:
        rows = p.execute("SELECT * FROM accounts" + (" WHERE id=?" if aid else " ORDER BY id DESC"), (aid,) if aid else ()).fetchall()
        keys = {}
        for r in p.execute("SELECT key, account_id FROM tenants ORDER BY key"):
            keys.setdefault(r["account_id"], []).append(r["key"])
    finally:
        p.close()
    refresh_tenants()
    out = []
    for r in rows:
        ks = [k for k in keys.get(r["id"], []) if live(k)]
        d = sub_info(r, ks)
        t = teacher_of(ks[0]) if ks else None
        d.update(login=t["login"] if t else "—", students=students_used(ks), subjects=[(k, exam_title(k)) for k in ks],
                 last=last_activity(ks))
        out.append(d)
    return out


def admin_int(v, lo=0, hi=100000):
    try:
        return min(hi, max(lo, int(v)))
    except (TypeError, ValueError):
        return lo


def alog(action, info="", ip="", dedup=0):
    """Admin va xavfsizlik jurnali (platform.db). Jurnal xatosi asosiy amalni to'xtatmaydi."""
    now = int(time.time())
    try:
        p = pconn()
        try:
            if dedup and p.execute("SELECT 1 FROM admin_log WHERE action=? AND info=? AND ip=? AND ts>?",
                                   (action, info[:300], ip[:64], now - dedup)).fetchone():
                return
            p.execute("INSERT INTO admin_log(ts, ip, action, info) VALUES(?,?,?,?)", (now, ip[:64], action[:80], info[:300]))
            if secrets.randbelow(50) == 0:
                p.execute("DELETE FROM admin_log WHERE ts<?", (now - 365 * DAY,))
        finally:
            p.close()
    except sqlite3.Error as e:
        print("[nazorat] jurnal xatosi:", e, flush=True)


def log_action(p, aid, action, note=""):
    p.execute("INSERT INTO payments(account_id, ts, action, note) VALUES(?,?,?,?)", (aid, int(time.time()), action, note[:300]))


def create_account(name, phone, subject, login, max_students, max_subjects, months, note="", source="admin", pw=None):
    """Yangi ustoz: alohida baza + akkaunt. Natija: ({id, login, pw, key}, None) yoki (None, xato)."""
    name, subject = " ".join(name.split())[:120], " ".join(subject.split())[:120]
    if not name or not subject:
        return None, "Ism va fan kiritilishi shart"
    login = (login or "").strip().lower()
    if login and not re.fullmatch(r"[a-z0-9._-]{3,40}", login):
        return None, "Login noto'g'ri (3-40 belgi: lotin harf, raqam, . _ -)"
    if not login:
        base = (slug(name.split()[0]) or "ustoz")[:20]
        login = base
        while login_taken(login):
            login = f"{base}{secrets.randbelow(900) + 100}"
    elif login_taken(login):
        return None, f"Login band: {login}"
    pw = pw or gen_teacher_pw(name)
    key = new_key()

    def fill(c):
        add_user(c, "teacher", name, login, pw, keep_plain=False)
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exam_title',?)", (subject,))
    build_tenant(key, fill)
    now = int(time.time())
    p = pconn()
    try:
        p.execute("BEGIN IMMEDIATE")
        aid = p.execute("INSERT INTO accounts(name, phone, subject, note, max_students, max_subjects, expires_at, source, created) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (name, (phone or "").strip()[:40], subject, (note or "").strip()[:500],
                                                     max_students, max_subjects, now + months * 30 * DAY if months else 0, source, now)).lastrowid
        p.execute("INSERT INTO tenants(key, account_id) VALUES(?,?)", (key, aid))
        log_action(p, aid, "Yaratildi", f"{months} oy" if months else "muddatsiz")
        p.execute("COMMIT")
    finally:
        p.close()
    return {"id": aid, "login": login, "pw": pw, "key": key}, None


def admin_render(request, name, **ctx):
    canon = os.environ.get("CANONICAL_HOST")
    return render(request, name, admin_login=ADMIN_LOGIN, site=f"https://{canon}" if canon else str(request.base_url).rstrip("/"), **ctx)


@app.get("/admin/login")
def admin_login_page(request: Request):
    if not _ADMIN_HASH:
        raise HTTPException(404)
    return render(request, "a_login.html", error=None)


@app.post("/admin/login")
def admin_login(request: Request, login: str = Form(...), password: str = Form(...)):
    if not _ADMIN_HASH:
        raise HTTPException(404)
    same_origin(request)
    ip, now = client_ip(request), int(time.time())
    main = pooled("")
    try:
        if main.execute("SELECT COUNT(*) FROM login_fails WHERE k=? AND ts>?", (f"{ip}|@admin", now - 900)).fetchone()[0] >= ADMIN_FAILS:
            alog("Admin kirishi bloklandi", "15 daqiqada ko'p xato", ip, dedup=300)
            return render(request, "a_login.html", error="Juda ko'p urinish. 15 daqiqadan keyin qayta urining.")
        good = secrets.compare_digest(hash_pw(password, _ADMIN_SALT), _ADMIN_HASH)
        if not (good and secrets.compare_digest(login.strip().lower(), ADMIN_LOGIN)):
            main.execute("INSERT INTO login_fails(k, ts) VALUES(?,?)", (f"{ip}|@admin", now))
            print(f"[nazorat] super admin: noto'g'ri kirish, IP {ip}", flush=True)
            alog("Admin: noto'g'ri parol", f"login: {login.strip().lower()[:40]}", ip)
            return render(request, "a_login.html", error="Login yoki parol noto'g'ri")
        main.execute("DELETE FROM login_fails WHERE k=?", (f"{ip}|@admin",))
    finally:
        unpool(main)
    tok = secrets.token_urlsafe(32)
    p = pconn()
    try:
        p.execute("DELETE FROM admin_sessions WHERE created<?", (now - ADMIN_TTL,))
        p.execute("INSERT INTO admin_sessions(token, created) VALUES(?,?)", (_tok_hash(tok), now))
    finally:
        p.close()
    print(f"[nazorat] super admin kirdi, IP {ip}", flush=True)
    alog("Admin kirdi", "", ip)
    r = RedirectResponse("/admin", status_code=303)
    r.set_cookie("adm", tok, httponly=True, samesite="strict", max_age=ADMIN_TTL, secure=COOKIE_SECURE, path="/admin")
    return r


@app.post("/admin/logout")
def admin_logout(request: Request, _=Depends(require_admin)):
    p = pconn()
    try:
        p.execute("DELETE FROM admin_sessions WHERE token=?", (_tok_hash(request.cookies.get("adm", "")),))
    finally:
        p.close()
    alog("Admin chiqdi", "", client_ip(request))
    r = RedirectResponse("/admin/login", status_code=303)
    r.delete_cookie("adm", path="/admin")
    return r


@app.get("/admin")
def admin_home(request: Request, _=Depends(require_admin)):
    rows, now = account_rows(), time.time()
    kp = {"all": len(rows), "active": sum(r["active"] for r in rows),
          "soon": sum(1 for r in rows if r["active"] and r["expires_at"] and r["expires_at"] - now <= 7 * DAY),
          "off": sum(not r["active"] for r in rows), "students": sum(r["students"] for r in rows),
          "trial": sum(1 for r in rows if r["source"] == "signup" and r["active"])}
    return admin_render(request, "a_home.html", rows=rows, kp=kp)


@app.get("/admin/new")
def admin_new_page(request: Request, _=Depends(require_admin)):
    return admin_render(request, "a_new.html", error=None, f={})


@app.post("/admin/new")
def admin_new(request: Request, _=Depends(require_admin), name: str = Form(""), phone: str = Form(""), subject: str = Form(""),
              login: str = Form(""), max_students: str = Form("100"), max_subjects: str = Form("1"), months: str = Form("1"),
              note: str = Form("")):
    res, err = create_account(name, phone, subject, login, admin_int(max_students), admin_int(max_subjects, 0, 100),
                              admin_int(months, 0, 36), note)
    if err:
        return admin_render(request, "a_new.html", error=err, f=dict(name=name, phone=phone, subject=subject, login=login,
                            max_students=max_students, max_subjects=max_subjects, months=months, note=note))
    # parol faqat shu javobda ko'rinadi (manzil satriga yoki bazaga ochiq holda yozilmaydi)
    return admin_render(request, "a_created.html", res=res, acc=account_rows(res["id"])[0], title="Ustoz yaratildi")


def admin_acc(aid):
    rows = account_rows(aid)
    if not rows:
        raise HTTPException(404)
    return rows[0]


@app.get("/admin/a/{aid}")
def admin_account(aid: int, request: Request, _=Depends(require_admin)):
    acc = admin_acc(aid)
    p = pconn()
    try:
        log = p.execute("SELECT * FROM payments WHERE account_id=? ORDER BY id DESC LIMIT 50", (aid,)).fetchall()
    finally:
        p.close()
    return admin_render(request, "a_account.html", acc=acc, log=log)


@app.post("/admin/a/{aid}/edit")
def admin_account_edit(aid: int, _=Depends(require_admin), name: str = Form(...), phone: str = Form(""), subject: str = Form(""),
                       note: str = Form(""), max_students: str = Form("0"), max_subjects: str = Form("0")):
    acc = admin_acc(aid)
    name = " ".join(name.split())[:120]
    if not name:
        return back(f"/admin/a/{aid}", "Ism bo'sh bo'lmasin")
    p = pconn()
    try:
        p.execute("UPDATE accounts SET name=?, phone=?, subject=?, note=?, max_students=?, max_subjects=? WHERE id=?",
                  (name, phone.strip()[:40], " ".join(subject.split())[:120], note.strip()[:500],
                   admin_int(max_students), admin_int(max_subjects, 0, 100), aid))
        log_action(p, aid, "Ma'lumot/chegara o'zgardi", f"o'quvchi {admin_int(max_students) or '∞'}, fan {admin_int(max_subjects, 0, 100) or '∞'}")
    finally:
        p.close()
    for k, _t in acc["subjects"]:  # ustozning paneldagi ismi ham
        c = pooled(k)
        try:
            c.execute("UPDATE users SET name=? WHERE role='teacher'", (name,))
        finally:
            unpool(c)
    drop_account(acc["keys"])
    return back(f"/admin/a/{aid}", "Saqlandi")


@app.post("/admin/a/{aid}/extend")
def admin_account_extend(aid: int, _=Depends(require_admin), months: str = Form("0"), until: str = Form(""),
                         unlimited: str = Form(""), note: str = Form("")):
    acc, now = admin_acc(aid), int(time.time())
    if unlimited:
        exp, what = 0, "Muddatsiz qilindi"
    elif until:
        try:
            exp = int(datetime.strptime(until, "%Y-%m-%d").replace(hour=23, minute=59, tzinfo=TZ).timestamp())
        except ValueError:
            return back(f"/admin/a/{aid}", "Sana noto'g'ri")
        what = f"Muddat: {fmt_ts(exp, '%d.%m.%Y')} gacha"
    else:
        m = admin_int(months, 0, 36)
        if not m:
            return back(f"/admin/a/{aid}", "Necha oy uzaytirishni tanlang")
        exp = max(now, acc["expires_at"] or now) + m * 30 * DAY
        what = f"+{m} oy ({fmt_ts(exp, '%d.%m.%Y')} gacha)"
    p = pconn()
    try:
        p.execute("UPDATE accounts SET expires_at=? WHERE id=?", (exp, aid))
        log_action(p, aid, what, note.strip())
    finally:
        p.close()
    drop_account(acc["keys"])
    return back(f"/admin/a/{aid}", what)


@app.post("/admin/a/{aid}/block")
def admin_account_block(aid: int, _=Depends(require_admin)):
    acc = admin_acc(aid)
    b = 0 if acc["blocked"] else 1
    p = pconn()
    try:
        p.execute("UPDATE accounts SET blocked=? WHERE id=?", (b, aid))
        log_action(p, aid, "Bloklandi" if b else "Blokdan chiqarildi")
    finally:
        p.close()
    drop_account(acc["keys"])
    return back(f"/admin/a/{aid}", "Bloklandi" if b else "Blokdan chiqarildi")


@app.post("/admin/a/{aid}/password")
def admin_account_password(aid: int, request: Request, _=Depends(require_admin)):
    acc = admin_acc(aid)
    pw, salt = gen_teacher_pw(acc["name"]), secrets.token_hex(16)
    h = hash_pw(pw, salt)
    for k, _t in acc["subjects"]:  # bog'langan fanlardagi nusxasi ham (bir parol bilan hammasiga kiradi)
        c = pooled(k)
        try:
            ids = [r[0] for r in c.execute("SELECT id FROM users WHERE role='teacher'")]
            c.execute("UPDATE users SET salt=?, pw_hash=?, pw_plain=NULL WHERE role='teacher'", (salt, h))
            c.executemany("DELETE FROM sessions WHERE user_id=?", [(i,) for i in ids])
        finally:
            unpool(c)
    p = pconn()
    try:
        log_action(p, aid, "Ustoz paroli yangilandi")
    finally:
        p.close()
    return admin_render(request, "a_created.html", res={"id": aid, "login": acc["login"], "pw": pw}, acc=admin_acc(aid),
                        title="Yangi parol")


# ---------------- bosh sahifa: narxlar, bog'lanish, statistika ----------------
DEFAULT_PLANS = [
    {"name": "Sinov", "price": "Bepul", "period": "7 kun", "hl": False,
     "features": ["30 tagacha o'quvchi", "1 ta fan", "Test va yozma savollar", "Barcha himoya imkoniyatlari"]},
    {"name": "Ustoz", "price": "", "period": "oyiga", "hl": True,
     "features": ["150 tagacha o'quvchi", "3 ta fan", "Avtomatik baholash", "Excel hisobot va kartochkalar"]},
    {"name": "Maktab / kollej", "price": "", "period": "oyiga", "hl": False,
     "features": ["Har ustozga alohida panel", "O'quvchilar soni kelishiladi", "O'rnatish va o'qitishda yordam"]},
]
_site = {"t": 0, "v": None}
_pstats = {"t": 0, "v": None}


def site_cfg():
    """Bosh sahifadagi narxlar va bog'lanish (super admin paneldan o'zgartiriladi), har worker'da 30 soniya xotirada."""
    if _site["v"] and time.time() - _site["t"] < 30:
        return _site["v"]
    p = pconn()
    try:
        v = {r["key"]: r["value"] for r in p.execute("SELECT key, value FROM psettings")}
    finally:
        p.close()
    try:
        plans = json.loads(v.get("plans") or "null") or DEFAULT_PLANS
    except ValueError:
        plans = DEFAULT_PLANS
    tg = (v.get("contact_tg") or "").strip().lstrip("@")
    gsc = (v.get("gsc_verify") or "").strip()
    cfg = {"phone": (v.get("contact_phone") or "").strip(), "tg": tg if re.fullmatch(r"[A-Za-z0-9_]{4,40}", tg) else "",
           "gsc": gsc if re.fullmatch(r"[A-Za-z0-9_-]{10,100}", gsc) else "",
           "plans": plans, "contact": ADMIN_CONTACT}
    _site.update(t=time.time(), v=cfg)
    return cfg


def platform_stats():
    """Haqiqiy raqamlar: barcha ustozlardagi o'quvchilar va topshirilgan ishlar (5 daqiqa xotirada)."""
    if _pstats["v"] and time.time() - _pstats["t"] < 300:
        return _pstats["v"]
    st = {"students": 0, "done": 0, "teachers": 0, "questions": 0}
    for t in [t for t in TENANTS if live(t)]:
        try:
            c = pooled(t)
            try:
                st["students"] += c.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0]
                st["done"] += c.execute("SELECT COUNT(*) FROM attempts WHERE submitted_at IS NOT NULL").fetchone()[0]
                st["questions"] += c.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
            finally:
                unpool(c)
        except (sqlite3.Error, KeyError):
            pass
    p = pconn()
    try:
        st["teachers"] = p.execute("SELECT COUNT(*) FROM accounts WHERE blocked=0").fetchone()[0]
    finally:
        p.close()
    _pstats.update(t=time.time(), v=st)
    return st


LEGAL_UPDATED = "2026-yil 12-dekabr"  # Maxfiylik siyosati va Foydalanish shartlari kuchga kirgan sana
PUBLIC_PAGES = ("/", "/register", "/demo", "/privacy", "/terms")


@app.get("/robots.txt")
def robots(request: Request):
    return Response("User-agent: *\nDisallow: /admin\nDisallow: /t\nDisallow: /s\nDisallow: /api\nAllow: /\n"
                    f"Sitemap: {site_url(request)}/sitemap.xml\n", media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap(request: Request):
    site = site_url(request)
    urls = "".join(f"<url><loc>{site}{p}</loc></url>" for p in PUBLIC_PAGES if p != "/register" or SIGNUP_ON)
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    + urls + "</urlset>", media_type="application/xml")


@app.get("/demo")
def demo_page(request: Request):
    """Ro'yxatdan o'tmasdan namunaviy nazorat ishi: hammasi brauzerda, serverga hech narsa yozilmaydi."""
    return render(request, "demo.html", signup=SIGNUP_ON)


@app.get("/privacy")
def privacy_page(request: Request):
    return render(request, "legal.html", kind="privacy", site=site_cfg(), updated=LEGAL_UPDATED)


@app.get("/terms")
def terms_page(request: Request):
    return render(request, "legal.html", kind="terms", site=site_cfg(), updated=LEGAL_UPDATED)


def admin_stats():
    """Barcha ustozlar bo'yicha faollik: faqat o'qish (COUNT so'rovlari)."""
    now = int(time.time())
    start = int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()) - 13 * DAY
    days = [{"d": fmt_ts(start + i * DAY, "%d.%m"), "n": 0} for i in range(14)]
    p = pconn()
    try:
        names = {r["key"]: (r["name"], r["account_id"]) for r in p.execute(
            "SELECT t.key, t.account_id, a.name FROM tenants t JOIN accounts a ON a.id=t.account_id")}
    finally:
        p.close()
    refresh_tenants()
    rows = []
    for t in sorted(TENANTS):
        if not live(t):
            continue
        try:
            c = pooled(t)
        except (sqlite3.Error, KeyError):
            continue
        try:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0] or 0
            r = {"key": t, "teacher": names.get(t, ("—", None))[0], "aid": names.get(t, ("—", None))[1],
                 "title": setting_s(c, "exam_title", "Nazorat ishi"),
                 "students": q("SELECT COUNT(*) FROM users WHERE role='student'"),
                 "questions": q("SELECT COUNT(*) FROM questions"),
                 "attempts": q("SELECT COUNT(*) FROM attempts"),
                 "submitted": q("SELECT COUNT(*) FROM attempts WHERE submitted_at IS NOT NULL"),
                 "graded": q("SELECT COUNT(*) FROM attempts WHERE graded=1"),
                 "writing": q("SELECT COUNT(*) FROM attempts WHERE submitted_at IS NULL AND deadline>?", now),
                 "week": q("SELECT COUNT(*) FROM attempts WHERE submitted_at>=?", now - 7 * DAY),
                 "last": q("SELECT MAX(x) FROM (SELECT MAX(created) x FROM sessions UNION ALL SELECT MAX(started_at) FROM attempts)")}
            for (ts,) in c.execute("SELECT submitted_at FROM attempts WHERE submitted_at>=?", (start,)):
                i = (ts - start) // DAY
                if 0 <= i < 14:
                    days[i]["n"] += 1
        finally:
            unpool(c)
        rows.append(r)
    tot = {k: sum(r[k] for r in rows) for k in ("students", "questions", "attempts", "submitted", "graded", "writing", "week")}
    tot["bases"] = len(rows)
    return rows, tot, days


@app.get("/admin/stats")
def admin_stats_page(request: Request, _=Depends(require_admin)):
    rows, tot, days = admin_stats()
    dmax = max([d["n"] for d in days] + [1])
    return admin_render(request, "a_stats.html", rows=rows, tot=tot, days=days, dmax=dmax)


@app.get("/admin/log")
def admin_log_page(request: Request, _=Depends(require_admin)):
    now = int(time.time())
    p = pconn()
    try:
        alogs = p.execute("SELECT * FROM admin_log ORDER BY id DESC LIMIT 150").fetchall()
        acts = p.execute("SELECT p.*, a.name FROM payments p LEFT JOIN accounts a ON a.id=p.account_id "
                         "ORDER BY p.id DESC LIMIT 100").fetchall()
        signups = p.execute("SELECT * FROM signups WHERE ts>? ORDER BY ts DESC LIMIT 100", (now - 7 * DAY,)).fetchall()
        sess = p.execute("SELECT COUNT(*) FROM admin_sessions WHERE created>?", (now - ADMIN_TTL,)).fetchone()[0]
    finally:
        p.close()
    main = pooled("")
    try:  # xato kirishlar serverda 1 soat saqlanadi (bloklash uchun)
        fails = []
        for r in main.execute("SELECT k, COUNT(*) n, MAX(ts) last FROM login_fails WHERE ts>? AND k NOT LIKE '%|*' "
                              "GROUP BY k ORDER BY n DESC, last DESC LIMIT 60", (now - 3600,)):
            ip, _, who = r["k"].rpartition("|")
            fails.append({"ip": ip, "who": "super admin" if who == "@admin" else who, "n": r["n"], "last": r["last"],
                          "blocked": r["n"] >= (ADMIN_FAILS if who == "@admin" else FAIL_PER_LOGIN)})
    finally:
        unpool(main)
    return admin_render(request, "a_log.html", alogs=alogs, acts=acts, signups=signups, fails=fails, sess=sess)


def backup_overview():
    refresh_tenants()
    p = pconn()
    try:
        names = {r["key"]: r["name"] for r in p.execute("SELECT t.key, a.name FROM tenants t JOIN accounts a ON a.id=t.account_id")}
    finally:
        p.close()
    out = []
    for t in sorted(TENANTS):
        if live(t):
            bk = list_backups(t)
            daily = next((dict(b, fresh=time.time() - b["ts"] < 1.5 * DAY) for b in bk if b["kind"] == "Kunlik"), None)
            out.append({"key": t, "teacher": names.get(t, "—"), "n": len(bk), "last": bk[0] if bk else None, "daily": daily,
                        "kb": sum(b["kb"] for b in bk)})
    pdir = BACKUP_DIR / "_platform"
    plat = sorted([f for f in pdir.rglob("platform_*") if re.fullmatch(r"platform_(qolda_)?[0-9_-]+\.db(\.gz)?", f.name)],
                  key=lambda f: f.stat().st_mtime, reverse=True) if pdir.is_dir() else []
    return out, [{"name": f.name, "kb": max(1, f.stat().st_size // 1024), "ts": int(f.stat().st_mtime)} for f in plat[:5]], len(plat)


@app.get("/admin/backups")
def admin_backups_page(request: Request, _=Depends(require_admin)):
    rows, plat, pn = backup_overview()
    return admin_render(request, "a_backups.html", rows=rows, plat=plat, pn=pn)


@app.post("/admin/backup")
def admin_backup_now(request: Request, _=Depends(require_admin)):
    """Hamma bazaning qo'lda zaxirasi + har birining yaxlitligini tekshirish (jonli bazaga faqat o'qish)."""
    refresh_tenants()
    ok, bad = 0, []
    for t in sorted(TENANTS):
        if not live(t):
            continue
        try:
            make_backup("qolda", t)  # nusxaning yaxlitligi siqishdan oldin tekshiriladi
            ok += 1
        except (sqlite3.Error, OSError, RuntimeError) as e:
            bad.append(f"{t or 'asosiy'} ({e})")
    try:  # akkauntlar bazasi: alohida papkada, kunlik zaxiralar hisobiga ta'sir qilmaydi
        qdir = BACKUP_DIR / "_platform" / "qolda"
        qdir.mkdir(parents=True, exist_ok=True)
        platform_copy(qdir / f"platform_qolda_{fmt_ts(time.time(), '%Y-%m-%d_%H-%M-%S')}.db.gz")
        prune(qdir, "platform_qolda_", 10)
    except (sqlite3.Error, OSError, RuntimeError) as e:
        bad.append(f"platform ({e})")
    msg = f"Zaxira olindi: {ok} ta baza, yaxlitlik tekshirildi" + (f". Muammo: {', '.join(bad)}" if bad else "")
    alog("Qo'lda zaxira", msg, client_ip(request))
    return back("/admin/backups", msg)


@app.get("/admin/site")
def admin_site_page(request: Request, _=Depends(require_admin)):
    return admin_render(request, "a_site.html", cfg=site_cfg())


@app.post("/admin/site")
async def admin_site(request: Request, _=Depends(require_admin)):
    form = await request.form()
    plans = []
    for i in range(3):
        name = " ".join(str(form.get(f"name_{i}", "")).split())[:40]
        if not name:
            continue
        plans.append({"name": name, "price": " ".join(str(form.get(f"price_{i}", "")).split())[:40],
                      "period": " ".join(str(form.get(f"period_{i}", "")).split())[:30], "hl": str(form.get("hl")) == str(i),
                      "features": [" ".join(x.split())[:80] for x in str(form.get(f"features_{i}", "")).splitlines() if x.strip()][:8]})
    tg = str(form.get("contact_tg", "")).strip().lstrip("@")[:40]
    if tg and not re.fullmatch(r"[A-Za-z0-9_]{4,40}", tg):
        return back("/admin/site", "Telegram nomi noto'g'ri (masalan: nazorat_admin)")
    gsc = str(form.get("gsc_verify", "")).strip()
    m = re.search(r'content=["\']([^"\']+)["\']', gsc)  # butun <meta ...> tegi qo'yilgan bo'lsa ham
    gsc = (m.group(1) if m else gsc).strip()[:100]
    if gsc and not re.fullmatch(r"[A-Za-z0-9_-]{10,100}", gsc):
        return back("/admin/site", "Search Console kodi noto'g'ri (Google bergan HTML teg yoki uning content qiymati)")
    p = pconn()
    try:
        for k, v in (("plans", json.dumps(plans or DEFAULT_PLANS, ensure_ascii=False)),
                     ("contact_phone", " ".join(str(form.get("contact_phone", "")).split())[:40]), ("contact_tg", tg),
                     ("gsc_verify", gsc)):
            p.execute("INSERT OR REPLACE INTO psettings(key, value) VALUES(?,?)", (k, v))
    finally:
        p.close()
    _site["v"] = None
    alog("Bosh sahifa sozlamalari o'zgardi", f"{len(plans)} ta tarif, telegram: {tg or '-'}", client_ip(request))
    return back("/admin/site", "Saqlandi: bosh sahifada darhol ko'rinadi")


# ---------------- o'zi ro'yxatdan o'tish: bepul sinov ----------------
# Himoya (CAPTCHA'siz): yashirin "tuzoq" maydon, formani juda tez yoki juda kech yuborish, bitta IP dan kuniga
# ko'pi bilan SIGNUP_PER_IP ta, butun sayt bo'yicha soatiga SIGNUP_PER_HOUR ta, bitta telefon raqamiga bitta sinov.
SIGNUP_ON = os.environ.get("SIGNUP_ENABLED", "1") == "1"
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "7"))
TRIAL_STUDENTS = int(os.environ.get("TRIAL_STUDENTS", "30"))
TRIAL_SUBJECTS = int(os.environ.get("TRIAL_SUBJECTS", "1"))
SIGNUP_PER_IP, SIGNUP_PER_HOUR, SIGNUP_PER_DAY = 3, 15, 60
FORM_MIN_SEC, FORM_MAX_SEC = 4, 2 * 3600


def form_token():
    ts = str(int(time.time()))
    return ts + "." + hmac.new(_PWK, b"form" + ts.encode(), hashlib.sha256).hexdigest()[:20]


def form_age(tok):
    """Forma qancha vaqt oldin ochilgan (soniya); token soxta bo'lsa None."""
    ts, _, sig = (tok or "").partition(".")
    if not ts.isdigit() or not hmac.compare_digest(sig, hmac.new(_PWK, b"form" + ts.encode(), hashlib.sha256).hexdigest()[:20]):
        return None
    return time.time() - int(ts)


def norm_phone(v):
    d = re.sub(r"\D", "", v or "")
    if len(d) == 9:
        d = "998" + d
    return "+" + d if len(d) == 12 and d.startswith("998") else None


def phone_used(phone):
    p = pconn()
    try:
        return any(norm_phone(r[0]) == phone for r in p.execute("SELECT phone FROM accounts WHERE phone IS NOT NULL AND phone<>''"))
    finally:
        p.close()


def signup_page(request, error=None, f=None):
    return render(request, "register.html", error=error, f=f or {}, tok=form_token(), days=TRIAL_DAYS,
                  students=TRIAL_STUDENTS, subjects=TRIAL_SUBJECTS)


@app.get("/register")
def register_page(request: Request):
    if not SIGNUP_ON:
        raise HTTPException(404)
    return signup_page(request)


@app.post("/register")
def register(request: Request, name: str = Form(""), phone: str = Form(""), subject: str = Form(""), org: str = Form(""),
             login: str = Form(""), password: str = Form(""), password2: str = Form(""), website: str = Form(""),
             tok: str = Form(""), agree: str = Form("")):
    if not SIGNUP_ON:
        raise HTTPException(404)
    same_origin(request)
    ip, now = client_ip(request), int(time.time())
    f = dict(name=name, phone=phone, subject=subject, org=org, login=login)
    p = pconn()
    try:
        by_ip = p.execute("SELECT COUNT(*) FROM signups WHERE ip=? AND ts>?", (ip, now - DAY)).fetchone()[0]
        by_hour = p.execute("SELECT COUNT(*) FROM signups WHERE ok=1 AND ts>?", (now - 3600,)).fetchone()[0]
        by_day = p.execute("SELECT COUNT(*) FROM signups WHERE ok=1 AND ts>?", (now - DAY,)).fetchone()[0]
        if by_ip >= SIGNUP_PER_IP or by_hour >= SIGNUP_PER_HOUR or by_day >= SIGNUP_PER_DAY:
            return signup_page(request, "Hozir ro'yxatdan o'tib bo'lmaydi. Birozdan keyin qayta urining yoki administratorga murojaat qiling.", f)
        age = form_age(tok)
        if website or age is None or age < FORM_MIN_SEC or age > FORM_MAX_SEC:
            # bot: hech narsa yaratilmaydi, lekin unga sababi aytilmaydi (urinishi IP chegarasiga sanaladi)
            p.execute("INSERT INTO signups(ip, ts, ok) VALUES(?,?,0)", (ip, now))
            print(f"[nazorat] ro'yxatdan o'tish: bot belgisi, IP {ip}", flush=True)
            if age is not None and age > FORM_MAX_SEC:
                return signup_page(request, "Sahifa juda uzoq ochiq turdi. Qayta yuboring.", f)
            return render(request, "register_done.html", fake=True)
    finally:
        p.close()
    name, subject = " ".join(name.split())[:120], " ".join(subject.split())[:120]
    ph = norm_phone(phone)
    err = ("Ism-familiyangizni to'liq yozing" if len(name) < 5 or len(name.split()) < 2 else
           "Telefon raqami noto'g'ri (masalan +998 90 123 45 67)" if not ph else
           "Fan nomini yozing" if len(subject) < 2 else
           "Parol kamida 8 belgi bo'lsin, harf va raqam aralash" if len(password) < 8 or password.isdigit() or password.isalpha() else
           "Parol va takrori mos emas" if password2 and password != password2 else
           "Foydalanish shartlariga rozilik bildiring" if not agree else
           "Bu telefon raqamiga sinov muddati allaqachon berilgan. Davom etish uchun administratorga murojaat qiling" if phone_used(ph) else None)
    if err:
        return signup_page(request, err, f)
    note = " ".join(org.split())[:200]
    res, err = create_account(name, ph, subject, login, TRIAL_STUDENTS, TRIAL_SUBJECTS, 0,
                              (note + " · " if note else "") + "o'zi ro'yxatdan o'tdi", source="signup", pw=password)
    if err:
        return signup_page(request, err, f)
    p = pconn()
    try:
        p.execute("UPDATE accounts SET expires_at=? WHERE id=?", (now + TRIAL_DAYS * DAY, res["id"]))
        log_action(p, res["id"], f"Bepul sinov: {TRIAL_DAYS} kun", f"IP {ip}")
        p.execute("INSERT INTO signups(ip, ts, ok, account_id) VALUES(?,?,1,?)", (ip, now, res["id"]))
    finally:
        p.close()
    print(f"[nazorat] yangi sinov akkaunti: {res['login']}, IP {ip}", flush=True)
    c = pooled(res["key"])
    try:  # darhol kiradi: login va parolni o'zi tanlagan
        u = c.execute("SELECT * FROM users WHERE role='teacher'").fetchone()
        return start_session(c, u, time.time(), "/t/welcome")
    finally:
        unpool(c)


@app.get("/t/welcome")
def teacher_welcome(request: Request, u=Depends(require("teacher")), conn=Depends(get_db)):
    return render(request, "t_welcome.html", user=u, acc=account(conn.tenant), site=site_url(request))


def clean_trials():
    """Muddati 30 kundan ko'proq oldin tugagan, umuman ishlatilmagan (o'quvchi ham, savol ham yo'q) va
    uzaytirilmagan sinov akkauntlari o'chiriladi. To'lov qilgan yoki biror narsa kiritgan akkauntga tegilmaydi."""
    now, removed = int(time.time()), 0
    p = pconn()
    try:
        rows = p.execute("SELECT a.id FROM accounts a WHERE a.source='signup' AND a.expires_at>0 AND a.expires_at<? "
                         "AND NOT EXISTS (SELECT 1 FROM payments x WHERE x.account_id=a.id AND x.action LIKE '+%')",
                         (now - 30 * DAY,)).fetchall()
        for (aid,) in rows:
            keys = [r[0] for r in p.execute("SELECT key FROM tenants WHERE account_id=?", (aid,))]
            used = False
            for k in keys:
                if k in TENANTS:
                    c = pooled(k)
                    try:
                        used = used or c.execute("SELECT (SELECT COUNT(*) FROM users WHERE role='student') + "
                                                 "(SELECT COUNT(*) FROM questions)").fetchone()[0] > 0
                    finally:
                        unpool(c)
            if used or not keys or any(not k.startswith("u") for k in keys):
                continue
            p.execute("DELETE FROM tenants WHERE account_id=?", (aid,))
            p.execute("UPDATE accounts SET blocked=1, note=COALESCE(note,'') || ' · ishlatilmagan sinov, tozalandi' WHERE id=?", (aid,))
            for k in keys:
                c = _pools.pop(k, None)
                while c and not c.empty():
                    c.get_nowait().close()
                path = Path(TENANTS.pop(k, str(Path(DB_PATH).parent / f"t_{k}.db")))
                for f in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
                    f.unlink(missing_ok=True)
            removed += 1
        p.execute("DELETE FROM signups WHERE ts<?", (now - 30 * DAY,))
    finally:
        p.close()
    if removed:
        print(f"[nazorat] ishlatilmagan sinov akkauntlari tozalandi: {removed}", flush=True)
    return removed


init_db()
