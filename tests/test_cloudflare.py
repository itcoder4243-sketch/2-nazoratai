"""Cloudflare orqali: haqiqiy IP faqat Cloudflare'dan kelgan so'rovda CF-Connecting-IP dan olinadi.
Ishga tushirish: python tests/test_cloudflare.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _seed
A, rows = _seed.setup()
from fastapi.testclient import TestClient
ok_all = True


def check(n, c, x=""):
    global ok_all; ok_all &= bool(c); print(("OK   " if c else "XATO ") + n + (f"  [{x}]" if x else ""))


class R:
    def __init__(self, ip, h=None):
        self.client = type("C", (), {"host": ip})()
        self.headers = h or {}


check("Cloudflare'dan kelgan so'rov: haqiqiy IP sarlavhadan", A.client_ip(R("172.70.1.2", {"cf-connecting-ip": "84.54.70.10"})) == "84.54.70.10")
check("Cloudflare IPv6 ham", A.client_ip(R("2606:4700::1", {"cf-connecting-ip": "2001:db8::5"})) == "2001:db8::5")
check("Cloudflare'dan emas: soxta sarlavhaga ishonilmaydi", A.client_ip(R("84.54.70.99", {"cf-connecting-ip": "1.2.3.4"})) == "84.54.70.99")
check("buzuq sarlavha: Cloudflare IP qoladi", A.client_ip(R("172.70.1.2", {"cf-connecting-ip": "x' OR 1=1"})) == "172.70.1.2")
check("sarlavhasiz: odatdagidek", A.client_ip(R("84.54.70.99")) == "84.54.70.99")

# sinf bitta Cloudflare tuguni orqali keladi: bir o'quvchining xatolari boshqasini bloklamaydi
bad = TestClient(A.app, client=("172.70.1.2", 1))
for _ in range(9):
    bad.post("/login", data={"login": rows[0][2], "password": "xato"}, headers={"cf-connecting-ip": "84.54.70.10"})
good = TestClient(A.app, client=("172.70.1.2", 1))
r = good.post("/login", data={"login": rows[1][2], "password": rows[1][3]}, headers={"cf-connecting-ip": "84.54.70.11"})
check("bitta Cloudflare tuguni: boshqa o'quvchi bloklanmaydi", r.url.path in ("/s", "/s/tests"))
r = bad.post("/login", data={"login": rows[0][2], "password": rows[0][3]}, headers={"cf-connecting-ip": "84.54.70.10"})
check("xato tergan o'zi bloklanadi", "ko'p urinish" in r.text.replace("&#39;", "'"))
print("\nNATIJA:", "HAMMASI TO'G'RI" if ok_all else "XATOLAR BOR")
sys.exit(0 if ok_all else 1)
