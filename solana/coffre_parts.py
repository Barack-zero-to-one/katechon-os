"""
Phase 2, simulation en boucle fermee : coffre a parts (standard ERC-4626) en entiers.

    prix de la part = total des actifs (principal + rendement) / total des parts

Comme ERC-4626, les conversions ajoutent un decalage virtuel de 1 (contre
l'attaque par inflation du premier depot) et arrondissent toujours en faveur
du coffre : vers le bas a l'entree et au rachat, vers le haut quand on retire
un montant precis. Aucun flottant : les taux sont des fractions exactes.

Le scenario A tourne en deux modes, cote a cote :
  epargne  le capital reste bloque 12 mois (chiffres de la spec Serie A) ;
  rosca    la cagnotte sort chez le beneficiaire a chaque tour, le coffre ne
           garde l'argent que quelques jours (une vraie tontine).

Lancer depuis la racine du depot :
    python solana/coffre_parts.py
"""
import argparse
import sys
from collections import defaultdict
from decimal import Decimal, localcontext
from fractions import Fraction

from coffre_usdc import TAUX_FICTIF_FCFA_PAR_USDC, unites_en_usdc
from grand_livre import UNITES_PAR_USDC, GrandLivre, _entier, scenario_transfert

APY_FICTIF = "0.055"     # rendement annuel de demonstration, pas un cours reel
JOURS_PAR_MOIS = 30


def taux_periode(apy=APY_FICTIF, jours=JOURS_PAR_MOIS) -> Fraction:
    """(1 + apy) ^ (jours / 360) - 1, calcule en Decimal a 50 chiffres puis fige en fraction."""
    if not 0 <= jours <= JOURS_PAR_MOIS:
        raise ValueError(f"jours de flottant invalides : entre 0 et {JOURS_PAR_MOIS} ({jours!r})")
    if jours == 0:
        return Fraction(0)
    with localcontext() as ctx:
        ctx.prec = 50
        return Fraction((1 + Decimal(apy)) ** (Decimal(jours) / (12 * JOURS_PAR_MOIS)) - 1)


