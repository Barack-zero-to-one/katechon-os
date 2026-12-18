# KATECHON OS, TontineBot Pro v9.18

**Barack & AI Development Facilities Ltd (BADF Ltd) · Yaoundé, Cameroon 🇨🇲**

`Python 3.11` · `Flask + Waitress` · `PostgreSQL 18` · `OWASP Audited` · `NIST CSF 82%` · `Stress Test 100%, 0 errors`

---

## What is KATECHON OS

Financial coordination operating system for the Global South informal economy. WhatsApp-native, 2G-compatible, built to serve ROSCAs the $800B to $1T/year rotating savings networks (tontines, chit funds, esusu, arisan, consórcio) that coordinate the financial lives of 400 to 500 million unbanked people across 5 continents. A single Python process orchestrates instant zero-friction onboarding, multi-layer fraud detection, behavioral credit scoring (Trust Graph), automated payout scheduling, screenshot OCR payment verification, and full financial accounting,zero external saas dependency, zero licensing requirement, deployable on a laptop.

WhatsApp is strictly our Trojan horse for hyper-viral, friction-free distribution. It is the tactical layer to aggregate the unbanked masses and map the initial Trust Graph. However, we are built for programmatic resilience. Our 5-layer decoupled architecture allows us to seamlessly swap the front-end presentation layer from WhatsApp to carrier-grade USSD protocol in Africa,native PIX rails in Brazil, or localized instant payment interfaces in Asia, maintaining 100% operational continuity during any black swan event. 

**WhatsApp is the distribution vector. KATECHON OS is the infrastructure underneath.**

---

## Architecture at a Glance

| Layer | Technology | Detail |
|-------|-----------|--------|
| Runtime | Python 3.11 | 19,230 lines in the `katechon` package, split into 5 modules: core, security, finance, messaging, handlers |
| HTTP server | Flask + Waitress | 70 threads, port 5000 |
| Database | PostgreSQL 18 | ThreadedConnectionPool maxconn=80, 17 tables |
| Scheduler | APScheduler | 20 cron/interval jobs, timezone Africa/Douala |
| Messaging | Green API | WhatsApp Business session, webhook-compatible |
| OCR | Tesseract + OpenCV | Screenshot payment verification with dark mode support |
| Resilience | `@healed` decorator | 13 functions, auto-retry ×3 DB + network |
| Tunnel | ngrok fixed domain | Permanent public URL, no server required |
| Watchdog | Node.js | Auto-restarts Python bot on crash |
| Sessions | 3 in-memory dicts + JSON backup | SESSION_TIMEOUT=300s, saved every 60s |
| Circuit breaker | DB pool guard | 10 failures → open 60s → automatic reset |
| Outbox | Persistent JSON | WhatsApp messages survive bot crash |

---

## Performance Benchmarks: Stress Test v1.0

**Setup:** 8 groups × 100 to 150 members = **949 simulated members** · 70 concurrent workers · localhost · 6 scenarios

| Scenario | Requests | Success | P50 | P95 | Max |
|----------|----------|---------|-----|-----|-----|
| S1: Status burst (opening hour) | 949 | **100%** | 168 ms | 2,142 ms | 2,469 ms |
| S2: Simultaneous contribution screenshots | 949 | **100%** | 150 ms | 2,068 ms | 2,177 ms |
| S3: Rate limiter burst (1 number × 15 msgs) | 15 | **100%** | 2,050 ms | 2,081 ms | 2,081 ms |
| S4: Pool saturation (60 conns / maxconn=80) | 60 | **100%** | 2,040 ms | 2,061 ms | 2,067 ms |
| S5: media_id duplicate anti-recycling | 50 | **100%** | 2,051 ms | 2,067 ms | 2,072 ms |
| S6: Realistic mixed peak (80% img / 20% txt) | 949 | **100%** | 152 ms | 2,089 ms | 2,324 ms |
| **TOTAL** | **2,972** | **100% · 0 errors** | **160 ms** | **2,087 ms** | **2,469 ms** |

