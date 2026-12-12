"""Imtihon xavfsizligi: qayta kirish belgisi, sessiya yopilishi, ikki marta yuborish, boshqa talabaning javobi,
muddatdan keyin saqlash va imtihon sahifasidagi qurilmada saqlash kodi.
Ishga tushirish: python tests/test_exam_safety.py"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def cl():
    return TestClient(A.app)


def db():
    return A.connect()


def att_of(login):
    return db().execute("select a.* from attempts a join users u on u.id=a.user_id where u.login=?", (login,)).fetchone()


(_, _, l0, p0), (_, _, l1, p1) = rows[0][:4], rows[1][:4]
a = cl(); a.post("/login", data={"login": l0, "password": p0})
b = cl(); b.post("/login", data={"login": l1, "password": p1})
a.post("/s/start"); b.post("/s/start")
A0, A1 = att_of(l0), att_of(l1)
q0 = [r["id"] for r in db().execute("select id from attempt_q where attempt_id=? order by pos", (A0["id"],))]
q1 = [r["id"] for r in db().execute("select id from attempt_q where attempt_id=? order by pos", (A1["id"],))]

# imtihon sahifasi: qurilmada saqlash va sessiya yopilishini aniqlash kodi bor
pg = a.get("/s/exam").text
check("imtihon sahifasi: qurilmada saqlash kaliti", "const LKEY=\"ans:" in pg and "localStorage.setItem(LKEY" in pg)
check("suv belgisida ism HTML-kodsiz", "&#39;" not in pg.split("WM=")[1][:80] and "&amp;" not in pg.split("WM=")[1][:80])
check("imtihon sahifasi: sessiya yopilsa xabar", "function lost()" in pg and "r.redirected" in pg)
check("imtihon sahifasi: aloqa yo'q bo'lsa yakuniy yuborish to'xtaydi", "if(r&&r.ok)finish();else" in pg)

# boshqa talabaning savol id'siga yozib bo'lmaydi
r = a.post("/api/save", json={"answers": {str(q1[0]): "begona javob", str(q0[0]): "o'z javobim"}}).json()
check("saqlash ishladi", r.get("ok") is True)
check("boshqa talabaning javobi o'zgarmadi", db().execute("select answer from attempt_q where id=?", (q1[0],)).fetchone()[0] == "")
check("o'z javobi saqlandi", db().execute("select answer from attempt_q where id=?", (q0[0],)).fetchone()[0] == "o'z javobim")

# imtihon paytida qayta kirish: eski sessiya yopiladi, ustozga belgi (jarima emas)
a2 = cl(); a2.post("/login", data={"login": l0, "password": p0})
v = db().execute("select kind, penalty from violations where attempt_id=? and kind='relogin'", (A0["id"],)).fetchall()
check("qayta kirish ustozga belgilandi", len(v) == 1 and v[0]["penalty"] == 0, [tuple(x) for x in v])
r = a.post("/api/save", json={"answers": {str(q0[0]): "eski qurilma"}}, follow_redirects=True)
check("eski qurilmada saqlash: JSON emas (sahifa buni sessiya yopildi deb ko'radi)",
      "json" not in r.headers.get("content-type", ""), r.headers.get("content-type"))
check("eski qurilma javobni o'zgartira olmadi", db().execute("select answer from attempt_q where id=?", (q0[0],)).fetchone()[0] == "o'z javobim")
r = a2.post("/api/save", json={"answers": {str(q0[0]): "yangi qurilma"}}).json()
check("yangi qurilmada davom etadi", r.get("ok") is True)
# imtihon boshlanmagan talaba qayta kirsa belgi qo'yilmaydi
c = cl(); c.post("/login", data={"login": rows[2][2], "password": rows[2][3]}); c.post("/login", data={"login": rows[2][2], "password": rows[2][3]})
check("ish boshlanmagan bo'lsa belgi yo'q", db().execute("select count(*) from violations where kind='relogin'").fetchone()[0] == 1)

# ikki marta yuborish
r1 = a2.post("/api/save", json={"answers": {}, "final": True}).json()
t1 = att_of(l0)["submitted_at"]
r2 = a2.post("/api/save", json={"answers": {str(q0[0]): "kech javob"}, "final": True}).json()
check("birinchi yuborish qabul qilindi", r1.get("submitted") is True and t1)
check("ikkinchi yuborish: o'zgarish yo'q", r2.get("ok") is False and att_of(l0)["submitted_at"] == t1)
check("yuborilgandan keyin javob o'zgarmadi", db().execute("select answer from attempt_q where id=?", (q0[0],)).fetchone()[0] == "yangi qurilma")
check("yuborilgandan keyin /s/exam ochilmaydi", a2.get("/s/exam", follow_redirects=False).status_code == 303)

# muddat o'tgandan keyin saqlash rad etiladi
d = db(); d.execute("update attempts set deadline=? where id=?", (int(time.time()) - 5, A1["id"])); d.commit()
r = b.post("/api/save", json={"answers": {str(q1[0]): "muddatdan keyin"}}).json()
check("muddatdan keyin saqlash rad etildi", r.get("ok") is False and r.get("submitted") is True)
check("muddatdan keyin javob yozilmadi", db().execute("select answer from attempt_q where id=?", (q1[0],)).fetchone()[0] == "")

# telefon: test variantlaridagi yashirin radio tugma sahifani kengaytirmaydi (8-bosqichda topilgan xato)
css = cl().get("/static/style.css").text
check("telefon: .opt ichidagi radio o'z joyida, 1px", ".opt{position:relative}" in css and "width:1px;height:1px" in css)

print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
