"""
Jobs planifiés : bouffages suspects expirés et cashout, notification du
prochain bouffage (avec contrôle de l'historique), rappels d'ouverture, du
matin et des non-cotisants, suspension automatique 72 h, détection des
fugitifs après bouffage, sauvegarde pg_dump avec rotation, codes USSD de
reversement et escalade des dettes BADF impayées.

Extrait de barack_corp_v9_18.py sans changement de comportement. Ne dépend
jamais du bot ; katechon/core/scheduler.py les planifie.
"""
import logging
import os
import shutil
import subprocess
import time as time_module

import psycopg2
from datetime import datetime, timedelta
from datetime import time as _heure_du_jour

from katechon.core.audit import log_audit
from katechon.core.db import fetchall, fetchone, get_conn, q, release_conn
from katechon.core.health import healed
from katechon.core.signalement import signaler_erreur
from katechon.core.socle import (
    _est_jour_collecte,
    BACKUP_DIR,
    BACKUP_ROTATION,
    DELAI_ALERTE_FUGUE,
    DELAI_BLOCAGE_FUGUE,
    DELAI_SUSPENSION_HEURES,
    FRAIS_REACTIV,
    IRA_CAP_PCT,
    IRA_CLIFF_PCT,
    IRA_DAILY_PCT,
    IRA_FLOOR,
    NUMERO_BADF_MTN,
    NUMERO_BADF_ORANGE,
    PG_BIN,
    PG_DB,
    PG_HOST,
    PG_PASS,
    PG_PORT,
    PG_USER,
    _est_jour_cotisation,
    est_owner,
    get_tontines_admin,
)
from katechon.finance.paiement import (_get_retardataires, nb_membres_cotisants, groupe_a_l_arret, cotisations_manquantes_du_cycle,
                                      declencher_bouffage_manuel)
from katechon.finance.trust_graph import (_update_score_confiance, calculer_score_risque_fugue,
                                          enregistrer_issue, journaliser_score, probabilite_mesuree, texte_faits,
                                          argent_en_jeu, texte_argent, ligne_pourcentage)
from katechon.messaging.messages import MSG_DISSUASION
from katechon.core.langue import langue_ou_fr
from katechon.messaging.i18n import t as _t
from katechon.messaging.style import barre, carte_groupe, date_longue, montants
from katechon.messaging.whatsapp import (
    _wa_send_groupe,
    wa_admins_tontine,
    wa_groupe,
    wa_owner,
    wa_prive,
    wa_quitter_groupe,
)

__all__ = ["traiter_bouffages_suspects_expires", "_verifier_historique_avant_bouffage",
    "notifier_prochain_bouffage", "rappel_ouverture", "rappel_matin", "rappel_non_cotisants",
    "verifier_suspensions_retard", "detecter_fugitifs", "backup_postgresql", "generer_codes_ussd",
    "texte_codes_ussd_pour_admin", "verifier_dettes_badf_impayees"]

log = logging.getLogger("BarackCorp")   # même logger que le bot : sortie inchangée


@healed(financier=True)
def traiter_bouffages_suspects_expires():
    """
    Lancé tous les jours à 11h.
    Pour chaque bouffage suspect bloqué depuis plus de 48h sans déblocage admin :
      1. Calcule les dettes du membre (IRA + cotisations manquantes)
      2. Utilise caution + cotisations récentes pour couvrir les dettes
      3. Redistribue le reste au groupe
      4. Notifie admin + membre
    """
    conn = get_conn()
    try:
        passages = fetchall(conn, """
            SELECT lp.*, m.nom_complet, m.whatsapp, m.id AS mbr_id,
                   t.nom AS tontine_nom, t.montant_place, t.cycle_actuel,
                   t.whatsapp_groupe
            FROM liste_passage lp
            JOIN membres m  ON m.id  = lp.membre_id
            JOIN tontines t ON t.id  = lp.tontine_id
            WHERE lp.bloque_suspect = 1
              AND lp.statut = 'En_attente'
              AND t.statut = 'Active'          -- tontine en pause : l'admin ne peut pas débloquer
              AND lp.cycle = t.cycle_actuel
              AND lp.date_blocage < NOW() - INTERVAL '48 hours'
        """)

        for p in passages:
            membre_id  = p["mbr_id"]
            tontine_id = p["tontine_id"]
            # Relu sous verrou : un DEBLOQUER ou BOUFFAGE_COMPLET validé depuis la lecture
            # l'emporte ; le tour n'est alors ni intercepté ni la caution saisie.
            if not fetchone(conn, """SELECT lp.id FROM liste_passage lp
                                     JOIN tontines t ON t.id = lp.tontine_id
                                     WHERE lp.id=%s AND lp.bloque_suspect=1 AND lp.statut='En_attente'
                                       AND lp.cycle = t.cycle_actuel AND t.statut = 'Active'
                                       AND lp.date_blocage < NOW() - INTERVAL '48 hours'
                                     FOR UPDATE OF lp""", (p["id"],)):
                conn.rollback()
                continue

            # Dettes IRA
            dettes_ira = fetchone(conn, """
                SELECT COALESCE(SUM(montant),0) total FROM dettes_ira
                WHERE membre_id=%s AND tontine_id=%s AND statut='Due'
            """, (membre_id, tontine_id))["total"]

            # Toutes les cotisations impayées du cycle en cours, quel que soit l'historique passé.
            _places_debt = fetchone(conn,
                "SELECT nombre_places FROM adhesions WHERE membre_id=%s AND tontine_id=%s",
                (membre_id, tontine_id))
            nb_places_debt = (_places_debt["nombre_places"] if _places_debt else 1) or 1
            cotis_manquantes, dette_cotis = cotisations_manquantes_du_cycle(conn, tontine_id, membre_id,
                                                                            nb_places_debt)

            # Caution bloquée
            caution = fetchone(conn, """
                SELECT id, montant FROM cautions_garantie
                WHERE membre_id=%s AND tontine_id=%s AND statut='Bloquee'
            """, (membre_id, tontine_id))

            montant_caution  = caution["montant"] if caution else 0
            total_dettes     = dettes_ira + dette_cotis

            # Calcul
            if montant_caution >= total_dettes:
                solde_membre  = montant_caution - total_dettes
                couverture = ("caution.couvre_tout", {"caution": montant_caution, "solde": solde_membre})
                couverture_txt = _t(couverture[0], "fr", **couverture[1])
            else:
                solde_membre     = 0
                dette_residuelle = total_dettes - montant_caution
                couverture = ("caution.couvre_partiel", {"caution": montant_caution, "reste": dette_residuelle})
                couverture_txt = _t(couverture[0], "fr", **couverture[1])

            # Saisir la caution
            if caution:
                q(conn, "UPDATE cautions_garantie SET statut='Saisie', date_liberation=NOW() WHERE id=%s",
                  (caution["id"],))

            # Solder les ANCIENNES dettes IRA (couvertes par la caution) — AVANT
            # de créer la nouvelle ligne résiduelle ci-dessous, sinon le blanket
            # UPDATE la marquerait 'Prelevee' alors qu'elle n'a jamais été payée.
            q(conn, """UPDATE dettes_ira SET statut='Prelevee', prelevee_le=NOW()
                       WHERE membre_id=%s AND tontine_id=%s AND statut='Due'""",
              (membre_id, tontine_id))

            # Nouvelle dette résiduelle (caution insuffisante) — créée APRÈS le
            # solde ci-dessus, reste donc 'Due' (réellement non réglée).
            if montant_caution < total_dettes:
                q(conn, """INSERT INTO dettes_ira
                           (membre_id, tontine_id, montant, motif)
                           VALUES (%s,%s,%s,%s)""",
                  (membre_id, tontine_id, dette_residuelle,
                   "Dette résiduelle, bouffage suspect non débloqué"))

            # Virer le reliquat au membre si positif
            a_virer = None
            if solde_membre > 0:
                # montant_ira = 0 : les dettes IRA sont déjà soldées par la
                # caution ci-dessus, ce reliquat n'en déduit aucune.
                q(conn, """INSERT INTO bouffages_manuels
                           (membre_id, tontine_id, passage_id, montant_brut,
                            caution, montant_net, statut, montant_ira)
                           VALUES (%s,%s,%s,%s,0,%s,'En_attente',0)""",
                  (membre_id, tontine_id, p["id"], solde_membre, solde_membre))
                # Pas de commit ici : il libérerait le verrou du tour avant l'interception.
                # L'ordre de virement part après le commit (rien d'annoncé s'il échoue).
                a_virer = (tontine_id,
                    f"💳 *À VIRER AU MEMBRE, {p['tontine_nom']}*\n\n"
                    f"Membre : *{p['nom_complet']}*\n"
                    f"Montant net après déduction dettes : *{solde_membre:,} FCFA*\n\n"
                    f"Virez ce montant sur son numéro Mobile Money.\n"
                    f"_Katechon OS, BADF Ltd_"
                )

            # Marquer le passage comme intercepté
            q(conn, """UPDATE liste_passage
                       SET statut='Intercepte', bloque_suspect=0
                       WHERE id=%s AND bloque_suspect=1 AND statut='En_attente'""", (p["id"],))
            enregistrer_issue(conn, membre_id, tontine_id, "interception", "suspects_expires",
                              p["id"], p.get("cycle"))

            # Suspendre le membre, en traçant la tontine qui suspend (réactivation isolée)
            # (un membre banni le reste : jamais rétrogradé en suspendu levable)
            if q(conn, """UPDATE membres SET statut_global='Suspendu_global'
                          WHERE id=%s AND statut_global <> 'Banni'""", (membre_id,)).rowcount:
                q(conn, """INSERT INTO sanctions (membre_id, tontine_id, type_sanction, notes)
                           VALUES (%s,%s,'Interception_bouffage','Bouffage suspect non débloqué sous 48h')""",
                  (membre_id, tontine_id))

            conn.commit()
            if a_virer:
                wa_admins_tontine(*a_virer)

            # Notifier l'admin
            wa_admins_tontine(tontine_id,
                f"⚖️ *BOUFFAGE SUSPECT TRAITÉ, {p['tontine_nom']}*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Membre    : *{p['nom_complet']}*\n"
                f"Dettes    : IRA {dettes_ira:,} + Cotis {dette_cotis:,} = "
                f"*{total_dettes:,} FCFA*\n\n"
                f"{couverture_txt}\n\n"
                f"Son compte est suspendu.\n"
                f"Pour le réactiver : option 5 du menu admin.\n\n"
                f"_Katechon OS, BADF Ltd_"
            )

            # Notifier le membre
            lang = langue_ou_fr(p["whatsapp"], conn)
            wa_prive(p["whatsapp"], _t("caution.decision_suspect", lang, nom=p["tontine_nom"],
                                       couverture=_t(couverture[0], lang, **couverture[1])))

            log_audit("BOUFFAGE_SUSPECT_TRAITE",
                      f"{p['nom_complet']} | {p['tontine_nom']} | "
                      f"Dettes:{total_dettes:,} | Redistribué:{solde_membre:,}",
                      p["whatsapp"])

    except Exception as e:
        log.error(f"traiter_bouffages_suspects_expires : {e}")
        signaler_erreur(e, "traiter_bouffages_suspects_expires", financier=True)
    finally:
        release_conn(conn)


