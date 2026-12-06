"""tunnel.sh is the root daemon, one bash file: it can't share wgtun's code,
so it keeps its own copies of a few rules. These keep the copies in step."""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from wgtun import store, sweep
from wgtun.conf import Conf

TUNNEL_SH = os.path.join(store.SCRIPTS, "tunnel.sh")
GOLDEN = os.path.join(os.path.dirname(__file__), "golden", "edge", "devices")


def source() -> str:
    with open(TUNNEL_SH, encoding="utf-8") as f:
        return f.read()


def test_the_same_keepalive_and_warp_overhead():
    sh = source()
    assert re.findall(r"PersistentKeepalive = (\d+)", sh) == [str(store.KEEPALIVE)]     # add_keepalive: one home
    assert set(re.findall(r"\$\(\(\$1 - (\d+)\)\)", functions("warp_fit"))) == {str(store.WARP_OVERHEAD)}


def functions(*names: str) -> str:
    """Those functions' definitions from tunnel.sh, to run on their own."""
    out = []
    for n in names:
        fn = re.search(rf"^{n}\(\) \{{.*?^\}}$|^{n}\(\) \{{[^\n]*\}}$", source(), re.M | re.S)
        assert fn, f"{n} is gone from tunnel.sh"
        out.append(fn.group(0))
    return "\n".join(out)


BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"     # macOS's 3.2 runs #!/bin/bash scripts


def bash(defs: str, call: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, "-c", f"{defs}\n{call}", "_", *args], capture_output=True, text=True)


def swept_ok(conf: str, warp_host: str) -> subprocess.CompletedProcess:
    """tunnel.sh's own check of a warped config, run alone."""
    return bash(functions("conf_vals", "list_of", "swept_ok"), 'swept_ok "$1" "$2"', conf, warp_host)


@pytest.mark.parametrize("line,on", [("PersistentKeepalive = 25", True), ("persistentkeepalive=25\r", True),
                                     ("PersistentKeepalive = 0", False), ("PersistentKeepalive = off", False),
                                     ("PersistentKeepalive = 00", False), ("PersistentKeepalive = Off", False),
                                     ("", False)])
def test_has_keepalive_as_wgtun_reads_it(tmp_path, line, on):
    path = tmp_path / "t.conf"
    path.write_text(f"[Peer]\nEndpoint = h:1\n{line}\n")
    sh = bash(functions("conf_vals", "conf_val", "has_keepalive"), 'has_keepalive "$1"', str(path)).returncode == 0
    assert sh == on == bool(Conf.read(str(path)).keepalive())


@pytest.mark.parametrize("conf", [os.path.join(d, f) for d, _, files in os.walk(GOLDEN) for f in files
                                  if os.path.basename(d) == "config" and f.startswith("warped.") and "gone" not in f])
def test_tunnel_sh_takes_what_the_sweep_writes(conf):
    device_dir = os.path.dirname(os.path.dirname(conf))
    host = store.warp_net(store.warp_endpoint(device_dir)).split("/")[0]
    result = swept_ok(conf, host)
    assert result.returncode == 0, result.stdout


def test_tunnel_sh_refuses_what_the_sweep_wouldnt(tmp_path):
    good = os.path.join(GOLDEN, "edge1", "config", "warped.x.edge1.conf")
    wide = Conf.read(good).rewrite({"AllowedIPs": lambda _l: ["AllowedIPs = 162.159.192.7/32, 10.0.0.0/4"]})
    path = tmp_path / "wide.conf"
    path.write_text(wide)
    assert "too wide" in swept_ok(str(path), "162.159.192.7").stdout


def test_the_same_names_and_numbers():
    """tunnel.sh's own copies: the warped prefix, WARP alone's name, WARP's MTU."""
    sh = source()
    assert re.search(r'^TUNNEL_PREFIX="([^"]+)"', sh, re.M).group(1) == store.WARPED
    assert f'full="${{full:-{store.WARP_MTU}}}"' in sh
    assert '"warp.$(basename "$(mac_dir)")"' in sh and store.warp_alone("x") == "warp.x"


@pytest.mark.parametrize("name", ["iphone", "mbp-1", "a.b_c", ".hidden", "-x", "x y", "_x", ""])
def test_valid_device_as_wgtun_judges_it(name):
    sh = bash(functions("valid_device"), 'valid_device "$1"', name).returncode == 0
    assert sh == store.valid_device(name)


