"""singbox.sh — tunnels for devices that run sing-box (iPhone, iPad, Apple TV,
Android...), where the daemon can't, WARP inside a carrier included.

The WireGuard app on those can't carry one tunnel inside another. sing-box
can: its WireGuard endpoints take a detour, so WARP rides inside the
carrier, in one VPN. This builds the profiles to import there.

Usage:
  singbox.sh new <device>      make ~/wg-tunnels/devices/<device>/ and its own WARP account
  singbox.sh build <device>    sweep its carriers, write its sing-box/ profiles
  singbox.sh list              the devices and what each has

~/wg-tunnels/devices/<device>/   (0700: it all holds private keys)
  carriers/   the device's own WireGuard configs to carry WARP, made for this
              device (a key shared with another device makes both drop)
  warp/       the device's own wgcf WARP account and profile (same reason)
  config/     every tunnel on the device: warped.<carrier>.<device>.conf and
              warp.<device>.conf (from the sweep), and plain configs you put
              there, used as they are
  sing-box/   what build writes, to import in the device's sing-box app:
                <device>.json             the composite: every tunnel,
                                          picked in the app
                <server>.list.<device>.json  one server's tunnels, from the
                                          first word of their names (dengar.*,
                                          proton.*; warped.* and warp.* go in
                                          warped.list; groups of 2+ only)
                <tunnel>.json             one tunnel each
                warp.<device>.json        WARP alone, no carrier (in the
                                          composite and warped.list too)
                <device>.sing-box.zip     every profile above, one file to send
              build owns this folder: a .json or .zip it didn't write is removed

Every profile is made from config/ as it stands, so a tunnel is the same in
sing-box, the WireGuard app and tunnel.sh (its keepalive included). The one
exception: the composite and the groups have no keepalives, because sing-box
starts every tunnel in a profile at once.

This Mac is a device too (its folder is the one in devices/.default,
set by tunnel.sh default). Its profiles use the daemon's keys: run one or
the other, never both (tunnel.sh down before turning sing-box on).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Union

from . import store, sweep
from .conf import Conf
from .store import Error

PROG = "singbox.sh"
HERE = os.path.join(store.SCRIPTS, "singbox.sh")
USAGE = "usage: singbox.sh new <device> | build <device> | list (singbox.sh -h)"
KEEPALIVE_KEY = "persistent_keepalive_interval"     # a peer's keepalive in sing-box's JSON
Say = Callable[[str, bool], None]      # say(text, to_stderr)


def loud(text: str, err: bool = False) -> None:
    print(text, file=sys.stderr if err else sys.stdout)


@dataclass
class Unit:
    """One tunnel: its config, endpoints, extra route rules and the tun's MTU for it."""
    conf: Conf
    endpoints: List[dict]
    rules: List[dict]
    mtu: int

    @property
    def tag(self) -> str:
        return self.conf.name


# --- sing-box JSON ---

def prefixed(entry: str) -> str:
    """An AllowedIPs entry with its prefix: wg takes a bare address as one
    host, sing-box's peer allowed_ips refuses it."""
    return entry if "/" in entry else entry + ("/128" if ":" in entry else "/32")


def endpoint(c: Conf, tag: str, mtu: int, detour: str = "") -> dict:
    """A sing-box WireGuard endpoint, as the config says (keepalive included)."""
    host, port = c.endpoint()
    ep: dict = {"type": "wireguard", "tag": tag, "mtu": mtu, "address": c.items("Address"),
                "private_key": c.value("PrivateKey")}
    if detour:
        ep["detour"] = detour
    peer: dict = {"address": host, "port": port, "public_key": c.value("PublicKey"),
                  "allowed_ips": [prefixed(e) for e in c.items("AllowedIPs")]}
    if c.value("PresharedKey"):
        peer["pre_shared_key"] = c.value("PresharedKey")
    keepalive = c.keepalive()
    if keepalive:
        peer[KEEPALIVE_KEY] = keepalive
    ep["peers"] = [peer]
    return ep