**Throughput:** 232 req/s sustained · **2,972 requests · zero failures · zero timeouts**

> *P95 latency measured on Windows loopback (initial TCP handshake overhead per thread).
> In production with persistent connections: P50 < 100 ms expected.*

---

## Security Audits

### OWASP Top 10: 11 Vulnerabilities Patched

| Priority | Vulnerability | Fix Applied |
|----------|--------------|-------------|
| **P0** | SQL Injection in fetchall/fetchone | Systematic bind parameters, zero f-string SQL |
| **P0** | Webhook without authentication | Shared-secret token required on every webhook, constant-time comparison, fail-closed (503 if unset, 403 on mismatch) |
| **P0** | Race condition double-confirm contribution | `SELECT FOR UPDATE` PostgreSQL, native pessimistic lock |
| **P0** | Screenshot recycling without hash | SHA-256 + `UNIQUE INDEX` DB + 24h max delay |
| **P0** | SSRF via arbitrary URL | Whitelisted domains only, all other URLs rejected |
| **P1** | Broken Auth: sessions lost on restart | `SESSION_TIMEOUT` 300s + JSON backup every 60s + restoration |
| **P1** | Path traversal on backup filename | `os.path.basename()` + allowed-character regex |
| **P1** | ReDoS in passage list parser | Unicode normalization before match, no catastrophic backtracking |
| **P1** | Command injection pg_dump | `subprocess` list args, `shell=False` everywhere |
| **P1** | MontantAberrantError bypass | ±50% validation mandatory, `FORCE` command required for 15 to 50% |
| **P1** | Absence of rate limiting | 10 msgs/60s per number → `audit_log` auto-entry + silent drop |

### NIST Cybersecurity Framework 2.0, Global Score: **82%**

| Function | Score | Key Controls |
|----------|-------|-------------|
| GV: Govern | 65% | Owner / Admin / Member hierarchy, permission gating, blocking debt |
| ID: Identify | 88% | 17-table asset inventory, name-only instant onboarding, `requirements.txt` SBOM |
| PR: Protect | 82% | Constant-time token auth, rate limiting, network blacklist, SHA-256, SSRF whitelist |
| DE: Detect | 93% | 68+ event types in `audit_log`, Trust Graph fugue model, burst fraud alert ≥5/h |
| RS: Respond | 80% | Auto-ban ×3 fraud, automatic 72h suspension, 3 fugue stages + ANIF/COBAC deterrence |
| RC: Recover | 84% | `pg_dump` daily 7-day rotation + integrity check, outbox JSON, session backup, `@healed`, watchdog |

---

## 26 Security Layers in Code

