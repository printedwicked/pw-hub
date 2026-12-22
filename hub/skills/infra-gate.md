---
name: infra-gate
description: Approval gate for {GATE_CHANGE} claimed in the infra ledger. Opened by infra_claim and never planned or run as work. Approving it lets the claiming chat go ahead.
worker: hub
binding: true
---
Approval gate only. The runner closes it as approved once {OWNER} approves; nothing is executed.