def _verifier_historique_avant_bouffage(conn, membre_id: int,
                                         tontine_id: int,
                                         ordre_passage: int) -> str:
    """
    Vérifie si un membre a un comportement suspect avant son bouffage.
    Retourne une chaîne décrivant le problème, ou "" si tout est normal.

    Le membre n'est jugé que sur la période où il pouvait payer : depuis la plus
    récente de J-30, son adhésion et le début du cycle courant.

    Schémas détectés :
    1. Taux de cotisation < 50% des périodes dues sur cette période (à partir de 3)
    2. Subite accélération — 0 cotisation les 20 premiers jours,
       cotise les 10 derniers jours seulement (si ces 20 jours étaient observables)
    3. Dettes IRA importantes non soldées
    """
    # SELECT * : date_debut_cycle est lue si la colonne existe (sinon repli plus bas).
    tontine = fetchone(conn, "SELECT * FROM tontines WHERE id=%s", (tontine_id,))
    if not tontine:
        return ""

    # ── Période observable : le membre n'est jugé que sur les jours où il pouvait payer ──
    # La plus récente de : J-30, son adhésion, le début du cycle courant.
    aujourd_hui = datetime.now().date()
    debut = aujourd_hui - timedelta(days=30)
    adh = fetchone(conn, """SELECT nombre_places, date_adhesion FROM adhesions
                            WHERE membre_id=%s AND tontine_id=%s""", (membre_id, tontine_id))
    if adh and adh.get("date_adhesion"):
        debut = max(debut, adh["date_adhesion"].date())
    debut_cycle = tontine.get("date_debut_cycle")
    if debut_cycle is None:
        r = fetchone(conn, "SELECT MIN(date_bouffage) d FROM liste_passage WHERE tontine_id=%s AND cycle=%s",
                     (tontine_id, tontine["cycle_actuel"]))
        debut_cycle = (r or {}).get("d")
    if debut_cycle is None and tontine.get("date_creation"):
        debut_cycle = tontine["date_creation"].date()
    if debut_cycle is not None:
        debut = max(debut, debut_cycle)

    def _dues(depuis, jusqu_a):
        """Jours de collecte dans [depuis, jusqu_a)."""
        n, j = 0, depuis
        while j < jusqu_a:
            n += 1 if _est_jour_collecte(tontine, j) else 0
            j += timedelta(days=1)
        return n

    def _paye(depuis, jusqu_a=None):
        """Périodes payées (montant / mise x places) dans [depuis, jusqu_a)."""
        sql = """SELECT COALESCE(SUM(montant_brut),0) s FROM transactions
                 WHERE membre_id=%s AND tontine_id=%s AND type_transaction='Cotisation' AND statut='Confirmee'
                   AND date_heure::date >= %s"""
        params = [membre_id, tontine_id, depuis]
        if jusqu_a is not None:
            sql += " AND date_heure::date < %s"
            params.append(jusqu_a)
        s = fetchone(conn, sql, tuple(params))["s"]
        mise = (tontine["montant_place"] or 0) * (((adh or {}).get("nombre_places")) or 1)
        return int(s) / mise if mise else 0.0

    periodes_dues = _dues(debut, aujourd_hui)
    periodes_payees = _paye(debut)
    # Fenêtres du schéma 2 : les 20 premiers jours (J-30 à J-10) et les 10 derniers.
    j10 = aujourd_hui - timedelta(days=10)
    dues_j20_j10 = _dues(debut, j10) if debut < j10 else 0
    cotis_j20_j10 = _paye(debut, j10) if debut < j10 else 0.0
    cotis_10j = _paye(max(debut, j10))

    # Dettes IRA en cours
    dettes_ira = fetchone(conn, """
        SELECT COALESCE(SUM(montant),0) total FROM dettes_ira
        WHERE membre_id=%s AND tontine_id=%s AND statut='Due'
    """, (membre_id, tontine_id))["total"]

    # Nombre total de cotisations depuis le début
    cotis_total = fetchone(conn, """
        SELECT COUNT(*) n FROM transactions
        WHERE membre_id=%s AND tontine_id=%s
          AND type_transaction='Cotisation' AND statut='Confirmee'
    """, (membre_id, tontine_id))["n"]

    alertes = []

    # ── Schéma 1 : Taux global trop faible ───────────────────────────────
    # Jugé à partir de 3 périodes dues : en dessous, l'historique est trop court
    # (cycle qui démarre, nouveau membre, mensuelle).
    if periodes_dues >= 3:
        taux = periodes_payees / periodes_dues * 100
        if taux < 50:
            alertes.append(
                f"Taux de cotisation faible : {periodes_payees:.0f}/{periodes_dues} "
                f"périodes payées ({taux:.0f}%) depuis le {debut:%d/%m}"
            )

    # ── Schéma 2 : Accélération suspecte ─────────────────────────────────
    # Cotise peu avant, beaucoup juste avant le bouffage. N'a de sens que si les
    # 20 premiers jours étaient observables : au moins 10 jours dus sur J-30 à J-10.
    if tontine["type_tontine"] == "Journaliere" and dues_j20_j10 >= 10:
        if cotis_10j >= 8 and cotis_j20_j10 <= 3 and cotis_total <= 15:
            alertes.append(
                f"Accélération suspecte : {cotis_j20_j10:.0f} cotisations "
                f"les 20 premiers jours vs {cotis_10j:.0f} les 10 derniers jours"
            )

    # ── Schéma 3 : Dettes IRA non soldées importantes ─────────────────────
    seuil_ira = tontine["montant_place"] * 5
    if dettes_ira >= seuil_ira:
        alertes.append(
            f"Dettes IRA non soldées : {dettes_ira:,} FCFA "
            f"(équivalent {dettes_ira // tontine['montant_place']} jours)"
        )

    return "\n".join(f"▪ {a}" for a in alertes)


@healed(financier=True)
def notifier_prochain_bouffage():
    """
    Lancé toutes les heures par le scheduler.
    Pour chaque tontine dont heure_bouffage = heure actuelle :
      1. Cherche le passage prévu aujourd'hui
      2. Calcule le montant net (cagnotte - caution - IRA)
      3. DM au bénéficiaire pour lui demander son numéro MM
      4. DM à l'admin avec le montant exact à virer
    """
    today     = datetime.now().date()
    conn      = get_conn()
    try:
        # Heure réglée à la minute, rattrapée dans la fenêtre (PC en veille), une passe par jour
        # et par tontine (marqueur posé en fin de passe). Chaque tour ne se verse de toute façon
        # qu'une fois (statut et verrou du passage).
        tontines  = [t for t in fetchall(conn, """SELECT * FROM tontines WHERE statut='Active'
                                                  AND bouffage_traite_le IS DISTINCT FROM CURRENT_DATE""")
                     if _dans_la_fenetre(t.get("heure_bouffage"), FENETRE_BOUFFAGE_MIN)]

        for t in tontines:
            passage = fetchone(conn, """
                SELECT lp.*, m.nom_complet, m.whatsapp, m.id AS mbr_id
                FROM liste_passage lp
                LEFT JOIN membres m ON m.id = lp.membre_id
                WHERE lp.tontine_id=%s AND lp.cycle=%s
                  AND lp.statut='En_attente' AND lp.bloque_suspect=0 AND lp.date_bouffage=%s
                ORDER BY lp.ordre LIMIT 1
            """, (t["id"], t["cycle_actuel"], today))

            a_payer = [passage] if passage else []
            # Rattrapage : tours débloqués par l'admin pour ce même titulaire, ou en échec
            # technique, dont la date est passée ; payés APRÈS le tour du jour, qui n'est donc
            # jamais remplacé.
            a_payer += fetchall(conn, """
                SELECT lp.*, m.nom_complet, m.whatsapp, m.id AS mbr_id
                FROM liste_passage lp
                LEFT JOIN membres m ON m.id = lp.membre_id
                WHERE lp.tontine_id=%s AND lp.cycle=%s
                  AND lp.statut='En_attente' AND lp.bloque_suspect=0
                  AND ((lp.debloque_le IS NOT NULL AND lp.debloque_pour = lp.membre_id)
                       OR lp.echec_le IS NOT NULL      -- tour en échec technique : repris ici
                       OR lp.retenu_le IS NOT NULL)    -- bénéficiaire inactif : versé une fois réactivé
                  AND lp.date_bouffage < %s
                ORDER BY lp.date_bouffage, lp.ordre
            """, (t["id"], t["cycle_actuel"], today))
            for p in a_payer:
                try:
                    _payer_passage(conn, t, p, rattrapage=p.get("date_bouffage") != today)
                except Exception as e:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    if p.get("_declenche") or _passage_notifie(conn, p.get("id")):
                        # Versé (bouffage enregistré avec 'Notifie') ou bloqué : seules des
                        # notifications ont échoué. Ni relance ni annonce d'échec (double versement) ;
                        # le owner (sans base) vérifie que l'avis est bien parti.
                        log.error(f"⚠️ bouffage passage#{p.get('id')} traité (versé ou bloqué), notifications incomplètes : {e}")
                        try:
                            wa_owner(
                                f"⚠️ *AVIS INCOMPLET, {t['nom']}*\n\n"
                                f"Le bouffage de *{p.get('nom_complet') or p.get('nickname') or '?'}* "
                                f"(passage #{p.get('id')}) est enregistré, mais ses messages n'ont pas "
                                f"tous été envoyés. Vérifiez que le membre et les admins ont reçu l'avis ; "
                                f"ne virez rien en dehors de BOUFFAGE_VIRE."
                            )
                        except Exception:
                            pass
                        continue
                    # Échec avant le versement : rien n'est commité. Le tour est marqué en échec
                    # (echec_le) : la requête de rattrapage le reprend à la prochaine heure de
                    # bouffage. Personne n'est jamais invité à virer à la main, donc une relance
                    # (@healed, ou le rattrapage) ne peut pas doubler un versement manuel.
                    try:
                        q(conn, """UPDATE liste_passage SET echec_le=NOW()
                                   WHERE id=%s AND statut='En_attente'""", (p.get("id"),))
                        conn.commit()
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                    if isinstance(e, (psycopg2.OperationalError, psycopg2.InterfaceError)):
                        # Panne de base : @healed relance le job, qui reprend le tour. Si la panne
                        # dure au-delà des relances, echec_le n'a pas pu être écrit et rien ne
                        # reprendra ce tour : le owner (prévenu sans passer par la base) vérifie.
                        try:
                            wa_owner(
                                f"🛑 *PANNE DE BASE, {t['nom']}*\n\n"
                                f"Le bouffage de *{p.get('nom_complet') or p.get('nickname') or '?'}* "
                                f"(passage #{p.get('id')}) a échoué : base injoignable. Relance "
                                f"automatique en cours. Si la panne dure, vérifiez ce tour une fois la "
                                f"base rétablie : sans bouffage enregistré, marquez-le en échec "
                                f"(echec_le) pour que le rattrapage le reprenne. Ne virez rien à la main."
                            )
                        except Exception:
                            pass
                        raise
                    log.error(f"❌ bouffage passage#{p.get('id')} tontine#{t['id']} : {e}")
                    alerte = (
                        f"⚠️ *BOUFFAGE NON DÉCLENCHÉ, {t['nom']}*\n\n"
                        f"Le bouffage de *{p.get('nom_complet') or p.get('nickname') or '?'}* "
                        f"(passage #{p.get('id')}) n'a pas pu être déclenché : erreur technique.\n"
                        f"Il sera réessayé automatiquement à la prochaine heure de bouffage : "
                        f"ne virez rien à la main. Le owner BADF suit ce tour."
                    )
                    # Envois séparés, le owner d'abord : wa_admins_tontine passe par la base.
                    for envoyer in (lambda: wa_owner(alerte), lambda: wa_admins_tontine(t["id"], alerte)):
                        try:
                            envoyer()
                        except Exception:
                            pass
            # Une seule passe par jour et par tontine : les alertes (tour retenu, bloqué, approuvé,
            # échec technique) ne se répètent pas toutes les 5 minutes. Une panne de base (raise
            # plus haut) sort avant ce marqueur : la passe suivante reprend la tontine.
            try:
                q(conn, "UPDATE tontines SET bouffage_traite_le = CURRENT_DATE WHERE id=%s", (t["id"],))
                conn.commit()
            except Exception as e_marque:
                conn.rollback()
                log.error(f"❌ marqueur de bouffage tontine#{t['id']} : {e_marque}")
    finally:
        release_conn(conn)


