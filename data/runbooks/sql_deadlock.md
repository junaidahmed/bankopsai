# SQL deadlock on the transfer table

## Symptoms
SqlException 1205, deadlock victim, rolled back transfers on dbo.Transfers. Typically seen in TransferService.

## Recommended actions
Capture the deadlock graph; make updates take locks in one order; add a covering index.
