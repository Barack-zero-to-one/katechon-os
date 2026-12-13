"""
Phase 2, couche USDC sur Solana : simulation d'un coffre de tresorerie.

Le scenario suit une tontine : les cotisations en FCFA entrent dans le coffre
de tresorerie sous forme d'USDC, puis le bouffage est verse au beneficiaire du
tour par un transfert SPL Token verifie (transfer_checked, 6 decimales).

Deux modes :
  --local  (defaut) chaine Solana en memoire (LiteSVM, fourni par solders),
           aucun reseau, resultat reproductible.
  --devnet vraies transactions sur le devnet Solana. Le payeur doit etre
           credite a la main sur https://faucet.solana.com (l'airdrop RPC du
           devnet public est ferme).

Ce n'est jamais de l'argent reel : le script cree son propre mint de test a
6 decimales, refuse le mainnet (verifie par le genesis hash) et refuse les
mints USDC de Circle. Le taux FCFA par USDC est fictif.

Lancer depuis la racine du depot, comme un fichier :
    python solana/coffre_usdc.py
    python solana/coffre_usdc.py --devnet --keypair C:/chemin/hors/depot/payeur.json
"""
import argparse
import asyncio
import json
import sys
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

from solders.instruction import Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.system_program import CreateAccountParams, create_account
from solders.transaction import VersionedTransaction
from spl.token.constants import MINT_LEN, TOKEN_PROGRAM_ID
from spl.token.instructions import (
    create_idempotent_associated_token_account,
    get_associated_token_address,
    initialize_mint2,
    mint_to_checked,
    transfer_checked,
)
from spl.token.models import InitializeMint2Params, MintToCheckedParams, TransferCheckedParams

DECIMALES = 6                      # comme l'USDC de Circle
TAUX_FICTIF_FCFA_PAR_USDC = 600    # taux de demonstration, pas un cours reel

DEVNET_URL = "https://api.devnet.solana.com"
GENESIS_DEVNET = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
GENESIS_MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"

# Mints USDC de Circle (mainnet, devnet) : jamais utilises par la simulation.
MINTS_USDC_CIRCLE = {
    Pubkey.from_string("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"),
    Pubkey.from_string("4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"),
}

DEPOT = Path(__file__).resolve().parent.parent
KEYPAIR_PAR_DEFAUT = Path.home() / ".config" / "katechon" / "payeur-devnet.json"
LAMPORTS_MINIMUM_DEVNET = 50_000_000   # 0,05 SOL : couvre les loyers et les frais


# ── Montants ─────────────────────────────────────────────────────────────────

def fcfa_vers_unites(fcfa, taux) -> int:
    """Convertit un montant FCFA en unites USDC (6 decimales), arrondi vers le bas.

    Arrondir vers le bas garantit que le coffre ne cree jamais de valeur.
    """
    montant = Decimal(str(fcfa))
    taux_d = Decimal(str(taux))
    if montant <= 0:
        raise ValueError("montant FCFA invalide : doit etre strictement positif")
    if taux_d <= 0:
        raise ValueError("taux FCFA par USDC invalide : doit etre strictement positif")
    unites = int((montant * (10 ** DECIMALES) / taux_d).to_integral_value(rounding=ROUND_DOWN))
    if unites < 1:
        raise ValueError("montant trop petit : moins d'une unite USDC")
    return unites


def unites_en_usdc(unites: int) -> str:
    return f"{Decimal(unites) / (10 ** DECIMALES):,.{DECIMALES}f}".replace(",", " ")


# ── Garde-fous ───────────────────────────────────────────────────────────────

def verifier_reseau(genesis: str) -> None:
    if genesis == GENESIS_MAINNET:
        raise SystemExit("refus : ce reseau est le mainnet Solana, ce script ne touche jamais d'argent reel")
    if genesis != GENESIS_DEVNET:
        raise SystemExit("refus : ce reseau n'est pas le devnet Solana (genesis inconnu)")


def verifier_mint(mint: Pubkey) -> None:
    if mint in MINTS_USDC_CIRCLE:
        raise SystemExit("refus : ce mint est l'USDC reel de Circle, la simulation utilise son propre mint")


def chemin_keypair_sur(chemin) -> Path:
    """Refuse toute keypair placee dans le depot : elle finirait commitee."""
    p = Path(chemin).expanduser().resolve()
    if p == DEPOT or DEPOT in p.parents:
        raise SystemExit(f"refus : la keypair doit rester hors du depot ({p})")
    return p


def charger_ou_creer_keypair(chemin) -> Keypair:
    """Lit une keypair au format solana-keygen (64 entiers), ou la cree hors du depot."""
    p = chemin_keypair_sur(chemin)
    if p.exists():
        return Keypair.from_bytes(json.loads(p.read_text()))
    kp = Keypair()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(list(bytes(kp))))
    return kp


# ── Instructions (construites hors ligne) ────────────────────────────────────

