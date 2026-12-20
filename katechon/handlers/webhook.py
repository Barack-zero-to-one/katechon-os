"""
Webhook WhatsApp (Green API) : routes GET et POST /webhook/whatsapp
(authentification par jeton, anti-rejeu, limite de débit, routage par type
d'événement, préchargement des médias), téléchargement sécurisé des
médias, aiguillage des messages vers les menus owner, admin, membre, la
configuration de groupe et les commandes de groupe, et traitement des
captures de cotisation.

Extrait de barack_corp_v9_18.py sans changement de comportement. Ne dépend
jamais du bot ; le bot enregistre les deux routes sur son app Flask avec
register_webhook(app), comme dashboard.register_dashboard.
"""
import logging
import concurrent.futures
import time as time_module
from datetime import datetime

import psycopg2
import requests
from psycopg2 import pool as pg_pool
from katechon.security import screenshot_integrity as si
from katechon.security import webhook_security as ws
from katechon.core.audit import log_audit
from katechon.core.db import fetchall, fetchone, get_conn, q, release_conn
from katechon.core.signalement import signaler_erreur
from katechon.core.etat import (_download_executor, _msg_executor, _sessions_config, rate_limit_ok,
                                rate_limit_motif)
from katechon.messaging import inbox
from flask import jsonify, request
from katechon.handlers.groupe import (
    _bot_ajoute_groupe,
    _est_nom_valide,
    _greenapi_get_group_members,
    _traiter_commande_groupe,
    traiter_config_tontine,
)
from katechon.handlers.langue import traiter_langue_prive
from katechon.handlers.menu_admin import traiter_menu_admin
from katechon.handlers.menu_membre import traiter_menu_membre
from katechon.finance.ocr import lire_screenshot_mobile_money
from katechon.handlers.owner import traiter_menu_owner
from katechon.finance.paiement import (
    _reclasser_en_dernier,
    enregistrer_cotisation_manuelle,
    est_avance,
    hash_screenshot,
    reference_deja_utilisee,
    screenshot_deja_utilise,
    screenshot_near_duplicate,
    capture_proche_autre_membre,
)
from katechon.core.socle import (
    GREENAPI_WEBHOOK_SECRET,
    MEDIA_MAX_BYTES,
    _replay_guard,
    est_admin,
    est_owner,
    est_telegram,
    get_membre_by_wa,
    incrementer_tentatives_fraude,
    normaliser_numero,
)
from katechon.messaging.canal import MessageEntrant
from katechon.messaging.whatsapp import OWNER_WA, wa_groupe, wa_owner, wa_prive
from katechon.core.langue import langue_ou_fr
from katechon.messaging.i18n import libelle, t as _t

__all__ = ["webhook_whatsapp_verify", "_traiter_groupe_participants", "webhook_whatsapp_greenapi",
    "_greenapi_telecharger_media", "_entrant_greenapi", "_traiter_message_greenapi", "traiter_message",
    "_traiter_screenshot_cotisation_bytes", "register_webhook", "reprendre_recus_journalises"]

log = logging.getLogger("BarackCorp")   # même logger que le bot : sortie inchangée

# Erreurs passagères de la base : le reçu n'est pas perdu, il reste en attente dans
# le journal et sera relancé (pool plein, connexion coupée, base injoignable).
ERREURS_TRANSITOIRES = (psycopg2.OperationalError, psycopg2.InterfaceError, pg_pool.PoolError)


def webhook_whatsapp_verify():
    """Health check — Green API n'utilise pas de challenge GET."""
    return jsonify({"status": "ok", "bot": "Katechon OS"}), 200


def _traiter_groupe_participants(payload: dict):
    """
    Dispatch incomingGroupParticipantsUpdate.
    Seul cas traité : ajout du bot → _bot_ajoute_groupe().
    """
    if payload.get("typeParticipantsUpdate") != "add":
        return

    instance_data = payload.get("instanceData") or {}
    bot_wid       = instance_data.get("wid", "")        # ex: 237XXXXXXXXXX@c.us
    group_data    = payload.get("groupData") or {}
    group_id      = group_data.get("groupId", "")        # ex: 120363XXXX@g.us
    group_name    = group_data.get("groupName", "")

    if not group_id or not bot_wid:
        return

    raw_parts = group_data.get("participants", [])
    added_ids = [
        (p.get("id", "") if isinstance(p, dict) else str(p))
        for p in raw_parts
    ]

    if bot_wid not in added_ids:
        return  # C'est quelqu'un d'autre qui a été ajouté — pas le bot

    members = _greenapi_get_group_members(group_id, exclude=bot_wid)
    log.info(f"[GROUPE] Bot ajouté → {group_name!r} ({group_id}) — {len(members)} membres")

    try:
        _msg_executor.submit(_bot_ajoute_groupe, group_id, group_name, members)
    except Exception as e:
        log.error(f"_bot_ajoute_groupe dispatch : {e}")


