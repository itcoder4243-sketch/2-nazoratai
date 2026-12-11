"""3-bosqich: A/B/C/D test savollari, Excel shablon va matndan yuklash, variantlarni aralashtirish, avtomatik baholash.
Ishga tushirish: python tests/test_mcq.py"""
import html, io, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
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


def txt(r):
    return html.unescape(r.text)


def teacher(name, subject):
    res, _ = A.create_account(name, "", subject, "", 0, 0, 0)
    c = cl("10.0.4." + str(len(subject))); c.post("/login", data={"login": res["login"], "password": res["pw"]})
    return c, A.connect(res["key"]), res["key"]


def students(T, conn, n, grp="1A"):
    T.post("/t/students/add", data={"text": "\n".join(f"TEST TALABA{i:02d} {grp}" for i in range(n)), "grp": grp})
    out = []
    for r in conn.execute("SELECT login, pw_plain FROM users WHERE role='student' AND grp=? ORDER BY id", (grp,)):
        s = cl("10.0.5." + str(len(out) + 1 + (50 if grp != "1A" else 0)))
        s.post("/login", data={"login": r[0], "password": A.reveal_pw(r[1])})
        out.append(s)
    return out


def my_items(conn, s_login):
    return conn.execute("SELECT aq.*, q.qtype, q.options, q.correct FROM attempt_q aq JOIN attempts a ON a.id=aq.attempt_id "
                        "JOIN users u ON u.id=a.user_id JOIN questions q ON q.id=aq.question_id WHERE u.login=? ORDER BY aq.pos",
                        (s_login,)).fetchall()


# ---- savollarni yuklash ----
T, tc, key = teacher("Test Ustoz", "Geografiya")
wb = load_workbook(io.BytesIO(T.get("/t/qtemplate.xlsx").content))
head = [c.value for c in wb["Savollar"][1]]
check("savol shabloni: ustunlar va 2 ta namuna", head[:5] == ["Savol", "A", "B", "C", "D"] and "To'g'ri javob (A-F)" in head
      and wb["Savollar"]["A2"].value.startswith("NAMUNA") and wb["Savollar"]["A3"].value.startswith("NAMUNA"))
data = xlsx([head, [wb["Savollar"]["A2"].value, "a", "b", "", "", "", "", "A", ""],
             ["Poytaxt?", "Samarqand", "Toshkent", "Buxoro", "Xiva", None, None, "B", None],
             ["Eng uzun daryo?", "Amudaryo", "Sirdaryo", "Zarafshon", None, None, None, "a", None],
             ["Eng baland tog'?", "Xazrati Sulton", "Chimyon", None, None, None, None, "A)", None],
             ["5 variantli", "1", "2", "3", "4", "5", None, "E", None],
             ["Iqlim haqida yozing", None, None, None, None, None, None, None, None],
             ["Bitta variantli", "faqat", None, None, None, None, None, "A", None],
             ["Harf noto'g'ri", "x", "y", None, None, None, None, "D", None],
             ["Variantsiz javob", None, None, None, None, None, None, "B", None]])
p = txt(T.post("/t/questions/upload", files={"file": ("savol.xlsx", data)}))
qs = {r["text"]: r for r in tc.execute("SELECT * FROM questions")}
check("Excel: 4 test + 1 yozma qo'shildi, namuna o'tkazildi", len(qs) == 5 and "5 ta qo'shildi (4 test, 1 yozma)" in p, list(qs))
check("Excel: to'g'ri javob saqlandi", qs["Poytaxt?"]["correct"] == 1 and qs["Eng uzun daryo?"]["correct"] == 0
      and qs["Eng baland tog'?"]["correct"] == 0 and qs["5 variantli"]["correct"] == 4)
check("Excel: variantlar", json.loads(qs["Poytaxt?"]["options"]) == ["Samarqand", "Toshkent", "Buxoro", "Xiva"])
check("Excel: yozma savol", qs["Iqlim haqida yozing"]["qtype"] == "text" and qs["Iqlim haqida yozing"]["options"] is None)
check("Excel: 3 ta xato qator sababi bilan", p.count("Qo'shilmagan qatorlar") == 1 and "kamida 2 ta variant" in p
      and "To'g'ri javob noto'g'ri" in p and "variantlar yo'q" in p)
