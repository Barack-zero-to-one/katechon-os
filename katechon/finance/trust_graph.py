"""
Trust Graph : score de risque de fugue post-bouffage (10 caractéristiques
comportementales), alerte quotidienne avant les bouffages, commandes admin
« risque » et « cas ».

Extrait de barack_corp_v9_18.py sans changement de comportement. Dépend de
db.py, health.py, audit.py et whatsapp.py, jamais du bot. Le job de
versement notifier_prochain_bouffage reste dans le bot et appelle
calculer_score_risque_fugue.
"""
import logging
from datetime import datetime, time, timedelta, timezone

from katechon.core.audit import log_audit
from katechon.core.db import get_conn, q, release_conn, fetchone, fetchall
from katechon.core.health import healed
from katechon.finance.ira_engine import IRA_GRACE_MIN
from katechon.messaging.whatsapp import wa_prive, wa_owner
from katechon.messaging.i18n import t as _t

__all__ = [
    "_update_score_confiance", "POIDS_MAX_TRUST_GRAPH", "_agreger_score_risque_fugue",
    "calculer_score_risque_fugue", "alerter_risques_bouffage_imminent",
    "commande_admin_score_risque", "commande_admin_cas_difficile",
    "commande_admin_cas_resolu", "lever_pauses_echues", "message_pause_refusee",
    "VERSION_MODELE", "journaliser_score", "enregistrer_issue", "bilan_trust_graph", "texte_faits",
    "decision_admin", "texte_reponse_admin", "argent_en_jeu", "texte_argent", "probabilite_mesuree",
    "calibrage_par_tranche", "ligne_pourcentage",
]

log = logging.getLogger("BarackCorp")   # même logger que le bot : sortie inchangée

# Calcule un score de risque entre 0 et 100 pour chaque membre dont le
# bouffage approche. Plus le score est élevé, plus la probabilité de fugue
# post-bouffage est haute. Permet à l'admin d'agir AVANT.
#
# Le modèle combine 10 features comportementales (poids bruts, somme 145,
# normalisée sur 100 par _agreger_score_risque_fugue) :
#   1. Régularité historique (variance des intervalles entre soumissions,
#      fenêtre selon la fréquence ; moins de 5 intervalles = 0 point)      25
#   2. Tendance récente (0–30 j contre 30–60 j, et jours de collecte
#      manqués sur les 7 derniers jours : le plus fort des deux)           20
#   3. Score de confiance inversé (hors pénalités du Trust Graph)          15
#   4. Dettes en cours (dette IRA due / capacité mensuelle réelle)         15
#   5. Profondeur d'engagement (ancienneté, nombre de tontines)            10
#   6. Paiements après l'heure limite + grâce IRA (10 dernières soumissions) 10
#   7. Signaux faibles (suspensions, tentatives de fraude)                  5
#   8. Comportement post-bouffage                                          20
#   9. Chute du score de confiance (> 25 pts en 30 j, vrais événements)    10
#  10. Gain à fuir (cotisations encore dues après son tour − caution,
#      rapportées à la cagnotte : maximal en tête de liste, nul en fin)    15
#
# Le score est CONFIDENTIEL : il reste interne (journal, owner). L'admin ne voit
# que la couleur, les faits datés, l'argent en jeu et, une fois réellement mesuré,
# le pourcentage de fuite constaté chez les membres aux mêmes signaux
# (probabilite_mesuree) ; tant qu'il ne l'est pas, aucune ligne de pourcentage.
#
# Les heures de paiement sont celles où le MEMBRE a soumis sa preuve
# (cotisations_manuelles.date_soumission), jamais celle où l'admin l'a
# confirmée. Règle plancher « glissement avant bouffage » : un membre dont le
# bouffage tombe dans les 7 jours et qui a payé moins de la moitié de ses jours
# de collecte des 7 derniers jours est au moins orange (alerte, jamais blocage).
#
# Pondération calibrée sur l'intuition cofondateur — sera affinée par ML
# après 6 mois de données réelles.

def _update_score_confiance(conn, membre_id: int, raison: str,
                            delta: int = 0, set_val: int = None):
    """
    Met à jour score_confiance et logge le changement dans historique_score_confiance.
    delta  : valeur relative (+2, -30, etc.)
    set_val: valeur absolue (0 pour bannissement) — prioritaire sur delta
    """
    row = fetchone(conn, "SELECT score_confiance FROM membres WHERE id=%s", (membre_id,))
    if not row:
        return
    avant = int(row["score_confiance"] or 0)
    if set_val is not None:
        apres = max(0, min(100, int(set_val)))
    else:
        apres = max(0, min(100, avant + int(delta)))
    if avant == apres:
        return
    q(conn, "UPDATE membres SET score_confiance=%s WHERE id=%s", (apres, membre_id))
    q(conn, """INSERT INTO historique_score_confiance
               (membre_id, score_av, score_ap, delta, raison)
               VALUES (%s,%s,%s,%s,%s)""",
      (membre_id, avant, apres, apres - avant, raison))


POIDS_MAX_TRUST_GRAPH = 145  # somme des poids max des 10 features (25+20+15+15+10+10+5+20+10+15)

_WAT = timezone(timedelta(hours=1))           # fuseau de collecte (Africa/Douala, sans heure d'été)
_PERIODES_PAR_MOIS = {"Journaliere": 30, "Hebdomadaire": 52 / 12, "Mensuelle": 1}
FENETRE_JOURS_MANQUES = 7      # jours de collecte récents examinés (feature 2 et plancher)
RECUL_AVANCE_JOURS = 60        # période avant la fenêtre où une avance payée est reportée
SCORE_PLANCHER_GLISSEMENT = 56  # premier score orange

# ── Journal des scores et des issues réelles (mesure du modèle, façon Radar) ──
# Chaque score calculé avant un bouffage est gardé avec ses critères et ses faits ;
# l'issue réelle du tour est enregistrée quand elle devient connue. Le bilan relie
# les deux : précision et rappel mesurés, par niveau et par version du modèle.
VERSION_MODELE = "tg-2026.11-v3"      # à incrémenter à chaque changement de poids ou de règle
# v3 : chaque critère repose sur un fait mesuré. Gain à fuir au lieu de la position,
# historique insuffisant = 0, retard mesuré sur l'heure limite, pénalités du Trust Graph
# exclues de ses propres entrées. Le score reste interne : l'admin ne voit qu'un
# pourcentage constaté sur de vrais membres, et seulement une fois mesuré (probabilite_mesuree).
_FENETRE_REGULARITE = {"Journaliere": 60, "Hebdomadaire": 182, "Mensuelle": 365}
_GRACE_RETARD_MIN = IRA_GRACE_MIN     # un paiement « tardif » est celui qui déclenche l'IRA
BILAN_SEUIL_RESOLUS = 20              # issues connues avant d'afficher un pourcentage


def _wilson(k: int, n: int, z: float = 1.96):
    """Intervalle de Wilson à 95 % de la proportion k/n : (bas, haut)."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    demi = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return max(0.0, centre - demi), min(1.0, centre + demi)


def _tranche(score) -> int:
    return max(0, min(90, int(score or 0) // 10 * 10))


def _pct_fr(x: float) -> str:
    return f"{x * 100:.1f}".replace(".", ",")


def calibrage_par_tranche(conn, tranche=None) -> list:
    """Base du pourcentage montré aux admins, par tranche de 10 points de score, sur la
    version du modèle en service. Chaque tour noté avant son bouffage compte une fois
    (son score le plus haut). Un tour n'entre dans le calcul que s'il est allé à son
    terme : fuite constatée (fugue, caution saisie) ou cycle honoré sans intervention.
    Un tour où l'on est intervenu (DERNIER ou BLOQUER de l'admin, interception,
    bannissement pour fraude, exclusion) est écarté, sauf s'il a fui malgré tout :
    son issue dépend de l'intervention, pas des signaux.
    Lignes : tranche, notes, connues (base du pourcentage), fuites, ecartes."""
    return fetchall(conn, """
        WITH s AS (
            SELECT membre_id, tontine_id, cycle, MAX(score) AS sc
            FROM trust_scores
            WHERE contexte IN ('prediction_0533','bouffage') AND cycle IS NOT NULL AND version_modele = %s
            GROUP BY membre_id, tontine_id, cycle),
        i AS (
            SELECT membre_id, tontine_id, cycle,
                   BOOL_OR(issue IN ('fugue','caution_saisie')) AS fuite,
                   BOOL_OR(issue = 'cycle_honore') AS honore,
                   BOOL_OR(issue IN ('interception','banni_fraude','exclusion')) AS intervention
            FROM trust_issues WHERE cycle IS NOT NULL GROUP BY membre_id, tontine_id, cycle),
        d AS (
            SELECT DISTINCT ts.membre_id, ts.tontine_id, ts.cycle
            FROM trust_retours r JOIN trust_scores ts ON ts.id = r.score_id
            WHERE r.verdict IN ('DERNIER','BLOQUER') AND ts.cycle IS NOT NULL),
        t AS (
            SELECT LEAST(90, (s.sc / 10) * 10) AS tranche,
                   COALESCE(i.fuite, FALSE) AS fuite,
                   COALESCE(i.honore, FALSE) AND NOT COALESCE(i.intervention, FALSE)
                       AND d.membre_id IS NULL AS honore_libre,
                   (COALESCE(i.intervention, FALSE) OR d.membre_id IS NOT NULL)
                       AND NOT COALESCE(i.fuite, FALSE) AS ecarte
            FROM s
            LEFT JOIN i ON i.membre_id = s.membre_id AND i.tontine_id = s.tontine_id AND i.cycle = s.cycle
            LEFT JOIN d ON d.membre_id = s.membre_id AND d.tontine_id = s.tontine_id AND d.cycle = s.cycle)
        SELECT tranche, COUNT(*) AS notes,
               COUNT(*) FILTER (WHERE fuite OR honore_libre) AS connues,
               COUNT(*) FILTER (WHERE fuite) AS fuites,
               COUNT(*) FILTER (WHERE ecarte) AS ecartes
        FROM t
        WHERE (%s::int IS NULL OR tranche = %s::int)
        GROUP BY tranche ORDER BY tranche
    """, (VERSION_MODELE, tranche, tranche))


def probabilite_mesuree(conn, score) -> str:
    """Le pourcentage de fuite d'une personne, CONSTATÉ chez les membres qui avaient les
    mêmes signaux (même tranche de score, même version du modèle) et dont le tour est
    allé à son terme (voir calibrage_par_tranche). Affiché à partir de
    BILAN_SEUIL_RESOLUS issues, avec la fourchette de Wilson à 95 %. En dessous, ou si la
    mesure échoue, renvoie "" : l'appelant n'affiche alors aucune ligne (décision du
    fondateur, 09/12/2026 : « pas encore mesurable » n'apprenait rien à l'admin). Jamais
    d'estimation ; le score lui-même n'apparaît jamais. Les issues, elles, restent
    enregistrées : ce sont elles qui rendront le pourcentage mesurable.
    SAVEPOINT : un échec n'avorte pas la transaction de l'appelant."""
    try:
        q(conn, "SAVEPOINT tg_proba")
        lignes = calibrage_par_tranche(conn, _tranche(score))
        q(conn, "RELEASE SAVEPOINT tg_proba")
    except Exception as e:
        log.warning(f"⚠️ pourcentage de fuite indisponible : {e}")
        try:
            q(conn, "ROLLBACK TO SAVEPOINT tg_proba")
        except Exception:
            pass
        return ""
    r = lignes[0] if lignes else {"connues": 0, "fuites": 0}
    connues, fuites = int(r["connues"] or 0), int(r["fuites"] or 0)
    if connues < BILAN_SEUIL_RESOLUS:
        return ""
    lo, hi = _wilson(fuites, connues)
    return (f"Fuite constatée chez {fuites} des {connues} membres qui avaient les mêmes signaux : "
            f"{round(100 * fuites / connues)} % (fourchette {_pct_fr(lo)} à {_pct_fr(hi)} %).")


def ligne_pourcentage(texte: str, retrait: str = "") -> str:
    """La ligne « 📊 » d'un message admin, ou rien si le pourcentage n'est pas mesuré."""
    return f"{retrait}📊 _{texte}_\n" if texte else ""


ISSUES_MAUVAISES = ("fugue", "caution_saisie", "interception", "banni_fraude", "exclusion")
_RANG = {"vert": 1, "jaune": 2, "orange": 3, "rouge": 4}
_NIVEAU = {v: k for k, v in _RANG.items()}


def journaliser_score(res: dict, membre_id: int, tontine_id: int, contexte: str,
                      passage_id=None, cycle=None):
    """Garde le score, ses critères et ses faits datés dans trust_scores et renvoie
    l'id de la ligne (la référence TG donnée à l'admin), ou None. Connexion propre et
    courte : n'interfère jamais avec la transaction de l'appelant, ne lève jamais, ne
    fait jamais échouer un job."""
    if not res or res.get("niveau") not in _RANG:
        return None
    import json
    conn = None
    try:
        conn = get_conn()
        cur = q(conn, """INSERT INTO trust_scores (membre_id, tontine_id, passage_id, cycle, contexte, score, niveau,
                                                   features, faits, version_modele)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s) RETURNING id""",
                (membre_id, tontine_id, passage_id, cycle, contexte, res.get("score"), res["niveau"],
                 json.dumps(res.get("features") or {}, ensure_ascii=False, default=str),
                 json.dumps(res.get("faits") or [], ensure_ascii=False, default=str), VERSION_MODELE))
        ref = cur.fetchone()[0]
        conn.commit()
        return ref
    except Exception as e:
        log.warning(f"⚠️ journal Trust Graph non écrit m={membre_id} t={tontine_id} : {e}")
        return None
    finally:
        if conn is not None:
            release_conn(conn)


RETOUR_VALIDITE_JOURS = 30   # au-delà, l'alerte est trop ancienne pour un avis utile


DECISIONS_ADMIN = ("DERNIER", "BLOQUER", "LAISSER")


def texte_reponse_admin(ref) -> str:
    """Les trois décisions proposées à l'admin, ou rien sans référence (journal en panne)."""
    if not ref:
        return ""
    return (f"   Réf. *TG-{ref}*. Votre décision :\n"
            f"      ▪ *DERNIER {ref}* : son tour passe en fin de liste, il ne peut plus partir "
            f"avec l'argent des autres\n"
            f"      ▪ *BLOQUER {ref}* : son bouffage est retenu jusqu'à ce que vous le débloquiez\n"
            f"      ▪ *LAISSER {ref}* : il touche normalement, à vos risques et périls\n"
            f"      _Vous pouvez ajouter la raison après la référence._\n")


