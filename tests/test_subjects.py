"""2-bosqich: ustoz fan qo'shadi, o'quvchilarni Excel shablon bilan yuklaydi, login-parollarni chiqaradi.
Ishga tushirish: python tests/test_subjects.py"""
import html, io, os, re, sys, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
TPW = _seed.TEACHER_PW
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def cl(ip):
    return TestClient(A.app, client=(ip, 1))


def xlsx(rows_):
    wb = Workbook(); ws = wb.active
    for r in rows_:
        ws.append(r)
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def up(c, data, name="oquvchilar.xlsx"):
    return c.post("/t/students/import", files={"file": (name, data)})


res, _ = A.create_account("Karimov Anvar", "", "Matematika", "", 5, 2, 1)
K = cl("10.0.3.1"); K.post("/login", data={"login": res["login"], "password": res["pw"]})
key = res["key"]

# shablon
r = K.get("/t/template.xlsx")
wb = load_workbook(io.BytesIO(r.content))
ws = wb["O'quvchilar"]
check("shablon: sarlavha va namuna qatori", [c.value for c in ws[1]] == ["F.I.Sh.", "Guruh", "Login (ixtiyoriy)", "Parol (ixtiyoriy)"]
      and ws["A2"].value.startswith("NAMUNA") and "Yo'riqnoma" in wb.sheetnames)

# shablon asosida yuklash
data = xlsx([["F.I.Sh.", "Guruh", "Login (ixtiyoriy)", "Parol (ixtiyoriy)"], [ws["A2"].value, "9A", None, None],
             ["ALIYEV VALI KARIMOVICH", "7A", None, None], ["KARIMOVA DILNOZA", "7A", "dilnoza.k", 123456],
             [None, "7A", None, None], ["TOSHEV JASUR", "7B", None, None], ["O‘RINOVA G‘ULOMA", "7B", None, None]])
p = html.unescape(up(K, data).text)
kc = A.connect(key)
st = {r["name"]: r for r in kc.execute("SELECT * FROM users WHERE role='student'")}
check("4 ta o'quvchi qo'shildi, namuna va bo'sh qator o'tkazildi", len(st) == 4 and "4 ta qo'shildi" in p, list(st))
check("avtomatik login sodda va yagona", st["ALIYEV VALI KARIMOVICH"]["login"] == "aliyev.vali" and st["TOSHEV JASUR"]["login"] == "toshev.jasur")
check("o'zbekcha harflar loginda to'g'ri", st["O‘RINOVA G‘ULOMA"]["login"] == "orinova.guloma", st["O‘RINOVA G‘ULOMA"]["login"])
check("berilgan login va son ko'rinishidagi parol", st["KARIMOVA DILNOZA"]["login"] == "dilnoza.k" and A.reveal_pw(st["KARIMOVA DILNOZA"]["pw_plain"]) == "123456")
check("natija sahifasida login-parollar va guruh yuklash tugmalari", "aliyev.vali" in p and "123456" in p and "/t/students.xlsx?grp=7A" in p)
check("guruhlar to'g'ri", st["TOSHEV JASUR"]["grp"] == "7B" and st["ALIYEV VALI KARIMOVICH"]["grp"] == "7A")

# chegara: 5 ta, yana 3 ta yuklanadi
p = html.unescape(up(K, xlsx([["BIR ODAM", "7B"], ["IKKI ODAM", "7B"], ["UCH ODAM", "7B"]])).text)
check("chegara: 1 tasi qo'shildi, keyingisi to'xtadi", kc.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0] == 5
      and "Obuna chegarasi" in p and "1 ta qatorga navbat yetmadi" in p)

# CSV va noto'g'ri fayllar (cheklovsiz asosiy ustoz)
T = cl("10.0.3.2"); T.post("/login", data={"login": "ustoz", "password": TPW})
T.post("/t/students/import", files={"file": ("r.csv", "F.I.Sh.;Guruh\nCSV TALABA BIR;G3\nCSV TALABA IKKI;G3\n".encode("utf-8-sig"))})
check("CSV (;) ham yuklanadi", A.connect("").execute("SELECT COUNT(*) FROM users WHERE grp='G3'").fetchone()[0] == 2)
check("buzilgan .xlsx: tushunarli xato", "buzilgan" in html.unescape(up(T, b"bu excel emas", "x.xlsx").text))
check("eski .xls: tushunarli xato", ".xls formati" in html.unescape(up(T, b"\xd0\xcf\x11\xe0 eski", "x.xls").text))
bomb = io.BytesIO()
with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("xl/worksheets/sheet1.xml", b"0" * (60 * 1024 * 1024))
check("siqilgan 'bomba' fayl rad etiladi", "juda katta" in html.unescape(up(T, bomb.getvalue(), "b.xlsx").text), f"{len(bomb.getvalue())} bayt")
check("2 MB dan katta fayl rad etiladi", up(T, b"x" * (3 * 1024 * 1024), "big.csv").status_code == 413)

