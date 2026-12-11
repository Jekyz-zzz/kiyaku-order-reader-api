"""Pascaproses pembaca pesanan Jajanan Kiyaku.

Mengubah hasil model (token + label BIO) menjadi item nota sesuai kontrak API /parse-order:
- menggabungkan entitas menjadi item (menu + topping + varian + jumlah/nominal + catatan)
- membuat item Seblak otomatis kalau pesanan hanya berisi topping
- mencocokkan teks ke katalog (fuzzy, tahan typo, kata menempel, dan nama yang disingkat)
- mengubah nominal menjadi jumlah (kerupuk oren 3rb -> 3 x 1.000)
- memilih varian harga dari nominal atau kata varian (udang keju 12k -> Udang Keju 12rb)
- menandai "perlu dicek" kalau ragu, supaya kasir yang memutuskan

Hanya memakai library standar Python, jadi ringan untuk dijalankan di Vercel.
AI tidak menghitung harga akhir: backend menghitung ulang dari menu_id.
"""
import csv
import re
from difflib import SequenceMatcher

AMBANG_COCOK = 0.7      # skor minimum supaya teks dianggap cocok dengan item katalog
SELISIH_SETARA = 0.05   # kandidat dengan selisih skor sekecil ini dianggap setara (ambigu)

# Ejaan yang sering dipakai pelanggan -> ejaan katalog. Typo lain ditangani pencocokan fuzzy.
EJAAN = {"krupuk": "kerupuk", "telor": "telur", "mi": "mie", "baso": "bakso", "makaroni": "makroni",
         "kwetiau": "kwetiaw", "capucino": "cappucino", "cappuccino": "cappucino", "sblk": "seblak",
         "seblaknya": "seblak", "cikua": "chikuwa", "cikuwa": "chikuwa", "wntn": "wonton", "orange": "oren",
         "dumping": "dumpling", "dumplng": "dumpling", "strawberi": "strawberry", "strwberi": "strawberry",
         "coklt": "coklat", "gen": "genz"}
ANGKA_KATA = {"se": 1, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7,
              "delapan": 8, "sembilan": 9, "sepuluh": 10}
KATA_SEBLAK = ("sebl", "sblk")
VARIAN_SEBLAK = {"kuah", "kering", "nyemek"}
# Catatan yang berlaku untuk seluruh pesanan (batas total, pembayaran, waktu ambil), bukan untuk satu item
CATATAN_UMUM_RE = re.compile(r"\d+\s*(rb|k|ribu)|bajet|budget|total|semua|bayar|transfer|trf|cash|shopee|"
                             r"ambil|diambil|dianter|antar|bungkus|jam\b", re.I)


# ----------------------------------------------------------------------------- katalog
def muat_katalog(path):
    """Baca katalog CSV (format katalog_kiyaku.csv) menjadi daftar dict."""
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({"id": r["id"], "nama": r["nama"], "jenis": r["jenis"], "kelompok": r.get("kelompok") or "",
                         "harga": int(r["harga"]) if r.get("harga") else None, "varian": r.get("varian") or ""})
    return rows


def norm(teks):
    teks = re.sub(r"\(.*?\)", " ", (teks or "").lower())
    teks = re.sub(r"[^0-9a-z\s]", " ", teks)
    out = []
    for w in teks.split():
        out.extend(EJAAN.get(w, w).split())
    return out


def _mirip(a, b):
    return a == b or (len(a) >= 3 and b.startswith(a)) or SequenceMatcher(None, a, b).ratio() >= 0.75


def skor_nama(q, nama):
    """Skor 0-1 antara kata-kata teks pelanggan (q, sudah dinormalisasi) dan nama katalog."""
    n = norm(nama)
    if not q or not n:
        return 0.0
    r_tempel = SequenceMatcher(None, "".join(q), "".join(n)).ratio()        # kata menempel: makronicoklat
    q_cov = sum(any(_mirip(a, b) for b in n) for a in q) / len(q)           # kata pelanggan yang dikenali
    n_cov = sum(any(_mirip(a, b) for a in q) for b in n) / len(n)           # kelengkapan nama katalog
    bonus = 0.01 if _mirip(q[0], n[0]) else 0.0                          # kata pertama sama: telor -> Telur Ayam
    return min(1.0, max(r_tempel, 0.6 * q_cov + 0.4 * n_cov) + bonus)


def skor_varian(teks_varian, row):
    q = norm(teks_varian)
    v = norm(row["varian"].replace(";", " "))
    if not q or not v:
        return 0.0
    return sum(any(_mirip(a, b) for b in v) for a in q) / len(q)


