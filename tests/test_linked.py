"""Bitta ustozning ikkinchi nazorat ishi (alohida baza): o'sha talabalar o'sha parol bilan kirib, Testlar oynasidan tanlaydi.
Ishga tushirish: python tests/test_linked.py"""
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


g1 = [r for r in rows if r[0] == "G1"]
g2 = [r for r in rows if r[0] == "G2"]
T = cl("10.0.1.1"); T.post("/login", data={"login": "ustoz", "password": TPW})

# birinchi nazorat ishi: G1 dan biri topshiradi, baholanadi, natija e'lon qilinadi
s = cl("10.0.1.2"); s.post("/login", data={"login": g1[0][2], "password": g1[0][3]}); s.post("/s/start")
m = A.connect("")
aid = m.execute("SELECT a.id FROM attempts a JOIN users u ON u.id=a.user_id WHERE u.login=?", (g1[0][2],)).fetchone()[0]
m.execute("UPDATE attempt_q SET score=10 WHERE attempt_id=?", (aid,))
m.execute("UPDATE attempts SET submitted_at=COALESCE(submitted_at,strftime('%s','now')), graded=1, total=50 WHERE id=?", (aid,))
m.execute("UPDATE settings SET value='1' WHERE key='results_published'"); A.drop_settings(m)
main_att = m.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]

n = A.add_linked_tenant("ingliz", "G1", "Ingliz tilida nazorat ishi")
e = A.connect("ingliz")
check("faqat G1 guruhi va ustoz nusxalandi", n == 10 and e.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0] == 10
      and e.execute("SELECT COUNT(*) FROM users WHERE grp='G2'").fetchone()[0] == 0
      and e.execute("SELECT COUNT(*) FROM users WHERE role='teacher' AND login='ustoz'").fetchone()[0] == 1)
check("yangi bazada savol, urinish va natija yo'q", e.execute("SELECT (SELECT COUNT(*) FROM questions)+(SELECT COUNT(*) FROM attempts)").fetchone()[0] == 0)

# ustoz: menyuda ikkala ish, ingliz tiliga o'tadi va savollarni yuklaydi
d = T.get("/t").text
check("ustoz menyusida ikkala nazorat ishi", "Ingliz tilida nazorat ishi" in d and 'action="/t/go"' in d)
r = T.post("/t/go", data={"t": "ingliz"})
check("ustoz ingliz tili paneliga o'tadi", str(r.url).endswith("/t") and T.cookies.get("db") == "ingliz")
txt = "\n".join(f"{i}. English question number {i}?" for i in range(1, 31))
T.post("/t/questions/import", data={"text": txt})
T.post("/t/settings", data={"duration_min": 60, "q_count": 3, "max_per_q": 20, "penalty_points": 10, "max_strikes": 3,
                            "exam_title": "Ingliz tilida nazorat ishi"})
check("30 ta savol faqat ingliz bazasida", e.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 30
      and m.execute("SELECT COUNT(*) FROM questions WHERE text LIKE 'English%'").fetchone()[0] == 0)
check("sozlama: 3 ta savol (asosiy ishda o'zgarmadi)", A.setting(e, "q_count") == 3 and A.setting(m, "q_count") == 5)

# talaba: kirganda Testlar oynasi, 1-da oldingi natija, 2-da ingliz tili
s1 = cl("10.0.1.3"); r = s1.post("/login", data={"login": g1[0][2], "password": g1[0][3]})
p = html.unescape(r.text)
check("kirganda Testlar oynasi ochiladi", str(r.url).endswith("/s/tests"))
check("1-chi: oldingi nazorat natijasi", p.index("1-nazorat ishi") < p.index("50.0 / 100") < p.index("2-nazorat ishi"), "ball 50/100")
check("2-chi: Ingliz tilida nazorat ishi", p.index("2-nazorat ishi") < p.index("Ingliz tilida nazorat ishi") and "Boshlash" in p)
old_sid = s1.cookies.get("sid")
r = s1.post("/s/go", data={"t": "ingliz"})
check("talaba ingliz tili ishiga o'tadi", str(r.url).endswith("/s") and s1.cookies.get("db") == "ingliz" and "3 ta savol" in r.text)
check("ish sahifasida Testlar oynasiga qaytish havolasi", 'href="/s/tests"' in r.text)
s1.post("/s/start")
qs = [x[0] for x in e.execute("SELECT aq.question_id FROM attempt_q aq JOIN attempts a ON a.id=aq.attempt_id JOIN users u ON u.id=a.user_id "
                              "WHERE u.login=?", (g1[0][2],))]
check("ingliz tilida 3 ta har xil savol", len(qs) == 3 == len(set(qs)), qs)
check("ingliz urinishi asosiy bazaga yozilmadi", m.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == main_att)
check("eski sessiya yopildi", cl("10.0.1.4").get("/s", cookies={"sid": old_sid}, follow_redirects=False).status_code == 303)
p = html.unescape(s1.get("/s/tests").text)
check("Testlar oynasida 1-natija saqlanib turibdi, 2-si davom etmoqda", "50.0 / 100" in p and "Ishga qaytish" in p)
check("Testlar oynasida umumiy ko'rsatkichlar: 2 ish, 1 faol, baho", "Jami ishlar</span><b>2</b>" in p and "Faol</span><b>1</b>" in p and "O'rtacha baho" in p)

