"""
Textes du bot en français et en anglais, chargés une fois en mémoire.

t(cle, langue, **champs) rend le texte anglais s'il existe, sinon le français
(langue inconnue, absente, ou clé sans traduction) ; une clé inconnue lève
KeyError, jamais un texte vide. Les deux dictionnaires sont figés en lecture
seule (MappingProxyType) : aucun verrou n'est nécessaire pour les lire depuis
plusieurs threads. Les textes gardent le markdown WhatsApp (*gras*, _italique_),
converti pour Telegram par le canal. Aucune dépendance.
"""
from types import MappingProxyType

from katechon.messaging.style import SEP as _S
from katechon.messaging.textes_membre import EN_MEMBRE, FR_MEMBRE

__all__ = ["LANGUES", "FR", "EN", "t", "libelle"]

LANGUES = ("fr", "en")

_SEP = "━━━━━━━━━━━━━━━━━━━━━━━━━━"
_PIED_FR = f"{_SEP}\n_Tapez *menu*_"
_PIED_EN = f"{_SEP}\n_Type *menu*_"

_BIENVENUE_DM_FR = (
    "🏦 *Bienvenue sur Katechon OS — BADF Ltd*\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "Votre compte est actif.\n\n"
    "Tapez *menu* pour voir vos tontines et options.\n\n"
    "_BADF Ltd — Technologie au service du prochain_"
)
_BIENVENUE_DM_EN = (
    "🏦 *Welcome to Katechon OS — BADF Ltd*\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "Your account is active.\n\n"
    "Type *menu* to see your tontines and options.\n\n"
    "_BADF Ltd — Technology serving others_"
)
_NUMERO_FR = (
    "📱 *Dernière étape : votre numéro Mobile Money*\n\n"
    "C'est le numéro qui recevra votre bouffage. Sans lui, vous ne pouvez pas "
    "entrer dans le calendrier.\n\n"
    "Envoyez l'opérateur et le numéro, par exemple :\n"
    "• *MTN 6XXXXXXXX*\n• *ORANGE 6XXXXXXXX*"
)
_NUMERO_EN = (
    "📱 *Last step: your Mobile Money number*\n\n"
    "This is the number that will receive your payout. Without it, you cannot "
    "join the schedule.\n\n"
    "Send the operator and the number, for example:\n"
    "• *MTN 6XXXXXXXX*\n• *ORANGE 6XXXXXXXX*"
)