def _dates_fr(dates: list) -> str:
    """« le 12/12 », « les 12/12, 13/12 et 14/12 » ou « à sa date »."""
    ds = [f"{d:%d/%m}" for d in dates if d]
    if not ds:
        return "à sa date"
    if len(ds) == 1:
        return f"le {ds[0]}"
    return f"les {', '.join(ds[:-1])} et {ds[-1]}"


def decision_admin(wa_admin: str, decision: str, ref: str, raison: str = "") -> str:
    """Décision d'un admin sur une alerte orange ou rouge référencée TG-<id> :
    DERNIER (tour en fin de liste), BLOQUER (bouffage retenu jusqu'à DEBLOQUER, sans
    interception ni saisie automatique) ou LAISSER (à ses risques et périls).
    Réservée aux admins de la tontine du score (ou au owner), sur un tour encore à
    servir et une alerte de moins de RETOUR_VALIDITE_JOURS jours. La décision est
    l'étiquette humaine du modèle (trust_retours) ; une nouvelle remplace l'ancienne."""
    from katechon.core.socle import est_owner, normaliser_numero
    decision = (decision or "").upper()
    ref_txt = (ref or "").strip().upper().removeprefix("TG-").removeprefix("TG")
    if decision not in DECISIONS_ADMIN or not ref_txt.isdigit():
        return ("Usage : *DERNIER <réf>*, *BLOQUER <réf>* ou *LAISSER <réf>* [raison]\n"
                "La référence figure sous chaque alerte, par exemple *TG-1234*.")
    wa = normaliser_numero(wa_admin)
    conn = get_conn()
    try:
        s = fetchone(conn, """SELECT s.id, s.niveau, s.tontine_id, s.passage_id, s.membre_id, m.nom_complet,
                                     m.whatsapp, s.calcule_le < NOW() - %s * INTERVAL '1 day' AS perime
                              FROM trust_scores s JOIN membres m ON m.id = s.membre_id
                              WHERE s.id = %s""", (RETOUR_VALIDITE_JOURS, int(ref_txt)))
        if not s:
            return f"❌ Référence *TG-{ref_txt}* introuvable."
        admin = fetchone(conn, "SELECT 1 AS ok FROM admins_groupe WHERE tontine_id=%s AND whatsapp=%s",
                         (s["tontine_id"], wa))
        if not admin and not est_owner(wa):
            return "❌ Vous n'êtes pas admin de la tontine de cette alerte."
        if s["niveau"] not in ("orange", "rouge"):
            return "❌ Seules les alertes orange ou rouge attendent votre décision."
        if s["perime"]:
            return f"❌ Cette alerte date de plus de {RETOUR_VALIDITE_JOURS} jours : décision non enregistrée."
        if decision == "DERNIER":
            # FORTERESSE : sérialise toute mutation d'ordre de cette tontine (tenu au commit),
            # posé AVANT de lire ses places pour qu'elles ne bougent plus sous nos pieds.
            from katechon.core.db import verrou_ordre_tontine
            verrou_ordre_tontine(conn, s["tontine_id"])
        # La référence vaut pour la PERSONNE : toutes ses places encore à servir du cycle
        # de l'alerte (jours consécutifs), sinon une seule place serait protégée.
        tours = fetchall(conn, """
            SELECT lp.id, lp.ordre, lp.date_bouffage, lp.bloque_admin_le FROM liste_passage lp
            JOIN liste_passage ref ON ref.id = %s
            WHERE lp.tontine_id = ref.tontine_id AND lp.cycle = ref.cycle
              AND lp.membre_id = %s AND lp.statut = 'En_attente'
            ORDER BY lp.ordre FOR UPDATE OF lp""", (s["passage_id"], s["membre_id"])) if s["passage_id"] else []
        if not tours:
            return "❌ Ce tour est déjà servi (ou n'existe plus) : aucune décision possible."
        quand = _dates_fr([x["date_bouffage"] for x in tours])
        plusieurs = len(tours) > 1
        if decision == "DERNIER":
            from katechon.finance.paiement import _deplacer_dans_liste   # import local : paiement importe ce module
            fin = fetchone(conn, """SELECT MAX(lp.ordre) AS o FROM liste_passage lp
                                    JOIN liste_passage ref ON ref.id = %s
                                    WHERE lp.tontine_id = ref.tontine_id AND lp.cycle = ref.cycle
                                      AND lp.statut = 'En_attente'""", (s["passage_id"],))["o"]
            # Chaque place, de la première à la dernière, part au bout : elles y arrivent
            # dans le même ordre, toujours consécutives, chacune avec la date de sa place.
            deja_au_bout = not fetchone(conn, """SELECT 1 AS x FROM liste_passage
                                                 WHERE tontine_id=%s AND cycle=(SELECT cycle FROM liste_passage WHERE id=%s)
                                                   AND statut='En_attente' AND ordre > %s
                                                   AND (membre_id IS DISTINCT FROM %s) LIMIT 1""",
                                        (s["tontine_id"], s["passage_id"], tours[0]["ordre"], s["membre_id"]))
            if deja_au_bout:
                conn.rollback()
                return f"ℹ️ *{s['nom_complet']}* est déjà à la dernière place encore à servir."
            # Tout ou rien : une seule place qui ne bouge pas et rien n'est enregistré,
            # sinon ses places finiraient éparpillées dans la liste.
            for x in tours:
                if not _deplacer_dans_liste(conn, x["id"], fin).get("ok"):
                    conn.rollback()
                    return (f"❌ Déplacement impossible pour *{s['nom_complet']}* : rien n'a bougé. "
                            f"Réessayez *DERNIER {s['id']}* dans un instant.")
            apres = fetchall(conn, "SELECT ordre, date_bouffage FROM liste_passage WHERE id = ANY(%s) ORDER BY ordre",
                             ([x["id"] for x in tours],))
            dates_apres = [x["date_bouffage"] for x in apres if x["date_bouffage"]]
            nouvelle = _dates_fr(dates_apres) if dates_apres else None
            date_membre = ", ".join(f"{d:%d/%m}" for d in dates_apres) or None
            pos = lambda xs: ", ".join(str(x["ordre"]) for x in xs)
            reponse = (f"✅ *{s['nom_complet']}* passe en fin de liste : "
                       f"{'positions' if plusieurs else 'position'} {pos(tours)} → {pos(apres)}"
                       + (f", bouffage {nouvelle}" if nouvelle else "") + ".\n"
                       f"En dernière place, il aura tout cotisé avant de toucher.")
        elif decision == "BLOQUER":
            # Une place déjà retenue garde son heure et l'admin qui l'a retenue.
            q(conn, """UPDATE liste_passage SET bloque_admin_le=NOW(), bloque_admin_par=%s
                       WHERE id = ANY(%s) AND bloque_admin_le IS NULL""", (wa, [x["id"] for x in tours]))
            deja = sum(1 for x in tours if x["bloque_admin_le"])
            debloquer = ", ".join(f"*DEBLOQUER {x['id']}*" for x in tours)
            reponse = (f"⛔ {'Les ' + str(len(tours)) + ' bouffages' if plusieurs else 'Bouffage'} de "
                       f"*{s['nom_complet']}* (prévu{'s' if plusieurs else ''} {quand}) "
                       f"*retenu{'s' if plusieurs else ''}*"
                       + (f", dont {deja} déjà retenu{'s' if deja > 1 else ''}" if deja else "") + ".\n"
                       f"Rien ne sera versé tant que vous ne tapez pas {debloquer} dans le menu admin. "
                       f"Aucune saisie automatique. Pour le passer en fin de liste : *DERNIER {s['id']}*.")
        else:
            a = argent_en_jeu_places(conn, s["tontine_id"], [x["id"] for x in tours])
            reponse = (f"✅ Noté : *{s['nom_complet']}* touche normalement {quand}.\n"
                       f"Décision prise à vos risques et périls ; "
                       f"{'ses cautions' if plusieurs else 'la caution'} de {a.get('caution', 0):,} FCFA "
                       f"{'restent retenues sur ses bouffages' if plusieurs else 'reste retenue sur son bouffage'}.")
        q(conn, """INSERT INTO trust_retours (score_id, admin_wa, verdict, commentaire)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (score_id, admin_wa)
                   DO UPDATE SET verdict = EXCLUDED.verdict, commentaire = EXCLUDED.commentaire,
                                 modifie_le = NOW()""",
          (s["id"], wa, decision, (raison or "").strip()[:500] or None))
        conn.commit()
    finally:
        release_conn(conn)
    log_audit("TRUST_DECISION_ADMIN", f"TG-{s['id']} | {decision} | {s['nom_complet']}", wa)
    if decision == "DERNIER" and s.get("whatsapp"):
        try:
            lang = langue_ou_fr(s["whatsapp"])
            wa_prive(s["whatsapp"], _t("tour.deplace", lang,
                                       date=_t("tour.deplace_date", lang, date=date_membre) if date_membre else "."))
        except Exception as e:
            log.error(f"message tour déplacé TG-{s['id']} : {e}")
    return reponse