# chiqarish: Excel va kartochkalar
r = K.get("/t/students.xlsx")
wb = load_workbook(io.BytesIO(r.content))
check("login-parollar Excel: har guruh alohida varaqda", wb.sheetnames == ["7A-guruh", "7B-guruh"], wb.sheetnames)
cells = [c.value for row in wb["7A-guruh"].iter_rows() for c in row]
check("Excel'da login, parol va sayt", "aliyev.vali" in cells and "123456" in cells and any(str(v).startswith("Sayt:") for v in cells if v))
r7 = load_workbook(io.BytesIO(K.get("/t/students.xlsx?grp=7B").content))
check("bitta guruh bo'yicha Excel", r7.sheetnames == ["7B-guruh"])
c = html.unescape(K.get("/t/cards?grp=7A").text)
check("kartochkalar: ism, login, parol", "KARIMOVA DILNOZA" in c and "dilnoza.k" in c and "123456" in c and "TOSHEV" not in c)

# fanlar
s = html.unescape(K.get("/t/subjects").text)
check("Fanlar sahifasi: 1 / 2", "1 / 2 fan" in s and "Matematika" in s)
K.post("/t/subjects/add", data={"title": "Fizika", "groups": ["7A"]})
acc = A.account(key)
check("yangi fan akkauntga yozildi", len(acc["keys"]) == 2, acc["keys"])
fk = [k for k in acc["keys"] if k != key][0]
fc = A.connect(fk)
check("yangi fanga faqat 7A guruhi o'sha parollar bilan", sorted(r[0] for r in fc.execute("SELECT login FROM users WHERE role='student'")) ==
      sorted(r[0] for r in kc.execute("SELECT login FROM users WHERE role='student' AND grp='7A'")))
check("yangi fanda savol va natija yo'q, nomi Fizika", fc.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0
      and A.setting_s(fc, "exam_title") == "Fizika")
check("ustoz menyusida ikkala fan", K.get("/t").text.count('action="/t/go"') == 2)
check("o'quvchi soni oshmadi (nusxa bitta odam)", A.students_used(acc["keys"]) == 5)
check("3-fan: obuna chegarasi", "Obuna chegarasi" in html.unescape(K.post("/t/subjects/add", data={"title": "Kimyo"}).text))
check("bir xil nomli fan qo'shilmaydi", "nomli fan bor" in html.unescape(K.post("/t/subjects/add", data={"title": "fizika"}).text)
      or "Obuna chegarasi" in html.unescape(K.post("/t/subjects/add", data={"title": "fizika"}).text))
lg = st["ALIYEV VALI KARIMOVICH"]["login"]
pw = A.reveal_pw(st["ALIYEV VALI KARIMOVICH"]["pw_plain"])
S = cl("10.0.3.3"); p = html.unescape(S.post("/login", data={"login": lg, "password": pw}).text)
check("7A o'quvchisi Testlar oynasida ikkala fanni ko'radi", "Matematika" in p and "Fizika" in p)
t7b = st["TOSHEV JASUR"]
p = html.unescape(cl("10.0.3.4").post("/login", data={"login": t7b["login"], "password": A.reveal_pw(t7b["pw_plain"])}).text)
check("7B o'quvchisi faqat Matematika", "Fizika" not in p)

# boshqa fandan guruh olish
K.post("/t/go", data={"t": fk})
r = K.post("/t/students/copy", data={"src": key, "grp": "7B"})
check("Fizikaga 7B guruhi qo'shildi", "3 ta o'quvchi qo'shildi" in html.unescape(r.text) and fc.execute("SELECT COUNT(*) FROM users WHERE grp='7B'").fetchone()[0] == 3)
check("takror qo'shilmaydi", "0 ta o'quvchi" in html.unescape(K.post("/t/students/copy", data={"src": key, "grp": "7B"}).text))
other, _ = A.create_account("Boshqa Ustoz", "", "Kimyo", "", 0, 0, 1)
A.add_user(A.connect(other["key"]), "student", "BEGONA TALABA", "begona.talaba", "begona1")
check("begona ustozning fanidan olib bo'lmaydi", "Fan topilmadi" in html.unescape(K.post("/t/students/copy", data={"src": other["key"], "grp": ""}).text)
      and fc.execute("SELECT COUNT(*) FROM users WHERE login='begona.talaba'").fetchone()[0] == 0)
check("bo'sh fan qiymati ham rad etiladi", K.post("/t/students/copy", data={"src": "", "grp": ""}, follow_redirects=False).status_code in (303, 422)
      and fc.execute("SELECT COUNT(*) FROM users WHERE grp='G1'").fetchone()[0] == 0)
check("Talabalar sahifasida limit ko'rinadi", "5 / 5 o'quvchi" in html.unescape(K.get("/t/students").text))

# obuna tugasa: eksport ochiq, qolgani yopiq
p_ = A.pconn(); p_.execute("UPDATE accounts SET expires_at=1 WHERE id=?", (res["id"],)); p_.close(); A.drop_account()
check("muddat tugagan: login-parol Excel ochiq", K.get("/t/students.xlsx", follow_redirects=False).status_code == 200)
check("muddat tugagan: kartochkalar ochiq", K.get("/t/cards", follow_redirects=False).status_code == 200)
check("muddat tugagan: fan qo'shib bo'lmaydi", K.post("/t/subjects/add", data={"title": "X"}, follow_redirects=False).headers["location"] == "/t/obuna")
check("muddat tugagan: yuklab bo'lmaydi", up(K, xlsx([["Q W", "1"]])).url.path == "/t/obuna")
check("boshqa ustozga ta'sir yo'q", T.get("/t", follow_redirects=False).status_code == 200)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
