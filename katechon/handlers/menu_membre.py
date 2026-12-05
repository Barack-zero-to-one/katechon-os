"""
Menu membre WhatsApp et accueil : premier contact et collecte du prénom,
options du menu (profil, tontines, rang, caution, historique, paiement,
paiement avancé, changement de numéro, signalement) et raccourcis en
langage naturel pour le rang et la caution.

Extrait de barack_corp_v9_18.py sans changement de comportement. Ne dépend
jamais du bot ; le webhook l'appelle pour les messages privés des membres.
Les textes viennent de katechon/messaging/i18n.py, dans la langue du membre
(français s'il n'en a jamais choisi) ; un nouveau membre choisit sa langue
avant son prénom.
"""
import logging
import hashlib
import re
import time as time_module
from typing import Optional

from katechon.core.audit import log_audit
from katechon.core.db import fetchall, fetchone, get_conn, q, release_conn
from katechon.core.reclamations import enregistrer_reclamation, nettoyer as nettoyer_reclamation
from katechon.core.etat import _sessions_kyc, _sessions_lock, _sessions_membre, session_valide
from katechon.core.langue import definir_langue, langue_de, langue_ou_fr, lire_choix_langue
from katechon.messaging.i18n import libelle, t
from katechon.messaging.style import SEP
from katechon.messaging.messages import msg_dissuasion
from katechon.finance.paiement import cotisations_manquantes_du_cycle, traiter_reponse_numero_bouffage
from katechon.core.socle import (
    FRAIS_CHGNUM,
    FRAIS_FMP,
    NUMERO_BADF_MTN,
    NUMERO_BADF_ORANGE,
    est_telegram,
    get_membre_by_wa,
    lire_numero_momo,
    normaliser_numero,
    valider_numero_cameroun,
)
from katechon.messaging.whatsapp import wa_prive

__all__ = ["_demarrer_collecte_nom", "traiter_kyc", "_finaliser_nom", "traiter_menu_membre",
    "_repondre_rang", "_repondre_caution", "_init_paiement_cotisation"]

log = logging.getLogger("BarackCorp")   # même logger que le bot : sortie inchangée


def _demarrer_collecte_nom(wa: str):
    """Collecte uniquement le prenom/surnom. Non bloquant — membre deja Actif.
    Un nouveau membre sans langue enregistrée choisit d'abord 1 Français / 2 English."""
    lang = langue_de(wa)
    with _sessions_lock:
        _sessions_kyc[wa] = {"etape": "langue" if lang is None else 0, "data": {}, "ts": time_module.time()}
    wa_prive(wa, t("langue.choix") if lang is None else t("kyc.demande_nom", lang))


def _donnees_carte(membre_id: int) -> dict:
    """La carte du menu : le prochain tour en attente (tontine active, cycle courant),
    la cagnotte de ce tour calculée par argent_en_jeu (la formule du bouffage, jamais
    recalculée ici) et les dettes IRA dues."""
    from katechon.finance.trust_graph import argent_en_jeu   # import local : trust_graph importe socle
    conn = get_conn()
    try:
        # Un tour à venir d'une adhésion active : un tour resté en attente avec une date
        # passée (retenu, en échec) ou d'un membre suspendu n'est pas « le prochain ».
        tour = fetchone(conn, """SELECT lp.id, lp.ordre, lp.date_bouffage, lp.tontine_id, t.nom
                                 FROM liste_passage lp
                                 JOIN tontines t ON t.id = lp.tontine_id
                                 JOIN adhesions a ON a.membre_id = lp.membre_id AND a.tontine_id = lp.tontine_id
                                 WHERE lp.membre_id=%s AND lp.statut='En_attente' AND a.statut='Actif'
                                   AND lp.cycle = t.cycle_actuel AND t.statut='Active'
                                   AND (lp.date_bouffage IS NULL OR lp.date_bouffage >= CURRENT_DATE)
                                 ORDER BY lp.date_bouffage NULLS LAST, lp.ordre LIMIT 1""", (membre_id,))
        cagnotte = argent_en_jeu(conn, tour["tontine_id"], tour["id"]).get("cagnotte") if tour else None
        # « À régler » = ce que le bouffage déduira : IRA dues + cotisations manquantes du
        # cycle, calculées par la même fonction que le bouffage, pour chaque adhésion active.
        dette = int(fetchone(conn, """SELECT COALESCE(SUM(montant), 0) AS s FROM dettes_ira
                                      WHERE membre_id=%s AND statut='Due'""", (membre_id,))["s"] or 0)
        for a in fetchall(conn, """SELECT a.tontine_id, COALESCE(a.nombre_places, 1) AS places
                                   FROM adhesions a JOIN tontines t ON t.id = a.tontine_id
                                   WHERE a.membre_id=%s AND a.statut='Actif' AND t.statut='Active'""",
                          (membre_id,)):
            dette += int(cotisations_manquantes_du_cycle(conn, a["tontine_id"], membre_id, a["places"])[1] or 0)
    finally:
        release_conn(conn)
    return {"tour": tour, "cagnotte": cagnotte, "dette": dette}


