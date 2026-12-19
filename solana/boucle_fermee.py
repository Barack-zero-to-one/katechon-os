"""
Phase 2, harnais de simulation en boucle fermee (local, LiteSVM).

Aucun rail reel n'est touche. Autour d'une chaine Solana en memoire :
  * un relayer recoit des webhooks deterministes (MOMO_CAPTURED), minte un
    Mock-USDC a 6 decimales dont il detient l'autorite de mint, route les fonds
    par transfer_checked avec un Memo SPL, relit ce Memo dans les logs de la
    transaction et declenche le PIX (PIX_DISBURSED) ;
  * un LP bresilien pre-finance verse les BRL depuis sa reserve et se
    reequilibre sous 20 % en vendant l'USDC accumule ;
  * un devis fige le taux 30 secondes, l'execution glisse de 15 points de base
    au plus, l'ecart va dans treasury_fx_pnl ;
  * un hook de conformite (plafond mensuel, score KYT) met en quarantaine avant
    tout transfert ;
  * le chaos injecte des timeouts RPC (avant et apres l'envoi) et des rejets
    PIX : retry avec backoff exponentiel et priority fee, rollback et
    remboursement ;
  * apres chaque pas, la chaine doit egaler le grand livre, compte par compte.

Tous les montants sont des entiers. Taux, frais, plafonds et scores sont fictifs.

    python solana/boucle_fermee.py [--mois 12] [--transferts 50] [--mode rosca|epargne]
"""
import argparse
import asyncio
import json
import random
import sys
import time
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from solders.compute_budget import set_compute_unit_price
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.transaction_metadata import FailedTransactionMetadata
from spl.memo.constants import MEMO_PROGRAM_ID
from spl.memo.instructions import create_memo
from spl.memo.models import MemoParams
from spl.token.constants import MINT_LEN, TOKEN_PROGRAM_ID
from spl.token.instructions import burn_checked, get_associated_token_address, mint_to_checked, transfer_checked
from spl.token.models import BurnCheckedParams, MintToCheckedParams, TransferCheckedParams

from coffre_parts import JOURS_PAR_MOIS, CoffreParts, taux_periode
from coffre_usdc import (DECIMALES, DEPOT, TAUX_FICTIF_FCFA_PAR_USDC, _montant_compte, _supply_mint,
                         _transaction, instructions_comptes, instructions_mint,
                         unites_en_usdc)
from grand_livre import BPS, UNITES_PAR_USDC, GrandLivre, frais, taux_exact

SECONDES_PAR_MOIS = JOURS_PAR_MOIS * 86_400
TTL_DEVIS = 30
TENTATIVES_MAX = 5
BACKOFF_INITIAL = 0.2
PRIX_CU_BASE = 1_000            # micro-lamports par CU, double a chaque retry
SEUIL_REEQUILIBRAGE_PCT = 20


# ── Briques injectables ──────────────────────────────────────────────────────

class Horloge:
    def __init__(self, secondes: int = 0):
        self.secondes = secondes

    def avancer(self, secondes: int) -> None:
        self.secondes += secondes


class Oracle:
    """Cours USDC/BRL en centavos par USDC. L'execution glisse de +/- amplitude_bps."""

    def __init__(self, base="571.4", amplitude_bps=15, graine=7):
        self.base = taux_exact(base)
        self.amplitude = amplitude_bps
        self.alea = random.Random(graine)

    def taux(self) -> Fraction:
        return self.base

    def glisser(self, taux: Fraction) -> Fraction:
        if not self.amplitude:
            return taux
        return taux * (BPS + self.alea.randint(-self.amplitude, self.amplitude)) / BPS


class Conformite:
    """Plafond mensuel par payeur (FCFA) et score KYT de la destination. Valeurs fictives."""

    def __init__(self, plafond_mensuel_fcfa=500_000, seuil_kyt=70, scores_kyt=None):
        self.plafond = plafond_mensuel_fcfa
        self.seuil = seuil_kyt
        self.scores = dict(scores_kyt or {})
        self.cumul = {}

    def verifier(self, payeur, fcfa, destination, mois):
        score = self.scores.get(destination, 0)
        if score >= self.seuil:
            return f"KYT_SCORE {score} >= {self.seuil}"
        total = self.cumul.get((payeur, mois), 0) + fcfa
        if total > self.plafond:
            return f"PLAFOND_MENSUEL {total} > {self.plafond}"
        return None

    def enregistrer(self, payeur, fcfa, mois):
        self.cumul[(payeur, mois)] = self.cumul.get((payeur, mois), 0) + fcfa


