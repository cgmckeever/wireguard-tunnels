"""tunnel.sh's OS-facing functions against a fake macOS (tests/fakeos.py; review 1795999644 H3): the real
functions run, parsing `netstat` / `route get` / `wg show` / `ifconfig` output, and every command they would
send is logged instead. The watchdog's cases, the routes, the pin and the MTU fit."""

from __future__ import annotations

import pytest

from tests.fakeos import FakeOS

HELPERS = ["gateway", "route_if", "route_gw", "utun_of", "hs_age", "tsv_get", "pin", "unpin"]


@pytest.fixture
def fake(tmp_path):
    f = FakeOS(tmp_path)
    yield f
    f.close()


def test_gateway_skips_the_tunnels_link_route(fake):
    fake.netstat("192.168.1.1")
    assert fake.run(["gateway"], "gateway").stdout.strip() == "192.168.1.1"
    fake.netstat("")
    assert fake.run(["gateway"], "gateway").stdout.strip() == ""


def test_route_get_is_read_for_interface_and_gateway(fake):
    fake.route_get("1.2.3.4", gateway="192.168.1.1", interface="en0")
    assert fake.run(["route_if"], "route_if 1.2.3.4").stdout.strip() == "en0"
    assert fake.run(["route_gw"], "route_gw 1.2.3.4").stdout.strip() == "192.168.1.1"


def test_utun_of_and_hs_age_read_wg_quicks_run_folder(fake):
    fake.tunnel("wg0", "utun4", handshake_ago=42)
    assert fake.run(["utun_of"], "utun_of wg0").stdout.strip() == "utun4"
    assert fake.run(["utun_of"], "utun_of nope").stdout.strip() == ""
    age = int(fake.run(["utun_of", "hs_age"], "hs_age wg0").stdout.strip())
    assert 41 <= age <= 100                              # 42 and the time the script took to start (slow under load)
    fake.tunnel("wg1", "utun5")                          # no handshake yet
    assert fake.run(["utun_of", "hs_age"], "hs_age wg1").stdout.strip() == ""


def test_pin_routes_the_endpoint_out_the_physical_gateway(fake):
    fake.netstat("192.168.1.1")
    r = fake.run(["gateway", "pin"], "pin 1.2.3.4")
    assert r.returncode == 0, r.stderr
    assert fake.calls("route") == ["-q -n delete -host 1.2.3.4", "-q -n add -host 1.2.3.4 192.168.1.1"]
    assert (fake.run_dir / "pin").read_text().strip() == "1.2.3.4 192.168.1.1"


def test_pin_with_no_gateway_does_nothing(fake):
    fake.netstat("")
    assert fake.run(["gateway", "pin"], "pin 1.2.3.4").returncode == 1
    assert fake.calls("route") == []
    assert not (fake.run_dir / "pin").exists()


def test_unpin_removes_the_route_and_the_record(fake):
    (fake.run_dir / "pin").write_text("1.2.3.4 192.168.1.1\n")
    fake.run(["unpin"], "unpin")
    assert fake.calls("route") == ["-q -n delete -host 1.2.3.4"]
    assert not (fake.run_dir / "pin").exists()


def test_add_and_del_routes_per_family(fake):
    fake.run(["add_routes", "del_routes"], "add_routes -interface utun4 -- 0.0.0.0/1 128.0.0.0/1 ::/1; "
             "add_routes 127.0.0.1 -blackhole -- 10.0.0.0/8 fd00::/8; del_routes 0.0.0.0/1 ::/1")
    assert fake.calls("route") == [
        "-q -n add -inet 0.0.0.0/1 -interface utun4",
        "-q -n add -inet 128.0.0.0/1 -interface utun4",
        "-q -n add -inet6 ::/1 -interface utun4",
        "-q -n add -inet 10.0.0.0/8 127.0.0.1 -blackhole",
        "-q -n add -inet6 fd00::/8 ::1 -blackhole",           # 127.0.0.1 becomes ::1 for v6
        "-q -n delete -inet 0.0.0.0/1",
        "-q -n delete -inet6 ::/1",
    ]


# --- the watchdog

WATCHDOG_STUBS = '''apply() { echo "APPLY $*"; }
warp_alone() { return 1; }
fit_path_mtu() { echo "FIT $*"; }
exit_stale() { return 1; }
'''


def watchdog(fake, stubs=WATCHDOG_STUBS, pre=""):
    r = fake.run(["watchdog", "pin_action", "stale_action"] + HELPERS, pre + "watchdog", stubs)
    assert r.returncode == 0, r.stderr
    return r.stdout


def up(fake, current="home wg0 full wg0"):
    (fake.state / "desired").write_text("up home\n")
    if current:
        (fake.run_dir / "current").write_text(current + "\n")
    fake.tunnel("wg0", "utun4")


def test_watchdog_not_up_as_asked_reapplies(fake):
    up(fake, current="")
    assert "APPLY watchdog" in watchdog(fake)


