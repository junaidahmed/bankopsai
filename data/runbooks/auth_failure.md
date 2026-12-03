# Authentication service failure

## Symptoms
Token endpoint errors, signing key load failures, every login fails, 401 downstream. Typically seen in AuthService.

## Recommended actions
Check the signing key store and identity service health; restore the key.