def _motif_inactif(conn, tontine_id: int, membre_id: int):
    """Pourquoi ce membre ne peut pas recevoir de bouffage automatique, ou None s'il le peut.
    Pause et En_attente_kyc restent payables (impayés déduits)."""
    r = fetchone(conn, """SELECT m.statut_global, a.statut AS adhesion
                          FROM membres m
                          LEFT JOIN adhesions a ON a.membre_id = m.id AND a.tontine_id = %s
                          WHERE m.id = %s""", (tontine_id, membre_id))
    if not r:
        return "membre introuvable"
    if r["statut_global"] == "Banni":
        return "membre banni"
    if r["statut_global"] == "Suspendu_global":
        return "membre suspendu"
    if r["adhesion"] is None or r["adhesion"] == "Quitte":
        return "membre sorti de la tontine"
    if r["adhesion"] == "Suspendu":
        return "adhésion suspendue"
    return None


def _passage_notifie(conn, passage_id) -> bool:
    """Le tour a-t-il été commité 'Notifie' (bouffage enregistré) ? Faux si on ne peut pas le lire."""
    try:
        etat = fetchone(conn, "SELECT statut FROM liste_passage WHERE id=%s", (passage_id,))
        return bool(etat) and etat["statut"] == "Notifie"
    except Exception:
        return False