| # | Layer | Mechanism |
|---|-------|-----------|
| 1 | **Authenticated Webhook** | Shared-secret token required on every inbound webhook, constant-time comparison (`compare_digest`), fail-closed, validated before payload processing |
| 2 | **Parameterized SQL** | All queries use `%s` bind params, zero f-string SQL, zero injection surface |
| 3 | **SELECT FOR UPDATE** | Pessimistic PostgreSQL lock on cashout: concurrent double-confirm impossible |
| 4 | **SHA-256 Screenshot Anti-Replay** | Unique fingerprint per image; rejected if seen before or >24h old |
| 5 | **UNIQUE Partial Indexes** | DB-level physical dedup on members, screenshots; Python can't bypass this |
| 6 | **Rate Limiting** | 10 msgs/60s per number → audit log + silent drop |
| 7 | **MontantAberrantError** | >50% deviation → hard reject; 15 to 50% → FORCE command required |
| 8 | **SSRF Whitelist** | Only whatsapp.net / fbcdn.net / cdninstagram.com; all other URLs rejected |
| 9 | **Screenshot Deduplication** | Hash check before OCR, prevents recycled proof-of-payment |
| 10 | **Zero-Friction Onboarding** | Name-only registration, instant menu access, zero document friction |
| 11 | **Auto-Ban (×3 fraud)** | 3 confirmed fraud attempts → automatic network ban + `blackliste=1` in DB |
| 12 | **Trust Score (score_confiance)** | 0 to 100 reputation; decrements on suspicion; reaches 0 → banned |
| 13 | **Trust Graph (fugue model)** | 9-feature behavioral model predicts default 7 days before the event |
| 14 | **Burst Fraud Alert** | ≥5 fraud attempts/hour → escalation alert triggered |
| 15 | **Behavioral Deterrence (ANIF/COBAC)** | MSG_DISSUASION with SHA-256 case reference, pre-crime deterrence |
| 16 | **Session Timeout + Recovery** | 300s TTL; JSON backup every 60s; fully restored on restart |
| 17 | **Outbox Persistence** | WhatsApp messages survive Python crash via `wa_outbox.jsonl` |
| 18 | **@healed Auto-Retry** | 13 critical functions, exponential backoff ×3 on DB/network failure |
| 19 | **DB Circuit Breaker** | 10 failures → pool open 60s → automatic reset |
| 20 | **SAVEPOINT/ROLLBACK Isolation** | Migration failures cannot corrupt global transaction state |
| 21 | **Immutable Audit Trail** | `audit_log` table + `audit_immutable.log`, 68+ event types, tamper-evident |
| 22 | **Cross-Tontine Reputation Propagation** | Trust Graph flag in one ROSCA decrements `score_confiance` globally; bad actors can't reset reputation by switching groups |
| 23 | **Phone Format Validation** | Regex normalization to E.164, rejects malformed identifiers |
| 24 | **Input Sanitization** | Name fields: `^[A-Za-zÀ-ÿ\s\-'\.]+$`, injection-safe, 3-char minimum |
| 25 | **Path Traversal Guard** | `os.path.basename()` + allowlist regex on all file paths |
| 26 | **Command Injection Guard** | `subprocess` list args, `shell=False` everywhere (pg_dump, etc.) |

---

## Trust Graph: Behavioral Credit Model

Risk score 0 to 100 for post-cashout default prediction. Detection **7 days before the event**.
First behavioral credit bureau for Global South populations never seen by traditional rating agencies.
Raw internal weights (sum = 145) are normalized to 100 at the end of scoring: `final_score = raw_score × 100/145`.

| Feature | Raw weight | Normalized /100 | Signal Measured |
|---------|-----------|------------------|----------------|
| Historical regularity | 25 | 17 | Coefficient of variation of contribution intervals |
| Recent trend | 20 | 14 | Ratio contributions 0 to 30d vs 30 to 60d |
| Inverted trust score | 15 | 10 | `score_confiance` 0 to 100 → risk |
| Outstanding debt | 15 | 10 | IRA debt ratio / estimated monthly capacity |
| Engagement depth | 10 | 7 | Seniority + number of active tontines |
| Payment velocity | 10 | 7 | Average delay after `heure_ouverture` |
| Weak signals | 5 | 4 | Past suspensions + fraud attempts |
| Post-cashout behavior | 20 | 14 | Continued contributing after receiving cashout? |
| Trust score drop | 10 | 7 | Drop >25 pts over 30 rolling days |
| Cycle position | 15 | 10 | Late position in rotation = higher flight risk (structural, non-manipulable) |

**Risk levels:** 🟢 0 to 30 Green · 🟡 31 to 55 Yellow · 🟠 56 to 75 Orange · 🔴 76 to 100 Red → admin alerted with full evidence, no automatic block

---

## Global South ROSCA Ecosystem

The ROSCA (Rotating Savings and Credit Association) is the most widespread informal financial instrument in the developing world, coordinating the financial lives of 400 to 500 million unbanked people across 5 continents under dozens of local names, each embedded in the cultural fabric of its region.