check("Excel: qayta yuklansa takror qo'shilmaydi", "5 tasi bazada bor edi" in txt(T.post("/t/questions/upload", files={"file": ("s.xlsx", data)})))

txt_in = "Qaysi biri qit'a?\nA) Osiyo\n*B) Yevropa va Osiyo\nC) Orol\n\nQaysi okean eng katta?\nA) Hind\nB) Atlantika\nC) Tinch\nJavob: C\n" \
         "Vatan haqida insho yozing\nA. Navoiy ijodi haqida yozing\nJavobsiz test?\nA) bir\nB) ikki\n"
p = txt(T.post("/t/questions/import", data={"text": txt_in}))
qs = {r["text"]: r for r in tc.execute("SELECT * FROM questions")}
check("matn: * belgisi bilan test", qs["Qaysi biri qit'a?"]["qtype"] == "mcq" and qs["Qaysi biri qit'a?"]["correct"] == 1
      and json.loads(qs["Qaysi biri qit'a?"]["options"])[1] == "Yevropa va Osiyo")
check("matn: «Javob: C» bilan test", qs["Qaysi okean eng katta?"]["correct"] == 2)
check("matn: harf bilan boshlangan yozma savol buzilmadi", qs["Vatan haqida insho yozing"]["qtype"] == "text"
      and qs["A. Navoiy ijodi haqida yozing"]["qtype"] == "text")
check("matn: javobi belgilanmagan test qo'shilmaydi, xato aytiladi", "Javobsiz test?" not in qs and "to'g'ri javob belgilanmagan" in p)

T.post("/t/questions/one", data={"qtype": "mcq", "text": "Bittalab test?", "opt_0": "ha", "opt_1": "yo'q", "opt_2": "", "correct": "B"})
T.post("/t/questions/one", data={"qtype": "text", "text": "Bittalab yozma savol"})
check("bittalab: test va yozma qo'shildi", tc.execute("SELECT qtype, correct FROM questions WHERE text='Bittalab test?'").fetchone()[:] == ("mcq", 1)
      and tc.execute("SELECT qtype FROM questions WHERE text='Bittalab yozma savol'").fetchone()[0] == "text")
check("bittalab: bitta variant rad etiladi", "kamida 2 ta" in txt(T.post("/t/questions/one", data={"qtype": "mcq", "text": "X?", "opt_0": "a", "correct": "A"})))
check("bittalab: to'g'ri javob bo'sh variantda bo'lmaydi", "To'g'ri javobni" in txt(T.post("/t/questions/one", data={"qtype": "mcq", "text": "Y?", "opt_0": "a", "opt_1": "b", "correct": "D"})))
qp = html.unescape(T.get("/t/questions").text)
check("savollar sahifasi: turi va to'g'ri javob ko'rinadi", "test," in qp and "Test" in qp and "B) Toshkent" in qp)

# ---- faqat testli fan: aralashtirish va avtomatik baholash ----
M, mc, mkey = teacher("Mat Ustoz", "Matematika testi")
lines = []
for i in range(6):
    lines += [f"{i + 1}-test: {i}+{i}=?", f"A) {2 * i}", f"B) {2 * i + 1}", f"C) {2 * i + 2}", f"D) {2 * i + 3}", "Javob: A"]
M.post("/t/questions/import", data={"text": "\n".join(lines)})
M.post("/t/settings", data={"duration_min": 30, "q_count": 3, "max_per_q": 10, "penalty_points": 5, "max_strikes": 3, "exam_title": "Matematika testi"})
check("6 ta test savoli", mc.execute("SELECT COUNT(*) FROM questions WHERE qtype='mcq'").fetchone()[0] == 6)
S = students(M, mc, 10)
logins = [r[0] for r in mc.execute("SELECT login FROM users WHERE role='student' ORDER BY id")]
for s in S:
    s.post("/s/start")
