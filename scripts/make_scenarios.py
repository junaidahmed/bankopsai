"""Generate the 12 synthetic incidents (logs, Sentry events, runbooks, ground truth)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data"

# id: (cause title, severity, service, description, log lines "LEVEL|message", match keywords, symptoms, actions)
SCENARIOS = {
    "sql_deadlock": (
        "SQL deadlock on the transfer table", "High", "TransferService",
        "Customers report fund transfers failing intermittently since this morning.",
        ["INFO|Transfer TXN-A10001 started from account 01230045678901",
         "ERROR|SqlException 1205: Transaction was deadlocked on lock resources and chosen as victim TXN-A10001 table=dbo.Transfers",
         "WARN|Retrying transfer TXN-A10001 attempt 2",
         "ERROR|SqlException 1205: deadlock victim TXN-A10002 table=dbo.Transfers",
         "ERROR|Fund transfer TXN-A10002 rolled back"],
        ["deadlock"], "SqlException 1205, deadlock victim, rolled back transfers on dbo.Transfers.",
        "Capture the deadlock graph; make updates take locks in one order; add a covering index."),
    "pool_exhaustion": (
        "Database connection pool exhaustion", "High", "AccountService",
        "Balance enquiry screen is timing out for many users at peak hours.",
        ["WARN|Connection pool usage at 95 of 100",
         "ERROR|InvalidOperationException: Timeout expired. The timeout period elapsed prior to obtaining a connection from the pool",
         "ERROR|max pool size was reached; balance enquiry TXN-B20001 failed",
         "ERROR|Timeout obtaining a connection from the pool for TXN-B20002"],
        ["connection pool", "pool exhaust"],
        "Timeout obtaining a connection from the pool; max pool size reached.",
        "Find connections that are not disposed; check long queries; review Max Pool Size."),
    "iis_recycle": (
        "IIS application pool recycle", "Medium", "InternetBanking",
        "Users are being logged out of internet banking at random.",
        ["WARN|WAS event 5117: application pool 'IBankingPool' requested a recycle because it reached its private bytes limit",
         "WARN|w3wp.exe worker process shutting down; in-process sessions will be lost",
         "ERROR|Session state lost for active user after application pool recycle",
         "INFO|IBankingPool worker process started"],
        ["recycle", "application pool"],
        "WAS recycle events, w3wp shutdown, in-process session state lost.",
        "Review recycle limits; move session state out of process."),
    "tls_expired": (
        "Expired TLS certificate on the payment gateway", "Critical", "PaymentGateway",
        "All card payments to the external gateway started failing at midnight.",
        ["ERROR|AuthenticationException: The remote certificate is invalid: NotTimeValid host=gateway.example.test",
         "ERROR|SSL handshake failed for payment TXN-C30001: certificate has expired",
         "FATAL|Payment gateway unreachable, all card payments failing; TLS certificate expired",
         "ERROR|SSL handshake failed for payment TXN-C30002"],
        ["certificate"], "Remote certificate invalid, NotTimeValid, SSL/TLS handshake failure.",
        "Check the certificate expiry date; renew and deploy; add expiry alerts."),
    "core_timeout": (
        "Core banking API timeout", "High", "PaymentsApi",
        "Bill payments are slow and many end with an error.",
        ["WARN|Core banking API latency 28000 ms",
         "ERROR|HttpRequestException: core banking API /accounts/debit timed out after 30s TXN-D40001",
         "ERROR|TaskCanceledException calling core banking host for TXN-D40002",
         "ERROR|Circuit breaker opened for core banking API"],
        ["core banking"], "Calls to the core banking API time out; circuit breaker opens.",
        "Check core host health and latency; reconcile in-doubt transactions before retrying."),
    "duplicate_posting": (
        "Duplicate transaction posting", "Critical", "LedgerService",
        "A customer was debited twice for the same transfer.",
        ["WARN|Client retried posting request TXN-E50001 without idempotency key",
         "INFO|Posted debit TXN-E50001 amount 5000",
         "ERROR|Duplicate posting detected: TXN-E50001 posted twice to ledger",
         "FATAL|Ledger imbalance: duplicate transaction debit for TXN-E50001"],
        ["duplicate"], "Same transaction reference posted twice; ledger imbalance; client retries.",
        "Reverse through the approved process; enforce an idempotency key and unique constraint."),
    "eod_failure": (
        "Failed end-of-day batch", "Critical", "EodBatch",
        "End of day did not finish and branches cannot start the business day.",
        ["INFO|EOD batch started step=InterestAccrual",
         "ERROR|EOD step InterestAccrual failed: arithmetic overflow processing product SAV-09",
         "FATAL|End-of-day batch aborted at step InterestAccrual; business date not rolled",
         "ERROR|Downstream EOD jobs skipped"],
        ["end-of-day", "end of day", "eod", "batch"],
        "EOD batch step fails or aborts; business date not rolled; downstream jobs skipped.",
        "Fix the failing record or product setup; restart from the failed step."),
    "disk_full": (
        "Disk full on the log server", "Medium", "LogShipper",
        "Monitoring shows no new application logs from several services.",
        ["WARN|Disk usage on D: at 97 percent host=logsrv01",
         "ERROR|IOException: There is not enough space on the disk. path=D:\\logs\\app.log",
         "ERROR|Log shipper failed to write batch: disk full",
         "WARN|Dropping log events, buffer full"],
        ["disk"], "Not enough space on the disk; log writes fail; events dropped.",
        "Free space; fix log rotation and retention; alert at 80 percent."),
    "bad_connection_string": (
        "Misconfigured connection string after deployment", "Critical", "LoanService",
        "Loan module is completely down right after last night's release.",
        ["INFO|Deployment 4.12.0 completed, configuration reloaded",
         "FATAL|SqlException: A network-related or instance-specific error occurred. Server not found: SQLPRD-OLD",
         "ERROR|Cannot open database requested by the login; connection string Server=SQLPRD-OLD;Password=Sup3rSecret",
         "ERROR|Loan service startup health check failed"],
        ["connection string"],
        "After a deployment or release, server not found or cannot open database errors.",
        "Compare configuration with the previous release; correct the connection string."),
    "sms_outage": (
        "Third-party SMS gateway outage", "Medium", "NotificationService",
        "Customers are not receiving OTP text messages.",
        ["ERROR|SMS gateway returned HTTP 503 Service Unavailable for OTP message",
         "ERROR|SMS provider send failed after 3 retries to 03001234567",
         "WARN|OTP delivery queue depth 1200",
         "ERROR|SMS gateway timeout, provider status degraded"],
        ["sms"], "SMS provider returns 503 or times out; OTP queue grows.",
        "Confirm with the provider; fail over to the backup SMS route."),
    "memory_leak": (
        "Memory leak in a service", "High", "StatementService",
        "Statement generation gets slower each day until the service crashes.",
        ["WARN|Process memory 3.1 GB and rising, gen2 heap growing",
         "WARN|GC pause 4200 ms",
         "ERROR|OutOfMemoryException while generating statement PDF",
         "ERROR|Service restarted by watchdog after memory growth"],
        ["memory"], "Memory grows steadily, long GC pauses, OutOfMemoryException.",
        "Take memory dumps and compare heaps; dispose streams and caches correctly."),
    "auth_failure": (
        "Authentication service failure", "Critical", "AuthService",
        "Nobody can log in to the mobile app or internet banking.",
        ["ERROR|Token endpoint /connect/token returned 500",
         "ERROR|Authentication service signing key could not be loaded",
         "FATAL|All login requests failing: authentication service unavailable",
         "ERROR|Downstream APIs rejecting requests with 401"],
        ["authentication", "signing key", "auth service"],
        "Token endpoint errors, signing key load failures, every login fails, 401 downstream.",
        "Check the signing key store and identity service health; restore the key."),
}


def main():
    (ROOT / "runbooks").mkdir(parents=True, exist_ok=True)
    for n, (sid, row) in enumerate(SCENARIOS.items(), 1):
        cause, severity, service, description, lines, keywords, symptoms, actions = row
        folder = ROOT / "scenarios" / sid
        folder.mkdir(parents=True, exist_ok=True)
        logs, events = [], []
        for i, line in enumerate(["INFO|Health check passed", *lines,
                                  "INFO|Scheduled heartbeat"]):
            level, message = line.split("|", 1)
            stamp = f"2026-11-{n:02d} 10:{i:02d}:00"
            logs.append(f"{stamp} {level} [{service}] {message}")
            if level in ("ERROR", "FATAL"):
                events.append({"id": f"evt{n:02d}{i:02d}", "timestamp": stamp.replace(" ", "T"),
                               "service": service, "message": message[:160],
                               "tags": {"level": level.lower()}})
        (folder / "app.log").write_text("\n".join(logs) + "\n")
        (folder / "description.txt").write_text(description + "\n")
        (folder / "sentry.json").write_text(json.dumps(events[:3], indent=2) + "\n")
        (folder / "truth.json").write_text(json.dumps({
            "cause": cause, "keywords": keywords, "severity": severity,
            "runbook": f"{sid}.md"}, indent=2) + "\n")
        (ROOT / "runbooks" / f"{sid}.md").write_text(
            f"# {cause}\n\n## Symptoms\n{symptoms} Typically seen in {service}.\n\n"
            f"## Recommended actions\n{actions}\n")
    print(f"Wrote {len(SCENARIOS)} scenarios")


if __name__ == "__main__":
    main()
