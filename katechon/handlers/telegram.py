"""
Webhook Telegram : POST /webhook/telegram.

Même chaîne de défense que le webhook WhatsApp : drapeau (404 sans
KATECHON_TELEGRAM=1), secret partagé dans l'en-tête
X-Telegram-Bot-Api-Secret-Token comparé en temps constant (503 sans secret
configuré, 403 s'il est faux), anti-rejeu sur update_id, rate limit par
identifiant. Chaque message devient un MessageEntrant routé par
katechon.handlers.webhook.traiter_message, comme un message WhatsApp.

Deux parcours sont propres à Telegram :
  - /start <code> : inscription par lien d'invitation. Le membre est créé,
    mais n'entre dans le calendrier de bouffage qu'après avoir donné un numéro
    Mobile Money valide avec son opérateur (règle : aucun bouffage ne doit
    bloquer faute de numéro de retrait) ;
  - my_chat_member : le bot ajouté à un groupe relie ce groupe à la tontine
    du même nom.
"""
import logging
import os
import re
import threading
import time as time_module

from flask import jsonify, request

from katechon.core.audit import log_audit
from katechon.core.db import fetchone, get_conn, q, release_conn
from katechon.core.etat import _msg_executor, rate_limit_ok
from katechon.core.langue import definir_langue, langue_de, langue_ou_fr, lire_choix_langue
from katechon.messaging.i18n import t
from katechon.core.socle import (_replay_guard, est_owner, est_telegram, inscrire_dans_tontine,
                                 lire_numero_momo, normaliser_numero)
from katechon.handlers.groupe import _envoyer_config_dm_admins, _est_nom_valide
from katechon.handlers.webhook import traiter_message
from katechon.messaging.canal import MessageEntrant
from katechon.messaging.telegram import VALEUR_BOUTON, lire_code, repondre_bouton, telecharger
from katechon.messaging.whatsapp import _wa_send_group_chatid, wa_owner, wa_prive
from katechon.security import webhook_security as ws

__all__ = ["webhook_telegram", "register_telegram"]

log = logging.getLogger("BarackCorp")

DELAI_NUMERO = 3600          # s : au-delà, le lien doit être recliqué
_attente_momo = {}           # tg:<id> → {"tontine_id": int, "ts": float, "propose": (numéro, opérateur)}
_verrous = {}                # tg:<id> → Lock : une seule étape d'inscription à la fois par membre
_verrous_lock = threading.Lock()


def _verrou_de(wa: str) -> threading.Lock:
    with _verrous_lock:
        return _verrous.setdefault(wa, threading.Lock())


def _purger_attentes():
    """Oublie les attentes expirées (et leurs verrous) : la mémoire reste bornée."""
    limite = time_module.time() - DELAI_NUMERO
    for wa in [w for w, a in list(_attente_momo.items()) if a["ts"] < limite]:
        _attente_momo.pop(wa, None)
        with _verrous_lock:
            _verrous.pop(wa, None)

MSG_NUMERO = t("tg.numero", "fr")


def _demarrer(wa: str, code: str, prenom: str):
    tid = lire_code(code)
    lang = langue_ou_fr(wa)
    conn = get_conn()
    try:
        tontine = fetchone(conn, "SELECT id, nom, statut FROM tontines WHERE id=%s", (tid,)) if tid else None
        if not tontine or tontine.get("statut") != "Active":
            wa_prive(wa, t("tg.lien_invalide", lang))
            return
        nom = prenom.strip() if _est_nom_valide(prenom or "") else f"Membre_{wa[-4:]}"
        q(conn, """INSERT INTO membres (nom_complet, kyc_hash, whatsapp, adhesion_payee, statut_global, kyc_etape)
                   VALUES (%s, md5(%s), %s, 1, 'Actif', 0) ON CONFLICT (whatsapp) DO NOTHING""",
          (nom, f"TG{wa}", wa))
        conn.commit()
        membre = fetchone(conn, "SELECT id, blackliste, numero_momo FROM membres WHERE whatsapp=%s", (wa,))
    finally:
        release_conn(conn)
    if not membre or membre.get("blackliste"):
        wa_prive(wa, t("tg.inscription_impossible", lang))
        return
    log_audit("TELEGRAM_INVITATION", f"Membre#{membre['id']} → Tontine#{tid}", wa)
    if langue_de(wa) is None:
        # Nouveau membre : il choisit sa langue avant tout le reste.
        _purger_attentes()
        _attente_momo[wa] = {"tontine_id": tid, "ts": time_module.time(), "langue": True,
                             "deja_momo": bool(membre.get("numero_momo")), "nom": tontine["nom"]}
        wa_prive(wa, t("langue.choix"))
        return
    if membre.get("numero_momo"):
        _inscrire(wa, membre["id"], tontine)
        return
    _purger_attentes()
    _attente_momo[wa] = {"tontine_id": tid, "ts": time_module.time()}
    wa_prive(wa, t("tg.bienvenue", lang, nom=tontine["nom"]))