def webhook_whatsapp_greenapi():
    """
    Reçoit les événements WhatsApp depuis Green API.
    Format Green API : { typeWebhook, instanceData, senderData, messageData }
    """
    # ── 1) Authentification cryptographique — token secret dans le query string ──
    # GREENAPI_WEBHOOK_SECRET est configuré dans l'URL webhook du dashboard Green API :
    # https://<ngrok>/webhook/whatsapp?token=<SECRET>
    # Green API transmet ce token en query param à chaque appel entrant.
    if not GREENAPI_WEBHOOK_SECRET:
        log.error("🔴 GREENAPI_WEBHOOK_SECRET non configuré — webhook refusé")
        return jsonify({"status": "misconfigured"}), 503
    # Token accepté en query (mode Green API) OU en header Authorization: Bearer
    # (le header ne fuite pas dans les access logs comme le query string).
    incoming_token = request.args.get("token", "")
    if not incoming_token:
        _auth = request.headers.get("Authorization", "")
        if _auth.startswith("Bearer "):
            incoming_token = _auth[7:]
    if not ws.constant_time_equal(incoming_token, GREENAPI_WEBHOOK_SECRET):
        log_audit("GREENAPI_TOKEN_INVALIDE", "Webhook token mismatch", request.remote_addr)
        return jsonify({"status": "forbidden"}), 403

    # ── 2) Parsing payload ────────────────────────────────────────────────
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"status": "bad_json"}), 400

    # ── 2b) Anti-rejeu : un idMessage déjà vu = requête rejouée → drop ─────
    #        Tue le replay d'une requête capturée (le token seul ne l'empêche pas).
    if _replay_guard.est_rejeu(payload.get("idMessage", "")):
        log_audit("WEBHOOK_REPLAY",
                  f"idMessage rejoué: {payload.get('idMessage', '')}", request.remote_addr)
        return jsonify({"status": "ok"}), 200

    # ── 3) Router par type d'événement ──────────────────────────────────
    type_webhook = payload.get("typeWebhook", "")

    if type_webhook == "incomingGroupParticipantsUpdate":
        _msg_executor.submit(_traiter_groupe_participants, payload)
        return jsonify({"status": "ok"}), 200

    if type_webhook not in ("incomingMessageReceived", "incomingAPIMessageReceived"):
        return jsonify({"status": "ignored"}), 200

    # ── 4) Extraire l'émetteur ────────────────────────────────────────────
    sender_data  = payload.get("senderData") or {}
    chat_id      = sender_data.get("chatId", "")
    sender       = sender_data.get("sender", "")
    is_group     = "@g.us" in chat_id
    wa_brut      = (sender if is_group else chat_id).split("@")[0]
    group_id     = chat_id if is_group else ""
    wa           = normaliser_numero(wa_brut)
    if not wa:
        if is_group and not sender:
            log.warning(f"Green API groupe sans sender : chatId={chat_id!r}")
        return jsonify({"status": "ok"}), 200

    _type_msg = (payload.get("messageData") or {}).get("typeMessage", "")
    est_recu = _type_msg in ("imageMessage", "documentMessage")

    # ── 4b) Vérification rate limit avant download ────────────────────────
    # Un reçu (image) refusé par le seul plafond GLOBAL est différé, jamais jeté :
    # il est journalisé et traité dès que la charge baisse. La limite par numéro
    # et le texte au-delà du plafond restent un rejet silencieux, comme avant.
    motif = rate_limit_motif(wa)
    if motif:
        if est_recu and motif == "global":
            try:
                inbox.journaliser(payload, wa, group_id, etat="differe")
            except OSError as e:
                log.error(f"🔴 Journal des reçus inaccessible : {e}")
                return jsonify({"status": "unavailable"}), 503
        return jsonify({"status": "ok"}), 200

    # ── 4c) Reçu : écrit sur disque AVANT l'acquittement ──────────────────
    # Un 200 n'est jamais renvoyé pour un reçu qui n'est pas persisté : en cas
    # d'échec d'écriture, 503 et Green API réessaie.
    eid = None
    if est_recu:
        try:
            eid = inbox.journaliser(payload, wa, group_id)
        except OSError as e:
            log.error(f"🔴 Journal des reçus inaccessible : {e}")
            return jsonify({"status": "unavailable"}), 503

    # ── 5) Précharger l'image immédiatement (avant que l'URL expire) ──────
    img_future = None
    if est_recu:
        _data_key  = "imageData" if _type_msg == "imageMessage" else "documentData"
        _url_media = ((payload.get("messageData") or {}).get(_data_key) or {}).get("downloadUrl", "")
        if _url_media:
            try:
                img_future = _download_executor.submit(_greenapi_telecharger_media, _url_media)
            except Exception as e:
                log.error(f"Download executor submit : {e}")
                # Future pre-resolu b"" : evite le fallback sync 31s dans le MsgWorker
                _f = concurrent.futures.Future()
                _f.set_result(b"")
                img_future = _f

    # ── 6) Soumettre le traitement au thread pool ─────────────────────────
    try:
        if eid is not None:
            if inbox.reserver(eid):
                _msg_executor.submit(_traiter_recu, eid, payload, wa, img_future, group_id)
        else:
            _msg_executor.submit(_traiter_message_greenapi, payload, wa, img_future, group_id)
    except Exception as e:
        # Reçu journalisé : reprendre_recus_journalises le relancera.
        log.error(f"Webhook Green API submit : {e}")
        if eid is not None:
            inbox.liberer(eid)
        if img_future is not None:
            img_future.cancel()

    return jsonify({"status": "ok"}), 200


def _traiter_recu(eid: str, payload: dict, wa: str, img_future=None, group_id: str = "",
                  reprise: bool = False):
    """Traite un reçu journalisé. Issue définitive (enregistré ou refusé) : marqueur
    fin. Toute erreur : l'entrée reste en attente et sera relancée, jamais avalée."""
    try:
        issue = _traiter_message_greenapi(payload, wa, img_future, group_id, eid=eid, reprise=reprise)
    except Exception as e:
        log.error(f"⚠️ Reçu {eid} de {wa} non traité, relancé plus tard : {e}")
        inbox.echec(eid, e)
        return
    inbox.terminer(eid, issue or "traite")


def reprendre_recus_journalises(au_demarrage: bool = False) -> int:
    """Relance les reçus acquittés mais pas encore enregistrés : crash entre le 200 et
    le traitement, erreur passagère de la base, ou reçu différé par le plafond global.
    Lancé toutes les 30 s et au démarrage du bot. Après MAX_TENTATIVES échecs, le reçu
    est abandonné sans silence : le owner est alerté et le membre invité à le renvoyer."""
    relances = 0
    for e in inbox.a_reprendre(au_demarrage=au_demarrage):
        eid, wa = e["id"], e.get("wa") or ""
        if e.get("tentatives", 0) >= inbox.MAX_TENTATIVES:
            if not inbox.reserver(eid):
                continue
            alerte = (f"🛑 *REÇU NON ENREGISTRÉ*\n\n"
                      f"Le reçu de {wa} (message {eid}) n'a pas pu être enregistré après "
                      f"{e['tentatives']} tentatives. Le membre est invité à le renvoyer ; "
                      f"vérifiez son paiement avant le bouffage.")
            for envoyer in (lambda: wa_owner(alerte),
                            lambda: wa_prive(wa, _t("recu.abandonne", langue_ou_fr(wa)))):
                try:
                    envoyer()
                except Exception as err:
                    log.error(f"alerte reçu abandonné {eid} : {err}")
            log_audit("RECU_ABANDONNE", f"{eid} | {e['tentatives']} tentatives", wa)
            inbox.terminer(eid, "abandon")
            continue
        if e.get("etat") == "differe" and rate_limit_motif(wa):
            continue                      # le plafond tient encore : on attend
        if not inbox.reserver(eid):
            continue
        try:
            _msg_executor.submit(_traiter_recu, eid, e["payload"], wa, None, e.get("group_id") or "", True)
            relances += 1
        except Exception as err:
            log.error(f"Reprise du reçu {eid} : {err}")
            inbox.liberer(eid)
    try:
        inbox.compacter()
    except OSError as err:
        log.error(f"Compactage du journal des reçus : {err}")
    return relances


