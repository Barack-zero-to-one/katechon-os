# Phase 2 on Solana: benchmarks

These are the results of the phase 2 USDC simulation, measured on 19 December 2026. Every number below comes from a run of the scripts in this folder, and anyone can run them again with the commands at the end.

It is never real money. The scripts create their own 6 decimal Mock-USDC, refuse Circle's USDC mints and refuse mainnet. Every rate, fee, cap and risk score is fictional.

## Assumptions

| Parameter | Value |
|---|---|
| Members | 90 |
| Contribution | 50 000 FCFA per member per month |
| Months | 12 |
| Cross-border transfers (Mobile Money to PIX) | 50 per month, 15 000 FCFA each |
| FCFA per USDC | 600 (fictional) |
| BRL per USDC | 5.714 (fictional) |
| Vault yield | 5.5 % a year (fictional), compounded monthly |
| On-ramp fee | 0.8 % |
| Off-ramp fee | 0.5 % |
| Network fee booked per transfer | 500 micro-USDC |
| Days the pot stays in the vault each month (ROSCA mode) | 15 |
| Brazil LP reserve at start | 5 000 BRL, rebalanced below 20 % |
| Quote validity | 30 seconds, execution slippage at most 0.15 % |

Every amount is an integer: micro-USDC (10^6 per USDC), whole FCFA and BRL centavos. Fees are in basis points and rates are exact fractions. Each rounding goes in favour of the vault, never of a member, so the books close with zero tolerance.

## Invariant

After every step, the chain must equal the ledger to the micro-USDC: each account, the total supply of the mint, and the fiat reconciliation of each currency. The 12 month runs below end with **PASS** and no error, in both modes.

## 12 months, 90 members: ROSCA against locked savings

A real ROSCA pays the pot of the month to the member whose turn it is, so the vault holds the money only a few days. Locked savings keep all the capital for 12 months. Both modes are run side by side, so that no inflated yield ends up in a pitch.

| | ROSCA | Locked savings |
|---|---|---|
| Invariant | PASS | PASS |
| Capital in the vault at the end | 206.480041 USDC | 92 659.318484 USDC |
| Yield over the year | 206.480041 USDC | 2 659.318844 USDC |
| Yield per member | 2.294222 USDC | 29.547987 USDC |
| Paid out to the members of each turn | 89 999.999640 USDC | 0 |
| Final supply on chain | 90 819.687941 | 93 272.526744 |
| Transactions on chain | 2 933 | 2 909 |
| Network fees paid | 0.0262 SOL | 0.0261 SOL |

The principal is 89 999.999640 USDC and not 90 000: each 50 000 FCFA contribution converts to 83.333333 USDC, rounded down. In ROSCA mode, all of it is paid out to the members of each turn.

Share price (ERC-4626 style vault shares), in USDC, at the end of each month:

| M1 | M2 | M3 | M4 | M5 | M6 | M7 | M8 | M9 | M10 | M11 | M12 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1.004471 | 1.008963 | 1.013475 | 1.018007 | 1.022559 | 1.027131 | 1.031725 | 1.036338 | 1.040972 | 1.045627 | 1.050303 | 1.055000 |

## Fees, FX and the Brazil LP (same in both modes)

| | Value |
|---|---|
| On-ramp fees collected | 119.400000 USDC |
| Network fees booked | 0.298500 USDC |
| Off-ramp fees collected | 74.026209 USDC |
| Treasury FX profit and loss over the year | 30 centavos |
| BRL paid out through PIX | 84 171.03 BRL |
| LP rebalances | 20, for 81 788.54 BRL |
| LP reserve at the end | 2 617.51 BRL |

One transfer alone: 15 000 FCFA give 25 USDC, minus 0.2 USDC on-ramp and 0.0005 network, so 24.7995 USDC reach the LP. After 0.5 % off-ramp, the member in Brazil receives **140.99 BRL**.

## Load: 140 operations a month inside a 2 second window

Each month, 90 contributions and 50 transfers are sent concurrently.

| Month | Succeeded | Transactions | Compute units (min to max) | Latency p50 | Latency p95 | Total time |
|---|---|---|---|---|---|---|
| 1 | 137 / 140 | 238 | 618 to 954 | 7 ms | 21 ms | 1 455 ms |
| 2 to 12 | 140 / 140 every month | 241 to 242 | 618 to 828 | 4 to 5 ms | 12 to 13 ms | 931 to 997 ms |

These are the ROSCA run figures. The locked savings run is within a few milliseconds. Over the year, 1 677 of the 1 680 operations succeed. The 3 failures are planted in month 1 on purpose:

* one transfer is quarantined by the compliance check (risk score 90, threshold 70), and the vault does not move;
* one PIX key is invalid, so the transfer is rolled back and the Mobile Money payment is refunded;
* one bank times out, so the transfer is rolled back and refunded too.

Times are measured on a local laptop with the in-memory chain, so they show the cost of the relayer logic, not of the network.

## Chaos

