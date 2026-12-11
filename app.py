"""Layanan Pembaca Pesanan Jajanan Kiyaku (Tim A26-CS249).

Endpoint:
- POST /parse-order : teks chat pesanan -> draf item nota (JSON)
- GET  /health      : cek layanan hidup + versi model
- GET  /docs        : dokumentasi Swagger (bisa dicoba langsung)

Model: CRF (Viterbi murni Python, bobot di model/crf_kiyaku.json) + pascaproses berbasis katalog.
AI hanya membaca teks. Harga dihitung backend dari menu_id, dan kasir mengonfirmasi sebelum nota disimpan.
"""
import os
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from crf_reader import CRFReader, tokenisasi
from pascaproses import muat_katalog, susun_pesanan

BASE = Path(__file__).parent
MAKS_KARAKTER = 1000
API_KEY = os.environ.get("ORDER_READER_API_KEY")   # kalau diisi di Vercel, backend wajib kirim header X-API-Key

try:
    MODEL = CRFReader(BASE / "model" / "crf_kiyaku.json")
    KATALOG_BAWAAN = muat_katalog(BASE / "katalog_kiyaku.csv")
    GAGAL_MUAT = None
except Exception as e:                              # layanan tetap hidup, /parse-order menjawab 503
    MODEL, KATALOG_BAWAAN, GAGAL_MUAT = None, [], str(e)

app = FastAPI(
    title="Pembaca Pesanan Jajanan Kiyaku",
    version="1.0.0",
    description="Mengubah chat pesanan WhatsApp menjadi draf item nota. "
                "Item yang ragu ditandai `perlu_dicek` supaya kasir yang memutuskan.",
)


# ----------------------------------------------------------------------------- skema
class MenuKatalog(BaseModel):
    id: str = Field(..., examples=["T22"])
    nama: str = Field(..., examples=["Ceker"])
    jenis: Literal["MENU", "TOPPING", "TAMBAHAN"]
    kelompok: Optional[str] = Field("", description="Wajib untuk TAMBAHAN (mis. 'Mie Ayam Kriting') supaya ceker/kikil terbaca sebagai tambahan menu itu")
    harga: Optional[int] = Field(None, examples=[2000])
    varian: Optional[str] = Field("", description="Isi untuk menu yang punya varian harga, mis. '12rb' atau 'goang porsi anak'")


class ParseRequest(BaseModel):
    text: str = Field(..., description="Teks pesanan yang ditempel kasir (maks. 1.000 karakter)")
    menu: Optional[list[MenuKatalog]] = Field(None, description="Daftar menu AKTIF dari database. Tidak diisi = pakai katalog bawaan (untuk uji coba).")

    # Contoh di Swagger sengaja tanpa "menu", supaya "Try it out" langsung memakai katalog bawaan
    model_config = {"json_schema_extra": {"examples": [
        {"text": "teh mau seblak ceker 2, krupuk oren 3rb pedes lv 2\nsama thai tea 1 es nya dikit"}]}}


class Topping(BaseModel):
    menu_id: Optional[str]
    nama: Optional[str]
    teks_asli: str
    jumlah: int
    nominal: Optional[int]
    varian: Optional[str]
    perlu_dicek: bool
    alasan_dicek: Optional[str]


class Item(BaseModel):
    menu_id: Optional[str]
    nama: Optional[str]
    teks_asli: str
    jumlah: int
    varian: Optional[str]
    catatan: Optional[str]
    topping: list[Topping]
    perlu_dicek: bool
    alasan_dicek: Optional[str]
    otomatis: bool = Field(description="True kalau item Seblak dibuat otomatis (pelanggan hanya menulis topping)")


class TidakDikenali(BaseModel):
    teks: str
    alasan: str


class ParseResponse(BaseModel):
    items: list[Item]
    tidak_dikenali: list[TidakDikenali]
    catatan_umum: Optional[str] = Field(description="Catatan untuk seluruh pesanan: batas total, waktu ambil, pembayaran")
    model_version: str
    tokens: Optional[list[str]] = Field(None, description="Hanya muncul kalau debug=true")
    labels: Optional[list[str]] = Field(None, description="Hanya muncul kalau debug=true")


def galat(status, kode, pesan):
    return JSONResponse(status_code=status, content={"error": kode, "pesan": pesan})


CONTOH_GALAT = {
    400: {"description": "Teks kosong", "content": {"application/json": {"example": {"error": "TEKS_KOSONG", "pesan": "Teks pesanan kosong"}}}},
    401: {"description": "API key salah", "content": {"application/json": {"example": {"error": "API_KEY_SALAH", "pesan": "Header X-API-Key tidak valid"}}}},
    413: {"description": "Teks terlalu panjang", "content": {"application/json": {"example": {"error": "TEKS_TERLALU_PANJANG", "pesan": "Maksimal 1000 karakter"}}}},
    503: {"description": "Model gagal dimuat", "content": {"application/json": {"example": {"error": "MODEL_TIDAK_TERSEDIA", "pesan": "..."}}}},
}


# ----------------------------------------------------------------------------- endpoint
@app.get("/", include_in_schema=False)
def beranda():
    return {"layanan": "Pembaca Pesanan Jajanan Kiyaku", "dokumentasi": "/docs", "health": "/health"}


@app.get("/health")
def health():
    if MODEL is None:
        return galat(503, "MODEL_TIDAK_TERSEDIA", GAGAL_MUAT or "model belum dimuat")
    return {"status": "ok", "model_version": MODEL.version, "katalog_bawaan": len(KATALOG_BAWAAN)}


@app.post("/parse-order", response_model=ParseResponse, response_model_exclude_none=False, responses=CONTOH_GALAT)
def parse_order(req: ParseRequest, debug: bool = False, x_api_key: Optional[str] = Header(None)):
    """Baca teks chat pesanan menjadi draf item nota.

    - Harga TIDAK dihitung di sini; backend menghitung dari `menu_id`.
    - `perlu_dicek: true` berarti kasir perlu memilih atau mengoreksi item itu.
    - Kalau layanan error atau lambat (> 5 detik), backend sebaiknya mengarahkan kasir ke input manual.
    """
    if API_KEY and x_api_key != API_KEY:
        return galat(401, "API_KEY_SALAH", "Header X-API-Key tidak valid")
    if MODEL is None:
        return galat(503, "MODEL_TIDAK_TERSEDIA", GAGAL_MUAT or "model belum dimuat")
    teks = req.text.strip()
    if not teks:
        return galat(400, "TEKS_KOSONG", "Teks pesanan kosong")
    if len(teks) > MAKS_KARAKTER:
        return galat(413, "TEKS_TERLALU_PANJANG", f"Maksimal {MAKS_KARAKTER} karakter")

    katalog = ([{**m.model_dump(), "kelompok": m.kelompok or "", "varian": m.varian or ""} for m in req.menu]
               if req.menu else KATALOG_BAWAAN)
    tokens = tokenisasi(teks)
    labels = MODEL.tag(tokens)
    hasil = susun_pesanan(tokens, labels, katalog, MODEL.version)
    if debug:
        hasil["tokens"], hasil["labels"] = tokens, labels
    return hasil