class Chaos:
    """Pannes deterministes, par numero de tentative d'envoi et par reference PIX."""

    def __init__(self, timeouts_avant=(), timeouts_apres=(), rejets_pix=()):
        self.timeouts_avant = set(timeouts_avant)
        self.timeouts_apres = set(timeouts_apres)
        self.rejets_pix = set(rejets_pix)


class EchecRPC(Exception):
    pass


class EchecTransaction(Exception):
    pass


# ── Chaine locale ────────────────────────────────────────────────────────────

class ChaineLocale:
    """Mock-USDC sur LiteSVM. Le relayer paie les frais et detient l'autorite de mint."""

    def __init__(self):
        self.svm = LiteSVM()
        self.relayer = Keypair()
        self.svm.airdrop(self.relayer.pubkey(), 1_000 * 10 ** 9)
        mint_kp = Keypair()
        self.mint = mint_kp.pubkey()
        loyer = self.svm.minimum_balance_for_rent_exemption(MINT_LEN)
        self._brut(instructions_mint(self.relayer.pubkey(), self.mint, loyer), [self.relayer, mint_kp])
        self.comptes = {}

    def _brut(self, ixs, signataires):
        res = self.svm.send_transaction(_transaction(self.relayer, ixs, signataires, self.svm.latest_blockhash()))
        self.svm.expire_blockhash()
        if isinstance(res, FailedTransactionMetadata):
            raise EchecTransaction(str(res.err()))
        return res

    def proprietaire(self, nom) -> Keypair:
        if nom not in self.comptes:
            kp = Keypair()
            self._brut(instructions_comptes(self.relayer.pubkey(), [kp.pubkey()], self.mint), [self.relayer])
            self.comptes[nom] = kp
        return self.comptes[nom]

    def ata(self, nom):
        return get_associated_token_address(self.proprietaire(nom).pubkey(), self.mint)

    def solde(self, nom) -> int:
        if nom not in self.comptes:
            return 0
        return _montant_compte(self.svm.get_account(self.ata(nom)).data)

    def supply(self) -> int:
        return _supply_mint(self.svm.get_account(self.mint).data)

    # instructions
    def ix_mint(self, nom, unites):
        return mint_to_checked(MintToCheckedParams(
            program_id=TOKEN_PROGRAM_ID, mint=self.mint, dest=self.ata(nom),
            mint_authority=self.relayer.pubkey(), amount=unites, decimals=DECIMALES))

    def ix_transfert(self, source, dest, unites):
        return transfer_checked(TransferCheckedParams(
            program_id=TOKEN_PROGRAM_ID, source=self.ata(source), mint=self.mint, dest=self.ata(dest),
            owner=self.proprietaire(source).pubkey(), amount=unites, decimals=DECIMALES))

    def ix_bruler(self, nom, unites):
        return burn_checked(BurnCheckedParams(
            program_id=TOKEN_PROGRAM_ID, mint=self.mint, account=self.ata(nom),
            owner=self.proprietaire(nom).pubkey(), amount=unites, decimals=DECIMALES))

    def ix_memo(self, texte: str):
        return create_memo(MemoParams(program_id=MEMO_PROGRAM_ID, signer=self.relayer.pubkey(),
                                      message=texte.encode()))

    def signataires(self, noms):
        vus, kps = set(), [self.relayer]
        for n in noms:
            if n not in vus:
                vus.add(n)
                kps.append(self.proprietaire(n))
        return kps


def memos(logs) -> list:
    """Lit les Memo SPL dans les logs, comme le ferait logsSubscribe en devnet.

    Deux formats : texte sur la ligne suivante (LiteSVM), ou sur la meme ligne,
    entre guillemets et echappe (programme Memo du devnet et du mainnet)."""
    sortie, attendu = [], False
    for ligne in logs or []:
        if ligne.startswith("Program log: Memo (len"):
            _, sep, reste = ligne.partition("): ")
            if sep:
                sortie.append(json.loads(reste) if reste.startswith('"') else reste)
            else:
                attendu = True
        elif attendu and ligne.startswith("Program log: "):
            sortie.append(ligne[len("Program log: "):])
            attendu = False
    return sortie


# ── Relayer ──────────────────────────────────────────────────────────────────

