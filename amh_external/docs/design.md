# design

control flow

- startup
  - open owner-private SQLite state
  - apply idempotent migration
  - atomically synchronize a monotonic configuration generation and semantic SHA-256
  - reject older generations and different config under the same generation
  - classify expired resident attempts as unknown
- periodic job
  - verify the caller's configuration generation inside the claim transaction
  - atomically require the snapshotted due generation, due time, retry backoff, enabled state, dependencies, and singleton claim eligibility
  - derive logical request identity from job, due generation, and config generation
  - claim one SQLite-serialized attempt and increment its fence generation
  - write bounded request, clear inherited environment, and launch absolute argv
  - accept only an identity-matching versioned receipt
  - persist receipt and output digests, then advance schedule or retry backoff
- restart reconciliation
  - inspect each expired attempt's deterministic receipt path
  - commit a valid receipt without rerunning the adapter
  - otherwise persist unknown and suppress retry
- resident agent
  - verify the caller's configuration generation inside the claim transaction
  - synchronize configured desired generation separately from observed state
  - call a provider adapter with ensure or stop intent
  - retain stable agent ID and owner while hashing the provider binding
  - recheck health on its configured interval and apply bounded restart backoff
- Human-mail route
  - an explicit enabled addressee wins
  - otherwise choose the healthy configured default manager
  - use the healthy configured fallback only before route commit
  - return the committed owner on every retry, regardless of later availability

correctness assumptions

- SQLite locking is shared by all callers of one database file
- adapters atomically rename complete receipts into the supplied path
- external side effects deduplicate the durable request ID
- provider adapters, not this control plane, know how to ensure exactly one provider runtime
- clocks may move forward; an operator resolves clock or unknown-effect anomalies

privacy and provenance

- config accepts no secret-value field; external adapters resolve their own owner-private handles
- inherited environment is cleared
- adapter stdout/stderr are suppressed; output contents never enter state or CLI output
- only safe opaque delivery receipt characters are accepted
- optional executable SHA-256 binds a job command to installed bytes
- resident prompt bytes remain external and are bound by configured SHA-256

rollback

- stop the offline supervisor
- copy the private database for recovery
- run `migrate down --confirm-destroy-state`
- uninstall the candidate binary or restore the prior binary
- no adapter, service, or persistent instruction is installed or activated by this repository