per = [[r["question_id"] for r in my_items(mc, l)] for l in logins]
check("har o'quvchiga 3 ta, bittasida takror yo'q", all(len(p_) == 3 == len(set(p_)) for p_ in per))
used = [r[0] for r in mc.execute("SELECT used FROM questions")]
check("savollar teng taqsimlandi (har biri 5 marta)", sorted(used) == [5] * 6, used)
orders = {r["opt_order"] for l in logins for r in my_items(mc, l)}
check("variantlar tartibi har xil (aralashtirilgan)", len(orders) >= 4, len(orders))
check("har tartib to'liq almashtirish", all(sorted(json.loads(o)) == [0, 1, 2, 3] for o in orders))

page = txt(S[0].get("/s/exam"))
it0 = my_items(mc, logins[0])[0]
view = A.mcq_view(it0)
check("imtihon sahifasida variantlar o'quvchi tartibida", page.index(f"<span>{view[0]['text']}</span>") < page.index(f"<span>{view[3]['text']}</span>")
      and 'type="radio"' in page and "data-mcq" in page)

# javoblar: o'quvchi 0 hammasini to'g'ri, 1 bittasini, 2 belgilamaydi; noto'g'ri raqam qabul qilinmaydi
def answer(s, login, right):
    its = my_items(mc, login)
    ans = {str(it["id"]): (str(it["correct"]) if k < right else str((it["correct"] + 1) % 4)) for k, it in enumerate(its)}
    s.post("/api/save", json={"answers": ans})
    return its

its = answer(S[0], logins[0], 3)
S[0].post("/api/save", json={"answers": {str(its[0]["id"]): "9"}})
check("mavjud bo'lmagan variant raqami qabul qilinmaydi", mc.execute("SELECT answer FROM attempt_q WHERE id=?", (its[0]["id"],)).fetchone()[0] == str(its[0]["correct"]))
S[0].post("/api/save", json={"answers": {str(its[0]["id"]): "abc"}})
check("matn javob test savoliga yozilmaydi", mc.execute("SELECT answer FROM attempt_q WHERE id=?", (its[0]["id"],)).fetchone()[0] == str(its[0]["correct"]))
answer(S[1], logins[1], 1)
for s in S[:3]:
    s.post("/api/save", json={"answers": {}, "final": True})
g = {l: mc.execute("SELECT a.graded, a.total FROM attempts a JOIN users u ON u.id=a.user_id WHERE u.login=?", (l,)).fetchone()[:] for l in logins[:3]}
check("topshirilishi bilan avtomatik baholandi", all(v[0] == 1 for v in g.values()), g)
check("ball: 3 to'g'ri = 30, 1 to'g'ri = 10, javobsiz = 0", [g[l][1] for l in logins[:3]] == [30, 10, 0], [g[l][1] for l in logins[:3]])
check("ustozda tekshirish navbati bo'sh", A.nav_todo(mkey) == 0)
# jarima: oynadan chiqqan o'quvchi
answer(S[3], logins[3], 3)
S[3].post("/api/violation", json={"id": "v1", "kind": "tab_hidden"})
S[3].post("/api/save", json={"answers": {}, "final": True})
check("jarima avtomatik ayriladi (30 - 5 = 25)", mc.execute("SELECT a.total, a.deduct FROM attempts a JOIN users u ON u.id=a.user_id WHERE u.login=?",
      (logins[3],)).fetchone()[:] == (25, 5))
# natija e'lon qilinmaguncha o'quvchi ko'rmaydi
check("e'londan oldin o'quvchi ballni ko'rmaydi", "Ish yuborildi" in txt(S[0].get("/s")))
M.post("/t/publish", data={"on": 1})
hp = txt(S[1].get("/s"))
check("e'londan keyin: to'g'ri va noto'g'ri variantlar belgilangan", 'class="opt ok"' in S[1].get("/s").text and 'class="opt no"' in S[1].get("/s").text
      and "sizning javobingiz" in hp and "10.0 / 30" in hp)
# vaqt tugaganda ham baholanadi
answer(S[4], logins[4], 2)
mc.execute("UPDATE attempts SET deadline=1 WHERE user_id=(SELECT id FROM users WHERE login=?)", (logins[4],))
M.get("/t/results")
check("vaqti tugagan ish ham avtomatik baholanadi", mc.execute("SELECT a.graded, a.total FROM attempts a JOIN users u ON u.id=a.user_id WHERE u.login=?",
      (logins[4],)).fetchone()[:] == (1, 20))