def nama_lengkap(row):
    v = row["varian"]
    return f"{row['nama']} ({v})" if v and ";" not in v else row["nama"]


def cocokkan(teks, kandidat, varian=None, nominal=None, jumlah=None):
    """Kembalikan (row terbaik atau None, alasan ragu atau None)."""
    q = norm(teks)
    if not q or not kandidat:
        return None, "tidak ada di katalog"
    scored = sorted(((skor_nama(q, r["nama"]), r) for r in kandidat), key=lambda x: -x[0])
    best = scored[0][0]
    if best < AMBANG_COCOK:
        return None, "tidak ada di katalog"
    setara = [r for s, r in scored if best - s <= SELISIH_SETARA]
    if len(setara) > 1 and varian:                                   # pilih dari kata varian
        sv = [(skor_varian(varian, r), r) for r in setara]
        top = max(s for s, _ in sv)
        if top > 0:
            setara = [r for s, r in sv if s == top]
    if len(setara) > 1 and nominal:                                  # pilih dari nominal
        if jumlah:                                                   # "basreng 5rb 2": 5rb = harga satuan
            pas = [r for r in setara if r["harga"] and r["harga"] == nominal]
        else:                                                        # "kerupuk oren 3rb" = 3 x 1.000
            pas = [r for r in setara if r["harga"] and nominal % r["harga"] == 0]
            pas = [r for r in pas if r["harga"] == nominal] or pas
        if pas:
            setara = pas
    if len(setara) == 1:
        return setara[0], None
    return setara[0], "bisa beberapa item: " + ", ".join(nama_lengkap(r) for r in setara[:4])


# ----------------------------------------------------------------------------- angka
def ke_rupiah(teks):
    t = teks.lower().replace(" ", "")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", t):                          # 10.000
        return int(re.sub(r"[.,]", "", t))
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)(rb|rbu|ribu|k|rban|rbun|rbeun)?", t)
    if not m:
        return None
    angka = float(m.group(1).replace(",", "."))
    if m.group(2):
        return int(round(angka * 1000))
    return int(angka) if angka >= 500 else None                           # angka kecil tanpa satuan bukan uang


def ke_jumlah(teks):
    t = teks.lower().replace(" ", "")
    if t in ANGKA_KATA:
        return ANGKA_KATA[t]
    m = re.match(r"(\d+)", t)
    return int(m.group(1)) if m else None


def rp(v):
    return f"{v:,}".replace(",", ".")


# ----------------------------------------------------------------------------- label -> span
def perbaiki_label(tokens, labels):
    """Aturan pasti untuk pola angka. Berlaku untuk model apa pun (CRF maupun IndoBERT)."""
    labels = list(labels)
    for i, t in enumerate(tokens):
        tl, ent = t.lower(), (labels[i][2:] if labels[i] != "O" else "O")
        if re.fullmatch(r"\d+(x|porsi|pcs|bks|bungkus)", tl) and ent in ("NOMINAL", "VARIAN", "MENU", "TOPPING"):
            labels[i] = "B-JUMLAH"
        elif re.fullmatch(r"\d+(?:[.,]\d+)?(rb|k|ribu)", tl) and ent == "JUMLAH":
            labels[i] = "B-NOMINAL"
    prev = "O"
    for i, l in enumerate(labels):                                     # I-X tanpa X sebelumnya -> B-X
        if l.startswith("I-") and prev[2:] != l[2:]:
            labels[i] = "B-" + l[2:]
        prev = labels[i]
    return labels


def ambil_span(tokens, labels):
    spans, cur = [], None
    for t, l in zip(tokens, labels):
        if l == "O" or t == "<NL>":
            cur = None
            continue
        tag, ent = l.split("-", 1)
        if tag == "B" or cur is None or cur["label"] != ent:
            cur = {"label": ent, "tokens": [t]}
            spans.append(cur)
        else:
            cur["tokens"].append(t)
    for s in spans:
        s["teks"] = " ".join(s["tokens"])
    return spans


def pecah_topping(teks, topping_rows):
    """'ceker tulang' (dua topping tanpa pemisah) -> ['ceker', 'tulang']. Nama utuh yang cocok tidak dipecah."""
    q = teks.split()
    terbaik = lambda ws: max((skor_nama(norm(" ".join(ws)), r["nama"]) for r in topping_rows), default=0)
    if len(q) < 2 or terbaik(q) >= 0.9:
        return [teks]
    for i in range(1, len(q)):
        if terbaik(q[:i]) >= 0.9 and terbaik(q[i:]) >= 0.9:
            return [" ".join(q[:i])] + pecah_topping(" ".join(q[i:]), topping_rows)
    return [teks]


