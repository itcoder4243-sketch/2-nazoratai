"""Maxfiylik siyosati, Foydalanish shartlari, sitemap.xml va Search Console tasdiqlash kodi.
Ishga tushirish: python tests/test_legal.py"""
import html, os, sys
os.environ["SUPERADMIN_LOGIN"] = "bosh"
os.environ["SUPERADMIN_PASSWORD"] = "sinov-admin-parol-1"  # faqat sinov bazasi uchun
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


def cl(ip):
    return TestClient(A.app, client=(ip, 1))


A.create_account("Boshqa Ustoz", "", "Fizika", "", 0, 0, 0)  # platforma rejimi
c = cl("10.0.9.1")
p = html.unescape(c.get("/privacy").text)
check("Maxfiylik siyosati ochiladi", "Maxfiylik siyosati" in p and "Kuchga kirgan sana" in p)
check("siyosatda yig'iladigan va yig'ilmaydigan ma'lumotlar", "biometrik ma'lumot" in p and "IP manzil" in p and "zarur" in p)
check("siyosatda saqlash joyi va muddatlar", "Railway" in p and "14 kungacha" in p and "30 kun" in p)
t = html.unescape(c.get("/terms").text)
check("Foydalanish shartlari ochiladi", "Foydalanish shartlari" in t and "Bepul sinov" in t and "Taqiqlanadi" in t)
check("ikkala sahifa ham kirishsiz ochiladi va bir-biriga havola", 'href="/privacy"' in t and 'href="/terms"' in p)
check("bosh sahifa pastida havolalar", 'href="/privacy"' in c.get("/").text and 'href="/terms"' in c.get("/").text)
r = c.get("/register").text
check("ro'yxatdan o'tishda rozilik havolalari", 'href="/terms"' in r and 'href="/privacy"' in r)

s = c.get("/sitemap.xml")
check("sitemap.xml: 5 ta ochiq sahifa (demo bilan)", s.status_code == 200 and "xml" in s.headers["content-type"] and s.text.count("<url>") == 5
      and "/demo</loc>" in s.text
      and "/privacy</loc>" in s.text and "/admin" not in s.text and "/t" + "<" not in s.text)
check("robots.txt sitemap'ni ko'rsatadi", "Sitemap: " in c.get("/robots.txt").text and "/sitemap.xml" in c.get("/robots.txt").text)

Ad = cl("10.0.9.2"); Ad.post("/admin/login", data={"login": "bosh", "password": "sinov-admin-parol-1"})
f = {"contact_phone": "", "contact_tg": "", "name_0": "Sinov", "price_0": "Bepul", "period_0": "", "features_0": "",
     "gsc_verify": '<meta name="google-site-verification" content="AbC123_xyz-987qwertyUIOP" />'}
Ad.post("/admin/site", data=f)
check("Search Console: butun HTML tegdan kod olinadi va bosh sahifaga qo'yiladi",
      '<meta name="google-site-verification" content="AbC123_xyz-987qwertyUIOP">' in cl("10.0.9.3").get("/").text)
bad = html.unescape(Ad.post("/admin/site", data=dict(f, gsc_verify='"><script>alert(1)</script>')).text)
check("noto'g'ri kod rad etiladi (XSS yo'q)", "Search Console kodi" in bad and "<script>alert" not in cl("10.0.9.4").get("/").text)
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