def instructions_mint(payeur: Pubkey, mint: Pubkey, loyer: int) -> list:
    """Cree le mint « USDC simule » a 6 decimales, autorite = tresorerie."""
    verifier_mint(mint)
    return [
        create_account(CreateAccountParams(from_pubkey=payeur, to_pubkey=mint, lamports=loyer,
                                           space=MINT_LEN, owner=TOKEN_PROGRAM_ID)),
        initialize_mint2(InitializeMint2Params(program_id=TOKEN_PROGRAM_ID, mint=mint, decimals=DECIMALES,
                                               mint_authority=payeur, freeze_authority=None)),
    ]


def instructions_comptes(payeur: Pubkey, proprietaires: list, mint: Pubkey) -> list:
    return [create_idempotent_associated_token_account(payeur, p, mint) for p in proprietaires]


def instruction_depot(tresorerie: Pubkey, mint: Pubkey, unites: int) -> Instruction:
    """Entree des cotisations dans le coffre (rampe MoMo vers USDC simulee)."""
    if unites <= 0:
        raise ValueError("depot invalide : le montant doit etre strictement positif")
    return mint_to_checked(MintToCheckedParams(
        program_id=TOKEN_PROGRAM_ID, mint=mint,
        dest=get_associated_token_address(tresorerie, mint),
        mint_authority=tresorerie, amount=unites, decimals=DECIMALES))


def instruction_versement(tresorerie: Pubkey, membre: Pubkey, mint: Pubkey, unites: int) -> Instruction:
    """Versement du bouffage : du coffre vers le compte USDC du membre."""
    if unites <= 0:
        raise ValueError("versement invalide : le montant doit etre strictement positif")
    return transfer_checked(TransferCheckedParams(
        program_id=TOKEN_PROGRAM_ID,
        source=get_associated_token_address(tresorerie, mint),
        mint=mint,
        dest=get_associated_token_address(membre, mint),
        owner=tresorerie, amount=unites, decimals=DECIMALES))


def _transaction(payeur: Keypair, ixs: list, signataires: list, blockhash) -> VersionedTransaction:
    msg = MessageV0.try_compile(payer=payeur.pubkey(), instructions=ixs,
                                address_lookup_table_accounts=[], recent_blockhash=blockhash)
    return VersionedTransaction(msg, signataires)


# ── Lecture des comptes SPL Token ────────────────────────────────────────────

def _montant_compte(data: bytes) -> int:
    return int.from_bytes(bytes(data)[64:72], "little")    # TokenAccount.amount


def _supply_mint(data: bytes) -> int:
    return int.from_bytes(bytes(data)[36:44], "little")    # Mint.supply


# ── Mode local : LiteSVM ─────────────────────────────────────────────────────

def simulation_locale(places: int, cotisation_fcfa, taux=TAUX_FICTIF_FCFA_PAR_USDC,
                      versement_en_trop: int = 0) -> dict:
    """Depot des cotisations dans le coffre puis versement du bouffage, en memoire."""
    from solders.litesvm import LiteSVM
    from solders.transaction_metadata import FailedTransactionMetadata

    if places <= 0:
        raise ValueError("nombre de places invalide : doit etre strictement positif")
    cagnotte = fcfa_vers_unites(Decimal(str(cotisation_fcfa)) * places, taux)

    svm = LiteSVM()
    tresorerie, mint_kp = Keypair(), Keypair()
    beneficiaire, autre = Keypair().pubkey(), Keypair().pubkey()
    mint = mint_kp.pubkey()
    svm.airdrop(tresorerie.pubkey(), 1_000_000_000)

    def envoyer(ixs, signataires):
        res = svm.send_transaction(_transaction(tresorerie, ixs, signataires, svm.latest_blockhash()))
        svm.expire_blockhash()
        return not isinstance(res, FailedTransactionMetadata)

    loyer = svm.minimum_balance_for_rent_exemption(MINT_LEN)
    if not envoyer(instructions_mint(tresorerie.pubkey(), mint, loyer), [tresorerie, mint_kp]):
        raise RuntimeError("creation du mint refusee par la chaine locale")
    if not envoyer(instructions_comptes(tresorerie.pubkey(), [tresorerie.pubkey(), beneficiaire, autre], mint)
                   + [instruction_depot(tresorerie.pubkey(), mint, cagnotte)], [tresorerie]):
        raise RuntimeError("depot dans le coffre refuse par la chaine locale")

    def solde(proprietaire):
        return _montant_compte(svm.get_account(get_associated_token_address(proprietaire, mint)).data)

    coffre_apres_depot = solde(tresorerie.pubkey())
    accepte = envoyer([instruction_versement(tresorerie.pubkey(), beneficiaire, mint,
                                             cagnotte + versement_en_trop)], [tresorerie])
    return {
        "depose": cagnotte,
        "coffre_apres_depot": coffre_apres_depot,
        "versement_refuse": not accepte,
        "coffre_final": solde(tresorerie.pubkey()),
        "beneficiaire": solde(beneficiaire),
        "autre_membre": solde(autre),
        "supply": _supply_mint(svm.get_account(mint).data),
    }