def _greenapi_telecharger_media(url_media: str) -> bytes:
    """Télécharge un média depuis l'URL Green API et retourne le contenu en bytes.
    2 tentatives max. Timeout 15s par tentative. Détecte 403/404 = lien expiré.

    Durcissement SSRF (finding #2) :
      - whitelist sur le HOSTNAME avec frontière de label (ws.media_url_autorisee) ;
      - allow_redirects=False + rejet explicite de tout 3xx : la whitelist ne
        valide que le 1er hop ; une redirection mènerait vers 169.254.169.254,
        127.0.0.1:4040 (API ngrok locale), Postgres, etc. ;
      - streaming + plafond MEDIA_MAX_BYTES : pas de chargement mémoire illimité.
    """
    if not url_media:
        return b""
    if not ws.media_url_autorisee(url_media):
        log.warning(f"⚠️ URL média rejetée (hors whitelist/scheme) : {url_media[:80]}")
        return b""
    try:
        for attempt in range(2):
            try:
                r = requests.get(url_media, timeout=15,
                                  allow_redirects=False, stream=True)
                try:
                    if r.status_code in (301, 302, 303, 307, 308):
                        log.warning(f"⚠️ Média Green API redirige ({r.status_code}) "
                                    f"→ rejeté (anti-SSRF)")
                        return b""
                    if r.status_code == 200:
                        buf = bytearray()
                        for chunk in r.iter_content(65536):
                            if not chunk:
                                continue
                            buf.extend(chunk)
                            if len(buf) > MEDIA_MAX_BYTES:
                                log.warning("⚠️ Média Green API dépasse la limite "
                                            "de taille → rejeté")
                                return b""
                        return bytes(buf)
                    if r.status_code in (403, 404):
                        log.warning(f"⚠️ Média Green API {r.status_code} — lien expiré ou introuvable")
                        return b""
                finally:
                    r.close()
                if attempt == 0:
                    time_module.sleep(1)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 0:
                    time_module.sleep(1)
                continue
    except Exception as e:
        log.error(f"Téléchargement média Green API : {e}")
    return b""


def _entrant_greenapi(payload: dict, wa: str, img_future=None, group_id: str = "") -> MessageEntrant:
    """Traduit un événement Green API en MessageEntrant (aucune logique métier ici)."""
    sender_data  = payload.get("senderData") or {}
    message_data = payload.get("messageData") or {}
    type_message = message_data.get("typeMessage", "")
    texte, type_media, media_url, caption = "", "", "", ""
    if type_message == "textMessage":
        texte = (message_data.get("textMessageData") or {}).get("textMessage", "").strip()
    elif type_message in ("imageMessage", "documentMessage"):
        type_media = "image" if type_message == "imageMessage" else "document"
        media_data = message_data.get("imageData" if type_media == "image" else "documentData") or {}
        media_url  = media_data.get("downloadUrl", "")
        caption    = media_data.get("caption", "")
    elif type_message == "extendedTextMessage":
        texte = (message_data.get("extendedTextMessageData") or {}).get("text", "").strip()
    return MessageEntrant(
        canal        = "whatsapp",
        expediteur   = wa,
        group_id     = group_id,
        texte        = texte,
        type_media   = type_media,
        media_url    = media_url,
        media_future = img_future,
        caption      = caption,
        nom_affiche  = sender_data.get("senderName", "").strip(),
        nom_groupe   = sender_data.get("chatName", ""),
        id_message   = payload.get("idMessage", ""),
        telecharger  = _greenapi_telecharger_media,
    )


def _traiter_message_greenapi(payload: dict, wa: str, img_future=None, group_id: str = "",
                              eid: str = None, reprise: bool = False):
    """Parse un événement Green API et route vers la logique métier.
    Pour un reçu journalisé (`eid`), une erreur de traitement remonte au lieu d'être
    avalée, l'image est gardée pour une éventuelle reprise, et `reprise` signale une
    relance par reprendre_recus_journalises."""
    return traiter_message(_entrant_greenapi(payload, wa, img_future, group_id), eid=eid, reprise=reprise)


def traiter_message(m: MessageEntrant, eid: str = None, reprise: bool = False):
    """Route un message reçu, quel que soit son canal, vers la logique métier.
    `eid` et `reprise` : reçu WhatsApp journalisé sur disque (voir inbox) ; sans eid,
    comportement inchangé (Telegram, messages non journalisés)."""
    wa, group_id = m.expediteur, m.group_id
    if not group_id and not est_owner(wa):
        if not get_membre_by_wa(wa) and not est_admin(wa) and wa not in _sessions_config:
            return

    # ── Capture passive du pushname ──────────────────────────────────────────
    sender_name = m.nom_affiche
    if _est_nom_valide(sender_name):
        m_pn = get_membre_by_wa(wa)
        if m_pn and (m_pn.get("nom_complet") or "").startswith("Membre_"):
            try:
                conn_pn = get_conn()
                try:
                    q(conn_pn,
                      "UPDATE membres SET nom_complet=%s, kyc_nom=%s "
                      "WHERE whatsapp=%s AND nom_complet LIKE 'Membre\\_%%'",
                      (sender_name, sender_name, wa))
                    conn_pn.commit()
                finally:
                    release_conn(conn_pn)
            except Exception:
                pass

    texte     = m.texte
    est_image = False
    img_bytes = b""
    caption   = m.caption

    if m.type_media:
        est_image = True
        if reprise and eid:
            img_bytes = inbox.lire_media(eid)          # gardée au premier passage
        if img_bytes:
            pass
        elif m.media_future is not None:
            try:
                img_bytes = m.media_future.result(timeout=25)
            except Exception as e:
                log.error(f"img_future.result() : {e}")
                img_bytes = b""
        elif m.media_url:
            img_bytes = m.telecharger(m.media_url)
        if img_bytes and eid:
            inbox.sauver_media(eid, img_bytes)
        if not img_bytes and caption:
            texte = caption
            est_image = False
        elif not img_bytes:
            wa_prive(wa, _t("recu.telechargement", langue_ou_fr(wa)))
            return

    log.info(f"{m.canal} ← {wa} : {texte[:60]!r}" + (" [IMG]" if est_image else ""))

    if est_image and img_bytes:
        try:
            # _traiter_screenshot_cotisation_bytes gère déjà group_id="" (DM) via
            # sa propre branche de lookup d'adhésion — la garde `if group_id:` ici
            # jetait silencieusement tout screenshot envoyé en DM, sans aucun
            # feedback au membre.
            if eid:
                return _traiter_screenshot_cotisation_bytes(wa, img_bytes, caption, group_id or "",
                                                            reprise=reprise)
            _traiter_screenshot_cotisation_bytes(wa, img_bytes, caption, group_id or "")
        except Exception as e:
            log.error(f"Erreur image {m.canal} : {e}")
            if eid:
                raise                        # reçu journalisé : relancé, jamais perdu
        return

    if group_id:
        try:
            _traiter_commande_groupe(wa, texte, group_id, m.nom_groupe)
        except Exception as e:
            log.error(f"Erreur commande groupe {group_id} : {e}")
        return

    # ── LANG : changer de langue, pour tout le monde en privé ─────────────────
    rep_langue = traiter_langue_prive(wa, texte)
    if rep_langue:
        wa_prive(wa, rep_langue)
        return

    # ── Config tontine via DM — intercept avant menu normal ──────────────────
    config_rep = traiter_config_tontine(wa, texte)
    if config_rep:
        wa_prive(wa, config_rep)
        return

    if est_owner(wa):
        rep = traiter_menu_owner(wa, texte)
        if rep:
            wa_prive(wa, rep)
            return

    rep_admin = traiter_menu_admin(wa, texte)
    if rep_admin:
        wa_prive(wa, rep_admin)
        return

    # Telegram : un admin qui n'est pas membre et qui tape « menu » est orienté vers son
    # menu admin. Un membre Telegram ne rejoint une tontine que par le lien d'inscription.
    if (est_telegram(wa) and texte.strip().lower() == "menu" and est_admin(wa)
            and not get_membre_by_wa(wa)):
        conn = get_conn()
        try:
            noms = ", ".join(r["nom"] for r in fetchall(conn, """SELECT t.nom FROM tontines t
                JOIN admins_groupe a ON a.tontine_id = t.id WHERE a.whatsapp=%s ORDER BY t.id""",
                (normaliser_numero(wa),))) or "votre tontine"
        finally:
            release_conn(conn)
        wa_prive(wa, f"👋 Vous êtes admin de *{noms}*.\n"
                     "Tapez *admin* pour gérer la tontine.\n\n"
                     "Pour cotiser vous aussi, inscrivez-vous avec le lien du groupe "
                     "(tapez */lien* dans le groupe).")
        return

    rep_membre = traiter_menu_membre(wa, texte, est_image)
    if rep_membre:
        wa_prive(wa, rep_membre)


