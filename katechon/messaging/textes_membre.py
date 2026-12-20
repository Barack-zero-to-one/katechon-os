"""
Messages privés envoyés à un membre (reçus, cotisations, bouffage, cautions,
suspensions, cas difficiles), en français et en anglais.

Le français est le texte d'origine, identique à l'octet près. i18n.py fusionne ces
deux dictionnaires dans FR et EN ; on les lit toujours avec t(cle, lang, **champs).
"""

from katechon.messaging.style import SEP

_S24 = "━" * 24
_S26 = "━" * 26
_S31 = "━" * 31
_PRO = "_Katechon OS, BADF Ltd_"
_BADF = "_KATECHON OS, BADF Ltd_"

FR_MEMBRE = {
    # ── Reçus (webhook) ──────────────────────────────────────────────────────
    "recu.abandonne": ("⚠️ *Votre reçu n'a pas pu être enregistré* après plusieurs essais.\n\n"
                       f"Merci de le renvoyer dans ce groupe.\n\n{_PRO}"),
    "recu.telechargement": "❌ Impossible de télécharger le reçu. Renvoyez le screenshot.",
    "recu.refuse": ("⚠️ *Reçu refusé*\n\n"
                    "Ce reçu a déjà été utilisé par un autre membre.\n"
                    "Votre tour est déplacé en fin de liste : nouvelle date de bouffage *{date}*.\n\n"
                    f"{_PRO}"),
    "recu.refuse_preuve": ("🚨 *Capture refusée*\n\n"
                           "Cette capture reprend un reçu déjà envoyé par un autre membre le {date_orig}.\n\n"
                           "*Preuve :*\n{preuve}\n\n"
                           "Votre tour est déplacé en fin de liste : nouvelle date de bouffage *{date}*.\n\n"
                           f"{_PRO}"),
    "recu.fausse_capture": ("🚨 *Capture refusée*\n\n"
                            "Cette capture reprend un reçu déjà envoyé par un autre membre le {date_orig}.\n\n"
                            "*Preuve :*\n{preuve}\n\n"
                            f"{_PRO}"),
    "recu.date_a_confirmer": "à confirmer par l'admin",
    "recu.non_inscrit": ("❓ Vous n'êtes pas encore enregistré.\n\n"
                         f"Tapez *menu* pour commencer votre inscription.\n\n{_PRO}"),
    "recu.compte_statut": "🚫 Compte *{statut}*. Contactez votre admin.",
    "recu.non_configuree": ("⚠️ *Reçu reçu mais tontine non configurée*\n\n"
                            "Votre groupe n'est pas encore lié à une tontine active.\n"
                            f"Contactez votre admin.\n\n{_PRO}"),
    "recu.deuxieme": ("⚠️ *Attention, {nom}*\n\n"
                      "Vous avez déjà soumis un screenshot aujourd'hui.\n"
                      f"Votre nouveau reçu a été transmis à l'admin pour vérification.\n\n{_PRO}"),
    "recu.trop_de_captures": ("⚠️ *Trop de reçus aujourd'hui, {nom}*\n\n"
                              "Vous avez déjà envoyé {nb} reçus aujourd'hui.\n"
                              "Celui-ci n'est pas enregistré : attendez que votre admin les vérifie.\n\n"
                              f"{_PRO}"),
    "recu.erreur": ("⚠️ *Erreur technique, {nom}*\n\n"
                    "Votre reçu a été reçu mais n'a pas pu être enregistré.\n"
                    f"Contactez votre admin.\n\n{_PRO}"),
    "recu.places": "\n📋 *{nb} places* × {mise:,} FCFA = *{total:,} FCFA*",
    "recu.deja_recu": "📸 Ce reçu est déjà enregistré et attend la validation de l'admin. Inutile de le renvoyer.",
    "recu.deja_valide": "✅ Ce reçu est déjà validé (*{montant:,} FCFA*). Inutile de le renvoyer.",
    "recu.trop_ancien": ("❌ *Capture refusée*\n\n"
                         "Ce reçu est daté du *{date}* : il a plus de 24 h.\n"
                         "Envoyez la capture de votre paiement du jour."),
    "recu.date_future": ("❌ *Capture refusée*\n\n"
                         "Ce reçu est daté du *{date}*, une date à venir : il n'est pas valable.\n"
                         "Envoyez la capture de votre paiement du jour."),
    "recu.avance": "\n📅 *{n} périodes* payées d'un coup.",
    "recu.enregistre": ("📸 *Reçu enregistré, {nom}*\n\n"
                        "Bonjour *{membre}*,{places}\n\n"
                        "Votre reçu de *{montant:,} FCFA* a été transmis à votre admin.\n\n"
                        f"Vous serez notifié dès validation.\n\n{_PRO}"),
    "recu.enregistre_ecart": ("📸 *Reçu enregistré, {nom}*\n\n"
                              "Bonjour *{membre}*,{places}\n\n"
                              "Votre reçu montre *{lu:,} FCFA* alors que *{attendu:,} FCFA* sont attendus.\n"
                              "Il a été transmis à votre admin, qui vérifiera le paiement.\n\n"
                              f"Vous serez notifié dès validation.\n\n{_PRO}"),
    "recu.enregistre_non_lu": ("📸 *Reçu enregistré, {nom}*\n\n"
                               "Bonjour *{membre}*,{places}\n\n"
                               "Votre reçu a été transmis à votre admin.\n"
                               "Le montant n'a pas pu être lu : votre admin le vérifie (*{attendu:,} FCFA* attendus).\n\n"
                               f"Vous serez notifié dès validation.\n\n{_PRO}"),

    # ── Cotisations (paiement) ───────────────────────────────────────────────
    "cotis.confirmee": (f"✅ *COTISATION CONFIRMÉE, {{nom}}*\n{_S26}\n\n"
                        "Bonjour *{membre}*,\n\n"
                        "Votre cotisation de *{montant:,} FCFA* a été confirmée et enregistrée.\n\n"
                        f"{_PRO}"),
    "cotis.retard": (f"⚠️ *COTISATION EN RETARD, {{nom}}*\n{_S24}\n\n"
                     "Votre cotisation a été enregistrée ✅, mais elle est "
                     "arrivée après l'heure limite (*{h_lim}*).\n\n"
                     "📌 *Conséquences :*\n"
                     "• Pénalité IRA : *{ira:,} FCFA* ajoutée à votre dette "
                     "({pct}% de la mise"),
    "cotis.retard_par_jour": " +{pct}%/jour",
    "cotis.retard_plafond": ", *plafond atteint*",
    "cotis.retard_mulligan": ("• 🎟️ *Retard réseau toléré* (1/cycle) : votre bonus de "
                              "ponctualité et votre position sont *préservés*. "
                              "Un 2e retard ce cycle vous éjecte.\n"),
    "cotis.retard_ejecte": "• ❌ *2e retard du cycle* : éjecté du bonus de ponctualité.\n",
    "cotis.retard_reclasse": "• Reclassement : *position {avant}* → *position {apres}*",
    "cotis.retard_date": ", nouvelle date de bouffage : *{date}*",
    "cotis.retard_pied": f"\n💡 Payez avant *{{h_lim}}* pour éviter ces pénalités.\n\n{_PRO}",
    "cotis.rejetee": ("❌ *COTISATION REJETÉE*\n\n"
                      "Bonjour *{membre}*,\n\n"
                      "Votre soumission a été rejetée par l'admin.\n"
                      "{raison}\n\n"
                      "Veuillez vérifier que vous avez :\n"
                      "• Payé le bon montant\n"
                      "• Payé sur le bon numéro\n"
                      "• Envoyé le bon screenshot\n\n"
                      f"Puis soumettez à nouveau dans le groupe.\n\n{_PRO}"),
    "cotis.rejetee_raison": "Raison : {raison}",
    "cotis.rappel": (f"⏰ *RAPPEL COTISATION, {{nom}}*\n{_S26}\n"
                     "Bonjour *{membre}*,\n\n"
                     "Votre cotisation de *{montant:,} FCFA* n'a pas encore été enregistrée.\n\n"
                     "📸 Effectuez votre virement vers le numéro de votre admin,\n"
                     "   puis envoyez le *screenshot de confirmation* dans le groupe.\n\n"
                     "⏱ Heure limite : *{h_lim}*\n"
                     "💸 Passé ce délai : IRA *{pct}% de la mise* dès le retard "
                     "+{pct_jour}%/jour (plafond {plafond}%)"),

    # ── Avis de déblocage du bouffage (paiement) ─────────────────────────────
    "bouf.tete": (f"🎉 *AVIS DE DÉBLOCAGE DE CAGNOTTE*\n*{{nom}}*, BADF Ltd\n{SEP}\n\n"
                  "*I. DÉCOMPTE FINANCIER*\n\n"),
    # Les montants sont dans {bloc} (style.montants) : des colonnes à chasse fixe.
    "bouf.dec_penal": "{bloc}\n\n*II. DÉTAIL*\n\n",
    "bouf.dec_penal_caution": ("  Caution de *{caution:,} FCFA* : retenue par l'admin, "
                               "restituée en fin de cycle si vous continuez à cotiser normalement.\n"),
    "bouf.dec_penal_dettes": ("  Pénalités/dettes de *{penal:,} FCFA* : réglées sur "
                              "cette cagnotte, ne sont *pas* restituées (IRA de retard et/ou "
                              "cotisations manquantes).\n\n"),
    "bouf.dec_simple": "{bloc}\n\n",
    "bouf.dec_caution": ("{bloc}\n\n"
                         "*II. CAUTION*\n\n"
                         "  La caution de *{caution:,} FCFA* est retenue par l'admin.\n"
                         "  Elle vous sera restituée à la fin du cycle si vous\n"
                         "  continuez à cotiser normalement.\n\n"),
    "bouf.instructions": "*{num}. INSTRUCTIONS*\n\n",
    "bouf.numero_connu": ("  Votre bouffage sera versé sur votre numéro enregistré :\n\n"
                          "    *{numero}*\n\n"
                          "  Vous n'avez rien à envoyer.\n\n"),
    "bouf.envoyer_numero": ("  Envoyez votre numéro Mobile Money, précédé de l'opérateur :\n\n"
                            "    *MTN +237690XXXXXX*\n"
                            "  ou\n"
                            "    *ORANGE +237699XXXXXX*\n\n"
                            "  ⏱ Vous avez *2 heures* pour répondre.\n\n"),
    "bouf.pied": f"{SEP}\n_Réf. COBAC R-2019/01, KATECHON OS_",
    "bouf.format": ("❌ Format non reconnu.\nPrécisez l'opérateur, exemples :\n"
                    "• *MTN 6XXXXXXXX*\n• *ORANGE 6XXXXXXXX*"),
    "bouf.deja_traite": "ℹ️ Ce bouffage a déjà été traité.",
    "bouf.erreur": "❌ Erreur technique. Réessayez ou contactez votre admin.",
    "bouf.numero_ok": ("✅ Numéro enregistré : *{numero}*\n\n"
                       "Votre admin va effectuer le virement sous peu. "
                       "Vous recevrez une confirmation dès réception."),
    "bouf.vire": ("✅ *VIREMENT EFFECTUÉ, {nom}*\n\n"
                  "Bonjour *{membre}*,\n\n"
                  "Votre bouffage de *{montant:,} FCFA* a été viré sur votre numéro Mobile Money.\n\n"
                  "Vérifiez la réception sur votre téléphone.\n\n"
                  f"Merci de continuer à cotiser normalement.\n\n{_PRO}"),
    "bouf.vire_force": ("✅ *VIREMENT EFFECTUÉ, {nom}*\n\n"
                        "*{montant:,} FCFA* ont été envoyés sur *{numero}*\n"
                        "Réf : `{ref}`\n\n"
                        f"{_BADF}"),

    # ── Bordereau de bouffage (jobs) ─────────────────────────────────────────
    "bord.tete": (f"🧾 *BORDEREAU DE BOUFFAGE*\n{SEP}\n"
                  "*{membre}*\n"
                  "{nom}, Cycle {cycle}\n\n"),
    "bord.caution": ("\n🔒 *Caution {pct}%*\n"
                     "   _Cette caution n'est pas perdue._\n"
                     "   _Elle vous sera rendue intégralement_\n"
                     "   _à la fin du cycle si vous continuez_\n"
                     "   _à cotiser jusqu'au bout._\n"),
    "bord.ira": ("\n⏰ *Pénalités IRA*\n"
                 "   _{pct}% de la mise par retard (minimum {plancher} FCFA),_\n"
                 "   _+{jour}%/jour, plafond {plafond}% de la mise,_\n"
                 "   _sur vos cotisations passées._\n"),
    "bord.cotis": ("\n📋 *Cotisations dues*\n"
                   "   _{nb} cotisation(s) non payée(s)_\n"
                   "   _× {mise:,} FCFA chacune._\n"),
    "bord.pied": (f"\n{SEP}\n"
                  "💵 L'administrateur va vous virer *{net:,} FCFA*\n"
                  "sur votre Mobile Money dans les prochaines heures.\n\n"
                  f"{_PRO}"),
    # ── Libellés des blocs de montants (style.montants), 16 caractères au plus ──
    "arg.brut": "Cagnotte brute",
    "arg.caution": "Caution",
    "arg.caution_pct": "Caution {pct}%",
    "arg.penal": "Pénalités/dettes",
    "arg.ira": "Pénalités IRA",
    "arg.cotis": "Cotisations dues",
    "arg.net": "MONTANT NET",
    "arg.net_recevoir": "NET À RECEVOIR",
    "arg.reste": "Reste dû",

    # ── Cautions (paiement, jobs) ────────────────────────────────────────────
    "caution.liberee_cycle": ("🔓 *CAUTION LIBÉRÉE, {nom}*\n\n"
                              "Fin du cycle {cycle}.\n"
                              "Votre caution de *{montant:,} FCFA* est libérée.\n"
                              f"Votre admin va vous la reverser.\n\n{_PRO}"),
    "caution.liberee_honore": (f"🔓 *CAUTION LIBÉRÉE, {{nom}}*\n{_S31}\n\n"
                               "Félicitations *{membre}* !\n\n"
                               "Vous avez honoré toutes vos cotisations jusqu'à la fin du cycle.\n"
                               "Votre caution de *{montant:,} FCFA* est libérée.\n\n"
                               f"Votre admin va vous la reverser.\n\n{_BADF}"),
    "caution.liberee": ("🔓 *CAUTION LIBÉRÉE !*\n"
                        "Félicitations {membre} !\n"
                        "Votre caution de *{montant:,} FCFA* est libérée.\n"
                        "Merci de votre sérieux 🙏"),
    "caution.saisie": (f"🔴 *CAUTION SAISIE, {{nom}}*\n{_S31}\n\n"
                       "Votre caution de *{montant:,} FCFA* a été saisie.\n"
                       "Motif : _{raison}_\n\n"
                       "*Utilisation :*\n"
                       "  ▪ Cotisations manquantes couvertes : *{compense:,} FCFA*\n"
                       "  ▪ Reversé à BADF Ltd : *{reliquat:,} FCFA*\n\n"),
    "caution.saisie_reste": ("⚠️ Il reste *{reste:,} FCFA* non couverts "
                             "enregistrés comme dette à votre charge.\n\n"),
    "caution.couvre_tout": ("Caution ({caution:,} FCFA) couvre toutes les dettes.\n"
                            "Reversé au membre : *{solde:,} FCFA*"),
    "caution.couvre_partiel": ("Caution ({caution:,} FCFA) couvre partiellement.\n"
                               "Dette résiduelle enregistrée : *{reste:,} FCFA*"),
    "caution.decision_suspect": (f"⚖️ *DÉCISION ADMINISTRATIVE, {{nom}}*\n{_S31}\n\n"
                                 "Votre bouffage a été suspendu pour comportement suspect "
                                 "et n'a pas été débloqué par l'administration.\n\n"
                                 "Vos dettes ont été prélevées sur votre caution.\n"
                                 "{couverture}\n\n"
                                 "Votre compte est suspendu. Contactez votre admin "
                                 f"pour régulariser votre situation.\n\n{_BADF}"),

    # ── Suspensions, fugue, cas difficiles ───────────────────────────────────
    "compte.suspendu_retard": ("🔴 *COMPTE SUSPENDU, {nom}*\n\n"
                               "Vous n'avez pas cotisé depuis plus de 72h.\n\n"
                               "Pour vous réactiver, payez *{frais:,} FCFA*\n"
                               "Code : *REACTIV*\n\n"
                               "⚠️ Sans régularisation sous 48h, votre caution sera saisie."),
    "compte.bloque": ("🔴 *COMPTE BLOQUÉ, BADF Ltd*\n"
                      "Tontine : {nom}\n"
                      "Non-paiement depuis *{jours} jours* après bouffage.\n"
                      "Dû : *{du:,} FCFA*\n\n"
                      "Votre caution sera saisie sous 24h.\n\n"),
    "compte.avertissement": ("⚠️ *AVERTISSEMENT, KATECHON OS*\n"
                             "Tontine : {nom}\n"
                             "Vous n'avez pas cotisé depuis {jours}j après votre bouffage.\n"
                             "Dû : *{du:,} FCFA*\n\n"
                             "Contactez votre admin pour régulariser votre situation."),
    "compte.suspendu_admin": ("🔴 *COMPTE SUSPENDU, KATECHON OS*\n"
                              "Raison : {raison}\n"
                              "Régularisez votre situation (réactivation : {frais:,} FCFA).\n"
                              "Payez le code *REACTIV* pour réactiver votre compte."),
    "compte.reactive": "✅ *Compte réactivé, Katechon OS*\nBienvenue de retour !",
    "cas.pause": ("⏸️ *PAUSE ACCORDÉE, {nom}*\n"
                  "Votre cotisation est suspendue jusqu'au *{date}*.\n"
                  "Reprise automatique à cette date."),
    "cas.echelonnement": ("📅 *ÉCHELONNEMENT ACCORDÉ, {nom}*\n"
                          "{nb} tranches de *{montant:,} FCFA*\n"
                          "Payez chaque tranche via le code habituel."),
    "cas.cession": ("🔄 *CESSION DE PLACE, {nom}*\n"
                    "La place de *{cedant}* vous a été cédée.\n"
                    "Vous figurez maintenant dans l'ordre de bouffage."),
    "cas.exoneration": ("✳️ *EXONÉRATION ACCORDÉE, {nom}*\n"
                        "Vos pénalités dans *{nom}* ont été effacées par l'administration."),
    "cas.fin_participation": ("⏹️ *FIN DE PARTICIPATION, {nom}*\n"
                              "Les admins ont décidé de clore votre participation à cette tontine."),
    "cas.reprise": ("▶️ *REPRISE, {nom}*\n"
                    "Votre pause est terminée : vous êtes de nouveau membre actif.\n"
                    "Les cotisations reprennent au prochain jour de collecte."),
    "tour.deplace": ("ℹ️ *Votre tour de bouffage a été déplacé en fin de liste* "
                     "par l'admin de votre tontine{date}\n\n" + _PRO),
    "tour.deplace_date": ".\nNouvelle date : *{date}*.",

    # ── Ajout par un admin (option 11) ───────────────────────────────────────
    "ajout.existant": ("👋 Bienvenue dans *{nom}* !\n"
                       "Vous avez été ajouté à cette tontine par un admin."),
    "ajout.nouveau": ("👋 Bienvenue *{membre}* dans Katechon OS !\n"
                      "Un admin vous a ajouté à la tontine *{nom}*.\n"
                      "Complétez votre KYC en tapant *menu*."),
}