# ── Mode devnet ──────────────────────────────────────────────────────────────

async def simulation_devnet(chemin_keypair, places: int, cotisation_fcfa, taux) -> dict:
    from solana.rpc.async_api import AsyncClient
    from solana.rpc.commitment import Confirmed

    if places <= 0:
        raise ValueError("nombre de places invalide : doit etre strictement positif")
    cagnotte = fcfa_vers_unites(Decimal(str(cotisation_fcfa)) * places, taux)
    tresorerie = charger_ou_creer_keypair(chemin_keypair)

    async with AsyncClient(DEVNET_URL, commitment=Confirmed) as client:
        verifier_reseau(str((await client.get_genesis_hash()).value))
        lamports = (await client.get_balance(tresorerie.pubkey())).value
        if lamports < LAMPORTS_MINIMUM_DEVNET:
            raise SystemExit(
                f"payeur non credite : {tresorerie.pubkey()} a {lamports} lamports. "
                "Demande du SOL de test sur https://faucet.solana.com puis relance.")

        async def envoyer(ixs, signataires):
            bh = (await client.get_latest_blockhash()).value
            sig = (await client.send_transaction(
                _transaction(tresorerie, ixs, signataires, bh.blockhash))).value
            await client.confirm_transaction(sig, Confirmed, last_valid_block_height=bh.last_valid_block_height)
            return str(sig)

        mint_kp = Keypair()
        mint = mint_kp.pubkey()
        beneficiaire, autre = Keypair().pubkey(), Keypair().pubkey()
        loyer = (await client.get_minimum_balance_for_rent_exemption(MINT_LEN)).value
        sigs = [await envoyer(instructions_mint(tresorerie.pubkey(), mint, loyer), [tresorerie, mint_kp])]
        sigs.append(await envoyer(
            instructions_comptes(tresorerie.pubkey(), [tresorerie.pubkey(), beneficiaire, autre], mint)
            + [instruction_depot(tresorerie.pubkey(), mint, cagnotte)], [tresorerie]))
        sigs.append(await envoyer([instruction_versement(tresorerie.pubkey(), beneficiaire, mint, cagnotte)],
                                  [tresorerie]))

        async def solde(proprietaire):
            r = await client.get_token_account_balance(get_associated_token_address(proprietaire, mint))
            return int(r.value.amount)

        return {
            "depose": cagnotte,
            "coffre_final": await solde(tresorerie.pubkey()),
            "beneficiaire": await solde(beneficiaire),
            "autre_membre": await solde(autre),
            "mint": str(mint),
            "transactions": sigs,
        }


# ── Ligne de commande ────────────────────────────────────────────────────────

def _afficher(r: dict, places: int, cotisation_fcfa, taux, reseau: str) -> None:
    print(f"KATECHON OS, phase 2 : coffre de tresorerie USDC sur Solana ({reseau})")
    print(f"Tontine de {places} places a {cotisation_fcfa} FCFA, taux fictif {taux} FCFA par USDC")
    print(f"  Depose dans le coffre : {unites_en_usdc(r['depose'])} USDC simules")
    print(f"  Bouffage verse        : {unites_en_usdc(r['beneficiaire'])} USDC")
    print(f"  Coffre apres bouffage : {unites_en_usdc(r['coffre_final'])} USDC")
    print(f"  Autre membre          : {unites_en_usdc(r['autre_membre'])} USDC")
    for sig in r.get("transactions", []):
        print(f"  https://explorer.solana.com/tx/{sig}?cluster=devnet")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Simulation du coffre de tresorerie USDC (phase 2) sur Solana.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true", help="chaine en memoire LiteSVM (defaut)")
    mode.add_argument("--devnet", action="store_true", help="vraies transactions sur le devnet Solana")
    ap.add_argument("--keypair", default=str(KEYPAIR_PAR_DEFAUT),
                    help="keypair du payeur pour --devnet, toujours hors du depot")
    ap.add_argument("--places", type=int, default=12)
    ap.add_argument("--cotisation", type=int, default=100_000, help="cotisation par place, en FCFA")
    ap.add_argument("--taux", type=Decimal, default=Decimal(TAUX_FICTIF_FCFA_PAR_USDC),
                    help="FCFA par USDC (fictif)")
    a = ap.parse_args(argv)

    if a.devnet:
        r = asyncio.run(simulation_devnet(a.keypair, a.places, a.cotisation, a.taux))
        _afficher(r, a.places, a.cotisation, a.taux, "devnet")
    else:
        r = simulation_locale(a.places, a.cotisation, a.taux)
        _afficher(r, a.places, a.cotisation, a.taux, "local, LiteSVM")
    return 0


if __name__ == "__main__":
    sys.exit(main())