def _recevoir_langue(wa: str, texte: str, attente: dict):
    """Réponse à « 1 Français / 2 English » pendant l'inscription Telegram."""
    choix = lire_choix_langue(texte)
    if not choix:
        wa_prive(wa, t("langue.choix"))
        return
    definir_langue(wa, choix)
    attente.pop("langue", None)
    attente["ts"] = time_module.time()
    if not attente.pop("deja_momo", False):
        wa_prive(wa, t("tg.bienvenue", choix, nom=attente.get("nom", "")))
        return
    _attente_momo.pop(wa, None)
    conn = get_conn()
    try:
        membre  = fetchone(conn, "SELECT id FROM membres WHERE whatsapp=%s", (wa,))
        tontine = fetchone(conn, "SELECT id, nom, statut FROM tontines WHERE id=%s", (attente["tontine_id"],))
    finally:
        release_conn(conn)
    if not membre:
        wa_prive(wa, t("tg.compte_introuvable", choix))
    elif not tontine or tontine.get("statut") != "Active":
        wa_prive(wa, t("tg.lien_invalide", choix))
    else:
        _inscrire(wa, membre["id"], tontine)


def _attente_valide(wa: str):
    """L'attente du numéro de wa, ou None (et l'entrée est oubliée) si elle a expiré."""
    attente = _attente_momo.get(wa)
    if attente and time_module.time() - attente["ts"] > DELAI_NUMERO:
        _attente_momo.pop(wa, None)
        return None
    return attente


def _recevoir_numero(wa: str, texte: str):
    lang = langue_ou_fr(wa)
    attente = _attente_valide(wa)
    if not attente:
        wa_prive(wa, t("tg.delai", lang))
        return
    if attente.get("langue"):
        _recevoir_langue(wa, texte, attente)
        return
    propose = attente.get("propose")
    if propose:
        if (texte or "").strip().upper() not in ("OUI", "YES"):
            attente.pop("propose", None)
            wa_prive(wa, t("tg.recommence", lang))
            return
        numero, operateur = propose
    else:
        lu = lire_numero_momo(texte)
        if not lu:
            wa_prive(wa, t("tg.illisible", lang))
            return
        attente["propose"] = lu
        nom_op = "MTN" if lu[1] == "cm.mtn" else "Orange"
        wa_prive(wa, t("tg.propose", lang, numero=lu[0], operateur=nom_op))
        return

    conn = get_conn()
    try:
        membre  = fetchone(conn, "SELECT id FROM membres WHERE whatsapp=%s", (wa,))
        tontine = fetchone(conn, "SELECT id, nom, statut FROM tontines WHERE id=%s", (attente["tontine_id"],))
        if membre:
            q(conn, "UPDATE membres SET numero_momo=%s, operateur_momo=%s WHERE id=%s",
              (numero, operateur, membre["id"]))
            conn.commit()
    finally:
        release_conn(conn)
    _attente_momo.pop(wa, None)
    if not membre:
        wa_prive(wa, t("tg.compte_introuvable", lang))
        return
    log_audit("TELEGRAM_NUMERO_MOMO", f"Membre#{membre['id']} | {numero} ({operateur})", wa)
    if not tontine or tontine.get("statut") != "Active":
        wa_prive(wa, t("tg.tontine_fermee", lang))
        return
    _inscrire(wa, membre["id"], tontine)


def _inscrire(wa: str, membre_id: int, tontine: dict):
    try:
        inscrire_dans_tontine(membre_id, tontine["id"], 1)
    except ValueError as e:
        wa_prive(wa, f"❌ {e}")
        return
    wa_prive(wa, t("tg.inscrit", langue_ou_fr(wa), nom=tontine["nom"]))


