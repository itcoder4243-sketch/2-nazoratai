"""Platforma: super admin, ustoz akkauntlari, obuna muddati va chegaralar. Mavjud ma'lumotlar o'zgarmasligi.
Ishga tushirish: python tests/test_platform.py"""
import html, os, re, sys, time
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


def txt(r):
    return html.unescape(r.text)


m = A.connect("")
before = m.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM questions),(SELECT COUNT(*) FROM attempts)").fetchone()[:]

# mavjud ustoz: ro'yxatga cheklovsiz va muddatsiz olingan, hech narsa o'zgarmagan
acc0 = A.account("")
check("mavjud ustoz akkaunti: faol, muddatsiz, cheklovsiz", acc0["id"] and acc0["active"] and not acc0["expires_at"]
      and not acc0["max_students"] and acc0["source"] == "mavjud")
T = cl("10.0.2.1"); T.post("/login", data={"login": "ustoz", "password": TPW})
check("mavjud ustoz paneli ochiladi", T.get("/t", follow_redirects=False).status_code == 200)
check("mavjud ustoz menyusida obuna muddati ko'rinmaydi", "kun qoldi" not in T.get("/t").text)

# super admin: kirish
Ad = cl("10.0.2.2")
check("kirmasdan /admin -> kirish sahifasi", Ad.get("/admin", follow_redirects=False).headers.get("location") == "/admin/login")
for _ in range(2):
    Ad.post("/admin/login", data={"login": "bosh", "password": "xato-parol"})
check("noto'g'ri parol rad etiladi", "noto" in txt(Ad.post("/admin/login", data={"login": "bosh", "password": "xato"})))
check("SQL inyeksiya urinishi o'tmaydi", "noto" in txt(Ad.post("/admin/login", data={"login": "' OR 1=1 --", "password": "' OR '1'='1"})))
check("ustoz paroli bilan super admin bo'lib bo'lmaydi", "noto" in txt(cl("10.0.2.3").post("/admin/login", data={"login": "ustoz", "password": TPW})))
bad = cl("10.0.2.4")
for _ in range(5):
    bad.post("/admin/login", data={"login": "bosh", "password": "taxmin"})
check("5 ta xatodan keyin to'g'ri parol ham bloklanadi", "ko'p urinish" in txt(bad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})))
r = Ad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})
check("to'g'ri parol bilan admin paneli", r.url.path == "/admin" and "Ustozlar" in r.text and Ad.cookies.get("adm"))
check("admin cookie faqat /admin yo'lida, httponly, strict", "httponly" in r.history[0].headers["set-cookie"].lower()
      and "samesite=strict" in r.history[0].headers["set-cookie"].lower() and "path=/admin" in r.history[0].headers["set-cookie"].lower())
check("mavjud ustoz ro'yxatda: muddatsiz", "Muddatsiz" in r.text and "ustoz" in r.text)
check("boshqa saytdan forma (CSRF) rad etiladi", Ad.post("/admin/new", data={"name": "X", "subject": "Y"},
      headers={"origin": "https://evil.example"}).status_code == 403)
check("ustoz sessiyasi bilan /admin ochilmaydi", T.get("/admin", follow_redirects=False).status_code == 303)

# yangi ustoz yaratish
r = Ad.post("/admin/new", data={"name": "Karimov Anvar", "phone": "+998901234567", "subject": "Matematika", "login": "",
                                "max_students": "3", "max_subjects": "1", "months": "1"})
p = txt(r)
lg, pw = re.search(r"Login: ([^\s<]+)", p).group(1), re.search(r"Parol: ([^\s<]+)", p).group(1)
check("ustoz yaratildi, login va parol bir marta ko'rsatildi", lg == "karimov" and re.fullmatch(r"Karimo-[a-z]{4}-\d{3}", pw), f"{lg} {pw}")
check("parol manzil satrida yo'q", pw not in str(r.url))
aid = int(re.search(r"/admin/a/(\d+)", p).group(1))
key = A.account_rows(aid)[0]["keys"][0]
check("alohida baza fayli yaratildi", os.path.basename(A.TENANTS[key]) == f"t_{key}.db" and os.path.exists(A.TENANTS[key]))
check("yarim tayyor fayl qolmadi", not any(f.startswith("new_") for f in os.listdir(os.path.dirname(A.TENANTS[key]))))
# boshqa worker bu bazani hali bilmaydi: kirishda o'zi topadi
del A.TENANTS[key]; A._scan["t"] = 0
K = cl("10.0.2.5"); r = K.post("/login", data={"login": lg, "password": pw})
check("boshqa worker yangi ustoz bazasini qayta ishga tushirmasdan topadi", r.url.path == "/t" and K.cookies.get("db") == key)
check("yangi ustoz panelida fan nomi va obuna muddati", "Matematika" in r.text and "kun qoldi" in r.text)
check("yangi ustoz birinchi ustozning o'quvchilarini ko'rmaydi", rows[0][1] not in txt(K.get("/t/students")))
check("login band bo'lsa yaratilmaydi", "Login band" in txt(Ad.post("/admin/new", data={"name": "A B", "subject": "Fizika", "login": "ustoz"})))

