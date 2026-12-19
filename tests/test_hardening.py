"""9-bosqich: boshqa sayt (shu jumladan *.kodx.uz subdomenlari) dan yuborilgan POST rad etiladi; HEAD so'rovi ishlaydi.
Ishga tushirish: python tests/test_hardening.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


H = "nazorat.kodx.uz"


def cl():
    return TestClient(A.app, base_url=f"http://{H}")


login = {"login": rows[0][2], "password": rows[0][3]}
r = cl().post("/login", data=login, headers={"origin": "https://evil.example"}, follow_redirects=False)
check("begona saytdan login formasi: 403", r.status_code == 403, r.status_code)
r = cl().post("/login", data=login, headers={"origin": "https://fizikatest.kodx.uz"}, follow_redirects=False)
check("qo'shni subdomendan (fizikatest.kodx.uz) forma: 403", r.status_code == 403, r.status_code)
r = cl().post("/login", data=login, headers={"sec-fetch-site": "same-site"}, follow_redirects=False)
check("Origin'siz, lekin brauzer 'same-site' desa: 403", r.status_code == 403, r.status_code)
r = cl().post("/login", data=login, headers={"origin": f"https://{H}", "sec-fetch-site": "same-origin"}, follow_redirects=False)
check("o'z saytidan login: ishlaydi", r.status_code == 303 and r.headers["location"] == "/s", r.status_code)
r = cl().post("/login", data=login, follow_redirects=False)
check("Origin'siz (eski brauzer, testlar): ishlaydi", r.status_code == 303, r.status_code)
r = cl().post("/login", data=login, headers={"origin": "null"}, follow_redirects=False)
check("Origin: null (maxfiylik rejimi): ishlaydi", r.status_code == 303, r.status_code)

# kirgan o'quvchi: boshqa saytdan javob saqlash va ishni boshlash to'siladi
s = cl(); s.post("/login", data=login)
r = s.post("/s/start", headers={"origin": "https://fizikatest.kodx.uz"}, follow_redirects=False)
check("subdomendan ishni boshlash: 403", r.status_code == 403)
check("ish boshlanmadi", not A.connect().execute("select 1 from attempts a join users u on u.id=a.user_id where u.login=?", (login["login"],)).fetchone())
s.post("/s/start", headers={"origin": f"https://{H}"})
r = s.post("/api/save", json={"answers": {}}, headers={"origin": "https://evil.example"})
check("begona saytdan javob saqlash: 403", r.status_code == 403)
r = s.post("/api/save", json={"answers": {}}, headers={"origin": f"https://{H}"})
check("o'z saytidan javob saqlash: ishlaydi", r.status_code == 200 and r.json().get("ok") is True)

# HEAD: monitorlar va qidiruv tizimlari uchun
r = cl().head("/")
check("HEAD /: 200, tanasiz", r.status_code == 200 and r.content == b"", r.status_code)
check("HEAD /: xavfsizlik sarlavhalari bor", r.headers.get("x-frame-options") == "DENY" and "content-security-policy" in r.headers)
r = cl().head("/static/style.css")
check("HEAD statik fayl: 200", r.status_code == 200 and r.content == b"")
check("GET / o'zgarmadi", cl().get("/").status_code == 200 and len(cl().get("/").content) > 500)

# bir vaqtda qayta kirish: yozish tranzaksiyasi boshidan qulf oladi (BEGIN IMMEDIATE), "database is locked" bo'lmaydi
from concurrent.futures import ThreadPoolExecutor
grp = rows[2:20]
for r_ in grp:
    c_ = cl(); c_.post("/login", data={"login": r_[2], "password": r_[3]}); c_.post("/s/start")


def relog(r_):
    return cl().post("/login", data={"login": r_[2], "password": r_[3]}, follow_redirects=False).status_code


with ThreadPoolExecutor(len(grp)) as ex:
    codes = list(ex.map(relog, grp))
check(f"{len(grp)} ta o'quvchi bir vaqtda qayta kirdi: xatosiz", codes == [303] * len(grp), sorted(set(codes)))
n = A.connect().execute("select count(*) from violations where kind='relogin'").fetchone()[0]
check("har biriga bittadan 'qayta kirildi' belgisi", n == len(grp), n)

# yon menyu: fanlar ko'paysa ham Chiqish tugmasi ko'rinadi (menyu aylanadi, ustoz bloki pastga yopishadi)
css = cl().get("/static/teacher.css").text
check("yon menyu aylanadi, Chiqish bloki yopishgan", ".side{overflow-y:auto" in css and ".side .me{flex-shrink:0;position:sticky;bottom:0" in css
      and ".exams{flex-shrink:0;max-height:32vh;overflow-y:auto" in css)

print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