def _bot_ajoute_groupe(evenement: dict):
    chat = evenement.get("chat") or {}
    nouveau = evenement.get("new_chat_member") or {}
    if chat.get("type") not in ("group", "supergroup") or nouveau.get("status") not in ("member", "administrator"):
        return
    # Un vrai ajout vient d'un ancien statut absent, « left » ou « kicked ». Une
    # promotion en administrateur (member → administrator) n'est pas un ajout.
    vrai_ajout = (evenement.get("old_chat_member") or {}).get("status") in (None, "left", "kicked")
    group_id = normaliser_numero(f"tg:{chat.get('id')}")
    titre = (chat.get("title") or "").strip()
    if not est_telegram(group_id) or not titre:
        return
    par = normaliser_numero(f"tg:{(evenement.get('from') or {}).get('id', '')}")
    conn = get_conn()
    try:
        # Groupe déjà relié à une tontine : rien à refaire (une nouvelle configuration
        # écraserait la tontine existante par son ON CONFLICT).
        deja_relie = fetchone(conn, "SELECT id FROM tontines WHERE whatsapp_groupe=%s", (group_id,))
        tontine = None if deja_relie else fetchone(conn, """SELECT id FROM tontines
                                    WHERE nom=%s AND (whatsapp_groupe IS NULL OR whatsapp_groupe='')""", (titre,))
        autorise = tontine and est_telegram(par) and (est_owner(par) or fetchone(conn,
            "SELECT 1 AS x FROM admins_groupe WHERE tontine_id=%s AND whatsapp=%s", (tontine["id"], par)))
        if autorise:
            q(conn, "UPDATE tontines SET whatsapp_groupe=%s WHERE id=%s", (group_id, tontine["id"]))
            conn.commit()
    finally:
        release_conn(conn)
    if tontine and not autorise:
        log_audit("TELEGRAM_GROUPE_REFUSE", f"{titre} → {group_id} : ajouté par {par}, ni admin ni owner")
    elif autorise:
        log_audit("TELEGRAM_GROUPE_RELIE", f"{titre} → {group_id} par {par}")
    elif not deja_relie and vrai_ajout and est_telegram(par):
        _configurer_nouveau_groupe(group_id, titre, par, (evenement.get("from") or {}).get("first_name", ""))


def _configurer_nouveau_groupe(group_id: str, titre: str, par: str, prenom: str):
    """Groupe inconnu : comme sur WhatsApp, la configuration se fait en privé avec la
    personne qui a ajouté le bot (owner compris), puis le lien d'inscription est publié."""
    _wa_send_group_chatid(group_id,
        "🔧 *Configuration Katechon OS en cours...*\n"
        "L'administrateur reçoit les instructions en message privé.\n\n"
        "Rien reçu ? Ouvrez le bot en privé, appuyez sur *Démarrer*, puis retirez-moi "
        "et rajoutez-moi au groupe.\n\n"
        "_Katechon OS - BADF Ltd_")
    envoyes = _envoyer_config_dm_admins([(par, prenom)], group_id, titre, [], inclure_owner=True)
    if not est_owner(par):
        wa_owner(f"NOUVEAU GROUPE TELEGRAM : *{titre}*\nConfiguration envoyée en privé à {par}.\nID : {group_id}")
    log_audit("TELEGRAM_GROUPE_CONFIG", f"{titre} → {group_id} : configuration par {par} ({envoyes} DM)")


def _plus_grande_photo(photos):
    photos = [p for p in (photos or []) if p.get("file_id")]
    if not photos:
        return ""
    return max(photos, key=lambda p: (p.get("file_size") or 0, (p.get("width") or 0) * (p.get("height") or 0),
                                      p.get("width") or 0))["file_id"]