In West and Central Africa, the *tontine* (Cameroon, Senegal, Ivory Coast, Congo, Gabon) and the *njangi* (Anglophone Cameroon) are the social contract of the working class. This is our home market and ground zero for KATECHON OS: highest density of trust networks, zero existing digital coordination infrastructure, and maximum willingness to organize via WhatsApp. KATECHON OS deploys here as **Tontine OS** and **Njangi OS**.

In Nigeria and the wider West African diaspora, the *ajo* (Yoruba), *esusu* (Igbo), and *adashi* (Hausa) operate at massive scale, inside Lagos neighbourhoods and inside diaspora communities across London, Houston, and Toronto. Nigeria's informal economy is the largest in Africa by volume. KATECHON OS deploys as **Ajo OS**.

In Ghana, the *susu* is a regulated financial practice; susu collectors hold a formal profession recognized by the Bank of Ghana. KATECHON OS digitizes the coordination layer without displacing the collector role, deploying as **Susu OS**.

In East Africa, the *chama* (Kenya, Tanzania, Uganda) manages an estimated KES 300 billion annually. M-Pesa provides the payment rail but no ROSCA-native coordination infrastructure exists above it. KATECHON OS fills that gap as **Chama OS**.

In South Asia, India's *chit fund* sector has been legally regulated since the Chit Funds Act of 1982 and engages 50 million active participants today, processing $5 billion annually through roughly 350,000 foremen. The coordination overhead alone is the addressable market. KATECHON OS enters as **Chit OS**.

In Southeast Asia, the *arisan* in Indonesia is not a niche instrument; approximately 87% of Indonesian households have participated in one. It is woven into every socioeconomic layer, from village cooperatives to corporate teams, yet no digital coordination infrastructure reaches the grassroots. KATECHON OS deploys as **Arisan OS**.

In the Philippines, the *paluwagan* runs inside OFW (Overseas Filipino Worker) remittance networks and barangay communities, a dual domestic and diaspora surface that spans Manila, Riyadh, and Dubai. KATECHON OS deploys as **Paluwagan OS**.

In Latin America, Brazil's *consórcio* sector is legally regulated, managed by approximately 300 licensed administrators, and processes $40 billion annually. Peru's *pandero* and Mexico's *tanda* extend the same model into the Andean economies and into the Mexican-American communities of the US Southwest. KATECHON OS deploys as **Consórcio OS**.

One protocol. Every informal economy. No competitor has built cross-ROSCA infrastructure at this scope.

**TAM:** $20 trillion (global informal economy) · 400 to 500M people · $800B to $1T/year via ROSCAs · Zero existing digital infrastructure on this market

---

## Revenue Streams

| # | Source | Model |
|---|--------|-------|
| 1 | **FMP 2%** | Automatically deducted from each confirmed contribution |
| 2 | **Reactivation fee** | 1,000 FCFA after 72h suspension |
| 3 | **Number change fee** | 500 FCFA (CHGNUM command) |
| 4 | **IRA (late penalty)** | Disabled |

---

## Phase 2: The USDC Layer

Phase 2 protects ROSCA savings against inflation. The float of each ROSCA, the money collected and waiting for its payout, is held in USDC on Solana instead of a local currency that loses value, and the yield earned on that idle float is shared between the members and the protocol. Members never touch crypto: they contribute and get paid with the mobile money they already use.

The first building block is already in the code: [`solana/`](solana/) simulates the treasury vault of a ROSCA on Solana, with contributions entering the vault as USDC and the payout sent to the member of the turn.

### ACHILLE OS: Cross-Border and B2B Settlement Layer

ACHILLE OS never stands outside KATECHON OS: it is the continuation of the Phase 2 integrations. A simple prompt on WhatsApp sends money from one country to another in USDC, and the user never has to know what crypto is.