def test_watchdog_interface_gone_restarts(fake):
    (fake.state / "desired").write_text("up home\n")
    (fake.run_dir / "current").write_text("home wg0 full wg0\n")          # no wg-quick name: gone
    assert "APPLY watchdog" in watchdog(fake)


def test_watchdog_gateway_moved_repins(fake):
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 10.0.0.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="10.0.0.1")
    out = watchdog(fake)
    assert "gateway 10.0.0.1 -> 192.168.1.1" in out
    assert "-q -n add -host 1.2.3.4 192.168.1.1" in fake.calls("route")
    assert "APPLY" not in out


def test_watchdog_route_lost_repins(fake):
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 192.168.1.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="")                                 # the pin's route is gone
    out = watchdog(fake)
    assert "route to 1.2.3.4 gone" in out
    assert "-q -n add -host 1.2.3.4 192.168.1.1" in fake.calls("route")


def test_watchdog_all_well_touches_nothing(fake):
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 192.168.1.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="192.168.1.1")
    out = watchdog(fake)
    assert "APPLY" not in out and "LOG" not in out
    assert fake.calls("route") == ["-n get 1.2.3.4"]


def test_watchdog_a_silent_exit_gets_a_new_port_then_a_restart(fake):
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 192.168.1.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="192.168.1.1")
    stale = WATCHDOG_STUBS.replace("exit_stale() { return 1; }", "exit_stale() { return 0; }")
    assert "new source port" in watchdog(fake, stale, "STALE=1; ")
    assert "set utun4 listen-port 0" in fake.calls("wg")
    assert "APPLY watchdog" in watchdog(fake, stale, "STALE=3; ")


# --- the MTU fit (WARP alone)

def fit(fake, path_mtu, conf_mtu="1420", prev=1280):
    fake.tunnel("wg0", "utun4")
    (fake.conf / "wg0.conf").write_text(f"[Interface]\nMTU = {conf_mtu}\n")
    fake.path_mtu(path_mtu)
    fake.mtu("utun4", prev)
    r = fake.run(["fit_path_mtu", "probe", "wait_until", "if_mtu", "utun_of", "conf_val", "conf_vals"],
                 'fit_path_mtu wg0 home; echo "MTU $(cat "$FAKE/mtu.utun4")"', "sleep() { :; }\n")
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_fit_path_mtu_keeps_the_full_mtu_when_it_fits(fake):
    out = fit(fake, path_mtu=1500)
    assert "MTU 1420" in out and "fits this network again" in out


def test_fit_path_mtu_falls_back_to_1200(fake):
    out = fit(fake, path_mtu=1300)
    assert "MTU 1200" in out and "don't get through this network" in out


def test_fit_path_mtu_with_no_answer_leaves_it_as_it_was(fake):
    out = fit(fake, path_mtu=0, prev=1380)
    assert "MTU 1380" in out and "no ping answer" in out


def test_watchdog_a_new_network_refits_warp_alone(fake):
    """A gateway change re-pins, then measures WARP alone's MTU again: a new network may fit less."""
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 10.0.0.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="10.0.0.1")
    out = watchdog(fake, WATCHDOG_STUBS.replace("warp_alone() { return 1; }", "warp_alone() { return 0; }"),
                   "MTU_TICK=3; MTU_EVERY=10; ")
    assert "FIT wg0 home" in out and out.count("FIT") == 1      # once, not again on the tick


def test_watchdog_refits_warp_alone_on_its_tick(fake):
    up(fake)
    (fake.run_dir / "pin").write_text("1.2.3.4 192.168.1.1\n")
    fake.netstat("192.168.1.1")
    fake.route_get("1.2.3.4", gateway="192.168.1.1")
    stubs = WATCHDOG_STUBS.replace("warp_alone() { return 1; }", "warp_alone() { return 0; }")
    assert "FIT" not in watchdog(fake, stubs, "MTU_TICK=3; MTU_EVERY=10; ")
    assert "FIT wg0 home" in watchdog(fake, stubs, "MTU_TICK=9; MTU_EVERY=10; ")


def test_fit_path_mtu_at_1200_or_less_doesnt_fall_back(fake):
    """A config already at 1200 has nothing smaller to try: no answer leaves it as it was."""
    out = fit(fake, path_mtu=1000, conf_mtu="1200", prev=1200)
    assert "MTU 1200" in out and "no ping answer" in out
    assert fake.calls("ifconfig").count("utun4 mtu 1200") == 1     # put back, never set to a fallback


def test_fit_warp_mtu_shrinks_warp_inside_a_small_carrier(fake):
    fake.tunnel("wg0", "utun4")
    fake.tunnel("warp", "utun5")
    fake.mtu("utun4", 1280)
    fake.mtu("utun5", 1280)
    r = fake.run(["fit_warp_mtu", "warp_fit", "if_mtu", "utun_of"],
                 'fit_warp_mtu wg0 home; echo "MTU $(cat "$FAKE/mtu.utun5")"')
    assert r.returncode == 0, r.stderr
    assert "MTU 1200" in r.stdout and "WARP MTU 1200, inside home (MTU 1280)" in r.stdout
