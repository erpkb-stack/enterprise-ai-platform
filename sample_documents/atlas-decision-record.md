# Project Atlas: technical decisions

# Overview
Project Atlas replaces the legacy checkout monolith at Halden Systems with four services: cart, pricing, payment and ledger. The program sponsor is Dana Whitfield. Atlas targets a full regional rollout after payment certification.

# Decision 1: event-driven ledger
The ledger service is built on an append-only event log rather than mutable balance rows. The team chose this because auditors need a complete history and replays must be deterministic. The trade-off is eventual consistency: balances may lag by up to 2 seconds. Alternatives considered were a shared relational schema and change data capture from the monolith.

# Decision 2: PostgreSQL over a document store
Atlas stores orders in PostgreSQL 16. The team rejected a document store because order totals need multi-row transactions. Partitioning by month keeps each partition under 40 million rows.

# Decision 3: tokenized card data
Card numbers are tokenized at the edge by the payment service, so no other service is in PCI scope. This reduced the number of services in PCI scope from eleven to one. Tokenization certification is the critical path for rollout.

# Decision 4: idempotency keys on every write
Every write endpoint requires an idempotency key that is retained for 72 hours. This followed an incident in which a retry storm created 1,140 duplicate orders.

# Decision 5: regional deployment
Atlas runs active-active in Dublin and Virginia. Traffic is pinned by account region, and failover is manual until the ledger replay time drops below 5 minutes.