| | Count |
|---|---|
| RPC timeouts injected | 3 |
| Retries (exponential backoff, priority fee raised on each retry) | 3 |
| Transactions found landed after a timeout, so not sent again | 1 |
| Duplicate webhooks ignored (idempotency key) | 2 |
| Rollbacks with refund | 2 |
| Highest priority fee | 2 000 micro-lamports per compute unit |
| Definitive RPC failures | 0 |

## Devnet: one representative cycle on the public network

The same cycle ran on the public Solana devnet. The script checked the genesis hash before anything else and created a throwaway Mock-USDC mint. Each memo was read back from the transaction logs, and every balance was read back from the chain at the end.

| Step | Amount | Memo | Explorer |
|---|---|---|---|
| InitVaultAndMint | mint and 5 token accounts | | [transaction](https://explorer.solana.com/tx/H1mk1Up9iN3N4stfXoBSumTfyUNjNJbWZi8eU6Sb7bVbaXaLJLGm5UPpCqSGDRb1PESbm4P5y1gaMhVUVXsGTaj?cluster=devnet) |
| DepositBatch | 250.000000 USDC (3 members x 50 000 FCFA) | DEPOSIT_BATCH:M01:3_MEMBERS | [transaction](https://explorer.solana.com/tx/3bkVCy9D4A158e5v3UNQjRV1Wh2WcHEiUcpfamJzg1suRXaB3Y7CJjVucFaHBH31NmxNyBymz5CWU52M6a1jDT1?cluster=devnet) |
| AccrueYield | 1.117924 USDC (one month at 5.5 %) | ACCRUE_YIELD:M01:APY_5.50 | [transaction](https://explorer.solana.com/tx/65tTamvH8s1ecj8V7q45xxZDuRDJyzb8uQmYcPgr6zKHGzggjM9fhasr9bk4H7Zdunt3eKoBXzGKg6ZZA8fEk8it?cluster=devnet) |
| MOMO_TO_PIX | 24.799500 USDC net to the Brazil LP (25 gross, 0.2005 fees) | MOMO_TO_PIX:pix-br-99887766 | [transaction](https://explorer.solana.com/tx/cRJY4NW5QsEysgc1vqXGhEspPnHL5Qf6bcqnwzmne7LEo8u8ywtrCJJY8CvXFEyTwUbxaez3LC5fqX39ufnUbZr?cluster=devnet) |

Accounts: [Mock-USDC mint](https://explorer.solana.com/address/Hi5RmpQeNiKHPN1AsaB8g77iXyAvTH8e22JinSND1gR8?cluster=devnet), [vault token account](https://explorer.solana.com/address/2LUMZddkh7DGgr8k6RwasSS1RYNBcvh56nCTQDRubPRm?cluster=devnet).

Balances read back on chain: vault 251.117924, Brazil LP 24.799500, fees 0.200500, client 0, total supply 276.117924. The supply equals the sum of the accounts, so the invariant is **PASS** on the public network too.

What it cost:

| Transaction | Network fee | Total cost | Compute units |
|---|---|---|---|
| InitVaultAndMint | 0.000010 SOL | 0.004323 SOL | 70 811 |
| DepositBatch | 0.000005 SOL | 0.000005 SOL | 24 846 |
| AccrueYield | 0.000005 SOL | 0.000005 SOL | 24 120 |
| MOMO_TO_PIX | 0.000010 SOL | 0.000010 SOL | 25 056 |

Almost all the cost is the rent deposit for the new mint and token accounts, paid once. A deposit, a yield accrual or a cross-border transfer costs 0.000005 to 0.00001 SOL in network fees. The network is not the cost that matters: the fiat on-ramp and off-ramp fees are.

## Bugs the simulation caught

* **Double mint under load.** A transaction lands, but the RPC answer is lost. By the time the retry runs, the in-memory chain no longer remembers the signature, so the retry minted a second time. Unit tests did not see it; the 12 month load run did. Fix: every transaction carries a unique memo reference, the relayer indexes the memos it reads in the logs (as `logsSubscribe` does on a real cluster), and it never sends a reference already seen.
* **The LP sold money in flight.** With an empty reserve, the rebalance also sold the USDC of the transfer being processed, and could not refund it if the PIX then failed. Fix: a rebalance sells only stock already paid out, otherwise the transfer is refunded.
* **Memo format on a real cluster.** The in-memory chain logs the memo text on the line after its header; the real Memo program logs it on the same line, quoted. Found on the first devnet run. The memo reader now reads both formats.

## Run it again

From the root of the repository:

```
pip install -r solana/requirements.txt
python solana/coffre_parts.py
python solana/boucle_fermee.py --mode rosca
python solana/boucle_fermee.py --mode epargne
python solana/preuves_devnet.py
python solana/preuves_devnet.py --devnet --keypair C:/path/outside/the/repo/payer.json
```

`boucle_fermee.py` writes an `audit_report.json`, with every transaction signature, and `preuves_devnet.py` writes a `devnet_proofs.md`. Both go to a folder in your home directory, and both scripts refuse to write inside the repository. The devnet run needs a payer with at least 0.1 SOL from https://faucet.solana.com, kept outside the repository. A relative path is refused.

Latencies depend on the machine. The amounts, the invariant and the counts are the same on every run, because the simulation uses fixed seeds.
