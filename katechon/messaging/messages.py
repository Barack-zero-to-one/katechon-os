"""
Textes du bot et analyse de la liste de passage (module pur).

Extrait de barack_corp_v9_18.py sans changement : messages envoyés aux
membres et aux admins, menus texte, et parser_liste_passage. Aucune
dépendance au bot (ni base, ni réseau) ; le bot réexporte chaque nom.
"""
import hashlib
import os
import re
from datetime import date as _date

from katechon.messaging.i18n import t
from katechon.messaging.style import PIED, SEP

__all__ = [
    "BOT_NOM", "MSG_DISSUASION", "msg_dissuasion", "msg_intro_groupe",
    "MSG_INTRO_GROUPE", "msg_dm_admin_bienvenue", "parser_liste_passage",
    "msg_kyc_groupe", "MSG_BIENVENUE_DM", "MENU_MEMBRE_TXT", "MENU_ADMIN_TXT",
    "MENU_CAS_DIFFICILES",
]

# ── Identité du bot ───────────────────────────────────────────────────────
BOT_NOM = os.getenv("BOT_NOM", "Katechon OS")


# ── Dissuasion (reçu suspect, fraude) ─────────────────────────────────────
# Uniquement des faits vrais : ce que le bot enregistre réellement et ce qu'une
# fraude avérée entraîne. Jamais de collecte (IP, géolocalisation) ni de
# transmission automatique aux autorités que le code ne fait pas.
MSG_DISSUASION = (
    "🔴 *ALERTE SÉCURITÉ — Katechon OS*\n"
    f"{SEP}\n"
    "Une anomalie a été détectée sur votre reçu ou votre compte.\n\n"
    "*Ce qui est enregistré :*\n"
    "▪ l'empreinte (SHA-256) du reçu envoyé\n"
    "▪ votre identifiant et l'heure de chaque message\n"
    "▪ l'historique de vos opérations dans la tontine\n\n"
    "Une fraude avérée entraîne l'exclusion, le bannissement du réseau "
    "Katechon OS et la remise du dossier aux autorités compétentes "
    "(Code pénal camerounais, art. 318 à 323).\n\n"
    "⏱️ Vous avez *24 heures* pour régulariser auprès de votre admin.\n"
    f"{SEP}\n"
    "_Réf. dossier : BADF-SDAF-{ref}_\n"
    f"{PIED}"
)


def msg_dissuasion(wa: str = "", raison: str = "") -> str:
    """Génère MSG_DISSUASION avec une référence dossier unique."""
    import time as _t
    ref = hashlib.sha256(f"{wa}{raison}{_t.time()}".encode()).hexdigest()[:12].upper()
    return MSG_DISSUASION.replace("{ref}", ref)


def msg_intro_groupe(nom_tontine: str, montant: int,
                     heure_bouffage: str = "17:00",
                     heure_ouverture: str = "05:00",
                     heure_rappel: str = "14:00",
                     heure_limite: str = "18:00",
                     numero_collecte: str = "",
                     caution_pct: int = 10) -> str:
    """
    Règlement de la tontine, posté dans le groupe à l'arrivée du bot.
    La règle IRA est écrite à partir du barème réel (ira_engine) : elle ne peut
    plus dire autre chose que ce que le bot applique.
    """
    from katechon.finance import ira_engine as ira
    return (
        f"📜 *Règlement — {nom_tontine}*\n"
        f"🏦 Katechon OS · protocole financier de BADF Ltd\n"
        f"{SEP}\n"
        f"*1. Cotisations*\n"
        f"Les horaires sont fixés par votre admin et rappelés dans ce groupe.\n"
        f"① Virez votre cotisation sur le numéro de collecte de l'admin.\n"
        f"② Envoyez la capture du reçu dans ce groupe.\n"
        f"③ Le bot l'enregistre, l'admin la confirme.\n"
        f"Chaque capture est vérifiée par son empreinte (SHA-256) : une capture "
        f"déjà utilisée ou modifiée est refusée.\n\n"
        f"*2. Retenues au bouffage*\n"
        f"▪ *Caution {caution_pct}%* de la cagnotte : rendue en fin de cycle si vous "
        f"cotisez jusqu'au bout, saisie en cas d'abandon après votre bouffage.\n"
        f"▪ *Retard (IRA)* : après *{heure_limite}* et {ira.IRA_GRACE_MIN} min de tolérance, "
        f"{round(ira.IRA_CLIFF_PCT * 100)}% de la mise (minimum {ira.IRA_FLOOR} FCFA), "
        f"puis +{round(ira.IRA_DAILY_PCT * 100)}%/jour, plafond {round(ira.IRA_CAP_PCT * 100)}% "
        f"de la mise. Déduite de votre bouffage.\n\n"
        f"*3. Sanctions*\n"
        f"▪ Retard de plus de 72 h : avertissement, puis suspension en cas de récidive "
        f"(réactivation 1 000 FCFA).\n"
        f"▪ Abandon après le bouffage : caution saisie.\n"
        f"▪ Capture falsifiée ou recyclée : exclusion. 3 fraudes confirmées : "
        f"bannissement du réseau Katechon OS.\n"
        f"Une fraude peut être poursuivie (Code pénal camerounais, art. 318 à 323).\n\n"
        f"En restant dans ce groupe, vous acceptez ce règlement.\n"
        f"{SEP}\n"
        f"📲 Pour vous inscrire : tapez *menu* en privé à *{BOT_NOM}*.\n"
        f"{PIED}"
    )