@pytest.mark.parametrize("entry", ["10.0.0.0/8", "10.0.0.0/7", "fd00::/16", "fc00::/15", "10.9.8.0/24"])
def test_swept_ok_widths_as_the_sweep_judges_them(tmp_path, entry):
    path = tmp_path / "w.conf"
    path.write_text(f"[Interface]\n[Peer]\nAllowedIPs = 162.159.192.1/32, {entry}\nEndpoint = h:1\n")
    ok = swept_ok(str(path), "162.159.192.1").returncode == 0
    assert ok == (sweep.verdict(entry) == "kept")


def test_conf_val_drops_a_comment_as_wgtun_does(tmp_path):
    path = tmp_path / "c.conf"
    path.write_text("[Peer]\nPersistentKeepalive = 25 # every 25s\n")
    out = bash(functions("conf_vals", "conf_val"), 'conf_val "$1" PersistentKeepalive', str(path)).stdout.strip()
    assert out == "25" == str(Conf.read(str(path)).keepalive())


def test_nord_sh_writes_the_same_keepalive():
    with open(os.path.join(store.SCRIPTS, "nord.sh"), encoding="utf-8") as f:
        assert re.findall(r"PersistentKeepalive = (\d+)", f.read()) == [str(store.KEEPALIVE)]


def test_nord_sh_writes_the_mark_wgtun_reads():
    with open(os.path.join(store.SCRIPTS, "nord.sh"), encoding="utf-8") as f:
        assert f'source_line="{store.NORD_MARK} ' in f.read()


def test_render_drops_hook_lines(tmp_path):
    """A config's PreUp/PostUp/... would run as root on every up: the daemon's copy has none."""
    path = tmp_path / "t.conf"
    path.write_text("[Interface]\nPrivateKey = k\npostup = touch /tmp/owned\nPreDown=x\n[Peer]\nEndpoint = h:51820\n")
    out = bash(functions("render"), 'render "$1" full 192.0.2.1', str(path)).stdout
    assert "touch" not in out and "PreDown" not in out
    assert "Table = off\n" in out and "Endpoint = 192.0.2.1:51820\n" in out


def test_add_keepalive_replaces_any():
    config = "[Peer]\nPERSISTENTKEEPALIVE = 0\nEndpoint = h:1\n"
    out = subprocess.run([BASH, "-c", functions("add_keepalive") + "\nadd_keepalive"],
                         input=config, capture_output=True, text=True).stdout
    assert out == "[Peer]\nEndpoint = h:1\nPersistentKeepalive = 25\n"


def test_render_reads_keys_in_any_case(tmp_path):
    """As wg-quick does: a lower-case hook, table or endpoint is still one."""
    path = tmp_path / "t.conf"
    path.write_text("[interface]\npostup = touch /tmp/owned\ntable = auto\n"
                    "[peer]\nendpoint = vpn.example.net:51820 # home\n")
    out = bash(functions("render"), 'render "$1" full 192.0.2.1', str(path)).stdout
    assert out == "[interface]\nTable = off\n[peer]\nEndpoint = 192.0.2.1:51820\n"


def test_ipv6_found_on_any_address_line():
    """take_traffic gives IPv6 its routes when any Address is IPv6: wgcf writes one line per family."""
    conf = os.path.join(GOLDEN, "edge1", "config", "warp.edge1.conf")
    check = "list_of \"$1\" Address | grep -q ':'"
    assert bash(functions("conf_vals", "list_of"), check, conf).returncode == 0
    assert check.replace('"$1"', '"$CONF/$1.conf"') in source()      # what take_traffic runs


WARPED_NAMES = ["warped.x.iphone", "Warped.x.iphone", "WARPED.X", "warped-x.iphone", "x.warped.iphone",
                "warp.iphone", "warped", ""]


@pytest.mark.parametrize("name", WARPED_NAMES)
def test_both_bash_copies_know_a_warped_tunnel_as_wgtun_does(name):
    """tunnel.sh's own is_warped, and _lib.sh's (nord.sh, qr.sh): the prefix in any case."""
    with open(os.path.join(store.SCRIPTS, "_lib.sh"), encoding="utf-8") as f:
        lib = re.search(r"^is_warped\(\) \{[^\n]*\}$", f.read(), re.M)
    assert lib, "is_warped is gone from _lib.sh"
    for defs in (f"TUNNEL_PREFIX={store.WARPED}\n" + functions("lower", "is_warped"), lib.group(0)):
        assert (bash(defs, 'is_warped "$1"', name).returncode == 0) == store.is_warped(name), defs