class CoffreParts:
    """Coffre dont les actifs vivent dans le compte `compte` du grand livre."""

    def __init__(self, livre: GrandLivre, compte: str = "coffre"):
        self.livre = livre
        self.compte = compte
        self.total_actifs = 0
        self.total_parts = 0
        self.parts = defaultdict(int)

    def _parts_pour(self, unites, vers_le_haut=False) -> int:
        num, den = unites * (self.total_parts + 1), self.total_actifs + 1
        return -(-num // den) if vers_le_haut else num // den

    def prix_part(self) -> int:
        """Prix d'une part, en micro-USDC par million de parts."""
        return (self.total_actifs + 1) * UNITES_PAR_USDC // (self.total_parts + 1)

    def deposer(self, membre: str, unites) -> int:
        _entier(unites, zero_ok=False)
        parts = self._parts_pour(unites)
        if parts == 0:
            raise ValueError("depot trop petit : zero part")
        self.livre.virement(membre, self.compte, unites)
        self.total_actifs += unites
        self.total_parts += parts
        self.parts[membre] += parts
        return parts

    def racheter(self, membre: str, parts, vers: str | None = None) -> int:
        """Rend la valeur de `parts`, arrondie vers le bas."""
        _entier(parts, zero_ok=False)
        if parts > self.parts[membre]:
            raise ValueError(f"parts insuffisantes pour {membre} : {self.parts[membre]} < {parts}")
        unites = parts * (self.total_actifs + 1) // (self.total_parts + 1)
        if unites:
            self.livre.virement(self.compte, vers or membre, unites)
        self.total_actifs -= unites
        self.total_parts -= parts
        self.parts[membre] -= parts
        return unites

    def retirer(self, membre: str, unites, vers: str) -> int:
        """Retire exactement `unites` vers `vers` ; les parts brulees sont arrondies vers le haut."""
        _entier(unites, zero_ok=False)
        parts = self._parts_pour(unites, vers_le_haut=True)
        if parts > self.parts[membre]:
            raise ValueError(f"parts insuffisantes pour {membre} : {self.parts[membre]} < {parts}")
        self.livre.virement(self.compte, vers, unites)
        self.total_actifs -= unites
        self.total_parts -= parts
        self.parts[membre] -= parts
        return parts

    def appliquer_rendement(self, taux) -> int:
        """Ajoute total_actifs x taux, arrondi vers le bas. Le prix de la part monte, les parts non."""
        if isinstance(taux, (float, bool)) or not isinstance(taux, (int, Fraction)) or taux < 0:
            raise ValueError(f"taux de rendement invalide : fraction positive attendue ({taux!r})")
        interet = int(self.total_actifs * Fraction(taux))
        if interet:
            self.livre.rendement(self.compte, interet)
            self.total_actifs += interet
        return interet

    def verifier(self) -> list:
        erreurs = []
        if self.total_actifs != self.livre.soldes[self.compte]:
            erreurs.append(f"actifs du coffre {self.total_actifs} != solde du compte {self.livre.soldes[self.compte]}")
        somme = sum(self.parts.values())
        if self.total_parts != somme:
            erreurs.append(f"total des parts {self.total_parts} != somme des parts {somme}")
        return erreurs


def scenario_tontine(mode="epargne", membres=90, cotisation_fcfa=50_000, mois=12,
                     taux_fcfa=TAUX_FICTIF_FCFA_PAR_USDC, apy=APY_FICTIF, jours_flottant=15) -> dict:
    """Scenario A, un pas par mois. Les membres cotisent en debut de mois."""
    if mode not in ("epargne", "rosca"):
        raise ValueError(f"mode inconnu : {mode}")
    if isinstance(membres, bool) or not isinstance(membres, int) or membres < 1:
        raise ValueError(f"nombre de membres invalide : {membres!r}")
    if isinstance(mois, bool) or not isinstance(mois, int) or mois < 1:
        raise ValueError(f"nombre de mois invalide : {mois!r}")
    r_flottant = taux_periode(apy, jours_flottant)
    r_reste = taux_periode(apy, JOURS_PAR_MOIS - jours_flottant)
    r_mois = taux_periode(apy, JOURS_PAR_MOIS)

    livre = GrandLivre()
    coffre = CoffreParts(livre)
    noms = [f"membre_{i + 1}" for i in range(membres)]
    principal = verse = 0
    prix, erreurs = [], []
    for m in range(1, mois + 1):
        depots = {}
        for nom in noms:
            unites = livre.entree_fiat("FCFA", cotisation_fcfa, taux_fcfa, nom)
            coffre.deposer(nom, unites)
            depots[nom] = unites
            principal += unites
        if mode == "epargne":
            coffre.appliquer_rendement(r_mois)
        else:
            coffre.appliquer_rendement(r_flottant)
            for nom, unites in depots.items():     # la cagnotte du tour sort, le rendement reste
                coffre.retirer(nom, unites, vers=f"beneficiaire_mois_{m}")
                verse += unites
            coffre.appliquer_rendement(r_reste)
        prix.append(coffre.prix_part())
        erreurs += [f"mois {m} : {e}" for e in livre.verifier() + coffre.verifier()]

    return {
        "mode": mode, "membres": membres, "mois": mois,
        "principal": principal, "verse_aux_beneficiaires": verse,
        "capital_final": coffre.total_actifs, "rendement": livre.rendement_total,
        "gain_par_membre": livre.rendement_total // membres,
        "prix_part_mensuel": prix, "erreurs": erreurs,
    }


# ── Ligne de commande ────────────────────────────────────────────────────────

def _afficher_tontine(r: dict) -> None:
    titre = {"epargne": "epargne bloquee", "rosca": "ROSCA, la cagnotte sort a chaque tour"}[r["mode"]]
    print(f"Scenario A ({titre}) : {r['membres']} membres sur {r['mois']} mois")
    print(f"  Principal cotise      : {unites_en_usdc(r['principal'])} USDC")
    if r["mode"] == "rosca":
        print(f"  Verse aux tours       : {unites_en_usdc(r['verse_aux_beneficiaires'])} USDC")
    print(f"  Coffre a la fin       : {unites_en_usdc(r['capital_final'])} USDC")
    print(f"  Rendement de l'annee  : {unites_en_usdc(r['rendement'])} USDC")
    print(f"  Gain par membre       : {unites_en_usdc(r['gain_par_membre'])} USDC")
    print(f"  Invariants            : {'PASS' if not r['erreurs'] else 'FAIL ' + '; '.join(r['erreurs'])}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Grand livre et coffre a parts de la phase 2 (simulation, montants fictifs).")
    ap.add_argument("--membres", type=int, default=90)
    ap.add_argument("--cotisation", type=int, default=50_000, help="cotisation mensuelle par membre, en FCFA")
    ap.add_argument("--mois", type=int, default=12)
    ap.add_argument("--apy", default=APY_FICTIF, help="rendement annuel fictif, en chaine (0.055)")
    ap.add_argument("--jours-flottant", type=int, default=15, help="jours ou la cagnotte reste au coffre (ROSCA)")
    ap.add_argument("--transfert", type=int, default=15_000, help="montant MoMo vers PIX, en FCFA")
    a = ap.parse_args(argv)

    print("KATECHON OS, phase 2 : simulation en boucle fermee (montants fictifs)")
    for mode in ("rosca", "epargne"):
        _afficher_tontine(scenario_tontine(mode, a.membres, a.cotisation, a.mois,
                                           apy=a.apy, jours_flottant=a.jours_flottant))
    b = scenario_transfert(fcfa=a.transfert)
    print(f"Scenario B : {a.transfert} FCFA en Mobile Money vers PIX")
    print(f"  Converti en USDC      : {unites_en_usdc(b['brut'])}")
    print(f"  Frais d'entree, gas   : {unites_en_usdc(b['frais_onramp'])}, {unites_en_usdc(b['gas'])}")
    print(f"  Recu par le LP Bresil : {unites_en_usdc(b['recu_lp'])}")
    print(f"  Frais de sortie PIX   : {unites_en_usdc(b['frais_offramp'])}")
    print(f"  Credite en PIX        : {b['centavos'] // 100},{b['centavos'] % 100:02d} BRL")
    print(f"  Invariants            : {'PASS' if not b['erreurs'] else 'FAIL ' + '; '.join(b['erreurs'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