# Garder MSG_INTRO_GROUPE comme alias statique pour compatibilité
MSG_INTRO_GROUPE = msg_intro_groupe("TONTINE", 0)


def msg_dm_admin_bienvenue(nom_tontine: str) -> str:
    """
    DM envoyé automatiquement à chaque admin quand le bot rejoint le groupe.
    Demande la liste de passage + présente les fonctionnalités admin.
    """
    return (
        f"👋 *Bonjour, administrateur de {nom_tontine}*\n"
        f"Je suis *Katechon OS*, le protocole financier de votre tontine (BADF Ltd).\n"
        f"{SEP}\n"
        f"✅ *Ce que je fais pour vous*\n"
        f"▪ Rappels de cotisation dans le groupe\n"
        f"▪ Calcul exact de chaque bouffage (cagnotte, caution, pénalités, dettes)\n"
        f"▪ Détection des reçus recyclés ou modifiés\n"
        f"▪ Suspension des retards de plus de 72 h\n"
        f"▪ Suivi des membres après leur bouffage\n\n"
        f"👤 *Vos 2 tâches*\n"
        f"*1.* Confirmer les cotisations : vérifiez que l'argent est arrivé sur votre "
        f"numéro, puis *admin* → *15*.\n"
        f"*2.* Faire les virements de bouffage : je vous donne le montant exact, vous "
        f"virez, puis vous confirmez dans le menu.\n\n"
        f"📋 *Pour démarrer : envoyez la liste de bouffage*\n"
        f"Une ligne par passage : *01- Prénom JJ/MM/AA*\n"
        f"Exemple :\n"
        f"*01- Nicole 30/10/24*\n"
        f"*02- Joly 02/11/24*\n"
        f"Un prénom simple par ligne : c'est lui qui relie chaque membre à sa place.\n"
        f"Plus tard : *admin* → *16*.\n\n"
        f"🔐 *Votre menu* : tapez *admin*\n"
        f"▪ *1* rapport · *7* rappel · *15* à valider · *12* ma cotisation\n"
        f"▪ *2* membres · *5* suspension · *6* historique · *11* ajouter\n"
        f"▪ *3* calendrier · *4* ordre · *16* liste de bouffage · *14* heures\n"
        f"▪ *8* fugitifs · *10* caution · *9* cas difficiles\n"
        f"*Commandes :* *KICK +2376XXXXXXXX* · *DEBLOQUER [ID]* · "
        f"*ANNULER_ACCORD [ID]* · *BOUFFAGE_COMPLET [ID] [raison]*\n"
        f"{PIED}"
    )