def enregistrer_issue(conn, membre_id: int, tontine_id, issue: str, source: str,
                      passage_id=None, cycle=None, details=None) -> None:
    """Issue réelle d'un tour, dans la transaction de l'appelant (atomique avec
    l'événement qui la révèle). SAVEPOINT : un échec n'annule jamais l'événement ;
    un doublon (même membre, tontine, cycle, issue) est ignoré."""
    import json
    try:
        q(conn, "SAVEPOINT tg_issue")
        q(conn, """INSERT INTO trust_issues (membre_id, tontine_id, passage_id, cycle, issue, source, details)
                   VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING""",
          (membre_id, tontine_id, passage_id, cycle, issue, source,
           json.dumps(details or {}, ensure_ascii=False, default=str)))
        q(conn, "RELEASE SAVEPOINT tg_issue")
    except Exception as e:
        log.warning(f"⚠️ issue Trust Graph non écrite m={membre_id} {issue} : {e}")
        try:
            q(conn, "ROLLBACK TO SAVEPOINT tg_issue")
        except Exception:
            pass


def bilan_trust_graph(conn, version=None) -> dict:
    """Pour chaque (membre, tontine, cycle) noté avant son bouffage : le niveau le plus
    haut atteint, relié à l'issue connue. Renvoie, par niveau, le nombre de tours notés,
    de mauvaises et de bonnes issues et d'issues encore inconnues, plus la précision
    (part des orange et rouge résolus qui finissent mal) et le rappel (part des
    mauvaises issues qui avaient été alertées orange ou rouge)."""
    rows = fetchall(conn, """
        WITH s AS (
            SELECT membre_id, tontine_id, cycle,
                   MAX(CASE niveau WHEN 'rouge' THEN 4 WHEN 'orange' THEN 3 WHEN 'jaune' THEN 2 ELSE 1 END) AS rang
            FROM trust_scores
            WHERE contexte IN ('prediction_0533', 'bouffage') AND cycle IS NOT NULL
              AND (%s::text IS NULL OR version_modele = %s)
            GROUP BY membre_id, tontine_id, cycle),
        i AS (
            SELECT membre_id, tontine_id, cycle,
                   BOOL_OR(issue <> 'cycle_honore') AS mauvaise, BOOL_OR(issue = 'cycle_honore') AS bonne
            FROM trust_issues WHERE cycle IS NOT NULL
            GROUP BY membre_id, tontine_id, cycle)
        SELECT s.rang, COUNT(*) AS n,
               COUNT(*) FILTER (WHERE i.mauvaise) AS mauvaises,
               COUNT(*) FILTER (WHERE i.bonne AND NOT COALESCE(i.mauvaise, FALSE)) AS bonnes
        FROM s LEFT JOIN i ON i.membre_id = s.membre_id AND i.tontine_id = s.tontine_id AND i.cycle = s.cycle
        GROUP BY s.rang
    """, (version, version))
    niveaux = {n: {"notes": 0, "mauvaises": 0, "bonnes": 0, "inconnues": 0,
                   "decision_dernier": 0, "decision_bloquer": 0, "decision_laisser": 0}
               for n in _RANG}
    for r in rows:
        b = niveaux[_NIVEAU[r["rang"]]]
        b.update(notes=r["n"], mauvaises=r["mauvaises"], bonnes=r["bonnes"],
                 inconnues=r["n"] - r["mauvaises"] - r["bonnes"])
    # Décisions des admins (étiquette humaine), par niveau de l'alerte notée.
    for r in fetchall(conn, """
            SELECT s.niveau, COUNT(*) FILTER (WHERE r.verdict = 'DERNIER') AS dernier,
                   COUNT(*) FILTER (WHERE r.verdict = 'BLOQUER') AS bloquer,
                   COUNT(*) FILTER (WHERE r.verdict = 'LAISSER') AS laisser
            FROM trust_retours r JOIN trust_scores s ON s.id = r.score_id
            WHERE (%s::text IS NULL OR s.version_modele = %s)
            GROUP BY s.niveau""", (version, version)):
        if r["niveau"] in niveaux:
            niveaux[r["niveau"]].update(decision_dernier=r["dernier"], decision_bloquer=r["bloquer"],
                                        decision_laisser=r["laisser"])
    alertes = [niveaux["orange"], niveaux["rouge"]]
    resolus_alertes = sum(b["mauvaises"] + b["bonnes"] for b in alertes)
    mauvaises_alertees = sum(b["mauvaises"] for b in alertes)
    mauvaises_total = sum(b["mauvaises"] for b in niveaux.values())
    return {"version": version or "toutes", "niveaux": niveaux,
            "precision": round(mauvaises_alertees / resolus_alertes, 3) if resolus_alertes else None,
            "rappel": round(mauvaises_alertees / mauvaises_total, 3) if mauvaises_total else None,
            "issues_connues": sum(b["mauvaises"] + b["bonnes"] for b in niveaux.values())}


def argent_en_jeu(conn, tontine_id: int, passage_id: int) -> dict:
    """Ce que le groupe risque sur ce tour : la cagnotte qu'il va toucher et sa date,
    les cotisations qu'il devra encore après (les tours qui le suivent), la caution
    retenue sur son bouffage et la perte maximale si il part après avoir touché.
    Ne dépend pas du calcul des impayés : c'est le risque d'après le bouffage."""
    t = fetchone(conn, "SELECT montant_place, caution_active, caution_pourcent FROM tontines WHERE id=%s",
                 (tontine_id,))
    p = fetchone(conn, """SELECT lp.ordre, lp.cycle, lp.date_bouffage, lp.membre_id,
                                 COALESCE(a.nombre_places, 1) AS places
                          FROM liste_passage lp
                          LEFT JOIN adhesions a ON a.membre_id = lp.membre_id AND a.tontine_id = lp.tontine_id
                          WHERE lp.id=%s""", (passage_id,))
    if not t or not p:
        return {}
    places_actives = fetchone(conn, """SELECT COALESCE(SUM(nombre_places), 0) AS n FROM adhesions
                                       WHERE tontine_id=%s AND statut='Actif'""", (tontine_id,))["n"]
    cagnotte = int(places_actives) * int(t["montant_place"])
    apres = fetchone(conn, """SELECT COUNT(*) AS n FROM liste_passage
                              WHERE tontine_id=%s AND cycle=%s AND ordre > %s""",
                     (tontine_id, p["cycle"], p["ordre"]))["n"]
    reste_du = int(apres) * int(t["montant_place"]) * int(p["places"] or 1)
    caution = int(cagnotte * (t["caution_pourcent"] or 0) / 100) if t["caution_active"] else 0
    return {"cagnotte": cagnotte, "date_bouffage": p["date_bouffage"], "cotisations_restantes": int(apres),
            "reste_du": reste_du, "caution": caution, "perte_max": max(0, reste_du - caution)}


def _places_a_servir(conn, membre_id: int, tontine_id: int, cycle) -> list:
    """Ses places encore à servir (En_attente) du cycle, dans l'ordre de la liste : les
    places que montre l'alerte et sur lesquelles porte la décision de l'admin."""
    return fetchall(conn, """SELECT id, ordre, date_bouffage, bloque_admin_le FROM liste_passage
                             WHERE membre_id=%s AND tontine_id=%s AND cycle=%s AND statut='En_attente'
                             ORDER BY ordre""",
                    (membre_id, tontine_id, cycle))


def argent_en_jeu_places(conn, tontine_id: int, passage_ids: list) -> dict:
    """Argent en jeu d'un membre qui a plusieurs places : il touche chacune de ses
    cagnottes (et chacune garde sa caution), puis ne doit plus que les cotisations
    des tours qui suivent sa DERNIÈRE place. Une seule place : argent_en_jeu."""
    parts = [a for a in (argent_en_jeu(conn, tontine_id, pid) for pid in passage_ids) if a]
    if len(parts) <= 1:
        return parts[0] if parts else {}
    dernier = min(parts, key=lambda a: a["cotisations_restantes"])
    caution = sum(a["caution"] for a in parts)
    # Il peut partir après n'importe laquelle de ses places : la perte au pire point de
    # sortie, ce qu'il doit encore après cette place moins les cautions déjà retenues.
    retenues, perte_max = 0, 0
    for a in sorted(parts, key=lambda a: -a["cotisations_restantes"]):
        retenues += a["caution"]
        perte_max = max(perte_max, a["reste_du"] - retenues)
    return {"cagnotte": sum(a["cagnotte"] for a in parts),
            "date_bouffage": min((a["date_bouffage"] for a in parts if a.get("date_bouffage")), default=None),
            "cotisations_restantes": dernier["cotisations_restantes"], "reste_du": dernier["reste_du"],
            "caution": caution, "perte_max": perte_max, "places": len(parts)}


def _texte_quand(a: dict) -> str:
    """Quand il touche : « Bouffage dans : J+x » pour une place, sinon ses N places
    (jours consécutifs) du premier au dernier jour."""
    dates = [d for d in a.get("dates") or [] if d]
    if len(dates) <= 1:
        return f"   Bouffage dans : J+{a['jours_avant']}\n"
    return (f"   {len(dates)} places : du {min(dates):%d/%m} au {max(dates):%d/%m} "
            f"(premier bouffage dans J+{a['jours_avant']})\n")


def texte_argent(a: dict) -> str:
    """Bloc « argent en jeu » de l'alerte."""
    if not a:
        return ""
    if a.get("places", 1) > 1:
        quand = f"{a['date_bouffage']:%d/%m}" if a.get("date_bouffage") else "à leurs dates"
        return (f"   💰 *Argent en jeu*\n"
                f"      ▪ Ses {a['places']} cagnottes, dès le {quand} : *{a['cagnotte']:,} FCFA*\n"
                f"      ▪ Après sa dernière place, il devra encore {a['cotisations_restantes']} cotisation(s) = "
                f"{a['reste_du']:,} FCFA ; ses cautions retenues couvrent {a['caution']:,} FCFA\n"
                f"      ▪ Perte maximale pour le groupe s'il part : *{a['perte_max']:,} FCFA*\n")
    quand = f"{a['date_bouffage']:%d/%m}" if a.get("date_bouffage") else "à sa date"
    return (f"   💰 *Argent en jeu*\n"
            f"      ▪ Cagnotte qu'il doit toucher le {quand} : *{a['cagnotte']:,} FCFA*\n"
            f"      ▪ Après son tour, il devra encore {a['cotisations_restantes']} cotisation(s) = "
            f"{a['reste_du']:,} FCFA ; sa caution retenue couvre {a['caution']:,} FCFA\n"
            f"      ▪ Perte maximale pour le groupe s'il part : *{a['perte_max']:,} FCFA*\n")


def texte_faits(faits: list, signaux: list, retrait: str = "  ") -> str:
    """Bloc d'alerte pour l'admin : les 5 faits datés les plus forts, tous vérifiables.
    Jamais les signaux internes du modèle (ils citent ses notes, confidentielles).
    Des constats, jamais une accusation. `signaux` reste accepté pour les appelants."""
    lignes = [f["texte"] for f in (faits or [])][:5]
    corps = "\n".join(f"{retrait}▪ {x}" for x in lignes) or f"{retrait}▪ (aucun fait marquant)"
    return f"   Signaux de risque (faits vérifiés) :\n{corps}"


