"""
Run devnet echantillon : un cycle representatif en 4 transactions, avec preuves Explorer.

Etapes, executees une par une (anti rate-limit du RPC public) :
  1. InitVaultAndMint : mint Mock-USDC jetable a 6 decimales, ATA du coffre,
     du beneficiaire, du LP Bresil, du client et des frais.
  2. DepositBatch     : 3 membres x 50 000 FCFA = 250 USDC, Memo DEPOSIT_BATCH:M01:3_MEMBERS.
  3. AccrueYield      : rendement d'un mois a 5,5 % par an (fictif), Memo ACCRUE_YIELD:M01:APY_5.50.
  4. MOMO_TO_PIX      : 15 000 FCFA, 24,7995 USDC nets vers le LP Bresil, Memo MOMO_TO_PIX:pix-br-99887766.

Par defaut la chaine est LiteSVM (en memoire). Avec --devnet, le genesis hash est
verifie avant tout envoi, le mainnet et l'USDC de Circle sont refuses, et la
keypair du payeur doit etre un chemin absolu hors du depot, credite d'au moins 0,1 SOL.

    python solana/preuves_devnet.py
    python solana/preuves_devnet.py --devnet --keypair C:/chemin/hors/depot/payer.json
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from spl.memo.constants import MEMO_PROGRAM_ID
from spl.token.constants import MINT_LEN, TOKEN_PROGRAM_ID
from spl.token.instructions import get_associated_token_address, mint_to_checked
from spl.token.models import MintToCheckedParams

sys.path.insert(0, str(Path(__file__).resolve().parent))

from boucle_fermee import memos  # noqa: E402
from coffre_parts import taux_periode  # noqa: E402
from coffre_usdc import (  # noqa: E402
    DECIMALES,
    DEPOT,
    DEVNET_URL,
    _montant_compte,
    _supply_mint,
    _transaction,
    chemin_keypair_sur,
    instructions_comptes,
    instructions_mint,
    instruction_versement,
    verifier_mint,
    verifier_reseau,
)
from grand_livre import scenario_transfert  # noqa: E402


MEMO_DEPOT = "DEPOSIT_BATCH:M01:3_MEMBERS"
MEMO_RENDEMENT = "ACCRUE_YIELD:M01:APY_5.50"
MEMO_PIX = "MOMO_TO_PIX:pix-br-99887766"
LAMPORTS_MINIMUM = 100_000_000          # 0,1 SOL
EXPLORER = "https://explorer.solana.com"
TENTATIVES_RPC = 6


def ata(proprietaire: Pubkey, mint: Pubkey) -> Pubkey:
    return get_associated_token_address(proprietaire, mint)


def lien_compte(pubkey) -> str:
    return f"{EXPLORER}/address/{pubkey}?cluster=devnet"


def lien_tx(signature) -> str:
    return f"{EXPLORER}/tx/{signature}?cluster=devnet"


def ix_memo(texte: str, signataire: Pubkey) -> Instruction:
    return Instruction(MEMO_PROGRAM_ID, texte.encode(), [AccountMeta(signataire, True, False)])


def u(unites: int) -> str:
    return f"{unites // 10**DECIMALES}.{unites % 10**DECIMALES:06d}"


# ── Montants ────────────────────────────────────────────────────────────────

def montants_echantillon(membres=3, cotisation_fcfa=50_000, taux_fcfa=600, apy="0.055", jours=30) -> dict:
    depot = membres * cotisation_fcfa * 10**DECIMALES // taux_fcfa
    t = taux_periode(apy, jours)
    rendement = depot * t.numerator // t.denominator
    b = scenario_transfert(fcfa=15_000, taux_fcfa=taux_fcfa)
    if b["erreurs"]:
        raise RuntimeError(f"grand livre du transfert faux : {b['erreurs']}")
    return {"depot": depot, "rendement": rendement, "brut_pix": b["brut"],
            "frais_pix": b["frais_onramp"] + b["gas"], "net_lp": b["recu_lp"]}


# ── Garde-fous ──────────────────────────────────────────────────────────────

def charger_payeur(chemin) -> Keypair:
    brut = Path(str(chemin)).expanduser()
    if not brut.is_absolute():
        raise SystemExit(f"refus : chemin de keypair relatif ({chemin}), donne un chemin absolu hors du depot")
    p = chemin_keypair_sur(brut)
    if not p.is_file():
        raise SystemExit(f"refus : keypair introuvable ({p})")
    return Keypair.from_bytes(json.loads(p.read_text()))


def verifier_solde(pubkey, lamports: int) -> None:
    if lamports < LAMPORTS_MINIMUM:
        raise SystemExit(f"payeur non credite : {pubkey} a {lamports} lamports, il faut au moins 0,1 SOL. "
                         "Credite-le sur https://faucet.solana.com puis relance.")


def _dossier_sur(chemin) -> Path:
    p = Path(chemin).expanduser().resolve()
    if p == DEPOT or DEPOT in p.parents:
        raise SystemExit(f"refus : le rapport doit rester hors du depot ({p})")
    return p


# ── Chaines ─────────────────────────────────────────────────────────────────

class ChaineLiteSVM:
    nom = "local, LiteSVM"

    def __init__(self):
        from solders.litesvm import LiteSVM
        self.svm = LiteSVM()

    def crediter(self, pubkey, lamports):
        self.svm.airdrop(pubkey, lamports)

    def loyer_mint(self) -> int:
        return self.svm.minimum_balance_for_rent_exemption(MINT_LEN)

    def envoyer(self, payeur, ixs, signataires):
        from solders.transaction_metadata import FailedTransactionMetadata
        res = self.svm.send_transaction(_transaction(payeur, ixs, signataires, self.svm.latest_blockhash()))
        self.svm.expire_blockhash()
        if isinstance(res, FailedTransactionMetadata):
            raise RuntimeError(f"transaction refusee : {res.err()}")
        return str(res.signature()), list(res.logs())

    def solde_token(self, compte: Pubkey) -> int:
        a = self.svm.get_account(compte)
        return _montant_compte(a.data) if a else 0

    def supply(self, mint: Pubkey) -> int:
        return _supply_mint(self.svm.get_account(mint).data)


def _limite_de_debit(e) -> bool:
    """Vrai si l'erreur, ou une de ses causes, est un HTTP 429 (rate limit du RPC public)."""
    while e is not None:
        if "429" in str(e):
            return True
        e = e.__cause__ or e.__context__
    return False


