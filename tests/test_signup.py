"""4-bosqich: o'zi ro'yxatdan o'tish, 7 kunlik sinov, botlarga qarshi himoya, ishlatilmagan sinovlarni tozalash.
Ishga tushirish: python tests/test_signup.py"""
import hashlib, hmac, html, os, sys, time
os.environ["SUPERADMIN_LOGIN"] = "bosh"
os.environ["SUPERADMIN_PASSWORD"] = "sinov-admin-parol-1"  # faqat sinov bazasi uchun
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
TPW = _seed.TEACHER_PW
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def cl(ip):
    return TestClient(A.app, client=(ip, 1))


def tok(age=10):
    ts = str(int(time.time()) - age)
    return ts + "." + hmac.new(A._PWK, b"form" + ts.encode(), hashlib.sha256).hexdigest()[:20]


def form(**kw):
    d = dict(name="Karimov Anvar Olimovich", phone="+998 90 123 45 67", subject="Matematika", org="12-maktab", login="",
             password="parol1234", password2="parol1234", agree="1", website="", tok=tok())
    d.update(kw)
    return d


def accounts():
    p = A.pconn()
    try:
        return p.execute("SELECT * FROM accounts WHERE source='signup' ORDER BY id").fetchall()
    finally:
        p.close()


def txt(r):
    return html.unescape(r.text)


n0 = len(accounts())
r = cl("10.0.6.1").get("/register")
check("ro'yxatdan o'tish sahifasi: tuzoq maydon va vaqt belgisi", r.status_code == 200 and 'name="website"' in r.text and 'name="tok"' in r.text)
check("kirish sahifasida «Bepul sinab ko'ring»", "/register" in cl("10.0.6.1").get("/").text)

# botlar: hech narsa yaratilmaydi, sababi aytilmaydi
check("juda tez yuborilgan forma (bot) — akkaunt yo'q", "Ariza qabul qilindi" in txt(cl("10.0.6.2").post("/register", data=form(tok=tok(1)))) and len(accounts()) == n0)
check("tuzoq maydon to'ldirilgan (bot) — akkaunt yo'q", "Ariza qabul qilindi" in txt(cl("10.0.6.3").post("/register", data=form(website="http://spam"))) and len(accounts()) == n0)
check("soxta vaqt belgisi — akkaunt yo'q", "Ariza qabul qilindi" in txt(cl("10.0.6.4").post("/register", data=form(tok="123.abc"))) and len(accounts()) == n0)
check("juda eski forma — qayta yuborish so'raladi", "uzoq ochiq" in txt(cl("10.0.6.5").post("/register", data=form(tok=tok(3 * 3600)))))
check("boshqa saytdan forma (CSRF) — 403", cl("10.0.6.6").post("/register", data=form(), headers={"origin": "https://evil.example"}).status_code == 403)

# noto'g'ri ma'lumotlar
for name, kw, msg in [("qisqa ism", dict(name="Ali"), "to'liq"), ("noto'g'ri telefon", dict(phone="12345"), "Telefon"),
                      ("zaif parol (faqat raqam)", dict(password="12345678", password2="12345678"), "kamida 8"),
                      ("parollar mos emas", dict(password2="boshqa1234"), "mos emas"), ("rozilik yo'q", dict(agree=""), "rozilik"),
                      ("band login", dict(login="ustoz"), "Login band")]:
    check(f"rad etiladi: {name}", msg in txt(cl("10.0.6.10").post("/register", data=form(**kw))))
check("parol takrorisiz ham qabul qilinadi (qisqa forma)", "Parol va takrori" not in txt(cl("10.0.6.11").post("/register", data=form(password2="", name="Qisqa Forma Odam", phone="+998 99 777 66 55", login="qisqa.forma"))))
p_ = A.pconn(); p_.execute("DELETE FROM accounts WHERE phone='+998997776655'"); p_.close()
check("rad etilgan urinishlar akkaunt yaratmadi", len(accounts()) == n0)

# to'g'ri ro'yxatdan o'tish
U = cl("10.0.6.20")
r = U.post("/register", data=form(login="karimov.a", name="Karimov Anvar <script>alert(1)</script>"))
acc = accounts()[-1]
check("sinov akkaunti yaratildi va darhol kirdi", r.url.path == "/t/welcome" and "Xush kelibsiz" in txt(r) and len(accounts()) == n0 + 1)
check("sinov: 7 kun, 30 o'quvchi, 1 fan", abs(acc["expires_at"] - time.time() - 7 * 86400) < 60 and acc["max_students"] == 30
      and acc["max_subjects"] == 1 and acc["phone"] == "+998901234567")
check("panelda obuna muddati ko'rinadi", "7 kun qoldi" in U.get("/t").text)
U = cl("10.0.6.21")  # bitta qurilma qoidasi: qayta kirish oldingi sessiyani yopadi
check("o'zi tanlagan parol bilan qayta kiradi", U.post("/login", data={"login": "karimov.a", "password": "parol1234"}).url.path == "/t")
check("bitta telefonga ikkinchi sinov berilmaydi (boshqa yozilishda ham)",
      "allaqachon" in txt(cl("10.0.6.22").post("/register", data=form(phone="90-123-45-67", name="Boshqa Odam Ismi"))))