def _menu_membre(membre: dict, lang: str) -> str:
    """Le menu membre : une carte (bonjour, prochain bouffage, cagnotte, à jour ou à
    régler) puis les options. Une carte impossible à calculer n'empêche jamais le menu."""
    titre = t("membre.carte_titre", lang, nom=membre.get("nom_complet") or "")
    try:
        d = _donnees_carte(membre["id"])
        tour, lignes = d["tour"], []
        if not tour:
            lignes.append(t("membre.carte_aucun", lang))
        elif tour["date_bouffage"]:
            lignes.append(t("membre.carte_bouffage", lang, date=f"{tour['date_bouffage']:%d/%m}", tontine=tour["nom"]))
        else:
            lignes.append(t("membre.carte_rang", lang, rang=tour["ordre"], tontine=tour["nom"]))
        if tour and d["cagnotte"]:
            lignes.append(t("membre.carte_cagnotte", lang, montant=d["cagnotte"]))
        lignes.append(t("membre.carte_a_regler", lang, montant=d["dette"]) if d["dette"] > 0
                      else t("membre.carte_a_jour", lang))
    except Exception as e:
        log.error(f"❌ Carte du menu membre #{membre.get('id')} : {e}")
        return f"{titre}\n{SEP}\n{t('membre.menu', lang)}"
    return f"{titre}\n{SEP}\n" + "\n".join(lignes) + f"\n{SEP}\n{t('membre.menu', lang)}"


def traiter_kyc(wa: str, texte: str, est_media: bool = False) -> bool:
    """Collecte la langue (nouveau membre) puis le prénom/surnom. Étapes d'onboarding."""
    wa = normaliser_numero(wa)
    if wa not in _sessions_kyc or not session_valide(_sessions_kyc, wa):
        return False

    sess  = _sessions_kyc[wa]
    etape = sess["etape"]
    lang  = langue_ou_fr(wa)

    # Commande annulation
    if texte.strip().upper() == "STOP":
        _sessions_kyc.pop(wa, None)
        wa_prive(wa, t("kyc.stop", lang))
        return True

    # ══ CHOIX DE LA LANGUE (nouveau membre) ═════════════════════════════
    if etape == "langue":
        choix = lire_choix_langue(texte)
        if not choix:
            wa_prive(wa, t("langue.choix"))
            return True
        definir_langue(wa, choix)
        sess["etape"] = 0
        sess["ts"] = time_module.time()
        wa_prive(wa, t("kyc.demande_nom", choix))
        return True

    # ══ ÉTAPE 0 : PRÉNOM / SURNOM ═══════════════════════════════════════
    if etape == 0:
        nom = texte.strip()
        nom = re.sub(r"[^A-Za-zÀ-ÿ\s\-'\.]", "", nom).strip()
        if len(nom) < 2:
            wa_prive(wa, t("kyc.nom_invalide", lang))
            return True
        sess["data"]["kyc_nom"] = nom
        sess["etape"] = "nom_ok"
        sess["ts"] = time_module.time()
        wa_prive(wa, t("kyc.confirmer_nom", lang, nom=nom))
        return True

    # ══ CONFIRMATION DU PRÉNOM : « c'est bien ça ? » ════════════════════
    if etape == "nom_ok":
        rep = texte.strip().upper()
        if rep in ("OUI", "O", "YES", "Y"):
            _finaliser_nom(wa, sess["data"]["kyc_nom"])
        elif rep in ("NON", "N", "NO"):
            sess["etape"] = 0
            wa_prive(wa, t("kyc.demande_nom", lang))
        else:
            wa_prive(wa, t("kyc.confirmer_nom", lang, nom=sess["data"]["kyc_nom"]))

    return True


