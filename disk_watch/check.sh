#!/bin/bash
# 🧑 "DO NOT scan disks"
# Remote monitoring remains disabled pending approval.
PCT=92; MIN_GB=300; DROP_GB=20; S=$HOME/.local/state/disk_watch; mkdir -p "$S"
{ df -BG --output=target,pcent,avail / /boot /boot/efi | tail -n +2 | sed 's/^/oak:/'
  for m in /synology /mnt/home; do
    line=$(timeout -k 5 15 df -BG --output=target,pcent,avail "$m" | tail -n +2)
    gone="$S/gone$(echo "$m" | tr / _)"
    # A mount that hangs prints nothing; one that is not mounted shows the disk under it. Twice in a row is reported, once.
    if [ "${line%% *}" = "$m" ]; then
      rm -f "$gone"; echo "oak:$line"
    elif [ "$(cat "$gone" 2>/dev/null)" = 1 ]; then
      amh --task-file oak_disk_watch.md todo add "disk alert: $m does not answer or is not mounted, so its free space is not watched; find out why" >&2 && echo told > "$gone"
    elif [ ! -e "$gone" ]; then
      echo 1 > "$gone"
    fi
  done; } |
while read -r mnt pct avail; do
  p=${pct%\%}; a=${avail%G}; key=$(echo "$mnt" | tr /: __)
  echo "$(date -Is) $mnt ${p}% ${a}G" >> "$S/log"
  min=$MIN_GB; [ "$mnt" = oak:/ ] && min=40
  [[ "$mnt" == *:/boot || "$mnt" == *:/boot/efi ]] && min=0
  if [ "$p" -ge $PCT ] || [ "$a" -lt $min ]; then
    last=$(cat "$S/$key" 2>/dev/null)
    [[ "$last" =~ ^[0-9]+$ ]] && [ "$a" -gt $((last - DROP_GB)) ] && continue
    amh --task-file oak_disk_watch.md todo add "disk alert: $mnt at ${p}% with ${a}G free; find the growing project and tell its owner" && echo "$a" > "$S/$key"
  else
    rm -f "$S/$key"
  fi
done
tail -n 3000 "$S/log" > "$S/log.tmp" && mv "$S/log.tmp" "$S/log"
