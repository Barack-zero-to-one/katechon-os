"""
ACHILLE OS : paiement global vers les 10 plus gros receveurs du Global South.

Architecture en etoile autour de l'USDC : le rail local du pays de depart entre,
la valeur passe en USDC sans que le client le voie, puis le LP du pays d'arrivee
paie en monnaie locale. Les 10 plus gros receveurs de 2025 (Inde, Mexique,
Philippines, Egypte, Pakistan, Bangladesh, Guatemala, Nigeria, Maroc, Colombie)
s'envoient de l'argent entre eux, et la diaspora (Etats-Unis, zone euro) et le
Golfe (Emirats, Arabie saoudite) leur envoient : 130 corridors.

Reprend le relayer de boucle_fermee.py (retry, priority fee, ecoute des Memo
contre le double mint, idempotence, conformite, chaos) et le grand livre exact.
Tous les montants sont des entiers, dans l'unite la plus petite de chaque
devise. Les taux sont fictifs, sauf les ancrages officiels de l'AED et du SAR.
Les frais (0,8 % a l'entree, 0,5 % a la sortie) sont ceux de la simulation, pas
un prix de marche.

    python solana/achille.py [--mois 12]
    python solana/achille.py --echantillon
    python solana/achille.py --devnet --keypair C:/chemin/hors/depot/payer.json
"""
import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from solders.keypair import Keypair
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import mint_to_checked
from spl.token.models import MintToCheckedParams

from boucle_fermee import (
    SECONDES_PAR_MOIS,
    SEUIL_REEQUILIBRAGE_PCT,
    TTL_DEVIS,
    Chaos,
    Conformite,
    EchecRPC,
    Oracle,
    Relayer,
    _centile,
    _dossier_sur,
    memos,
)
from coffre_usdc import DECIMALES, instruction_versement, instructions_comptes, instructions_mint, verifier_mint
from grand_livre import BPS, UNITES_PAR_USDC, frais, taux_exact
from preuves_devnet import (
    ChaineDevnet,
    ChaineLiteSVM,
    ClientRPC,
    ata,
    charger_payeur,
    ix_memo,
    lien_compte,
    lien_tx,
    u,
)

MONTANT_TYPE_USDC = 200                     # reference de la Banque mondiale pour le cout d'un envoi
PLAFOND_MENSUEL = 2_000 * UNITES_PAR_USDC   # par payeur, en micro-USDC (fictif)
RESERVE_LP_USDC = 5_000                     # reserve initiale de chaque LP, en equivalent USDC


@dataclass(frozen=True)
class Pays:
    code: str
    nom: str
    devise: str
    decimales: int
    taux: str           # unites de la devise par USDC
    receveur: bool      # a un LP qui paie en monnaie locale

    @property
    def taux_mineur(self) -> Fraction:
        """Unites mineures (cents, paise, kobo...) par USDC."""
        return taux_exact(self.taux) * 10 ** self.decimales


# Reçu en 2025 (Banque mondiale, IDB, banques centrales) : Inde ~150,7 Md$, Mexique ~62 a 64,
# Philippines ~41,5, Egypte ~41,5, Pakistan ~40,4, Bangladesh ~33,8, Guatemala ~21,6 a 25,5,
# Nigeria ~22,8, Maroc ~13,7, Colombie ~13,1. Taux fictifs.
PAYS = {p.code: p for p in [
    Pays("IN", "Inde", "INR", 2, "85", True),
    Pays("MX", "Mexique", "MXN", 2, "18.5", True),
    Pays("PH", "Philippines", "PHP", 2, "58", True),
    Pays("EG", "Egypte", "EGP", 2, "50", True),
    Pays("PK", "Pakistan", "PKR", 2, "280", True),
    Pays("BD", "Bangladesh", "BDT", 2, "120", True),
    Pays("GT", "Guatemala", "GTQ", 2, "7.7", True),
    Pays("NG", "Nigeria", "NGN", 2, "1500", True),
    Pays("MA", "Maroc", "MAD", 2, "9.5", True),
    Pays("CO", "Colombie", "COP", 0, "4000", True),
    Pays("US", "Etats-Unis", "USD", 2, "1", False),
    Pays("EU", "Zone euro", "EUR", 2, "0.92", False),
    Pays("AE", "Emirats arabes unis", "AED", 2, "3.6725", False),    # ancrage officiel
    Pays("SA", "Arabie saoudite", "SAR", 2, "3.75", False),          # ancrage officiel
]}


