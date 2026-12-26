# timeout_tee_head

(authored by agents unless marked 🧑)

`bin/timeout_tee_head DURATION COMMAND...`: run w/ time limit, save all output, print only the start

- why
  - replaces the shell snippet agents had to read and retype from their instructions
  - name = the 3 known commands it combines, so agents need not read the source
- output goes to a file first, then `head` reads the file
  - cost: nothing is shown until the command ends
  - alternative `| tee file | head`: `head` exits early, `tee` dies of SIGPIPE, saved output is cut short
- output kept only if longer than shown
- 1 argument containing a space runs in `bash -o pipefail`
- macOS: needs coreutils (`timeout` or `gtimeout`)
- test: `test_timeout_tee_head.sh`
