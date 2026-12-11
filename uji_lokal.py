"""Uji cepat layanan di komputer sendiri (tanpa server).

    pip install fastapi httpx
    python uji_lokal.py

Untuk menjalankan server lokal dan membuka Swagger di http://127.0.0.1:8000/docs :
    pip install uvicorn
    uvicorn app:app --reload
"""
import json

from fastapi.testclient import TestClient

from app import app

c = TestClient(app)
print("health:", c.get("/health").json())
contoh = "teh mau seblak ceker 2, krupuk oren 3rb pedes lv 2\nsama thai tea 1 es nya dikit"
r = c.post("/parse-order", json={"text": contoh})
print(r.status_code)
print(json.dumps(r.json(), ensure_ascii=False, indent=2))
assert c.post("/parse-order", json={"text": "  "}).status_code == 400
assert c.post("/parse-order", json={"text": "seblak " * 300}).status_code == 413
print("Semua uji lolos.")