# chegara: ko'pi bilan 3 o'quvchi
K.post("/t/students/add", data={"text": "ALIYEV VALI\nKARIMOVA DILNOZA\nTOSHEV JASUR\nORTIQCHA ODAM", "grp": "7A"})
kc = A.connect(key)
check("o'quvchilar chegarasi: 4-chisi qo'shilmadi", kc.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0] == 3)
check("chegara xabari", "Obuna chegarasi" in txt(K.post("/t/students/one", data={"name": "YANA BIRI", "grp": "7A"})))
# loginlar platforma bo'yicha yagona
T.post("/t/students/one", data={"name": "ALIYEV VALI", "grp": "G1"})
lgs = [r[0] for r in m.execute("SELECT login FROM users WHERE name='ALIYEV VALI'")] + \
      [r[0] for r in kc.execute("SELECT login FROM users WHERE name='ALIYEV VALI'")]
check("ikki ustozda bir xil ism: loginlar har xil", len(lgs) == 2 and len(set(lgs)) == 2, lgs)
check("boshqa ustozdagi loginni qo'lda berib bo'lmaydi", "Login band" in txt(T.post("/t/students/one", data={"name": "X Y", "login": lgs[1]})))

# muddat tugadi
st_login = kc.execute("SELECT login, pw_plain FROM users WHERE role='student' LIMIT 1").fetchone()
spw = A.reveal_pw(st_login[1])
S = cl("10.0.2.6"); S.post("/login", data={"login": st_login[0], "password": spw})
kc.execute("INSERT INTO questions(text) VALUES('1-savol'),('2-savol'),('3-savol'),('4-savol'),('5-savol')")
yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 2 * 86400))
Ad.post(f"/admin/a/{aid}/extend", data={"until": yesterday})
A.drop_account()
r = K.get("/t")
check("muddati tugagan ustoz -> Obuna sahifasi", r.url.path == "/t/obuna" and "muddati tugagan" in txt(r))
check("muddati tugagan ustoz o'z ma'lumotini yuklab oladi", K.get("/t/students.csv", follow_redirects=False).status_code == 200)
check("muddati tugagan ustoz o'quvchi qo'sha olmaydi", K.post("/t/students/one", data={"name": "Z"}, follow_redirects=False).headers["location"] == "/t/obuna")
check("o'quvchiga: nazorat ishi yopiq", "hozircha yopiq" in txt(S.get("/s")))
S.post("/s/start")
check("o'quvchi ish boshlay olmaydi", kc.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0)
check("admin ro'yxatida Tugagan", "Tugagan" in Ad.get("/admin").text)
check("boshqa ustozga ta'sir qilmadi", T.get("/t", follow_redirects=False).status_code == 200)

Ad.post(f"/admin/a/{aid}/extend", data={"months": "1", "note": "150 000 so'm"})
A.drop_account()
check("+1 oy: ustoz yana ishlaydi", K.get("/t", follow_redirects=False).status_code == 200)
S.post("/s/start")
check("+1 oy: o'quvchi ish boshlaydi", kc.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1)
check("tarixda to'lov izohi", "150 000" in txt(Ad.get(f"/admin/a/{aid}")))

# bloklash
Ad.post(f"/admin/a/{aid}/block"); A.drop_account()
check("bloklangan ustoz -> Obuna sahifasi", "bloklangan" in txt(K.get("/t")).lower())
check("bloklanganda yozayotgan o'quvchi ishini davom ettiradi", S.get("/s/exam", follow_redirects=False).status_code == 200)
Ad.post(f"/admin/a/{aid}/block"); A.drop_account()
check("blokdan chiqarildi", K.get("/t", follow_redirects=False).status_code == 200)

# chegarani o'zgartirish va yangi parol
Ad.post(f"/admin/a/{aid}/edit", data={"name": "Karimov Anvar", "subject": "Matematika", "max_students": "10", "max_subjects": "2"})
A.drop_account()
check("chegara 10 ga oshirildi: yana qo'shiladi", "Qo'shildi" in txt(K.post("/t/students/one", data={"name": "YANGI TALABA", "grp": "7A"})))
p = txt(Ad.post(f"/admin/a/{aid}/password"))
pw2 = re.search(r"Parol: ([^\s<]+)", p).group(1)
check("yangi parol: eskisi ishlamaydi", "noto" in txt(cl("10.0.2.7").post("/login", data={"login": lg, "password": pw})))
check("yangi parol: kiradi", cl("10.0.2.8").post("/login", data={"login": lg, "password": pw2}).url.path == "/t")
check("yangi paroldan keyin eski sessiya yopildi", K.get("/t", follow_redirects=False).status_code == 303)

# mavjud ma'lumotlar: faqat sinovda qo'shilgan bitta talaba
after = m.execute("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM questions),(SELECT COUNT(*) FROM attempts)").fetchone()[:]
check("asosiy baza: savol va urinishlar o'zgarmadi", after[1:] == before[1:] and after[0] == before[0] + 1, f"{before} -> {after}")
Ad.post("/admin/logout")
check("chiqishdan keyin admin yopiq", Ad.get("/admin", follow_redirects=False).status_code == 303)
saved = A._ADMIN_HASH; A._ADMIN_HASH = None
check("parol berilmagan bo'lsa /admin umuman yo'q (404)", cl("10.0.2.9").get("/admin/login").status_code == 404)
A._ADMIN_HASH = saved
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