def test_qr_sh_and_nord_sh_use_libs_is_warped():
    for script in ("qr.sh", "nord.sh"):
        with open(os.path.join(store.SCRIPTS, script), encoding="utf-8") as f:
            text = "\n".join(line for line in f if not line.lstrip().startswith("#"))
        assert "is_warped " in text and "warped.*" not in text and '"warped."' not in text, script


TOOLS_LINE = "# wireguard-tools client: mbp-1 on dengar"


@pytest.mark.parametrize("name,line,kept", [("dengar.mbp-1.conf", TOOLS_LINE, True),
                                            ("warped.dengar.mbp-1.conf", TOOLS_LINE, False),
                                            ("Warped.dengar.mbp-1.conf", TOOLS_LINE, False),
                                            ("nord.us.conf", "# source: nord us", False)])
def test_extract_keeps_only_wireguard_tools_own(tmp_path, name, line, kept):
    """A warped.* config carries its carrier's tools line, but it's the sweep's to write."""
    path = tmp_path / name
    path.write_text(f"{line}\n[Interface]\n")
    call = f'TUNNEL_PREFIX={store.WARPED}; tools_copy "$1"'
    assert (bash(functions("lower", "is_warped", "tools_copy"), call, str(path)).returncode == 0) == kept


@pytest.mark.parametrize("allowed", ["0.0.0.0/0, ::/0", "0.0.0.0/1, 128.0.0.0/1", "10.0.0.0/0",
                                     "0.0.0.0/1", "10.9.8.0/24", "::/0"])
def test_kind_of_full_as_wgtun_judges_it(tmp_path, allowed):
    """tunnel.sh's full (a kill switch) is what singbox.sh doesn't warn about as split."""
    path = tmp_path / "t.conf"
    path.write_text(f"[Interface]\n[Peer]\nAllowedIPs = {allowed}\nEndpoint = h:1\n")
    defs = f"TUNNEL_PREFIX={store.WARPED}\n" + functions("lower", "is_warped", "conf_vals", "list_of", "kind_of")
    sh = bash(defs, 'kind_of t "$1"', str(path)).stdout.strip()
    assert (sh == "full") == Conf.read(str(path)).is_full()


def extract_world(tmp_path):
    """This Mac's device (mac1) with config/: a.conf (the zip has a newer one), b.conf (not
    in the zip), wireguard-tools' t.conf (not in the zip either: it's kept); and an export
    zip with a.conf and a new c.conf."""
    import zipfile
    store_ = tmp_path / "store"
    dev = store_ / "devices" / "mac1"
    cfg = dev / "config"
    cfg.mkdir(parents=True)
    (store_ / "devices" / ".default").write_text("mac1\n")
    (cfg / "a.conf").write_text("[Interface]\nPrivateKey = OLD-A\n")
    (cfg / "b.conf").write_text("[Interface]\nPrivateKey = ONLY-B\n")
    (cfg / "t.conf").write_text(f"{TOOLS_LINE}\n[Interface]\n")
    (dev / "exports").mkdir()
    zp = dev / "exports" / "export.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("a.conf", "[Interface]\nPrivateKey = NEW-A\n")
        z.writestr("c.conf", "[Interface]\nPrivateKey = NEW-C\n")
    env = dict(os.environ, WG_CONFIG_HOME=str(store_))
    return cfg, zp, env


def baks(folder, name):
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(name + ".") and p.name.endswith(".bak"))


