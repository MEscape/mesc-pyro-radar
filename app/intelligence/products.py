"""Produkt-Erkennung: Marke + Produktname (+ Artikelnummer) aus Titel/Text für Cross-Source-Abgleich auf Produktebene.

Beispiel: Forum "… die Zena Vuurwerk - Fan Box (Neuheit 2026)" + Shop "Zena Fan Box 72 Schuss" => dasselbe Produkt
aus zwei Quellen-Familien => stärkeres Signal und "Produkt erstmals gesehen".
Generische Wörter (Neuheiten, Prospekt, Jahreszahlen, Händler ...) werden nie als Produktname gewertet.
"""
from __future__ import annotations

import hashlib
import re

ARTICLE_RE = re.compile(r"\b(?:Art\.?-?\s?Nr\.?|Artikelnummer)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-]{3,14})\b", re.I)
CODE_RE = re.compile(r"\b([A-Z]{2,4}-\d{3,6}[A-Z]?)\b")
_TOKEN = re.compile(r"^[\wÄÖÜäöüß'&+.\-]+$")
_SEPARATORS = {"-", "–", "—", ":", "|", "/", "•"}
_GENERIC = {
    "feuerwerk", "feuerwerke", "feuerwerks", "vuurwerk", "fireworks", "pyro", "pyrotechnik", "belgien", "deutschland",
    "neu", "neue", "neuen", "neuer", "neues", "neuheit", "neuheiten", "katalog", "kataloge", "prospekt", "flyer",
    "sortiment", "produkt", "produkte", "artikel", "serie", "sortimente", "news", "infos", "info", "update", "angebot",
    "angebote", "aktion", "aktionen", "shop", "online", "video", "videos", "test", "vorstellung", "überblick",
}
_STOP = {"und", "oder", "mit", "für", "von", "bei", "im", "in", "am", "an", "auf", "der", "die", "das", "den", "dem", "ist",
         "sind", "hat", "haben", "wird", "wurde", "zum", "zur", "ein", "eine", "als", "auch", "noch", "nur", "aber", "dass",
         "nach", "vor", "aus", "um", "wie", "was", "wer", "schon", "mal", "dann", "so", "nicht", "kein", "keine", "bei"}


def _is_year_or_num_noise(tok: str) -> bool:
    return bool(re.fullmatch(r"20\d\d(?:/\d{2,4})?", tok))


def extract_products(title: str, text: str, brands: list[str], extra_generic: set[str] | None = None) -> list[dict]:
    generic = _GENERIC | {g.lower() for g in (extra_generic or set())}
    brand_set = {b.lower() for b in brands}
    hay = f"{title} . {text[:500]}"
    art = None
    m = ARTICLE_RE.search(hay) or CODE_RE.search(hay)
    if m:
        art = m.group(1).upper()
    out: dict[str, dict] = {}
    for brand in brands:
        for bm in re.finditer(rf"(?<![\w]){re.escape(brand)}(?![\w])", hay, re.I):
            tail = hay[bm.end(): bm.end() + 70]
            tokens: list[str] = []
            for raw in tail.split():
                tok = raw.strip()
                if len(tok) > 1 and tok[0] in "-–—":          # "Zink-Feuerwerk": angehängter Bindestrich
                    tok = tok.lstrip("-–—")
                low = tok.lower().strip(".,;:!?()[]\"'")
                if not tok:
                    continue
                if tok in _SEPARATORS:
                    if tokens:
                        break
                    continue
                if any(ch in tok for ch in "(),;!?") or tok.endswith((":", ".")) and not tok[:-1].isdigit():
                    core = re.sub(r"[(),;!?:.]+", "", tok)
                    if core and not tokens and core.lower() not in generic and core.lower() not in brand_set \
                            and core.lower() not in _STOP and _TOKEN.match(core) and not _is_year_or_num_noise(core):
                        tokens.append(core)
                    break
                if not _TOKEN.match(tok):
                    break
                if low in brand_set or low in generic or _is_year_or_num_noise(low):
                    if tokens and (low in generic or _is_year_or_num_noise(low)):
                        break
                    continue
                if low in _STOP:
                    break
                tokens.append(tok)
                if len(tokens) >= 3:
                    break
            tokens = [t for t in tokens if t]
            if not tokens and not art:
                continue
            if tokens and not any(len(t) >= 3 and not t.isdigit() for t in tokens) and not art:
                continue
            name_key = " ".join(sorted(t.lower() for t in tokens)) or ""
            key = f"{art or ''}|{name_key}" if art and not tokens else name_key
            pid = hashlib.sha256(key.encode()).hexdigest()[:20]
            if pid in out:
                continue
            out[pid] = {"product_id": pid, "brand": brand, "canonical_name": f"{brand} {' '.join(tokens)}".strip(),
                        "article_number": art or "", "confidence": 0.95 if art else (0.8 if len(tokens) >= 2 else 0.6)}
            if len(out) >= 3:
                return list(out.values())
    return list(out.values())