def _jours_sans_paiement(tontine: dict, adhesion, paiements: list, mise: int, aujourd_hui) -> list:
    """Jours de collecte des 7 derniers jours où le membre n'a rien payé ce jour-là et
    n'avait pas d'avance pour le couvrir (même fenêtre que la feature 2)."""
    from katechon.core.socle import _est_jour_collecte
    if not adhesion or adhesion["statut"] in ("Pause", "Exonere", "Quitte") or mise <= 0:
        return []
    entree = adhesion["date_adhesion"].astimezone(_WAT).date() if adhesion.get("date_adhesion") else None
    debut_fenetre = aujourd_hui - timedelta(days=FENETRE_JOURS_MANQUES)
    debut_recul = debut_fenetre - timedelta(days=RECUL_AVANCE_JOURS)
    if entree:
        debut_fenetre, debut_recul = max(debut_fenetre, entree), max(debut_recul, entree)
    par_jour = {}
    for p in paiements:
        j = p["ts"].astimezone(_WAT).date()
        par_jour[j] = par_jour.get(j, 0) + (p["montant"] or 0)
    solde, j, manques = 0.0, debut_recul, []
    while j < aujourd_hui:
        solde += par_jour.get(j, 0) / mise
        if _est_jour_collecte(tontine, j):
            if solde >= 1 - 1e-9:
                solde -= 1
            elif j >= debut_fenetre:
                manques.append(j)
            else:
                solde = 0.0                    # une vieille dette n'est pas reportée
        j += timedelta(days=1)
    return manques


def _dossier_faits(conn, membre_id: int, tontine: dict, adhesion, paiements: list, mise: int,
                   aujourd_hui, dette_montant: int, date_dernier_bouffage, cotis_post, passage_pos) -> list:
    """Faits datés et vérifiables qui font monter le risque, du plus fort au plus faible.
    Ce sont des constats, jamais une accusation : l'admin peut tout vérifier."""
    faits = []
    jours = _jours_sans_paiement(tontine, adhesion, paiements, mise, aujourd_hui)
    if jours:
        faits.append({"code": "jours_sans_paiement", "dates": [d.isoformat() for d in jours],
                      "texte": f"{len(jours)} jour(s) de collecte sans paiement ces {FENETRE_JOURS_MANQUES} "
                               f"derniers jours : " + ", ".join(f"{d:%d/%m}" for d in jours)})
    if dette_montant:
        n = fetchone(conn, """SELECT COUNT(*) AS n FROM dettes_ira
                              WHERE membre_id=%s AND tontine_id=%s AND statut='Due'""",
                     (membre_id, tontine["id"]))["n"]
        faits.append({"code": "ira_due", "montant": dette_montant,
                      "texte": f"IRA due : {dette_montant:,} FCFA ({n} retard(s) non soldé(s))"})
    try:
        hh, mm = [int(x) for x in (tontine.get("heure_limite") or "18:00").split(":")]
    except Exception:
        hh, mm = 18, 0
    limite = hh * 60 + mm + _GRACE_RETARD_MIN
    depuis = datetime.now(_WAT) - timedelta(days=14)
    tard = [p["ts"].astimezone(_WAT) for p in paiements
            if p["ts"] >= depuis and p["ts"].astimezone(_WAT).hour * 60 + p["ts"].astimezone(_WAT).minute > limite]
    if tard:
        faits.append({"code": "paiements_tardifs", "dates": [t.isoformat() for t in tard],
                      "texte": f"{len(tard)} paiement(s) envoyé(s) après l'heure limite "
                               f"({hh:02d}:{mm:02d}) sur 14 jours : "
                               + ", ".join(f"{t:%d/%m %H:%M}" for t in tard[-5:])})
    if date_dernier_bouffage:
        faits.append({"code": "post_bouffage", "date": str(date_dernier_bouffage),
                      "texte": f"Dernier bouffage le {date_dernier_bouffage:%d/%m/%Y} ; "
                               f"{cotis_post if cotis_post is not None else 0} cotisation(s) "
                               f"dans les 30 jours suivants"})
    for s in fetchall(conn, """SELECT type_sanction, date_sanction FROM sanctions
                               WHERE membre_id=%s AND date_sanction >= NOW() - INTERVAL '90 days'
                               ORDER BY date_sanction DESC LIMIT 3""", (membre_id,)):
        faits.append({"code": "sanction", "date": str(s["date_sanction"]),
                      "texte": f"Sanction {s['type_sanction'].replace('_', ' ')} le "
                               f"{s['date_sanction'].astimezone(_WAT):%d/%m}"})
    # Vrais événements seulement (suspension, fugue, fraude) : jamais une pénalité posée
    # par le Trust Graph lui-même, et jamais de score montré.
    for h in fetchall(conn, """SELECT delta, raison, created_at FROM historique_score_confiance
                               WHERE membre_id=%s AND delta < 0 AND created_at >= NOW() - INTERVAL '30 days'
                                 AND raison NOT LIKE %s
                               ORDER BY created_at DESC LIMIT 3""", (membre_id, "Trust Graph%")):
        faits.append({"code": "chute_confiance", "date": str(h["created_at"]),
                      "texte": f"{h['raison']} le {h['created_at'].astimezone(_WAT):%d/%m}"})
    # La position n'est plus un « fait de risque » : le danger qu'elle porte est chiffré
    # à part, en FCFA, dans « Argent en jeu ».
    return faits


def _paiements_membre(conn, membre_id: int, tontine_id: int, depuis: datetime) -> list:
    """Cotisations confirmées du membre depuis `depuis`, triées par date : dicts
    {ts, montant}. `ts` est l'heure où le membre a SOUMIS sa preuve
    (cotisations_manuelles.date_soumission, seul chemin d'une cotisation confirmée),
    pas l'heure de confirmation par l'admin. Repli sur transactions.date_heure pour
    les données plus anciennes que les soumissions enregistrées."""
    lignes = fetchall(conn, """
        SELECT date_soumission AS ts, montant_declare AS montant FROM cotisations_manuelles
        WHERE membre_id=%s AND tontine_id=%s AND statut='Confirme' AND date_soumission >= %s
        ORDER BY date_soumission
    """, (membre_id, tontine_id, depuis))
    if lignes:
        return lignes
    return fetchall(conn, """
        SELECT date_heure AS ts, montant_brut AS montant FROM transactions
        WHERE membre_id=%s AND tontine_id=%s AND type_transaction='Cotisation' AND statut='Confirmee'
          AND date_heure >= %s
        ORDER BY date_heure
    """, (membre_id, tontine_id, depuis))


def _periodes_recentes(tontine: dict, adhesion, paiements: list, mise: int, aujourd_hui) -> tuple:
    """(périodes payées, périodes dues) sur les FENETRE_JOURS_MANQUES derniers jours,
    d'hier à J-7, jamais avant l'adhésion. Le payé est un montant divisé par la mise
    (une avance couvre plusieurs périodes) ; l'avance payée dans les RECUL_AVANCE_JOURS
    précédents est reportée sur la fenêtre, une dette plus ancienne ne l'est pas.
    Pause, Exonere ou sortie : rien n'est dû."""
    # Import local : socle importe déjà ce module (_update_score_confiance).
    from katechon.core.socle import _est_jour_collecte
    if not adhesion or adhesion["statut"] in ("Pause", "Exonere", "Quitte") or mise <= 0:
        return 0.0, 0
    entree = adhesion["date_adhesion"].astimezone(_WAT).date() if adhesion.get("date_adhesion") else None
    debut_fenetre = aujourd_hui - timedelta(days=FENETRE_JOURS_MANQUES)
    debut_recul = debut_fenetre - timedelta(days=RECUL_AVANCE_JOURS)
    if entree:
        debut_fenetre, debut_recul = max(debut_fenetre, entree), max(debut_recul, entree)
    par_jour = {}
    for p in paiements:
        j = p["ts"].astimezone(_WAT).date()
        par_jour[j] = par_jour.get(j, 0) + (p["montant"] or 0)
    avance, j = 0.0, debut_recul
    while j < debut_fenetre:                     # solde jour par jour, jamais négatif
        du = 1 if _est_jour_collecte(tontine, j) else 0
        avance = max(0.0, avance + par_jour.get(j, 0) / mise - du)
        j += timedelta(days=1)
    dues, payees = 0, avance
    while j < aujourd_hui:
        dues += 1 if _est_jour_collecte(tontine, j) else 0
        payees += par_jour.get(j, 0) / mise
        j += timedelta(days=1)
    return min(payees, float(dues)), dues


def _agreger_score_risque_fugue(score_brut: float, features: dict, signaux: list) -> dict:
    """
    Fonction pure — aucun accès DB, aucun I/O.
    Prend le score brut déjà accumulé par les 10 features (échelle 0-145) et
    produit le résultat final normalisé sur 0-100 : score, niveau, recommandation.
    Isolée de calculer_score_risque_fugue pour être testable indépendamment
    du calcul SQL des features (cf. stress_test_katechon.py).
    """
    score = score_brut * (100.0 / POIDS_MAX_TRUST_GRAPH)
    score = min(100, max(0, round(score)))

    if score <= 30:
        niveau = "vert"
        recommandation = "Procéder normalement au bouffage."
    elif score <= 55:
        niveau = "jaune"
        recommandation = "Surveillance accrue. Demander confirmation explicite du membre 24h avant."
    elif score <= 75:
        niveau = "orange"
        recommandation = "RISQUE ÉLEVÉ. Recommander caution renforcée à 20%, ou décaler le tour."
    else:
        niveau = "rouge"
        recommandation = "BLOCAGE RECOMMANDÉ. Investigation requise avant tout versement."

    return {
        "score":          score,
        "niveau":         niveau,
        "features":       features,
        "recommandation": recommandation,
        "signaux":        signaux,
    }