# qolgan G1 talabalar: har biriga 3 ta takrorlanmas savol, savollar teng taqsimlanadi
for i, g in enumerate(g1[1:], 5):
    c = cl(f"10.0.1.{i}"); c.post("/login", data={"login": g[2], "password": g[3]}); c.post("/s/go", data={"t": "ingliz"}); c.post("/s/start")
per = {}
for uid, qid in e.execute("SELECT a.user_id, aq.question_id FROM attempt_q aq JOIN attempts a ON a.id=aq.attempt_id"):
    per.setdefault(uid, []).append(qid)
check("10 talabaning har biriga 3 ta, bittasida takror yo'q", len(per) == 10 and all(len(v) == 3 == len(set(v)) for v in per.values()))
used = [x[0] for x in e.execute("SELECT used FROM questions")]
check("30 savol 30 ta o'ringa: har savol bir martadan", sorted(used) == [1] * 30, f"{min(used)}..{max(used)}")

# ustoz paneli: faqat o'z ishi
dash = html.unescape(T.get("/t").text)
check("ingliz paneli: G1 talabalari bor, G2 yo'q", g1[3][1] in dash and g2[0][1] not in dash)
check("ingliz natijalarida birinchi ish urinishi yo'q", e.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 10)
T.post("/t/go", data={"t": ""})
check("ustoz asosiy ishga qaytadi", not T.cookies.get("db") and "Ingliz tilida" in T.get("/t").text)
check("asosiy natijalar o'zgarmadi", m.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == main_att)

# boshqa guruh talabasi: Testlar oynasi yo'q, ingliz tiliga o'ta olmaydi
s2 = cl("10.0.1.30"); r = s2.post("/login", data={"login": g2[0][2], "password": g2[0][3]})
check("G2 talaba to'g'ridan-to'g'ri o'z ishiga", str(r.url).endswith("/s") and "/s/tests" not in r.text)
s2.post("/s/go", data={"t": "ingliz"})
check("G2 talaba ingliz bazasiga kira olmaydi", not s2.cookies.get("db") and e.execute("SELECT COUNT(*) FROM users WHERE login=?", (g2[0][2],)).fetchone()[0] == 0)
s2.cookies.set("db", "ingliz")
check("cookie'ni o'zgartirib ham kira olmaydi", s2.get("/s", follow_redirects=False).status_code == 303)
check("noma'lum baza nomi rad etiladi", s1.post("/s/go", data={"t": "../x"}, follow_redirects=False).status_code == 303)

# boshqa ustozning bazasidagi bir xil login bog'lanmaydi
A.add_tenant("psix", "psixolog", "psix-parol-1")
pc = A.connect("psix"); A.add_user(pc, "student", "BOSHQA ODAM", g1[1][2], "boshqa-parol")
s3 = cl("10.0.1.31"); p = html.unescape(s3.post("/login", data={"login": g1[1][2], "password": g1[1][3]}).text)
check("boshqa ustozdagi bir xil login Testlar oynasiga qo'shilmaydi", p.count("-nazorat ishi") == 2)
check("ustoz menyusida psixologiya yo'q", T.get("/t").text.count('action="/t/go"') == 2)

# parol o'zgarsa, bog'lanish saqlanadi
uid = m.execute("SELECT id FROM users WHERE login=?", (g1[2][2],)).fetchone()[0]
T.post(f"/t/students/{uid}/password", data={"password": "yangi-parol-77"})
s4 = cl("10.0.1.32"); r = s4.post("/login", data={"login": g1[2][2], "password": "yangi-parol-77"})
check("talaba paroli o'zgardi: ikkala ish ham ochiq", str(r.url).endswith("/s/tests") and html.unescape(r.text).count("-nazorat ishi") == 2)
check("eski parol endi ishlamaydi", "noto" in html.unescape(cl("10.0.1.33").post("/login", data={"login": g1[2][2], "password": g1[2][3]}).text))
T.post("/t/password", data={"current": TPW, "new": "yangiUstoz99", "confirm": "yangiUstoz99"})
T2 = cl("10.0.1.34"); T2.post("/login", data={"login": "ustoz", "password": "yangiUstoz99"})
check("ustoz paroli o'zgardi: menyuda ikkala ish", T2.get("/t").text.count('action="/t/go"') == 2)
check("ustoz yangi parol bilan ingliz tiliga o'tadi", T2.post("/t/go", data={"t": "ingliz"}).url.path == "/t" and T2.cookies.get("db") == "ingliz")

import importlib
saved = dict(A.TENANTS)
A2 = importlib.reload(A)
check("qayta ishga tushganda ingliz bazasi topiladi", "ingliz" in A2.TENANTS and A2.TENANTS == saved)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
