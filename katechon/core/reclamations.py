"""
Réclamations du service client.

Une réclamation (menu membre, option 8) est enregistrée dans la table
`reclamations` (source de vérité, prête pour un tableau de bord ou une équipe
service client) et ajoutée au fichier logs/reclamations.csv, lisible dans Excel
(UTF-8 avec BOM, séparateur « ; », en-tête une seule fois). Elle n'est envoyée
à personne en message : le dispositif ne dépend pas d'un owner.

Variable : RECLAMATIONS_CSV (chemin du fichier, défaut <dépôt>/logs/reclamations.csv).
Le dossier logs/ est exclu de git : ces données personnelles ne sont jamais publiées.
"""
import csv
import logging
import os
import pathlib
import threading

from katechon.core.db import get_conn, q, release_conn

__all__ = ["enregistrer_reclamation", "ENTETE", "LONGUEUR_MAX"]

log = logging.getLogger("BarackCorp")

ENTETE = ["date", "nom", "identifiant", "tontines", "texte", "statut"]
LONGUEUR_MAX = 2000                         # une réclamation est stockée 3 fois (table, fichier, audit)
_VERROU = threading.Lock()                  # entre les threads d'un même processus
_DEBUT_FORMULE = ("=", "+", "-", "@", "\t", "\r")


def _chemin() -> pathlib.Path:
    defaut = pathlib.Path(__file__).resolve().parents[2] / "logs" / "reclamations.csv"
    return pathlib.Path(os.getenv("RECLAMATIONS_CSV") or defaut)


def nettoyer(texte: str) -> str:
    """Texte enregistrable : sans caractère nul (refusé par PostgreSQL), sans demi-paire
    UTF-16 isolée (non encodable), limité à LONGUEUR_MAX caractères."""
    propre = str(texte or "").replace("\x00", "")
    propre = propre.encode("utf-8", "replace").decode("utf-8")
    return propre[:LONGUEUR_MAX]


def _cellule(valeur) -> str:
    """Texte d'une cellule. Une cellule qui commence (même après des espaces, tabulations
    ou retours à la ligne) par = + - @ ou par une tabulation / un retour chariot pourrait
    être exécutée par un tableur comme une formule : une apostrophe la garde en texte."""
    texte = "" if valeur is None else str(valeur)
    if texte[:1] in _DEBUT_FORMULE or texte.lstrip(" \t\r\n")[:1] in _DEBUT_FORMULE[:4]:
        return "'" + texte
    return texte


class _VerrouFichier:
    """Verrou système sur un fichier voisin : protège aussi contre deux processus du bot."""

    def __init__(self, chemin: pathlib.Path):
        self.chemin = chemin.with_name(chemin.name + ".lock")

    def __enter__(self):
        self.f = open(self.chemin, "a+b")
        if os.name == "nt":
            import msvcrt
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)   # attend jusqu'à ~10 s
        else:
            import fcntl
            fcntl.flock(self.f.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.f.close()


def _ajouter_au_fichier(ligne: list) -> None:
    chemin = _chemin()
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with _VERROU, _VerrouFichier(chemin):
        neuf = not chemin.exists() or chemin.stat().st_size == 0
        # utf-8-sig écrit le BOM une seule fois, au début d'un fichier neuf.
        with open(chemin, "a", encoding="utf-8-sig" if neuf else "utf-8", newline="") as f:
            ecrivain = csv.writer(f, delimiter=";")
            if neuf:
                ecrivain.writerow(ENTETE)
            ecrivain.writerow([_cellule(x) for x in ligne])


def enregistrer_reclamation(membre_id, identifiant: str, nom: str, tontines: str, texte: str) -> int:
    """Enregistre la réclamation en base puis dans le fichier. Une erreur de base remonte
    (l'appelant dit au membre de réessayer) ; un fichier impossible à écrire est
    journalisé : la réclamation reste en base, rien n'est perdu."""
    texte = nettoyer(texte)
    conn = get_conn()
    try:
        cur = q(conn, """INSERT INTO reclamations (membre_id, identifiant, nom, tontines, texte)
                         VALUES (%s, %s, %s, %s, %s) RETURNING id, cree_le""",
                (membre_id, identifiant, nettoyer(nom), nettoyer(tontines), texte))
        rid, cree_le = cur.fetchone()
        conn.commit()
    finally:
        release_conn(conn)
    try:
        _ajouter_au_fichier([cree_le.strftime("%Y-%m-%d %H:%M"), nom, identifiant, tontines, texte, "Ouverte"])
    except Exception as e:        # la base fait foi : le fichier n'est qu'une copie lisible
        log.error(f"❌ Réclamation #{rid} enregistrée en base mais pas dans le fichier : {e}")
    return rid
