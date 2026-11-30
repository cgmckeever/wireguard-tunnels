"""A fake macOS for tunnel.sh's OS-facing functions (review 1795999644 H3): stand-in `route`, `netstat`, `wg`,
`ping` and `ifconfig` programs first on PATH, each logging its argv to `<fake>/log` and answering from
fixture files, so the real functions run, parsing included, and nothing touches the network.

    fake = FakeOS(tmp_path)
    fake.netstat("192.168.1.1")             # the default route
    fake.route_get("1.2.3.4", gateway="192.168.1.1", interface="en0")
    fake.tunnel("wg0", "utun4")             # wg-quick's <iface>.name and its socket
    r = fake.run(["gateway"], "gateway")    # tunnel.sh's functions, then the call
    fake.calls("route")                     # every `route` argv, in order
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time

from tests.test_tunnel_sh import BASH, functions

STUBS = {
    "netstat": 'cat "$FAKE/netstat" 2>/dev/null',
    "route": '''case " $* " in
    *" get "*) for a; do ip="$a"; done; cat "$FAKE/route-get.$ip" 2>/dev/null ;;
    *) [ ! -f "$FAKE/route-fail" ] ;;
esac''',
    "wg": '''if [ "$1" = show ]; then cat "$FAKE/wg.$2.$3" 2>/dev/null; fi''',
    "ping": '''size=""; prev=""; for a; do [ "$prev" = -s ] && size="$a"; prev="$a"; done
fit=$(cat "$FAKE/path-mtu" 2>/dev/null || echo 0)
[ $((size + 28)) -le "$fit" ]''',
    "ifconfig": '''if [ "$2" = mtu ]; then echo "$3" > "$FAKE/mtu.$1"
else echo "$1: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu $(cat "$FAKE/mtu.$1" 2>/dev/null || echo 1280)"; fi''',
}


class FakeOS:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.dir = tmp_path / "fake"
        self.bin = tmp_path / "bin"
        self.state, self.run_dir, self.conf = tmp_path / "state", tmp_path / "run", tmp_path / "conf"
        for d in (self.dir, self.bin, self.state, self.run_dir, self.conf):
            d.mkdir()
        # A unix socket's path is capped (104 bytes on macOS): wg-quick's run folder lives somewhere short.
        self.wg_run = tempfile.mkdtemp(prefix="wgr", dir="/tmp")
        self._socks = []
        for name, body in STUBS.items():
            p = self.bin / name
            p.write_text(f'#!/bin/sh\necho "{name} $*" >> "$FAKE/log"\n{body}\n')
            p.chmod(0o755)

    def close(self):
        for s in self._socks:
            s.close()
        shutil.rmtree(self.wg_run, ignore_errors=True)

    # --- fixtures
    def netstat(self, default_gw: str = ""):
        rows = ["Routing tables", "", "Internet:", "Destination        Gateway            Flags  Netif Expire",
                "default            link#14            UCSIg  utun4", ]
        if default_gw:
            rows.append(f"default            {default_gw}        UGScg  en0")
        (self.dir / "netstat").write_text("\n".join(rows) + "\n")

    def route_get(self, ip: str, gateway: str = "", interface: str = "en0"):
        text = f"   route to: {ip}\ndestination: {ip}\n" + (f"    gateway: {gateway}\n" if gateway else "") + \
            f"  interface: {interface}\n      flags: <UP,GATEWAY,HOST,DONE,STATIC>\n"
        (self.dir / f"route-get.{ip}").write_text(text)

    def tunnel(self, iface: str, utun: str, handshake_ago: int | None = None):
        with open(os.path.join(self.wg_run, f"{iface}.name"), "w") as f:
            f.write(utun + "\n")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(os.path.join(self.wg_run, f"{utun}.sock"))
        self._socks.append(s)
        if handshake_ago is not None:
            (self.dir / f"wg.{utun}.latest-handshakes").write_text(f"peerkey=\t{int(time.time()) - handshake_ago}\n")

    def path_mtu(self, n: int):
        (self.dir / "path-mtu").write_text(f"{n}\n")

    def mtu(self, utun: str, n: int | None = None) -> int:
        p = self.dir / f"mtu.{utun}"
        if n is not None:
            p.write_text(f"{n}\n")
        return int(p.read_text()) if p.exists() else 1280

    # --- running
    def run(self, names, call, stubs="", env=None) -> subprocess.CompletedProcess:
        pre = (f'STATE="{self.state}"; RUN="{self.run_dir}"; CONF="{self.conf}"; TSV="{self.root}/tunnels.tsv"; '
               f'WG_RUN="{self.wg_run}"; STALE_SECS=180; PROBE_IP=1.1.1.1; MTU_EVERY=10\n'
               'log() { echo "LOG $*"; }\nput() { printf "%s\\n" "$2" > "$1"; }\nwrite_status() { :; }\n')
        e = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE": str(self.dir), "HOME": str(self.root), **(env or {})}
        return subprocess.run([BASH, "-c", pre + functions(*names) + "\n" + stubs + "\n" + call],
                              capture_output=True, text=True, env=e)

    def calls(self, prog: str) -> list:
        log = self.dir / "log"
        lines = log.read_text().split("\n") if log.exists() else []
        return [ln[len(prog) + 1:] for ln in lines if ln.startswith(prog + " ")]
