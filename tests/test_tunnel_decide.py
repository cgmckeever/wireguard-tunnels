"""tunnel.sh's pure decide-functions, each run on its own with its OS-facing helpers stubbed (review 1795999644
H2, from audit 1795997320): the state machine behind `status`, the pause, the watchdog's "has the network
changed?", tunnel choice, and the small rules beside them. Nothing here touches the network."""

from __future__ import annotations

import time

import pytest

from tests.test_tunnel_sh import bash, functions


def run(tmp_path, names, call, stubs="", *args):
    """<names>' definitions from tunnel.sh, the state folders under tmp_path, <stubs>, then <call>."""
    state, rundir = tmp_path / "state", tmp_path / "run"
    state.mkdir(exist_ok=True)
    rundir.mkdir(exist_ok=True)
    pre = (f'STATE="{state}"; RUN="{rundir}"; TSV="{tmp_path}/tunnels.tsv"; CONF="{tmp_path}/conf"; STALE_SECS=180\n'
           'log() { :; }\nput() { printf "%s\\n" "$2" > "$1"; }\n')
    return bash(pre + functions(*names) + "\n" + stubs, call, *args)


# --- write_status: the daemon's status file (read by `status` and the menu bar)

STATUS_STUBS = 'utun_of() { echo utun9; }\nhs_age() { echo 5; }\nexit_stale() { return 1; }\n'


def status_of(tmp_path, desired=None, armed=False, current=None, connecting="", stale=False):
    st, rn = tmp_path / "state", tmp_path / "run"
    st.mkdir(exist_ok=True)
    rn.mkdir(exist_ok=True)
    if desired:
        (st / "desired").write_text(desired + "\n")
    if armed:
        (rn / "armed").write_text("")
    if current:
        (rn / "current").write_text(current + "\n")
    stubs = STATUS_STUBS + ("exit_stale() { return 0; }\n" if stale else "")
    r = run(tmp_path, ["write_status"], f'DAEMON=1 CONNECTING="{connecting}" write_status', stubs)
    assert r.returncode == 0, r.stderr
    lines = dict(ln.split(" ", 1) for ln in (rn / "status").read_text().strip().split("\n") if " " in ln)
    return lines["state"]


@pytest.mark.parametrize("kw, want", [
    ({}, "down"),
    ({"desired": "down"}, "down"),
    ({"desired": "pause mbp 1800000000"}, "paused mbp 1800000000"),
    ({"desired": "up mbp", "connecting": "1"}, "connecting mbp"),
    ({"desired": "up mbp", "armed": True}, "blocked mbp"),            # wanted up, not up, kill switch on
    ({"desired": "up mbp"}, "failed mbp"),                            # wanted up, not up, no kill switch
    ({"desired": "up mbp", "current": "mbp utun4 full warp"}, "up mbp"),
    ({"desired": "up mbp", "current": "mbp utun4 full warp", "stale": True}, "reconnecting mbp"),
    ({"desired": "down", "current": "mbp utun4 full warp"}, "down"),   # mid-teardown is still down
    ({"desired": "up mbp", "current": "mbp utun4 full warp", "connecting": "1"}, "connecting mbp"),
])
def test_write_status_names_the_state(tmp_path, kw, want):
    assert status_of(tmp_path, **kw) == want


def test_write_status_is_only_the_daemons(tmp_path):
    r = run(tmp_path, ["write_status"], 'DAEMON="" write_status; ls "$RUN"', STATUS_STUBS)
    assert r.returncode == 0 and "status" not in r.stdout


# --- the pause

def test_a_pause_whose_time_is_up_resumes_its_tunnel(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "desired").write_text(f"pause mbp {int(time.time()) - 5}\n")
    r = run(tmp_path, ["resume_if_due"], "resume_if_due")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "state" / "desired").read_text().strip() == "up mbp"
    assert (tmp_path / "run" / "request").read_text().startswith("resume.")


@pytest.mark.parametrize("desired", [f"pause mbp {int(time.time()) + 600}", "up mbp", "down"])
def test_a_pause_not_due_or_no_pause_changes_nothing(tmp_path, desired):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "desired").write_text(desired + "\n")
    r = run(tmp_path, ["resume_if_due"], "resume_if_due")
    assert r.returncode == 0
    assert (tmp_path / "state" / "desired").read_text().strip() == desired
    assert not (tmp_path / "run" / "request").exists()


