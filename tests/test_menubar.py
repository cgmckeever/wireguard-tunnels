"""The menu bar plugin's display helpers, run on their own (review 1795999644 L1, audit 1795997320): what it
shows for a status line, a byte count, the cached IP checks, the last step, the uptime."""

from __future__ import annotations

import os
import re
import subprocess
import time

import pytest

from wgtun import store

PLUGIN = os.path.join(store.SCRIPTS, "swiftbar", "tunnel-status.5s.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"


def helpers(*names: str) -> str:
    with open(PLUGIN, encoding="utf-8") as f:
        src = f.read()
    out = []
    for n in names:
        m = re.search(rf"^{n}\(\) \{{[^\n]*\}}$|^{n}\(\) \{{.*?^\}}$", src, re.M | re.S)
        assert m, f"{n} is gone from the plugin"
        out.append(m.group(0))
    return "\n".join(out)


def sh(names, call, pre="") -> str:
    r = subprocess.run([BASH, "-c", pre + helpers(*names) + "\n" + call], capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize("n, want", [(0, "0 B"), (1023, "1023 B"), (1024, "1.0 KB"), (1536, "1.5 KB"),
                                     (5 * 1024 ** 2, "5.0 MB"), (3 * 1024 ** 4, "3.0 TB"),
                                     (2048 * 1024 ** 4, "2048.0 TB")])
def test_human_sizes(n, want):
    assert sh(["human"], f"human {n}") == want


def test_kv_reads_one_key():
    assert sh(["kv"], 'kv "$(printf "a=1\\nb=two\\nb=3")" b') == "two"
    assert sh(["kv"], 'kv "a=1" c') == ""


def test_daemon_silent_only_with_no_fresh_status_and_no_reply():
    assert sh(["daemon_silent"], 'fresh=""; daemon_silent "" && echo yes || echo no') == "yes"
    assert sh(["daemon_silent"], 'fresh=1; daemon_silent "" && echo yes || echo no') == "no"
    assert sh(["daemon_silent"], 'fresh=""; daemon_silent reply && echo yes || echo no') == "no"


@pytest.mark.parametrize("line, want", [
    ("net1 1700000000 ok - - 203.0.113.9 Chicago, US", "IP: 203.0.113.9 — Chicago, US"),
    ("net1 1700000000 none", "IP: unknown (no answer at the last check)"),
    ("net1 1700000000 pending", "IP: checking…"),
    ("net2 1700000000 ok - - 203.0.113.9 Chicago", "IP: unknown (new network since the last check without VPN)"),
])
def test_shown_reads_the_cached_check_for_this_network(tmp_path, line, want):
    (tmp_path / "ip").write_text(line + "\n")
    assert sh(["shown"], "shown ip net1 IP", f'DATA="{tmp_path}"\n') == want


def test_last_step_skips_the_bookkeeping_lines(tmp_path):
    (tmp_path / "progress").write_text("req up.1\nbringing up home\nwaiting for a handshake\nreq down.2\nok\n")
    assert sh(["last_step"], "last_step", f'STATUS="{tmp_path}/status"\n') == "waiting for a handshake"


def test_uptime_of_is_since_current_was_written(tmp_path):
    cur = tmp_path / "current"
    cur.write_text("home wg0 full wg0\n")
    t = time.time() - (2 * 3600 + 5 * 60 + 3)
    os.utime(cur, (t, t))
    assert sh(["uptime_of"], "uptime_of", f'STATUS="{tmp_path}/status"\n') == "2h 5m"
    t = time.time() - 75
    os.utime(cur, (t, t))
    assert sh(["uptime_of"], "uptime_of", f'STATUS="{tmp_path}/status"\n') in ("1m 15s", "1m 16s")