def profile(endpoints: List[dict], rules: List[dict], picks: List[str], mtu: int) -> str:
    """A whole profile. Everything goes through the picked tunnel, DNS included
    (1.1.1.1, hijacked from the tun). strict_route keeps traffic in the VPN:
    the nearest sing-box gets to a kill switch. The tun uses the system stack
    (the OS's own, not gVisor). A server given by hostname is looked up on the
    device's own network (default_domain_resolver): through the tunnel, it
    would need itself up first."""
    doc = {
        "log": {"level": "warn"},
        "dns": {"servers": [{"type": "udp", "tag": "cloudflare", "server": "1.1.1.1", "detour": "tunnel"},
                            {"type": "local", "tag": "local"}],
                "final": "cloudflare"},
        "inbounds": [{"type": "tun", "tag": "tun-in", "address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
                      "mtu": mtu, "stack": "system", "auto_route": True, "strict_route": True}],
        "endpoints": endpoints,
        "outbounds": [{"type": "selector", "tag": "tunnel", "outbounds": picks, "default": picks[0]}],
        "route": {"auto_detect_interface": True, "final": "tunnel", "default_domain_resolver": "local",
                  "rules": [{"inbound": "tun-in", "action": "sniff"}, {"protocol": "dns", "action": "hijack-dns"}]
                  + rules},
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def single_profile(u: Unit) -> str:
    """One tunnel, keepalives as its configs have them: only it runs."""
    return profile(u.endpoints, u.rules, [u.tag], u.mtu)


def group_profile(units: List[Unit]) -> str:
    """Tunnels picked in the app. sing-box starts every endpoint in a profile,
    so no keepalives: an endpoint only talks to its server while it carries
    traffic (and warped ones, sharing the device's WARP key, would knock each
    other off). The tun's MTU is the smallest, so a packet fits whichever
    tunnel is picked. A network two carriers' extras claim goes to the first."""
    endpoints = [{**ep, "peers": [{k: v for k, v in p.items() if k != KEEPALIVE_KEY} for p in ep["peers"]]}
                 for u in units for ep in u.endpoints]
    rules, seen = [], set()
    for r in (r for u in units for r in u.rules):
        new = [c for c in r["ip_cidr"] if c not in seen]
        if new:
            rules.append({"ip_cidr": new, "outbound": r["outbound"]})
            seen.update(new)
    return profile(endpoints, rules, [u.tag for u in units], min(u.mtu for u in units))


def group_key(tag: str) -> str:
    """The group a tunnel also goes in, from the first word of its name
    (dengar.chi-us.iphone in dengar's); warp.<device> goes with the warped ones."""
    k = tag.split(".", 1)[0].lower()
    return "warped" if k == "warp" else k


# --- the tunnels of a device ---

class Device(store.Folder):
    """A device build and new can take (store.valid_device names only)."""

    def __init__(self, name: str, verb: str) -> None:
        if not name:
            raise Error(f"a device name, please (singbox.sh {verb} <device>)")
        store.require_device_name(name)
        super().__init__(store.device_dir(name))
        self.setup = "install.sh" if name == store.this_mac() else f"{HERE} new {name}"


def units(dev: Device, swept: sweep.Sweep, say: Say) -> List[Unit]:
    """Every tunnel build makes, from config/ as the sweep leaves it: warped
    first (the composite's default is a warped one when there is one), then
    the plain ones, then WARP alone."""
    configs = swept.configs()
    # What the sweep writes this run: warped tunnels with a carrier it could
    # use, and WARP alone when warp/ has a usable profile (not a stale copy)
    usable = {r.name for r in swept.written()}
    warp = next((c for c in configs if store.is_warp_alone(c.name, dev.name) and c.name in usable), None)
    out: List[Unit] = []
    seen_cidrs: Set[str] = set()
    for c in [c for c in configs if store.is_warped(c.name)] + \
             [c for c in configs if not store.sweep_owned(c.name, dev.name)]:
        why = c.problem()
        if why:
            say(f"skipped {c.name}: {why}", False)
            continue
        mtu = c.mtu(store.PLAIN_MTU)
        if not store.is_warped(c.name):
            out.append(plain(c, mtu, say))
        elif warp is None:
            say(f"skipped {c.name}: no WARP profile", False)
        elif c.name not in usable:
            say(f"skipped {c.name}: no usable carrier for it in carriers/ (delete it if that's for good)", False)
        else:
            out.append(warped(c, mtu, warp, seen_cidrs, say))
    if warp is not None:
        mtu = warp.mtu(store.WARP_MTU)
        out.append(Unit(warp, [endpoint(warp, warp.name, mtu)], [], mtu))
    return out


def plain(c: Conf, mtu: int, say: Say) -> Unit:
    """A tunnel used as it stands. A profile sends everything to the tunnel in
    use, so a split config (a home LAN only, say) leaves the device with
    nothing past its own networks, not even DNS."""
    if not c.is_full():
        say(f"warning: {c.name} is a split tunnel (no 0.0.0.0/0): in sing-box it takes all traffic, "
            "and only its own networks work", True)
    if not c.keepalive():
        say(f"warning: {c.name} has no PersistentKeepalive: its one-tunnel profile has none "
            f"(nor the WireGuard app's or tunnel.sh's copy); add one to {c.name}.conf", True)
    return Unit(c, [endpoint(c, c.name, mtu)], [], mtu)


def warped(c: Conf, mtu: int, warp: Conf, seen_cidrs: Set[str], say: Say) -> Unit:
    """WARP detoured through the carrier. The carrier's extras (device-network,
    tunnel-routes) need a rule: AllowedIPs doesn't route in sing-box, so
    without one they'd go into WARP. WARP runs at its own MTU (1280 from
    wgcf), lowered when the carrier can't fit that plus its 80 bytes."""
    carrier = "carrier." + c.name[len(store.WARPED):]
    wmtu = store.inner_mtu(mtu, warp.mtu(store.WARP_MTU))
    warp_net = store.warp_net(warp.value("Endpoint"))
    own = store.collated({cidr for cidr in c.items("AllowedIPs") if cidr != warp_net})
    for cidr in own:
        if cidr in seen_cidrs:
            say(f"warning: {cidr} is in two carriers: profiles with both send it to the first, not {carrier}", True)
        seen_cidrs.add(cidr)
    rules = [{"ip_cidr": own, "outbound": carrier}] if own else []
    return Unit(c, [endpoint(c, carrier, mtu), endpoint(warp, c.name, wmtu, detour=carrier)], rules, wmtu)


# --- a check before writing ---

def check_tags(dev: Device, made: List[Unit]) -> None:
    """Endpoint names are unique ("tunnel" is the picker's), and no tunnel is
    named like the composite or a group profile."""
    tags = [ep["tag"] for u in made for ep in u.endpoints] + ["tunnel"]
    dup = store.collated({t for t in tags if tags.count(t) > 1})
    if dup:
        raise Error(f"more than one tunnel would be named: {' '.join(dup)} (rename the config; \"tunnel\", "
                    f"\"warp.{dev.name}\" and \"carrier.<name>\" are taken)")
    for u in made:          # names compared as the Mac's file system does: case aside
        if u.tag.lower() == dev.name.lower():
            raise Error(f"a tunnel can't be named {u.tag}: {u.tag}.json is the composite (rename the config)")
        if u.tag.lower().endswith(f".list.{dev.name}".lower()):
            raise Error(f"a tunnel can't be named {u.tag}: <name>.list.{dev.name} is a group profile "
                        "(rename the config)")


# --- build ---

ZIP_TIME = (1980, 1, 1, 0, 0, 0)       # the zip's own oldest date: the same profiles make the same bytes


def bundle_name(dev: Device) -> str:
    return f"{dev.name}.sing-box.zip"


def bundle(files: Dict[str, str]) -> bytes:
    """Every profile in one zip, to send at once. Byte for byte the same for
    the same profiles (fixed dates, stored not deflated: no zlib version in
    it), so build says unchanged and check can compare it."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for f, text in files.items():
            info = zipfile.ZipInfo(f, ZIP_TIME)
            info.create_system = 3                  # Unix, so the mode below is read
            info.external_attr = 0o100600 << 16     # a 0600 file once unzipped: it holds private keys
            z.writestr(info, text.encode())
    return buf.getvalue()


def plan(dev: Device, swept: sweep.Sweep, say: Say) -> Dict[str, str]:
    """Every profile build writes, by file name; changes nothing."""
    made = units(dev, swept, say)
    if not any(u.tag != store.warp_alone(dev.name) for u in made):
        raise Error(f"nothing to build: put configs in {dev.carriers} or {dev.config}")
    error, note = store.key_clashes(dev.name, [u.conf for u in made])
    if error:
        raise Error(error)
    if note:
        say(note, True)
    check_tags(dev, made)
    files = {f"{u.tag}.json": single_profile(u) for u in made}
    files[f"{dev.name}.json"] = group_profile(made)
    groups: Dict[str, List[Unit]] = {}
    for u in made:
        groups.setdefault(group_key(u.tag), []).append(u)
    for k, members in groups.items():
        if len(members) >= 2:
            files[f"{k}.list.{dev.name}.json"] = group_profile(members)
    return files


def sweep_for(dev: Device) -> sweep.Sweep:
    """The device's sweep; its own failure said as the sweep says it."""
    try:
        return sweep.Sweep(dev.dir, app_column=False)
    except store.FAILURES as e:
        print(f"{sweep.PROG}: {e}", file=sys.stderr)
        raise Error("sweep failed") from None


def cmd_build(name: str) -> None:
    dev = Device(name, "build")
    if not os.path.isdir(dev.dir):
        raise Error(f"no device {dev.dir} ({dev.setup})")
    if os.path.isfile(dev.profile):
        why = Conf.read(dev.profile).problem()
        if why:
            raise Error(f"WARP profile {dev.profile}: {why}")
    else:
        # A device with only config/ (wireguard-tools delivers those): its plain tunnels, no WARP
        print(f"No WARP profile in {dev.dir}/warp: plain tunnels only ({dev.setup} adds WARP)")
    print(f"== Sweep {dev.dir}")
    swept = sweep_for(dev)
    swept.run()
    print()
    files = plan(dev, swept, loud)

    out = dev.sing_box
    store.private_dir(out)
    print(f"== Profiles in {out}")
    checked = sing_box_check(files)
    written: Dict[str, Union[str, bytes]] = {**files, bundle_name(dev): bundle(files)}
    # A profile renamed by case alone (Dengar -> dengar): off first, or the
    # write keeps the old name and the cleanup below removes it
    for path in store.case_twins(owned(out), (os.path.join(out, f) for f in written)):
        os.remove(path)
    for f, data in written.items():
        print(f"{f:<48} {store.update_private(os.path.join(out, f), data)}")
    for path in owned(out):
        f = os.path.basename(path)
        if f not in written:
            os.remove(path)
            print(f"{f:<48} removed (no longer built)")
    if not checked:
        print("(not checked: sing-box isn't installed on this Mac)")
    print()
    if name == store.this_mac():
        print("Next: import the profiles you want in the sing-box app on this Mac\n"
              "      (Profiles > New Profile > Import). They use the daemon's keys: run\n"
              "      tunnel.sh down before turning sing-box on, and turn sing-box off\n"
              "      before tunnel.sh up. sing-box has no kill switch once it stops.")
        return
    print("Next: AirDrop the profiles you want to the device and import each in sing-box\n"
          f"      ({bundle_name(dev)} has them all: open it in Files to unzip it)\n"
          "      (Profiles > New Profile > Import). The composite (every tunnel) and the\n"
          "      .list. groups (one server's, or the warped ones) switch tunnels in the app's\n"
          "      picker without dropping the VPN; a one-tunnel profile switches by switching\n"
          "      profiles. They hold private keys: delete the copies you send.")


def owned(out: str) -> List[str]:
    """What build writes in sing-box/, and removes when it no longer writes it."""
    return store.collated(store.files_in(out, ".json") + store.files_in(out, ".zip"))


def sing_box_check(files: Dict[str, str]) -> bool:
    """sing-box check on every profile before any is written (a failure changes
    nothing); False when sing-box isn't installed."""
    if not shutil.which("sing-box"):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        for f, text in files.items():
            path = os.path.join(tmp, f)
            store.write_private(path, text)
            if subprocess.run(["sing-box", "check", "-c", path]).returncode != 0:
                raise Error(f"sing-box check failed for {f}: no profile changed")
    return True


# --- new, list ---

def cmd_new(name: str) -> None:
    dev = Device(name, "new")
    for d in (store.root(), store.devices_dir(), dev.dir, dev.carriers, dev.config):
        store.private_dir(d)
    registered, _, _ = store.warp_account(dev)
    print(f"WARP account: {'registered' if registered else 'already there'}")
    # config/warp.<device>.conf (WARP alone, for the WireGuard app) now, for a device that never runs build
    swept = sweep_for(dev)
    swept.write()
    if any(r.name == store.warp_alone(name) for r in swept.written()):
        print(f"WireGuard app config: {dev.config}/{store.warp_alone(name)}.conf (WARP alone)")
    print()
    print(f"Next: put this device's carriers in {dev.carriers}/ and its plain tunnels\n"
          f"      in {dev.config}/ (new WireGuard configs made for this device)\n"
          f"then: {HERE} build {name}")


def cmd_list() -> None:
    names = store.all_devices()
    if not names:
        print(f"no devices yet ({HERE} new <device>)")
        return
    print(f"{'DEVICE':<20} {'CARRIERS':<9} {'TUNNELS':<8} {'WARP':<5} PROFILES")
    mac = store.this_mac()
    for name in names:
        f = store.Folder.of(name)
        shown = name + (" (this Mac)" if name == mac else "")
        warp = "yes" if os.path.isfile(f.profile) else "no"
        print(f"{shown:<20} {len(store.files_in(f.carriers)):<9} {len(store.files_in(f.config)):<8} {warp:<5} "
              f"{len(store.files_in(f.sing_box, '.json'))}")


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv

    def body() -> int:
        verb, rest = (args[0], args[1:]) if args else ("", [])
        if verb in ("-h", "--help"):
            print(__doc__, end="")
            return 0
        if verb in ("new", "build") and len(rest) <= 1:
            (cmd_new if verb == "new" else cmd_build)(rest[0] if rest else "")
        elif verb == "list" and not rest:
            cmd_list()
        elif not verb:
            print(__doc__, end="")
            return 1
        else:
            raise Error(USAGE)
        return 0

    return store.run_main(PROG, body)


if __name__ == "__main__":
    sys.exit(main())