def _tontine_du_message(conn, membre_id: int, group_id: str = ""):
    """La tontine active du membre concernée par ce message : celle du groupe, sinon la première."""
    if group_id:
        r = fetchone(conn, """SELECT a.tontine_id FROM adhesions a JOIN tontines t ON t.id = a.tontine_id
                              WHERE a.membre_id=%s AND a.statut='Actif' AND t.statut='Active'
                                AND t.whatsapp_groupe=%s LIMIT 1""", (membre_id, group_id))
    else:
        r = fetchone(conn, """SELECT a.tontine_id FROM adhesions a JOIN tontines t ON t.id = a.tontine_id
                              WHERE a.membre_id=%s AND a.statut='Actif' AND t.statut='Active' LIMIT 1""",
                     (membre_id,))
    return r["tontine_id"] if r else None


def _reclasser_fraudeur(conn, membre: dict, tontine_id: int, wa: str, preuve: str,
                        preuve_txt: str = "", date_orig: str = ""):
    """Reçu ou référence appartenant à un AUTRE membre : son tour passe à la dernière
    place encore à servir et prend la date de cette place (_reclasser_en_dernier).
    En dernière place, il a tout cotisé avant de toucher : il ne peut plus partir avec
    l'argent des autres. Un membre déjà servi ne bouge pas (la fraude reste comptée).
    `preuve_txt` : les empreintes à montrer au membre et à l'admin (_preuve_fausse_capture)."""
    try:
        r = _reclasser_en_dernier(conn, membre["id"], tontine_id)
        conn.commit()                          # libère le verrou d'ordre dans tous les cas
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error(f"❌ reclassement du fraudeur {membre['id']} : {e}")
        return None
    if not r.get("ok"):
        return None
    log_audit("FRAUDE_RECU_AUTRUI_RECLASSE",
              f"Membre:{membre['id']} | {preuve} | position {r['position_avant']}→{r['position_apres']} "
              f"| bouffage {r['date_apres']}", wa)
    lang = langue_ou_fr(wa, conn)
    nouvelle = f"{r['date_apres']:%d/%m}" if r.get("date_apres") else _t("recu.date_a_confirmer", lang)
    if preuve_txt:
        wa_prive(wa, _t("recu.refuse_preuve", lang, date=nouvelle, preuve=preuve_txt,
                        date_orig=date_orig.replace(" à ", " at ") if lang == "en" else date_orig))
    else:
        wa_prive(wa, _t("recu.refuse", lang, date=nouvelle))
    t = fetchone(conn, "SELECT nom FROM tontines WHERE id=%s", (tontine_id,))
    admin = fetchone(conn, "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1", (tontine_id,))
    if admin:
        wa_prive(admin["whatsapp"],
            f"🚨 *REÇU D'UN AUTRE MEMBRE, {(t or {}).get('nom', '')}*\n\n"
            f"Membre : *{membre['nom_complet']}*\n"
            f"{preuve}.\n"
            + (f"\n*Preuve :*\n{preuve_txt}\n\n" if preuve_txt else "")
            + f"Son tour passe en fin de liste : position {r['position_avant']} → {r['position_apres']}, "
            f"nouvelle date *{nouvelle}*. Les membres qui le suivaient avancent d'un tour.\n\n"
            f"_Katechon OS, BADF Ltd_")
    return r


def _date_txt(d) -> str:
    return f"{d:%d/%m à %H:%M}" if d else "?"


def _preuve_fausse_capture(sha_envoye: str, original: dict, dh_envoye: str = "", ref: str = "") -> str:
    """Les lignes de preuve, lisibles par tous : empreintes SHA-256 (16 premiers caractères),
    empreintes visuelles et bits différents, ou référence de transaction déjà utilisée."""
    lignes = []
    if ref:
        lignes.append(f"Référence de transaction : `{ref}`, déjà utilisée le {_date_txt(original.get('created_at'))}.")
    elif original.get("hash") == sha_envoye:
        lignes.append(f"Empreinte SHA-256 : identique à la capture du {_date_txt(original.get('created_at'))} : "
                      f"`{sha_envoye[:16]}…`")
    else:
        lignes.append(f"Empreinte SHA-256 de la capture originale : `{(original.get('hash') or '')[:16]}…`")
    if ref or original.get("hash") != sha_envoye:
        lignes.append(f"Empreinte SHA-256 de la capture envoyée : `{sha_envoye[:16]}…`")
    if not ref and original.get("hash") != sha_envoye and original.get("dhash") and dh_envoye:
        d = si.hamming(int(original["dhash"], 16), int(dh_envoye, 16))
        pl = "s" if d > 1 else ""
        lignes.append(f"Empreinte visuelle : `{original['dhash']}` contre `{dh_envoye}`, "
                      f"{d} bit{pl} différent{pl} sur 64.")
    return "\n".join(lignes)