# ----------------------------------------------------------------------------- susun pesanan
def _item(teks, seblak=False, otomatis=False):
    return {"menu_id": None, "nama": None, "teks_asli": teks, "jumlah": None, "varian": None, "catatan": None,
            "topping": [], "perlu_dicek": False, "alasan_dicek": None, "otomatis": otomatis,
            "_nama": teks, "_nominal": None, "_seblak": seblak, "_kelompok": None, "_alasan": []}


def _topping(teks):
    return {"menu_id": None, "nama": None, "teks_asli": teks, "jumlah": None, "nominal": None, "varian": None,
            "perlu_dicek": False, "alasan_dicek": None, "_nama": teks, "_alasan": [], "_row": None}


def _tambah(obj, kunci, teks, pemisah="; "):
    obj[kunci] = teks if not obj[kunci] else f"{obj[kunci]}{pemisah}{teks}"


def _isi(obj, row, ragu, nominal):
    """Isi menu_id/nama dari katalog, lalu hitung jumlah dari nominal kalau perlu."""
    if row is None:
        obj["_alasan"].append(ragu or "tidak ada di katalog, harga diisi kasir")
        obj["jumlah"] = obj["jumlah"] or 1
        return
    obj["menu_id"], obj["nama"] = row["id"], row["nama"]
    if ragu:
        obj["_alasan"].append(ragu)
    elif row["varian"] and ";" not in row["varian"]:
        obj["varian"] = row["varian"]                               # varian harga yang terpilih, mis. "goang porsi anak"
    harga = row["harga"]
    if nominal and harga:
        if obj["jumlah"]:
            if nominal != harga:
                obj["_alasan"].append(f"nominal {rp(nominal)} beda dengan harga {rp(harga)}")
        elif nominal % harga == 0:
            obj["jumlah"] = nominal // harga
        else:
            obj["jumlah"] = max(1, round(nominal / harga))
            obj["_alasan"].append(f"nominal {rp(nominal)} tidak pas dengan harga {rp(harga)}")
    obj["jumlah"] = obj["jumlah"] or 1


