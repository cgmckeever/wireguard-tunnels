"""The store-root rule's shell copies say what wgtun/store.py's root() says (ENGINEERING-STANDARDS §3; review
1795999644 H1): tunnel.sh and _lib.sh each default $WG_CONFIG_HOME to ~/wg-tunnels and refuse anything not
absolute, as root() does. The shell keeps its own check (tunnel.sh runs standalone); these tests keep the
copies one rule."""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from wgtun import store

LIB = os.path.join(store.SCRIPTS, "_lib.sh")
TUNNEL = os.path.join(store.SCRIPTS, "tunnel.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"

VALUES = ["/abs/store", "/", "relative/store", "~/wg-tunnels", "./here", "", None]


def lines(path: str, *patterns: str) -> str:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    got = []
    for p in patterns:
        m = re.search(p, text, re.M)
        assert m, f"{p} not in {path}"
        got.append(m.group(0))
    return "\n".join(got)


SHELL_COPIES = {
    # whatever the lines say: the test runs them, so a change in what they accept is what fails
    "tunnel.sh": lines(TUNNEL, r'^WG_CONFIG_HOME="\$\{WG_CONFIG_HOME:-.*$', r'^case "\$WG_CONFIG_HOME" in .*$'),
    "_lib.sh": lines(LIB, r'^WG_CONFIG_HOME="\$\{WG_CONFIG_HOME:-.*$', r'^case "\$WG_CONFIG_HOME" in .*$'),
}


def shell_root(copy: str, value: str | None, home: str) -> str | None:
    """The store the copy settles on, or None if it refuses."""
    script = 'PROG=t; die() { echo "$*" >&2; exit 1; }\n' + SHELL_COPIES[copy] + '\necho "$WG_CONFIG_HOME"\n'
    env = {"HOME": home, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if value is not None:
        env["WG_CONFIG_HOME"] = value
    r = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env)
    return r.stdout.strip() if r.returncode == 0 else None


def python_root(value: str | None, home: str, monkeypatch) -> str | None:
    monkeypatch.setenv("HOME", home)
    if value is None:
        monkeypatch.delenv("WG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("WG_CONFIG_HOME", value)
    try:
        return store.root()
    except store.Error:
        return None


@pytest.mark.parametrize("copy", sorted(SHELL_COPIES))
@pytest.mark.parametrize("value", VALUES, ids=[repr(v) for v in VALUES])
def test_the_shell_copy_settles_on_the_same_store_as_root(copy, value, tmp_path, monkeypatch):
    home = str(tmp_path)
    assert shell_root(copy, value, home) == python_root(value, home, monkeypatch)