**P2P across borders.** Sending money abroad is still a bank monopoly: a $200 transfer through a bank costs 14.55% in fees on average, Sub-Saharan Africa is the most expensive region in the world to receive money (8.78% against a 6.49% global average, [World Bank, Q1 2025](https://remittanceprices.worldbank.org)), and the money can take days to arrive. ACHILLE OS breaks that monopoly. From Cameroon, the user writes on WhatsApp "send 20 dollars to +225 XXXXXXXXXX". He validates the USSD push on his phone through MoMo or Orange Money, and the recipient in Côte d'Ivoire receives the money in under 5 seconds, with a PDF receipt generated on the fly. The same message reaches anyone in São Paulo, Jakarta, Nairobi, Mumbai or Manila, paid in the local currency on the rail people already use there: PIX, QRIS, M-Pesa, UPI, GCash. No bank account, no card, no waiting: an economy where anyone can send money to anyone, as simply as sending a message.

**B2B settlement.** The Global South buys from the whole world, and trade with China alone reached a record $348 billion for Africa and $565 billion for Latin America in 2025 (China customs). The importers behind that trade still depend on banks. In Central Africa, foreign currency requests stay blocked for weeks. In Bolivia, the dollar shortage left importers unable to pay their suppliers at the official rate. Everywhere, correspondent banks pull out of small corridors, and Africa alone carries a $74 billion trade finance gap that falls first on small businesses ([African Development Bank](https://www.afdb.org), 2024). ACHILLE OS replaces that path. An importer in Douala or São Paulo pays his supplier abroad, in any country he imports from, from his own currency. ACHILLE OS computes the exchange rate from his currency (FCFA for example), he validates the push, and the supplier is settled via USDC through a partner in the supplier's local currency (RMB, for example), with no bank card.

---

## Revenue Streams (Phase 2)

| # | Source | Model |
|---|--------|-------|
| 1 | **USDC conversion spread** | Basis-point margin on each fiat ↔ USDC conversion |
| 2 | **Shared yield** | Yield earned on idle ROSCA float in USDC, shared between the members and the protocol |
| 3 | **Credit underwriting** | Origination fee on USDC micro-loans priced by Trust Graph score |
| 4 | **Cross-border transfer fee (ACHILLE OS)** | Small fee on each P2P transfer sent by message, a fraction of what banks charge |
| 5 | **B2B settlement margin (ACHILLE OS)** | Margin on the exchange rate ACHILLE OS computes for each supplier payment settled via USDC |

---

## Git History

```
44ce7d8  feat: v9.18, OpenCV OCR pipeline + regex ultra-tolérante + CI GitHub Actions
6202390  refactor: message intro tontine en cours: version percutante
7e8dddd  refactor: message intro tontine en cours: version courte et percutante
c0a93fa  feat: message intro tontine en cours: dissuasion comportementale complète
11b349e  feat: relevé FMP envoyé post-bouffage +10min au lieu de 20h fixe
323842b  fix: _reclasser_en_dernier retourne positions avant/après: DM membre précis
```

---

## 5 Structural Moats

1. **Trust Graph**: the strongest moat. 24 to 36 months of irreplicable behavioral data. First behavioral credit bureau for Global South populations that traditional rating agencies have never seen. Builds only with time, impossible to buy or copy. From Phase 2, it becomes a compounding flywheel: more members bring more behavioral data and more float; the float earns shared yield in USDC, the data secures every ACHILLE OS payment, and both attract more members. The same self-reinforcing dynamic Stripe built on fraud data, applied to the 400M-person unbanked segment.

2. **2G-native**: absolute technical barrier. Zero tech competitor capable of serving this market. Silicon Valley cannot architect below 4G. By design here.

3. **Outside licensing**: positioned architecturally outside Payment Institution licensing. Potential competitors spend 2 to 3 years on COBAC/BCEAO approvals.

4. **Asymmetric economics**: CAC = 0 (existing WhatsApp groups). Infrastructure = laptop + ngrok. A well-funded competitor copying this spends 100× more for the same result.

5. **Absolute founder-market fit**: founder born into the problem, Yaoundé, Cameroon. A California VC cannot send a team to understand this market in 6 months. Not learned in an MBA.

---

*BADF Ltd · Yaoundé, Cameroon · 2026*