def corridors() -> list:
    """Tout pays vers tout receveur, sauf lui-meme : 4 x 10 + 10 x 9 = 130."""
    return [(d, a) for d in PAYS for a in PAYS if a != d and PAYS[a].receveur]


def _pays(code) -> Pays:
    if code not in PAYS:
        raise ValueError(f"pays inconnu : {code}")
    return PAYS[code]


def montant_equivalent(code, usdc) -> int:
    """Montant en unite mineure de la devise du pays, pour `usdc` USDC au taux fictif."""
    t = _pays(code).taux_mineur * usdc
    return t.numerator // t.denominator


class DevisGlobal:
    def __init__(self, quote_id, depart, arrivee, montant, taux, expire):
        self.quote_id, self.depart, self.arrivee = quote_id, depart, arrivee
        self.montant, self.taux, self.expire = montant, taux, expire


class RelayerGlobal(Relayer):
    """Le relayer de boucle_fermee, etendu a tous les corridors : un LP et une reserve par receveur."""

    def __init__(self, conformite=None, chaos=None, horloge=None, dormir=asyncio.sleep,
                 amplitude_bps=15, graine=7, frais_onramp_bps=80, gas=500, frais_offramp_bps=50):
        super().__init__(conformite=conformite or Conformite(plafond_mensuel_fcfa=PLAFOND_MENSUEL),
                         chaos=chaos, horloge=horloge, dormir=dormir, frais_onramp_bps=frais_onramp_bps,
                         gas=gas, frais_offramp_bps=frais_offramp_bps)
        recv = [c for c, p in PAYS.items() if p.receveur]
        self.oracles = {c: Oracle(base=PAYS[c].taux_mineur, amplitude_bps=amplitude_bps, graine=graine + i)
                        for i, c in enumerate(recv)}
        self.reserves_initiales = {c: montant_equivalent(c, RESERVE_LP_USDC) for c in recv}
        self.reserves = dict(self.reserves_initiales)
        self.verse = dict.fromkeys(recv, 0)
        self.reequilibre = dict.fromkeys(recv, 0)
        self.fx_pnl = dict.fromkeys(recv, Fraction(0))
        self.flux = {}          # (depart, arrivee) -> envoye, recu, transferts

    # -- devis
    def coter(self, depart, arrivee, montant) -> DevisGlobal:
        _pays(depart)
        if not _pays(arrivee).receveur:
            raise ValueError(f"pays d'arrivee sans LP : {arrivee}")
        if depart == arrivee:
            raise ValueError(f"corridor invalide : {depart} vers {arrivee}")
        self._n_devis += 1
        d = DevisGlobal(f"q{self._n_devis}", depart, arrivee, montant, self.oracles[arrivee].taux(),
                        self.horloge.secondes + TTL_DEVIS)
        self.devis[d.quote_id] = d
        return d

    def _rembourser(self, cle, depart, montant, raison):
        devise = PAYS[depart].devise
        self._evt("REFUND_ISSUED", cle, raison=raison, devise=devise, montant=montant)
        return {"statut": "REFUND_ISSUED", "raison": raison, "devise": devise, "montant_rembourse": montant}

    # -- transfert
    async def _transferer(self, evt):
        cle, payeur, montant, dest = evt["idempotency_key"], evt["payeur"], evt["montant"], evt["destination"]
        dep, arr = evt["depart"], evt["arrivee"]
        devis = self.devis.get(evt.get("quote_id"))
        if devis is None:
            return self._rembourser(cle, dep, montant, "DEVIS_INCONNU")
        if (devis.depart, devis.arrivee, devis.montant) != (dep, arr, montant):
            return self._rembourser(cle, dep, montant, "DEVIS_DIFFERENT")
        if self.horloge.secondes > devis.expire:
            return self._rembourser(cle, dep, montant, "DEVIS_EXPIRE")

        t_dep = PAYS[dep].taux_mineur
        brut = montant * UNITES_PAR_USDC * t_dep.denominator // t_dep.numerator
        mois = self._mois()
        raison = self.conformite.verifier(payeur, brut, dest, mois)
        if raison:
            self.quarantaine.append({"cle": cle, "payeur": payeur, "corridor": f"{dep}-{arr}", "raison": raison})
            self._evt("QUARANTINED_COMPLIANCE", cle, raison=raison)
            return {"statut": "QUARANTINED_COMPLIANCE", "raison": raison}

        f_on = frais(brut, self.frais_onramp_bps)
        recu = brut - f_on - self.gas
        f_off = frais(max(recu, 0), self.frais_offramp_bps)
        converti = recu - f_off
        local = converti * devis.taux.numerator // (devis.taux.denominator * UNITES_PAR_USDC) if converti > 0 else 0
        if recu <= 0 or local <= 0:
            return self._rembourser(cle, dep, montant, "MONTANT_TROP_PETIT")
        self.conformite.enregistrer(payeur, brut, mois)
        client, lp = payeur, f"lp_{arr}"

        # 1. entree par le rail local : mint du Mock-USDC chez le client
        try:
            await self._envoyer([self.chaine.ix_mint(client, brut)], [], f"ENTREE:{cle}")
        except EchecRPC:
            self.conformite.enregistrer(payeur, -brut, mois)
            return self._rembourser(cle, dep, montant, "RPC_ECHEC")
        self.livre.entree_fiat(PAYS[dep].devise, montant, t_dep, client)
        self._evt("FUNDS_CAPTURED", cle, devise=PAYS[dep].devise, montant=montant, unites=brut)

        # 2. routage vers le LP du pays d'arrivee, avec le Memo ACHILLE du corridor
        routage = [r for r in [(client, "frais_onramp", f_on), (client, "gas", self.gas), (client, lp, recu)]
                   if r[2] > 0]
        ref = f"ACHILLE:{dep}-{arr}:{cle}"
        try:
            meta = await self._envoyer([self.chaine.ix_transfert(s, d, n) for s, d, n in routage], [client], ref)
        except EchecRPC:
            return await self._annuler_global(cle, payeur, dep, mois, client, brut, [], "RPC_ECHEC")
        for s, d, n in routage:
            self.livre.virement(s, d, n)

        # 3. relecture du Memo, puis versement par le rail local d'arrivee
        if ref not in memos(meta.logs()):
            return await self._annuler_global(cle, payeur, dep, mois, client, brut, routage, "MEMO_ABSENT")
        if not dest.startswith(f"{arr.lower()}:"):
            return await self._annuler_global(cle, payeur, dep, mois, client, brut, routage, "DESTINATION_INVALIDE")
        if cle in self.chaos.rejets_pix:
            return await self._annuler_global(cle, payeur, dep, mois, client, brut, routage, "TIMEOUT_BANQUE")

        # 4. frais de sortie, puis liquidite du LP : jamais les fonds encore en vol
        if f_off:
            try:
                await self._envoyer([self.chaine.ix_transfert(lp, "frais_offramp", f_off)], [lp], f"SORTIE:{cle}")
            except EchecRPC:
                return await self._annuler_global(cle, payeur, dep, mois, client, brut, routage, "RPC_ECHEC")
            self.livre.virement(lp, "frais_offramp", f_off)
            routage = routage + [(lp, "frais_offramp", f_off)]
        if self.reserves[arr] < local:
            await self._reequilibrer_lp(arr, en_vol=converti)
        if self.reserves[arr] < local:
            return await self._annuler_global(cle, payeur, dep, mois, client, brut, routage, "LIQUIDITE_LP")
        taux_exec = self.oracles[arr].glisser(devis.taux)
        self.reserves[arr] -= local
        self.verse[arr] += local
        self.fx_pnl[arr] += Fraction(converti) * taux_exec / UNITES_PAR_USDC - local
        f = self.flux.setdefault(f"{dep}-{arr}", {"envoye": 0, "recu": 0, "transferts": 0})
        f["envoye"] += montant
        f["recu"] += local
        f["transferts"] += 1
        self._evt("PAYOUT_SENT", cle, pays=arr, montant=local)
        if self.reserves[arr] * 100 < self.reserves_initiales[arr] * SEUIL_REEQUILIBRAGE_PCT:
            await self._reequilibrer_lp(arr)
        return {"statut": "PAIEMENT_VERSE", "converti": converti, "recu_local": local,
                "devise": PAYS[arr].devise, "taux_devis": devis.taux, "taux_execution": taux_exec}

    async def _annuler_global(self, cle, payeur, dep, mois, client, brut, routage, raison):
        """Rollback : rend ce qui a ete route (ordre inverse), brule le Mock-USDC, rembourse en devise de depart."""
        routage = list(reversed(routage))
        ixs = [self.chaine.ix_transfert(d, s, n) for s, d, n in routage] + [self.chaine.ix_bruler(client, brut)]
        try:
            await self._envoyer(ixs, [d for _, d, _ in routage] + [client], f"REFUND:{cle}")
        except EchecRPC:
            self._evt("ROLLBACK_EN_ATTENTE", cle, raison=raison)
            return {"statut": "ROLLBACK_EN_ATTENTE", "raison": raison}
        for s, d, n in routage:
            self.livre.virement(d, s, n)
        rendu = self.livre.sortie_fiat(PAYS[dep].devise, client, brut, PAYS[dep].taux_mineur)
        self.conformite.enregistrer(payeur, -brut, mois)
        self.stats_chaos["rollbacks"] += 1
        return self._rembourser(cle, dep, rendu, raison)

    async def _reequilibrer_lp(self, arr, en_vol=0):
        """Le LP vend son USDC deja paye pour regarnir sa reserve locale. `en_vol` reste au LP."""
        lp = f"lp_{arr}"
        stock = self.livre.soldes[lp] - en_vol
        if stock <= 0:
            return
        taux = self.oracles[arr].glisser(self.oracles[arr].taux())
        try:
            self._n_ref += 1
            await self._envoyer([self.chaine.ix_bruler(lp, stock)], [lp], f"REBALANCE_LP:{arr}:{self._n_ref}")
        except EchecRPC:
            return
        local = self.livre.sortie_fiat(PAYS[arr].devise, lp, stock, taux)
        self.reserves[arr] += local
        self.reequilibre[arr] += local
        self._evt("REBALANCE_LP", pays=arr, unites=stock, montant=local)

    def verifier(self) -> list:
        erreurs = super().verifier()
        for c in self.reserves:
            if self.reserves_initiales[c] + self.reequilibre[c] != self.reserves[c] + self.verse[c]:
                erreurs.append(f"reserve LP {c} non reconciliee")
            if self.reserves[c] < 0:
                erreurs.append(f"reserve LP {c} negative : {self.reserves[c]}")
        return erreurs


