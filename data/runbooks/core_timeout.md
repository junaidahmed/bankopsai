# Core banking API timeout

## Symptoms
Calls to the core banking API time out; circuit breaker opens. Typically seen in PaymentsApi.

## Recommended actions
Check core host health and latency; reconcile in-doubt transactions before retrying.
