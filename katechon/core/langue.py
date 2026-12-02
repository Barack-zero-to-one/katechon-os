"""
Langue de chaque personne et de chaque tontine.

La langue d'une personne (membre, admin ou owner) est gardée dans la table
preferences_langue, indexée par son identifiant de connexion (+237… ou tg:…),
et en mémoire dans etat._langues sous etat._langues_lock. Sans choix enregistré,
langue_de rend None et l'appelant parle français : les membres existants ne
voient aucun changement. La langue d'un groupe est celle de sa tontine
(tontines.langue, 'fr' par défaut).
"""
import logging
import time as time_module
from typing import Optional

from katechon.core.db import fetchone, get_conn, q, release_conn
from katechon.core.etat import _attente_langue, _langues, _langues_lock
from katechon.core.socle import SESSION_TIMEOUT
from katechon.messaging.i18n import LANGUES

__all__ = ["langue_de", "langue_ou_fr", "definir_langue", "langue_tontine", "definir_langue_tontine",
           "attendre_choix_langue", "choix_langue_attendu", "oublier_choix_langue", "lire_choix_langue"]

log = logging.getLogger("BarackCorp")

_ABSENT = object()


def _valider(langue: str) -> str:
    langue = (langue or "").strip().lower()
    if langue not in LANGUES:
        raise ValueError(f"langue inconnue : {langue!r}")
    return langue


def langue_de(identifiant: str, conn=None) -> Optional[str]:
    """La langue choisie par cette personne, ou None si elle n'a jamais choisi.

    `conn` : la connexion que l'appelant tient déjà. Une seconde connexion prise au
    pool pendant qu'on en garde une peut attendre indéfiniment quand le pool est
    plein (chaque worker attend celle des autres) ; la lecture, sans commit, se fait
    donc sur la sienne. Si elle est inutilisable, repli sur le pool."""
    if not identifiant:
        return None
    with _langues_lock:
        en_cache = _langues.get(identifiant, _ABSENT)
    if en_cache is not _ABSENT:
        return en_cache
    sql = "SELECT langue FROM preferences_langue WHERE identifiant=%s"
    try:
        row = fetchone(conn, sql, (identifiant,)) if conn is not None else _ABSENT
    except Exception as e:
        log.warning(f"langue_de : connexion de l'appelant inutilisable ({e}), lecture via le pool")
        row = _ABSENT
    if row is _ABSENT:
        conn = get_conn()
        try:
            row = fetchone(conn, sql, (identifiant,))
        finally:
            release_conn(conn)
    valeur = row["langue"] if row else None
    with _langues_lock:
        _langues.setdefault(identifiant, valeur)
        return _langues[identifiant]


def langue_ou_fr(identifiant: str, conn=None) -> str:
    return langue_de(identifiant, conn) or "fr"


def definir_langue(identifiant: str, langue: str) -> str:
    """Enregistre la langue (UPSERT) puis met le cache à jour. Lève ValueError si ce
    n'est ni 'fr' ni 'en'."""
    langue = _valider(langue)
    conn = get_conn()
    try:
        q(conn, """INSERT INTO preferences_langue (identifiant, langue) VALUES (%s, %s)
                   ON CONFLICT (identifiant) DO UPDATE SET langue=EXCLUDED.langue, modifie_le=NOW()""",
          (identifiant, langue))
        conn.commit()
    finally:
        release_conn(conn)
    with _langues_lock:
        _langues[identifiant] = langue
    return langue


def langue_tontine(tontine_id: int) -> str:
    conn = get_conn()
    try:
        row = fetchone(conn, "SELECT langue FROM tontines WHERE id=%s", (tontine_id,))
    finally:
        release_conn(conn)
    valeur = (row or {}).get("langue")
    return valeur if valeur in LANGUES else "fr"


def definir_langue_tontine(tontine_id: int, langue: str) -> str:
    langue = _valider(langue)
    conn = get_conn()
    try:
        q(conn, "UPDATE tontines SET langue=%s WHERE id=%s", (langue, tontine_id))
        conn.commit()
    finally:
        release_conn(conn)
    return langue


# ── Choix « 1 Français / 2 English » en attente (commande LANG) ─────────────

def attendre_choix_langue(identifiant: str) -> None:
    with _langues_lock:
        _attente_langue[identifiant] = time_module.time()


def choix_langue_attendu(identifiant: str) -> bool:
    with _langues_lock:
        ts = _attente_langue.get(identifiant)
        if ts is None:
            return False
        if time_module.time() - ts > SESSION_TIMEOUT:
            _attente_langue.pop(identifiant, None)
            return False
        return True


def oublier_choix_langue(identifiant: str) -> None:
    with _langues_lock:
        _attente_langue.pop(identifiant, None)


def lire_choix_langue(texte: str) -> Optional[str]:
    """'1' → fr, '2' → en ; aussi les noms des langues. Sinon None."""
    t = (texte or "").strip().lower()
    return {"1": "fr", "2": "en", "fr": "fr", "en": "en", "français": "fr", "francais": "fr",
            "english": "en", "anglais": "en"}.get(t)