class ClientRPC:
    """Client RPC (AsyncClient de solana-py, pilote sur une boucle dediee), retry sur 429."""

    def __init__(self, url=DEVNET_URL):
        import asyncio

        from solana.rpc.async_api import AsyncClient
        from solana.rpc.commitment import Confirmed
        self.boucle = asyncio.new_event_loop()
        self.c, self.conf = AsyncClient(url, commitment=Confirmed), Confirmed

    def _appel(self, f, *a, **k):
        for essai in range(TENTATIVES_RPC):
            try:
                return self.boucle.run_until_complete(f(*a, **k))
            except Exception as e:      # solana-py cache le 429 dans la cause de son exception
                if not _limite_de_debit(e) or essai == TENTATIVES_RPC - 1:
                    raise
                time.sleep(2 ** essai)

    def genesis_hash(self) -> str:
        return str(self._appel(self.c.get_genesis_hash).value)

    def lamports(self, pubkey) -> int:
        return self._appel(self.c.get_balance, pubkey).value

    def loyer_mint(self) -> int:
        return self._appel(self.c.get_minimum_balance_for_rent_exemption, MINT_LEN).value

    def envoyer(self, tx_fabrique):
        bh = self._appel(self.c.get_latest_blockhash).value
        sig = self._appel(self.c.send_transaction, tx_fabrique(bh.blockhash)).value
        self._appel(self.c.confirm_transaction, sig, self.conf, last_valid_block_height=bh.last_valid_block_height)
        for _ in range(10):
            r = self._appel(self.c.get_transaction, sig, max_supported_transaction_version=0,
                            commitment=self.conf).value
            if r is not None:
                meta = r.transaction.meta
                if meta.err is not None:
                    raise RuntimeError(f"transaction refusee : {meta.err}")
                return str(sig), list(meta.log_messages or [])
            time.sleep(1)
        raise RuntimeError(f"transaction confirmee mais illisible : {sig}")

    def solde_token(self, compte) -> int:
        return int(self._appel(self.c.get_token_account_balance, compte).value.amount)

    def supply(self, mint) -> int:
        return int(self._appel(self.c.get_token_supply, mint).value.amount)