class Devis:
    def __init__(self, quote_id, fcfa, taux, expire):
        self.quote_id, self.fcfa, self.taux, self.expire = quote_id, fcfa, taux, expire


class Relayer:
    def __init__(self, chaine=None, oracle=None, conformite=None, chaos=None, horloge=None,
                 dormir=asyncio.sleep, taux_fcfa=TAUX_FICTIF_FCFA_PAR_USDC, frais_onramp_bps=80,
                 gas=500, frais_offramp_bps=50, lp_reserve_initiale=500_000):
        self.chaine = chaine or ChaineLocale()
        self.oracle = oracle or Oracle()
        self.conformite = conformite or Conformite()
        self.chaos = chaos or Chaos()
        self.horloge = horloge or Horloge()
        self.dormir = dormir
        self.taux_fcfa = taux_exact(taux_fcfa)
        self.frais_onramp_bps, self.gas, self.frais_offramp_bps = frais_onramp_bps, gas, frais_offramp_bps
        self.livre = GrandLivre()
        self.coffre = CoffreParts(self.livre)
        self.lp_reserve_initiale = self.lp_reserve = lp_reserve_initiale
        self.lp_reequilibre_total = self.lp_verse_total = 0
        self.treasury_fx_pnl = Fraction(0)
        self.devis, self.resultats, self.en_cours = {}, {}, set()
        self.evenements, self.quarantaine, self.signatures, self.cu = [], [], [], []
        self.frais_sol = 0
        self.tentatives = 0
        self._n_devis = self._n_ref = 0
        self.memos_ecoutes = {}
        self.stats_chaos = {"timeouts": 0, "retries": 0, "retrouvees_apres_timeout": 0, "rejeux_ignores": 0,
                            "rollbacks": 0, "prix_cu_max": 0, "echecs_rpc": 0}

    # -- outils
    def _evt(self, type_, cle=None, **champs):
        e = {"type": type_, "t": self.horloge.secondes}
        if cle is not None:
            e["cle"] = cle
        e.update(champs)
        self.evenements.append(e)

    def _mois(self):
        return self.horloge.secondes // SECONDES_PAR_MOIS

    def _unites(self, fcfa) -> int:
        return fcfa * UNITES_PAR_USDC * self.taux_fcfa.denominator // self.taux_fcfa.numerator

    async def _envoyer(self, ixs, noms, ref):
        """Envoi avec retry : backoff exponentiel et priority fee qui double.

        Chaque transaction porte le Memo unique `ref`. Le relayer ecoute les logs de la
        chaine (logsSubscribe) : avant tout renvoi, il regarde si `ref` est deja passe.
        La recherche par signature ne suffit pas, le cache de statuts du RPC expire."""
        if ref in self.memos_ecoutes:
            raise EchecTransaction(f"reference deja utilisee : {ref}")
        ixs = ixs + [self.chaine.ix_memo(ref)]
        for essai in range(TENTATIVES_MAX):
            prix = PRIX_CU_BASE * 2 ** essai if essai else 0
            if essai:
                self.stats_chaos["retries"] += 1
                self.stats_chaos["prix_cu_max"] = max(self.stats_chaos["prix_cu_max"], prix)
            if ref in self.memos_ecoutes:
                self.stats_chaos["retrouvees_apres_timeout"] += 1
                return self.memos_ecoutes[ref]
            n = self.tentatives
            self.tentatives += 1
            if n in self.chaos.timeouts_avant:
                self.stats_chaos["timeouts"] += 1
                await self.dormir(BACKOFF_INITIAL * 2 ** essai)
                continue
            tout = ([set_compute_unit_price(prix)] if prix else []) + ixs
            tx = _transaction(self.chaine.relayer, tout, self.chaine.signataires(noms),
                              self.chaine.svm.latest_blockhash())
            res = self.chaine.svm.send_transaction(tx)
            self.chaine.svm.expire_blockhash()
            if isinstance(res, FailedTransactionMetadata):
                raise EchecTransaction(str(res.err()))
            self._ecouter(res)                      # l'abonnement aux logs voit la transaction
            if n in self.chaos.timeouts_apres:      # ... mais la reponse du RPC se perd
                self.stats_chaos["timeouts"] += 1
                await self.dormir(BACKOFF_INITIAL * 2 ** essai)
                continue
            return res
        if ref in self.memos_ecoutes:
            self.stats_chaos["retrouvees_apres_timeout"] += 1
            return self.memos_ecoutes[ref]
        self.stats_chaos["echecs_rpc"] += 1
        raise EchecRPC("RPC_ECHEC")

    def _ecouter(self, meta):
        """Abonnement aux logs : chaque transaction passee est indexee par ses Memo."""
        self.signatures.append(str(meta.signature()))
        self.cu.append(meta.compute_units_consumed())
        self.frais_sol += meta.fee()
        for m in memos(meta.logs()):
            self.memos_ecoutes[m] = meta

    async def _idempotent(self, cle, traitement):
        while cle in self.en_cours:
            await asyncio.sleep(0)
        if cle in self.resultats:
            self.stats_chaos["rejeux_ignores"] += 1
            return dict(self.resultats[cle], rejeu=True)
        self.en_cours.add(cle)
        try:
            res = await traitement()
            res.setdefault("cle", cle)
            res["rejeu"] = False
            self.resultats[cle] = dict(res)
            return res
        finally:
            self.en_cours.discard(cle)

    def _remboursement(self, cle, fcfa, raison):
        self._evt("MOMO_REFUND_ISSUED", cle, raison=raison, fcfa=fcfa)
        return {"statut": "MOMO_REFUND_ISSUED", "raison": raison, "fcfa_rembourse": fcfa}

    # -- cotisation vers le coffre
    async def cotiser(self, evt) -> dict:
        return await self._idempotent(evt["idempotency_key"], lambda: self._cotiser(evt))

    async def _cotiser(self, evt):
        cle, membre, fcfa = evt["idempotency_key"], evt["membre"], evt["fcfa"]
        unites = self._unites(fcfa)
        if unites < 1 or self.coffre._parts_pour(unites) == 0:
            return self._remboursement(cle, fcfa, "MONTANT_TROP_PETIT")
        ixs = [self.chaine.ix_mint(membre, unites), self.chaine.ix_transfert(membre, "coffre", unites)]
        try:
            await self._envoyer(ixs, [membre], f"MOMO:{cle}")
        except EchecRPC:
            return self._remboursement(cle, fcfa, "RPC_ECHEC")
        self.livre.entree_fiat("FCFA", fcfa, self.taux_fcfa, membre)
        parts = self.coffre.deposer(membre, unites)
        self._evt("MOMO_CAPTURED", cle, fcfa=fcfa, unites=unites)
        self._evt("DEPOSE", cle, parts=parts)
        return {"statut": "DEPOSE", "unites": unites, "parts": parts}

    async def appliquer_rendement(self, taux) -> int:
        interet = int(self.coffre.total_actifs * Fraction(taux))
        if interet <= 0:
            return 0
        self._n_ref += 1
        await self._envoyer([self.chaine.ix_mint("coffre", interet)], [], f"YIELD:{self._n_ref}")
        return self.coffre.appliquer_rendement(taux)

    async def payer_tour(self, beneficiaire, depots: dict) -> int:
        total = sum(depots.values())
        if total <= 0:
            return 0
        await self._envoyer([self.chaine.ix_transfert("coffre", beneficiaire, total)], ["coffre"],
                            f"BOUFFAGE:{beneficiaire}")
        for membre, unites in depots.items():
            self.coffre.retirer(membre, unites, vers=beneficiaire)
        return total

    # -- transfert MoMo vers PIX
    def coter(self, fcfa) -> Devis:
        self._n_devis += 1
        d = Devis(f"q{self._n_devis}", fcfa, self.oracle.taux(), self.horloge.secondes + TTL_DEVIS)
        self.devis[d.quote_id] = d
        return d

    async def transferer(self, evt) -> dict:
        return await self._idempotent(evt["idempotency_key"], lambda: self._transferer(evt))

    async def _transferer(self, evt):
        cle, payeur, fcfa, pix = evt["idempotency_key"], evt["payeur"], evt["fcfa"], evt["cle_pix"]
        devis = self.devis.get(evt.get("quote_id"))
        if devis is None:
            return self._remboursement(cle, fcfa, "DEVIS_INCONNU")
        if devis.fcfa != fcfa:
            return self._remboursement(cle, fcfa, "DEVIS_MONTANT")
        if self.horloge.secondes > devis.expire:
            return self._remboursement(cle, fcfa, "DEVIS_EXPIRE")
        mois = self._mois()
        raison = self.conformite.verifier(payeur, fcfa, pix, mois)
        if raison:
            self.quarantaine.append({"cle": cle, "payeur": payeur, "fcfa": fcfa, "raison": raison})
            self._evt("QUARANTINED_COMPLIANCE", cle, raison=raison)
            return {"statut": "QUARANTINED_COMPLIANCE", "raison": raison}

        brut = self._unites(fcfa)
        f_on = frais(brut, self.frais_onramp_bps)
        recu = brut - f_on - self.gas
        f_off = frais(max(recu, 0), self.frais_offramp_bps)
        converti = recu - f_off
        centavos = converti * devis.taux.numerator // (devis.taux.denominator * UNITES_PAR_USDC) if converti > 0 else 0
        if recu <= 0 or centavos <= 0:
            return self._remboursement(cle, fcfa, "MONTANT_TROP_PETIT")
        self.conformite.enregistrer(payeur, fcfa, mois)
        client = payeur

        # 1. capture MoMo : mint du Mock-USDC chez le client
        try:
            await self._envoyer([self.chaine.ix_mint(client, brut)], [], f"MOMO:{cle}")
        except EchecRPC:
            self.conformite.enregistrer(payeur, -fcfa, mois)
            return self._remboursement(cle, fcfa, "RPC_ECHEC")
        self.livre.entree_fiat("FCFA", fcfa, self.taux_fcfa, client)
        self._evt("MOMO_CAPTURED", cle, fcfa=fcfa, unites=brut)

        # 2. routage : frais, gas, LP, avec le Memo PIX (la reference, jamais la cle PIX)
        routage = [(client, "frais_onramp", f_on), (client, "gas", self.gas), (client, "lp_bresil", recu)]
        routage = [r for r in routage if r[2] > 0]
        try:
            meta = await self._envoyer([self.chaine.ix_transfert(s, d, u) for s, d, u in routage], [client],
                                       f"PIX:{cle}")
        except EchecRPC:
            return await self._annuler(cle, payeur, fcfa, mois, client, brut, [], "RPC_ECHEC")
        for s, d, u in routage:
            self.livre.virement(s, d, u)

        # 3. le relayer relit le Memo dans les logs et declenche le PIX
        if f"PIX:{cle}" not in memos(meta.logs()):
            return await self._annuler(cle, payeur, fcfa, mois, client, brut, routage, "MEMO_ABSENT")
        self._evt("MEMO_LU", cle)
        if not pix.startswith("pix:"):
            self._evt("PIX_REJETE", cle, raison="PIX_KEY_INVALID")
            return await self._annuler(cle, payeur, fcfa, mois, client, brut, routage, "PIX_KEY_INVALID")
        if cle in self.chaos.rejets_pix:
            self._evt("PIX_REJETE", cle, raison="PIX_TIMEOUT_BANQUE")
            return await self._annuler(cle, payeur, fcfa, mois, client, brut, routage, "PIX_TIMEOUT_BANQUE")

        # 4. frais de sortie, puis liquidite du LP : on ne vend jamais les fonds encore en vol
        if f_off:
            try:
                await self._envoyer([self.chaine.ix_transfert("lp_bresil", "frais_offramp", f_off)], ["lp_bresil"],
                                    f"OFFRAMP:{cle}")
            except EchecRPC:
                return await self._annuler(cle, payeur, fcfa, mois, client, brut, routage, "RPC_ECHEC")
            self.livre.virement("lp_bresil", "frais_offramp", f_off)
            routage = routage + [("lp_bresil", "frais_offramp", f_off)]
        if self.lp_reserve < centavos:
            await self._reequilibrer(en_vol=converti)
        if self.lp_reserve < centavos:
            return await self._annuler(cle, payeur, fcfa, mois, client, brut, routage, "LIQUIDITE_LP")
        taux_exec = self.oracle.glisser(devis.taux)
        self.lp_reserve -= centavos
        self.lp_verse_total += centavos
        self.treasury_fx_pnl += Fraction(converti) * taux_exec / UNITES_PAR_USDC - centavos
        self._evt("PIX_DISBURSED", cle, centavos=centavos)
        if self.lp_reserve * 100 < self.lp_reserve_initiale * SEUIL_REEQUILIBRAGE_PCT:
            await self._reequilibrer()
        return {"statut": "PIX_DISBURSED", "centavos": centavos, "converti": converti,
                "taux_devis": devis.taux, "taux_execution": taux_exec}

    async def _annuler(self, cle, payeur, fcfa, mois, client, brut, routage, raison):
        """Rollback : rend au client ce qui a ete route, puis brule tout le Mock-USDC minte."""
        routage = list(reversed(routage))           # defaire dans l'ordre inverse
        ixs = [self.chaine.ix_transfert(d, s, u) for s, d, u in routage] + [self.chaine.ix_bruler(client, brut)]
        try:
            await self._envoyer(ixs, [d for _, d, _ in routage] + [client], f"REFUND:{cle}")
        except EchecRPC:
            self._evt("ROLLBACK_EN_ATTENTE", cle, raison=raison)
            return {"statut": "ROLLBACK_EN_ATTENTE", "raison": raison}
        for s, d, u in routage:
            self.livre.virement(d, s, u)
        self.livre.sortie_fiat("FCFA", client, brut, self.taux_fcfa)
        self.conformite.enregistrer(payeur, -fcfa, mois)
        self.stats_chaos["rollbacks"] += 1
        return self._remboursement(cle, fcfa, raison)

    async def _reequilibrer(self, en_vol=0):
        """REBALANCE_LP : le LP vend son USDC deja paye au cours du moment pour regarnir sa reserve.
        `en_vol` est l'USDC d'un transfert pas encore verse : il reste au LP pour pouvoir le rembourser."""
        stock = self.livre.soldes["lp_bresil"] - en_vol
        if stock <= 0:
            return
        taux = self.oracle.glisser(self.oracle.taux())
        try:
            self._n_ref += 1
            await self._envoyer([self.chaine.ix_bruler("lp_bresil", stock)], ["lp_bresil"],
                                f"REBALANCE_LP:{self._n_ref}")
        except EchecRPC:
            return
        centavos = self.livre.sortie_fiat("BRL", "lp_bresil", stock, taux)
        self.lp_reserve += centavos
        self.lp_reequilibre_total += centavos
        self._evt("REBALANCE_LP", unites=stock, centavos=centavos)

    # -- invariants
    def verifier(self) -> list:
        erreurs = self.livre.verifier() + self.coffre.verifier()
        for nom in sorted(set(self.chaine.comptes) | {n for n, s in self.livre.soldes.items() if s}):
            c, ll = self.chaine.solde(nom), self.livre.soldes.get(nom, 0)
            if c != ll:
                erreurs.append(f"miroir {nom} : chaine {c} != livre {ll}")
        if self.chaine.supply() != self.livre.supply:
            erreurs.append(f"miroir supply : chaine {self.chaine.supply()} != livre {self.livre.supply}")
        if self.lp_reserve_initiale + self.lp_reequilibre_total != self.lp_reserve + self.lp_verse_total:
            erreurs.append("reserve LP non reconciliee")
        if self.lp_reserve < 0:
            erreurs.append(f"reserve LP negative : {self.lp_reserve}")
        return erreurs


