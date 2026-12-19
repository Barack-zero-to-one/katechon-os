"""
Phase 2, simulation en boucle fermee : grand livre en entiers.

Chaque montant est un entier : micro-USDC (6 decimales) cote chaine, unite
mineure cote fiat (franc FCFA, centavo BRL). Les frais sont en points de base,
les taux sont des fractions exactes, jamais des flottants. Toute conversion
arrondit vers le bas et garde son reste, pour que l'invariant tombe juste :

    supply == somme des soldes == emis - brule
    fiat entre == valeur convertie + reste      (par devise)
    valeur sortie == fiat verse + reste         (par devise)

Ce n'est jamais de l'argent reel : taux, frais et rendement sont fictifs.
"""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction

from coffre_usdc import DECIMALES

UNITES_PAR_USDC = 10 ** DECIMALES
BPS = 10_000


def _entier(montant, zero_ok=True) -> int:
    if isinstance(montant, bool) or not isinstance(montant, int) or montant < (0 if zero_ok else 1):
        raise ValueError(f"montant invalide : entier {'positif' if zero_ok else 'strictement positif'} attendu ({montant!r})")
    return montant


def taux_exact(taux) -> Fraction:
    """Taux en fraction exacte. Refuse les flottants, qui ne representent pas 5.714."""
    if isinstance(taux, float):
        raise ValueError("taux invalide : pas de flottant, passe une chaine comme \"5.714\"")
    t = Fraction(Decimal(taux)) if isinstance(taux, (str, Decimal)) else Fraction(taux)
    if t <= 0:
        raise ValueError("taux invalide : doit etre strictement positif")
    return t


def frais(montant, bps) -> int:
    """Frais en points de base, arrondis vers le bas : jamais plus que le taux annonce."""
    _entier(montant)
    if isinstance(bps, bool) or not isinstance(bps, int) or not 0 <= bps <= BPS:
        raise ValueError(f"points de base invalides : entre 0 et {BPS} ({bps!r})")
    return montant * bps // BPS


class GrandLivre:
    """Comptes en micro-USDC, plus le suivi exact des entrees et sorties fiat."""

    def __init__(self):
        self.soldes = defaultdict(int)
        self.supply = 0
        self.emis_fiat = 0
        self.rendement_total = 0
        self.brule_total = 0
        self.entrees_fiat = defaultdict(int)
        self.valeur_entree = defaultdict(Fraction)
        self.reste_entree = defaultdict(Fraction)
        self.sorties_fiat = defaultdict(int)
        self.valeur_sortie = defaultdict(Fraction)
        self.reste_sortie = defaultdict(Fraction)
        self.journal = []

    def entree_fiat(self, devise: str, montant, taux, compte: str) -> int:
        """Rampe d'entree : `montant` en unite mineure, `taux` unites mineures par USDC."""
        _entier(montant)
        t = taux_exact(taux)
        unites = montant * UNITES_PAR_USDC * t.denominator // (t.numerator)
        if unites < 1:
            raise ValueError("montant trop petit : moins d'un micro-USDC")
        valeur = Fraction(unites) * t / UNITES_PAR_USDC
        self.entrees_fiat[devise] += montant
        self.valeur_entree[devise] += valeur
        self.reste_entree[devise] += montant - valeur
        self.soldes[compte] += unites
        self.supply += unites
        self.emis_fiat += unites
        self.journal.append(("entree_fiat", devise, montant, compte, unites))
        return unites

    def virement(self, source: str, dest: str, unites) -> None:
        _entier(unites, zero_ok=False)
        if self.soldes[source] < unites:
            raise ValueError(f"solde insuffisant sur {source} : {self.soldes[source]} < {unites}")
        self.soldes[source] -= unites
        self.soldes[dest] += unites
        self.journal.append(("virement", source, dest, unites))

    def sortie_fiat(self, devise: str, compte: str, unites, taux) -> int:
        """Rampe de sortie : brule `unites` et verse l'equivalent fiat, arrondi vers le bas."""
        _entier(unites, zero_ok=False)
        t = taux_exact(taux)
        if self.soldes[compte] < unites:
            raise ValueError(f"solde insuffisant sur {compte} : {self.soldes[compte]} < {unites}")
        valeur = Fraction(unites) * t / UNITES_PAR_USDC
        verse = valeur.numerator // valeur.denominator
        self.soldes[compte] -= unites
        self.supply -= unites
        self.brule_total += unites
        self.sorties_fiat[devise] += verse
        self.valeur_sortie[devise] += valeur
        self.reste_sortie[devise] += valeur - verse
        self.journal.append(("sortie_fiat", devise, compte, unites, verse))
        return verse

    def rendement(self, compte: str, unites) -> None:
        """Rendement simule (bons du Tresor fictifs) : des unites creees hors fiat, tracees a part."""
        _entier(unites, zero_ok=False)
        self.soldes[compte] += unites
        self.supply += unites
        self.rendement_total += unites
        self.journal.append(("rendement", compte, unites))

    def verifier(self) -> list:
        """Liste des invariants casses, vide si tout tombe juste. Aucune tolerance."""
        erreurs = []
        somme = sum(self.soldes.values())
        if self.supply != somme:
            erreurs.append(f"supply {self.supply} != somme des soldes {somme}")
        attendu = self.emis_fiat + self.rendement_total - self.brule_total
        if self.supply != attendu:
            erreurs.append(f"supply {self.supply} != emis {self.emis_fiat} + rendement "
                           f"{self.rendement_total} - brule {self.brule_total}")
        negatifs = sorted(c for c, s in self.soldes.items() if s < 0)
        if negatifs:
            erreurs.append(f"soldes negatifs : {', '.join(negatifs)}")
        for d in sorted(self.entrees_fiat):
            if self.entrees_fiat[d] != self.valeur_entree[d] + self.reste_entree[d] or self.reste_entree[d] < 0:
                erreurs.append(f"entree {d} non reconciliee")
        for d in sorted(self.sorties_fiat):
            if self.valeur_sortie[d] != self.sorties_fiat[d] + self.reste_sortie[d] or self.reste_sortie[d] < 0:
                erreurs.append(f"sortie {d} non reconciliee")
        return erreurs


def scenario_transfert(fcfa=15_000, taux_fcfa=600, brl_par_usdc="5.714",
                       frais_onramp_bps=80, gas=500, frais_offramp_bps=50) -> dict:
    """Scenario B : Mobile Money en FCFA vers PIX en BRL, en passant par l'USDC simule."""
    livre = GrandLivre()
    brut = livre.entree_fiat("FCFA", fcfa, taux_fcfa, "client")
    f_on = frais(brut, frais_onramp_bps)
    if f_on:
        livre.virement("client", "frais_onramp", f_on)
    if gas:
        livre.virement("client", "gas", gas)
    recu = brut - f_on - gas
    livre.virement("client", "lp_bresil", recu)
    f_off = frais(recu, frais_offramp_bps)
    if f_off:
        livre.virement("lp_bresil", "frais_offramp", f_off)
    converti = recu - f_off
    centavos = livre.sortie_fiat("BRL", "lp_bresil", converti, taux_exact(brl_par_usdc) * 100)
    return {
        "brut": brut, "frais_onramp": f_on, "gas": gas, "recu_lp": recu,
        "frais_offramp": f_off, "converti": converti, "centavos": centavos,
        "erreurs": livre.verifier(), "livre": livre,
    }