def test_extract_retires_what_it_replaces_or_removes_to_bak(tmp_path):
    """M4 (review 1795904321): nothing is deleted. The old a.conf and b.conf (perhaps the only
    copy of its key) are kept as backups/<name>.<stamp>.bak; wireguard-tools' copy stays; c arrives."""
    cfg, zp, env = extract_world(tmp_path)
    r = subprocess.run(["bash", TUNNEL_SH, "extract", str(zp), "-y"], env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (cfg / "a.conf").read_text() == "[Interface]\nPrivateKey = NEW-A\n"
    assert (cfg / "c.conf").read_text() == "[Interface]\nPrivateKey = NEW-C\n"
    assert not (cfg / "b.conf").exists() and (cfg / "t.conf").exists()
    bk = cfg / "backups"
    assert baks(cfg, "a.conf") == baks(cfg, "b.conf") == []            # none beside the configs
    (a_bak,), (b_bak,) = baks(bk, "a.conf"), baks(bk, "b.conf")
    assert re.fullmatch(r"a\.conf\.\d{8}-\d{6}\.bak", a_bak)
    assert (bk / a_bak).read_text().endswith("OLD-A\n") and (bk / b_bak).read_text().endswith("ONLY-B\n")
    assert bk.stat().st_mode & 0o777 == 0o700
    assert "b: removed, not in the zip (kept as backups/b.conf.<time>.bak)" in r.stdout and "  t:" not in r.stdout
    assert all((cfg / n).stat().st_mode & 0o777 == 0o600 for n in ("a.conf", "c.conf"))   # what it wrote
    assert not list(cfg.parent.glob(".extract.*"))


def test_extract_on_a_terminal_asks_and_a_no_changes_nothing(tmp_path):
    import pty
    cfg, zp, env = extract_world(tmp_path)
    before = {p.name: p.read_text() for p in cfg.iterdir()}
    leader, follower = pty.openpty()
    p = subprocess.Popen(["bash", TUNNEL_SH, "extract", str(zp)], env=env, stdin=follower,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    os.close(follower)
    os.write(leader, b"n\n")
    out, err = p.communicate(timeout=20)
    os.close(leader)
    assert p.returncode == 1 and "Nothing extracted" in out, (out, err)
    assert {q.name: q.read_text() for q in cfg.iterdir()} == before
    assert not list(cfg.parent.glob(".extract.*"))


KEY = "cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA="
PUB = "cHVibGlja2V5cHVibGlja2V5cHVibGlja2V5cHViMDA="


@pytest.mark.parametrize("line,out", [
    (f"PrivateKey = {KEY}", "PrivateKey = <removed>"),
    (f"  preshared key: {KEY}", "  preshared key: <removed>"),
    (f"2026-11-28 10:00:01 wg-quick: set private-key {KEY} (an old log line)",
     "2026-11-28 10:00:01 wg-quick: set private-key <key> (an old log line)"),
    (f"PublicKey = {PUB}", f"PublicKey = {PUB}"),
    (f"peer: {PUB}", f"peer: {PUB}"),
    (f"  public key: {PUB}", f"  public key: {PUB}"),
    ("Endpoint = 162.159.192.1:2408", "Endpoint = 162.159.192.1:2408"),
])
def test_diag_redacts_keys_wherever_they_are_but_keeps_public_ones(line, out):
    """L1 (review 1795904321): the key-named lines, then anything key-shaped elsewhere."""
    r = subprocess.run(["bash", "-c", functions("redact") + "\nredact"], input=line + "\n",
                       capture_output=True, text=True)
    assert r.stdout == out + "\n"


def test_diag_writes_its_file_for_you_alone(tmp_path):
    """L1: whatever the umask, the diag file is 0600 in a 0700 folder (sudo stubbed)."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sudo").write_text("#!/bin/bash\necho 'diag body'\n")
    (bin_ / "sudo").chmod(0o755)
    out = tmp_path / "d" / "diag.txt"
    env = dict(os.environ, WG_CONFIG_HOME=str(tmp_path / "store"), PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["bash", "-c", f"umask 022; {functions('die', 'cmd_diag')}\nsudo() {{ command sudo \"$@\"; }}\n"
                        f"cmd_diag {out}"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert out.read_text() == "diag body\n"
    assert out.stat().st_mode & 0o777 == 0o600 and out.parent.stat().st_mode & 0o777 == 0o700


WARP_CONF = ("[Interface]\nPrivateKey = d2FycGtleXdhcnBrZXl3YXJwa2V5d2FycGtleTAwMDA=\nAddress = 172.16.0.2/32\n"
             "[Peer]\nPublicKey = bmV0d29ya3B1YmxpY2tleW5ldHdvcmtwdWJsaWNrZXk=\n"
             "AllowedIPs = 0.0.0.0/0, ::/0\nEndpoint = 162.159.192.1:2408\n")


def import_world(tmp_path):
    """A repo-copy import under the test seams: the daemon's folders, WARP's config and an
    export folder with a full tunnel (with hooks) and a split one."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "home.conf").write_text("[Interface]\nPrivateKey = aG9tZWtleWhvbWVrZXlob21la2V5aG9tZWtleTAwMDA=\n"
                                   "Address = 10.9.8.5/32\nPostUp = touch /tmp/pwned\n[Peer]\n"
                                   "PublicKey = c2VydmVycHVibGlja2V5c2VydmVycHVibGlja2V5MDA=\n"
                                   "AllowedIPs = 0.0.0.0/0\nEndpoint = 198.51.100.7:51820\n")
    (src / "lan.conf").write_text("[Interface]\nPrivateKey = bGFua2V5bGFua2V5bGFua2V5bGFua2V5bGFua2V5MDA=\n"
                                  "Address = 10.0.0.9/32\n[Peer]\n"
                                  "PublicKey = bGFucHVibGFucHVibGFucHVibGFucHViMDAwMDAwMDA=\n"
                                  "AllowedIPs = 10.0.0.0/24\nEndpoint = 198.51.100.8:51820\n")
    (tmp_path / "warp.conf").write_text(WARP_CONF)
    etc = tmp_path / "etc"
    env = dict(os.environ, WGT_TEST="1", WGT_ETC=str(etc), WGT_RUN=str(tmp_path / "run"),
               WGT_WARP_SRC=str(tmp_path / "warp.conf"), WG_CONFIG_HOME=str(tmp_path / "store"))

    def imp(*args, script=TUNNEL_SH):
        return subprocess.run(["bash", script, "_import", str(src), *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
    return src, etc, imp


def test_import_installs_the_daemons_copies_and_removes_what_left(tmp_path):
    """L4 (review 1795904321): _import end to end, without root: dry changes nothing; then
    each tunnel gets an interface's config, 0600, its hooks stripped; again, unchanged; a
    tunnel gone from the folder is removed."""
    src, etc, imp = import_world(tmp_path)
    r = imp("dry")
    assert r.returncode == 0, r.stderr
    assert re.search(r"^home +full +wt0 +new$", r.stdout, re.M) and re.search(r"^lan +split +wt1 +new$", r.stdout, re.M)
    assert not (etc / "conf").exists()
    r = imp()
    assert r.returncode == 0, r.stderr
    wt0 = etc / "conf" / "wt0.conf"
    assert wt0.stat().st_mode & 0o777 == 0o600 and "PostUp" not in wt0.read_text()
    assert "198.51.100.7:51820" in wt0.read_text() and (etc / "conf" / "warp.conf").exists()
    assert (etc / "tunnels.tsv").read_text().splitlines() == ["home\twt0\tfull\t198.51.100.7",
                                                                "lan\twt1\tsplit\t198.51.100.8"]
    assert re.search(r"^home +full +wt0 +unchanged$", imp().stdout, re.M)
    (src / "lan.conf").unlink()
    r = imp()
    assert re.search(r"^lan +split +wt1 +removed$", r.stdout, re.M) and not (etc / "conf" / "wt1.conf").exists()


def test_the_installed_copy_ignores_the_test_seams(tmp_path):
    """L3 (review 1795904321): run as $INSTALLED, WGT_TEST and the rest are dropped, so a
    root-only command still needs root, and the folders are the real ones. (A copy that
    names itself $INSTALLED stands in for the installed daemon.)"""
    src, etc, imp = import_world(tmp_path)
    fake = tmp_path / "sbin" / "wg-tunnels"
    fake.parent.mkdir()
    with open(TUNNEL_SH, encoding="utf-8") as f:
        text = f.read()
    installed = re.search(r'^INSTALLED="[^"]+"$', text, re.M).group(0)
    fake.write_text(text.replace(installed, f'INSTALLED="{fake}"', 1))
    assert imp("dry").returncode == 0                       # the repo copy: the seams apply
    r = imp("dry", script=str(fake))
    if os.geteuid() != 0:
        assert r.returncode == 1 and "needs root" in r.stderr, r.stderr
    assert not etc.exists()


def test_the_daemon_and_its_files_live_where_only_root_writes():
    """M1 (review 1795904321): $INSTALLED and $ETC aren't under /usr/local or Homebrew's
    prefix (Homebrew makes those folders yours), and the menu bar plugin reads the same two
    paths."""
    with open(TUNNEL_SH, encoding="utf-8") as f:
        text = f.read()
    installed = re.search(r'^INSTALLED="([^"]+)"$', text, re.M).group(1)
    etc = re.search(r'^ETC="\$\{WGT_ETC:-([^}]+)\}"', text, re.M).group(1)
    assert installed == "/Library/PrivilegedHelperTools/wg-tunnels" and etc == "/var/db/wg-tunnels"
    for path in (installed, etc):
        assert not path.startswith(("/usr/local", "/opt/homebrew", "$PREFIX")), path
    with open(os.path.join(store.SCRIPTS, "swiftbar", "tunnel-status.5s.sh"), encoding="utf-8") as f:
        plugin = f.read()
    assert f"INSTALLED={installed}" in plugin and f"TSV={etc}/tunnels.tsv" in plugin
    assert "/usr/local/sbin" not in plugin and "/usr/local/etc" not in plugin
