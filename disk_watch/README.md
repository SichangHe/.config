# Disk watcher
(authored by agents unless marked 🧑)

Cron runs check.sh every 15 minutes on Oak. It queries disk counters with df for /, /boot, /boot/efi, /synology and /mnt/home. Remote monitoring remains disabled pending approval.

The watcher adds a task to oak_disk_watch.md at 92% usage or above. It also alerts below 40 GiB free on the root filesystem and below 300 GiB on network mounts. Boot partitions use only the percentage threshold. Free space rounds up to whole GiB.

After an alert, another 20 GiB drop triggers a repeat. Recovery resets the alert. A network mount that hangs or is not mounted in two checks in a row adds one task; it can alert again after it recovers. The last 3,000 log lines and per-mount markers live under ~/.local/state/disk_watch.