# ── Charge : les 130 corridors en meme temps ─────────────────────────────────

async def rafale_globale(relayer, mois=1, montant_usdc=MONTANT_TYPE_USDC, speciaux=None) -> dict:
    speciaux = speciaux or {}
    latences, statuts, cu_debut = [], [], len(relayer.cu)

    async def chrono(coro):
        t0 = time.perf_counter_ns()
        res = await coro
        latences.append((time.perf_counter_ns() - t0) // 1_000_000)
        statuts.append(res["statut"])
        return res

    evts = []
    for i, (dep, arr) in enumerate(corridors()):
        montant = montant_equivalent(dep, montant_usdc)
        d = relayer.coter(dep, arr, montant)
        evts.append({"idempotency_key": f"m{mois}-c{i}", "payeur": f"client_{dep}_{arr}", "depart": dep,
                     "arrivee": arr, "montant": montant, "quote_id": d.quote_id,
                     "destination": speciaux.get(i, f"{arr.lower()}:compte-{i}")})
    taches = [chrono(relayer.transferer(e)) for e in evts]
    taches += [chrono(relayer.transferer(dict(evts[0]))) for _ in range(2 if mois == 1 else 0)]
    t0 = time.perf_counter_ns()
    resultats = await asyncio.gather(*taches)
    duree = (time.perf_counter_ns() - t0) // 1_000_000
    cu = relayer.cu[cu_debut:]
    uniques = resultats[:len(evts)]
    succes = sum(r["statut"] == "PAIEMENT_VERSE" for r in uniques)
    return {
        "operations": len(uniques), "succes": succes, "echecs": len(uniques) - succes,
        "statuts": {s: statuts.count(s) for s in sorted(set(statuts))},
        "transactions": len(cu), "cu_min": min(cu, default=0), "cu_max": max(cu, default=0),
        "cu_moyen": sum(cu) // max(len(cu), 1),
        "latence_p50_ms": _centile(latences, 50), "latence_p95_ms": _centile(latences, 95),
        "duree_ms": duree,
    }


def _pct(x: Fraction) -> str:
    return f"{float(x * 100):.2f}"


def simuler(mois=12, montant_usdc=MONTANT_TYPE_USDC, sortie=None, dormir=asyncio.sleep, graine=7) -> dict:
    dossier = _dossier_sur(sortie or Path.home() / "katechon-simulations" /
                           datetime.now().strftime("%Y%m%d-%H%M%S-achille"))
    liste = corridors()
    _, arr_risque = liste[2]
    risque = f"{arr_risque.lower()}:risque"
    speciaux = {1: "INVALIDE", 2: risque}
    relayer = RelayerGlobal(conformite=Conformite(plafond_mensuel_fcfa=PLAFOND_MENSUEL, scores_kyt={risque: 90}),
                            chaos=Chaos(timeouts_avant={5, 60}, timeouts_apres={17}, rejets_pix={"m1-c3"}),
                            dormir=dormir, graine=graine)

    async def deroule():
        charges, erreurs = [], []
        for m in range(1, mois + 1):
            if m > 1:
                relayer.horloge.avancer(SECONDES_PAR_MOIS)
            charges.append(await rafale_globale(relayer, m, montant_usdc, speciaux if m == 1 else None))
            erreurs += [f"mois {m} : {e}" for e in relayer.verifier()]
        return charges, erreurs

    charges, erreurs = asyncio.run(deroule())
    lv = relayer.livre
    par_corridor = {}
    for k, f in sorted(relayer.flux.items()):
        dep, arr = k.split("-")
        envoye_usdc = Fraction(f["envoye"]) / PAYS[dep].taux_mineur
        recu_usdc = Fraction(f["recu"]) / PAYS[arr].taux_mineur
        par_corridor[k] = {"transferts": f["transferts"], "envoye": f["envoye"], "devise_envoi": PAYS[dep].devise,
                           "recu": f["recu"], "devise_reception": PAYS[arr].devise,
                           "cout_total_pct": _pct(1 - recu_usdc / envoye_usdc)}
    couts = [float(v["cout_total_pct"]) for v in par_corridor.values()]
    latences = [c["latence_p95_ms"] for c in charges]
    rapport = {
        "parametres": {"mois": mois, "montant_usdc": montant_usdc, "corridors": len(liste),
                       "pays": {c: {"nom": p.nom, "devise": p.devise, "taux_fictif": p.taux, "receveur": p.receveur}
                                for c, p in PAYS.items()},
                       "frais": {"onramp_bps": relayer.frais_onramp_bps, "gas_micro_usdc": relayer.gas,
                                 "offramp_bps": relayer.frais_offramp_bps},
                       "graine": graine, "reseau": "local, LiteSVM"},
        "invariants": {"statut": "PASS" if not erreurs else "FAIL", "erreurs": erreurs},
        "cout_client_pct": {"moyen": f"{sum(couts) / max(len(couts), 1):.2f}", "min": f"{min(couts, default=0):.2f}",
                            "max": f"{max(couts, default=0):.2f}"},
        "corridors": par_corridor,
        "frais_micro_usdc": {"onramp": lv.soldes["frais_onramp"], "gas": lv.soldes["gas"],
                             "offramp": lv.soldes["frais_offramp"]},
        "fx_pnl_unites_mineures": {c: round(v) for c, v in relayer.fx_pnl.items()},
        "lp": {c: {"devise": PAYS[c].devise, "reserve_initiale": relayer.reserves_initiales[c],
                   "reserve": relayer.reserves[c], "verse": relayer.verse[c], "reequilibre": relayer.reequilibre[c],
                   "reequilibrages": sum(e["type"] == "REBALANCE_LP" and e.get("pays") == c
                                         for e in relayer.evenements)}
               for c in relayer.reserves},
        "chaos": dict(relayer.stats_chaos),
        "conformite": {"quarantaines": len(relayer.quarantaine), "liste": relayer.quarantaine},
        "charge": charges,
        "latence_p95_max_ms": max(latences, default=0),
        "chaine": {"supply": relayer.chaine.supply(), "transactions": len(relayer.signatures),
                   "frais_sol_lamports": relayer.frais_sol},
        "signatures": relayer.signatures,
    }
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / "achille_report.json").write_text(json.dumps(rapport, ensure_ascii=False, indent=1), encoding="utf-8")
    return rapport