Ad = cl("10.0.6.30"); Ad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})
ah = Ad.get("/admin").text
check("admin ro'yxatida «Sinov» belgisi", "Sinov" in ah and "sinovda: 1" in html.unescape(ah))
check("admin ro'yxatida ism xavfsiz ko'rsatiladi (XSS yo'q)", "<script>alert(1)</script>" not in ah and "&lt;script&gt;" in ah)
check("SQL ifodali ism shunchaki matn", "parol1234" not in ah)

# sinov chegarasi: 30 o'quvchi
key = [k for k in A.account(A.TENANTS and list(A.account_rows(acc["id"])[0]["keys"])[0])["keys"]][0]
kc = A.connect(key)
for i in range(30):
    A.create_student(kc, f"SINOV TALABA {i:02d}", "1A")
A.drop_account()
check("31-o'quvchi qo'shilmaydi", "Obuna chegarasi" in txt(U.post("/t/students/one", data={"name": "ORTIQCHA ODAM"})))

# IP va soatlik chegara
L = cl("10.0.6.40")
for i in range(3):
    L.post("/register", data=form(tok=tok(1)))  # bot urinishlari ham sanaladi
check("bitta IP dan kuniga 3 urinishdan keyin to'xtaydi", "Hozir ro'yxatdan o'tib bo'lmaydi" in txt(L.post("/register", data=form(phone="+998911111111", name="Yangi Odam Bir"))))
p = A.pconn(); p.executemany("INSERT INTO signups(ip, ts, ok) VALUES(?,?,1)", [(f"9.9.9.{i}", int(time.time())) for i in range(15)]); p.close()
check("butun sayt bo'yicha soatiga 15 tadan ko'p bo'lmaydi", "Hozir ro'yxatdan o'tib bo'lmaydi" in txt(cl("10.0.6.41").post("/register", data=form(phone="+998922222222", name="Yangi Odam Ikki"))))
p = A.pconn(); p.execute("DELETE FROM signups WHERE ip LIKE '9.9.9.%'"); p.close()

# sinov tugadi
p = A.pconn(); p.execute("UPDATE accounts SET expires_at=? WHERE id=?", (int(time.time()) - 60, acc["id"])); p.close(); A.drop_account()
check("sinov tugagach Obuna sahifasi", U.get("/t").url.path == "/t/obuna")

# ishlatilmagan sinovlarni tozalash
def trial(phone, ip):
    c = cl(ip)
    c.post("/register", data=form(phone=phone, name=f"Sinov Ustoz {phone[-2:]}"))
    a = accounts()[-1]
    return a, A.account_rows(a["id"])[0]["keys"][0]

old = int(time.time()) - 40 * 86400
e1, k1 = trial("+998931000001", "10.0.7.1")   # bo'sh: o'chiriladi
e2, k2 = trial("+998931000002", "10.0.7.2")   # savol kiritgan: qoladi
e3, k3 = trial("+998931000003", "10.0.7.3")   # to'lov qilgan: qoladi
A.add_question(A.connect(k2), "Bir savol?")
p = A.pconn()
p.executemany("UPDATE accounts SET expires_at=? WHERE id=?", [(old, e1["id"]), (old, e2["id"]), (old, e3["id"])])
A.log_action(p, e3["id"], "+1 oy (to'landi)")
p.close()
path1 = A.TENANTS[k1]
n = A.clean_trials()
check("faqat bo'sh, uzaytirilmagan, eski sinov tozalandi", n == 1 and not os.path.exists(path1) and k1 not in A.TENANTS
      and k2 in A.TENANTS and k3 in A.TENANTS)
check("tozalangan akkaunt ro'yxatda bloklangan", A.account_rows(e1["id"])[0]["blocked"] == 1)
# boshqa worker hali eski ro'yxatni ko'ryapti: kirish buzilmaydi, fayl qayta yaratilmaydi
A.TENANTS[k1] = path1; A._pools[k1] = A.queue.LifoQueue(); A._scan["t"] = time.time()
r = cl("10.0.7.9").post("/login", data={"login": "ustoz", "password": TPW})
check("o'chirilgan baza bo'lsa ham boshqa ustozlar kiradi", r.url.path == "/t")
check("o'chirilgan baza fayli qayta yaratilmadi", not os.path.exists(path1))
A.refresh_tenants(force=True)
check("ro'yxat o'zini tozaladi", k1 not in A.TENANTS)
check("asosiy baza va ustoz joyida", A.connect("").execute("SELECT COUNT(*) FROM users WHERE role='teacher'").fetchone()[0] == 1)

A.SIGNUP_ON = False
check("ro'yxatdan o'tish o'chirilsa 404", cl("10.0.7.10").get("/register").status_code == 404 and "/register" not in cl("10.0.7.10").get("/").text)
A.SIGNUP_ON = True
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
