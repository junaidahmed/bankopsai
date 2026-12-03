# Third-party SMS gateway outage

## Symptoms
SMS provider returns 503 or times out; OTP queue grows. Typically seen in NotificationService.

## Recommended actions
Confirm with the provider; fail over to the backup SMS route.
