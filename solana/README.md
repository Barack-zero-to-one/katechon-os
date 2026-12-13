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