def calculer_score_risque_fugue(conn, membre_id: int, tontine_id: int) -> dict:
    """
    Score 0-100 du risque de fugue post-bouffage pour ce membre.
    Retourne un dict détaillé avec la décomposition du score :
      { 'score', 'niveau', 'features': {...}, 'recommandation', 'signaux' }

    Niveaux :
      0–30   : Vert      — aucune action
      31–55  : Jaune     — surveillance accrue
      56–75  : Orange    — admin alerté, caution renforcée recommandée
      76–100 : Rouge     — bouffage retardé jusqu'à investigation
    """
    try:
        membre = fetchone(conn, """
            SELECT id, nom_complet, score_confiance, statut_global,
                   tentatives_fraude, date_adhesion
            FROM membres WHERE id=%s
        """, (membre_id,))
        tontine = fetchone(conn,
            """SELECT id, type_tontine, montant_place, cycle_actuel, heure_ouverture, heure_limite,
                      jour_semaine, jour_mois
               FROM tontines WHERE id=%s""",
            (tontine_id,))
        if not membre or not tontine:
            return {"score": 0, "niveau": "inconnu", "features": {}, "recommandation": "", "signaux": [],
                    "faits": []}

        score = 0.0
        features = {}
        signaux = []

        maintenant  = datetime.now(_WAT)
        aujourd_hui = maintenant.date()
        adhesion = fetchone(conn, """
            SELECT nombre_places, statut, date_adhesion FROM adhesions WHERE membre_id=%s AND tontine_id=%s
        """, (membre_id, tontine_id))
        places = (adhesion["nombre_places"] if adhesion else 1) or 1
        mise   = (tontine["montant_place"] or 0) * places
        # Heures où le membre a soumis ses preuves, sur la plus longue période utilisée.
        fenetre_reg = _FENETRE_REGULARITE.get(tontine["type_tontine"], 60)
        recul = max(RECUL_AVANCE_JOURS + FENETRE_JOURS_MANQUES, fenetre_reg)
        paiements = _paiements_membre(conn, membre_id, tontine_id,
                                      datetime.combine(aujourd_hui - timedelta(days=recul), time(0), _WAT))

        # ── Feature 1 : Régularité historique (poids 25) ────────────────────
        # Variance des intervalles entre les soumissions du membre, sur une fenêtre qui
        # suit la fréquence (60 j, 26 semaines, 12 mois). Moins de 5 intervalles : 0 point,
        # car l'absence de preuve n'est pas un risque (la nouveauté relève de F5).
        dates_fen = [p["ts"] for p in paiements if p["ts"] >= maintenant - timedelta(days=fenetre_reg)]
        intervalles = [(b - a).total_seconds() / 86400.0 for a, b in zip(dates_fen, dates_fen[1:])]

        if len(intervalles) >= 5:
            ecarts = intervalles
            if ecarts:
                moy = sum(ecarts) / len(ecarts)
                variance = sum((e - moy) ** 2 for e in ecarts) / len(ecarts)
                # Coefficient de variation : ecart-type / moyenne
                cv = (variance ** 0.5) / moy if moy > 0 else 1
                # cv > 1.0 = très irrégulier → risque maximum sur cette feature
                regularite_score = min(25, cv * 20)
                features["regularite"] = round(regularite_score, 1)
                score += regularite_score
                if cv > 0.8:
                    signaux.append(f"Cotisations irrégulières (CV={cv:.2f})")
        else:
            features["regularite"] = 0                 # pas assez de faits : aucun point

        # ── Feature 2 : Tendance récente (poids 20) ─────────────────────────
        # Un membre qui cotisait régulièrement et qui ralentit juste avant son tour
        # est statistiquement le profil typique du fugitif.
        cotis_30_60j = fetchone(conn, """
            SELECT COUNT(*) AS n FROM transactions
            WHERE membre_id=%s AND tontine_id=%s
              AND type_transaction='Cotisation' AND statut='Confirmee'
              AND date_heure < NOW() - INTERVAL '30 days'
              AND date_heure >= NOW() - INTERVAL '60 days'
        """, (membre_id, tontine_id))["n"]

        cotis_0_30j = fetchone(conn, """
            SELECT COUNT(*) AS n FROM transactions
            WHERE membre_id=%s AND tontine_id=%s
              AND type_transaction='Cotisation' AND statut='Confirmee'
              AND date_heure >= NOW() - INTERVAL '30 days'
        """, (membre_id, tontine_id))["n"]

        tendance_score = 0
        if cotis_30_60j >= 5:
            ratio_recent = cotis_0_30j / cotis_30_60j if cotis_30_60j > 0 else 1
            if ratio_recent < 0.5:
                # Cotisations divisées par 2+ ces derniers temps → red flag
                tendance_score = 20
                signaux.append(f"Cotisations en chute : {cotis_0_30j} récentes vs {cotis_30_60j} précédentes")
            elif ratio_recent < 0.75:
                tendance_score = 12
                signaux.append("Léger ralentissement des cotisations")

        # Jours de collecte manqués ces 7 derniers jours, mêmes paliers : visible même
        # sans 60 jours d'historique, et quand le membre décroche juste avant son tour.
        payees, dues = _periodes_recentes(tontine, adhesion, paiements, mise, aujourd_hui)
        ratio_paye = payees / dues if dues else 1.0
        manques_score = 20 if ratio_paye < 0.5 else 12 if ratio_paye < 0.75 else 0
        if manques_score:
            signaux.append(f"Jours de collecte manqués : {round(dues - payees)} sur {dues} "
                           f"ces {FENETRE_JOURS_MANQUES} derniers jours")
        tendance_score = max(tendance_score, manques_score)
        features["tendance_recente"] = tendance_score
        score += tendance_score

        # ── Feature 3 : Score de confiance inversé (poids 15) ──────────────
        # score_confiance va de 0 à 100. On l'inverse en risque, SANS les pénalités que le
        # Trust Graph a lui-même posées (sinon le modèle se nourrit de ses propres alertes).
        penalites_tg = fetchone(conn, """
            SELECT COALESCE(SUM(delta), 0) AS d FROM historique_score_confiance
            WHERE membre_id=%s AND delta < 0 AND raison LIKE %s
        """, (membre_id, "Trust Graph%"))["d"]
        confiance = membre["score_confiance"] if membre["score_confiance"] is not None else 50
        confiance = min(100, confiance - int(penalites_tg or 0))
        confiance_risque = max(0, (50 - confiance) / 50 * 15)
        features["confiance_inversee"] = round(confiance_risque, 1)
        score += confiance_risque
        if confiance < 30:
            signaux.append(f"Confiance faible ({confiance}/100)")

        # ── Feature 4 : Dettes en cours (poids 15) ──────────────────────────
        # Encours réel : les dettes IRA restent 'Due' jusqu'à leur prélèvement au bouffage.
        dettes = fetchone(conn, """
            SELECT COALESCE(SUM(montant), 0) AS ira_due
            FROM dettes_ira
            WHERE membre_id=%s AND tontine_id=%s AND statut='Due'
        """, (membre_id, tontine_id))
        dette_montant = dettes["ira_due"] or 0
        # Ratio de dette / capacité de cotisation d'un mois réel : sa mise, ses places
        # et le nombre de périodes de collecte dans un mois.
        capacite = mise * _PERIODES_PAR_MOIS.get(tontine["type_tontine"], 30)
        ratio_dette = min(1.0, dette_montant / capacite) if capacite > 0 else 0
        dette_score = ratio_dette * 15
        features["dettes"] = round(dette_score, 1)
        score += dette_score
        if dette_montant > capacite * 0.3:
            signaux.append(f"Dettes IRA importantes : {dette_montant:,} FCFA")

        # ── Feature 5 : Profondeur d'engagement (poids 10, inversé) ─────────
        # Plus un membre est engagé (ancien, multi-tontines), plus le risque baisse.
        nb_tontines = fetchone(conn, """
            SELECT COUNT(DISTINCT tontine_id) AS n FROM adhesions
            WHERE membre_id=%s AND statut IN ('Actif','Pause')
        """, (membre_id,))["n"]

        anciennete_jours = (datetime.now().date() - membre["date_adhesion"].date()).days if membre["date_adhesion"] else 0

        engagement_score = 0
        if nb_tontines == 1 and anciennete_jours < 30:
            # Membre tout neuf dans une seule tontine → risque
            engagement_score = 10
            signaux.append(f"Membre récent (un seul groupe, {anciennete_jours} jours)")
        elif nb_tontines == 1:
            engagement_score = 5
        # nb_tontines >= 2 → membre engagé sur plusieurs tontines → 0 risque
        features["faible_engagement"] = engagement_score
        score += engagement_score

        # ── Feature 6 : Paiements après l'heure limite (poids 10) ───────────
        # Part des 10 dernières soumissions arrivées après l'heure limite plus la grâce
        # IRA : le même fait qui déclenche l'IRA. Payer à 16:00 pour 18:00 n'est pas tard.
        try:
            h_lim, m_lim = [int(x) for x in (tontine.get("heure_limite") or "18:00").split(":")]
        except Exception:
            h_lim, m_lim = 18, 0
        limite_min = h_lim * 60 + m_lim + _GRACE_RETARD_MIN
        dernieres = [p["ts"].astimezone(_WAT) for p in reversed(paiements)][:10]
        tardifs = sum(1 for ts in dernieres if ts.hour * 60 + ts.minute > limite_min)
        part_tard = tardifs / len(dernieres) if dernieres else 0.0
        tard_score = 10 if part_tard >= 0.5 else 5 if part_tard >= 0.25 else 0
        if tard_score:
            signaux.append(f"{tardifs} des {len(dernieres)} derniers paiements envoyés après l'heure limite "
                           f"({h_lim:02d}:{m_lim:02d})")
        features["paiements_tardifs"] = tard_score
        score += tard_score

        # ── Feature 7 : Signaux faibles (poids 5) ───────────────────────────
        # Suspensions passées et tentatives de fraude
        nb_suspensions = fetchone(conn, """
            SELECT COUNT(*) AS n FROM sanctions
            WHERE membre_id=%s AND type_sanction LIKE %s
        """, (membre_id, "%uspension%"))["n"]

        signaux_faibles = 0
        if nb_suspensions > 0:
            signaux_faibles += min(3, nb_suspensions)
            signaux.append(f"{nb_suspensions} suspension(s) passée(s)")
        if (membre["tentatives_fraude"] or 0) > 0:
            signaux_faibles += min(2, membre["tentatives_fraude"])
            signaux.append(f"{membre['tentatives_fraude']} tentative(s) de fraude historique")
        features["signaux_faibles"] = signaux_faibles
        score += signaux_faibles

        # ── Feature 8 : Comportement POST-bouffage (poids 20) ───────────────
        # Signal le plus important : après avoir encaissé dans le cycle en cours,
        # le membre a-t-il continué à cotiser normalement ? Un bouffage d'un cycle
        # fermé ne compte pas : le cycle fini, il ne doit plus rien (décision du 20/12).
        # Un fuyard typique disparaît dans les 30 jours qui suivent son bouffage.
        cotis_post = None
        dernier_bouffage = fetchone(conn, """
            SELECT date_bouffage FROM liste_passage
            WHERE membre_id=%s AND tontine_id=%s AND cycle=%s AND statut='Paye'
            ORDER BY date_bouffage DESC NULLS LAST LIMIT 1
        """, (membre_id, tontine_id, tontine["cycle_actuel"]))

        if dernier_bouffage and dernier_bouffage["date_bouffage"]:
            date_b = dernier_bouffage["date_bouffage"]
            cotis_post = fetchone(conn, """
                SELECT COUNT(*) AS n FROM transactions
                WHERE membre_id=%s AND tontine_id=%s
                  AND type_transaction='Cotisation' AND statut='Confirmee'
                  AND date_heure::date BETWEEN %s AND %s + INTERVAL '30 days'
            """, (membre_id, tontine_id, date_b, date_b))["n"]

            jours_depuis = (datetime.now().date() - date_b).days if hasattr(date_b, 'year') else 0

            if jours_depuis >= 15:
                if cotis_post == 0:
                    post_score = 20
                    signaux.append("Aucune cotisation dans les 30j après son dernier bouffage")
                elif cotis_post <= 2:
                    post_score = 12
                    signaux.append(f"Très peu de cotisations ({cotis_post}) après son dernier bouffage")
                else:
                    post_score = 0
                features["post_bouffage"] = post_score
                score += post_score
        else:
            # Jamais bouffé → on ne peut pas pénaliser, mais ce n'est pas non plus un signal positif
            features["post_bouffage"] = 0

        # ── Feature 9 : Chute brusque du score de confiance (poids 10) ──────
        # Un membre dont le score plonge de >15 pts en 30 jours est en difficulté.
        # Seuls les vrais événements comptent (suspension, fugue, fraude) : jamais les
        # pénalités du Trust Graph lui-même.
        chute = fetchone(conn, """
            SELECT COALESCE(SUM(delta), 0) AS total_delta
            FROM historique_score_confiance
            WHERE membre_id=%s AND created_at >= NOW() - INTERVAL '30 days'
              AND delta < 0 AND raison NOT LIKE %s
        """, (membre_id, "Trust Graph%"))
        chute_totale = abs(int(chute["total_delta"] or 0))
        if chute_totale >= 25:
            chute_score = 10
            signaux.append(f"Confiance en chute (-{chute_totale} pts en 30j)")
        elif chute_totale >= 15:
            chute_score = 5
            signaux.append(f"Confiance en baisse (-{chute_totale} pts en 30j)")
        else:
            chute_score = 0
        features["chute_score"] = chute_score
        score += chute_score

        # ── Feature 10 : Gain à fuir (poids 15) ─────────────────────────────
        # Ce qu'il emporterait en partant juste après son bouffage : les cotisations qu'il
        # devra encore, moins sa caution, rapportées à la cagnotte. Le premier qui bouffe
        # peut partir avec l'argent de tous ; le dernier a tout cotisé et n'a rien à gagner.
        # Un tour déjà servi dans le cycle : 0 (son comportement d'après relève de F8).
        passage_pos = fetchone(conn, """
            SELECT lp.id, lp.ordre, lp.statut,
                   (SELECT COUNT(*) FROM liste_passage
                    WHERE tontine_id=%s AND cycle=%s) AS total
            FROM liste_passage lp
            WHERE lp.membre_id=%s AND lp.tontine_id=%s
              AND lp.cycle = %s
            ORDER BY lp.ordre LIMIT 1
        """, (tontine_id, tontine["cycle_actuel"], membre_id, tontine_id, tontine["cycle_actuel"]))
        gain_score = 0.0
        if passage_pos and passage_pos["statut"] in ("En_attente", "Notifie"):
            a = argent_en_jeu(conn, tontine_id, passage_pos["id"])
            if a.get("cagnotte"):
                ratio_gain = min(1.0, a["perte_max"] / a["cagnotte"])
                gain_score = round(15 * ratio_gain, 1)
                if ratio_gain >= 0.5:
                    signaux.append(f"Gain à fuir élevé : il devra encore {a['reste_du']:,} FCFA après son tour "
                                   f"(caution {a['caution']:,} FCFA)")
        features["gain_a_fuir"] = gain_score
        score += gain_score

        # ── Règle plancher : glissement avant bouffage ──────────────────────
        # Bouffage dans les 7 jours et moins de la moitié des jours de collecte
        # récents payés : au moins orange. Ne baisse jamais un score.
        if dues and ratio_paye < 0.5:
            prochain = fetchone(conn, """
                SELECT date_bouffage FROM liste_passage
                WHERE membre_id=%s AND tontine_id=%s AND cycle=%s AND statut IN ('En_attente','Notifie')
                  AND date_bouffage BETWEEN CURRENT_DATE AND CURRENT_DATE + 7
                ORDER BY date_bouffage LIMIT 1
            """, (membre_id, tontine_id, tontine["cycle_actuel"]))
            if prochain:
                signaux.insert(0, f"Glissement avant bouffage : {payees:.0f} période(s) payée(s) sur {dues} "
                                  f"ces {FENETRE_JOURS_MANQUES} derniers jours, bouffage le "
                                  f"{prochain['date_bouffage']:%d/%m}")
                score = max(score, SCORE_PLANCHER_GLISSEMENT * POIDS_MAX_TRUST_GRAPH / 100)

        # ── Normalisation et niveau final ───────────────────────────────────
        res = _agreger_score_risque_fugue(score, features, signaux)
        # Dossier de faits datés pour l'admin : n'altère jamais le score.
        try:
            res["faits"] = _dossier_faits(
                conn, membre_id, tontine, adhesion, paiements, mise, aujourd_hui, dette_montant,
                dernier_bouffage["date_bouffage"] if dernier_bouffage else None, cotis_post, passage_pos)
        except Exception as e:
            log.warning(f"⚠️ dossier de faits m={membre_id} t={tontine_id} : {e}")
            res["faits"] = []
        return res

    except Exception as e:
        log.error(f"❌ calculer_score_risque_fugue m={membre_id} t={tontine_id} : {e}", exc_info=True)
        return {"score": 0, "niveau": "erreur", "features": {}, "recommandation": "", "signaux": [],
                "faits": []}


