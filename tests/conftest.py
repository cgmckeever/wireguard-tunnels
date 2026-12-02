"""A throwaway store per test ($WG_CONFIG_HOME in tmp_path), with fake keys."""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Iterator, Optional, Union

import pytest


def key(seed: str) -> str:
    return base64.b64encode(hashlib.sha256(seed.encode()).digest()).decode()


def client(seed: str, *, head: str = "", endpoint: str = "vpn.example.net:51820",
           allowed: Optional[str] = "0.0.0.0/0, ::/0",
           keepalive: Optional[int] = 25, mtu: Optional[int] = None, psk: bool = False) -> str:
    """A one-peer client config; seed makes its keys (same seed, same keys)."""
    lines = [head] if head else []
    lines += ["[Interface]", f"PrivateKey = {key(seed)}", "Address = 10.0.0.2/32, fd00::2/128", "DNS = 9.9.9.9"]
    if mtu:
        lines.append(f"MTU = {mtu}")
    lines += ["", "[Peer]", f"PublicKey = {key(seed + '.pub')}"]
    if psk:
        lines.append(f"PresharedKey = {key(seed + '.psk')}")
    if allowed is not None:
        lines.append(f"AllowedIPs = {allowed}")
    lines.append(f"Endpoint = {endpoint}")
    if keepalive:
        lines.append(f"PersistentKeepalive = {keepalive}")
    return "\n".join(lines) + "\n"


def wgcf(seed: str) -> str:
    """A wgcf-profile.conf as wgcf writes it (no keepalive, Cloudflare's hostname)."""
    return (f"[Interface]\nPrivateKey = {key(seed)}\nAddress = 172.16.0.2/32\nAddress = 2606:4700::2/128\n"
            "DNS = 1.1.1.1\nMTU = 1280\n[Peer]\nPublicKey = bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo=\n"
            "AllowedIPs = 0.0.0.0/0\nAllowedIPs = ::/0\nEndpoint = engage.cloudflareclient.com:2408\n")


class Store:
    def __init__(self, root: str) -> None:
        self.root = root

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)

    def put(self, rel: str, text: Union[str, bytes], mode: int = 0o600) -> str:
        """A file (text as UTF-8, or bytes as they are), its folders 0700."""
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
        with open(p, "wb") as f:
            f.write(text.encode() if isinstance(text, str) else text)
        os.chmod(p, mode)
        return p

    def read(self, rel: str) -> str:
        with open(self.path(rel), encoding="utf-8") as f:
            return f.read()

    def device(self, name: str, *, carriers: bool = True, warp: bool = True) -> str:
        """devices/<name>/ with config/ (and carriers/ and a WARP profile, unless not)."""
        d = f"devices/{name}"
        for sub in ["", "/config"] + (["/carriers"] if carriers else []):
            os.makedirs(self.path(d + sub), mode=0o700, exist_ok=True)
        if warp:
            self.put(f"{d}/warp/wgcf-profile.conf", wgcf(name + ".warp"))
        return d


@pytest.fixture
def tmp_store(tmp_path, monkeypatch) -> Iterator[Store]:
    root = str(tmp_path / "wg-tunnels")
    os.makedirs(os.path.join(root, "devices"), mode=0o700)
    monkeypatch.setenv("WG_CONFIG_HOME", root)
    os.umask(0o077)             # as the scripts' main()s set it (_umask puts it back)
    yield Store(root)


def fake_command(tmp_path, monkeypatch, name: str, script: str) -> None:
    """A stand-in for a program (wgcf, sing-box) on PATH: a bash script."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    path = bindir / name
    path.write_text("#!/bin/bash\n" + script + "\n")
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def fake_wgcf(tmp_path, monkeypatch) -> None:
    """wgcf that registers and generates as the real one does: files in the current folder."""
    profile = wgcf("fake").replace("\n", "\\n")
    fake_command(tmp_path, monkeypatch, "wgcf", f"""case "$1" in
    register) echo 'access_token = "t"' > wgcf-account.toml; chmod 644 wgcf-account.toml ;;
    generate) printf '{profile}' > wgcf-profile.conf; chmod 644 wgcf-profile.conf ;;
    *) exit 1 ;;
esac""")


@pytest.fixture(autouse=True)
def _umask() -> Iterator[None]:
    """A main() sets umask 077 for the process: give each test the one it found."""
    old = os.umask(0o022)
    os.umask(old)
    yield
    os.umask(old)


def pytest_collection_modifyitems(config, items):
    """WGTUN_SHARD=<k>/<n>: keep every n-th test from the k-th (0-based), so ./test.sh all can run n
    pytest processes side by side. Round-robin, so one slow file spreads over all of them."""
    shard = os.environ.get("WGTUN_SHARD", "")
    if not shard:
        return
    k, n = (int(x) for x in shard.split("/"))
    keep = [it for i, it in enumerate(items) if i % n == k]
    gone = [it for i, it in enumerate(items) if i % n != k]
    if gone:
        config.hook.pytest_deselected(items=gone)
    items[:] = keep