# ── Charge ───────────────────────────────────────────────────────────────────

def _centile(valeurs, p):
    if not valeurs:
        return 0
    v = sorted(valeurs)
    return v[min(len(v) - 1, (len(v) * p) // 100)]


async def rafale(relayer, cotisations=90, transferts=50, mois=1, cotisation_fcfa=50_000,
                 transfert_fcfa=15_000, speciaux=None) -> dict:
    """Un lot mensuel complet en concurrence : cotisations et transferts lances ensemble."""
    speciaux = speciaux or {}
    latences, statuts, cu_debut = [], [], len(relayer.cu)

    async def chrono(coro):
        t0 = time.perf_counter_ns()
        res = await coro
        latences.append((time.perf_counter_ns() - t0) // 1_000_000)
        statuts.append(res["statut"])
        return res

    taches = [chrono(relayer.cotiser({"idempotency_key": f"m{mois}-c{i + 1}", "membre": f"membre_{i + 1}",
                                      "fcfa": cotisation_fcfa})) for i in range(cotisations)]
    evts = []
    for i in range(transferts):
        devis = relayer.coter(transfert_fcfa)
        evts.append({"idempotency_key": f"m{mois}-t{i}", "payeur": f"client_{i + 1}", "fcfa": transfert_fcfa,
                     "cle_pix": speciaux.get(i, f"pix:+55119{i:08d}"), "quote_id": devis.quote_id})
    taches += [chrono(relayer.transferer(e)) for e in evts]
    taches += [chrono(relayer.transferer(dict(evts[0]))) for _ in range(2 if mois == 1 and evts else 0)]
    t0 = time.perf_counter_ns()
    resultats = await asyncio.gather(*taches)
    duree = (time.perf_counter_ns() - t0) // 1_000_000
    cu = relayer.cu[cu_debut:]
    uniques = resultats[:cotisations + transferts]
    succes = sum(r["statut"] in ("DEPOSE", "PIX_DISBURSED") for r in uniques)
    return {
        "operations": len(uniques), "succes": succes, "echecs": len(uniques) - succes,
        "taux_succes_pct": succes * 100 // max(len(uniques), 1),
        "statuts": {s: statuts.count(s) for s in sorted(set(statuts))},
        "transactions": len(cu), "cu_min": min(cu, default=0), "cu_max": max(cu, default=0),
        "cu_moyen": sum(cu) // max(len(cu), 1),
        "latence_p50_ms": _centile(latences, 50), "latence_p95_ms": _centile(latences, 95),
        "duree_ms": duree, "dans_la_fenetre_2s": duree <= 2_000,
    }


# ── Simulation complete et rapport d'audit ───────────────────────────────────

def _dossier_sur(chemin) -> Path:
    p = Path(chemin).expanduser().resolve()
    if p == DEPOT or DEPOT in p.parents:
        raise SystemExit(f"refus : le rapport doit rester hors du depot ({p})")
    return p


def simuler(mois=12, transferts=50, membres=90, cotisation_fcfa=50_000, mode="rosca", apy="0.055",
            jours_flottant=15, sortie=None, dormir=asyncio.sleep, graine=7) -> dict:
    if mode not in ("rosca", "epargne"):
        raise ValueError(f"mode inconnu : {mode}")
    dossier = _dossier_sur(sortie or Path.home() / "katechon-simulations" / datetime.now().strftime("%Y%m%d-%H%M%S"))
    speciaux = {1: "pix:risque", 2: "INVALIDE"}
    relayer = Relayer(oracle=Oracle(amplitude_bps=15, graine=graine), dormir=dormir,
                      conformite=Conformite(scores_kyt={"pix:risque": 90}),
                      chaos=Chaos(timeouts_avant={5, 40}, timeouts_apres={17}, rejets_pix={"m1-t3"}))
    r_flot, r_reste, r_mois = taux_periode(apy, jours_flottant), taux_periode(apy, JOURS_PAR_MOIS - jours_flottant), \
        taux_periode(apy, JOURS_PAR_MOIS)

    async def deroule():
        charges, prix, erreurs = [], [], []
        for m in range(1, mois + 1):
            if m > 1:
                relayer.horloge.avancer(SECONDES_PAR_MOIS)
            stats = await rafale(relayer, membres, transferts, m, cotisation_fcfa,
                                 speciaux=speciaux if m == 1 else None)
            charges.append(stats)
            depots = {}
            for e in relayer.evenements:
                if e["type"] == "MOMO_CAPTURED" and e.get("cle", "").startswith(f"m{m}-c"):
                    depots[f"membre_{e['cle'].split('-c')[1]}"] = e["unites"]
            if mode == "epargne":
                await relayer.appliquer_rendement(r_mois)
            else:
                await relayer.appliquer_rendement(r_flot)
                await relayer.payer_tour(f"beneficiaire_mois_{m}", depots)
                await relayer.appliquer_rendement(r_reste)
            prix.append(relayer.coffre.prix_part())
            erreurs += [f"mois {m} : {e}" for e in relayer.verifier()]
        return charges, prix, erreurs

    charges, prix, erreurs = asyncio.run(deroule())
    lv = relayer.livre
    rapport = {
        "parametres": {"mois": mois, "membres": membres, "cotisation_fcfa": cotisation_fcfa,
                       "transferts_par_mois": transferts, "mode": mode, "apy_fictif": apy,
                       "jours_flottant": jours_flottant, "graine": graine, "reseau": "local, LiteSVM"},
        "invariants": {"statut": "PASS" if not erreurs else "FAIL", "erreurs": erreurs},
        "prix_part_mensuel": prix,
        "coffre": {"capital_final": relayer.coffre.total_actifs, "rendement_total": lv.rendement_total,
                   "gain_par_membre": lv.rendement_total // membres,
                   "verse_aux_beneficiaires": sum(lv.soldes[n] for n in lv.soldes if n.startswith("beneficiaire"))},
        "frais_micro_usdc": {"onramp": lv.soldes["frais_onramp"], "gas": lv.soldes["gas"],
                             "offramp": lv.soldes["frais_offramp"]},
        "fx": {"treasury_fx_pnl_centavos": str(relayer.treasury_fx_pnl),
               "treasury_fx_pnl_centavos_arrondi": round(relayer.treasury_fx_pnl)},
        "lp": {"reserve_initiale_centavos": relayer.lp_reserve_initiale, "reserve_centavos": relayer.lp_reserve,
               "verse_centavos": relayer.lp_verse_total, "reequilibre_centavos": relayer.lp_reequilibre_total,
               "reequilibrages": sum(e["type"] == "REBALANCE_LP" for e in relayer.evenements)},
        "chaos": dict(relayer.stats_chaos),
        "conformite": {"quarantaines": len(relayer.quarantaine), "liste": relayer.quarantaine},
        "charge": charges,
        "chaine": {"supply": relayer.chaine.supply(), "transactions": len(relayer.signatures),
                   "frais_sol_lamports": relayer.frais_sol},
        "signatures": relayer.signatures,
    }
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / "audit_report.json").write_text(json.dumps(rapport, ensure_ascii=False, indent=1), encoding="utf-8")
    return rapport


def _resume(r: dict, dossier) -> None:
    c, p = r["coffre"], r["parametres"]
    print(f"KATECHON OS, phase 2 : boucle fermee sur {p['reseau']} ({p['mode']}, {p['mois']} mois, montants fictifs)")
    print(f"  Invariants (chaine = grand livre, a l'unite) : {r['invariants']['statut']}")
    for e in r["invariants"]["erreurs"][:10]:
        print(f"    {e}")
    print(f"  Coffre : capital final {unites_en_usdc(c['capital_final'])} USDC, rendement "
          f"{unites_en_usdc(c['rendement_total'])}, par membre {unites_en_usdc(c['gain_par_membre'])}")
    print(f"  Prix de la part : {r['prix_part_mensuel'][0]} -> {r['prix_part_mensuel'][-1]} (micro-USDC par part x 1e6)")
    f = r["frais_micro_usdc"]
    print(f"  Frais encaisses : entree {unites_en_usdc(f['onramp'])}, gas {unites_en_usdc(f['gas'])}, "
          f"sortie {unites_en_usdc(f['offramp'])} USDC")
    print(f"  PnL FX tresorerie : {r['fx']['treasury_fx_pnl_centavos_arrondi']} centavos")
    lp = r["lp"]
    print(f"  LP Bresil : {lp['verse_centavos'] // 100} BRL verses, {lp['reequilibrages']} reequilibrages, "
          f"reserve {lp['reserve_centavos'] // 100} BRL")
    ch = r["chaos"]
    print(f"  Chaos : {ch['timeouts']} timeouts, {ch['retries']} retries, {ch['retrouvees_apres_timeout']} "
          f"retrouvees apres timeout, {ch['rejeux_ignores']} rejeux ignores, {ch['rollbacks']} rollbacks")
    print(f"  Conformite : {r['conformite']['quarantaines']} quarantaine(s)")
    m1 = r["charge"][0]
    print(f"  Charge mois 1 : {m1['succes']}/{m1['operations']} ({m1['statuts']}), {m1['transactions']} tx, "
          f"CU {m1['cu_min']}-{m1['cu_max']}, p50 {m1['latence_p50_ms']} ms, p95 {m1['latence_p95_ms']} ms, "
          f"{m1['duree_ms']} ms au total")
    print(f"  Chaine : {r['chaine']['transactions']} transactions, supply {unites_en_usdc(r['chaine']['supply'])}")
    print(f"  Rapport : {dossier / 'audit_report.json'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Harnais de simulation en boucle fermee (local, LiteSVM).")
    ap.add_argument("--mois", type=int, default=12)
    ap.add_argument("--transferts", type=int, default=50, help="transferts MoMo vers PIX par mois")
    ap.add_argument("--membres", type=int, default=90)
    ap.add_argument("--mode", choices=("rosca", "epargne"), default="rosca")
    ap.add_argument("--sortie", default=None, help="dossier du rapport, hors du depot")
    a = ap.parse_args(argv)
    dossier = _dossier_sur(a.sortie or Path.home() / "katechon-simulations" / datetime.now().strftime("%Y%m%d-%H%M%S"))
    r = simuler(mois=a.mois, transferts=a.transferts, membres=a.membres, mode=a.mode, sortie=dossier)
    _resume(r, dossier)
    return 0 if r["invariants"]["statut"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