@healed()
def alerter_risques_bouffage_imminent():
    """
    Job quotidien à 5h33 : pour chaque membre dont le bouffage arrive
    dans les 7 prochains jours, calcule le score de risque et alerte
    l'admin si le niveau est orange ou rouge.
    Donne ainsi à l'admin le temps de réagir avant le jour J.
    """
    conn = None
    try:
        conn = get_conn()
        # Membres dont le bouffage arrive dans les 7 prochains jours
        prochains = fetchall(conn, """
            SELECT lp.id AS passage_id, lp.cycle, lp.membre_id, lp.tontine_id, lp.ordre, lp.date_bouffage,
                   t.nom AS nom_tontine, t.id AS tid,
                   m.nom_complet, m.whatsapp
            FROM liste_passage lp
            JOIN tontines t ON t.id = lp.tontine_id
            JOIN membres m  ON m.id = lp.membre_id
            JOIN adhesions a ON a.membre_id = lp.membre_id AND a.tontine_id = lp.tontine_id
            WHERE lp.statut IN ('En_attente','Notifie')
              AND lp.cycle = t.cycle_actuel
              -- tour gelé (suspendu, banni, sorti) : ni noté, ni compté, ni pénalisé, sauf
              -- le jour même : réactivé ce matin, il serait payé ce soir, et cette alerte
              -- est le seul moment où DERNIER / BLOQUER peuvent être décidés
              AND (lp.date_bouffage::date = CURRENT_DATE
                   OR (m.statut_global NOT IN ('Suspendu_global','Banni')
                       AND a.statut IN ('Actif','Pause')))
              AND lp.date_bouffage IS NOT NULL
              AND lp.date_bouffage::date BETWEEN CURRENT_DATE AND CURRENT_DATE + INTERVAL '7 days'
              AND t.statut='Active'
            ORDER BY lp.date_bouffage
        """)

        alertes_par_admin = {}  # admin_wa → liste d'alertes
        bilans = {}             # tranche de score → pourcentage mesuré, une fois par passage du job

        def _bilan(niveau, indice):
            if _tranche(indice) not in bilans:
                bilans[_tranche(indice)] = probabilite_mesuree(conn, indice)
            return bilans[_tranche(indice)]
        erreurs_par_admin = {}  # admin_wa → liste de membres en échec de calcul

        # Une personne, pas un tour : un membre à plusieurs places (jours consécutifs)
        # n'a qu'un score, une référence, une pénalité et une ligne dans l'alerte.
        personnes = {}
        for p in prochains:
            personnes.setdefault((p["membre_id"], p["tontine_id"]), []).append(p)

        for tours in personnes.values():
            p = tours[0]                                   # son prochain tour (tri par date)
            # Les mêmes places que celles sur lesquelles l'admin décidera : toutes ses places
            # encore à servir du cycle, même au-delà des 7 jours, jamais une place Notifie
            # (versement en cours). Sans place à servir, l'alerte porte sur le tour de la fenêtre.
            places = _places_a_servir(conn, p["membre_id"], p["tontine_id"], p["cycle"])
            if places:
                passage_ref = places[0]["id"]
                date_ref = next((x["date_bouffage"] for x in places if x["date_bouffage"]), p["date_bouffage"])
                ids_places, dates_places = [x["id"] for x in places], [x["date_bouffage"] for x in places]
            else:
                passage_ref, date_ref = p["passage_id"], p["date_bouffage"]
                ids_places, dates_places = [p["passage_id"]], [p["date_bouffage"]]
            score_dict = calculer_score_risque_fugue(conn, p["membre_id"], p["tontine_id"])
            ref_tg = journaliser_score(score_dict, p["membre_id"], p["tontine_id"], "prediction_0533",
                                       passage_ref, p["cycle"])

            if score_dict["niveau"] == "erreur":
                # Échec du calcul : ne JAMAIS traiter comme "zéro risque" (fail-open).
                # Signale pour revue manuelle, sans pénalité automatique ni score fictif.
                admin_err = fetchone(conn, """
                    SELECT whatsapp FROM admins_groupe
                    WHERE tontine_id=%s LIMIT 1
                """, (p["tid"],))
                if admin_err:
                    erreurs_par_admin.setdefault(admin_err["whatsapp"], []).append(p)
                continue

            # On n'alerte que pour orange et rouge
            if score_dict["niveau"] not in ("orange", "rouge"):
                continue

            jours_avant = (date_ref - datetime.now().date()).days

            # Trouve l'admin de la tontine
            admin = fetchone(conn, """
                SELECT whatsapp FROM admins_groupe
                WHERE tontine_id=%s LIMIT 1
            """, (p["tid"],))
            if not admin:
                continue

            admin_wa = admin["whatsapp"]
            if admin_wa not in alertes_par_admin:
                alertes_par_admin[admin_wa] = []

            emoji = "🟠" if score_dict["niveau"] == "orange" else "🔴"
            alertes_par_admin[admin_wa].append({
                "tontine":        p["nom_tontine"],
                "membre":         p["nom_complet"],
                "membre_wa":      p["whatsapp"],
                "jours_avant":    jours_avant,
                "dates":          dates_places,
                "score":          score_dict["score"],
                "niveau":         score_dict["niveau"],
                "emoji":          emoji,
                "signaux":        score_dict["signaux"],
                "faits":          score_dict.get("faits") or [],
                "bilan":          _bilan(score_dict["niveau"], score_dict["score"]),
                "argent":         argent_en_jeu_places(conn, p["tontine_id"], ids_places),
                "ref":            ref_tg,
                "recommandation": score_dict["recommandation"],
            })

            # Propagation cross-tontine : pénalité unique sur score_confiance global
            # Permet à Feature 3 de répercuter le risque dans les autres tontines du membre
            type_alerte_tg = f"TrustGraph_{score_dict['niveau']}"
            deja_penalise = fetchone(conn, """
                SELECT id FROM alertes_fugue
                WHERE membre_id=%s AND tontine_id=%s AND type_alerte=%s AND traite=0
            """, (p["membre_id"], p["tontine_id"], type_alerte_tg))

            if not deja_penalise:
                delta = -15 if score_dict["niveau"] == "rouge" else -7
                _update_score_confiance(conn, p["membre_id"], delta=delta,
                    raison=f"Trust Graph {score_dict['niveau']} J-{jours_avant}, {p['nom_tontine']}")
                q(conn, """INSERT INTO alertes_fugue
                           (membre_id, tontine_id, type_alerte, jours_retard, montant_du)
                           VALUES (%s, %s, %s, %s, 0) ON CONFLICT DO NOTHING""",
                  (p["membre_id"], p["tontine_id"], type_alerte_tg, jours_avant))
                conn.commit()

        # Envoyer un seul DM groupé par admin
        for admin_wa, alertes in alertes_par_admin.items():
            msg = (
                f"🛡️ *PRÉDICTION DE RISQUE SUR LES BOUFFAGES À VENIR*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Le système prédictif a détecté {len(alertes)} membre(s) "
                f"à risque dans les 7 prochains jours.\n\n"
            )
            for a in alertes:
                msg += (
                    f"{a['emoji']} *{a['membre']}*\n"
                    f"   Tontine : {a['tontine']}\n"
                    f"{_texte_quand(a)}"
                    f"{texte_faits(a['faits'], a['signaux'], '      ')}\n"
                    f"{ligne_pourcentage(a['bilan'], '   ')}"
                    f"{texte_argent(a['argent'])}"
                    f"{texte_reponse_admin(a['ref'])}\n"
                )
            # Le pied ne promet un pourcentage que si au moins une alerte en montre un.
            pied = ("Pourcentages mesurés sur les issues réelles, jamais estimés"
                    if any(a["bilan"] for a in alertes) else "Faits vérifiés, jamais estimés")
            msg += (
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"_BADF Ltd · {pied}_"
            )
            wa_prive(admin_wa, msg)

        # Notifier les admins des échecs de calcul (revue manuelle requise)
        for admin_wa, membres_erreur in erreurs_par_admin.items():
            lignes = "\n".join(
                f"  • {p['nom_complet']} (bouffage J+{(p['date_bouffage'] - datetime.now().date()).days})"
                for p in membres_erreur
            )
            wa_prive(admin_wa,
                f"⚠️ *SCORE DE RISQUE INDISPONIBLE*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Le calcul du score de risque a échoué pour {len(membres_erreur)} "
                f"membre(s) dont le bouffage arrive dans les 7 prochains jours :\n\n"
                f"{lignes}\n\n"
                f"Vérifiez leur situation manuellement avant le bouffage.\n\n"
                f"_BADF Ltd · Modèle prédictif_"
            )
            log_audit("TRUST_GRAPH_ERREUR_PREDICTIF",
                      f"{len(membres_erreur)} membre(s) en échec de calcul", admin_wa)

        # Notifier le owner si plus de 5 alertes total
        total_alertes = sum(len(a) for a in alertes_par_admin.values())
        if total_alertes > 5:
            wa_owner(
                f"🛡️ *SYSTÈME PRÉDICTIF*\n\n"
                f"{total_alertes} membre(s) à risque détecté(s) sur les 7 prochains jours, "
                f"répartis sur {len(alertes_par_admin)} admin(s).\n"
                f"Tous les admins concernés ont reçu leur alerte détaillée."
            )

        log.info(f"🛡️ Prédiction risque fugue : {total_alertes} alertes, {len(alertes_par_admin)} admins notifiés")

    except Exception as e:
        log.error(f"❌ alerter_risques_bouffage_imminent : {e}")
    finally:
        if conn:
            release_conn(conn)


