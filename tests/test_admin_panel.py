"""Super admin: statistika, xavfsizlik jurnali, zaxiralar sahifalari va admin harakatlari jurnali.
Ishga tushirish: python tests/test_admin_panel.py"""
import html, os, re, sys, sqlite3
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["SUPERADMIN_LOGIN"] = "bosh"
os.environ["SUPERADMIN_PASSWORD"] = "sinov-admin-parol-1"  # faqat sinov bazasi uchun
import _seed
A, rows = _seed.setup()
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def cl(ip):
    return TestClient(A.app, client=(ip, 1))


def txt(r):
    return html.unescape(r.text)


def alog():
    p = A.pconn()
    try:
        return [tuple(r) for r in p.execute("SELECT action, ip FROM admin_log ORDER BY id")]
    finally:
        p.close()


m = A.connect("")
before = m.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM attempts),(SELECT COUNT(*) FROM attempt_q)").fetchone()[:]

# kirmasdan yangi sahifalar yopiq
anon = cl("10.0.3.1")
for u in ("/admin/stats", "/admin/log", "/admin/backups"):
    check(f"kirmasdan {u} -> kirish sahifasi", anon.get(u, follow_redirects=False).headers.get("location") == "/admin/login")
check("kirmasdan zaxira olib bo'lmaydi", anon.post("/admin/backup", follow_redirects=False).headers.get("location") == "/admin/login")
T = cl("10.0.3.2"); T.post("/login", data={"login": "ustoz", "password": _seed.TEACHER_PW})
check("ustoz sessiyasi bilan statistika ochilmaydi", T.get("/admin/stats", follow_redirects=False).status_code == 303)

# admin kirishi jurnalga yoziladi (xato ham, to'g'ri ham)
cl("10.0.3.3").post("/admin/login", data={"login": "bosh", "password": "xato-parol"})
Ad = cl("10.0.3.4")
Ad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})
lg = alog()
check("noto'g'ri admin paroli jurnalda (IP bilan)", ("Admin: noto'g'ri parol", "10.0.3.3") in lg, lg)
check("admin kirishi jurnalda (IP bilan)", ("Admin kirdi", "10.0.3.4") in lg, lg)
check("jurnalda parol saqlanmaydi", "xato-parol" not in str(A.pconn().execute("SELECT * FROM admin_log").fetchall()[:]))

# menyu
h = Ad.get("/admin").text
check("menyuda yangi bo'limlar", all(x in h for x in ('href="/admin/stats"', 'href="/admin/log"', 'href="/admin/backups"')))

# statistika
r = Ad.get("/admin/stats"); s = txt(r)
check("statistika ochiladi", r.status_code == 200 and "Topshirilgan ishlar, so'nggi 14 kun" in s)
n_st = m.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0]
check("o'quvchilar soni bazadagidek", re.search(r"O'quvchilar</span><b>(\d+)</b>", s) and
      int(re.search(r"O'quvchilar</span><b>(\d+)</b>", s).group(1)) == n_st, n_st)
check("14 kunlik diagramma", s.count("<title>") >= 14)

# xavfsizlik jurnali
bad = cl("10.0.3.9")
for i in range(A.FAIL_PER_LOGIN + 1):
    bad.post("/login", data={"login": "yoq_login", "password": f"x{i}"})
s = txt(Ad.get("/admin/log"))
check("xavfsizlik jurnali ochiladi", "Xato kirishlar (so'nggi 1 soat)" in s and "Admin kirdi" in s)
check("xato kirishlar IP bo'yicha ko'rinadi", "10.0.3.9" in s and "yoq_login" in s)
check("ko'p xato: Bloklangan belgisi", "Bloklangan" in s)
check("bloklash jurnalga bir marta yozildi", [a for a, ip in alog() if a == "Kirish bloklandi"] == ["Kirish bloklandi"], alog())

# zaxiralar
s = txt(Ad.get("/admin/backups"))
check("zaxiralar sahifasi ochiladi", "Ustoz bazalari" in s and "Hozir zaxira olish" in s)
check("boshqa saytdan zaxira (CSRF) rad etiladi", Ad.post("/admin/backup", headers={"origin": "https://evil.example"}).status_code == 403)
r = Ad.post("/admin/backup")
check("qo'lda zaxira olindi va tekshirildi", r.url.path == "/admin/backups" and "yaxlitlik tekshirildi" in txt(r) and "Muammo" not in txt(r), txt(r)[:0])
bk = A.list_backups("")
check("asosiy baza zaxirasi bor", bk and bk[0]["kind"] == "Qo'lda")
import gzip, shutil, tempfile
check("zaxira siqilgan (.db.gz)", bk[0]["name"].endswith(".db.gz"))
plain = os.path.join(tempfile.mkdtemp(), "b.db")
with gzip.open(A.backup_dir('') / bk[0]['name'], "rb") as z, open(plain, "wb") as o:
    shutil.copyfileobj(z, o)
b = sqlite3.connect(f"file:{plain}?mode=ro", uri=True)
check("zaxirada yozuvlar soni jonli baza bilan bir xil",
      b.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM attempts),(SELECT COUNT(*) FROM attempt_q)").fetchone()[:] == before)
b.close()
check("platform zaxirasi alohida papkada", any((A.BACKUP_DIR / "_platform" / "qolda").glob("platform_qolda_*.db.gz")))
check("zaxira jurnalda", "Qo'lda zaxira" in [a for a, _ in alog()])

# sozlamalar o'zgarishi va chiqish jurnalda
Ad.post("/admin/site", data={"name_0": "Sinov", "price_0": "Bepul", "period_0": "7 kun", "features_0": "a", "hl": "0", "contact_tg": "", "contact_phone": ""})
check("bosh sahifa sozlamalari jurnalda", "Bosh sahifa sozlamalari o'zgardi" in [a for a, _ in alog()])
Ad.post("/admin/logout")
check("chiqish jurnalda", "Admin chiqdi" in [a for a, _ in alog()])

after = m.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM attempts),(SELECT COUNT(*) FROM attempt_q)").fetchone()[:]
check("ustoz bazasidagi ma'lumotlar o'zgarmadi", after == before, f"{before} -> {after}")
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