def _ressemblance_admin(conn, proche: dict, sha_envoye: str, dh_envoye: str) -> str:
    """Pour l'admin seulement : la capture d'un autre membre à laquelle celle-ci ressemble,
    avec les empreintes. Jamais dans le groupe : deux vrais reçus du même opérateur peuvent
    avoir la même empreinte visuelle, ce n'est pas une preuve (paiement.py)."""
    victime = fetchone(conn, "SELECT nom_complet FROM membres WHERE id=%s", (proche.get("membre_id"),))
    return (f"🔎 Ressemble à la capture envoyée par *{(victime or {}).get('nom_complet', '?')}* "
            f"le {_date_txt(proche.get('created_at'))}.\n"
            f"{_preuve_fausse_capture(sha_envoye, proche, dh_envoye)}\n"
            f"Deux vrais reçus du même opérateur peuvent se ressembler : ce n'est pas une preuve à elle seule.\n\n")


def _fausse_capture(conn, membre: dict, tontine_id: int, wa: str, original: dict,
                    sha_envoye: str, dh_envoye: str = "", ref: str = ""):
    """Preuve dure qu'une capture reprend le reçu d'un AUTRE membre (mêmes octets ou même
    référence de transaction ; jamais la seule ressemblance visuelle) : fin de liste, et la preuve
    au membre, à l'admin (avec le nom de la victime) et au groupe (sans ce nom).
    La fraude est comptée par l'appelant, comme avant."""
    victime = fetchone(conn, "SELECT nom_complet FROM membres WHERE id=%s", (original.get("membre_id"),))
    nom_victime = (victime or {}).get("nom_complet") or "un autre membre"
    date_orig = _date_txt(original.get("created_at"))
    preuve_txt = _preuve_fausse_capture(sha_envoye, original, dh_envoye, ref)
    motif = (f"Référence de transaction {ref} déjà utilisée par *{nom_victime}* le {date_orig}" if ref
             else f"Capture d'écran déjà envoyée par *{nom_victime}* le {date_orig}")
    r = _reclasser_fraudeur(conn, membre, tontine_id, wa, motif, preuve_txt=preuve_txt, date_orig=date_orig)
    t = fetchone(conn, "SELECT nom, whatsapp_groupe FROM tontines WHERE id=%s", (tontine_id,)) or {}
    if not r:
        lang = langue_ou_fr(wa, conn)
        wa_prive(wa, _t("recu.fausse_capture", lang, preuve=preuve_txt,
                        date_orig=date_orig.replace(" à ", " at ") if lang == "en" else date_orig))
        admin = fetchone(conn, "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1", (tontine_id,))
        if admin:
            wa_prive(admin["whatsapp"],
                f"🚨 *FAUSSE CAPTURE DANS {t.get('nom', '')}*\n\n"
                f"Membre : *{membre['nom_complet']}*\n"
                f"{motif}.\n\n*Preuve :*\n{preuve_txt}\n\n"
                f"Capture refusée. Son tour ne bouge pas (déjà servi ou hors liste).\n\n"
                f"_Katechon OS, BADF Ltd_")
    if t.get("whatsapp_groupe"):
        wa_groupe(t["whatsapp_groupe"],
            f"🚨 *FAUSSE CAPTURE DANS {t.get('nom', '')}*\n\n"
            f"La capture envoyée par *{membre['nom_complet']}* le {_date_txt(datetime.now())} "
            f"reprend un reçu déjà envoyé par un autre membre le {date_orig}.\n\n"
            f"*Preuve :*\n{preuve_txt}\n\n"
            f"Capture refusée.{' Son tour passe en fin de liste.' if r else ''}\n\n"
            f"_Katechon OS, BADF Ltd_")
    log_audit("FAUSSE_CAPTURE_ANNONCEE",
              f"Membre:{membre['id']} | {motif.replace('*', '')} | Sha:{sha_envoye[:16]}", wa)
    return r


# Reçus enregistrés par membre et par jour au-delà desquels une capture est refusée.
MAX_CAPTURES_JOUR = 3