_PRO_EN = _PRO

EN_MEMBRE = {
    "recu.abandonne": ("⚠️ *Your receipt could not be recorded* after several attempts.\n\n"
                       f"Please send it again in this group.\n\n{_PRO_EN}"),
    "recu.telechargement": "❌ The receipt could not be downloaded. Send the screenshot again.",
    "recu.refuse": ("⚠️ *Receipt refused*\n\n"
                    "This receipt has already been used by another member.\n"
                    "Your turn moves to the end of the list: new payout date *{date}*.\n\n"
                    f"{_PRO_EN}"),
    "recu.refuse_preuve": ("🚨 *Screenshot refused*\n\n"
                           "This screenshot reuses a receipt another member already sent on {date_orig}.\n\n"
                           "*Proof:*\n{preuve}\n\n"
                           "Your turn moves to the end of the list: new payout date *{date}*.\n\n"
                           f"{_PRO_EN}"),
    "recu.fausse_capture": ("🚨 *Screenshot refused*\n\n"
                            "This screenshot reuses a receipt another member already sent on {date_orig}.\n\n"
                            "*Proof:*\n{preuve}\n\n"
                            f"{_PRO_EN}"),
    "recu.date_a_confirmer": "to be confirmed by the admin",
    "recu.non_inscrit": ("❓ You are not registered yet.\n\n"
                         f"Type *menu* to start your registration.\n\n{_PRO_EN}"),
    "recu.compte_statut": "🚫 Account *{statut}*. Contact your admin.",
    "recu.non_configuree": ("⚠️ *Receipt received but tontine not set up*\n\n"
                            "Your group is not linked to an active tontine yet.\n"
                            f"Contact your admin.\n\n{_PRO_EN}"),
    "recu.deuxieme": ("⚠️ *Attention, {nom}*\n\n"
                      "You have already sent a screenshot today.\n"
                      f"Your new receipt has been sent to the admin for checking.\n\n{_PRO_EN}"),
    "recu.trop_de_captures": ("⚠️ *Too many receipts today, {nom}*\n\n"
                              "You have already sent {nb} receipts today.\n"
                              "This one is not recorded: wait for your admin to check them.\n\n"
                              f"{_PRO_EN}"),
    "recu.erreur": ("⚠️ *Technical error, {nom}*\n\n"
                    "Your receipt arrived but could not be recorded.\n"
                    f"Contact your admin.\n\n{_PRO_EN}"),
    "recu.places": "\n📋 *{nb} seats* × {mise:,} FCFA = *{total:,} FCFA*",
    "recu.deja_recu": "📸 This receipt is already recorded and waits for the admin's validation. No need to send it again.",
    "recu.deja_valide": "✅ This receipt is already validated (*{montant:,} FCFA*). No need to send it again.",
    "recu.trop_ancien": ("❌ *Screenshot refused*\n\n"
                         "This receipt is dated *{date}*: it is more than 24 hours old.\n"
                         "Send the screenshot of today's payment."),
    "recu.date_future": ("❌ *Screenshot refused*\n\n"
                         "This receipt is dated *{date}*, a date still to come: it is not valid.\n"
                         "Send the screenshot of today's payment."),
    "recu.avance": "\n📅 *{n} periods* paid at once.",
    "recu.enregistre": ("📸 *Receipt recorded, {nom}*\n\n"
                        "Hello *{membre}*,{places}\n\n"
                        "Your receipt of *{montant:,} FCFA* has been sent to your admin.\n\n"
                        f"You will be notified once it is approved.\n\n{_PRO_EN}"),
    "recu.enregistre_ecart": ("📸 *Receipt recorded, {nom}*\n\n"
                              "Hello *{membre}*,{places}\n\n"
                              "Your receipt shows *{lu:,} FCFA* while *{attendu:,} FCFA* are expected.\n"
                              "It has been sent to your admin, who will check the payment.\n\n"
                              f"You will be notified once it is approved.\n\n{_PRO_EN}"),
    "recu.enregistre_non_lu": ("📸 *Receipt recorded, {nom}*\n\n"
                               "Hello *{membre}*,{places}\n\n"
                               "Your receipt has been sent to your admin.\n"
                               "The amount could not be read: your admin checks it (*{attendu:,} FCFA* expected).\n\n"
                               f"You will be notified once it is approved.\n\n{_PRO_EN}"),

    "cotis.confirmee": (f"✅ *CONTRIBUTION CONFIRMED, {{nom}}*\n{_S26}\n\n"
                        "Hello *{membre}*,\n\n"
                        "Your contribution of *{montant:,} FCFA* has been confirmed and recorded.\n\n"
                        f"{_PRO_EN}"),
    "cotis.retard": (f"⚠️ *LATE CONTRIBUTION, {{nom}}*\n{_S24}\n\n"
                     "Your contribution has been recorded ✅, but it "
                     "arrived after the deadline (*{h_lim}*).\n\n"
                     "📌 *Consequences:*\n"
                     "• IRA penalty: *{ira:,} FCFA* added to your debt "
                     "({pct}% of the stake"),
    "cotis.retard_par_jour": " +{pct}%/day",
    "cotis.retard_plafond": ", *cap reached*",
    "cotis.retard_mulligan": ("• 🎟️ *Network delay tolerated* (1/cycle): your punctuality "
                              "bonus and your position are *kept*. "
                              "A 2nd late payment this cycle removes you.\n"),
    "cotis.retard_ejecte": "• ❌ *2nd late payment this cycle*: removed from the punctuality bonus.\n",
    "cotis.retard_reclasse": "• New position: *position {avant}* → *position {apres}*",
    "cotis.retard_date": ", new payout date: *{date}*",
    "cotis.retard_pied": f"\n💡 Pay before *{{h_lim}}* to avoid these penalties.\n\n{_PRO_EN}",
    "cotis.rejetee": ("❌ *CONTRIBUTION REJECTED*\n\n"
                      "Hello *{membre}*,\n\n"
                      "Your submission was rejected by the admin.\n"
                      "{raison}\n\n"
                      "Please check that you:\n"
                      "• Paid the right amount\n"
                      "• Paid to the right number\n"
                      "• Sent the right screenshot\n\n"
                      f"Then submit again in the group.\n\n{_PRO_EN}"),
    "cotis.rejetee_raison": "Reason: {raison}",
    "cotis.rappel": (f"⏰ *CONTRIBUTION REMINDER, {{nom}}*\n{_S26}\n"
                     "Hello *{membre}*,\n\n"
                     "Your contribution of *{montant:,} FCFA* has not been recorded yet.\n\n"
                     "📸 Send your payment to your admin's number,\n"
                     "   then post the *confirmation screenshot* in the group.\n\n"
                     "⏱ Deadline: *{h_lim}*\n"
                     "💸 After this deadline: IRA *{pct}% of the stake* as soon as you are late "
                     "+{pct_jour}%/day (cap {plafond}%)"),

    "bouf.tete": (f"🎉 *PAYOUT RELEASE NOTICE*\n*{{nom}}*, BADF Ltd\n{SEP}\n\n"
                  "*I. FINANCIAL BREAKDOWN*\n\n"),
    "bouf.dec_penal": "{bloc}\n\n*II. DETAILS*\n\n",
    "bouf.dec_penal_caution": ("  Deposit of *{caution:,} FCFA*: held by the admin, "
                               "returned at the end of the cycle if you keep contributing normally.\n"),
    "bouf.dec_penal_dettes": ("  Penalties/debts of *{penal:,} FCFA*: settled from "
                              "this pot, they are *not* returned (late IRA and/or "
                              "missing contributions).\n\n"),
    "bouf.dec_simple": "{bloc}\n\n",
    "bouf.dec_caution": ("{bloc}\n\n"
                         "*II. DEPOSIT*\n\n"
                         "  The deposit of *{caution:,} FCFA* is held by the admin.\n"
                         "  It will be returned to you at the end of the cycle\n"
                         "  if you keep contributing normally.\n\n"),
    "bouf.instructions": "*{num}. INSTRUCTIONS*\n\n",
    "bouf.numero_connu": ("  Your payout will be sent to your registered number:\n\n"
                          "    *{numero}*\n\n"
                          "  You have nothing to send.\n\n"),
    "bouf.envoyer_numero": ("  Send your Mobile Money number, preceded by the operator:\n\n"
                            "    *MTN +237690XXXXXX*\n"
                            "  or\n"
                            "    *ORANGE +237699XXXXXX*\n\n"
                            "  ⏱ You have *2 hours* to reply.\n\n"),
    "bouf.format": ("❌ Format not recognised.\nSpecify the operator, for example:\n"
                    "• *MTN 6XXXXXXXX*\n• *ORANGE 6XXXXXXXX*"),
    "bouf.deja_traite": "ℹ️ This payout has already been processed.",
    "bouf.erreur": "❌ Technical error. Try again or contact your admin.",
    "bouf.numero_ok": ("✅ Number saved: *{numero}*\n\n"
                       "Your admin will make the transfer shortly. "
                       "You will receive a confirmation once it is sent."),
    "bouf.vire": ("✅ *TRANSFER DONE, {nom}*\n\n"
                  "Hello *{membre}*,\n\n"
                  "Your payout of *{montant:,} FCFA* has been sent to your Mobile Money number.\n\n"
                  "Check that you received it on your phone.\n\n"
                  f"Thank you for continuing to contribute normally.\n\n{_PRO_EN}"),
    "bouf.vire_force": ("✅ *TRANSFER DONE, {nom}*\n\n"
                        "*{montant:,} FCFA* have been sent to *{numero}*\n"
                        "Ref: `{ref}`\n\n"
                        f"{_BADF}"),

    "bord.tete": (f"🧾 *PAYOUT STATEMENT*\n{SEP}\n"
                  "*{membre}*\n"
                  "{nom}, Cycle {cycle}\n\n"),
    "bord.caution": ("\n🔒 *{pct}% deposit*\n"
                     "   _This deposit is not lost._\n"
                     "   _It will be returned to you in full_\n"
                     "   _at the end of the cycle if you keep_\n"
                     "   _contributing until the end._\n"),
    "bord.ira": ("\n⏰ *IRA penalties*\n"
                 "   _{pct}% of the stake per late payment (minimum {plancher} FCFA),_\n"
                 "   _+{jour}%/day, cap {plafond}% of the stake,_\n"
                 "   _on your past contributions._\n"),
    "bord.cotis": ("\n📋 *Missing contributions*\n"
                   "   _{nb} unpaid contribution(s)_\n"
                   "   _× {mise:,} FCFA each._\n"),
    "bord.pied": (f"\n{SEP}\n"
                  "💵 The administrator will send you *{net:,} FCFA*\n"
                  "on your Mobile Money in the next few hours.\n\n"
                  f"{_PRO_EN}"),
    "arg.brut": "Gross pot",
    "arg.caution": "Deposit",
    "arg.caution_pct": "Deposit {pct}%",
    "arg.penal": "Penalties/debts",
    "arg.ira": "IRA penalties",
    "arg.cotis": "Missing contrib.",
    "arg.net": "NET AMOUNT",
    "arg.net_recevoir": "NET TO RECEIVE",
    "arg.reste": "Still owed",

    "caution.liberee_cycle": ("🔓 *DEPOSIT RELEASED, {nom}*\n\n"
                              "End of cycle {cycle}.\n"
                              "Your deposit of *{montant:,} FCFA* is released.\n"
                              f"Your admin will pay it back to you.\n\n{_PRO_EN}"),
    "caution.liberee_honore": (f"🔓 *DEPOSIT RELEASED, {{nom}}*\n{_S31}\n\n"
                               "Congratulations *{membre}*!\n\n"
                               "You paid all your contributions until the end of the cycle.\n"
                               "Your deposit of *{montant:,} FCFA* is released.\n\n"
                               f"Your admin will pay it back to you.\n\n{_BADF}"),
    "caution.liberee": ("🔓 *DEPOSIT RELEASED!*\n"
                        "Congratulations {membre}!\n"
                        "Your deposit of *{montant:,} FCFA* is released.\n"
                        "Thank you for your reliability 🙏"),
    "caution.saisie": (f"🔴 *DEPOSIT SEIZED, {{nom}}*\n{_S31}\n\n"
                       "Your deposit of *{montant:,} FCFA* has been seized.\n"
                       "Reason: _{raison}_\n\n"
                       "*Use:*\n"
                       "  ▪ Missing contributions covered: *{compense:,} FCFA*\n"
                       "  ▪ Paid to BADF Ltd: *{reliquat:,} FCFA*\n\n"),
    "caution.saisie_reste": ("⚠️ *{reste:,} FCFA* remain uncovered and are "
                             "recorded as a debt in your name.\n\n"),
    "caution.couvre_tout": ("Deposit ({caution:,} FCFA) covers all debts.\n"
                            "Paid back to the member: *{solde:,} FCFA*"),
    "caution.couvre_partiel": ("Deposit ({caution:,} FCFA) covers part of the debts.\n"
                               "Remaining debt recorded: *{reste:,} FCFA*"),
    "caution.decision_suspect": (f"⚖️ *ADMINISTRATIVE DECISION, {{nom}}*\n{_S31}\n\n"
                                 "Your payout was held for suspicious behaviour "
                                 "and was not released by the administration.\n\n"
                                 "Your debts were taken from your deposit.\n"
                                 "{couverture}\n\n"
                                 "Your account is suspended. Contact your admin "
                                 f"to settle your situation.\n\n{_BADF}"),

    "compte.suspendu_retard": ("🔴 *ACCOUNT SUSPENDED, {nom}*\n\n"
                               "You have not contributed for more than 72h.\n\n"
                               "To reactivate, pay *{frais:,} FCFA*\n"
                               "Code: *REACTIV*\n\n"
                               "⚠️ Without settlement within 48h, your deposit will be seized."),
    "compte.bloque": ("🔴 *ACCOUNT BLOCKED, BADF Ltd*\n"
                      "Tontine: {nom}\n"
                      "No payment for *{jours} days* after your payout.\n"
                      "Due: *{du:,} FCFA*\n\n"
                      "Your deposit will be seized within 24h.\n\n"),
    "compte.avertissement": ("⚠️ *WARNING, KATECHON OS*\n"
                             "Tontine: {nom}\n"
                             "You have not contributed for {jours} days after your payout.\n"
                             "Due: *{du:,} FCFA*\n\n"
                             "Contact your admin to settle your situation."),
    "compte.suspendu_admin": ("🔴 *ACCOUNT SUSPENDED, KATECHON OS*\n"
                              "Reason: {raison}\n"
                              "Settle your situation (reactivation: {frais:,} FCFA).\n"
                              "Pay with the code *REACTIV* to reactivate your account."),
    "compte.reactive": "✅ *Account reactivated, Katechon OS*\nWelcome back!",
    "cas.pause": ("⏸️ *PAUSE GRANTED, {nom}*\n"
                  "Your contributions are paused until *{date}*.\n"
                  "They restart automatically on that date."),
    "cas.echelonnement": ("📅 *INSTALMENT PLAN GRANTED, {nom}*\n"
                          "{nb} instalments of *{montant:,} FCFA*\n"
                          "Pay each instalment with the usual code."),
    "cas.cession": ("🔄 *SEAT TRANSFER, {nom}*\n"
                    "*{cedant}*'s seat has been transferred to you.\n"
                    "You are now in the payout order."),
    "cas.exoneration": ("✳️ *EXEMPTION GRANTED, {nom}*\n"
                        "Your penalties in *{nom}* have been cleared by the administration."),
    "cas.fin_participation": ("⏹️ *END OF PARTICIPATION, {nom}*\n"
                              "The admins decided to end your participation in this tontine."),
    "cas.reprise": ("▶️ *RESUMED, {nom}*\n"
                    "Your pause is over: you are an active member again.\n"
                    "Contributions restart on the next collection day."),
    "tour.deplace": ("ℹ️ *Your payout turn has been moved to the end of the list* "
                     "by your tontine's admin{date}\n\n" + _PRO_EN),
    "tour.deplace_date": ".\nNew date: *{date}*.",

    "ajout.existant": ("👋 Welcome to *{nom}*!\n"
                       "An admin added you to this tontine."),
    "ajout.nouveau": ("👋 Welcome *{membre}* to Katechon OS!\n"
                      "An admin added you to the tontine *{nom}*.\n"
                      "Complete your KYC by typing *menu*."),
}