# ---- aralash fan: test + yozma ----
X, xc, xkey = teacher("Aralash Ustoz", "Aralash fan")
X.post("/t/questions/import", data={"text": "Test savol?\nA) to'g'ri\nB) xato\nJavob: A\nYozma savol: fikringiz?"})
X.post("/t/settings", data={"duration_min": 30, "q_count": 2, "max_per_q": 20, "penalty_points": 10, "max_strikes": 3, "exam_title": "Aralash fan"})
XS = students(X, xc, 1, grp="2B")
xl = xc.execute("SELECT login FROM users WHERE role='student'").fetchone()[0]
XS[0].post("/s/start")
its = my_items(xc, xl)
ans = {str(i["id"]): ("0" if i["qtype"] == "mcq" else "Mening fikrim shunday...") for i in its}
XS[0].post("/api/save", json={"answers": ans, "final": True})
att = xc.execute("SELECT * FROM attempts").fetchone()
sc = {i["qtype"]: i["score"] for i in my_items(xc, xl)}
check("aralash: test qismi baholandi, ish ustoz tekshiruvida", sc["mcq"] == 20 and sc["text"] is None and att["graded"] == 0)
check("aralash: tekshirish navbatida 1 ta ish", A.nav_todo(xkey) == 1)
ap = txt(X.get(f"/t/attempt/{att['id']}"))
check("tekshirish sahifasi: test savolida avtomatik ball va to'g'ri javob", "Ball (avtomatik)" in ap and "to'g'ri javob" in ap and "(talaba tanladi)" in ap)
tid = [i for i in its if i["qtype"] == "text"][0]["id"]
mid = [i for i in its if i["qtype"] == "mcq"][0]["id"]
X.post(f"/t/attempt/{att['id']}/grade", data={f"score_{tid}": "15", f"score_{mid}": "0", f"auto_{mid}": "0"})
att = xc.execute("SELECT * FROM attempts").fetchone()
check("aralash: ustoz test balini o'zgartira olmaydi, jami 20 + 15", att["graded"] == 1 and att["total"] == 35, att["total"])

# to'g'ri javob o'zgartirilsa (baholanmagan ishlarda) qayta hisoblanadi; variantlar soni o'zgarmaydi
q = xc.execute("SELECT * FROM questions WHERE qtype='mcq'").fetchone()
r = txt(X.post(f"/t/questions/edit/{q['id']}", data={"text": q["text"], "opt_0": "to'g'ri", "opt_1": "xato", "opt_2": "yangi", "correct": "A"}))
check("javob berilgan savolda variantlar sonini o'zgartirib bo'lmaydi", "variantlar sonini" in r)
X.post(f"/t/questions/edit/{q['id']}", data={"text": q["text"] + " (tahrir)", "opt_0": "to'g'ri", "opt_1": "xato", "correct": "B"})
check("matn va to'g'ri javob o'zgardi", xc.execute("SELECT correct, text FROM questions WHERE id=?", (q["id"],)).fetchone()[:] == (1, q["text"] + " (tahrir)"))
check("baholangan ish balli o'zgarmadi", xc.execute("SELECT total FROM attempts").fetchone()[0] == 35)

# qayta topshirish: tarixda test javobi matn ko'rinishida
X.post(f"/t/attempt/{att['id']}/retake", data={"carry": "0"})
h = json.loads(xc.execute("SELECT data FROM history").fetchone()[0])
mh = [i for i in h["items"] if re.fullmatch(r"[AB]\) to'g'ri", i["answer"])]
check("tarixda test javobi «harf) variant» ko'rinishida (o'quvchi ko'rgan harf)", len(mh) == 1, [i["answer"] for i in h["items"]])

# eski (yozma) baza o'zgarmadi
m = A.connect("")
check("asosiy bazadagi yozma savollar o'zgarmadi", m.execute("SELECT COUNT(*) FROM questions WHERE qtype='text'").fetchone()[0] == 100)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
