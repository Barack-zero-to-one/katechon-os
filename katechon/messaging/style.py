"""
Règles visuelles communes des messages du bot (WhatsApp et Telegram).

- SEP : un séparateur unique, assez court pour tenir sur la largeur d'un téléphone
  (les anciens faisaient de 26 à 57 caractères et passaient à la ligne).
- PIED : la signature en bas des messages.
- Lignes de menu « N · icône Libellé » : lisibles telles quelles sur WhatsApp ;
  sur Telegram elles deviennent des boutons (messaging/telegram.boutons).

Aucun import du bot ici : i18n.py, messages.py et les handlers peuvent l'utiliser.
"""

__all__ = ["SEP", "PIED"]

SEP = "━" * 16
PIED = "_Katechon OS · BADF Ltd_"