_FR = {
    # ── Choix de la langue (identique dans les deux langues) ─────────────────
    "langue.choix": (
        "🌍 *Choisissez votre langue / Choose your language*\n\n"
        "1️⃣ Français\n"
        "2️⃣ English\n\n"
        "_Répondez 1 ou 2 / Reply 1 or 2_"
    ),
    "langue.ok": "✅ Langue : *Français*.\n_Tapez *menu*_",
    "langue.groupe_ok": "✅ La langue du groupe est maintenant le *français*.",

    # ── Accueil et collecte du prénom ────────────────────────────────────────
    "kyc.demande_nom": (
        "👋 Bienvenue sur *Katechon OS* — BADF Ltd\n\n"
        "Une seule question pour personnaliser votre espace :\n\n"
        "Quel est votre *prénom ou surnom* ?"
    ),
    "kyc.stop": "⏸️ KYC interrompu.\nTapez *menu* quand vous serez prêt à reprendre.",
    "kyc.confirmer_nom": ("Vous vous appelez *{nom}*, c'est bien ça ?\n"
                          "Répondez *OUI* pour confirmer, ou *NON* pour corriger."),
    "kyc.nom_invalide": (
        "❌ Prénom invalide.\n"
        "Entrez votre *prénom ou surnom* (lettres uniquement).\n"
        "Exemple : *Nicole* ou *Jean-Pierre*"
    ),
    "kyc.bonjour_nom": f"✅ Bonjour *{{nom}}* !\n\n{_BIENVENUE_DM_FR}\n\nTapez *menu* pour voir vos options.",

    # ── Menu membre ──────────────────────────────────────────────────────────
    "membre.bienvenue_dm": _BIENVENUE_DM_FR,
    "membre.bienvenue_existant": (
        "👋 Bienvenue *{nom}* !\n\n"
        "Votre compte a été configuré par votre admin.\n"
        "Tapez *menu* pour voir vos options.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    # Le menu membre : la carte (membre.carte_*) puis ces options. Sur Telegram les
    # lignes « N · … » deviennent des boutons, deux par ligne.
    "membre.menu": (
        "1 · 💰 Solde & statut\n"
        "2 · 🏦 Mes tontines\n"
        "3 · 📅 Mon rang\n"
        "4 · 🔒 Ma caution\n"
        "5 · 🧾 Historique\n"
        "6 · 💳 Payer\n"
        "7 · ⏩ Payer d'avance\n"
        "8 · 🎧 Service client\n"
        "9 · 📱 Mon numéro\n"
        "0 · ❓ Aide\n"
        f"{_S}\n"
        "_Répondez par un chiffre_"
    ),
    "membre.carte_titre": "🏦 *KATECHON OS*\n👋 Bonjour *{nom}*",
    "membre.carte_bouffage": "📅 Prochain bouffage : *{date}* · {tontine}",
    "membre.carte_rang": "📅 Prochain bouffage : rang *{rang}* · {tontine}",
    "membre.carte_aucun": "📅 Aucun bouffage prévu",
    "membre.carte_cagnotte": "💰 Cagnotte brute : *{montant:,} FCFA*",
    "membre.carte_a_jour": "✅ À jour",
    "membre.carte_a_regler": "⚠️ À régler : *{montant:,} FCFA*",
    "membre.profil": (
        f"📊 *MON PROFIL KATECHON OS*\n"
        f"{_SEP}\n"
        "👤 {nom}\n"
        "📱 {wa}\n"
        "Statut : {icone} {statut}\n"
        "Score : {etoiles} ({score}/100)\n\n"
        "💰 Dette : *{dette:,} FCFA*\n"
        "🔒 Caution bloquée : *{caution:,} FCFA*\n"
        "📋 Dette IRA : *{ira:,} FCFA*\n"
        "🏆 Bouffages reçus : {bouffages}\n"
        f"{_SEP}\n"
        "_Tapez *menu* pour revenir_"
    ),
    "membre.aucune_tontine": "❌ Vous n'êtes inscrit dans aucune tontine.\n_Tapez *menu*_",
    "membre.tontines_titre": f"📋 *MES TONTINES*\n{_SEP}",
    "membre.tontines_avance": " | {n} période(s) d'avance",
    "membre.tontines_ligne": "{icone} *{nom}*\n   {montant:,} FCFA/{type} · {places} place(s){avance}",
    "membre.pied": _PIED_FR,
    "membre.aucune_tx": "📭 Aucune transaction.\n_Tapez *menu*_",
    "membre.tx_titre": f"💳 *MES 15 DERNIÈRES TRANSACTIONS*\n{_SEP}",
    "membre.tx_avance": " (+{n} avance)",
    "membre.tx_ira": " | IRA:-{ira}",
    "membre.tx_ligne": "{icone} {date} | *{type}{avance}*\n   {brut:,} FCFA{ira} | Net:{net:,}\n   {tontine}",
    "membre.avance_intro": (
        "⏩ *PAIEMENT AVANCÉ*\n"
        "Payez plusieurs périodes à l'avance pour :\n"
        "✅ Éviter les pénalités IRA\n"
        "✅ Améliorer votre score de confiance\n"
        "✅ Sécuriser votre place\n\n"
        "Combien de périodes voulez-vous payer ?\n"
        "(Tapez un chiffre entre 2 et 10)\n\n"
        "Tapez *0* pour annuler."
    ),
    "membre.annule_tapez_menu": "❌ Annulé. Tapez *menu*.",
    "membre.nombre_2_10": "❌ Entrez un nombre entre 2 et 10.",
    "membre.nombre_invalide": "❌ Nombre invalide.",
    "membre.annule": "❌ Annulé.",
    "membre.annule_pied": "❌ Annulé.\n_Tapez *menu*_",
    "membre.choix_invalide": "❌ Choix invalide.",
    "membre.collecte_absente": "— demandez à votre admin",
    "membre.cotisation_dm": (
        "💰 *COTISATION — {nom}*\n\n"
        "Montant : *{total:,} FCFA*\n\n"
        "📱 Virez vers : *{numero}*\n"
        "📸 Puis envoyez le *screenshot* dans le groupe WhatsApp.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.paiement_periodes": " ({n} périodes)",
    "membre.paiement_cotisation": (
        "💳 *PAIEMENT COTISATION{avance}*\n"
        "Tontine : *{nom}*\n"
        "Montant : *{total:,} FCFA*\n\n"
        "📱 Virez *{mise:,} FCFA* vers le numéro de collecte de votre admin.\n"
        "📸 Puis envoyez le screenshot dans le groupe WhatsApp.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.erreur_paiement": "❌ Erreur paiement. Contactez un admin.",
    "membre.signalement": ("🎧 *SERVICE CLIENT*\n"
                           "Écrivez votre message en une fois : il sera enregistré pour le service client.\n"
                           "_Tapez *0* pour annuler._"),
    "membre.signalement_annule": "↩️ Annulé, rien n'a été envoyé au service client.\n_Tapez *menu*_",
    "membre.signalement_erreur": ("❌ Votre message n'a pas pu être enregistré. "
                                  "Réessayez dans un instant en le renvoyant ici."),
    "membre.signalement_ok": ("✅ *Réclamation n°{num}* enregistrée pour le *service client Katechon OS*. "
                              "Réponse sous 24h.\n_Tapez *menu*_"),
    "membre.tg_momo_intro": (
        "📱 *Numéro Mobile Money de retrait*\n"
        "Votre compte est lié à Telegram : ce numéro est celui qui reçoit votre bouffage.\n\n"
        "Envoyez l'opérateur et le numéro, par exemple *MTN 6XXXXXXXX*.\n"
        "Tapez *0* pour annuler."
    ),
    "membre.momo_illisible": ("❌ Numéro ou opérateur non reconnu. Exemple : *MTN 6XXXXXXXX*\n"
                              "Tapez *0* pour annuler."),
    "membre.tg_momo_confirm": ("Votre bouffage sera versé sur *{numero}* ({operateur} Money).\n\n"
                               "Êtes-vous sûr que c'est ce numéro ?\n"
                               "Répondez *OUI* pour confirmer, ou *0* pour annuler."),
    "membre.tg_momo_annule": "❌ Annulé, votre numéro n'a pas changé.\n_Tapez *menu*_",
    "membre.tg_momo_ok": "✅ Numéro de retrait enregistré : *{numero}*.\n_Tapez *menu*_",
    "membre.chgnum_intro": (
        "📱 *CHANGEMENT DE NUMÉRO*\n"
        "Frais : *{frais:,} FCFA* (une seule fois)\n\n"
        "⚠️ *Attention :* votre ancien numéro sera désactivé.\n\n"
        "Entrez votre *nouveau numéro* Mobile Money :\n"
        "Format : +237XXXXXXXXX\n\n"
        "Tapez *0* pour annuler."
    ),
    "membre.chgnum_invalide": "❌ Numéro camerounais invalide.\nFormat : *+2376XXXXXXXX*",
    "membre.chgnum_meme": "❌ C'est déjà votre numéro actuel.",
    "membre.chgnum_banni": "❌ Compte banni — changement de numéro impossible.",
    "membre.chgnum_doublon": "❌ Ce numéro est déjà utilisé par un autre membre.",
    "membre.chgnum_confirm": (
        "📱 *CONFIRMATION*\n\n"
        "Ancien numéro : {ancien}\n"
        "Nouveau numéro : *{nouveau}*\n\n"
        "Frais : *{frais:,} FCFA*\n\n"
        "Êtes-vous sûr que c'est ce numéro ?\n"
        "Tapez *OUI* pour confirmer et générer le lien de paiement.\n"
        "Tapez *0* pour annuler."
    ),
    "membre.chgnum_oui_ou_0": "❌ Tapez *OUI* pour confirmer ou *0* pour annuler.",
    "membre.chgnum_paiement": (
        "💳 *PAIEMENT CHANGEMENT DE NUMÉRO*\n"
        f"{_SEP}\n\n"
        "Montant : *{frais:,} FCFA*\n\n"
        "📱 Virez *{frais:,} FCFA* vers :\n"
        "   MTN : *{mtn}*\n"
        "   Orange : *{orange}*\n\n"
        "📸 Envoyez le screenshot en DM à ce bot.\n"
        "   Réf obligatoire dans le message : `{ref}`\n\n"
        "Dès confirmation, votre compte sera basculé vers *{nouveau}*.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.aide": (
        "ℹ️ *AIDE — KATECHON OS*\n"
        f"{_SEP}\n"
        "📱 MTN : *✱126✱MONTANT✱CODE#* (MTN)\n"
        "📱 Orange : *#150✱MONTANT✱CODE#* (Orange)\n\n"
        "Commandes rapides :\n"
        "• *menu* → Menu principal\n"
        "• *mon rang* → Votre position\n"
        "• *ma caution* → Caution bloquée\n"
        f"{_SEP}"
    ),
    "membre.rang_non_inscrit": "❌ Vous n'êtes pas encore inscrit. Tapez *menu*.",
    "membre.rang_vide": (
        "ℹ️ *MON RANG*\n"
        "Vous n'avez pas de passage en attente.\n"
        "Si vous venez de vous inscrire, contactez un admin.\n"
        "_Tapez *menu*_"
    ),
    "membre.rang_titre": f"📅 *MON RANG — KATECHON OS*\n{_SEP}",
    "membre.rang_ligne": (
        "🏦 *{nom}* — Cycle {cycle}\n"
        "   📌 Vous êtes *n°{ordre}* dans la liste\n"
        "   👥 Personnes avant vous : *{avant}*\n"
        "   💰 Bouffage estimé : *{net:,} FCFA* (net)\n"
        "   🔒 Caution : {caution:,} FCFA ({pct}%) sera bloquée\n"
        "   _(libérée quand vous continuez à cotiser)_"
    ),
    "membre.caution_non_inscrit": "❌ Vous n'êtes pas inscrit. Tapez *menu*.",
    "membre.caution_vide": (
        "🔒 *MA CAUTION*\n"
        "Aucune caution enregistrée.\n"
        "La caution est prélevée au moment du bouffage.\n"
        "_Tapez *menu*_"
    ),
    "membre.caution_titre": f"🔒 *MA CAUTION — KATECHON OS*\n{_SEP}\n💰 Total bloqué : *{{total:,}} FCFA*\n",
    "membre.caution_condition": "Libérée quand vous cotisez pour *{n}* membre(s) restants",
    "membre.caution_ligne": "{icone} *{nom}* — {statut}\n   {montant:,} FCFA ({pct}%) | Bouffage : {date}\n",
    "membre.caution_ligne_condition": "   _{condition}_",
    "membre.caution_pied": (
        f"{_SEP}\n"
        "ℹ️ La caution est saisie si vous arrêtez de cotiser après avoir bouffé.\n"
        "_Tapez *menu*_"
    ),
    "membre.aucune_tontine_active": "❌ Aucune tontine active.\n_Tapez *menu*_",
    "membre.choisir_titre": "💳 *CHOISISSEZ VOTRE TONTINE*\n",
    "membre.choisir_ligne": "{i}. {nom} — {total:,} FCFA (x{n})",
    "membre.choisir_pied": "\nTapez le *numéro* ou *0* pour annuler.",

    # ── Accueil Telegram ─────────────────────────────────────────────────────
    "tg.numero": _NUMERO_FR,
    "tg.lien_invalide": "❌ Lien d'invitation invalide ou expiré. Demandez un nouveau lien à votre admin.",
    "tg.inscription_impossible": "❌ Inscription impossible. Contactez votre admin.",
    "tg.bienvenue": f"👋 Bienvenue dans *{{nom}}* !\n\n{_NUMERO_FR}",
    "tg.delai": "⏱ Délai dépassé. Recliquez le lien d'invitation de votre tontine.",
    "tg.recommence": f"D'accord, on recommence.\n\n{_NUMERO_FR}",
    "tg.illisible": f"❌ Numéro ou opérateur non reconnu.\n\n{_NUMERO_FR}",
    "tg.propose": ("Votre bouffage sera versé sur *{numero}* ({operateur} Money).\n\n"
                   "Êtes-vous sûr que c'est ce numéro ?\n"
                   "Répondez *OUI* pour confirmer, ou n'importe quoi d'autre pour corriger."),
    "tg.compte_introuvable": "❌ Votre compte est introuvable. Recliquez le lien d'invitation.",
    "tg.tontine_fermee": "❌ Cette tontine n'est plus ouverte aux inscriptions.",
    "tg.inscrit": "✅ Vous êtes inscrit dans *{nom}*.\n_Tapez *menu*_",
    "tg.prenom": ("👋 Bienvenue dans *{nom}* !\n\n"
                  "Vous serez inscrit sous le prénom *{prenom}*.\n"
                  "C'est bien ça ? Répondez *OUI*, ou tapez votre prénom."),
    "tg.prenom_relu": ("Vous serez inscrit sous le prénom *{prenom}*.\n"
                       "C'est bien ça ? Répondez *OUI*, ou tapez votre prénom."),
    "tg.prenom_demande": "👋 Bienvenue dans *{nom}* !\n\nTapez votre prénom pour vous inscrire.",
    "tg.prenom_invalide": ("❌ Prénom non reconnu (lettres uniquement, 3 caractères minimum).\n"
                           "Tapez votre prénom."),
}

_EN = {
    "langue.choix": _FR["langue.choix"],
    "langue.ok": "✅ Language: *English*.\n_Type *menu*_",
    "langue.groupe_ok": "✅ The group language is now *English*.",

    "kyc.demande_nom": (
        "👋 Welcome to *Katechon OS* — BADF Ltd\n\n"
        "Just one question to set up your space:\n\n"
        "What is your *first name or nickname*?"
    ),
    "kyc.stop": "⏸️ Sign-up paused.\nType *menu* when you are ready to continue.",
    "kyc.confirmer_nom": ("Your name is *{nom}*, is that right?\n"
                          "Reply *YES* to confirm, or *NO* to correct it."),
    "kyc.nom_invalide": (
        "❌ Invalid name.\n"
        "Enter your *first name or nickname* (letters only).\n"
        "Example: *Nicole* or *Jean-Pierre*"
    ),
    "kyc.bonjour_nom": f"✅ Hello *{{nom}}*!\n\n{_BIENVENUE_DM_EN}\n\nType *menu* to see your options.",

    "membre.bienvenue_dm": _BIENVENUE_DM_EN,
    "membre.bienvenue_existant": (
        "👋 Welcome *{nom}*!\n\n"
        "Your account was set up by your admin.\n"
        "Type *menu* to see your options.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.menu": (
        "1 · 💰 Balance & status\n"
        "2 · 🏦 My tontines\n"
        "3 · 📅 My turn\n"
        "4 · 🔒 My deposit\n"
        "5 · 🧾 History\n"
        "6 · 💳 Pay\n"
        "7 · ⏩ Pay in advance\n"
        "8 · 🎧 Customer care\n"
        "9 · 📱 My number\n"
        "0 · ❓ Help\n"
        f"{_S}\n"
        "_Reply with a number_"
    ),
    "membre.carte_titre": "🏦 *KATECHON OS*\n👋 Hello *{nom}*",
    "membre.carte_bouffage": "📅 Next payout: *{date}* · {tontine}",
    "membre.carte_rang": "📅 Next payout: turn *{rang}* · {tontine}",
    "membre.carte_aucun": "📅 No payout scheduled",
    "membre.carte_cagnotte": "💰 Gross pot: *{montant:,} FCFA*",
    "membre.carte_a_jour": "✅ Up to date",
    "membre.carte_a_regler": "⚠️ To settle: *{montant:,} FCFA*",
    "membre.profil": (
        f"📊 *MY KATECHON OS PROFILE*\n"
        f"{_SEP}\n"
        "👤 {nom}\n"
        "📱 {wa}\n"
        "Status: {icone} {statut}\n"
        "Score: {etoiles} ({score}/100)\n\n"
        "💰 Debt: *{dette:,} FCFA*\n"
        "🔒 Deposit held: *{caution:,} FCFA*\n"
        "📋 Late-payment penalties (IRA): *{ira:,} FCFA*\n"
        "🏆 Payouts received: {bouffages}\n"
        f"{_SEP}\n"
        "_Type *menu* to go back_"
    ),
    "membre.aucune_tontine": "❌ You are not in any tontine.\n_Type *menu*_",
    "membre.tontines_titre": f"📋 *MY TONTINES*\n{_SEP}",
    "membre.tontines_avance": " | {n} period(s) paid ahead",
    "membre.tontines_ligne": "{icone} *{nom}*\n   {montant:,} FCFA/{type} · {places} slot(s){avance}",
    "membre.pied": _PIED_EN,
    "membre.aucune_tx": "📭 No transactions.\n_Type *menu*_",
    "membre.tx_titre": f"💳 *MY LAST 15 TRANSACTIONS*\n{_SEP}",
    "membre.tx_avance": " (+{n} ahead)",
    "membre.tx_ira": " | IRA:-{ira}",
    "membre.tx_ligne": "{icone} {date} | *{type}{avance}*\n   {brut:,} FCFA{ira} | Net:{net:,}\n   {tontine}",
    "membre.avance_intro": (
        "⏩ *PAY IN ADVANCE*\n"
        "Pay several periods ahead to:\n"
        "✅ Avoid late-payment penalties (IRA)\n"
        "✅ Improve your trust score\n"
        "✅ Secure your place\n\n"
        "How many periods do you want to pay?\n"
        "(Type a number between 2 and 10)\n\n"
        "Type *0* to cancel."
    ),
    "membre.annule_tapez_menu": "❌ Cancelled. Type *menu*.",
    "membre.nombre_2_10": "❌ Enter a number between 2 and 10.",
    "membre.nombre_invalide": "❌ Invalid number.",
    "membre.annule": "❌ Cancelled.",
    "membre.annule_pied": "❌ Cancelled.\n_Type *menu*_",
    "membre.choix_invalide": "❌ Invalid choice.",
    "membre.collecte_absente": "— ask your admin",
    "membre.cotisation_dm": (
        "💰 *CONTRIBUTION — {nom}*\n\n"
        "Amount: *{total:,} FCFA*\n\n"
        "📱 Send to: *{numero}*\n"
        "📸 Then post the *screenshot* in the WhatsApp group.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.paiement_periodes": " ({n} periods)",
    "membre.paiement_cotisation": (
        "💳 *CONTRIBUTION PAYMENT{avance}*\n"
        "Tontine: *{nom}*\n"
        "Amount: *{total:,} FCFA*\n\n"
        "📱 Send *{mise:,} FCFA* to your admin's collection number.\n"
        "📸 Then post the screenshot in the WhatsApp group.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.erreur_paiement": "❌ Payment error. Contact an admin.",
    "membre.signalement": ("🎧 *CUSTOMER SERVICE*\n"
                           "Write your message in one go: it will be recorded for customer service.\n"
                           "_Type *0* to cancel._"),
    "membre.signalement_annule": "↩️ Cancelled, nothing was sent to customer service.\n_Type *menu*_",
    "membre.signalement_erreur": ("❌ Your message could not be recorded. "
                                  "Try again in a moment by sending it here."),
    "membre.signalement_ok": ("✅ *Complaint no. {num}* recorded for *Katechon OS customer service*. "
                              "Answer within 24h.\n_Type *menu*_"),
    "membre.tg_momo_intro": (
        "📱 *Mobile Money payout number*\n"
        "Your account is linked to Telegram: this is the number that receives your payout.\n\n"
        "Send the operator and the number, for example *MTN 6XXXXXXXX*.\n"
        "Type *0* to cancel."
    ),
    "membre.momo_illisible": ("❌ Number or operator not recognised. Example: *MTN 6XXXXXXXX*\n"
                              "Type *0* to cancel."),
    "membre.tg_momo_confirm": ("Your payout will be sent to *{numero}* ({operateur} Money).\n\n"
                               "Are you sure this is the right number?\n"
                               "Reply *YES* to confirm, or *0* to cancel."),
    "membre.tg_momo_annule": "❌ Cancelled, your number has not changed.\n_Type *menu*_",
    "membre.tg_momo_ok": "✅ Payout number saved: *{numero}*.\n_Type *menu*_",
    "membre.chgnum_intro": (
        "📱 *CHANGE OF NUMBER*\n"
        "Fee: *{frais:,} FCFA* (one time only)\n\n"
        "⚠️ *Warning:* your old number will be deactivated.\n\n"
        "Enter your *new* Mobile Money number:\n"
        "Format: +237XXXXXXXXX\n\n"
        "Type *0* to cancel."
    ),
    "membre.chgnum_invalide": "❌ Invalid Cameroonian number.\nFormat: *+2376XXXXXXXX*",
    "membre.chgnum_meme": "❌ This is already your current number.",
    "membre.chgnum_banni": "❌ Banned account — number change not possible.",
    "membre.chgnum_doublon": "❌ This number is already used by another member.",
    "membre.chgnum_confirm": (
        "📱 *CONFIRMATION*\n\n"
        "Old number: {ancien}\n"
        "New number: *{nouveau}*\n\n"
        "Fee: *{frais:,} FCFA*\n\n"
        "Are you sure this is the right number?\n"
        "Type *YES* to confirm and get the payment details.\n"
        "Type *0* to cancel."
    ),
    "membre.chgnum_oui_ou_0": "❌ Type *YES* to confirm or *0* to cancel.",
    "membre.chgnum_paiement": (
        "💳 *NUMBER CHANGE PAYMENT*\n"
        f"{_SEP}\n\n"
        "Amount: *{frais:,} FCFA*\n\n"
        "📱 Send *{frais:,} FCFA* to:\n"
        "   MTN: *{mtn}*\n"
        "   Orange: *{orange}*\n\n"
        "📸 Send the screenshot to this bot in a private message.\n"
        "   Required reference in the message: `{ref}`\n\n"
        "Once confirmed, your account will move to *{nouveau}*.\n\n"
        "_Katechon OS — BADF Ltd_"
    ),
    "membre.aide": (
        "ℹ️ *HELP — KATECHON OS*\n"
        f"{_SEP}\n"
        "📱 MTN: *✱126✱AMOUNT✱CODE#* (MTN)\n"
        "📱 Orange: *#150✱AMOUNT✱CODE#* (Orange)\n\n"
        "Quick commands:\n"
        "• *menu* → Main menu\n"
        "• *mon rang* → Your position\n"
        "• *ma caution* → Deposit held\n"
        "• *LANG* → Change language\n"
        f"{_SEP}"
    ),
    "membre.rang_non_inscrit": "❌ You are not registered yet. Type *menu*.",
    "membre.rang_vide": (
        "ℹ️ *MY RANK*\n"
        "You have no upcoming payout.\n"
        "If you have just joined, contact an admin.\n"
        "_Type *menu*_"
    ),
    "membre.rang_titre": f"📅 *MY RANK — KATECHON OS*\n{_SEP}",
    "membre.rang_ligne": (
        "🏦 *{nom}* — Cycle {cycle}\n"
        "   📌 You are *no. {ordre}* on the list\n"
        "   👥 People before you: *{avant}*\n"
        "   💰 Estimated payout: *{net:,} FCFA* (net)\n"
        "   🔒 Deposit: {caution:,} FCFA ({pct}%) will be held\n"
        "   _(released as long as you keep contributing)_"
    ),
    "membre.caution_non_inscrit": "❌ You are not registered. Type *menu*.",
    "membre.caution_vide": (
        "🔒 *MY DEPOSIT*\n"
        "No deposit recorded.\n"
        "The deposit is taken when you receive your payout.\n"
        "_Type *menu*_"
    ),
    "membre.caution_titre": f"🔒 *MY DEPOSIT — KATECHON OS*\n{_SEP}\n💰 Total held: *{{total:,}} FCFA*\n",
    "membre.caution_condition": "Released once you have contributed for the *{n}* remaining member(s)",
    "membre.caution_ligne": "{icone} *{nom}* — {statut}\n   {montant:,} FCFA ({pct}%) | Payout: {date}\n",
    "membre.caution_ligne_condition": "   _{condition}_",
    "membre.caution_pied": (
        f"{_SEP}\n"
        "ℹ️ The deposit is seized if you stop contributing after receiving your payout.\n"
        "_Type *menu*_"
    ),
    "membre.aucune_tontine_active": "❌ No active tontine.\n_Type *menu*_",
    "membre.choisir_titre": "💳 *CHOOSE YOUR TONTINE*\n",
    "membre.choisir_ligne": "{i}. {nom} — {total:,} FCFA (x{n})",
    "membre.choisir_pied": "\nType the *number* or *0* to cancel.",

    "tg.numero": _NUMERO_EN,
    "tg.lien_invalide": "❌ Invalid or expired invitation link. Ask your admin for a new link.",
    "tg.inscription_impossible": "❌ Registration not possible. Contact your admin.",
    "tg.bienvenue": f"👋 Welcome to *{{nom}}*!\n\n{_NUMERO_EN}",
    "tg.delai": "⏱ Time is up. Click your tontine's invitation link again.",
    "tg.recommence": f"All right, let's start again.\n\n{_NUMERO_EN}",
    "tg.illisible": f"❌ Number or operator not recognised.\n\n{_NUMERO_EN}",
    "tg.propose": ("Your payout will be sent to *{numero}* ({operateur} Money).\n\n"
                   "Are you sure this is the right number?\n"
                   "Reply *YES* to confirm, or anything else to correct it."),
    "tg.compte_introuvable": "❌ Your account cannot be found. Click the invitation link again.",
    "tg.tontine_fermee": "❌ This tontine is no longer open for registration.",
    "tg.inscrit": "✅ You are registered in *{nom}*.\n_Type *menu*_",
    "tg.prenom": ("👋 Welcome to *{nom}*!\n\n"
                  "You will be registered under the first name *{prenom}*.\n"
                  "Is that right? Reply *YES*, or type your first name."),
    "tg.prenom_relu": ("You will be registered under the first name *{prenom}*.\n"
                       "Is that right? Reply *YES*, or type your first name."),
    "tg.prenom_demande": "👋 Welcome to *{nom}*!\n\nType your first name to register.",
    "tg.prenom_invalide": ("❌ First name not recognised (letters only, at least 3 characters).\n"
                           "Type your first name."),
}

# Valeurs brutes de la base affichées aux membres : en français, la valeur elle-même
# (le texte d'aujourd'hui ne change pas) ; en anglais, un libellé.
_LIBELLES_EN = {
    "statut": {"Actif": "Active", "Suspendu_global": "Suspended", "Banni": "Banned",
               "En_attente_kyc": "Pending", "Pause": "Paused"},
    "type_tontine": {"Journaliere": "day", "Hebdomadaire": "week", "Mensuelle": "month"},
    "transaction": {"Cotisation": "Contribution", "Bouffage": "Payout"},
    "caution": {"Bloquee": "Held", "Liberee": "Released", "Saisie": "Seized"},
}

_FR.update(FR_MEMBRE)
_EN.update(EN_MEMBRE)

FR = MappingProxyType(_FR)
EN = MappingProxyType(_EN)


def _langue(lang) -> str:
    lang = (lang or "").strip().lower() if isinstance(lang, str) else ""
    return lang if lang in LANGUES else "fr"


def t(cle: str, lang=None, **champs) -> str:
    """Le texte `cle` dans la langue demandée, repli sur le français. KeyError si la
    clé n'existe pas du tout."""
    texte = EN.get(cle) if _langue(lang) == "en" else None
    if texte is None:
        texte = FR[cle]
    return texte.format(**champs) if champs else texte


def libelle(categorie: str, valeur, lang=None) -> str:
    """Valeur brute (statut, type de tontine...) telle qu'affichée : inchangée en
    français, traduite en anglais quand un libellé existe."""
    if _langue(lang) == "en":
        return _LIBELLES_EN.get(categorie, {}).get(valeur, valeur)
    return valeur