class ChaineDevnet:
    nom = "devnet"

    def __init__(self, client):
        verifier_reseau(client.genesis_hash())          # toujours avant tout autre appel
        self.client = client

    def verifier_payeur(self, payeur: Keypair):
        verifier_solde(payeur.pubkey(), self.client.lamports(payeur.pubkey()))

    def loyer_mint(self):
        return self.client.loyer_mint()

    def envoyer(self, payeur, ixs, signataires):
        return self.client.envoyer(lambda bh: _transaction(payeur, ixs, signataires, bh))

    def solde_token(self, compte):
        return self.client.solde_token(compte)

    def supply(self, mint):
        return self.client.supply(mint)


# ── Scenario ────────────────────────────────────────────────────────────────

def executer_echantillon(chaine, payeur: Keypair, retirer_memo=None, journal=print) -> dict:
    m = montants_echantillon()
    mint_kp, client = Keypair(), Keypair()
    mint = mint_kp.pubkey()
    verifier_mint(mint)
    p = payeur.pubkey()
    proprietaires = {"coffre": Keypair().pubkey(), "beneficiaire": Keypair().pubkey(),
                     "lp_bresil": Keypair().pubkey(), "client": client.pubkey(), "frais": p}
    comptes = {k: ata(v, mint) for k, v in proprietaires.items()}

    def depot_vers(compte, unites):
        return mint_to_checked(MintToCheckedParams(program_id=TOKEN_PROGRAM_ID, mint=mint, dest=compte,
                                                   mint_authority=p, amount=unites, decimals=DECIMALES))

    etapes = {}

    def etape(nom, ixs, signataires, memo=None):
        if memo and retirer_memo != nom:
            ixs = ixs + [ix_memo(memo, p)]
        sig, logs = chaine.envoyer(payeur, ixs, signataires)
        lus = memos(logs)
        if memo and lus != [memo]:
            raise RuntimeError(f"memo attendu {memo}, lu {lus}")
        etapes[nom] = {"signature": sig, "memos": lus}
        journal(f"  {nom:<17} {lien_tx(sig) if chaine.nom == 'devnet' else sig}")

    etape("InitVaultAndMint",
          instructions_mint(p, mint, chaine.loyer_mint()) + instructions_comptes(p, list(proprietaires.values()), mint),
          [payeur, mint_kp])
    etape("DepositBatch", [depot_vers(comptes["coffre"], m["depot"])], [payeur], MEMO_DEPOT)
    etape("AccrueYield", [depot_vers(comptes["coffre"], m["rendement"])], [payeur], MEMO_RENDEMENT)
    etape("MOMO_TO_PIX", [
        depot_vers(comptes["client"], m["brut_pix"]),
        instruction_versement(client.pubkey(), proprietaires["lp_bresil"], mint, m["net_lp"]),
        instruction_versement(client.pubkey(), proprietaires["frais"], mint, m["frais_pix"]),
    ], [payeur, client], MEMO_PIX)

    soldes = {k: chaine.solde_token(c) for k, c in comptes.items()}
    soldes["supply"] = chaine.supply(mint)
    attendus = {"coffre": m["depot"] + m["rendement"], "beneficiaire": 0, "lp_bresil": m["net_lp"],
                "client": 0, "frais": m["frais_pix"], "supply": m["depot"] + m["rendement"] + m["brut_pix"]}
    erreurs = [f"{k} : chaine {soldes[k]} != attendu {v}" for k, v in attendus.items() if soldes[k] != v]
    return {"reseau": chaine.nom, "mint": str(mint), "decimales": DECIMALES, "vault_ata": str(comptes["coffre"]),
            "proprietaires": {k: str(v) for k, v in proprietaires.items()},
            "comptes": {k: str(v) for k, v in comptes.items()}, "montants": m,
            "etapes": etapes, "soldes": soldes, "erreurs": erreurs}


# ── Livrable ────────────────────────────────────────────────────────────────

