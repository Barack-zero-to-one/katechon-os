# -*- coding: utf-8 -*-
"""
katechon/security/screenshot_integrity.py — Anti-recyclage screenshot renforcé (module pur).

Le SHA-256 des bytes bruts ne détecte QUE le doublon strictement identique :
1 pixel modifié ou une re-compression JPEG produit un hash neuf (PoC confirmé,
finding #3). Ce module ajoute deux couches robustes :

  1. Référence de transaction (normaliser_reference) : identifiant unique par
     paiement réel, lu par l'OCR puis — dans le code historique — jeté. La
     dédupliquer tue le recyclage par ré-encodage, quel que soit le nombre de
     pixels modifiés.
  2. Perceptual hash (dhash + hamming) : empreinte perceptuelle 64 bits, stable
     au 1px / à la re-compression (distance de Hamming ~0). Filet de sécurité
     quand l'OCR ne parvient pas à lire une référence fiable.

Module PUR : Pillow importé paresseusement dans dhash() ; le reste (référence,
hamming, seuil) est sans dépendance et testable partout.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timedelta
from typing import Optional

REFERENCE_MIN_LEN = 6      # en-deçà, OCR trop court/peu fiable → on ne déduplique pas
SEUIL_NEAR_DUP    = 6      # Hamming <= 6/64 → images perceptuellement identiques


def normaliser_reference(ref) -> str:
    """
    Normalise une référence de transaction MoMo/OM pour la déduplication :
    majuscules + caractères alphanumériques seuls (retire espaces, points, tirets
    que l'OCR place de façon instable). Renvoie "" si le résultat est trop court
    (< REFERENCE_MIN_LEN) — signal OCR peu fiable, on ne risque pas un faux positif.
    """
    if not ref:
        return ""
    norm = "".join(ch for ch in str(ref).upper() if ch.isalnum())
    return norm if len(norm) >= REFERENCE_MIN_LEN else ""


def hamming(a: int, b: int) -> int:
    """Distance de Hamming entre deux perceptual hashes (nombre de bits différents)."""
    return bin(int(a) ^ int(b)).count("1")


def est_near_duplicate(h1, h2, seuil: int = SEUIL_NEAR_DUP) -> bool:
    """True si deux dHash sont à <= seuil bits l'un de l'autre → même image (recyclage)."""
    if h1 is None or h2 is None:
        return False
    return hamming(h1, h2) <= seuil


def dhash(image_bytes: bytes, taille: int = 8) -> Optional[int]:
    """
    Difference hash (dHash) sur `taille*taille` bits (64 par défaut), robuste au
    1px et à la re-compression. Renvoie None si l'image est indécodable (Pillow
    absent ou bytes invalides) — l'appelant retombe alors sur le byte-hash.
    """
    if not image_bytes:
        return None
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes)).convert("L").resize(
            (taille + 1, taille), Image.LANCZOS)
    except Exception:
        return None
    px = img.load()
    bits = 0
    for y in range(taille):
        for x in range(taille):
            bits = (bits << 1) | (1 if px[x, y] > px[x + 1, y] else 0)
    return bits


def dhash_hex(image_bytes: bytes, taille: int = 8) -> str:
    """dHash en hexadécimal pour stockage TEXT (évite le débordement BIGINT signé).
    "" si indécodable."""
    h = dhash(image_bytes, taille)
    return "" if h is None else format(h, "016x")


def hex_vers_int(h: str) -> Optional[int]:
    """Reconvertit un dHash hexadécimal stocké en entier. None si vide/invalide."""
    if not h:
        return None
    try:
        return int(h, 16)
    except (ValueError, TypeError):
        return None


# ── 3. Date du reçu (règle v9.18 : « screenshot plus vieux que 24h → rejeté ») ──
DELAI_RECU_MAX_H = 24      # un reçu daté de plus de 24 h (ou à venir de plus de 24 h) est refusé
ANNEES_RECU      = (2020, 2035)

_RE_REF_PP   = re.compile(r"PP(\d{2})(\d{2})(\d{2})\.?(\d{2})(\d{2})")
_RE_DATE_ISO = re.compile(r"\b(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})\b")
_RE_DATE_JMA = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2}|\d{4})\b")


def _date_valide(annee: int, mois: int, jour: int, heure: int = 0, minute: int = 0):
    if not (ANNEES_RECU[0] <= annee <= ANNEES_RECU[1]):
        return None
    try:
        return datetime(annee, mois, jour, heure, minute)
    except ValueError:
        return None


def dates_du_recu(lecture) -> list:
    """Dates possibles du paiement, la plus probable d'abord : [(datetime, avec_heure)].

    1. Référence Orange « PPaammjj.hhmm » : jour ET heure, la source la plus précise.
    2. Date lue par l'OCR (AAAA-MM-JJ, JJ/MM/AAAA ou JJ/MM/AA ; séparateurs / - .).
       Jour et mois inversables (tous deux ≤ 12) : les deux lectures sont gardées,
       pour qu'un reçu au format anglais MM/JJ ne soit jamais refusé à tort.
    Une date impossible ou hors 2020–2035 est ignorée, jamais une exception.
    """
    lecture = lecture or {}
    dates = []
    m = _RE_REF_PP.search(str(lecture.get("reference") or "").upper())
    if m:
        aa, mm, jj, hh, mi = (int(g) for g in m.groups())
        if hh < 24 and mi < 60:
            d = _date_valide(2000 + aa, mm, jj, hh, mi)
            if d:
                dates.append((d, True))
    brut = str(lecture.get("date") or "")
    m = _RE_DATE_ISO.search(brut)
    lus = []
    if m:
        lus.append(_date_valide(int(m.group(1)), int(m.group(2)), int(m.group(3))))
    else:
        m = _RE_DATE_JMA.search(brut)
        if m:
            jj, mm, aa = int(m.group(1)), int(m.group(2)), int(m.group(3))
            aa = aa + 2000 if aa < 100 else aa
            lus.append(_date_valide(aa, mm, jj))
            if jj != mm and jj <= 12 and mm <= 12:
                lus.append(_date_valide(aa, jj, mm))
    for d in lus:
        if d and (d, False) not in dates:
            dates.append((d, False))
    return dates


def texte_date_recu(d: datetime, avec_heure: bool) -> str:
    return f"{d:%d/%m/%Y} à {d:%H:%M}" if avec_heure else f"{d:%d/%m/%Y}"


def verdict_date_recu(lecture, maintenant: datetime):
    """None si le reçu est daté dans la fenêtre (ou si aucune date n'est lisible) ;
    sinon ("ancien" | "futur", date telle qu'affichée). Une seule lecture plausible dans
    la fenêtre suffit pour accepter. Date sans heure : valable du début à la fin du jour."""
    dates = dates_du_recu(lecture)
    if not dates:
        return None
    marge = timedelta(hours=DELAI_RECU_MAX_H)
    for d, avec_heure in dates:
        debut = d if avec_heure else d.replace(hour=0, minute=0)
        fin = d if avec_heure else d.replace(hour=23, minute=59, second=59)
        if fin >= maintenant - marge and debut <= maintenant + marge:
            return None
    d, avec_heure = dates[0]
    return ("futur" if d > maintenant else "ancien", texte_date_recu(d, avec_heure))