def susun_pesanan(tokens, labels, katalog, model_version="crf-v1"):
    """tokens + label BIO -> dict sesuai kontrak API /parse-order."""
    labels = perbaiki_label(tokens, labels)
    spans = ambil_span(tokens, labels)

    seblak_row = next((r for r in katalog if r["jenis"] == "MENU" and norm(r["nama"]) == ["seblak"]), None)
    menu_rows = [r for r in katalog if r["jenis"] == "MENU" and r is not seblak_row]
    topping_rows = [r for r in katalog if r["jenis"] == "TOPPING"]
    tambahan_rows = [r for r in katalog if r["jenis"] == "TAMBAHAN"]

    items, tidak_dikenali, catatan_umum = [], [], []
    item = seblak = target = None            # item aktif, item seblak aktif, entitas terakhir (item/topping)
    jumlah_tunda, prev_label = None, None

    rapi = []
    for s in spans:
        q = s["teks"].split()
        if s["label"] == "MENU" and len(q) > 1 and q[0].lower().startswith(KATA_SEBLAK):
            rapi.append({"label": "MENU", "teks": q[0]})
            rapi.append({"label": "TOPPING", "teks": " ".join(q[1:])})
        elif s["label"] == "TOPPING":
            rapi.extend({"label": "TOPPING", "teks": t} for t in pecah_topping(s["teks"], topping_rows))
        else:
            rapi.append(s)
    spans = rapi

    for idx, s in enumerate(spans):
        lab, teks = s["label"], s["teks"]
        berikut = spans[idx + 1]["label"] if idx + 1 < len(spans) else None

        if lab == "MENU":
            q = norm(teks)
            item = _item(teks, seblak=bool(q) and q[0].startswith(KATA_SEBLAK))
            if item["_seblak"]:
                seblak = item
            else:
                row, _ = cocokkan(teks, menu_rows)
                item["_kelompok"] = row["kelompok"] if row else None
            items.append(item)
            target = item
            if jumlah_tunda is not None:
                item["jumlah"], jumlah_tunda = jumlah_tunda, None

        elif lab == "TOPPING":
            tp = _topping(teks)
            if item is not None and not item["_seblak"] and item["_kelompok"]:   # tambahan menu non-seblak (ceker, kikil)
                rows_klp = [r for r in tambahan_rows if r["kelompok"] == item["_kelompok"]]
                row, _ = cocokkan(teks, rows_klp) if rows_klp else (None, None)
                tp["_row"] = row
            if tp["_row"] is not None:
                item["topping"].append(tp)
            else:
                if seblak is None or (item is not None and item is not seblak):
                    seblak = _item("", seblak=True, otomatis=True)          # pesanan topping tanpa kata "seblak"
                    items.append(seblak)
                item = seblak
                seblak["topping"].append(tp)
            target = tp
            if jumlah_tunda is not None:
                tp["jumlah"], jumlah_tunda = jumlah_tunda, None

        elif lab == "VARIAN":
            v = " ".join(norm(teks))
            ke_item = item is not None and (prev_label == "CATATAN" or (item["_seblak"] and v in VARIAN_SEBLAK))
            tujuan = item if (ke_item or target is None) else target
            if tujuan is None:
                tidak_dikenali.append({"teks": teks, "alasan": "varian tanpa item"})
            else:
                _tambah(tujuan, "varian", teks, pemisah=" ")
                if tujuan is target:
                    tujuan["teks_asli"] += f" {teks}"

        elif lab == "JUMLAH":
            n = ke_jumlah(teks)
            if target is None or (target["jumlah"] is not None and berikut in ("MENU", "TOPPING")):
                jumlah_tunda = n                                      # "1 matcha": jumlah sebelum item
            elif target["jumlah"] is None:
                target["jumlah"] = n
                target["teks_asli"] += f" {teks}"
            else:
                tidak_dikenali.append({"teks": teks, "alasan": "jumlah ganda"})

        elif lab == "NOMINAL":
            if target is None:
                tidak_dikenali.append({"teks": teks, "alasan": "nominal tanpa item"})
            else:
                target["nominal" if "nominal" in target else "_nominal"] = ke_rupiah(teks)
                target["teks_asli"] += f" {teks}"

        elif lab == "CATATAN":
            if item is None or CATATAN_UMUM_RE.search(teks):
                catatan_umum.append(teks)
            else:                                                     # catatan dicatat di level item (nota)
                _tambah(item, "catatan", teks)
        prev_label = lab

    if jumlah_tunda is not None:
        tidak_dikenali.append({"teks": str(jumlah_tunda), "alasan": "jumlah tanpa item"})

    # ---- cocokkan ke katalog dan hitung jumlah
    for it in items:
        if it["_seblak"]:
            if seblak_row:
                it["menu_id"], it["nama"] = seblak_row["id"], seblak_row["nama"]
            if it["_nominal"]:
                _tambah(it, "catatan", f"nominal {rp(it['_nominal'])}")
                it["_alasan"].append("seblak ditulis dengan nominal, cek isi topping")
            if not it["topping"]:
                it["_alasan"].append("seblak tanpa topping")
            for tp in it["topping"]:
                row, ragu = cocokkan(tp["_nama"], topping_rows, varian=tp["varian"], nominal=tp["nominal"], jumlah=tp["jumlah"])
                _isi(tp, row, ragu, tp["nominal"])
        else:
            row, ragu = cocokkan(it["_nama"], menu_rows, varian=it["varian"], nominal=it["_nominal"], jumlah=it["jumlah"])
            _isi(it, row, ragu, it["_nominal"])
            for tp in it["topping"]:
                _isi(tp, tp["_row"], None, tp["nominal"])
        it["jumlah"] = it["jumlah"] or 1

    # ---- rapikan keluaran
    for it in items:
        for tp in it["topping"]:
            tp["perlu_dicek"] = bool(tp["_alasan"])
            tp["alasan_dicek"] = "; ".join(tp["_alasan"]) or None
            for k in ("_nama", "_alasan", "_row"):
                tp.pop(k)
        alasan = it["_alasan"] + [f"{tp['teks_asli']}: {tp['alasan_dicek']}" for tp in it["topping"] if tp["perlu_dicek"]]
        it["perlu_dicek"] = bool(alasan)
        it["alasan_dicek"] = "; ".join(alasan) or None
        for k in ("_nama", "_nominal", "_seblak", "_kelompok", "_alasan"):
            it.pop(k)
    return {"items": items, "tidak_dikenali": tidak_dikenali,
            "catatan_umum": "; ".join(catatan_umum) or None, "model_version": model_version}