# --- the watchdog's "has the network changed?"

def changed(tmp_path, gw, net_gw, pin=None, route=""):
    (tmp_path / "run").mkdir(exist_ok=True)
    if pin:
        (tmp_path / "run" / "pin").write_text(pin + "\n")
    stubs = f'gateway() {{ echo "{gw}"; }}\nroute_gw() {{ echo "{route}"; }}\n'
    call = f'NET_GW="{net_gw}"; if net_changed; then echo yes; else echo no; fi; echo "$NET_GW"'
    r = run(tmp_path, ["net_changed"], call, stubs)
    return r.stdout.split()


@pytest.mark.parametrize("gw, net_gw, pin, route, want", [
    ("192.168.1.1", "", None, "", ["yes", "192.168.1.1"]),               # a gateway appeared
    ("10.0.0.1", "192.168.1.1", None, "", ["yes", "10.0.0.1"]),          # it moved
    ("", "192.168.1.1", None, "", ["no"]),                               # it went: nothing to re-pin to
    ("192.168.1.1", "192.168.1.1", None, "", ["no", "192.168.1.1"]),     # same, nothing pinned
    ("192.168.1.1", "192.168.1.1", "1.2.3.4 192.168.1.1", "192.168.1.1", ["no", "192.168.1.1"]),
    ("192.168.1.1", "192.168.1.1", "1.2.3.4 192.168.1.1", "", ["yes", "192.168.1.1"]),   # the pin's route is gone
])
def test_net_changed(tmp_path, gw, net_gw, pin, route, want):
    assert changed(tmp_path, gw, net_gw, pin, route) == want


def test_exit_stale(tmp_path):
    for ka, age, want in [(1, "", 0), (1, "500", 0), (1, "30", 1), (0, "", 1)]:
        stubs = f'has_keepalive() {{ return {0 if ka else 1}; }}\nhs_age() {{ echo "{age}"; }}\n'
        r = run(tmp_path, ["exit_stale"], "exit_stale wg0", stubs)
        assert r.returncode == want, (ka, age)


# --- choosing a tunnel

TSV = "warped.x.mbp\tutun1\twarped\t1.1.1.1\nhome\tutun2\tfull\t2.2.2.2\nwork\tutun3\tsplit\t3.3.3.3\n"


@pytest.mark.parametrize("kind, want", [("warped", ["warped.x.mbp"]), ("other", ["home", "work"])])
def test_load_tunnels_splits_warped_from_the_rest(tmp_path, kind, want):
    (tmp_path / "tunnels.tsv").write_text(TSV + "\n\n")
    r = run(tmp_path, ["load_tunnels"], f'load_tunnels {kind}; printf "%s\\n" "${{NAMES[@]}}"')
    assert r.stdout.split() == want


def test_tsv_get(tmp_path):
    (tmp_path / "tunnels.tsv").write_text(TSV)
    assert run(tmp_path, ["tsv_get"], "tsv_get work").stdout.strip() == "utun3 split 3.3.3.3"
    assert run(tmp_path, ["tsv_get"], "tsv_get none").stdout.strip() == ""


@pytest.mark.parametrize("choice, want, rc",
                         [("2", "work", 0), ("home", "home", 0), ("3", "", 1), ("nope", "", 1), ("0", "", 1)])
def test_pick_by_number_or_name(tmp_path, choice, want, rc):
    (tmp_path / "tunnels.tsv").write_text(TSV)
    r = run(tmp_path, ["load_tunnels", "pick"], f"pick {choice} other")
    assert (r.returncode, r.stdout.strip()) == (rc, want)


@pytest.mark.parametrize("names, last, want", [(["home", "work"], "work", "2"), (["home", "work"], "gone", ""),
                                              (["home"], "", "1"), (["home", "work"], "", "")])
def test_default_choice_is_the_last_used_or_the_only_one(tmp_path, names, last, want):
    (tmp_path / "state").mkdir()
    if last:
        (tmp_path / "state" / "last-other").write_text(last + "\n")
    r = run(tmp_path, ["default_choice"], f'NAMES=({" ".join(names)}); default_choice other')
    assert r.stdout.strip() == want


# --- the small rules

