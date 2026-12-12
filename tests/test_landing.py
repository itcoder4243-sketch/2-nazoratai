"""5-bosqich: bosh sahifa (reklama + kirish), narxlar va bog'lanishni super admin o'zgartiradi.
Ishga tushirish: python tests/test_landing.py"""
import html, os, re, sys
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


A.create_account("Boshqa Ustoz", "", "Fizika", "", 0, 0, 0)  # platforma rejimi: bir nechta ustoz
p = html.unescape(cl("10.0.8.1").get("/").text)
check("bosh sahifa: sarlavha, imkoniyatlar, narxlar, savollar", "Onlayn nazorat ishi — " in p and "Tizimga kirish" in p and 'id="ustozlar"' in p and 'id="oquvchilar"' in p and 'id="markazlar"' in p and 'id="imkoniyatlar"' in p
      and 'id="narxlar"' in p and "Ko'p so'raladigan savollar" in p)
check("bosh sahifa: kirish oynasi birinchi ekranda", 'action="/login"' in p and 'name="login"' in p and 'name="password"' in p)
check("bosh sahifa: bepul sinov tugmasi", p.count('href="/register"') >= 3)
check("Telegram uchun ko'rinish (og:title)", 'property="og:title"' in p and 'name="description"' in p)
check("narx berilmagan: «Kelishilgan holda»", "Kelishilgan holda" in p)
check("kichik raqamlar ko'rsatilmaydi (20 o'quvchi < 50)", "o'quvchi</span>" not in p)
check("imtihon ma'lumotlari bosh sahifada yo'q", "ta savol" not in p)

# kirish shu sahifadan ishlaydi
r = cl("10.0.8.2").post("/login", data={"login": rows[0][2], "password": rows[0][3]})
check("o'quvchi bosh sahifadan kiradi", r.url.path in ("/s", "/s/tests"))
check("ustoz bosh sahifadan kiradi", cl("10.0.8.3").post("/login", data={"login": "ustoz", "password": TPW}).url.path == "/t")
check("noto'g'ri parol xabari bosh sahifada", "noto'g'ri" in html.unescape(cl("10.0.8.4").post("/login", data={"login": "ustoz", "password": "x"}).text))

# super admin narx va bog'lanishni o'zgartiradi
Ad = cl("10.0.8.5"); Ad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})
check("admin: Bosh sahifa bo'limi", "Tariflar" in Ad.get("/admin/site").text)
f = {"contact_phone": "+998 90 000 00 00", "contact_tg": "@nazorat_admin", "hl": "1",
     "name_0": "Sinov", "price_0": "Bepul", "period_0": "7 kun", "features_0": "30 o'quvchi\n1 fan",
     "name_1": "Ustoz <b>", "price_1": "120 000 so'm", "period_1": "oyiga", "features_1": "150 o'quvchi\n3 fan\n<script>x</script>",
     "name_2": "", "price_2": "", "period_2": "", "features_2": ""}
Ad.post("/admin/site", data=f)
raw = cl("10.0.8.6").get("/").text
p = html.unescape(raw)
check("yangi narx va davr ko'rinadi", "120 000 so'm" in p and "/ oyiga" in p)
check("bo'sh nomli tarif ko'rsatilmaydi", "Maktab / kollej" not in p and len(re.findall(r'class="plan( hl)?"', p)) == 2)
check("telefon va Telegram havolasi", 'href="tel:+998900000000"' in raw and 'href="https://t.me/nazorat_admin"' in raw)
check("tarif matnida HTML/skript ishlamaydi (XSS yo'q)", "<script>x</script>" not in raw and "&lt;script&gt;" in raw and "Ustoz <b>" not in raw)
check("noto'g'ri Telegram nomi rad etiladi", "Telegram nomi" in html.unescape(Ad.post("/admin/site", data=dict(f, contact_tg="bad name!")).text))
check("boshqa saytdan forma (CSRF) — 403", Ad.post("/admin/site", data=f, headers={"origin": "https://evil.example"}).status_code == 403)
check("kirmagan odam narxni o'zgartira olmaydi", cl("10.0.8.7").post("/admin/site", data=f, follow_redirects=False).status_code == 303)

d = cl("10.0.8.10").get("/demo")
check("demo: ro'yxatsiz ochiladi, savollar va natija brauzerda", d.status_code == 200 and "Demo" in d.text and "fetch(" not in d.text
      and "/api/" not in d.text and 'href="/register"' in d.text)
p2 = cl("10.0.8.11").get("/").text
check("bosh sahifa: demo, ishonch belgilari, ketish oldidan taklif", 'href="/demo"' in p2 and "Karta shart emas" in p2 and 'id="exit"' in p2 and 'id="stick"' in p2)
check("telefon/Telegram ko'rsatilsa Telegram tugmasi", "tgfab" in p2)
r = cl("10.0.8.8").get("/robots.txt")
check("robots.txt: panellar qidiruvga chiqmaydi", r.status_code == 200 and "Disallow: /admin" in r.text and "Disallow: /t" in r.text)
check("bosh sahifa CSS keshlanadi", "max-age" in cl("10.0.8.9").get("/static/landing.css?v=1").headers.get("cache-control", ""))
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