def _traiter_screenshot_cotisation_bytes(wa: str, image_bytes: bytes,
                                          caption: str, group_id: str = "", reprise: bool = False):
    """
    Reçoit les bytes de l'image téléchargés depuis Green API.
    Hash SHA-256 anti-recyclage + enregistrement cotisation.
    `reprise` : relance d'un reçu journalisé. Si ce membre a déjà une cotisation pour
    cette même image, le premier passage l'a enregistrée avant de s'interrompre :
    rien n'est refait, et ce n'est jamais compté comme un recyclage.
    Une erreur passagère de la base remonte (le reçu journalisé sera relancé).
    """
    conn   = get_conn()
    try:
        membre = fetchone(conn,
            "SELECT id, nom_complet, statut_global FROM membres WHERE whatsapp=%s", (wa,))

        if not membre:
            wa_prive(wa, _t("recu.non_inscrit", langue_ou_fr(wa, conn)))
            return

        if membre["statut_global"] in ("Suspendu_global", "Banni"):
            lang = langue_ou_fr(wa, conn)
            wa_prive(wa, _t("recu.compte_statut", lang, statut=libelle("statut", membre["statut_global"], lang)))
            return

        # Anti-recyclage SHA-256 — avant le lookup adhesion (sécurité couche 1)
        img_hash = hash_screenshot(image_bytes)
        if reprise and fetchone(conn, """SELECT 1 AS x FROM cotisations_manuelles
                                         WHERE membre_id=%s AND screenshot_hash=%s""",
                                (membre["id"], img_hash)):
            log.info(f"Reçu repris déjà enregistré : membre {membre['id']}")
            return "deja_enregistre"
        # Son propre reçu, encore en attente ou validé aujourd'hui, renvoyé (le bot n'a pas
        # répondu, l'admin a demandé de renvoyer) : une réponse claire, jamais une fraude.
        propre = fetchone(conn, """SELECT statut, montant_declare,
                                          date_soumission::date = CURRENT_DATE AS du_jour
                                   FROM cotisations_manuelles
                                   WHERE membre_id=%s AND screenshot_hash=%s
                                   ORDER BY id DESC LIMIT 1""", (membre["id"], img_hash))
        if propre and (propre["statut"] == "En_attente" or (propre["statut"] == "Confirme" and propre["du_jour"])):
            log_audit("RECU_RENVOYE",
                      f"Membre:{membre['id']} Hash:{img_hash[:16]} ({propre['statut']}) — renvoi de son propre reçu", wa)
            cle = "recu.deja_recu" if propre["statut"] == "En_attente" else "recu.deja_valide"
            wa_prive(wa, _t(cle, langue_ou_fr(wa, conn), montant=propre["montant_declare"] or 0))
            return
        if screenshot_deja_utilise(conn, img_hash):
            log_audit("SCREENSHOT_RECYCLE",
                      f"Membre:{membre['id']} Hash:{img_hash[:16]}", wa)
            incrementer_tentatives_fraude(membre["id"], "Screenshot recyclé")
            # Le reçu d'un AUTRE membre : fraude quasi certaine → fin de liste.
            # Son propre reçu renvoyé n'est jamais une raison de le déplacer.
            proprio = fetchone(conn, """SELECT hash, dhash, membre_id, created_at
                                        FROM screenshots_hash WHERE hash=%s""", (img_hash,))
            if proprio and proprio["membre_id"] and proprio["membre_id"] != membre["id"]:
                tid_fraude = _tontine_du_message(conn, membre["id"], group_id)
                if tid_fraude:
                    _fausse_capture(conn, membre, tid_fraude, wa, proprio, img_hash)
            return

        # Couche 2 — perceptual hash (dHash), signal SOUPLE : détecte le recyclage
        # 1px/re-compression que le byte-hash laisse passer. Ne bloque jamais seul.
        dh       = si.dhash(image_bytes)
        dh_hex   = "" if dh is None else format(dh, "016x")
        near_dup = screenshot_near_duplicate(conn, membre["id"], dh)
        ref_norm = ""   # référence de transaction normalisée (renseignée par l'OCR)

        # Récupérer l'adhesion avec nombre_places
        if group_id:
            adhesion = fetchone(conn, """
                SELECT a.tontine_id, a.nombre_places, t.nom, t.montant_place
                FROM adhesions a
                JOIN tontines t ON t.id = a.tontine_id
                WHERE a.membre_id=%s AND a.statut='Actif' AND t.statut='Active'
                  AND t.whatsapp_groupe=%s
                LIMIT 1
            """, (membre["id"], group_id))
        else:
            adhesion = fetchone(conn, """
                SELECT a.tontine_id, a.nombre_places, t.nom, t.montant_place
                FROM adhesions a
                JOIN tontines t ON t.id = a.tontine_id
                WHERE a.membre_id=%s AND a.statut='Actif' AND t.statut='Active'
                LIMIT 1
            """, (membre["id"],))

        if not adhesion:
            if group_id:
                wa_prive(wa, _t("recu.non_configuree", langue_ou_fr(wa, conn)))
            return

        # Plafond du jour : au-delà de MAX_CAPTURES_JOUR reçus enregistrés aujourd'hui,
        # la capture est refusée sans rien enregistrer et sans alerter l'admin, pour
        # qu'un membre ne puisse pas l'inonder. Ce n'est jamais une fraude comptée.
        nb_du_jour = fetchone(conn, """
            SELECT COUNT(*) n FROM cotisations_manuelles
            WHERE membre_id=%s AND tontine_id=%s
              AND date_soumission::date = CURRENT_DATE
        """, (membre["id"], adhesion["tontine_id"]))["n"]
        if nb_du_jour >= MAX_CAPTURES_JOUR:
            log_audit("SCREENSHOT_LIMITE_JOUR",
                      f"Membre:{membre['id']} | capture refusée, {nb_du_jour} déjà enregistrées aujourd'hui", wa)
            wa_prive(wa, _t("recu.trop_de_captures", langue_ou_fr(wa, conn),
                            nom=adhesion["nom"], nb=nb_du_jour))
            return

        # Capture visuellement identique à celle d'un AUTRE membre de la tontine : preuve
        # dure seulement avec un reçu de plus de 24 h (plus bas), sinon alerte admin.
        proche_autre = capture_proche_autre_membre(conn, adhesion["tontine_id"], membre["id"], dh)

        # Calcul du montant attendu selon les places
        nb_places       = adhesion["nombre_places"] or 1
        montant_attendu = adhesion["montant_place"] * nb_places
        periodes        = 1          # > 1 : avance lue sur le reçu (multiple exact de la mise)

        # Signal SOUPLE near-dup (dHash) → alerte admin, jamais un blocage auto
        # (deux reçus MoMo distincts partagent le même template).
        if near_dup:
            log_audit("SCREENSHOT_NEAR_DUP",
                      f"Membre:{membre['id']} dHash proche d'un screenshot antérieur", wa)
            admin_nd = fetchone(conn,
                "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                (adhesion["tontine_id"],))
            if admin_nd:
                wa_prive(admin_nd["whatsapp"],
                    f"⚠️ *SCREENSHOT QUASI-IDENTIQUE, {adhesion['nom']}*\n\n"
                    f"Membre : *{membre['nom_complet']}*\n"
                    f"L'image ressemble fortement à un reçu déjà soumis "
                    f"(possible re-compression d'un ancien). Vérifiez la référence "
                    f"de transaction avant de confirmer.\n\n"
                    f"_Katechon OS, BADF Ltd_")

        # ── Lecture automatique du screenshot (OCR local Tesseract) ───────────
        lecture = lire_screenshot_mobile_money(image_bytes)
        fraude_visuelle = False

        if lecture.get("ok"):
            montant_lu  = lecture.get("montant")
            confiance   = lecture.get("confiance", "faible")
            operateur   = lecture.get("operateur", "Inconnu")
            ref_lu      = lecture.get("reference", "")
            ref_norm    = si.normaliser_reference(ref_lu)

            # Couche 3 (FORTE) — la référence de transaction est unique par paiement
            # réel : insensible au 1px/re-encodage qui défait le byte-hash. Blocage dur.
            if ref_norm and reference_deja_utilisee(conn, adhesion["tontine_id"], ref_norm):
                log_audit("SCREENSHOT_RECYCLE",
                          f"Membre:{membre['id']} Ref:{ref_norm} — transaction déjà utilisée", wa)
                incrementer_tentatives_fraude(membre["id"],
                                              f"Référence transaction recyclée: {ref_norm}")
                admin_r = fetchone(conn,
                    "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                    (adhesion["tontine_id"],))
                if admin_r:
                    wa_prive(admin_r["whatsapp"],
                        f"🚨 *RECYCLAGE BLOQUÉ, {adhesion['nom']}*\n\n"
                        f"Membre : *{membre['nom_complet']}*\n"
                        f"Référence de transaction *{ref_norm}* déjà utilisée : "
                        f"reçu recyclé rejeté automatiquement.\n\n"
                        f"_Katechon OS, BADF Ltd_")
                proprio = fetchone(conn, """SELECT membre_id, created_at FROM references_transaction
                                            WHERE tontine_id=%s AND reference_norm=%s""",
                                   (adhesion["tontine_id"], ref_norm))
                if proprio and proprio["membre_id"] and proprio["membre_id"] != membre["id"]:
                    _fausse_capture(conn, membre, adhesion["tontine_id"], wa, proprio, img_hash, ref=ref_norm)
                return

            # Règle v9.18 (DELAI_SCREENSHOT_HEURES = 24, « plus vieux que 24h → rejeté ») :
            # un reçu daté de plus de 24 h, ou à venir, est refusé sans rien enregistrer
            # (ni empreinte, ni référence, ni cotisation). Date illisible : l'admin vérifie.
            verdict = si.verdict_date_recu(lecture, datetime.now())
            if verdict:
                genre, date_txt = verdict
                lang_r = langue_ou_fr(wa, conn)
                wa_prive(wa, _t("recu.trop_ancien" if genre == "ancien" else "recu.date_future", lang_r,
                                date=date_txt.replace(" à ", " at ") if lang_r == "en" else date_txt))
                admin_d = fetchone(conn,
                    "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                    (adhesion["tontine_id"],))
                if admin_d:
                    wa_prive(admin_d["whatsapp"],
                        f"🚨 *REÇU {'TROP ANCIEN' if genre == 'ancien' else 'DATÉ DANS LE FUTUR'}, {adhesion['nom']}*\n\n"
                        f"Membre : *{membre['nom_complet']}*\n"
                        f"Daté du : *{date_txt}*\n"
                        f"Refusé automatiquement : rien n'est enregistré.\n\n"
                        + (_ressemblance_admin(conn, proche_autre, img_hash, dh_hex) if proche_autre else "")
                        + "_Katechon OS, BADF Ltd_")
                log_audit("RECU_TROP_ANCIEN" if genre == "ancien" else "RECU_DATE_FUTURE",
                          f"Membre:{membre['id']} Date:{date_txt}"
                          + (f" | dHash à {proche_autre['distance']} bits de la capture #{proche_autre['id']} "
                             f"du membre {proche_autre['membre_id']}" if proche_autre else ""), wa)
                return

            # Vérification montant : comparaison avec montant attendu
            if montant_lu and montant_attendu and est_avance(montant_lu, montant_attendu) \
                    and montant_lu > montant_attendu:
                # Multiple exact de la mise : une avance de plusieurs périodes (menu
                # « Payer d'avance »), enregistrée entière, jamais une fraude.
                periodes = montant_lu // montant_attendu
            elif montant_lu and montant_attendu:
                ecart = abs(montant_lu - montant_attendu)
                ecart_pct = ecart / montant_attendu * 100

                if ecart_pct > 10:
                    # Montant ne correspond pas : un soupçon, jamais une fraude comptée.
                    # Une erreur de lecture OCR ou un paiement partiel ne doit pas mener
                    # au bannissement automatique ; l'admin vérifie et décide (OUI / NON).
                    fraude_visuelle = True
                    admin_alerte = fetchone(conn,
                        "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                        (adhesion["tontine_id"],))
                    if admin_alerte:
                        wa_prive(admin_alerte["whatsapp"],
                            f"🚨 *ALERTE MONTANT SUSPECT, {adhesion['nom']}*\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"Membre    : *{membre['nom_complet']}*\n"
                            f"Lu sur image : *{montant_lu:,} FCFA* ({operateur})\n"
                            f"Attendu      : *{montant_attendu:,} FCFA*\n"
                            f"Écart        : *{ecart_pct:.0f}%*\n\n"
                            f"⚠️ Le montant du screenshot ne correspond pas.\n"
                            f"Vérifiez avant de confirmer : le screenshot a peut-être été modifié.\n\n"
                            f"_Katechon OS, BADF Ltd_"
                        )
                    log_audit("MONTANT_SUSPECT",
                              f"Membre:{membre['id']} Lu:{montant_lu} Attendu:{montant_attendu}",
                              wa)

            # Confiance faible → alerte admin
            if confiance == "faible" and not fraude_visuelle:
                admin_alerte = fetchone(conn,
                    "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                    (adhesion["tontine_id"],))
                if admin_alerte:
                    wa_prive(admin_alerte["whatsapp"],
                        f"⚠️ *SCREENSHOT DOUTEUX, {adhesion['nom']}*\n\n"
                        f"Membre : *{membre['nom_complet']}*\n"
                        f"L'image soumise est *floue ou tronquée*.\n"
                        f"Vérifiez attentivement avant de confirmer.\n\n"
                        f"_Katechon OS, BADF Ltd_"
                    )
                log_audit("SCREENSHOT_DOUTEUX",
                          f"Membre:{membre['id']} Confiance:{confiance}", wa)
        else:
            # OCR a échoué entièrement → on demande à l'admin de confirmer le montant
            operateur = "Inconnu"
            ref_lu    = ""
            # Alerter l'admin pour confirmation manuelle du montant
            admin_alerte = fetchone(conn,
                "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                (adhesion["tontine_id"],))
            if admin_alerte:
                wa_prive(admin_alerte["whatsapp"],
                    f"📸 *SCREENSHOT REÇU : confirmation manuelle*\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Tontine    : *{adhesion['nom']}*\n"
                    f"Membre     : *{membre['nom_complet']}*\n"
                    f"Montant attendu : *{montant_attendu:,} FCFA*\n\n"
                    f"⚠️ Le bot n'a pas pu lire automatiquement ce reçu.\n"
                    f"Vérifiez sur votre téléphone que vous avez bien reçu le paiement, "
                    f"puis traitez via le menu admin :\n\n"
                    f"  1. Tapez *admin {adhesion['nom']}*\n"
                    f"  2. Tapez *15* (✅ À valider)\n"
                    f"  3. Répondez *OUI* si reçu, *NON [raison]* sinon\n\n"
                    f"_Katechon OS, BADF Ltd_"
                )
            log_audit("OCR_ECHEC_MANUAL",
                      f"Membre:{membre['id']} Tontine:{adhesion['tontine_id']}", wa)

        if proche_autre:
            log_audit("SCREENSHOT_NEAR_DUP_AUTRUI",
                      f"Membre:{membre['id']} dHash à {proche_autre['distance']} bits de la capture "
                      f"#{proche_autre['id']} du membre {proche_autre['membre_id']}", wa)
            admin_pa = fetchone(conn,
                "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                (adhesion["tontine_id"],))
            if admin_pa:
                wa_prive(admin_pa["whatsapp"],
                    f"⚠️ *SCREENSHOT QUASI-IDENTIQUE À CELUI D'UN AUTRE MEMBRE, {adhesion['nom']}*\n\n"
                    f"Membre : *{membre['nom_complet']}*\n"
                    + _ressemblance_admin(conn, proche_autre, img_hash, dh_hex)
                    + "Vérifiez la référence et le montant sur votre téléphone avant de confirmer.\n\n"
                    "_Katechon OS, BADF Ltd_")

        # ── Limite : 1 screenshot par membre par période ─────────────────────
        # Détecte les soumissions multiples le même jour (Photoshop suspect)
        nb_aujourd_hui = fetchone(conn, """
            SELECT COUNT(*) n FROM cotisations_manuelles
            WHERE membre_id=%s AND tontine_id=%s
              AND date_soumission::date = CURRENT_DATE
        """, (membre["id"], adhesion["tontine_id"]))["n"]

        if nb_aujourd_hui >= 1:
            # Déjà soumis aujourd'hui : un soupçon, jamais une fraude comptée (capture
            # plus nette renvoyée, autre période payée). L'admin est alerté et décide.
            # Alerte immédiate à l'admin
            admin_alerte = fetchone(conn,
                "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
                (adhesion["tontine_id"],))
            if admin_alerte:
                wa_prive(admin_alerte["whatsapp"],
                    f"⚠️ *ALERTE FRAUDE POSSIBLE, {adhesion['nom']}*\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"*{membre['nom_complet']}* vient de soumettre un *{nb_aujourd_hui+1}ème screenshot "
                    f"aujourd'hui*.\n\n"
                    f"Ses soumissions du jour :\n"
                    f"  Déjà soumis  : *{nb_aujourd_hui}* screenshot(s)\n"
                    f"  Nouveau      : *1* (en attente)\n\n"
                    f"⚠️ Vérifiez attentivement avant de confirmer.\n"
                    f"Un screenshot modifié (Photoshop) peut ressembler à un vrai.\n\n"
                    f"_Katechon OS, BADF Ltd_"
                )
            log_audit("SCREENSHOT_MULTIPLE",
                      f"Membre:{membre['id']} | {nb_aujourd_hui+1}ème soumission aujourd'hui", wa)

            # Ne pas bloquer — l'admin décide — mais informer le membre
            wa_prive(wa, _t("recu.deuxieme", langue_ou_fr(wa, conn), nom=adhesion["nom"]))

        # Récupérer l'admin
        admin = fetchone(conn,
            "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s LIMIT 1",
            (adhesion["tontine_id"],))
        admin_wa = admin["whatsapp"] if admin else OWNER_WA

        # Enregistrer la cotisation avec le bon montant
        try:
            cotis_id = enregistrer_cotisation_manuelle(
                conn,
                membre_id       = membre["id"],
                tontine_id      = adhesion["tontine_id"],
                montant         = montant_attendu * periodes,
                screenshot_hash = img_hash,
                admin_wa        = admin_wa,
                dhash_hex       = dh_hex,
                ref_norm        = ref_norm,
            )
        except ERREURS_TRANSITOIRES:
            raise                            # base indisponible : reçu relancé, pas refusé
        except Exception as e:
            log.error(f"❌ enregistrer_cotisation_manuelle échec pour {wa}: {e}")
            signaler_erreur(e, "enregistrer_cotisation_manuelle", financier=True,
                            contexte={"membre_id": membre["id"], "tontine_id": adhesion["tontine_id"],
                                      "montant": montant_attendu, "screenshot_hash": img_hash,
                                      "ref_norm": ref_norm})
            wa_prive(wa, _t("recu.erreur", langue_ou_fr(wa, conn), nom=adhesion["nom"]))
            return


        # Message places multiples si applicable
        lang = langue_ou_fr(wa, conn)
        places_info = ""
        if nb_places > 1:
            places_info = _t("recu.places", lang, nb=nb_places, mise=adhesion["montant_place"],
                             total=montant_attendu)
        if periodes > 1:
            places_info += _t("recu.avance", lang, n=periodes)

        # Accusé au membre : le montant LU sur le reçu, jamais l'attendu présenté comme lu.
        # (Ce qui est enregistré reste l'attendu, comme en v9.18 : l'admin confirme après
        # avoir vérifié l'argent sur son téléphone.)
        lu_sur_recu = lecture.get("montant") if lecture.get("ok") else None
        total = montant_attendu * periodes
        if not lu_sur_recu:
            accuse = _t("recu.enregistre_non_lu", lang, nom=adhesion["nom"], membre=membre["nom_complet"],
                        places=places_info, attendu=total)
        elif lu_sur_recu != total:
            accuse = _t("recu.enregistre_ecart", lang, nom=adhesion["nom"], membre=membre["nom_complet"],
                        places=places_info, lu=lu_sur_recu, attendu=total)
        else:
            accuse = _t("recu.enregistre", lang, nom=adhesion["nom"], membre=membre["nom_complet"],
                        places=places_info, montant=total)
        wa_prive(wa, accuse)

        # Notifier l'admin
        places_txt  = f" ({nb_places} places)" if nb_places > 1 else ""
        vision_txt  = ""
        if lecture.get("ok") and lecture.get("montant"):
            vision_txt = (
                f"📱 Lu sur image : *{lecture['montant']:,} FCFA* "
                f"({lecture.get('operateur','?')}) "
                f", confiance *{lecture.get('confiance','?')}*\n"
            )
        else:
            vision_txt = "📱 Montant non lu sur l'image : vérifiez-le sur votre téléphone.\n"
        alerte_txt = "🚨 *MONTANT SUSPECT : vérifiez avant de confirmer*\n\n" if fraude_visuelle else ""
        # Date du paiement illisible (ni référence datée ni date OCR) : l'admin vérifie.
        date_txt_admin = ("" if si.dates_du_recu(lecture if lecture.get("ok") else {})
                          else "📅 Date du reçu non lue : vérifiez qu'il est du jour.\n")

        wa_prive(admin_wa,
            f"🔔 *COTISATION, {adhesion['nom']}*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{alerte_txt}"
            f"Membre  : *{membre['nom_complet']}*{places_txt}\n"
            f"Attendu : *{montant_attendu:,} FCFA*\n"
            + (f"📅 *{periodes} périodes* payées d'un coup = *{montant_attendu * periodes:,} FCFA*\n"
               f"⚠️ Vérifiez que *{montant_attendu * periodes:,} FCFA* sont bien arrivés avant de confirmer.\n"
               if periodes > 1 else "")
            + f"{vision_txt}"
            + f"{date_txt_admin}"
            f"Réf     : *#{cotis_id}*\n\n"
            f"Menu admin → option *15* pour confirmer.\n\n"
            f"_Katechon OS, BADF Ltd_"
        )
        log_audit("SCREENSHOT_RECU",
                  f"Membre:{membre['id']} Places:{nb_places} "
                  f"Montant:{montant_attendu} Cotis#{cotis_id}", wa)
    finally:
        release_conn(conn)


def register_webhook(app) -> None:
    """Enregistre les deux routes /webhook/whatsapp sur l'app Flask du bot.

    Mêmes règles et mêmes noms d'endpoint que les anciens @app.route du bot ;
    appelé une fois, à l'endroit où ces décorateurs s'exécutaient.
    """
    app.add_url_rule("/webhook/whatsapp", "webhook_whatsapp_verify",
                     webhook_whatsapp_verify, methods=["GET"])
    app.add_url_rule("/webhook/whatsapp", "webhook_whatsapp_greenapi",
                     webhook_whatsapp_greenapi, methods=["POST"])
