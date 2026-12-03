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

__all__ = ["enregistrer_reclamation", "ENTETE"]

log = logging.getLogger("BarackCorp")

ENTETE = ["date", "nom", "identifiant", "tontines", "texte", "statut"]
_VERROU = threading.Lock()


def _chemin() -> pathlib.Path:
    defaut = pathlib.Path(__file__).resolve().parents[2] / "logs" / "reclamations.csv"
    return pathlib.Path(os.getenv("RECLAMATIONS_CSV") or defaut)


def _cellule(valeur) -> str:
    """Texte d'une cellule. Une cellule qui commence par = + - @ serait exécutée par
    Excel comme une formule (injection CSV) : une apostrophe la garde en texte."""
    texte = "" if valeur is None else str(valeur)
    return "'" + texte if texte[:1] in ("=", "+", "-", "@") else texte


def _ajouter_au_fichier(ligne: list) -> None:
    chemin = _chemin()
    with _VERROU:
        chemin.parent.mkdir(parents=True, exist_ok=True)
        neuf = not chemin.exists() or chemin.stat().st_size == 0
        # utf-8-sig écrit le BOM une seule fois, au début d'un fichier neuf.
        with open(chemin, "a", encoding="utf-8-sig" if neuf else "utf-8", newline="") as f:
            ecrivain = csv.writer(f, delimiter=";")
            if neuf:
                ecrivain.writerow(ENTETE)
            ecrivain.writerow([_cellule(x) for x in ligne])


def enregistrer_reclamation(membre_id, identifiant: str, nom: str, tontines: str, texte: str) -> int:
    """Enregistre la réclamation en base puis dans le fichier. Un fichier impossible à
    écrire est journalisé : la réclamation reste en base, rien n'est perdu."""
    conn = get_conn()
    try:
        cur = q(conn, """INSERT INTO reclamations (membre_id, identifiant, nom, tontines, texte)
                         VALUES (%s, %s, %s, %s, %s) RETURNING id, cree_le""",
                (membre_id, identifiant, nom, tontines, texte))
        rid, cree_le = cur.fetchone()
        conn.commit()
    finally:
        release_conn(conn)
    try:
        _ajouter_au_fichier([cree_le.strftime("%Y-%m-%d %H:%M"), nom, identifiant, tontines, texte, "Ouverte"])
    except OSError as e:
        log.error(f"❌ Réclamation #{rid} enregistrée en base mais pas dans le fichier : {e}")
    return rid
