"""Bitta saytda ikki ustoz: har birining talabalari, savollari, sozlamalari va natijalari alohida.
Ishga tushirish: python tests/test_tenants.py"""
import html, os, sys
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


A.add_tenant("psix", "psixolog", "psix-parol-1", "Psixologiya ustozi")
check("ikkinchi ustoz bazasi alohida faylda", os.path.basename(A.TENANTS["psix"]) == "t_psix.db" and os.path.exists(A.TENANTS["psix"]))

# ikkinchi ustoz kiradi va o'z fanini to'ldiradi
P = cl("10.0.0.1"); r = P.post("/login", data={"login": "psixolog", "password": "psix-parol-1"})
check("ikkinchi ustoz o'z paneliga kiradi", str(r.url).endswith("/t"))
txt = "\n".join(f"{m}-mavzu. Mavzu {m}\n" + "\n".join(f"Psix {m}.{i} savol" for i in range(1, 21)) for m in range(1, 5))
P.post("/t/questions/import", data={"text": txt})
P.post("/t/settings", data={"duration_min": 60, "q_count": 4, "max_per_q": 25, "penalty_points": 10, "max_strikes": 3, "exam_title": "Psixologiya"})
P.post("/t/students/add", data={"text": "PSIX TALABA BIR; alimova; 111111; 214\nPSIX TALABA IKKI; talaba01; 222222; 215", "grp": ""})
p0 = A.connect("psix")
check("boshqa ustozdagi login (talaba01) qayta berilmaydi", p0.execute("SELECT COUNT(*) FROM users WHERE login='talaba01'").fetchone()[0] == 0)
# platformadan oldin yaratilgan bir xil loginlar (eski bazalar) ham to'g'ri ishlashi kerak
A.add_user(p0, "student", "PSIX TALABA IKKI", "talaba01", "222222")
p0.execute("UPDATE users SET grp='215' WHERE login='talaba01'")

m, p = A.connect(""), A.connect("psix")
check("savollar aralashmadi (asosiy 100, psixologiya 80)", m.execute("select count(*) from questions").fetchone()[0] == 100
      and p.execute("select count(*) from questions").fetchone()[0] == 80)
check("talabalar aralashmadi", m.execute("select count(*) from users where login='alimova'").fetchone()[0] == 0
      and p.execute("select count(*) from users where role='student'").fetchone()[0] == 2)
check("sozlamalar alohida", A.setting(m, "q_count") == 5 and A.setting(p, "q_count") == 4)

# birinchi ustoz o'z ma'lumotini ko'radi, boshqasini ko'rmaydi
T = cl("10.0.0.2"); T.post("/login", data={"login": "ustoz", "password": TPW})
st = T.get("/t/students").text
check("birinchi ustoz psixologiya talabalarini ko'rmaydi", "PSIX TALABA" not in st and rows[0][1] in html.unescape(st))
check("ikkinchi ustoz birinchi fan talabalarini ko'rmaydi", rows[0][1] not in html.unescape(P.get("/t/students").text))
check("ikkinchi ustoz savollari faqat o'ziniki", "Psix 1.1 savol" in P.get("/t/questions").text and "Psix 1.1" not in T.get("/t/questions").text)

# bir xil login ikki bazada: parol qaysi biriga to'g'ri kelsa o'sha
s1 = cl("10.0.0.3"); r = s1.post("/login", data={"login": "talaba01", "password": "222222"})
check("bir xil login: psixologiya paroli bilan psixologiya bazasiga kiradi", str(r.url).endswith("/s") and s1.cookies.get("db") == "psix")
s2 = cl("10.0.0.4"); r = s2.post("/login", data={"login": "talaba01", "password": rows[0][3]})
check("bir xil login: birinchi fan paroli bilan birinchi bazaga kiradi", str(r.url).endswith("/s") and not s2.cookies.get("db"))

# imtihon: psixologiya talabasi 4 savol, har mavzudan bittadan
s3 = cl("10.0.0.5"); s3.post("/login", data={"login": "alimova", "password": "111111"}); s3.post("/s/start")
tp = [r[0].split(".")[0] for r in p.execute("select q.topic from attempt_q aq join attempts a on a.id=aq.attempt_id join users u on u.id=a.user_id "
                                            "join questions q on q.id=aq.question_id where u.login='alimova' order by aq.pos")]
check("psixologiya talabasiga har mavzudan bittadan 4 savol", tp == ["1-mavzu", "2-mavzu", "3-mavzu", "4-mavzu"], tp)
check("psixologiya urinishi asosiy bazaga yozilmadi", m.execute("select count(*) from attempts").fetchone()[0] == 0)
check("ikkinchi ustoz dashboardida o'z talabasi", "PSIX TALABA BIR" in P.get("/t").text and "PSIX TALABA BIR" not in T.get("/t").text)

# cookie'ni almashtirib boshqa bazaga o'tib bo'lmaydi
evil = cl("10.0.0.6"); evil.post("/login", data={"login": rows[1][2], "password": rows[1][3]})
evil.cookies.set("db", "psix")
check("db cookie'sini o'zgartirish boshqa bazaga kirgizmaydi", evil.get("/s", follow_redirects=False).status_code == 303)
evil.cookies.set("db", "../nazorat")
check("noma'lum db qiymati asosiy bazaga qaytadi", evil.get("/", follow_redirects=False).status_code in (200, 303))

# login sahifasi umumiy (boshqa fan vaqti ko'rinmaydi), noto'g'ri parol, chiqish
lp = cl("10.0.0.7").get("/").text
check("kirish sahifasi umumiy (bosh sahifa), boshqa fan ma'lumoti yo'q", "<h2>Kirish</h2>" in lp and "ta savol" not in lp)
check("noto'g'ri parol rad etiladi", "noto" in html.unescape(cl("10.0.0.8").post("/login", data={"login": "psixolog", "password": "xato"}).text))
P.post("/logout")
check("chiqishdan keyin panel yopiq", P.get("/t", follow_redirects=False).status_code == 303 and "db" not in P.cookies)

# zaxira: har ustozniki alohida
P2 = cl("10.0.0.9"); P2.post("/login", data={"login": "psixolog", "password": "psix-parol-1"})
P2.post("/t/backup")
check("zaxira nusxalar alohida papkada", A.list_backups("psix") and not A.list_backups(""))

# qayta ishga tushganda bazalar topiladi
import importlib
saved = dict(A.TENANTS)
A2 = importlib.reload(A)
check("qayta yuklanganda t_psix.db avtomatik topiladi", "psix" in A2.TENANTS and A2.TENANTS == saved)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
