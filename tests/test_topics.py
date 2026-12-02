"""Mavzular: "N-mavzu" sarlavhali import va har talabaga har mavzudan bittadan savol.
Ishga tushirish: python tests/test_topics.py"""
import os, sys, tempfile
os.environ["NAZORAT_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["TEACHER_PASSWORD"] = "ustoz123"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import warnings; warnings.filterwarnings("ignore")
import app as A
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


db = A.connect
T = TestClient(A.app); T.post("/login", data={"login": "ustoz", "password": "ustoz123"})
text = "\n".join(f"{m}-mavzu. Mavzu nomi {m}\n" + "\n".join(f"{m}-mavzu {i}-savol matni" for i in range(1, 21)) for m in range(1, 5))
T.post("/t/questions/import", data={"text": text})
rows = db().execute("select topic, count(*) c from questions group by topic order by topic").fetchall()
check("80 savol, 4 mavzu x 20", [(r["topic"], r["c"]) for r in rows] == [(f"{m}-mavzu. Mavzu nomi {m}", 20) for m in range(1, 5)], [tuple(r) for r in rows])
check("sarlavha qatorlari savol bo'lib qo'shilmaydi", db().execute("select count(*) from questions where text like '%Mavzu nomi%'").fetchone()[0] == 0)
T.post("/t/settings", data={"duration_min": 60, "q_count": 4, "max_per_q": 25, "penalty_points": 10, "max_strikes": 3, "exam_title": "Fan"})
T.post("/t/students/add", data={"text": "\n".join(f"TALABA{i:02d} SINOV; t{i:02d}; p{i:02d}; 101" for i in range(1, 41)), "grp": ""})
good, used = True, {}
for i in range(1, 41):
    c = TestClient(A.app, client=(f"10.1.0.{i}", 1)); c.post("/login", data={"login": f"t{i:02d}", "password": f"p{i:02d}"}); c.post("/s/start")
    qs = db().execute("select q.topic from attempt_q aq join attempts a on a.id=aq.attempt_id join users u on u.id=a.user_id "
                      "join questions q on q.id=aq.question_id where u.login=? order by aq.pos", (f"t{i:02d}",)).fetchall()
    good &= [r["topic"].split(".")[0] for r in qs] == ["1-mavzu", "2-mavzu", "3-mavzu", "4-mavzu"]
check("har talabada 4 savol: 1-, 2-, 3-, 4-mavzudan bittadan, tartib bilan", good)
u = [r[0] for r in db().execute("select used from questions")]
check("savollar teng taqsimlanadi (40 talaba / 20 savol = har biri 2 marta)", min(u) == 2 and max(u) == 2, (min(u), max(u)))
# o'chirilgan savol o'rniga shu mavzudan
c = TestClient(A.app, client=("10.2.0.1", 1)); T.post("/t/students/one", data={"name": "YANGI TALABA", "grp": "101", "login": "y1", "password": "py1"})
uid = db().execute("select id from users where login='y1'").fetchone()[0]
for pos, q in enumerate(A.pick_questions(db(), 4), 1):
    db().execute("insert into assigned(user_id,question_id,pos) values(?,?,?)", (uid, q, pos))
q2 = db().execute("select a.question_id, q.topic from assigned a join questions q on q.id=a.question_id where user_id=? and pos=2", (uid,)).fetchone()
db().execute("delete from attempt_q where question_id=?", (q2[0],))
T.post(f"/t/questions/delete/{q2[0]}")
new = db().execute("select q.topic from assigned a join questions q on q.id=a.question_id where user_id=? and pos=2", (uid,)).fetchone()
check("o'chirilgan savol o'rniga shu mavzudan savol beriladi", new and new[0] == q2[1], new and new[0])
check("savollar sahifasida mavzu ko'rinadi", "1-mavzu" in T.get("/t/questions").text)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