# ── Echantillon public : les 14 pays en 15 transferts ────────────────────────

GROS_CORRIDORS = [("US", "MX"), ("AE", "IN"), ("SA", "PK"), ("SA", "EG"), ("EU", "MA")]
BOUCLE_SUD = ["IN", "MX", "PH", "EG", "PK", "BD", "GT", "NG", "MA", "CO"]


def corridors_echantillon() -> list:
    boucle = [(BOUCLE_SUD[i], BOUCLE_SUD[(i + 1) % len(BOUCLE_SUD)]) for i in range(len(BOUCLE_SUD))]
    return GROS_CORRIDORS + boucle


def executer_echantillon(chaine, payeur: Keypair, montant_usdc=MONTANT_TYPE_USDC, journal=print) -> dict:
    p = payeur.pubkey()
    mint_kp, client = Keypair(), Keypair()
    mint = mint_kp.pubkey()
    verifier_mint(mint)
    lps = {c: Keypair().pubkey() for c in BOUCLE_SUD}
    proprietaires = {"client": client.pubkey(), "frais": p, **{f"lp_{c}": k for c, k in lps.items()}}
    comptes = {k: ata(v, mint) for k, v in proprietaires.items()}
    init = []

    def envoyer(ixs, signataires, memo=None):
        if memo:
            ixs = ixs + [ix_memo(memo, p)]
        sig, logs = chaine.envoyer(payeur, ixs, signataires)
        lus = memos(logs)
        if memo and lus != [memo]:
            raise RuntimeError(f"memo attendu {memo}, lu {lus}")
        return sig, lus

    noms = list(proprietaires.values())
    sig, _ = envoyer(instructions_mint(p, mint, chaine.loyer_mint()) + instructions_comptes(p, noms[:6], mint),
                     [payeur, mint_kp])
    init.append(sig)
    sig, _ = envoyer(instructions_comptes(p, noms[6:], mint), [payeur])
    init.append(sig)
    journal(f"  init {lien_tx(init[0]) if chaine.nom == 'devnet' else init[0]}")

    transferts, attendu_lp = [], dict.fromkeys(lps, 0)
    for dep, arr in corridors_echantillon():
        montant = montant_equivalent(dep, montant_usdc)
        t_dep = PAYS[dep].taux_mineur
        brut = montant * UNITES_PAR_USDC * t_dep.denominator // t_dep.numerator
        f_on, gas = brut * 80 // BPS, 500
        net = brut - f_on - gas
        memo = f"ACHILLE:{dep}-{arr}"
        sig, lus = envoyer([
            mint_to_checked(MintToCheckedParams(program_id=TOKEN_PROGRAM_ID, mint=mint, dest=comptes["client"],
                                                mint_authority=p, amount=brut, decimals=DECIMALES)),
            instruction_versement(client.pubkey(), lps[arr], mint, net),
            instruction_versement(client.pubkey(), p, mint, f_on + gas),
        ], [payeur, client], memo)
        attendu_lp[arr] += net
        transferts.append({"depart": dep, "arrivee": arr, "montant": montant, "devise": PAYS[dep].devise,
                           "brut": brut, "net_lp": net, "frais": f_on + gas, "signature": sig, "memos": lus})
        journal(f"  {memo:<18} {lien_tx(sig) if chaine.nom == 'devnet' else sig}")

    soldes = {k: chaine.solde_token(c) for k, c in comptes.items()}
    soldes["supply"] = chaine.supply(mint)
    attendus = {"client": 0, "frais": sum(t["frais"] for t in transferts),
                "supply": sum(t["brut"] for t in transferts), **{f"lp_{c}": v for c, v in attendu_lp.items()}}
    erreurs = [f"{k} : chaine {soldes[k]} != attendu {v}" for k, v in attendus.items() if soldes[k] != v]
    return {"reseau": chaine.nom, "mint": str(mint), "comptes": {k: str(v) for k, v in comptes.items()},
            "init": init, "transferts": transferts, "soldes": soldes, "erreurs": erreurs}


