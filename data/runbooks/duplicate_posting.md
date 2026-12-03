# Duplicate transaction posting

## Symptoms
Same transaction reference posted twice; ledger imbalance; client retries. Typically seen in LedgerService.

## Recommended actions
Reverse through the approved process; enforce an idempotency key and unique constraint.
