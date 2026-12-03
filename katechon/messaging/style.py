"""
Règles visuelles communes des messages du bot (WhatsApp et Telegram).

- SEP : un séparateur unique, assez court pour tenir sur la largeur d'un téléphone
  (les anciens faisaient de 26 à 57 caractères et passaient à la ligne).
- PIED : la signature en bas des messages.
- Lignes de menu « N · icône Libellé » : lisibles telles quelles sur WhatsApp ;
  sur Telegram elles deviennent des boutons (messaging/telegram.boutons).
- carte_groupe : la forme des messages postés dans un groupe (titre avec icône,
  tontine et date, blocs, pied de page).

Aucun import du bot ici : i18n.py, messages.py et les handlers peuvent l'utiliser.
"""

__all__ = ["SEP", "PIED", "carte_groupe", "barre", "date_longue"]

SEP = "━" * 16
PIED = "_Katechon OS · BADF Ltd_"

_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
         "septembre", "octobre", "novembre", "décembre")


def date_longue(jour) -> str:
    """« mercredi 3 décembre » : en français, quelle que soit la langue du serveur
    (strftime %A/%B donnait « Wednesday 03 December »)."""
    return f"{_JOURS[jour.weekday()]} {jour.day} {_MOIS[jour.month - 1]}"


def barre(fait: int, total: int, cases: int = 10) -> str:
    """Barre de progression « ▰▰▰▰▱▱▱▱▱▱ » (fait sur total)."""
    if total <= 0:
        return "▱" * cases
    pleines = max(0, min(cases, round(cases * fait / total)))
    return "▰" * pleines + "▱" * (cases - pleines)


def carte_groupe(icone: str, titre: str, tontine: str, *blocs: str, quand: str = None) -> str:
    """Un message de groupe :

        icône *Titre*
        🏦 Tontine · quand
        ━━━━━━━━━━━━━━━━
        bloc 1

        bloc 2
        ━━━━━━━━━━━━━━━━
        _Katechon OS · BADF Ltd_
    """
    tete = f"{icone} *{titre}*\n🏦 {tontine}" + (f" · {quand}" if quand else "")
    corps = "\n\n".join(b for b in blocs if b)
    return f"{tete}\n{SEP}\n{corps}\n{SEP}\n{PIED}"
