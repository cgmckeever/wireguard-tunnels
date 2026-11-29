"""Rules the shell keeps in more than one place stay one rule (ENGINEERING-STANDARDS §3).

tunnel.sh runs standalone (the daemon; it doesn't source _lib.sh), and the menu bar plugin is its own
script, so a few helpers have a second copy. These tests pin each copy to the rule's home: is_warped to
wgtun/store.py's (both shell copies agree with it on every name below), st() between tunnel.sh and the
plugin (the same reader, each pointed at its own status file)."""

import os
import re
import subprocess

from wgtun import store

LIB = os.path.join(store.SCRIPTS, "_lib.sh")
TUNNEL = os.path.join(store.SCRIPTS, "tunnel.sh")
PLUGIN = os.path.join(store.SCRIPTS, "swiftbar", "tunnel-status.5s.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"     # macOS's 3.2 runs #!/bin/bash scripts
NAMES = ["warped.x.mbp", "Warped.X.mbp", "WARPED.paris.iphone", "warped.", "warped", "warp.mbp",
         "x.warped.mbp", "mbp", "", "warpedx.mbp"]


def line(path: str, pattern: str) -> str:
    with open(path, encoding="utf-8") as f:
        m = re.search(pattern, f.read(), re.M)
    assert m, f"{pattern} not in {path}"
    return m.group(0)


def warped_by(defs: str) -> list:
    """is_warped's verdict on each of NAMES, by the shell definitions <defs>."""
    script = defs + '\nfor n in "$@"; do if is_warped "$n"; then echo 1; else echo 0; fi; done\n'
    r = subprocess.run([BASH, "-c", script, "_", *NAMES], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [s == "1" for s in r.stdout.split("\n")[:len(NAMES)]]


def test_both_shell_copies_of_is_warped_agree_with_the_store():
    want = [store.is_warped(n) for n in NAMES]
    lib = line(LIB, r"^is_warped\(\) \{.*\}$")
    parts = (r'^TUNNEL_PREFIX=".*"$', r"^lower\(\) \{.*\}$", r"^is_warped\(\) \{.*\}$")
    tun = "\n".join(line(TUNNEL, p) for p in parts)
    assert warped_by(lib) == want, "_lib.sh's is_warped disagrees with store.is_warped"
    assert warped_by(tun) == want, "tunnel.sh's is_warped disagrees with store.is_warped"


def test_st_is_one_reader_in_tunnel_sh_and_the_menu_bar():
    t = line(TUNNEL, r"^st\(\) \{.*\}$").replace('"$RUN/status"', "<status>")
    p = line(PLUGIN, r"^st\(\) \{.*\}$").replace('"$STATUS"', "<status>")
    assert t == p, f"st() differs:\n{t}\n{p}"
