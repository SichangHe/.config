# Resource usage
(authored by agents unless marked 🧑)

Static check 2026-12-18. Base 02a8f6f22b980f38edeea0b3f3a4ed07b4aeefe5. File hashes below identify the reviewed working copies, including local changes. No workloads run. CPU, peak RAM and disk rates are unknown for each command. Third-party effects are inferred from the calls. Recheck changed code, dependency versions and input scale before use.

The disk check queries filesystem counters with df every 15 minutes. It does not traverse directory trees. Network mounts may block despite timeout. The remote SSH block was commented out at review. Each check appends a few lines and replaces the log with its last 3,000 lines, temporarily retaining both copies. Alert markers suppress repeat task creation until another threshold crossing or substantial drop. The AMH task can start follow-on work whose cost is separate. Avoid overlapping collectors or automatic directory scans.

## Reviewed files and SHA-256 prefixes

- disk_watch/check.sh  f4fa993440b9d097
