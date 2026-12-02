"""
Commande LANG : changer de langue à tout moment.

En privé (membre, admin ou owner) : « LANG » propose 1 Français / 2 English et
attend la réponse quelques minutes ; « LANG FR », « LANG EN » (ou LANGUE /
LANGUAGE) changent directement. Une autre réponse pendant l'attente fait
reposer la question ; « menu » ou « 0 » l'abandonnent.

Dans un groupe : « LANG FR » ou « LANG EN » changent la langue de la tontine
(tontines.langue), seulement pour un admin de cette tontine ou le owner ; tout
autre expéditeur est ignoré en silence, comme pour les autres commandes de groupe.
"""
from typing import Optional

from katechon.core.db import fetchone, get_conn, release_conn
from katechon.core.langue import (attendre_choix_langue, choix_langue_attendu, definir_langue,
                                  definir_langue_tontine, lire_choix_langue, oublier_choix_langue)
from katechon.core.socle import est_owner
from katechon.messaging.i18n import t

__all__ = ["MOTS_LANG", "traiter_langue_prive", "traiter_langue_groupe"]

MOTS_LANG = ("lang", "langue", "language")


def traiter_langue_prive(wa: str, texte: str) -> Optional[str]:
    """La réponse à envoyer, ou None si le message n'est pas une affaire de langue."""
    mots = (texte or "").strip().split()
    # Forme exacte seulement : « LANG » ou « LANG <langue> ». Une phrase qui commence
    # par « Langue… » (un signalement, un nom) n'est jamais prise pour la commande.
    if len(mots) == 1 and mots[0].lower() in MOTS_LANG:
        attendre_choix_langue(wa)
        return t("langue.choix")
    if len(mots) == 2 and mots[0].lower() in MOTS_LANG and lire_choix_langue(mots[1]):
        choix = lire_choix_langue(mots[1])
        oublier_choix_langue(wa)
        definir_langue(wa, choix)
        return t("langue.ok", choix)
    if not choix_langue_attendu(wa):
        return None
    if (texte or "").strip().lower() in ("menu", "0"):
        oublier_choix_langue(wa)
        return None
    choix = lire_choix_langue(texte)
    if not choix:
        return t("langue.choix")
    oublier_choix_langue(wa)
    definir_langue(wa, choix)
    return t("langue.ok", choix)


def traiter_langue_groupe(wa: str, mots: list, tontine: dict) -> Optional[str]:
    """« LANG FR|EN » dans le groupe de `tontine` : le message de confirmation à poster
    dans le groupe, ou None (pas autorisé, ou langue absente ou inconnue)."""
    choix = lire_choix_langue(mots[1]) if len(mots) == 2 else None
    if not choix or not tontine:
        return None
    if not est_owner(wa):
        conn = get_conn()
        try:
            admin = fetchone(conn, "SELECT 1 AS x FROM admins_groupe WHERE tontine_id=%s AND whatsapp=%s",
                             (tontine["id"], wa))
        finally:
            release_conn(conn)
        if not admin:
            return None
    definir_langue_tontine(tontine["id"], choix)
    return t("langue.groupe_ok", choix)