def webhook_telegram():
    if os.getenv("KATECHON_TELEGRAM") != "1":
        return jsonify({"status": "off"}), 404
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET") or ""
    if not secret:
        log.error("❌ TELEGRAM_WEBHOOK_SECRET manquant — webhook Telegram refusé")
        return jsonify({"error": "Webhook non configuré"}), 503
    if not ws.constant_time_equal(request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), secret):
        log_audit("TELEGRAM_WEBHOOK_REFUSE", "secret invalide", request.remote_addr)
        return jsonify({"error": "Non autorisé"}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON invalide"}), 400
    if _replay_guard.est_rejeu(f"tg-{payload.get('update_id', '')}"):
        return jsonify({"status": "ok"}), 200

    if "my_chat_member" in payload:
        _msg_executor.submit(_bot_ajoute_groupe, payload["my_chat_member"])
        return jsonify({"status": "ok"}), 200

    if "callback_query" in payload:
        return _clic_bouton(payload)

    msg = payload.get("message")
    if not isinstance(msg, dict):
        return jsonify({"status": "ignored"}), 200
    return _traiter_message_tg(payload, msg)


def _clic_bouton(payload):
    """Un appui sur un bouton inline : traité exactement comme le texte que le membre
    aurait tapé (même expéditeur, même chat, même chemin). Seulement en privé, une
    valeur connue, un seul clic par message (le clavier est retiré)."""
    cq = payload.get("callback_query")
    if not isinstance(cq, dict):
        return jsonify({"status": "ignored"}), 200
    msg = cq.get("message") if isinstance(cq.get("message"), dict) else {}
    chat = msg.get("chat") or {}
    _msg_executor.submit(repondre_bouton, cq.get("id"), chat.get("id"), msg.get("message_id"))
    data, expediteur = cq.get("data"), cq.get("from") or {}
    if (not msg or chat.get("type") != "private" or expediteur.get("is_bot")
            or not isinstance(data, str) or not VALEUR_BOUTON.fullmatch(data)):
        return jsonify({"status": "ignored"}), 200
    if _replay_guard.est_rejeu(f"tg-bouton-{chat.get('id')}-{msg.get('message_id')}"):
        return jsonify({"status": "ok"}), 200            # double appui sur le même message
    return _traiter_message_tg(payload, {"message_id": msg.get("message_id"), "from": expediteur,
                                         "chat": chat, "text": data})


def _traiter_message_tg(payload, msg):
    expediteur = msg.get("from") or {}
    if expediteur.get("is_bot"):
        return jsonify({"status": "ignored"}), 200
    wa = normaliser_numero(f"tg:{expediteur.get('id', '')}")
    if not est_telegram(wa) or not rate_limit_ok(wa):
        return jsonify({"status": "ok"}), 200

    chat = msg.get("chat") or {}
    est_groupe = chat.get("type") in ("group", "supergroup")
    group_id = normaliser_numero(f"tg:{chat.get('id', '')}") if est_groupe else ""
    texte = (msg.get("text") or "").strip()
    if texte.startswith("/") and texte.split(" ", 1)[0] != "/start":
        # Mode confidentialité (actif par défaut) : un bot ne reçoit en groupe que
        # les commandes, sous la forme /liste@NomDuBot. On rend « liste ».
        commande, _, reste = texte[1:].partition(" ")
        texte = f"{commande.split('@', 1)[0]} {reste}".strip()

    if not est_groupe:
        # Les étapes d'inscription (lien, numéro, OUI) sont traitées ici, dans
        # l'ordre d'arrivée et sous un verrou par membre, jamais dans le pool
        # multi-thread où un « OUI » pourrait passer avant le numéro, ou deux
        # « OUI » inscrire deux fois. Ce sont quelques requêtes courtes.
        if texte.split(" ", 1)[0] == "/start":
            code = texte[len("/start"):].strip()
            if code:
                with _verrou_de(wa):
                    _demarrer(wa, code, expediteur.get("first_name", ""))
                return jsonify({"status": "ok"}), 200
            texte = "start"
        else:
            with _verrou_de(wa):
                if _attente_valide(wa):
                    _recevoir_numero(wa, texte)
                    return jsonify({"status": "ok"}), 200

    type_media, media_ref = "", ""
    if msg.get("photo"):
        type_media, media_ref = "image", _plus_grande_photo(msg["photo"])
    elif (msg.get("document") or {}).get("file_id"):
        type_media, media_ref = "document", msg["document"]["file_id"]

    m = MessageEntrant(
        canal="telegram", expediteur=wa, group_id=group_id, texte=texte,
        type_media=type_media, media_url=media_ref, media_future=None,
        caption=(msg.get("caption") or "").strip(), nom_affiche=(expediteur.get("first_name") or "").strip(),
        nom_groupe=(chat.get("title") or "") if est_groupe else "",
        id_message=f"tg-{payload.get('update_id', '')}", telecharger=telecharger,
    )
    _msg_executor.submit(traiter_message, m)
    return jsonify({"status": "ok"}), 200


def register_telegram(app):
    app.add_url_rule("/webhook/telegram", "webhook_telegram", webhook_telegram, methods=["POST"])
