"""Stand-in for Hermes used by the integration test. Logs every line it receives."""
import os
import re
import sys

log = open(os.environ["FAKE_HERMES_LOG"], "a", buffering=1)
print("fake hermes ready", flush=True)
for line in sys.stdin:
    line = line.strip()
    log.write(line + "\n")
    print("got:", line[:40], flush=True)
    m = re.search(r"to (\S+\.md) so a fresh", line)
    if m:
        open(m.group(1), "w").write("# handoff\nnext steps: everything\n")
        print("handoff written", flush=True)
    if line == "/quit":
        break