def ecrire_preuves(r: dict, dossier) -> Path:
    d = _dossier_sur(dossier)
    lignes = [
        f"# ACHILLE OS, preuves on-chain ({r['reseau']})", "",
        f"Genere le {datetime.now():%Y-%m-%d %H:%M}. Mock-USDC jetable, 6 decimales, jamais l'USDC de Circle. "
        "Taux fictifs.", "",
        *([] if r["reseau"] == "devnet" else
          ["**Run local (LiteSVM) : ces liens n'existent pas sur l'Explorer, seul un run --devnet les publie.**", ""]),
        f"Mint Mock-USDC : [{r['mint']}]({lien_compte(r['mint'])})", "",
        "| Corridor | Envoye | Net au LP | Memo | Explorer |", "|---|---|---|---|---|",
        *[f"| {PAYS[t['depart']].nom} vers {PAYS[t['arrivee']].nom} | {t['montant']} {t['devise']} (unite mineure) "
          f"| {u(t['net_lp'])} USDC | ACHILLE:{t['depart']}-{t['arrivee']} | [tx]({lien_tx(t['signature'])}) |"
          for t in r["transferts"]], "",
        "## Soldes relus sur la chaine", "",
        *[f"* {k} : {u(v)} USDC" for k, v in r["soldes"].items()], "",
        f"Invariant : {'PASS' if not r['erreurs'] else 'FAIL ' + '; '.join(r['erreurs'])}", "",
    ]
    d.mkdir(parents=True, exist_ok=True)
    f = d / "achille_proofs.md"
    f.write_text("\n".join(lignes), encoding="utf-8")
    return f