def test_bak_name_never_reuses_one(tmp_path):
    f = tmp_path / "x.conf"
    first = run(tmp_path, ["bak_name"], f'bak_name "{f}" 20261129').stdout.strip()
    assert first == f"{f}.20261129.bak"
    (tmp_path / "x.conf.20261129.bak").write_text("")
    (tmp_path / "x.conf.20261129.1.bak").write_text("")
    assert run(tmp_path, ["bak_name"], f'bak_name "{f}" 20261129').stdout.strip() == f"{f}.20261129.2.bak"


def test_routes_via_and_has_hs(tmp_path):
    stubs = 'route_if() { echo utun4; }\nutun_of() { case "$1" in wg0) echo utun4 ;; *) echo utun9 ;; esac; }\n'
    assert run(tmp_path, ["routes_via"], "routes_via 1.2.3.4 wg0", stubs).returncode == 0
    assert run(tmp_path, ["routes_via"], "routes_via 1.2.3.4 warp", stubs).returncode == 1
    assert run(tmp_path, ["has_hs"], "has_hs wg0", 'hs_age() { echo 12; }\n').returncode == 0
    assert run(tmp_path, ["has_hs"], "has_hs wg0", 'hs_age() { :; }\n').returncode == 1


@pytest.mark.parametrize("ep, want",
                         [("162.159.192.7", "162.159.192.6/31"), ("162.159.192.6", "162.159.192.6/31"), ("", "")])
def test_warp_guard_covers_the_endpoints_pair(tmp_path, ep, want):
    assert run(tmp_path, ["warp_guard"], "warp_guard", f'warp_ep() {{ echo "{ep}"; }}\n').stdout.strip() == want


# --- the watchdog's decisions, apart from the commands that act on them (review 1795999645 H1)

@pytest.mark.parametrize("gw, pinned, route, want", [
    ("192.168.1.1", "10.0.0.1", "10.0.0.1", "moved"),          # a new network
    ("192.168.1.1", "", "", "moved"),                          # pinned while offline, now a gateway
    ("192.168.1.1", "192.168.1.1", "", "lost"),                # same network, the pin's route dropped
    ("192.168.1.1", "192.168.1.1", "10.9.9.9", "lost"),        # the route goes somewhere else
    ("192.168.1.1", "192.168.1.1", "192.168.1.1", ""),         # all well
    ("", "192.168.1.1", "", ""),                               # offline: nothing to pin to
])
def test_pin_action(tmp_path, gw, pinned, route, want):
    r = run(tmp_path, ["pin_action"], 'pin_action "$1" "$2" "$3"', "", gw, pinned, route)
    assert (r.returncode, r.stdout.strip()) == (0, want)


@pytest.mark.parametrize("runs, want", [(1, ""), (2, "newport"), (3, ""), (4, "restart"), (7, "restart")])
def test_stale_action(tmp_path, runs, want):
    assert run(tmp_path, ["stale_action"], f"stale_action {runs}").stdout.strip() == want


# --- the MTU and rotate-warp rules (review 1795999645 M1)

@pytest.mark.parametrize("carrier, warp, want", [
    ("1280", "1280", "1200"),     # a small carrier: WARP's 80 bytes must fit inside it
    ("1420", "1280", ""),         # fits already
    ("1360", "1280", ""),         # exactly fits
    ("1361", "1282", "1281"),
    ("", "1280", ""), ("1280", "", ""),   # unknown: leave it
])
def test_warp_fit(tmp_path, carrier, warp, want):
    r = run(tmp_path, ["warp_fit"], 'warp_fit "$1" "$2"', "", carrier, warp)
    assert (r.returncode, r.stdout.strip()) == (0, want)


@pytest.mark.parametrize("active, kind, want", [
    ("warped.proton.x.mbp-1", "warped", True),
    ("warp.mbp-1", "full", True),
    ("Warp.MBP-1", "full", True),            # the Mac's file system ignores case: the same tunnel
    ("home", "full", False),
    ("work", "split", False),
    ("", "", False),                         # nothing up
])
def test_rotate_warp_reconnects_what_runs_the_warp_keys(tmp_path, active, kind, want):
    r = run(tmp_path, ["lower", "runs_warp_keys"], 'runs_warp_keys "$1" "$2" warp.mbp-1', "", active, kind)
    assert (r.returncode == 0) == want