def ecrire_preuves(r: dict, dossier) -> Path:
    d = _dossier_sur(dossier)
    m, e, s = r["montants"], r["etapes"], r["soldes"]
    t = [
        f"# Preuves on-chain, cycle echantillon ({r['reseau']})", "",
        f"Genere le {datetime.now():%Y-%m-%d %H:%M}. Mock-USDC jetable, 6 decimales, jamais l'USDC de Circle.", "",
        *([] if r["reseau"] == "devnet" else
          ["**Run local (LiteSVM) : ces liens n'existent pas sur l'Explorer, seul un run --devnet les publie.**", ""]),
        "## Comptes", "",
        f"* Mint Mock-USDC : [{r['mint']}]({lien_compte(r['mint'])})",
        f"* Vault ATA : [{r['vault_ata']}]({lien_compte(r['vault_ata'])})",
        f"* ATA LP Bresil : [{r['comptes']['lp_bresil']}]({lien_compte(r['comptes']['lp_bresil'])})", "",
        "## Transactions", "",
        "| Etape | Montant | Memo | Explorer |", "|---|---|---|---|",
        f"| InitVaultAndMint | | | [tx]({lien_tx(e['InitVaultAndMint']['signature'])}) |",
        f"| DepositBatch | {u(m['depot'])} USDC | {MEMO_DEPOT} | [tx]({lien_tx(e['DepositBatch']['signature'])}) |",
        f"| AccrueYield | {u(m['rendement'])} USDC | {MEMO_RENDEMENT} | [tx]({lien_tx(e['AccrueYield']['signature'])}) |",
        f"| MOMO_TO_PIX | {u(m['net_lp'])} USDC nets ({u(m['brut_pix'])} bruts, {u(m['frais_pix'])} de frais) "
        f"| {MEMO_PIX} | [tx]({lien_tx(e['MOMO_TO_PIX']['signature'])}) |", "",
        "## Soldes relus sur la chaine", "",
        *[f"* {k} : {u(v)} USDC" for k, v in s.items()], "",
        f"Invariant : {'PASS' if not r['erreurs'] else 'FAIL ' + '; '.join(r['erreurs'])}", "",
        "Liens bruts :", "",
        *[f"{k} {lien_tx(v['signature'])}" for k, v in e.items()], "",
    ]
    d.mkdir(parents=True, exist_ok=True)
    f = d / "devnet_proofs.md"
    f.write_text("\n".join(t), encoding="utf-8")
    return f


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Cycle echantillon avec preuves Explorer.")
    ap.add_argument("--devnet", action="store_true", help="vraies transactions sur le devnet Solana")
    ap.add_argument("--devnet-sample", action="store_true", help="alias de --devnet (1 cycle representatif)")
    ap.add_argument("--keypair", help="chemin absolu de payer.json, hors du depot")
    ap.add_argument("--rpc", default=DEVNET_URL)
    ap.add_argument("--sortie", default=str(Path.home() / "katechon-simulations" /
                                            datetime.now().strftime("%Y-%m-%d-%H%M%S-devnet")))
    a = ap.parse_args(argv)
    sortie = _dossier_sur(a.sortie)
    if a.devnet or a.devnet_sample:
        if not a.keypair:
            raise SystemExit("refus : --keypair obligatoire en devnet (chemin absolu hors du depot)")
        payeur = charger_payeur(a.keypair)
        chaine = ChaineDevnet(ClientRPC(a.rpc))
        chaine.verifier_payeur(payeur)
    else:
        chaine, payeur = ChaineLiteSVM(), Keypair()
        chaine.crediter(payeur.pubkey(), 1_000_000_000)
    print(f"Cycle echantillon ({chaine.nom}), payeur {payeur.pubkey()}")
    r = executer_echantillon(chaine, payeur)
    f = ecrire_preuves(r, sortie)
    print(f"  Mint      {lien_compte(r['mint'])}")
    print(f"  Vault ATA {lien_compte(r['vault_ata'])}")
    print(f"  Invariant {'PASS' if not r['erreurs'] else 'FAIL ' + '; '.join(r['erreurs'])}")
    print(f"  Preuves   {f}")
    return 0 if not r["erreurs"] else 1


if __name__ == "__main__":
    sys.exit(main())