def _payer_passage(conn, t: dict, passage: dict, rattrapage: bool = False) -> None:
    """Calcule et déclenche le bouffage d'un tour (DM bénéficiaire, admin, groupe).

    Un tour approuvé par l'admin (DEBLOQUER, BOUFFAGE_COMPLET) pour ce même membre
    ne repasse pas le contrôle suspect ; un bouffage complet verse la cagnotte brute,
    sans caution, IRA ni cotisations manquantes (les dettes IRA restent dues).
    """
    # Relu sous verrou (tenu jusqu'au commit 'Notifie' ou au blocage) : un ANNULER_ACCORD,
    # une cession ou une nouvelle liste survenus depuis la lecture l'emportent.
    actuel = fetchone(conn, """SELECT statut, bloque_suspect, membre_id, debloque_le,
                                      debloque_pour, bouffage_complet, bloque_admin_le
                               FROM liste_passage WHERE id=%s FOR UPDATE""", (passage["id"],))
    cles = ("statut", "bloque_suspect", "membre_id", "debloque_le", "debloque_pour", "bouffage_complet",
            "bloque_admin_le")
    if not actuel or any(actuel[k] != passage.get(k) for k in cles):
        conn.rollback()
        if not rattrapage:
            # Le tour du jour ne serait repris par aucun passage suivant : on prévient.
            alerte = (
                f"⚠️ *BOUFFAGE DU JOUR NON VERSÉ, {t['nom']}*\n\n"
                f"Le passage #{passage['id']} a été modifié pendant son traitement "
                f"(nouvelle liste, cession ou blocage) : il n'a pas été versé.\n"
                f"Vérifiez la liste ; le owner BADF est prévenu."
            )
            for envoyer in (lambda: wa_owner(alerte), lambda: wa_admins_tontine(t["id"], alerte)):
                try:
                    envoyer()
                except Exception:
                    pass
        return

    approuve = bool(passage.get("debloque_le")) and passage.get("debloque_pour") == passage.get("membre_id")
    complet  = approuve and bool(passage.get("bouffage_complet"))

    if approuve and not fetchone(conn, """
            SELECT 1 AS ok FROM membres m
            JOIN adhesions a ON a.membre_id = m.id AND a.tontine_id = %s AND a.statut = 'Actif'
            WHERE m.id = %s AND m.statut_global NOT IN ('Suspendu_global','Banni')""",
            (t["id"], passage["membre_id"])):
        # L'accord ne couvre pas une suspension, un bannissement ou une sortie survenus depuis.
        conn.rollback()
        try:
            wa_admins_tontine(t["id"],
                f"⚠️ *BOUFFAGE APPROUVÉ NON VERSÉ, {t['nom']}*\n\n"
                f"*{passage.get('nom_complet') or '?'}* n'est plus actif dans la tontine "
                f"(suspendu, banni ou sorti) : son bouffage approuvé (passage #{passage['id']}) "
                f"n'est pas versé.\n\n"
                f"Réactivez-le (option 5), ou tapez *ANNULER_ACCORD {passage['id']}* pour "
                f"rebloquer ce tour.")
        except Exception as e:
            log.error(f"alerte accord non versé #{passage['id']} : {e}")
        return

    if approuve and fetchone(conn, """
            SELECT 1 AS x FROM liste_passage lp JOIN tontines tt ON tt.id = lp.tontine_id
            WHERE lp.tontine_id=%s AND lp.membre_id=%s AND lp.cycle = tt.cycle_actuel
              AND lp.statut='En_attente' AND lp.bloque_suspect=1""",
            (t["id"], passage["membre_id"])):
        # Un signal suspect plus récent sur un autre tour du membre (bloqué à l'instant,
        # ou encore en attente de décision) suspend l'accord : rien n'est versé tant
        # que ce blocage n'est pas levé.
        conn.rollback()
        try:
            wa_admins_tontine(t["id"],
                f"⏸️ *BOUFFAGE APPROUVÉ SUSPENDU, {t['nom']}*\n\n"
                f"Un autre tour de *{passage.get('nom_complet') or '?'}* vient d'être bloqué "
                f"par le contrôle suspect : son bouffage approuvé (passage #{passage['id']}) "
                f"n'est pas versé tant que ce blocage n'est pas levé (DEBLOQUER), "
                f"ou tapez *ANNULER_ACCORD {passage['id']}*.")
        except Exception as e:
            log.error(f"alerte accord suspendu #{passage['id']} : {e}")
        return

    # Bouffage retenu par l'admin (BLOQUER sur une alerte Trust Graph) : rien n'est versé,
    # l'admin reçoit le rappel de ses deux sorties. Jamais d'interception ni de saisie.
    # DEBLOQUER lève la retenue et pose debloque_le : le rattrapage verse alors le tour.
    if passage.get("bloque_admin_le"):
        conn.rollback()   # libère le verrou du tour avant l'envoi
        try:
            wa_admins_tontine(t["id"],
                f"⛔ *BOUFFAGE RETENU PAR L'ADMIN, {t['nom']}*\n\n"
                f"Le bouffage de *{passage.get('nom_complet') or '?'}* prévu aujourd'hui n'est pas versé "
                f"(retenu le {passage['bloque_admin_le']:%d/%m}).\n\n"
                f"Pour le verser : *DEBLOQUER {passage['id']}* dans le menu admin.\n"
                f"Pour le passer en fin de liste : répondez *DERNIER* à l'alerte de 05:33.\n\n"
                f"_Katechon OS, BADF Ltd_")
        except Exception as e:
            log.error(f"rappel bouffage retenu #{passage['id']} : {e}")
        return

    # Membre non encore enrôlé
    if not passage.get("membre_id"):
        conn.rollback()   # libère le verrou du tour avant l'envoi
        try:
            wa_admins_tontine(t["id"],
                f"⚠️ *BOUFFAGE BLOQUÉ, {t['nom']}*\n\n"
                f"Le bénéficiaire *{passage.get('nickname','?')}* "
                f"n'est pas encore enrôlé.\n\n"
                f"Demandez-lui de taper *menu* en DM au bot.")
        except Exception as e:
            log.error(f"alerte non enrôlé #{passage['id']} : {e}")
        return

    # ── Bénéficiaire inactif : le tour est retenu, l'admin décide ─────
    # Suspendu, banni ou sorti : rien n'est versé automatiquement. Le tour reste
    # En_attente avec retenu_le (jamais bloque_suspect : ni interception ni saisie
    # à 48 h) et le rattrapage le verse dès que le membre est réactivé.
    if not approuve:
        motif = _motif_inactif(conn, t["id"], passage["membre_id"])
        if motif:
            premiere = passage.get("retenu_le") is None
            q(conn, """UPDATE liste_passage SET retenu_le = COALESCE(retenu_le, NOW()), retenu_motif=%s
                       WHERE id=%s""", (motif, passage["id"]))
            conn.commit()
            if premiere:
                cagnotte = fetchone(conn,
                    "SELECT COALESCE(SUM(nombre_places),0) n FROM adhesions WHERE tontine_id=%s AND statut='Actif'",
                    (t["id"],))["n"] * t["montant_place"]
                alerte = (
                    f"⛔ *BOUFFAGE RETENU, {t['nom']}*\n\n"
                    f"Bénéficiaire : *{passage.get('nom_complet') or '?'}* ({motif})\n"
                    f"Cagnotte du tour : *{cagnotte:,} FCFA*, non versée.\n\n"
                    f"Aucun virement ne part tant que ce membre n'est pas actif. "
                    f"Réactivez-le (option 5) : son tour sera versé à la prochaine heure de bouffage, "
                    f"cotisations impayées du cycle déduites.")
                for envoyer in (lambda: wa_admins_tontine(t["id"], alerte), lambda: wa_owner(alerte)):
                    try:
                        envoyer()
                    except Exception as e:
                        log.error(f"alerte bouffage retenu #{passage['id']} : {e}")
                log_audit("BOUFFAGE_RETENU", f"Passage#{passage['id']} | Membre#{passage['membre_id']} | {motif}",
                          passage.get("whatsapp") or "")
            return

    # ── Vérification historique cotisation avant bouffage ────────────
    # Détecte le schéma : mauvais payeur qui cotise juste avant son tour
    alerte_suspect = None if approuve else _verifier_historique_avant_bouffage(
        conn, passage["mbr_id"], t["id"], passage["ordre"]
    )
    if alerte_suspect:
        # Bloquer le bouffage — admin doit valider manuellement
        q(conn, """UPDATE liste_passage
                   SET statut='En_attente', bloque_suspect=1, date_blocage=NOW()
                   WHERE id=%s""", (passage["id"],))
        conn.commit()
        # Blocage commité : au-delà, une erreur d'envoi ne doit pas passer pour un
        # versement raté. Le owner d'abord (sans base), chaque envoi isolé.
        passage["_declenche"] = True
        try:
            wa_owner(
                f"🚨 *BOUFFAGE SUSPECT BLOQUÉ*\n"
                f"Tontine : {t['nom']}\n"
                f"Membre  : {passage['nom_complet']}\n"
                f"Raison  : {alerte_suspect}"
            )
        except Exception as e:
            log.error(f"alerte owner blocage #{passage['id']} : {e}")
        try:
            wa_admins_tontine(t["id"],
                f"🚨 *BOUFFAGE SUSPENDU, {t['nom']}*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Bénéficiaire : *{passage['nom_complet']}*\n\n"
                f"⚠️ *Comportement suspect détecté :*\n"
                f"{alerte_suspect}\n\n"
                f"Le bouffage est *suspendu* en attente de votre validation.\n\n"
                f"Pour débloquer tapez :\n"
                f"*admin* → option *DEBLOQUER {passage['id']}*\n\n"
                f"_Katechon OS, BADF Ltd_"
            )
        except Exception as e:
            log.error(f"alerte admins blocage #{passage['id']} : {e}")
        log_audit("BOUFFAGE_SUSPECT_BLOQUE",
                  f"{passage['nom_complet']} | {t['nom']} | {alerte_suspect}",
                  passage["whatsapp"])
        return

    # ── Trust Graph — alerte admin au moment du bouffage ─────────────────
    score_trust = calculer_score_risque_fugue(conn, passage["mbr_id"], t["id"])
    journaliser_score(score_trust, passage["mbr_id"], t["id"], "bouffage",
                      passage.get("id"), passage.get("cycle"))
    if score_trust["niveau"] == "erreur":
        # Échec du calcul — ne JAMAIS traiter comme "zéro risque" (fail-open).
        # Le bouffage se poursuit (pas de blocage automatique sur une erreur
        # technique), mais l'admin est prévenu pour vérification manuelle.
        wa_admins_tontine(t["id"],
            f"⚠️ *SCORE DE RISQUE INDISPONIBLE, {t['nom']}*\n\n"
            f"Le calcul du score de risque a échoué pour "
            f"*{passage['nom_complet']}* au moment de son bouffage.\n"
            f"Le bouffage se poursuit normalement. Vérifiez sa situation "
            f"manuellement si besoin.\n\n"
            f"_Katechon OS, BADF Ltd_"
        )
        log_audit("TRUST_GRAPH_ERREUR",
                  f"{passage['nom_complet']} | {t['nom']}", passage.get("whatsapp", ""))
    elif score_trust["niveau"] in ("orange", "rouge") and not approuve:   # déjà décidé par l'admin
        emoji_tg = "🔴" if score_trust["niveau"] == "rouge" else "🟠"
        wa_admins_tontine(t["id"],
            f"{emoji_tg} *ALERTE TRUST GRAPH : BOUFFAGE IMMINENT DANS {t['nom']}*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Bénéficiaire : *{passage['nom_complet']}* {emoji_tg}\n\n"
            f"{texte_faits(score_trust.get('faits'), score_trust['signaux'], '  ')}\n"
            f"{ligne_pourcentage(probabilite_mesuree(conn, score_trust['score']))}"
            f"{texte_argent(argent_en_jeu(conn, t['id'], passage['id']))}\n"
            f"Le bouffage se déclenche normalement : il est déjà trop tard pour le retenir "
            f"(les décisions DERNIER / BLOQUER se prennent sur l'alerte de 05:33).\n\n"
            f"_Katechon OS, BADF Ltd_"
        )
        log_audit("BOUFFAGE_TRUST_ALERTE",
                  f"{passage['nom_complet']} | Score:{score_trust['score']} | {t['nom']}",
                  passage.get("whatsapp", ""))

    # Calcul financier — SUM(nombre_places), pas COUNT(*) : un membre peut détenir plusieurs places
    nb_places    = fetchone(conn,
        "SELECT COALESCE(SUM(nombre_places),0) n FROM adhesions WHERE tontine_id=%s AND statut='Actif'",
        (t["id"],))["n"]
    montant_brut = nb_places * t["montant_place"]
    caution_pct  = t["caution_pourcent"] if t["caution_active"] else 0
    caution_mont = int(montant_brut * caution_pct / 100)

    # Dettes IRA
    dettes_ira  = fetchall(conn,
        "SELECT id, montant FROM dettes_ira WHERE membre_id=%s AND tontine_id=%s AND statut='Due'",
        (passage["mbr_id"], t["id"]))
    total_ira   = sum(d["montant"] for d in dettes_ira)

    # Cotisations manquantes — ce qu'il devait payer avant son tour
    # Toutes les cotisations impayées du cycle en cours, quel que soit l'historique passé.
    _places_benef = fetchone(conn,
        "SELECT nombre_places FROM adhesions WHERE membre_id=%s AND tontine_id=%s",
        (passage["mbr_id"], t["id"]))
    nb_places_benef = (_places_benef["nombre_places"] if _places_benef else 1) or 1
    cotis_manquantes, dette_cotis = cotisations_manquantes_du_cycle(conn, t, passage["mbr_id"], nb_places_benef)

    if complet:
        # BOUFFAGE_COMPLET : cagnotte intégrale, rien n'est retenu ; les dettes IRA restent dues.
        caution_mont, dettes_ira, total_ira = 0, [], 0
        cotis_manquantes, dette_cotis = 0, 0

    # Montant net final = cagnotte - caution - IRA - cotisations manquantes
    montant_net = max(0, montant_brut - caution_mont - total_ira - dette_cotis)

    # Les retenues, une ligne chacune : le même bloc à chasse fixe pour l'admin (FR)
    # et le bordereau du bénéficiaire (dans sa langue), mêmes montants.
    def _lignes_retenues(lang_r):
        lignes = [(_t("arg.brut", lang_r), montant_brut)]
        if caution_mont > 0:
            lignes.append((_t("arg.caution_pct", lang_r, pct=caution_pct), -caution_mont))
        if total_ira > 0:
            lignes.append((_t("arg.ira", lang_r), -total_ira))
        if dette_cotis > 0:
            lignes.append((_t("arg.cotis", lang_r), -dette_cotis))
        # Retenues plus grandes que la cagnotte : le net est 0 et le surplus reste dû au
        # groupe ; la ligne le montre, pour que la colonne s'additionne toujours.
        reste = caution_mont + total_ira + dette_cotis - montant_brut
        if reste > 0:
            lignes.append((_t("arg.reste", lang_r), reste))
        return lignes

    deductions_txt = montants(_lignes_retenues("fr"), ("NET À VIRER", montant_net))
    if dette_cotis > 0:
        deductions_txt += f"\n_{cotis_manquantes} cotisation(s) × {t['montant_place']:,} FCFA_"

    # Déclencher le bouffage manuel
    # Pas de commit ici : 'Notifie' est commité avec la ligne bouffages_manuels par
    # declencher_bouffage_manuel, sinon une panne entre les deux perdrait le tour.
    q(conn, "UPDATE liste_passage SET statut='Notifie', retenu_le=NULL, retenu_motif=NULL WHERE id=%s",
      (passage["id"],))

    # La caution dans declencher_bouffage_manuel inclut toutes les déductions
    # Les retenues ne dépassent jamais la cagnotte : le net enregistré n'est jamais négatif.
    # Le reste des impayés non couvert reste dû et est signalé à l'admin.
    total_deductions = min(montant_brut, caution_mont + total_ira + dette_cotis)
    reste_du = caution_mont + total_ira + dette_cotis - total_deductions
    if reste_du > 0:
        try:
            wa_admins_tontine(t["id"],
                f"⚠️ *IMPAYÉS SUPÉRIEURS À LA CAGNOTTE, {t['nom']}*\n\n"
                f"*{passage.get('nom_complet') or '?'}* : les retenues dépassent la cagnotte de "
                f"*{reste_du:,} FCFA*. Rien ne lui est versé ; ce montant reste dû au groupe.")
        except Exception as e:
            log.error(f"alerte impayés > cagnotte #{passage['id']} : {e}")
    bouffage_id = declencher_bouffage_manuel(
        conn         = conn,
        membre_id    = passage["mbr_id"],
        tontine_id   = t["id"],
        passage_id   = passage["id"],
        montant_brut = montant_brut,
        caution      = total_deductions,
        deductions_detail = deductions_txt,
        caution_reelle    = caution_mont,
        dettes_ira        = dettes_ira,
        # Marqué dès le commit du bouffage, avant ses propres messages.
        apres_commit      = lambda: passage.__setitem__("_declenche", True),
    )

    # Enregistrer la caution en base (informatif)
    if caution_mont > 0:
        try:
            q(conn, """INSERT INTO cautions_garantie
                       (membre_id, tontine_id, passage_id, montant, pourcent)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
              (passage["mbr_id"], t["id"], passage["id"],
               caution_mont, caution_pct))
            conn.commit()
        except Exception as e_caution:   # 10 % retenus sans caution enregistrée
            conn.rollback()   # sinon la transaction reste avortée pour le tour suivant
            signaler_erreur(e_caution, "notifier_prochain_bouffage", financier=True,
                            contexte={"membre_id": passage["mbr_id"], "tontine_id": t["id"],
                                      "passage_id": passage["id"], "caution": caution_mont,
                                      "pourcent": caution_pct})

    # ── Bordereau transparent au bénéficiaire AVANT le virement ──────
    # Le membre voit le calcul ligne par ligne. Diminue 80% des contestations.
    lang = langue_ou_fr(passage["whatsapp"], conn)
    bordereau = (_t("bord.tete", lang, membre=passage["nom_complet"], nom=t["nom"],
                    cycle=t.get("cycle_actuel", 1))
                 + montants(_lignes_retenues(lang), (_t("arg.net_recevoir", lang), montant_net)) + "\n")
    if caution_mont > 0:
        bordereau += _t("bord.caution", lang, caution=caution_mont, pct=caution_pct)
    if total_ira > 0:
        bordereau += _t("bord.ira", lang, ira=total_ira, pct=round(IRA_CLIFF_PCT * 100),
                        plancher=IRA_FLOOR, jour=round(IRA_DAILY_PCT * 100), plafond=round(IRA_CAP_PCT * 100))
    if dette_cotis > 0:
        bordereau += _t("bord.cotis", lang, dette=dette_cotis, nb=cotis_manquantes, mise=t["montant_place"])
    bordereau += _t("bord.pied", lang, net=montant_net)
    wa_prive(passage["whatsapp"], bordereau)

    # Annonce dans le groupe (sans montant — discrétion)
    if t.get("whatsapp_groupe") and not rattrapage:   # un rattrapage n'est pas le bouffage du jour
        # Qui bouffe aujourd'hui et demain : des noms, jamais un montant.
        # Un tour retenu ou bloqué n'est jamais annoncé : ce serait révéler la décision.
        # Le tour d'un membre suspendu, banni ou sorti est gelé : il n'est pas annoncé non plus.
        try:
            demain = fetchall(conn, """SELECT COALESCE(m.nom_complet, lp.nickname) AS nom
                                       FROM liste_passage lp LEFT JOIN membres m ON m.id = lp.membre_id
                                       LEFT JOIN adhesions a ON a.membre_id = lp.membre_id
                                                            AND a.tontine_id = lp.tontine_id
                                       WHERE lp.tontine_id=%s AND lp.statut='En_attente'
                                         AND (lp.membre_id IS NULL
                                              OR (m.statut_global NOT IN ('Suspendu_global','Banni')
                                                  AND a.statut IN ('Actif','Pause')))
                                         AND lp.cycle = (SELECT cycle_actuel FROM tontines WHERE id=%s)
                                         AND lp.date_bouffage = %s
                                         AND COALESCE(lp.bloque_suspect, 0) = 0
                                         AND lp.bloque_admin_le IS NULL AND lp.retenu_le IS NULL
                                       ORDER BY lp.ordre""",
                              (t["id"], t["id"], datetime.now().date() + timedelta(days=1)))
        except Exception as e:
            conn.rollback()   # une transaction avortée ferait échouer le passage suivant
            log.warning(f"⚠️ Annonce « demain » non bloquante, tontine {t['id']} : {e}")
            demain = []
        wa_groupe(t["whatsapp_groupe"], carte_groupe(
            "🏆", "Bouffage du jour", t["nom"],
            f"🎉 C'est le tour de *{passage['nom_complet']}* aujourd'hui.\n"
            "Le bénéficiaire est prévenu en privé.",
            ("📅 Demain : " + ", ".join(f"*{d['nom']}*" for d in demain)) if demain else "",
            "Les cotisations continuent normalement.",
            quand=date_longue(datetime.now().date())))

    log.info(f"Bouffage déclenché : {passage['nom_complet']} — {t['nom']}")
    log_audit("BOUFFAGE_DECLENCHE",
              f"{passage['nom_complet']} | {t['nom']} | {montant_net:,} FCFA")



# ── Heures réglées à la minute ───────────────────────────────────────────────
# Les tâches passent toutes les 5 minutes. Une heure réglée (HH:MM) déclenche à la
# première exécution qui suit, dans une fenêtre bornée : un PC qui s'est endormi à
# l'heure pile rattrape au réveil, un bot relancé à 15 h n'annonce pas l'ouverture
# de 5 h. Les rappels ne partent qu'une fois par jour (marqueur réservé par UPDATE
# conditionnel) ; le bouffage n'en a pas besoin : un tour ne se verse qu'une fois.
FENETRE_RAPPEL_MIN   = 60
FENETRE_BOUFFAGE_MIN = 120

_RESERVER_OUVERTURE = """UPDATE tontines SET ouverture_faite_le = CURRENT_DATE
                         WHERE id=%s AND ouverture_faite_le IS DISTINCT FROM CURRENT_DATE"""
_RESERVER_MATIN     = """UPDATE tontines SET rappel_matin_fait_le = CURRENT_DATE
                         WHERE id=%s AND rappel_matin_fait_le IS DISTINCT FROM CURRENT_DATE"""
_RESERVER_RAPPEL    = """UPDATE tontines SET rappel_fait_le = CURRENT_DATE
                         WHERE id=%s AND rappel_fait_le IS DISTINCT FROM CURRENT_DATE"""


def _heure_reglee_du_jour(hhmm, decalage_h: int = 0):
    """L'heure réglée « HH:MM » (+ décalage) aujourd'hui, ou None (illisible, ou passée à demain)."""
    try:
        h, m = map(int, str(hhmm).strip().split(":"))
        base = datetime.combine(datetime.now().date(), _heure_du_jour(h, m)) + timedelta(hours=decalage_h)
    except (ValueError, TypeError):
        return None
    return base if base.date() == datetime.now().date() else None


def _dans_la_fenetre(hhmm, minutes: int, decalage_h: int = 0) -> bool:
    """L'heure réglée est passée, depuis moins de `minutes`."""
    base = _heure_reglee_du_jour(hhmm, decalage_h)
    maintenant = datetime.now()
    return base is not None and base <= maintenant < base + timedelta(minutes=minutes)


def _reserver_du_jour(conn, sql: str, tontine_id: int) -> bool:
    """Réserve l'envoi du jour pour cette tontine : True une seule fois par jour."""
    if q(conn, sql, (tontine_id,)).rowcount == 1:
        conn.commit()
        return True
    conn.rollback()
    return False


def rappel_ouverture():
    """Toutes les 5 minutes — annonce l'ouverture des cotisations, une fois par jour, à l'heure réglée."""
    conn      = get_conn()
    tontines  = fetchall(conn,
        """SELECT * FROM tontines
           WHERE statut='Active' AND ouverture_faite_le IS DISTINCT FROM CURRENT_DATE""")
    quand = date_longue(datetime.now().date())   # en français, quelle que soit la langue du serveur
    for t in tontines:
        if not _dans_la_fenetre(t.get("heure_ouverture"), FENETRE_RAPPEL_MIN):
            continue
        if not _est_jour_cotisation(t):
            continue
        if groupe_a_l_arret(conn, t["id"]):   # tous suspendus ou bannis : rien à ouvrir
            continue
        if not _reserver_du_jour(conn, _RESERVER_OUVERTURE, t["id"]):
            continue
        # Récupérer le numéro de collecte de l'admin
        admin = fetchone(conn,
            """SELECT numero_collecte FROM admins_groupe
               WHERE tontine_id=%s AND numero_collecte IS NOT NULL LIMIT 1""",
            (t["id"],))
        num_collecte = admin["numero_collecte"] if admin else "à demander à votre admin"
        wa_groupe(t["whatsapp_groupe"] or t["nom"], carte_groupe(
            "🔓", "Dépôts ouverts", t["nom"],
            f"💵 Mise : *{t['montant_place']:,} FCFA*\n"
            f"📱 Numéro : *{num_collecte}*\n"
            f"⏰ Limite : *{t['heure_limite']}*",
            "📸 Après le virement, envoyez la capture d'écran ici.",
            quand=quand))
    release_conn(conn)


def rappel_matin():
    """Rappel matin — heure d'ouverture + 3 h, une fois par jour."""
    conn      = get_conn()
    tontines  = fetchall(conn,
        """SELECT * FROM tontines
           WHERE statut='Active' AND rappel_matin_fait_le IS DISTINCT FROM CURRENT_DATE""")
    for t in tontines:
        try:   # ouverture + 3 h, ramenée sur 24 h (une ouverture à 22:00 rappelle à 01:00)
            h_o, m_o = map(int, str(t.get("heure_ouverture") or "05:00").split(":"))
            h_matin = f"{(h_o + 3) % 24:02d}:{m_o:02d}"
        except (ValueError, TypeError):
            h_matin = "08:00"
        if not _dans_la_fenetre(h_matin, FENETRE_RAPPEL_MIN):
            continue
        if not _est_jour_cotisation(t):
            continue
        if groupe_a_l_arret(conn, t["id"]):
            continue
        if not _reserver_du_jour(conn, _RESERVER_MATIN, t["id"]):
            continue
        admin = fetchone(conn,
            "SELECT numero_collecte FROM admins_groupe WHERE tontine_id=%s AND numero_collecte IS NOT NULL LIMIT 1",
            (t["id"],))
        num_collecte = admin["numero_collecte"] if admin else "à demander à votre admin"
        wa_groupe(t["whatsapp_groupe"] or t["nom"], carte_groupe(
            "☀️", "Rappel cotisation", t["nom"],
            f"💵 Mise : *{t['montant_place']:,} FCFA*\n"
            f"📱 Numéro : *{num_collecte}*\n"
            f"⏰ Limite : *{t['heure_limite']}*",
            "📸 Après le virement, envoyez la capture d'écran ici.",
            f"⚠️ Après la limite : IRA *{int(t['montant_place']*IRA_CLIFF_PCT):,} FCFA* "
            f"({int(IRA_CLIFF_PCT*100)}% de la mise), puis +{int(IRA_DAILY_PCT*100)}%/jour",
            quand=date_longue(datetime.now().date())))
    release_conn(conn)


@healed()
def rappel_non_cotisants():
    """
    Toutes les 5 minutes : à l'heure de rappel réglée, une fois par jour,
    publie la liste des non-cotisants dans le groupe.
    """
    conn      = get_conn()
    tontines  = fetchall(conn,
        """SELECT * FROM tontines
           WHERE statut='Active' AND rappel_fait_le IS DISTINCT FROM CURRENT_DATE""")
    now_str = datetime.now().strftime("%d/%m/%Y")

    for t in tontines:
        if not _dans_la_fenetre(t.get("heure_rappel"), FENETRE_RAPPEL_MIN):
            continue
        if not _est_jour_cotisation(t):
            continue
        if groupe_a_l_arret(conn, t["id"]):
            continue
        nb_actifs = nb_membres_cotisants(conn, t["id"])   # suspendus et bannis ne sont plus comptés
        if not nb_actifs:
            continue   # aucun cotisant (places encore à inscrire) : pas de « 0/0, félicitations »
        if not _reserver_du_jour(conn, _RESERVER_RAPPEL, t["id"]):
            continue
        retards   = _get_retardataires(conn, t["id"])
        nb_ok     = nb_actifs - len(retards)

        admin = fetchone(conn,
            "SELECT numero_collecte FROM admins_groupe WHERE tontine_id=%s AND numero_collecte IS NOT NULL LIMIT 1",
            (t["id"],))
        num_collecte = admin["numero_collecte"] if admin else "à demander à votre admin"

        if not retards:
            wa_groupe(t["whatsapp_groupe"] or t["nom"], carte_groupe(
                "✅", "Tout le monde a cotisé", t["nom"],
                f"🏆 *{nb_actifs}/{nb_actifs}* ont cotisé\n{barre(nb_actifs, nb_actifs)}",
                "Groupe exemplaire, félicitations !",
                quand=now_str))
        else:
            # Pression sociale graduée selon l'heure
            heure_actuelle = datetime.now().hour
            if heure_actuelle < 12:
                ton = "Rappel du matin"
                emoji_pression = "☀️"
                phrase = "La journée commence, régularisez avant midi."
            elif heure_actuelle < 17:
                ton = "Rappel urgent"
                emoji_pression = "⚠️"
                phrase = "Il vous reste quelques heures. Ne laissez pas tomber le groupe."
            else:
                ton = "Dernier rappel"
                emoji_pression = "🚨"
                phrase = "L'heure limite approche. Chaque minute de retard = pénalité IRA."

            # Le score de confiance est réservé au owner : ni le chiffre, ni une couleur,
            # ni l'ordre de la liste qui le trahiraient ne sont montrés au groupe.
            noms = "\n".join(f"  ▫️ {r['nom_complet']}" for r in retards)

            msg_rappel = carte_groupe(
                emoji_pression, ton, t["nom"],
                f"✅ *{nb_ok}/{nb_actifs}* ont cotisé\n{barre(nb_ok, nb_actifs)}",
                f"⏳ *En attente :*\n{noms}",
                f"📱 *{t['montant_place']:,} FCFA* → *{num_collecte}*\n"
                f"📸 Puis envoyez la capture d'écran ici.",
                f"_{phrase}_\n"
                f"⏰ Limite : *{t['heure_limite']}* · retard : IRA {int(IRA_CLIFF_PCT*100)}% de la mise, "
                f"puis +{int(IRA_DAILY_PCT*100)}%/jour",
                quand=now_str)
            wa_groupe(t["whatsapp_groupe"] or t["nom"], msg_rappel)

    release_conn(conn)


@healed(financier=True)
def verifier_suspensions_retard():
    """
    Suspend automatiquement les membres en retard depuis 72h.
    CORRECTION v9.2 : respecte jours_avance (paiements anticipés).
    Si un membre a payé 3 périodes d'avance, il ne sera pas suspendu
    avant d'avoir épuisé ses jours d'avance.
    """
    conn = None
    try:
        conn     = get_conn()
        tontines = fetchall(conn, "SELECT * FROM tontines WHERE statut='Active'")
        _mult_suspension = {"Journaliere": 1, "Hebdomadaire": 7, "Mensuelle": 30}
        for t in tontines:
            mult  = _mult_suspension.get(t.get("type_tontine", "Journaliere"), 1)
            seuil = datetime.now() - timedelta(hours=DELAI_SUSPENSION_HEURES * mult)
            en_retard = fetchall(conn, """
                SELECT m.id, m.nom_complet, m.whatsapp, a.jours_avance,
                       a.nb_avertissements_retard
                FROM adhesions a JOIN membres m ON m.id=a.membre_id
                WHERE a.tontine_id=%s AND a.statut='Actif'
                  AND m.suspendu_retard=0 AND m.statut_global NOT IN ('Suspendu_global','Banni')
                  AND m.id NOT IN (
                      SELECT DISTINCT t2.membre_id FROM transactions t2
                      WHERE t2.tontine_id=%s
                        AND t2.type_transaction='Cotisation'
                        AND t2.statut='Confirmee'
                        AND t2.date_heure + (
                            INTERVAL '1 day' *
                            COALESCE((
                                SELECT a2.jours_avance FROM adhesions a2
                                WHERE a2.membre_id=t2.membre_id AND a2.tontine_id=%s
                            ), 0)
                        ) > %s
                  )
            """, (t["id"], t["id"], t["id"], seuil))

            for m in en_retard:
                try:
                    # Sursis : la récidive ne compte qu'après un délai complet depuis
                    # l'avertissement (même retard prolongé ou nouveau retard).
                    if m["nb_avertissements_retard"] > 0 and fetchone(conn, """
                            SELECT 1 AS x FROM sanctions
                            WHERE membre_id=%s AND tontine_id=%s AND type_sanction='Retard_paiement'
                              AND date_sanction > %s""", (m["id"], t["id"], seuil)):
                        continue
                    if m["nb_avertissements_retard"] == 0:
                        # PREMIÈRE FOIS — sursis silencieux, aucun message
                        q(conn, "UPDATE adhesions SET nb_avertissements_retard=1 WHERE membre_id=%s AND tontine_id=%s",
                          (m["id"], t["id"]))
                        q(conn, """INSERT INTO sanctions (membre_id, tontine_id, type_sanction, notes)
                                   VALUES (%s,%s,'Retard_paiement','Premier retard, sursis silencieux')""",
                          (m["id"], t["id"]))
                        conn.commit()
                        log_audit("AVERTISSEMENT_RETARD_SURSIS",
                                  f"{m['nom_complet']} — {t['nom']}", m["whatsapp"])
                    else:
                        # RÉCIDIVE — suspension complète + 1 000 FCFA
                        if not q(conn, """UPDATE membres
                                   SET suspendu_retard=1, date_suspension_retard=NOW(),
                                       statut_global='Suspendu_global'
                                   WHERE id=%s AND statut_global NOT IN ('Suspendu_global','Banni')""",
                                   (m["id"],)).rowcount:
                            conn.rollback()      # banni ou suspendu entre-temps : rien à faire
                            continue
                        _update_score_confiance(conn, m["id"], delta=-25, raison="Suspension retard, récidive")
                        q(conn, "UPDATE adhesions SET statut='Suspendu' WHERE membre_id=%s AND tontine_id=%s",
                          (m["id"], t["id"]))
                        q(conn, """INSERT INTO sanctions (membre_id, tontine_id, type_sanction, notes)
                                   VALUES (%s,%s,'Suspension_72h','Suspension auto, récidive retard')""",
                          (m["id"], t["id"]))
                        conn.commit()
                        wa_prive(m["whatsapp"], _t("compte.suspendu_retard", langue_ou_fr(m["whatsapp"], conn),
                                                   nom=t["nom"], frais=FRAIS_REACTIV))
                        if t.get("whatsapp_groupe"):
                            wa_groupe(t["whatsapp_groupe"], carte_groupe(
                                "🔴", "Suspension", t["nom"],
                                f"Le compte de *{m['nom_complet']}* est suspendu "
                                f"pour non-paiement (récidive).",
                                "Son accès est bloqué jusqu'à régularisation.\n"
                                "Le groupe ne sera pas pénalisé."))
                        log_audit("SUSPENSION_AUTO_72H",
                                  f"{m['nom_complet']} — {t['nom']}", m["whatsapp"])
                except Exception as _me:
                    log.error(f"❌ verifier_suspensions_retard membre#{m['id']} tontine#{t['id']} : {_me}")
                    try:
                        conn.rollback()
                    except Exception:
                        pass
    except Exception as e:
        log.error(f"❌ verifier_suspensions_retard : {e}")
    finally:
        if conn:
            release_conn(conn)


def relancer_listes_de_bouffage():
    """La liste de bouffage demandée à l'admin n'est pas venue après 2 h : un deuxième
    message, une seule fois (UPDATE conditionnel : jamais deux relances, même si deux
    processus tournent), et le owner est prévenu."""
    from katechon.handlers.groupe import demande_liste_passage
    conn = None
    try:
        conn = get_conn()
        attente = fetchall(conn, """SELECT id, nom, whatsapp_groupe FROM tontines
                                    WHERE statut='Active' AND liste_demandee_le IS NOT NULL
                                      AND liste_relancee_le IS NULL
                                      AND liste_demandee_le < NOW() - INTERVAL '2 hours'""")
        for t in attente:
            if not q(conn, """UPDATE tontines SET liste_relancee_le=NOW()
                              WHERE id=%s AND liste_relancee_le IS NULL""", (t["id"],)).rowcount:
                conn.rollback()
                continue
            conn.commit()
            texte = ("⏰ *RAPPEL* : je n'ai pas encore reçu l'ordre de bouffage.\n\n"
                     + demande_liste_passage(t["nom"], str(t["whatsapp_groupe"] or "").startswith("tg:")))
            for a in fetchall(conn, "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s", (t["id"],)):
                wa_prive(a["whatsapp"], texte)
            wa_owner(f"ℹ️ Liste de bouffage toujours absente, *{t['nom']}* : relance envoyée à l'admin.")
            log_audit("LISTE_BOUFFAGE_RELANCE", f"Tontine {t['id']} {t['nom']}")
    except Exception as e:
        log.error(f"❌ relancer_listes_de_bouffage : {e}")
    finally:
        if conn:
            release_conn(conn)


def relancer_inscriptions():
    """Une fois par jour : un groupe Telegram dont la liste de bouffage du cycle a encore
    des prénoms que personne n'a réclamés en s'inscrivant reçoit à nouveau le lien
    d'inscription, avec ces prénoms. Jamais deux fois le même jour (UPDATE conditionnel),
    plus rien quand tout le monde est relié ; sans lien (getMe indisponible), rien n'est
    réservé et le lendemain réessaie. Les groupes WhatsApp n'ont pas de lien."""
    from katechon.messaging import telegram as _tgm
    conn = None
    try:
        conn = get_conn()
        tontines = fetchall(conn, """
            SELECT t.id, t.nom, t.whatsapp_groupe FROM tontines t
            WHERE t.statut='Active' AND LEFT(COALESCE(t.whatsapp_groupe, ''), 3) = 'tg:'
              AND t.inscription_relancee_le IS DISTINCT FROM CURRENT_DATE
              AND EXISTS (SELECT 1 FROM liste_passage lp
                          WHERE lp.tontine_id = t.id AND lp.cycle = t.cycle_actuel AND lp.membre_id IS NULL
                          AND lp.statut = 'En_attente'
                          AND (lp.date_bouffage IS NULL OR lp.date_bouffage >= CURRENT_DATE)
                          AND POSITION(' ' IN TRIM(COALESCE(lp.nickname, ''))) = 0)""")
        for t in tontines:
          try:
            noms = [r["nom"] for r in fetchall(conn, """
                SELECT COALESCE(lp.nickname, '?') AS nom FROM liste_passage lp
                JOIN tontines tt ON tt.id = lp.tontine_id
                WHERE lp.tontine_id=%s AND lp.cycle = tt.cycle_actuel AND lp.membre_id IS NULL
                  AND lp.statut = 'En_attente'
                  AND (lp.date_bouffage IS NULL OR lp.date_bouffage >= CURRENT_DATE)
                  AND POSITION(' ' IN TRIM(COALESCE(lp.nickname, ''))) = 0
                ORDER BY lp.ordre""", (t["id"],))]
            lien = _tgm.lien_inscription(t["id"])
            if not lien:
                log.warning(f"⚠️ Relance d'inscription sans lien (getMe) : {t['nom']}")
                continue
            if not q(conn, """UPDATE tontines SET inscription_relancee_le = CURRENT_DATE
                              WHERE id=%s AND inscription_relancee_le IS DISTINCT FROM CURRENT_DATE""",
                     (t["id"],)).rowcount:
                conn.rollback()
                continue
            conn.commit()
            wa_groupe(t["whatsapp_groupe"], carte_groupe(
                "🔗", "Inscription", t["nom"],
                "Pas encore inscrits :\n" + "\n".join(f"  ▫️ {n}" for n in noms),
                f"Cliquez sur ce lien puis suivez les étapes en privé (votre prénom suffit) :\n{lien}"))
            log_audit("INSCRIPTION_RELANCE", f"Tontine {t['id']} {t['nom']} | {len(noms)} non inscrit(s)")
          except Exception as e:
            conn.rollback()
            log.error(f"❌ relancer_inscriptions, tontine {t['id']} : {e}")
    except Exception as e:
        log.error(f"❌ relancer_inscriptions : {e}")
    finally:
        if conn:
            release_conn(conn)


@healed(financier=True)
def detecter_fugitifs():
    """
    Détection quotidienne des membres qui ont bouffé et n'ont plus cotisé.
    Progression : Avertissement_1 → Avertissement_2 → Blocage + saisie caution.
    """
    conn = None
    try:
        conn     = get_conn()
        tontines = fetchall(conn, "SELECT * FROM tontines WHERE statut='Active'")
        _periode_jours = {"Journaliere": 1, "Hebdomadaire": 7, "Mensuelle": 30}
        for t in tontines:
            periode = _periode_jours.get(t.get("type_tontine", "Journaliere"), 1)
            delai_alerte  = DELAI_ALERTE_FUGUE  * periode
            delai_blocage = DELAI_BLOCAGE_FUGUE * periode
            membres = fetchall(conn, """
                SELECT m.id, m.nom_complet, m.whatsapp, m.score_confiance
                FROM adhesions a JOIN membres m ON m.id=a.membre_id
                WHERE a.tontine_id=%s AND a.statut IN ('Actif','Suspendu')
                  AND m.statut_global IN ('Actif','Suspendu_global')
            """, (t["id"],))
            for m in membres:
                # `membres.dernier_bouffage` est global au membre (dernier bouffage
                # TOUTES tontines confondues) — un membre actif dans 2+ tontines
                # verrait la date d'une AUTRE tontine utilisée ici, faussant les
                # deux détections (faux négatif dans l'une, faux positif dans
                # l'autre). Seul liste_passage.date_paiement de CETTE tontine fait foi.
                dernier_bouffage_tontine = fetchone(conn, """
                    SELECT id, cycle, date_paiement FROM liste_passage
                    WHERE membre_id=%s AND tontine_id=%s AND cycle=%s AND statut='Paye'
                    ORDER BY date_paiement DESC NULLS LAST LIMIT 1
                """, (m["id"], t["id"], t["cycle_actuel"]))
                if not dernier_bouffage_tontine or not dernier_bouffage_tontine["date_paiement"]:
                    continue  # jamais bouffé dans CETTE tontine → pas de fugue post-bouffage possible ici
                dernier_bouffage = dernier_bouffage_tontine["date_paiement"]

                derniere = fetchone(conn, """
                    SELECT date_heure FROM transactions
                    WHERE membre_id=%s AND tontine_id=%s AND type_transaction='Cotisation'
                      AND statut='Confirmee' AND date_heure > %s
                    ORDER BY date_heure DESC LIMIT 1
                """, (m["id"], t["id"], dernier_bouffage))
                if derniere:
                    jours = (datetime.now() - derniere["date_heure"].replace(tzinfo=None)).days
                else:
                    jours = (datetime.now() - dernier_bouffage.replace(tzinfo=None)).days
                if jours < delai_alerte:
                    continue
                # Nombre de périodes manquées (pas de jours bruts) × montant par période
                montant_du = (jours // periode) * t["montant_place"]
                alerte     = fetchone(conn, """
                    SELECT type_alerte FROM alertes_fugue
                    WHERE membre_id=%s AND tontine_id=%s AND traite=0
                    ORDER BY created_at DESC LIMIT 1
                """, (m["id"], t["id"]))

                if jours >= delai_blocage and (not alerte or alerte["type_alerte"] != "Blocage"):
                    if q(conn, "UPDATE membres SET statut_global='Suspendu_global' WHERE id=%s AND statut_global <> 'Banni'",
                         (m["id"],)).rowcount:
                        q(conn, """INSERT INTO sanctions (membre_id, tontine_id, type_sanction, notes)
                                   VALUES (%s,%s,'Fugue_post_bouffage',%s)""",
                          (m["id"], t["id"], f"Blocage après {jours} jours sans cotiser"))
                    _update_score_confiance(conn, m["id"], delta=-30, raison="Blocage fugue post-bouffage")
                    q(conn, "INSERT INTO alertes_fugue (membre_id, tontine_id, type_alerte, jours_retard, montant_du) VALUES (%s,%s,'Blocage',%s,%s)",
                      (m["id"], t["id"], jours, montant_du))
                    q(conn, "UPDATE alertes_fugue SET traite=1 WHERE membre_id=%s AND tontine_id=%s AND type_alerte IN ('Avertissement_1','Avertissement_2')",
                      (m["id"], t["id"]))
                    # Issue réelle du tour : fugue après le bouffage (mesure du Trust Graph)
                    enregistrer_issue(conn, m["id"], t["id"], "fugue", "detecter_fugitifs",
                                      dernier_bouffage_tontine["id"], dernier_bouffage_tontine["cycle"],
                                      {"jours_sans_cotiser": jours, "montant_du": montant_du})
                    conn.commit()
                    wa_prive(m["whatsapp"],
                        _t("compte.bloque", langue_ou_fr(m["whatsapp"], conn), nom=t["nom"], jours=jours, du=montant_du)
                        + MSG_DISSUASION)
                    wa_admins_tontine(t["id"],
                        f"🚨 *FUGITIF BLOQUÉ, {t['nom']}*\n"
                        f"{m['nom_complet']} | {m['whatsapp']}\n"
                        f"Retard: {jours}j | Doit: {montant_du:,} FCFA\n"
                        f"→ Tapez *admin {t['nom']}* puis *10* pour saisir la caution.")

                elif jours >= delai_alerte + periode and (not alerte or alerte["type_alerte"] == "Avertissement_1"):
                    q(conn, "INSERT INTO alertes_fugue (membre_id, tontine_id, type_alerte, jours_retard, montant_du) VALUES (%s,%s,'Avertissement_2',%s,%s) ON CONFLICT DO NOTHING",
                      (m["id"], t["id"], jours, montant_du))
                    _update_score_confiance(conn, m["id"], delta=-15, raison="Avertissement 2, retard cotisation post-bouffage")
                    conn.commit()
                    wa_prive(m["whatsapp"],
                        f"⚠️ *DERNIER AVERTISSEMENT, KATECHON OS*\n"
                        f"Tontine : {t['nom']}\n"
                        f"Retard : {jours}j | Dû : *{montant_du:,} FCFA*\n\n"
                        f"24h pour régulariser, sinon :\n"
                        f"• Compte bloqué\n• Caution saisie\n• Dossier ANIF\n\n"
                        f"Contactez votre admin pour régulariser votre situation.")

                elif not alerte:
                    q(conn, "INSERT INTO alertes_fugue (membre_id, tontine_id, type_alerte, jours_retard, montant_du) VALUES (%s,%s,'Avertissement_1',%s,%s)",
                      (m["id"], t["id"], jours, montant_du))
                    _update_score_confiance(conn, m["id"], delta=-10, raison="Avertissement 1, retard cotisation post-bouffage")
                    conn.commit()
                    wa_prive(m["whatsapp"], _t("compte.avertissement", langue_ou_fr(m["whatsapp"], conn),
                                               nom=t["nom"], jours=jours, du=montant_du))
    except Exception as e:
        log.error(f"❌ detecter_fugitifs : {e}")
    finally:
        if conn:
            release_conn(conn)


@healed()
def backup_postgresql():
    """
    Backup pg_dump automatique à 2h00.
    Niveau 1 : disque local avec rotation des 7 derniers fichiers.
    Niveau 2 (si disque externe configuré) : copie automatique.
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fichier   = os.path.join(BACKUP_DIR, f"barack_corp_{timestamp}.sql")
    pg_dump   = os.path.join(PG_BIN, "pg_dump.exe") if os.name == "nt" else "pg_dump"

    env = os.environ.copy()
    env["PGPASSWORD"] = PG_PASS

    try:
        resultat = subprocess.run(
            [pg_dump, "-h", PG_HOST, "-p", PG_PORT, "-U", PG_USER,
             "-d", PG_DB, "-f", fichier, "--format=plain"],
            env=env, capture_output=True, text=True, timeout=300
        )
        if resultat.returncode == 0:
            taille = os.path.getsize(fichier) // 1024
            log.info(f"✅ Backup OK : {fichier} ({taille} Ko)")
            log_audit("BACKUP_OK", f"{fichier} {taille}Ko")

            # RC — Vérification intégrité : le dump plain SQL se termine par ce marqueur
            try:
                with open(fichier, "rb") as _bf:
                    _bf.seek(-300, 2)
                    _tail = _bf.read().decode("utf-8", errors="ignore")
                if "PostgreSQL database dump complete" in _tail:
                    log_audit("BACKUP_VERIFIE", f"Backup validé : {os.path.basename(fichier)}")
                else:
                    log_audit("BACKUP_CORROMPU", f"Marqueur fin absent : {os.path.basename(fichier)}")
                    wa_owner(f"🔴 *BACKUP POTENTIELLEMENT CORROMPU*\n{os.path.basename(fichier)}\nManque le marqueur de fin, vérifier manuellement.")
            except Exception as _ve:
                log.warning(f"⚠️ Vérification backup échouée : {_ve}")

            # Rotation : garder seulement les 7 derniers
            backups = sorted([
                os.path.join(BACKUP_DIR, f)
                for f in os.listdir(BACKUP_DIR)
                if f.startswith("barack_corp_") and f.endswith(".sql")
            ])
            while len(backups) > BACKUP_ROTATION:
                ancien = backups.pop(0)
                os.remove(ancien)
                log.info(f"Backup supprimé (rotation): {ancien}")

            # Copie sur disque externe si configuré
            disque_ext = os.getenv("BACKUP_DISQUE_EXT", "")
            if disque_ext and os.path.exists(disque_ext):
                dest = os.path.join(disque_ext, f"barack_corp_{timestamp}.sql")
                shutil.copy2(fichier, dest)
                log.info(f"✅ Backup disque externe : {dest}")

        else:
            log.error(f"❌ Backup ÉCHEC : {resultat.stderr}")
            log_audit("BACKUP_ECHEC", resultat.stderr[:200])
            wa_owner(f"🚨 *BACKUP ÉCHOUÉ*\n{resultat.stderr[:100]}")
    except Exception as e:
        log.error(f"❌ Backup exception : {e}")
        wa_owner(f"🚨 *BACKUP EXCEPTION*\n{str(e)[:100]}")


def generer_codes_ussd(montant: int, numero_destinataire: str) -> dict:
    """
    Génère les codes USSD pré-remplis pour MTN et Orange Money Cameroun.
    L'admin tape le code, confirme avec son PIN, et la transaction est faite
    en 8 secondes au lieu de 90 secondes.

    Codes officiels :
      MTN MoMo Cameroun    : *126*1*<numero>*<montant>#  → envoi direct
      Orange Money Cameroun: #150*1*<numero>*<montant>#  → envoi direct
    """
    # Numéro sans préfixe international ni espaces (format local 9 chiffres)
    num = numero_destinataire.lstrip("+").replace(" ", "")
    if num.startswith("237"):
        num = num[3:]
    return {
        "mtn":     f"*126*1*{num}*{montant}#",
        "orange":  f"#150*1*{num}*{montant}#",
        "numero":  numero_destinataire,
        "montant": montant,
    }


def texte_codes_ussd_pour_admin(montant: int) -> str:
    """
    Construit un bloc texte avec les codes USSD pré-remplis vers BADF.
    À insérer dans tous les rappels de dette FMP.
    """
    codes_mtn    = generer_codes_ussd(montant, NUMERO_BADF_MTN)
    codes_orange = generer_codes_ussd(montant, NUMERO_BADF_ORANGE)
    return (
        f"💳 *Payez en 1 clic avec les codes pré-remplis :*\n"
        f"   MTN MoMo : `{codes_mtn['mtn']}`\n"
        f"   Orange   : `{codes_orange['orange']}`\n"
        f"   _Tapez le code → confirmez avec votre PIN → fini._"
    )


@healed(financier=True)
def verifier_dettes_badf_impayees():
    """
    Lancé tous les jours à 10h00.
    Détecte les admins qui n'ont pas reversé leurs FMP depuis plus de 24h.

    Escalade en 3 niveaux :
      - Niveau 1 (24h–48h) : rappel DM à l'admin + alerte owner
      - Niveau 2 (48h–72h) : avertissement sévère admin + alerte owner + suspension admin
      - Niveau 3 (>72h)    : suspension admin + alerte owner + signalement audit
    """
    conn = get_conn()
    try:
        maintenant = datetime.now()

        # Récupérer toutes les dettes impayées groupées par admin
        dettes = fetchall(conn, """
            SELECT
                admin_wa,
                SUM(montant)                        AS total_du,
                COUNT(*)                            AS nb_dettes,
                MIN(date_creation)                  AS plus_ancienne,
                EXTRACT(EPOCH FROM (NOW() - MIN(date_creation)))/3600 AS heures_retard
            FROM dettes_badf
            WHERE statut = 'Due'
            GROUP BY admin_wa
            HAVING MIN(date_creation) < NOW() - INTERVAL '24 hours'
               AND SUM(montant) > 0
            ORDER BY heures_retard DESC
        """)

        if not dettes:
            release_conn(conn)
            return

        admins_niveau2 = []
        admins_niveau3 = []

        for d in dettes:
            admin_wa     = d["admin_wa"]
            total_du     = int(d["total_du"])
            nb_dettes    = d["nb_dettes"]
            heures       = float(d["heures_retard"])
            jours        = int(heures // 24)
            heures_reste = int(heures % 24)

            # ── Owner — jamais de rappel agressif, jamais de suspension ───
            # Le owner voit ses dettes dans son rapport 21h, c'est suffisant
            if est_owner(admin_wa):
                continue

            # ── Niveau 3 — plus de 72h ────────────────────────────────────
            if heures >= 72:
                admins_niveau3.append(d)
                log_audit("DETTE_BADF_CRITIQUE",
                          f"Admin:{admin_wa} | {total_du:,} FCFA | {jours}j de retard")

                # Récupérer les tontines de cet admin
                tontines_admin_ids = get_tontines_admin(admin_wa)
                conn2 = get_conn()
                groupes_quittes = []
                for tid in tontines_admin_ids:
                    tontine = fetchone(conn2,
                        "SELECT nom, whatsapp_groupe FROM tontines WHERE id=%s", (tid,))
                    if tontine and tontine.get("whatsapp_groupe"):
                        # Message d'au revoir dans le groupe avant de partir
                        _wa_send_groupe(tontine["whatsapp_groupe"], carte_groupe(
                            "🔴", "Service suspendu", tontine["nom"],
                            "Katechon OS se retire de ce groupe.",
                            "*Motif :* les frais de service BADF Ltd dus par "
                            "l'administrateur n'ont pas été réglés dans le délai imparti.",
                            "Le service sera rétabli dès régularisation de la dette."))
                        time_module.sleep(3)
                        ok = wa_quitter_groupe(tontine["whatsapp_groupe"])
                        if ok:
                            groupes_quittes.append(tontine["nom"])
                            # Marquer la tontine comme suspendue
                            q(conn2,
                              "UPDATE tontines SET statut='Suspendue' WHERE id=%s",
                              (tid,))
                            conn2.commit()
                            log_audit("BOT_QUITTE_GROUPE",
                                      f"Tontine:{tontine['nom']} | Admin:{admin_wa} | Dette:{total_du:,} FCFA")
                release_conn(conn2)

                wa_prive(admin_wa,
                    f"🔴 *ALERTE CRITIQUE, BADF Ltd*\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"*{jours} jours* de retard sur votre reversement BADF.\n\n"
                    f"Montant dû : *{total_du:,} FCFA*\n"
                    f"Dossiers en retard : *{nb_dettes}*\n\n"
                    + (f"🚪 *Katechon OS a quitté vos groupes :*\n"
                       + "\n".join(f"  • {g}" for g in groupes_quittes) + "\n\n"
                       if groupes_quittes else "") +
                    f"Le service sera rétabli dès règlement complet.\n\n"
                    f"Régularisez *immédiatement* :\n"
                    f"  MTN    : *{NUMERO_BADF_MTN}*\n"
                    f"  Orange : *{NUMERO_BADF_ORANGE}*\n\n"
                    f"Envoyez *PAIEMENT_BADF <code>* au bot pour rétablir le service.\n\n"
                    f"_KATECHON OS, BADF Ltd_"
                )

                # Suspendre l'accès admin en base
                tontines_admin_ids2 = get_tontines_admin(admin_wa)
                for tid in tontines_admin_ids2:
                    q(conn, """
                        INSERT INTO sanctions
                            (membre_id, tontine_id, type_sanction, notes)
                        SELECT m.id, %s, 'Blocage_permanent',
                               'Dette BADF impayée >72h, accès admin suspendu'
                        FROM membres m WHERE m.whatsapp=%s
                        ON CONFLICT DO NOTHING
                    """, (tid, admin_wa))
                conn.commit()

            # ── Niveau 2 — 48h à 72h ─────────────────────────────────────
            elif heures >= 48:
                admins_niveau2.append(d)
                log_audit("DETTE_BADF_ALERTE",
                          f"Admin:{admin_wa} | {total_du:,} FCFA | {jours}j{heures_reste}h")

                wa_prive(admin_wa,
                    f"🟠 *DEUXIÈME RAPPEL : REVERSEMENT BADF*\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Votre dette BADF est impayée depuis *{jours}j {heures_reste}h*.\n\n"
                    f"Montant dû : *{total_du:,} FCFA*\n\n"
                    f"Sans règlement dans les *24 heures*, votre accès au menu admin "
                    f"sera *automatiquement suspendu*.\n\n"
                    + texte_codes_ussd_pour_admin(total_du) + "\n\n"
                    f"_KATECHON OS, BADF Ltd_"
                )

            # ── Niveau 1 — 24h à 48h ─────────────────────────────────────
            else:
                log_audit("DETTE_BADF_RAPPEL",
                          f"Admin:{admin_wa} | {total_du:,} FCFA | {int(heures)}h")

                wa_prive(admin_wa,
                    f"🟡 *RAPPEL : REVERSEMENT BADF DÛ*\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Votre reversement BADF d'hier n'a pas été reçu.\n\n"
                    f"Montant dû : *{total_du:,} FCFA*\n"
                    f"Dossiers   : *{nb_dettes}*\n\n"
                    + texte_codes_ussd_pour_admin(total_du) + "\n\n"
                    f"_KATECHON OS, BADF Ltd_"
                )

        # ── Rapport owner ─────────────────────────────────────────────────
        if dettes:
            lignes = [
                f"⚠️ *DETTES BADF IMPAYÉES, {maintenant.strftime('%d/%m/%Y %H:%M')}*\n"
                f"{'━'*35}"
            ]
            for d in dettes:
                heures   = float(d["heures_retard"])
                jours    = int(heures // 24)
                niveau   = "🔴" if heures >= 72 else ("🟠" if heures >= 48 else "🟡")
                lignes.append(
                    f"{niveau} *{d['admin_wa']}*\n"
                    f"   Dû : {int(d['total_du']):,} FCFA | "
                    f"Retard : {jours}j {int(heures % 24)}h | "
                    f"Dossiers : {d['nb_dettes']}"
                )

            if admins_niveau3:
                lignes.append(
                    f"\n🔴 *{len(admins_niveau3)} admin(s) suspendus* pour retard de plus de 72h"
                )
            if admins_niveau2:
                lignes.append(
                    f"🟠 *{len(admins_niveau2)} admin(s) avertis* pour retard de 48 à 72h"
                )

            lignes.append(f"\n_Katechon OS, BADF Ltd_")
            wa_owner("\n".join(lignes))

    except Exception as e:
        log.error(f"❌ verifier_dettes_badf_impayees : {e}")
        wa_owner(f"🚨 Erreur vérification dettes BADF : {str(e)[:100]}")
    finally:
        release_conn(conn)
