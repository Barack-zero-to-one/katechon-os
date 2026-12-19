# Phase 2 on Solana: USDC treasury vault simulation

`coffre_usdc.py` simulates the treasury vault of one tontine on Solana. The contributions, collected in FCFA, enter the vault as USDC. The payout of the turn then leaves the vault for the member's USDC account through a checked SPL Token transfer, with 6 decimals like USDC.

This is a simulation, never real money:

* the script creates its own 6 decimal test mint and refuses Circle's USDC mints;
* the FCFA to USDC rate is fictional (600 FCFA per USDC by default);
* the devnet mode checks the genesis hash of the cluster first and refuses mainnet;
* a keypair is always kept outside the repository, and the script refuses a path inside it.

## Run it

```
pip install -r solana/requirements.txt
python solana/coffre_usdc.py
```

The default mode runs on LiteSVM, an in-memory Solana chain shipped with solders: no network, same result every time.

```
python solana/coffre_usdc.py --devnet --keypair C:/path/outside/the/repo/payer.json
```

The devnet mode sends real devnet transactions and prints their explorer links. The public devnet RPC faucet is closed, so fund the payer by hand on https://faucet.solana.com first; the script tells you the address to fund if the balance is too low.

Options: `--places` (default 12), `--cotisation` in FCFA per place (default 100000), `--taux` in FCFA per USDC.

Run it as a file, as above. The folder has no `__init__.py` on purpose, so it never hides the `solana` package from PyPI.

## Closed-loop simulation and benchmarks

Five more scripts build on `coffre_usdc.py`. The results are in [BENCHMARKS.md](BENCHMARKS.md).

* `grand_livre.py`: an integer ledger in micro-USDC, FCFA and BRL centavos, with an exact accounting check.
* `coffre_parts.py`: a vault with shares, priced like ERC-4626, that compares a real ROSCA with locked savings over 12 months (`python solana/coffre_parts.py`).
* `boucle_fermee.py`: the closed-loop harness. It runs a relayer, Mobile Money to PIX transfers through a Brazil LP, 30 second quotes, compliance checks, injected RPC and PIX failures, and a monthly load test. After every step, the chain must equal the ledger (`python solana/boucle_fermee.py --mode rosca`).
* `preuves_devnet.py`: one representative cycle in 4 transactions, with Explorer links. It runs locally by default, or on the public devnet with `--devnet --keypair C:/path/outside/the/repo/payer.json` and a payer holding at least 0.1 SOL.
* `achille.py`: ACHILLE OS, global payments between the 10 largest remittance recipients of the Global South, the diaspora and the Gulf, in 130 corridors and 14 currencies, with one liquidity provider per recipient (`python solana/achille.py`). `--devnet` sends one transfer through 15 corridors on the public devnet.

Reports are written to a folder in your home directory, never inside the repository.
