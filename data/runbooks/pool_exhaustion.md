# Database connection pool exhaustion

## Symptoms
Timeout obtaining a connection from the pool; max pool size reached. Typically seen in AccountService.

## Recommended actions
Find connections that are not disposed; check long queries; review Max Pool Size.