def parser_liste_passage(texte: str) -> list:
    """
    Parse une liste de passage envoyée par un admin.
    Format attendu (chaque ligne) :
        01- Nicole 30/10/24
        *02- Joly 02/11/24*       ← WhatsApp bold accepté
        03 - Indira 06/11/24      ← espace avant tiret accepté
        4- Frida 09/11/24         ← numéro sans zéro accepté

    Retourne une liste de dicts :
        [{"ordre": 1, "nickname": "Nicole", "date_bouffage": "2024-10-30"}, ...]
    """
    # re est déjà importé globalement en haut du fichier
    resultats = []
    lignes = texte.strip().splitlines()

    for ligne in lignes:
        # Normaliser les artefacts WhatsApp : bold/italic/barré + variantes Unicode des tirets
        ligne = ligne.strip()
        ligne = ligne.replace("*", "").replace("_", "").replace("~", "")
        ligne = ligne.replace("—", "-").replace("–", "-")  # em-dash, en-dash → hyphen
        ligne = ligne.replace("‒", "-").replace("−", "-")  # figure dash, minus sign
        ligne = ligne.strip()
        if not ligne:
            continue

        # Pattern : NUMERO - NOM DATE (le tiret est toujours un hyphen ASCII après normalisation)
        # Ex: "01- Nicole 30/10/24" ou "01— Nicole 30/10/24" (normalisé avant match)
        m = re.match(
            r"^(\d{1,3})\s*[-]\s*([A-Za-zÀ-ÿ\s\-'\.]+?)\s+"
            r"(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\s*$",
            ligne
        )
        if not m:
            continue

        ordre     = int(m.group(1))
        nickname  = m.group(2).strip()
        jour      = int(m.group(3))
        mois      = int(m.group(4))
        annee_raw = int(m.group(5))
        annee     = 2000 + annee_raw if annee_raw < 100 else annee_raw

        try:
            date_bouffage = _date(annee, mois, jour).isoformat()
        except ValueError:
            date_bouffage = None  # Date invalide → on garde None

        resultats.append({
            "ordre":        ordre,
            "nickname":     nickname,
            "date_bouffage": date_bouffage
        })

    return resultats


def msg_kyc_groupe(nom_tontine: str) -> str:
    """Message envoyé dans le groupe à l'arrivée du bot."""
    return (
        f"🏦 *Bienvenue — {nom_tontine}*\n"
        f"{SEP}\n"
        f"📲 Pour rejoindre, tapez *menu* en *message privé* au bot.\n"
        f"C'est gratuit, 30 secondes.\n\n"
        f"🔐 *Sécurité*\n"
        f"Chaque reçu est vérifié par son empreinte et chaque opération est journalisée.\n"
        f"En cas de fraude avérée : exclusion, bannissement du réseau Katechon OS et "
        f"dossier remis aux autorités compétentes (Code pénal camerounais, art. 318 à 323).\n"
        f"{SEP}\n"
        f"{PIED}"
    )


MSG_BIENVENUE_DM = t("membre.bienvenue_dm", "fr")


# ── Menus texte ───────────────────────────────────────────────────────────
MENU_MEMBRE_TXT = t("membre.menu", "fr")


MENU_ADMIN_TXT = (
    "🔐 *ADMIN KATECHON OS*\n"
    f"{SEP}\n"
    "1 · 📊 Rapport du jour\n"
    "2 · 👥 Membres\n"
    "3 · 📅 Calendrier\n"
    "4 · 🔀 Modifier l'ordre\n"
    "5 · ⛔ Suspension\n"
    "6 · 🧾 Historique\n"
    "7 · 📣 Rappel groupe\n"
    "8 · 🏃 Fugitifs\n"
    "9 · 🤝 Cas difficiles\n"
    "10 · 🔒 Saisir caution\n"
    "11 · ➕ Ajouter membre\n"
    "12 · 💵 Ma cotisation\n"
    "13 · 🔢 Ordre initial\n"
    "14 · ⏰ Heures\n"
    "15 · ✅ À valider\n"
    "16 · 📋 Liste bouffage\n"
    f"{SEP}\n"
    "🔓 *DEBLOQUER [ID]* : verser un bouffage retenu\n"
    "↩️ *ANNULER_ACCORD [ID]* : retirer un accord\n"
    "🆘 *BOUFFAGE_COMPLET [ID]* : cas grave\n"
    "🚪 *KICK +237…* : retirer un membre\n"
    "💡 Dans le groupe : *liste*\n"
    "_Répondez par un chiffre_"
)


MENU_CAS_DIFFICILES = (
    "⚠️ *CAS DIFFICILES*\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "A. Pause temporaire\n"
    "B. Échelonnement (paiement en tranches)\n"
    "C. Cession de place\n"
    "D. Exonération (IRA ou pénalité)\n"
    "E. Exclusion définitive\n"
    "0. Retour\n"
    "━━━━━━━━━━━━━━━━━━"
)
