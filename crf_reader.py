"""Model CRF untuk layanan pembaca pesanan: tokenisasi + fitur + prediksi label BIO.

Harus identik dengan notebook CRF_Baseline_Order_Reader.ipynb (TOKEN_RE, fitur_token, fitur_kalimat).

Prediksi memakai algoritma Viterbi murni Python dari bobot CRF yang diekspor ke JSON
(crf_kiyaku.json, ±100 KB). Tidak butuh library apa pun, jadi aman dan ringan di Vercel.
Hasilnya identik dengan python-crfsuite (sudah diuji di data dev dan data latih).
"""
import json
import re

TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?[^\W\d_]*|[^\W\d_]+|[^\w\s]")   # sama dengan generator.py
NL = "<NL>"
UANG_RE = re.compile(r"^\d+(?:[.,]\d+)?(?:rb|rbu|ribu|k|rbeun|rbun|rban)$|^\d{4,}$")
KONTEKS = ("w", "suf3", "is_digit", "is_uang", "is_punct", "is_nl", "lex_menu", "lex_top", "lex_var")


def tokenisasi(text):
    out, lines = [], text.split("\n")
    for i, line in enumerate(lines):
        out += TOKEN_RE.findall(line)
        if i < len(lines) - 1 and line.strip():
            out.append(NL)
    return out


def fitur_token(w, seblak_seen, depth, lex):
    wl = w.lower()
    return {
        "bias": 1.0,
        "w": wl,
        "suf3": wl[-3:], "suf2": wl[-2:], "pre3": wl[:3], "pre2": wl[:2],
        "is_title": w.istitle(), "is_upper": w.isupper() and len(w) > 1,
        "is_digit": w.isdigit(),
        "is_uang": bool(UANG_RE.match(wl)),
        "is_qty_x": bool(re.fullmatch(r"\d+x", wl)),
        "is_qty_porsi": bool(re.fullmatch(r"\d+(?:porsi|pcs)", wl)),
        "has_digit": any(c.isdigit() for c in w),
        "is_punct": w != NL and not any(c.isalnum() for c in w),
        "is_nl": w == NL,
        "len": min(len(w), 8),
        "lex_menu": wl in lex["menu"], "lex_top": wl in lex["topping"], "lex_var": wl in lex["varian"],
        "seblak_seen": seblak_seen,
        "dalam_kurung": depth > 0,
    }


def fitur_kalimat(tokens, lex):
    base, seen, depth = [], False, 0
    for w in tokens:
        base.append(fitur_token(w, seen, depth, lex))
        if w.lower().startswith(("sebl", "sblk")):
            seen = True
        if w == "(":
            depth += 1
        elif w == ")":
            depth = max(0, depth - 1)
    feats = []
    for i in range(len(tokens)):
        f = dict(base[i])
        for off in (-2, -1, 1, 2):
            j = i + off
            if 0 <= j < len(tokens):
                for k in KONTEKS:
                    f[f"{off}:{k}"] = base[j][k]
            else:
                f[f"{off}:{'BOS' if off < 0 else 'EOS'}"] = True
        feats.append(f)
    return feats


def _atribut(fitur):
    """Ubah dict fitur menjadi (nama atribut, nilai) seperti cara crfsuite membacanya."""
    for k, v in fitur.items():
        if isinstance(v, str):
            yield f"{k}:{v}", 1.0
        elif v:                                   # bool/angka; nilai 0/False tidak berpengaruh
            yield k, float(v)


class CRFReader:
    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
        self.labels = m["labels"]
        self.state = m["state"]                   # atribut -> {label: bobot}
        self.trans = m["trans"]                   # label_dari -> {label_ke: bobot}
        self.lex = {k: set(v) for k, v in m["lex"].items()}
        self.version = m.get("versi", "crf")

    def _emisi(self, fitur):
        skor = dict.fromkeys(self.labels, 0.0)
        for a, v in _atribut(fitur):
            for lab, w in self.state.get(a, {}).items():
                skor[lab] += w * v
        return skor

    def tag(self, tokens):
        """Viterbi: urutan label dengan skor total (emisi + transisi) tertinggi."""
        if not tokens:
            return []
        emisi = [self._emisi(f) for f in fitur_kalimat(tokens, self.lex)]
        best, back = [emisi[0]], []
        for t in range(1, len(tokens)):
            cur, ptr = {}, {}
            for y in self.labels:
                cand = max(self.labels, key=lambda p: best[-1][p] + self.trans.get(p, {}).get(y, 0.0))
                cur[y] = best[-1][cand] + self.trans.get(cand, {}).get(y, 0.0) + emisi[t][y]
                ptr[y] = cand
            best.append(cur)
            back.append(ptr)
        y = max(self.labels, key=lambda l: best[-1][l])
        path = [y]
        for ptr in reversed(back):
            y = ptr[y]
            path.append(y)
        return path[::-1]
