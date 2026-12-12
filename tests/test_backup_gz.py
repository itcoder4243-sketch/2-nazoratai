"""Siqilgan zaxiralar: .db.gz, yaxlitlik, 7 kunlik saqlash, eski .db nusxalarni siqish, ustoz yuklab olganda .db.
Ishga tushirish: python tests/test_backup_gz.py"""
import gzip, html, os, shutil, sqlite3, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup(n_students=60)
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def counts(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return c.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM questions),(SELECT COUNT(*) FROM attempts)").fetchone()[:]
    finally:
        c.close()


def unzip(src):
    out = os.path.join(tempfile.mkdtemp(), "x.db")
    with gzip.open(src, "rb") as z, open(out, "wb") as o:
        shutil.copyfileobj(z, o)
    return out


live = counts(A.DB_PATH)
bdir = A.backup_dir("")

# yangi zaxira: siqilgan, ichidagi ma'lumot jonli baza bilan bir xil
name = A.make_backup("qolda")
f = bdir / name
check("yangi zaxira .db.gz", name.endswith(".db.gz") and f.is_file())
raw = unzip(f)
check("siqilgan nusxa ochiladi, yaxlit", sqlite3.connect(raw).execute("PRAGMA integrity_check").fetchone()[0] == "ok")
check("yozuvlar soni jonli baza bilan bir xil", counts(raw) == live, (counts(raw), live))
check("siqilgan nusxa kichikroq", f.stat().st_size < os.path.getsize(raw), (f.stat().st_size, os.path.getsize(raw)))
check("vaqtinchalik fayl qolmadi", not list(bdir.glob("*.tmp")))

# ustoz yuklab oladi: odatdagi .db fayl
T = TestClient(A.app); T.post("/login", data={"login": "ustoz", "password": _seed.TEACHER_PW})
r = T.get(f"/t/backup/{name}")
check("yuklab olish: SQLite fayl", r.status_code == 200 and r.content[:15] == b"SQLite format 3")
check("yuklab olish: fayl nomi .db", 'filename="' + name[:-3] + '"' in r.headers.get("content-disposition", ""), r.headers.get("content-disposition"))
check("yuklab olingan fayl to'liq", len(r.content) == os.path.getsize(raw))
check("sozlamalarda nom .db ko'rinadi", name[:-3] + "</code>" in html.unescape(T.get("/t/settings").text))
check("noto'g'ri nom rad etiladi", b"SQLite" not in T.get("/t/backup/..%2Fnazorat.db.gz").content[:16])

# eski siqilmagan nusxalar: siqiladi, mazmuni o'zgarmaydi, eskilari 7 kunlikdan oshsa o'chadi
for d in range(1, 13):
    shutil.copy(raw, bdir / f"nazorat_kunlik_2026-11-{d:02d}.db")
(A.BACKUP_DIR / "_platform").mkdir(parents=True, exist_ok=True)
shutil.copy(A.PLATFORM_DB, A.BACKUP_DIR / "_platform" / "platform_2026-11-01.db")
n = A.compress_old_backups()
check("eski .db nusxalar siqildi", n >= 13 and not list(bdir.glob("nazorat_kunlik_*.db")), n)
check("siqilgan eski nusxa mazmuni bir xil", counts(unzip(bdir / "nazorat_kunlik_2026-11-05.db.gz")) == live)
A.prune(bdir, "nazorat_kunlik_", A.BACKUP_KEEP)
left = sorted(p.name for p in bdir.glob("nazorat_kunlik_*"))
check("kunlik: eng yangi 7 tasi qoldi", len(left) == 7 and left[0] == "nazorat_kunlik_2026-11-06.db.gz", left[:2])
check("qo'lda olingan nusxa saqlanadi", (bdir / name).is_file())
for i in range(12):
    A.make_backup("qolda") if i % 3 == 0 else None
check("qo'lda: 10 tadan oshmaydi", len(list(bdir.glob("nazorat_qolda_*"))) <= 10)

# kunlik avtomatik zaxira (backup_loop qismi) va platform nusxasi
A.make_backup("kunlik")
check("bugungi kunlik zaxira siqilgan", any(b["kind"] == "Kunlik" and b["name"].endswith(".gz") for b in A.list_backups()))
p = A.BACKUP_DIR / "_platform" / "platform_2026-12-31.db.gz"
A.platform_copy(p)
c = sqlite3.connect(unzip(p))
check("platform nusxasi siqilgan va ochiladi", c.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] >= 1)
c.close()

check("jonli baza o'zgarmadi", counts(A.DB_PATH) == live)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
