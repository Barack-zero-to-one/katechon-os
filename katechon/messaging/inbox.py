"""
Journal des reçus entrants : un reçu acquitté 200 par le webhook n'est jamais perdu.

Chaque message image ou document est écrit et synchronisé sur disque
(logs/wa_inbox.jsonl) AVANT que le webhook ne réponde 200. Le traitement écrit
ensuite un marqueur « fin » (cotisation enregistrée ou refus métier), ou un
marqueur « échec » sur une erreur transitoire (base injoignable, pool plein) :
l'entrée reste alors en attente et reprendre_recus_journalises (webhook.py) la
relance. Les images téléchargées sont gardées à côté (logs/wa_inbox_media/),
l'URL Green API pouvant expirer avant la reprise.

Les messages texte ne passent jamais par ce journal : rejouer plus tard un OUI ou
une commande admin serait dangereux ; l'utilisateur retape.

Module pur : fichiers et mémoire seulement, aucune base, aucun envoi.
"""
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

__all__ = ["journaliser", "reserver", "liberer", "terminer", "echec", "sauver_media", "lire_media",
           "a_reprendre", "compacter", "MAX_TENTATIVES", "DELAI_REPRISE_S"]

log = logging.getLogger("BarackCorp")

MAX_TENTATIVES  = 20      # au-delà : abandon signalé (owner + membre), jamais silencieux
DELAI_REPRISE_S = 180     # un échec est relancé au plus tôt après ce délai (20 × 3 min ≈ 1 h)

_lock = threading.Lock()
_reserves: set = set()    # entrées soumises à un worker ou en cours (ce process)
_finis: set = set()       # entrées terminées dans ce process (garde contre une double soumission)


def _chemin() -> Path:
    return Path("logs/wa_inbox.jsonl")


def _dossier_media() -> Path:
    return Path("logs/wa_inbox_media")


def _ecrire(obj: dict) -> None:
    """Ajoute une ligne et la synchronise sur disque. Lève OSError si impossible."""
    ligne = json.dumps(obj, ensure_ascii=False) + "\n"
    with _lock:
        chemin = _chemin()
        chemin.parent.mkdir(parents=True, exist_ok=True)
        with open(chemin, "a", encoding="utf-8") as f:
            f.write(ligne)
            f.flush()
            os.fsync(f.fileno())


def journaliser(payload: dict, wa: str, group_id: str = "", etat: str = "nouveau") -> str:
    """Écrit le reçu avant l'acquittement et renvoie son identifiant (l'idMessage).
    `etat` vaut "differe" quand le plafond global de débit est atteint. Lève OSError
    si l'écriture échoue : le webhook ne doit alors pas répondre 200."""
    eid = str(payload.get("idMessage") or uuid.uuid4().hex)
    _ecrire({"id": eid, "t": time.time(), "etat": etat, "wa": wa, "group_id": group_id,
             "payload": payload})
    return eid


def reserver(eid: str) -> bool:
    """Réserve l'entrée pour un worker ; False si elle est déjà soumise, en cours ou finie."""
    with _lock:
        if eid in _reserves or eid in _finis:
            return False
        _reserves.add(eid)
        return True


def liberer(eid: str) -> None:
    with _lock:
        _reserves.discard(eid)


def terminer(eid: str, issue: str) -> None:
    """Issue définitive : l'entrée ne sera plus jamais relancée."""
    try:
        _ecrire({"id": eid, "fin": str(issue)[:80], "t": time.time()})
    except OSError as e:
        log.error(f"inbox : marqueur fin non écrit pour {eid} : {e}")
    with _lock:
        _reserves.discard(eid)
        _finis.add(eid)
    try:
        (_dossier_media() / f"{_nom_sur(eid)}.bin").unlink(missing_ok=True)
    except OSError:
        pass


def echec(eid: str, erreur) -> None:
    """Erreur transitoire : l'entrée reste en attente, relancée après DELAI_REPRISE_S."""
    try:
        _ecrire({"id": eid, "echec": str(erreur)[:200], "t": time.time()})
    except OSError as e:
        log.error(f"inbox : marqueur échec non écrit pour {eid} : {e}")
    liberer(eid)


def _nom_sur(eid: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in eid)[:120]


def sauver_media(eid: str, donnees: bytes) -> None:
    try:
        d = _dossier_media()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{_nom_sur(eid)}.bin", "wb") as f:
            f.write(donnees)
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        log.error(f"inbox : média non gardé pour {eid} : {e}")


def lire_media(eid: str) -> bytes:
    try:
        return (_dossier_media() / f"{_nom_sur(eid)}.bin").read_bytes()
    except OSError:
        return b""


def _etat_depuis(lignes: list) -> dict:
    """{id: entrée en attente, avec 'tentatives' et 'dernier'} à partir des lignes."""
    attente = {}
    for ligne in lignes:
        try:
            o = json.loads(ligne)
        except ValueError:
            continue                      # ligne tronquée par un arrêt brutal
        eid = o.get("id")
        if not eid:
            continue
        if "payload" in o:
            attente[eid] = dict(o, tentatives=0, dernier=o.get("t", 0))
        elif "fin" in o:
            attente.pop(eid, None)
        elif "echec" in o and eid in attente:
            attente[eid]["tentatives"] += 1
            attente[eid]["dernier"] = o.get("t", 0)
            attente[eid]["etat"] = "echec"
    return attente


def _lire_lignes() -> list:
    chemin = _chemin()
    return chemin.read_text(encoding="utf-8").splitlines() if chemin.exists() else []


def _etat_courant() -> dict:
    with _lock:
        lignes = _lire_lignes()
    return _etat_depuis(lignes)


def a_reprendre(au_demarrage: bool = False) -> list:
    """Entrées à relancer maintenant : un reçu jamais traité (crash), un échec dont
    le délai est passé, ou un reçu différé. Au démarrage, les réservations en
    mémoire de l'ancien process n'existent plus : tout ce qui est en attente repart."""
    maintenant = time.time()
    out = []
    for eid, e in _etat_courant().items():
        with _lock:
            pris = eid in _finis or (eid in _reserves and not au_demarrage)
        if pris:
            continue
        if e["etat"] == "echec" and maintenant - e["dernier"] < DELAI_REPRISE_S and not au_demarrage:
            continue
        if e["etat"] == "nouveau" and maintenant - e["t"] < 60 and not au_demarrage:
            continue                      # encore dans la file des workers, laissé tranquille
        out.append(e)
    if au_demarrage:
        with _lock:
            _reserves.clear()
    return sorted(out, key=lambda e: e["t"])


def compacter() -> None:
    """Réécrit le journal avec les seules entrées en attente (et leurs échecs).
    Lecture et réécriture sous le même verrou : aucun reçu ajouté entre-temps ne se perd."""
    with _lock:
        chemin = _chemin()
        if not chemin.exists():
            return
        attente = _etat_depuis(_lire_lignes())
        tmp = chemin.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for e in attente.values():
                base = {k: e.get(k) for k in ("id", "t", "etat", "wa", "group_id", "payload")}
                f.write(json.dumps(base, ensure_ascii=False) + "\n")
                for _ in range(e["tentatives"]):
                    f.write(json.dumps({"id": e["id"], "echec": "compacté", "t": e["dernier"]},
                                       ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, chemin)
