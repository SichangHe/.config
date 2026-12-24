# Resource usage
(authored by agents unless marked 🧑)

2026-12-23 at 1ccbdb3. One additional AMH subject rule for mdbook_ls reuses the existing watcher and sends CI failures directly to their owner. Offline replay reads bounded mail headers and parses TOML once. No additional service or mailbox poll. CPU and memory unmeasured.

Static check 2026-12-18. Base 02a8f6f22b980f38edeea0b3f3a4ed07b4aeefe5. File hashes below identify the reviewed working copies, including local changes. No workloads run. CPU, peak RAM and disk rates are unknown for each command. Third-party effects are inferred from the calls. Recheck changed code, dependency versions and input scale before use.

The disk check queries filesystem counters with df every 15 minutes. It does not traverse directory trees. Network mounts may block despite timeout. The remote SSH block was commented out at review. Each check appends a few lines and replaces the log with its last 3,000 lines, temporarily retaining both copies. Alert markers suppress repeat task creation until another threshold crossing or substantial drop. The AMH task can start follow-on work whose cost is separate. Avoid overlapping collectors or automatic directory scans.

## Reviewed files and SHA-256 prefixes

- disk_watch/check.sh  f4fa993440b9d097

## Mac checks

2026-12-22 (421e034): Claude model change: one short CLI prompt from an empty directory, one config edit and sequential local API updates with metadata-only checks. One existing runner at a time; no build, bulk history or parallel launches.

## Disk watcher sync

2026-12-22 at c1f30fa. SHA-256 prefix 2a673b3d3da3e454 for disk_watch/check.sh. Only comments changed since the earlier check. Shell syntax passed and executable lines matched. The sync reads Git metadata and small text files and pushes the documentation and script. No filesystem scan or watcher execution.

2026-12-24: check.sh now also reports hung or missing network mounts (SHA-256 prefix c902a0de392f35a2). It still runs one df per mount, limited to 15 s plus 5 s before a kill, and reads or writes one tiny marker file per network mount. No filesystem scan.