def commande_admin_score_risque(wa_admin: str, nom_membre: str) -> str:
    """
    Commande admin : 'risque [nom_membre]' → renvoie le score détaillé.
    Permet à un admin de vérifier manuellement le risque d'un membre.
    """
    try:
        conn = get_conn()
        admin = fetchone(conn,
            "SELECT tontine_id FROM admins_groupe WHERE whatsapp=%s LIMIT 1",
            (wa_admin,))
        if not admin:
            release_conn(conn)
            return "❌ Vous n'êtes pas administrateur."

        membre = fetchone(conn, """
            SELECT m.id, m.nom_complet FROM membres m
            JOIN adhesions a ON a.membre_id = m.id
            WHERE a.tontine_id=%s
              AND (LOWER(m.nom_complet) LIKE LOWER(%s) OR m.whatsapp = %s)
            LIMIT 1
        """, (admin["tontine_id"], f"%{nom_membre}%", nom_membre))

        if not membre:
            release_conn(conn)
            return f"❌ Membre '{nom_membre}' introuvable dans votre tontine."

        # import local : socle importe ce module
        from katechon.core.socle import est_owner

        result = calculer_score_risque_fugue(conn, membre["id"], admin["tontine_id"])
        cycle_adm = fetchone(conn, "SELECT cycle_actuel FROM tontines WHERE id=%s", (admin["tontine_id"],))
        pourcentage = probabilite_mesuree(conn, result.get("score"))
        tour = fetchone(conn, """SELECT id FROM liste_passage
                                 WHERE membre_id=%s AND tontine_id=%s AND cycle=%s AND statut IN ('En_attente','Notifie')
                                 ORDER BY ordre LIMIT 1""",
                        (membre["id"], admin["tontine_id"], (cycle_adm or {}).get("cycle_actuel")))
        argent = argent_en_jeu(conn, admin["tontine_id"], tour["id"]) if tour else {}
        release_conn(conn)
        journaliser_score(result, membre["id"], admin["tontine_id"], "commande_admin",
                          None, (cycle_adm or {}).get("cycle_actuel"))

        emoji_map = {"vert": "🟢", "jaune": "🟡", "orange": "🟠", "rouge": "🔴"}
        emoji = emoji_map.get(result["niveau"], "⚪")

        # Ce que voit l'admin : couleur, faits datés, pourcentage constaté (s'il est
        # mesuré), argent en jeu. Le score reste confidentiel (donnée interne du modèle).
        msg = (
            f"🛡️ *RISQUE DE FUITE, {membre['nom_complet']}* {emoji}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{texte_faits(result.get('faits'), result.get('signaux'), '      ')}\n"
            f"{ligne_pourcentage(pourcentage, '   ')}"
            f"{texte_argent(argent)}"
        )
        if est_owner(wa_admin):
            # Owner seulement : la donnée interne du modèle.
            msg += (f"\n🔒 *Détail owner* : score {result['score']}/100 · {VERSION_MODELE}\n")
            for k, v in result["features"].items():
                msg += f"   {k.replace('_', ' ').capitalize()} : {v}\n"
        msg += (
            "\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_BADF Ltd · Pourcentages mesurés sur les issues réelles, jamais estimés_"
        )
        return msg

    except Exception as e:
        log.error(f"❌ commande_admin_score_risque : {e}")
        return "❌ Erreur calcul du score."


def commande_admin_cas_difficile(wa_admin: str, args_texte: str) -> str:
    """
    Commande admin : 'cas [nom_membre] [description]'
    Escalade un événement social imprévu (mort, départ, panne téléphone,
    échange de tour) aux autres admins de la tontine pour décision collective.

    - Crée une entrée dans `cas_difficiles`
    - Met le membre concerné en statut Pause (ni Actif, ni Suspendu)
    - Suspend toutes les sanctions automatiques sur ce membre pendant 30j
    - Notifie tous les admins du groupe (pas le owner — c'est leur tontine)
    """
    conn = None
    try:
        if not args_texte or len(args_texte.split(None, 1)) < 2:
            return (
                "Usage : *cas [nom_membre] [description du cas]*\n\n"
                "Exemples :\n"
                "  cas Marie deces dans la famille\n"
                "  cas Jean veut echanger son tour avec Paul\n"
                "  cas Aminata a perdu son telephone\n\n"
                "Le membre est mis en pause 30 jours, et tous les admins "
                "de la tontine reçoivent une notification pour décider ensemble."
            )

        parts = args_texte.split(None, 1)
        nom_membre = parts[0]
        description = parts[1] if len(parts) > 1 else "(sans description)"

        conn = get_conn()
        # Récupérer la tontine de l'admin
        admin_info = fetchone(conn, """
            SELECT ag.tontine_id, t.nom AS nom_tontine
            FROM admins_groupe ag
            JOIN tontines t ON t.id = ag.tontine_id
            WHERE ag.whatsapp=%s LIMIT 1
        """, (wa_admin,))
        if not admin_info:
            release_conn(conn)
            return "❌ Vous n'êtes pas administrateur d'une tontine."

        tontine_id = admin_info["tontine_id"]
        nom_tontine = admin_info["nom_tontine"]

        # Trouver le membre dans cette tontine
        membre = fetchone(conn, """
            SELECT m.id, m.nom_complet, m.whatsapp
            FROM membres m
            JOIN adhesions a ON a.membre_id = m.id
            WHERE a.tontine_id=%s
              AND (LOWER(m.nom_complet) LIKE LOWER(%s) OR m.whatsapp = %s)
            LIMIT 1
        """, (tontine_id, f"%{nom_membre}%", nom_membre))
        if not membre:
            release_conn(conn)
            return f"❌ Membre '{nom_membre}' introuvable dans {nom_tontine}."

        # Récupérer le nom de l'admin déclarant
        declarant = fetchone(conn,
            "SELECT nom_complet FROM membres WHERE whatsapp=%s LIMIT 1", (wa_admin,))
        nom_declarant = declarant["nom_complet"] if declarant else wa_admin

        # 0. Un seul cas actif par membre et par tontine. L'adhésion est
        #    verrouillée d'abord : deux escalades simultanées se sérialisent.
        adhesion = fetchone(conn, """SELECT statut FROM adhesions
                                     WHERE membre_id=%s AND tontine_id=%s FOR UPDATE""",
                            (membre["id"], tontine_id))
        statut_adh = adhesion["statut"] if adhesion else None
        cas_ouvert = fetchone(conn, """SELECT id FROM cas_difficiles WHERE membre_id=%s AND tontine_id=%s
                                       AND statut='Actif' AND type_cas='Pause'""",
                              (membre["id"], tontine_id))
        if cas_ouvert and statut_adh == "Pause":
            conn.rollback()
            release_conn(conn)
            return (f"ℹ️ Un cas est déjà ouvert pour *{membre['nom_complet']}*. "
                    f"Clôturez-le avec *cas_resolu {nom_membre} reprend|retire*.")
        # Seul un membre actif peut être mis en pause : sinon la reprise
        # réactiverait un suspendu (sans frais de réactivation) ou un exclu.
        if statut_adh != "Actif":
            conn.rollback()
            release_conn(conn)
            return message_pause_refusee(membre["nom_complet"], nom_tontine, statut_adh)

        # Un cas Pause resté Actif alors que l'adhésion est Actif est périmé
        # (pause levée par un nouveau cycle) : il est clos avant le nouveau.
        q(conn, """UPDATE cas_difficiles SET statut='Termine'
                   WHERE membre_id=%s AND tontine_id=%s AND statut='Actif' AND type_cas='Pause'""",
          (membre["id"], tontine_id))

        # 1. Mettre le membre en Pause dans cette tontine
        q(conn, """
            UPDATE adhesions SET statut='Pause'
            WHERE membre_id=%s AND tontine_id=%s
        """, (membre["id"], tontine_id))

        # 2. Créer l'entrée cas_difficile
        q(conn, """
            INSERT INTO cas_difficiles
                (membre_id, tontine_id, type_cas, details, date_reprise, admin_id)
            VALUES (%s, %s, 'Pause', %s, NOW() + INTERVAL '30 days',
                    (SELECT id FROM membres WHERE whatsapp=%s LIMIT 1))
        """, (membre["id"], tontine_id, description, wa_admin))
        conn.commit()

        # 3. Notifier TOUS les admins de la tontine (sauf le déclarant)
        autres_admins = fetchall(conn, """
            SELECT whatsapp FROM admins_groupe
            WHERE tontine_id=%s AND whatsapp != %s
        """, (tontine_id, wa_admin))

        msg_aux_autres = (
            f"🤝 *CAS DIFFICILE : DÉCISION COLLECTIVE REQUISE*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Tontine    : *{nom_tontine}*\n"
            f"Déclaré par : {nom_declarant}\n"
            f"Membre     : *{membre['nom_complet']}*\n\n"
            f"📝 *Description :*\n_{description}_\n\n"
            f"👉 Le membre est mis en *PAUSE* 30 jours.\n"
            f"   Aucune sanction automatique pendant ce délai.\n\n"
            f"💬 Discutez avec les autres admins et décidez collectivement.\n"
            f"   Quand vous avez tranché, l'admin déclarant peut taper :\n"
            f"   • *cas_resolu {nom_membre.split()[0]} reprend* pour réactiver\n"
            f"   • *cas_resolu {nom_membre.split()[0]} retire* pour retirer définitivement\n\n"
            f"_BADF Ltd · Escalade humaine_"
        )
        release_conn(conn)
        conn = None
        # Le cas est enregistré : un échec d'envoi ne doit plus faire croire
        # à l'admin que l'escalade a échoué (sa relance créerait un doublon).
        for a in autres_admins:
            try:
                wa_prive(a["whatsapp"], msg_aux_autres)
            except Exception as e:
                log.error(f"❌ cas difficile : notification {a['whatsapp']} : {e}")
        try:
            log_audit("CAS_DIFFICILE_OUVERT",
                      f"Tontine:{nom_tontine} | Membre:{membre['nom_complet']} | {description[:80]}",
                      wa_admin)
        except Exception as e:
            log.error(f"❌ cas difficile : audit : {e}")

        nb_notifies = len(autres_admins)
        return (
            f"✅ *Cas escaladé*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Membre : *{membre['nom_complet']}* mis en pause 30 jours.\n"
            f"Toutes ses sanctions automatiques sont suspendues.\n\n"
            f"{nb_notifies} autre(s) admin(s) ont été notifié(s) "
            f"pour décider collectivement.\n\n"
            f"Quand la décision est prise :\n"
            f"  • *cas_resolu {nom_membre.split()[0]} reprend*\n"
            f"  • *cas_resolu {nom_membre.split()[0]} retire*\n\n"
            f"_BADF Ltd_"
        )

    except Exception as e:
        # Tous les retours normaux de la fonction relâchent déjà `conn` avant
        # de sortir (return n'atteint jamais ce bloc) — donc si on arrive ici,
        # `conn` (si acquis) n'a encore jamais été relâché. Sans ce release,
        # la connexion reste éternellement sortie du pool à chaque exception.
        if conn:
            release_conn(conn)
        log.error(f"❌ commande_admin_cas_difficile : {e}")
        return "❌ Erreur lors de l'escalade. Réessayez."