def _finaliser_nom(wa: str, nom: str):
    """Enregistre le nom et active le membre. Fin du flux d'accueil sans KYC."""
    wa_norm = normaliser_numero(wa)
    conn = get_conn()
    try:
        q(conn, """UPDATE membres
                   SET nom_complet=%s, kyc_nom=%s, statut_global='Actif'
                   WHERE whatsapp=%s""", (nom, nom, wa_norm))
        conn.commit()
    finally:
        release_conn(conn)
    with _sessions_lock:
        _sessions_kyc.pop(wa_norm, None)
    log_audit("NOM_COLLECTE", f"{nom} | onboarding sans KYC", wa_norm)
    wa_prive(wa_norm, t("kyc.bonjour_nom", langue_ou_fr(wa_norm), nom=nom))


def traiter_menu_membre(wa: str, texte: str, est_media: bool = False) -> str:
    wa     = normaliser_numero(wa)
    texte  = texte.strip()
    membre = get_membre_by_wa(wa)
    lang   = langue_ou_fr(wa)

    # ── KYC en cours ─────────────────────────────────────────────────────
    if wa in _sessions_kyc and session_valide(_sessions_kyc, wa):
        traiter_kyc(wa, texte, est_media)
        return ""

    texte_lower = texte.lower()

    # ── Service client en cours : le message est la réclamation ──────────
    # Placé avant les raccourcis : une plainte qui parle de « caution » ou de « rang »
    # est une plainte, jamais une question. « menu » ou « 0 » annulent, et le disent.
    if (_sessions_membre.get(wa) or {}).get("etape") == "signalement" \
            and session_valide(_sessions_membre, wa) and texte_lower in ("menu", "0"):
        _sessions_membre[wa] = {"etape": "menu", "data": {}, "ts": time_module.time()}
        return t("membre.signalement_annule", lang)
    if (_sessions_membre.get(wa) or {}).get("etape") == "signalement" and session_valide(_sessions_membre, wa):
        texte_lower = ""          # aucun raccourci : on descend jusqu'à l'étape « signalement »

    # ── Commandes naturelles (rang/caution en langage naturel) ────────────
    if any(kw in texte_lower for kw in
           ("mon rang", "numéro combien", "je suis combien", "ma position",
            "c'est quand mon tour", "quand mon tour")):
        return _repondre_rang(wa, membre, lang)
    if any(kw in texte_lower for kw in
           ("ma caution", "caution", "garantie", "argent bloqué", "argent bloque")):
        return _repondre_caution(wa, membre, lang)

    # ── Entrée menu ──────────────────────────────────────────────────────
    if texte_lower in ("menu", "bonjour", "aide", "hello", "hi", "salut", "help", "start"):
        _sessions_membre[wa] = {"etape": "menu", "data": {}, "ts": time_module.time()}
        if not membre:
            membre_row = None
            conn_new = get_conn()
            try:
                kyc_hash_new = hashlib.sha256(f"NEW{wa}".encode()).hexdigest()
                cur_new = q(conn_new, """
                    INSERT INTO membres
                        (nom_complet, kyc_hash, whatsapp, adhesion_payee, statut_global, kyc_etape)
                    VALUES (%s,%s,%s,1,'Actif',0)
                    ON CONFLICT (whatsapp) DO NOTHING
                """, (f"Membre_{wa[-4:]}", kyc_hash_new, wa))
                conn_new.commit()
                try:
                    membre_row = fetchone(conn_new,
                        "SELECT nom_complet FROM membres WHERE whatsapp=%s", (wa,))
                except Exception:
                    pass
            finally:
                release_conn(conn_new)
            nom_existant = membre_row["nom_complet"] if membre_row else None
            if nom_existant and not nom_existant.startswith("Membre_"):
                wa_prive(wa, t("membre.bienvenue_existant", lang, nom=nom_existant))
                return ""
            # Couvre inserted=True ET inserted=False (conflit sur Membre_XXXX existant)
            _demarrer_collecte_nom(wa)
            return ""
        if membre["statut_global"] == "En_attente_kyc":
            conn_mig = get_conn()
            try:
                q(conn_mig, "UPDATE membres SET statut_global='Actif' WHERE whatsapp=%s", (wa,))
                conn_mig.commit()
            finally:
                release_conn(conn_mig)
            _demarrer_collecte_nom(wa)
            return ""
        if membre["statut_global"] == "Banni":
            return msg_dissuasion(wa)
        return _menu_membre(membre, lang)

    # ── Réponse à une demande de numéro Mobile Money (bouffage manuel) ────
    # Doit s'exécuter AVANT le gate session_valide() ci-dessous : sans
    # session active (cas normal ici, 2h > SESSION_TIMEOUT=300s), ce gate
    # renvoie "" et avale silencieusement la réponse du membre.
    # Le guard etape_courante évite de percuter un flux explicite en cours
    # (CHGNUM, paiement avancé, signalement...) qui attend aussi du texte libre.
    etape_courante = (_sessions_membre.get(wa) or {}).get("etape")
    if membre and etape_courante in (None, "menu"):
        rep_bouffage = traiter_reponse_numero_bouffage(wa, texte, membre)
        if rep_bouffage is not None:
            return rep_bouffage

    if not session_valide(_sessions_membre, wa):
        if texte in ("1","2","3","4","5","6","7","8","9","0"):
            _sessions_membre[wa] = {"etape": "menu", "data": {}, "ts": time_module.time()}
        else:
            return ""

    if not membre:
        return ""
    if membre["statut_global"] == "Banni":
        return msg_dissuasion(wa)

    sess = _sessions_membre.get(wa, {"etape": "menu"})

    # ── 1 : Solde & statut ───────────────────────────────────────────────
    if texte == "1" and sess["etape"] == "menu":
        conn    = get_conn()
        caution = fetchone(conn,
            "SELECT COALESCE(SUM(montant),0) AS t FROM cautions_garantie "
            "WHERE membre_id=%s AND statut='Bloquee'", (membre["id"],))["t"]
        dettes  = fetchone(conn,
            "SELECT COALESCE(SUM(montant),0) AS t FROM dettes_ira "
            "WHERE membre_id=%s AND statut='Due'", (membre["id"],))["t"]
        release_conn(conn)
        st_icon = {"Actif": "✅", "Suspendu_global": "🔴", "Banni": "🚫"}.get(
            membre["statut_global"], "❓")
        stars = "⭐" * max(1, membre["score_confiance"] // 20)
        return t("membre.profil", lang, nom=membre["nom_complet"], wa=wa, icone=st_icon,
                 statut=libelle("statut", membre["statut_global"], lang), etoiles=stars,
                 score=membre["score_confiance"], dette=membre["solde_dette"], caution=caution,
                 ira=dettes, bouffages=membre["nb_bouffages"])

    # ── 2 : Mes tontines ─────────────────────────────────────────────────
    elif texte == "2" and sess["etape"] == "menu":
        conn    = get_conn()
        adhs    = fetchall(conn, """
            SELECT t.nom, t.montant_place, t.type_tontine,
                   a.statut, a.nombre_places, a.jours_avance
            FROM adhesions a JOIN tontines t ON t.id=a.tontine_id
            WHERE a.membre_id=%s
        """, (membre["id"],))
        release_conn(conn)
        if not adhs:
            return t("membre.aucune_tontine", lang)
        lines = [t("membre.tontines_titre", lang)]
        for a in adhs:
            icon = "✅" if a["statut"] == "Actif" else ("⏸️" if a["statut"] == "Pause" else "⚠️")
            avance = t("membre.tontines_avance", lang, n=a["jours_avance"]) if a["jours_avance"] > 0 else ""
            lines.append(t("membre.tontines_ligne", lang, icone=icon, nom=a["nom"], montant=a["montant_place"],
                           type=libelle("type_tontine", a["type_tontine"], lang),
                           places=a["nombre_places"], avance=avance))
        lines.append(t("membre.pied", lang))
        return "\n".join(lines)

    # ── 3 : Rang / Prochain passage ──────────────────────────────────────
    elif texte == "3" and sess["etape"] == "menu":
        return _repondre_rang(wa, membre, lang)

    # ── 4 : Ma caution ───────────────────────────────────────────────────
    elif texte == "4" and sess["etape"] == "menu":
        return _repondre_caution(wa, membre, lang)

    # ── 5 : Historique ───────────────────────────────────────────────────
    elif texte == "5" and sess["etape"] == "menu":
        conn = get_conn()
        txs  = fetchall(conn, """
            SELECT t.type_transaction, t.montant_brut, t.frais_fmp, t.frais_ira,
                   t.montant_net, t.statut, t.date_heure,
                   t.periodes_payees, ton.nom AS tontine
            FROM transactions t
            LEFT JOIN tontines ton ON ton.id=t.tontine_id
            WHERE t.membre_id=%s ORDER BY t.date_heure DESC LIMIT 15
        """, (membre["id"],))
        release_conn(conn)
        if not txs:
            return t("membre.aucune_tx", lang)
        lines = [t("membre.tx_titre", lang)]
        for tx in txs:
            icon = "✅" if tx["statut"] == "Confirmee" else "⏳"
            date = tx["date_heure"].strftime("%d/%m %H:%M") if tx["date_heure"] else "?"
            av   = t("membre.tx_avance", lang, n=tx["periodes_payees"] - 1) if tx["periodes_payees"] > 1 else ""
            ira  = t("membre.tx_ira", lang, ira=str(tx["frais_ira"])) if tx["frais_ira"] else ""
            lines.append(t("membre.tx_ligne", lang, icone=icon, date=date,
                           type=libelle("transaction", tx["type_transaction"], lang), avance=av,
                           brut=tx["montant_brut"], ira=ira, net=tx["montant_net"],
                           tontine=tx["tontine"] or "N/A"))
        lines.append(t("membre.pied", lang))
        return "\n".join(lines)

    # ── 6 : Payer une cotisation ─────────────────────────────────────────
    elif texte == "6" and sess["etape"] == "menu":
        return _init_paiement_cotisation(wa, membre, sess, nb_periodes=1, lang=lang)

    # ── 7 : Paiement avancé ──────────────────────────────────────────────
    elif texte == "7" and sess["etape"] == "menu":
        _sessions_membre[wa]["etape"] = "choix_avance_nb"
        return t("membre.avance_intro", lang)

    elif sess.get("etape") == "choix_avance_nb":
        if texte == "0":
            _sessions_membre[wa]["etape"] = "menu"
            return t("membre.annule_tapez_menu", lang)
        try:
            nb = int(texte)
            if nb < 2 or nb > 10:
                return t("membre.nombre_2_10", lang)
        except ValueError:
            return t("membre.nombre_invalide", lang)
        _sessions_membre[wa]["data"]["nb_periodes"] = nb
        _sessions_membre[wa]["etape"] = "choix_avance_tontine"
        return _init_paiement_cotisation(wa, membre, sess, nb_periodes=nb, retour=True, lang=lang)

    elif sess.get("etape") in ("choix_tontine_paiement", "choix_avance_tontine"):
        nb_periodes = sess["data"].get("nb_periodes", 1)
        tontines    = sess["data"].get("tontines", [])
        if texte == "0":
            _sessions_membre.pop(wa, None)
            return t("membre.annule", lang)
        try:
            idx = int(texte) - 1
            ton = tontines[idx]
        except (ValueError, IndexError):
            return t("membre.choix_invalide", lang)
        montant_total = ton["montant_place"] * nb_periodes
        ref = f"COT-{membre['id']}-{ton['id']}-{nb_periodes}-{int(time_module.time())}"
        # Flux manuel — rediriger vers screenshot
        conn_t = get_conn()
        adm_t = fetchone(conn_t, "SELECT numero_collecte FROM admins_groupe WHERE tontine_id=%s AND numero_collecte IS NOT NULL LIMIT 1", (ton["id"],))
        release_conn(conn_t)
        num_col = adm_t["numero_collecte"] if adm_t else t("membre.collecte_absente", lang)
        wa_prive(wa, t("membre.cotisation_dm", lang, nom=ton["nom"], total=montant_total, numero=num_col))
        res = {"success": True, "url": ""}
        _sessions_membre.pop(wa, None)
        if res["success"]:
            avance_txt = t("membre.paiement_periodes", lang, n=nb_periodes) if nb_periodes > 1 else ""
            return t("membre.paiement_cotisation", lang, avance=avance_txt, nom=ton["nom"], total=montant_total,
                     mise=ton["montant_place"])
        return t("membre.erreur_paiement", lang)

    # ── 8 : Signaler un problème ─────────────────────────────────────────
    elif texte == "8" and sess["etape"] == "menu":
        _sessions_membre[wa]["etape"] = "signalement"
        return t("membre.signalement", lang)

    elif sess.get("etape") == "signalement":
        conn = get_conn()
        try:
            tontines = ", ".join(r["nom"] for r in fetchall(conn, """SELECT t.nom FROM adhesions a
                JOIN tontines t ON t.id = a.tontine_id WHERE a.membre_id=%s ORDER BY t.id""",
                (membre["id"],))) or "aucune"
        finally:
            release_conn(conn)
        # Service client : enregistrée en base et dans logs/reclamations.csv, jamais
        # envoyée en message (le dispositif ne dépend pas d'un owner).
        try:
            num_reclamation = enregistrer_reclamation(membre["id"], wa, membre["nom_complet"], tontines, texte)
        except Exception as e:
            # Jamais « transmis » si rien n'est enregistré : le membre peut renvoyer.
            log.error(f"❌ Réclamation de {wa} non enregistrée : {e}")
            return t("membre.signalement_erreur", lang)
        log_audit("SIGNALEMENT", nettoyer_reclamation(texte), wa)
        _sessions_membre.pop(wa, None)
        return t("membre.signalement_ok", lang, num=num_reclamation)

    # ── 9 : Changer numéro Mobile Money ──────────────────────────────────
    elif texte == "9" and sess["etape"] == "menu" and est_telegram(wa):
        # Un compte Telegram n'a pas de numéro de login : l'option 9 change le
        # numéro Mobile Money qui reçoit le bouffage, confirmé avant d'être gardé.
        _sessions_membre[wa]["etape"] = "tg_momo_saisie"
        return t("membre.tg_momo_intro", lang)

    elif sess.get("etape") == "tg_momo_saisie":
        if texte == "0":
            _sessions_membre[wa]["etape"] = "menu"
            return t("membre.annule_pied", lang)
        lu = lire_numero_momo(texte)
        if not lu:
            return t("membre.momo_illisible", lang)
        sess["data"]["tg_momo"] = lu
        _sessions_membre[wa]["etape"] = "tg_momo_confirm"
        return t("membre.tg_momo_confirm", lang, numero=lu[0],
                 operateur="MTN" if lu[1] == "cm.mtn" else "Orange")

    elif sess.get("etape") == "tg_momo_confirm":
        _sessions_membre[wa]["etape"] = "menu"
        if texte.strip().upper() not in ("OUI", "YES"):
            return t("membre.tg_momo_annule", lang)
        numero, operateur = sess["data"].pop("tg_momo")
        conn = get_conn()
        try:
            q(conn, "UPDATE membres SET numero_momo=%s, operateur_momo=%s WHERE whatsapp=%s",
              (numero, operateur, wa))
            conn.commit()
        finally:
            release_conn(conn)
        log_audit("TELEGRAM_NUMERO_MOMO_MODIFIE", f"{numero} ({operateur})", wa)
        return t("membre.tg_momo_ok", lang, numero=numero)

    elif texte == "9" and sess["etape"] == "menu":
        _sessions_membre[wa]["etape"] = "chgnum_nouveau"
        return t("membre.chgnum_intro", lang, frais=FRAIS_CHGNUM)

    elif sess.get("etape") == "chgnum_nouveau":
        if texte == "0":
            _sessions_membre[wa]["etape"] = "menu"
            return t("membre.annule_pied", lang)
        nouveau = normaliser_numero(texte)
        if not valider_numero_cameroun(nouveau):
            return t("membre.chgnum_invalide", lang)
        if nouveau == wa:
            return t("membre.chgnum_meme", lang)
        # Vérifier doublon
        conn    = get_conn()
        doublon = fetchone(conn, "SELECT id FROM membres WHERE whatsapp=%s", (nouveau,))
        # Anti-bypass blacklist : membre banni ne peut pas changer de numéro
        mbr_actuel = fetchone(conn, "SELECT blackliste, statut_global FROM membres WHERE whatsapp=%s", (wa,))
        release_conn(conn)
        if mbr_actuel and (mbr_actuel.get("blackliste") or mbr_actuel.get("statut_global") == "Banni"):
            return t("membre.chgnum_banni", lang)
        if doublon:
            return t("membre.chgnum_doublon", lang)
        sess["data"]["chgnum_nouveau"] = nouveau
        _sessions_membre[wa]["etape"] = "chgnum_confirm"
        return t("membre.chgnum_confirm", lang, ancien=wa, nouveau=nouveau, frais=FRAIS_CHGNUM)

    elif sess.get("etape") == "chgnum_confirm":
        if texte == "0":
            _sessions_membre.pop(wa, None)
            return t("membre.annule_pied", lang)
        if texte.upper() not in ("OUI", "YES"):
            return t("membre.chgnum_oui_ou_0", lang)
        nouveau = sess["data"]["chgnum_nouveau"]
        import base64
        nouveau_b64 = base64.b64encode(nouveau.encode()).decode("ascii")
        ref = f"CHGNUM-{membre['id']}-{nouveau_b64}-{int(time_module.time())}"
        _sessions_membre.pop(wa, None)
        # Paiement manuel v9.17
        return t("membre.chgnum_paiement", lang, frais=FRAIS_CHGNUM, mtn=NUMERO_BADF_MTN,
                 orange=NUMERO_BADF_ORANGE, ref=ref, nouveau=nouveau)

    # ── 0 : Aide ─────────────────────────────────────────────────────────
    elif texte == "0" and sess["etape"] == "menu":
        return t("membre.aide", lang)

    return ""


def _repondre_rang(wa: str, membre: Optional[dict], lang: str = "fr") -> str:
    """Réponse langage naturel pour le rang/passage."""
    if not membre:
        return t("membre.rang_non_inscrit", lang)
    conn     = get_conn()
    passages = fetchall(conn, """
        SELECT lp.ordre, lp.cycle, lp.statut, t.nom, t.montant_place,
               t.caution_pourcent, t.caution_active,
               (SELECT COALESCE(SUM(nombre_places),0) FROM adhesions WHERE tontine_id=t.id
                AND statut='Actif') AS nb_places,
               (SELECT COUNT(*) FROM liste_passage lp2
                WHERE lp2.tontine_id=lp.tontine_id AND lp2.cycle=lp.cycle
                  AND lp2.statut='Paye') AS deja_passes
        FROM liste_passage lp JOIN tontines t ON t.id=lp.tontine_id
        WHERE lp.membre_id=%s AND lp.statut='En_attente'
        ORDER BY lp.ordre
    """, (membre["id"],))
    release_conn(conn)
    if not passages:
        return t("membre.rang_vide", lang)
    lines = [t("membre.rang_titre", lang)]
    for p in passages:
        avant        = p["ordre"] - p["deja_passes"] - 1
        montant_tot  = p["montant_place"] * p["nb_places"]
        fmp          = int(montant_tot * FRAIS_FMP)
        caution_pct  = p["caution_pourcent"] if p["caution_active"] else 0
        caution_mont = int(montant_tot * caution_pct / 100)
        montant_net  = montant_tot - fmp - caution_mont
        lines.append(t("membre.rang_ligne", lang, nom=p["nom"], cycle=p["cycle"], ordre=p["ordre"], avant=avant,
                       net=montant_net, caution=caution_mont, pct=caution_pct))
    lines.append(t("membre.pied", lang))
    return "\n".join(lines)


def _repondre_caution(wa: str, membre: Optional[dict], lang: str = "fr") -> str:
    """Réponse langage naturel pour la caution."""
    if not membre:
        return t("membre.caution_non_inscrit", lang)
    conn     = get_conn()
    cautions = fetchall(conn, """
        SELECT c.montant, c.pourcent, c.statut, c.date_bouffage, t.nom,
               (SELECT COUNT(*) FROM liste_passage lp
                WHERE lp.tontine_id=c.tontine_id
                  AND lp.ordre > (SELECT ordre FROM liste_passage lp2
                                  WHERE lp2.id=c.passage_id)
                  AND lp.statut='En_attente') AS restants
        FROM cautions_garantie c JOIN tontines t ON t.id=c.tontine_id
        WHERE c.membre_id=%s ORDER BY c.date_bouffage DESC
    """, (membre["id"],))
    release_conn(conn)
    total_bloque = sum(c["montant"] for c in cautions if c["statut"] == "Bloquee")
    if not cautions:
        return t("membre.caution_vide", lang)
    lines = [t("membre.caution_titre", lang, total=total_bloque)]
    for c in cautions:
        icon = {"Bloquee": "🔒", "Liberee": "✅", "Saisie": "🚫"}.get(c["statut"], "❓")
        date = c["date_bouffage"].strftime("%d/%m/%Y") if c["date_bouffage"] else "?"
        cond = (t("membre.caution_condition", lang, n=c["restants"])
                if c["statut"] == "Bloquee" else "")
        lines.append(
            t("membre.caution_ligne", lang, icone=icon, nom=c["nom"], statut=libelle("caution", c["statut"], lang),
              montant=c["montant"], pct=c["pourcent"], date=date)
            + (t("membre.caution_ligne_condition", lang, condition=cond) if cond else "")
        )
    lines.append(t("membre.caution_pied", lang))
    return "\n".join(lines)


def _init_paiement_cotisation(wa: str, membre: dict, sess: dict,
                               nb_periodes: int = 1, retour: bool = False, lang: str = "fr") -> str:
    conn    = get_conn()
    adhs    = fetchall(conn, """
        SELECT t.id, t.nom, t.montant_place
        FROM adhesions a JOIN tontines t ON t.id=a.tontine_id
        WHERE a.membre_id=%s AND a.statut='Actif'
    """, (membre["id"],))
    release_conn(conn)
    if not adhs:
        return t("membre.aucune_tontine_active", lang)
    _sessions_membre[wa]["etape"] = "choix_avance_tontine" if retour else "choix_tontine_paiement"
    _sessions_membre[wa]["data"]["tontines"] = adhs
    _sessions_membre[wa]["data"]["nb_periodes"] = nb_periodes
    lines = [t("membre.choisir_titre", lang)]
    for i, ton in enumerate(adhs, 1):
        total = ton["montant_place"] * nb_periodes
        lines.append(t("membre.choisir_ligne", lang, i=i, nom=ton["nom"], total=total, n=nb_periodes))
    lines.append(t("membre.choisir_pied", lang))
    return "\n".join(lines)