def _resume(r: dict, dossier) -> None:
    p = r["parametres"]
    print(f"ACHILLE OS : paiement global, {p['corridors']} corridors, {p['mois']} mois, {p['reseau']} (taux fictifs)")
    print(f"  Invariants (chaine = grand livre, 14 devises) : {r['invariants']['statut']}")
    for e in r["invariants"]["erreurs"][:10]:
        print(f"    {e}")
    c = r["cout_client_pct"]
    print(f"  Cout total pour le client : {c['moyen']} % en moyenne (de {c['min']} a {c['max']} %)")
    m1 = r["charge"][0]
    print(f"  Mois 1 : {m1['succes']}/{m1['operations']} ({m1['statuts']}), {m1['transactions']} tx, "
          f"p95 {m1['latence_p95_ms']} ms, {m1['duree_ms']} ms au total")
    ch = r["chaos"]
    print(f"  Chaos : {ch['timeouts']} timeouts, {ch['retries']} retries, {ch['retrouvees_apres_timeout']} retrouvees, "
          f"{ch['rejeux_ignores']} rejeux ignores, {ch['rollbacks']} rollbacks")
    print(f"  Chaine : {r['chaine']['transactions']} transactions")
    print(f"  Rapport : {dossier / 'achille_report.json'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ACHILLE OS : paiement global, 130 corridors.")
    ap.add_argument("--mois", type=int, default=12)
    ap.add_argument("--echantillon", action="store_true", help="les 15 transferts de l'echantillon, en local")
    ap.add_argument("--devnet", action="store_true", help="l'echantillon sur le devnet public")
    ap.add_argument("--keypair", help="chemin absolu de payer.json, hors du depot")
    ap.add_argument("--sortie", default=None, help="dossier du rapport, hors du depot")
    a = ap.parse_args(argv)
    if a.devnet:
        if not a.keypair:
            raise SystemExit("refus : --keypair obligatoire en devnet (chemin absolu hors du depot)")
        payeur = charger_payeur(a.keypair)
    dossier = _dossier_sur(a.sortie or Path.home() / "katechon-simulations" /
                           datetime.now().strftime("%Y%m%d-%H%M%S-achille"))
    if a.devnet or a.echantillon:
        if a.devnet:
            chaine = ChaineDevnet(ClientRPC())
            chaine.verifier_payeur(payeur)
        else:
            chaine, payeur = ChaineLiteSVM(), Keypair()
            chaine.crediter(payeur.pubkey(), 2_000_000_000)
        print(f"ACHILLE OS, echantillon ({chaine.nom}), payeur {payeur.pubkey()}")
        r = executer_echantillon(chaine, payeur)
        f = ecrire_preuves(r, dossier)
        print(f"  Invariant {'PASS' if not r['erreurs'] else 'FAIL ' + '; '.join(r['erreurs'])}")
        print(f"  Preuves {f}")
        return 0 if not r["erreurs"] else 1
    r = simuler(mois=a.mois, sortie=dossier)
    _resume(r, dossier)
    return 0 if r["invariants"]["statut"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