def langue_ou_fr(identifiant: str) -> str:
    """La langue du membre ; importée à l'appel, car core.socle importe ce module."""
    from katechon.core.langue import langue_ou_fr as _langue_ou_fr
    return _langue_ou_fr(identifiant)


def _message_reprise(nom_tontine: str, lang: str = "fr") -> str:
    return _t("cas.reprise", lang, nom=nom_tontine)


def message_pause_refusee(nom_membre: str, nom_tontine: str, statut) -> str:
    return (f"❌ *{nom_membre}* n'est pas actif dans {nom_tontine} "
            f"(statut : {statut or 'aucune adhésion'}) : pas de mise en pause.")


def _motif_like(texte: str) -> str:
    return "%" + texte.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def commande_admin_cas_resolu(wa_admin: str, args_texte: str) -> str:
    """
    Commande admin : 'cas_resolu [nom_membre] reprend|retire [tontine]'
    Clôt la décision collective ouverte par 'cas' :
      - reprend : l'adhésion repasse Actif (si elle est encore en Pause)
      - retire  : l'adhésion passe Quitte, sans bannissement, et ses tours
                  en attente passent Cede (plus de bouffage pour ce membre)
    Le cas passe Termine. Seuls les cas Pause actifs des tontines dont
    l'expéditeur est admin sont visibles ; un nom exact (ou un numéro) est
    préféré à une correspondance partielle ; le nom de la tontine en fin de
    commande départage un membre en pause dans plusieurs tontines.
    """
    usage = ("Usage : *cas_resolu [nom_membre] reprend|retire*\n\n"
             "Exemples :\n  cas_resolu Marie reprend\n  cas_resolu Jean retire\n"
             "  cas_resolu Jean retire Njangi Akwa  (si Jean est en pause dans plusieurs tontines)")
    mots = (args_texte or "").split()
    pos = next((i for i, m in enumerate(mots) if i > 0 and m.lower() in ("reprend", "retire")), None)
    if pos is None:
        return usage
    decision = mots[pos].lower()
    nom = " ".join(mots[:pos])
    nom_tontine = " ".join(mots[pos + 1:])
    # Un numéro saisi sans indicatif (6XXXXXXXX) retrouve +2376XXXXXXXX.
    chiffres = "".join(ch for ch in nom if ch.isdigit())
    if len(chiffres) < 8 or len(chiffres) < len(nom.replace(" ", "").lstrip("+")):
        chiffres = ""

    conn = None
    try:
        conn = get_conn()
        if not fetchone(conn, "SELECT 1 AS ok FROM admins_groupe WHERE whatsapp=%s LIMIT 1", (wa_admin,)):
            return "❌ Vous n'êtes pas administrateur d'une tontine."
        cas = fetchall(conn, """
            SELECT c.id, c.membre_id, c.tontine_id, m.nom_complet, m.whatsapp, t.nom AS nom_tontine,
                   (LOWER(m.nom_complet) = LOWER(%s) OR m.whatsapp = %s
                    OR (%s <> '' AND regexp_replace(m.whatsapp, '[^0-9]', '', 'g') LIKE %s)) AS exact
            FROM cas_difficiles c
            JOIN membres m ON m.id = c.membre_id
            JOIN tontines t ON t.id = c.tontine_id
            WHERE c.statut='Actif' AND c.type_cas='Pause'
              AND c.tontine_id IN (SELECT tontine_id FROM admins_groupe WHERE whatsapp=%s)
              AND (LOWER(m.nom_complet) LIKE %s OR m.whatsapp=%s
                   OR (%s <> '' AND regexp_replace(m.whatsapp, '[^0-9]', '', 'g') LIKE %s))
              AND (%s = '' OR LOWER(t.nom) = LOWER(%s))
            ORDER BY m.nom_complet, t.nom, c.id
            FOR UPDATE OF c
        """, (nom, nom, chiffres, "%" + chiffres, wa_admin, _motif_like(nom), nom, chiffres, "%" + chiffres,
              nom_tontine, nom_tontine))
        if any(c["exact"] for c in cas):
            cas = [c for c in cas if c["exact"]]
        if not cas:
            conn.rollback()
            ou = f"dans {nom_tontine}" if nom_tontine else "dans vos tontines"
            return f"❌ Aucun cas ouvert pour '{nom}' {ou}."
        if len({(c["membre_id"], c["tontine_id"]) for c in cas}) > 1:
            conn.rollback()
            vus, liste = set(), []
            homonymes = [(c["nom_complet"].lower(), c["nom_tontine"]) for c in cas]
            for c in cas:
                if (c["membre_id"], c["tontine_id"]) not in vus:
                    vus.add((c["membre_id"], c["tontine_id"]))
                    # Deux homonymes dans la même tontine : seul le numéro les distingue.
                    cle = (c["whatsapp"] if homonymes.count((c["nom_complet"].lower(), c["nom_tontine"])) > 1
                           else c["nom_complet"])
                    liste.append(f"  • cas_resolu {cle} {decision} {c['nom_tontine']}")
            return (f"❓ Plusieurs cas ouverts correspondent à '{nom}'. Tapez l'une de ces commandes :\n"
                    + "\n".join(liste))
        c = cas[0]
        reactive = False
        if decision == "reprend":
            reactive = q(conn, """UPDATE adhesions SET statut='Actif'
                                  WHERE membre_id=%s AND tontine_id=%s AND statut='Pause'""",
                         (c["membre_id"], c["tontine_id"])).rowcount > 0
            if not reactive:
                actuel = fetchone(conn, "SELECT statut FROM adhesions WHERE membre_id=%s AND tontine_id=%s",
                                  (c["membre_id"], c["tontine_id"]))
        else:
            q(conn, "UPDATE adhesions SET statut='Quitte' WHERE membre_id=%s AND tontine_id=%s",
              (c["membre_id"], c["tontine_id"]))
            # Comme une cession (menu 9 C) : ses tours non servis ne seront pas payés.
            # Un tour bloqué ou approuvé est libéré avec le reste : le retrait prime sur le
            # soupçon (ni interception ni saisie de caution).
            q(conn, """UPDATE liste_passage
                       SET statut='Cede', bloque_suspect=0, date_blocage=NULL,
                           debloque_le=NULL, debloque_pour=NULL, bouffage_complet=0
                       WHERE membre_id=%s AND tontine_id=%s AND statut='En_attente'""",
              (c["membre_id"], c["tontine_id"]))
        q(conn, "UPDATE cas_difficiles SET statut='Termine' WHERE id = ANY(%s)", ([x["id"] for x in cas],))
        autres = fetchall(conn, "SELECT whatsapp FROM admins_groupe WHERE tontine_id=%s AND whatsapp != %s",
                          (c["tontine_id"], wa_admin))
        conn.commit()
        release_conn(conn)
        conn = None

        if decision == "retire":
            titre = f"✅ *Cas résolu : {c['nom_complet']} retiré de {c['nom_tontine']}*"
            au_membre = _t("cas.fin_participation", langue_ou_fr(c["whatsapp"]), nom=c["nom_tontine"])
        elif reactive:
            titre = f"✅ *Cas résolu : {c['nom_complet']} réactivé*"
            au_membre = _message_reprise(c["nom_tontine"], langue_ou_fr(c["whatsapp"]))
        else:
            statut = actuel["statut"] if actuel else "aucune adhésion"
            titre = (f"ℹ️ *Cas clos : {c['nom_complet']} n'était plus en pause (statut : {statut})*\n"
                     f"Adhésion inchangée.")
            au_membre = None
        aux_admins = (f"🤝 *CAS DIFFICILE CLOS, {c['nom_tontine']}*\n"
                      f"Membre : *{c['nom_complet']}*\nDécision : *{decision}*")
        envois = [(a["whatsapp"], aux_admins) for a in autres]
        if au_membre:
            envois.append((c["whatsapp"], au_membre))
        for dest, texte in envois:
            try:
                wa_prive(dest, texte)
            except Exception as e:
                log.error(f"❌ cas_resolu : notification {dest} : {e}")
        try:
            log_audit("CAS_DIFFICILE_RESOLU",
                      f"Tontine:{c['nom_tontine']} | Membre:{c['nom_complet']} | {decision}", wa_admin)
        except Exception as e:
            log.error(f"❌ cas_resolu : audit : {e}")
        return f"{titre}\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n{len(autres)} autre(s) admin(s) informé(s).\n\n_BADF Ltd_"
    except Exception as e:
        log.error(f"❌ commande_admin_cas_resolu : {e}")
        return "❌ Erreur lors de la clôture du cas. Réessayez."
    finally:
        if conn:
            release_conn(conn)


# Date de reprise effective : le menu 9 A écrivait le texte JJ/MM/AAAA tel quel
# dans la colonne DATE (lu selon le DateStyle du serveur, donc parfois inversé) ;
# le texte saisi, conservé dans details, fait foi.
_REPRISE_EFFECTIVE = """COALESCE(CASE WHEN {c}.details ~ '^Pause jusqu''au [0-9]{{2}}/[0-9]{{2}}/[0-9]{{4}}$'
                     THEN to_date(right({c}.details, 10), 'DD/MM/YYYY') END, {c}.date_reprise)"""


@healed()
def lever_pauses_echues():
    """
    Job quotidien : lève les pauses (commande 'cas' ou menu admin 9 A) dont la
    date de reprise est atteinte. Les cas échus sont clos ; l'adhésion repasse
    Actif seulement si elle est encore en Pause et qu'aucune autre pause active
    ne court encore. Un seul message par membre et par tontine.
    """
    conn = None
    try:
        conn = get_conn()
        echus = fetchall(conn, f"""
            SELECT c.id, c.membre_id, c.tontine_id, m.whatsapp, m.nom_complet, t.nom AS nom_tontine,
                   EXISTS (SELECT 1 FROM cas_difficiles c2
                           WHERE c2.membre_id = c.membre_id AND c2.tontine_id = c.tontine_id
                             AND c2.statut='Actif' AND c2.type_cas='Pause'
                             AND ({_REPRISE_EFFECTIVE.format(c="c2")} IS NULL
                                  OR {_REPRISE_EFFECTIVE.format(c="c2")} > CURRENT_DATE)) AS autre_pause
            FROM cas_difficiles c
            JOIN membres m ON m.id = c.membre_id
            JOIN tontines t ON t.id = c.tontine_id
            WHERE c.statut='Actif' AND c.type_cas='Pause'
              AND {_REPRISE_EFFECTIVE.format(c="c")} <= CURRENT_DATE
            ORDER BY c.id
            FOR UPDATE OF c
        """)
        repris, vus = [], set()
        for c in echus:
            q(conn, "UPDATE cas_difficiles SET statut='Termine' WHERE id=%s", (c["id"],))
            cle = (c["membre_id"], c["tontine_id"])
            if cle in vus or c["autre_pause"]:
                continue
            vus.add(cle)
            if q(conn, """UPDATE adhesions SET statut='Actif'
                          WHERE membre_id=%s AND tontine_id=%s AND statut='Pause'""", cle).rowcount > 0:
                repris.append(c)
        conn.commit()
        release_conn(conn)
        conn = None
        for c in repris:
            try:
                wa_prive(c["whatsapp"], _message_reprise(c["nom_tontine"], langue_ou_fr(c["whatsapp"])))
            except Exception as e:
                log.error(f"❌ lever_pauses_echues : notification {c['whatsapp']} : {e}")
            try:
                log_audit("PAUSE_LEVEE", f"Tontine:{c['nom_tontine']} | Membre:{c['nom_complet']}", c["whatsapp"])
            except Exception as e:
                log.error(f"❌ lever_pauses_echues : audit : {e}")
        if echus:
            log.info(f"▶️ Pauses échues : {len(echus)} cas clos, {len(repris)} membre(s) réactivé(s)")
    finally:
        if conn:
            release_conn(conn)
