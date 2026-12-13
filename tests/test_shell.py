"""The shell scripts: every command they run exists (a function they define or
source, a bash builtin, or a program on this Mac). bash only finds a missing
one when that line runs, and most of these lines need root, a network or the
daemon, so nothing else here would."""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Every shell script (links to _python.sh aren't scripts of their own)
SCRIPTS = sorted(
    os.path.relpath(p, REPO)
    for pattern in ("install.sh", "test.sh", ".githooks/pre-commit", "scripts/*.sh", "scripts/swiftbar/*.sh")
    for p in glob.glob(os.path.join(REPO, pattern))
    if not os.path.islink(p)
)
# Programs only some Macs have, or that install.sh installs: not on PATH everywhere
OPTIONAL = {
    "wg",
    "wg-quick",
    "wireguard-go",
    "wgcf",
    "qrencode",
    "sing-box",
    "shellcheck",
    "brew",
    "jq",
    "wgt-ctl",
    "open",
    "SwiftBar",
}
QUOTED = " _quoted_ "  # a quoted word stands in place: "$TUNNEL" up runs $TUNNEL, not up
KEYWORDS = {
    "_quoted_",
    "if",
    "then",
    "else",
    "elif",
    "fi",
    "for",
    "while",
    "until",
    "do",
    "done",
    "case",
    "esac",
    "in",
    "function",
    "select",
    "time",
    "coproc",
    "!",
    "[[",
    "]]",
    "{",
    "}",
}


def read(rel: str) -> str:
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


# Which scripts source _lib.sh, as they say so themselves (not _lib.sh's own header)
SOURCED = {s: "scripts/_lib.sh" for s in SCRIPTS if s != "scripts/_lib.sh" and '/_lib.sh"' in read(s)}


def code(text: str) -> str:
    """The script as commands only: heredoc bodies, comments, case patterns and
    quoted text taken out, keeping the $( ... ) inside double quotes (that's
    code). Single-quoted text is programs for awk, sed and jq, not commands."""
    lines, end = [], None
    for line in text.split("\n"):
        if end is not None:
            end = None if line.strip() == end else end
            continue
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
        if m and "<<<" not in line:
            end = m.group(1)
        # a case arm's pattern: at a line's start, or after "case ... in"
        line = re.sub(r"^\s*\(?[^\s()]+(\|[^\s()]+)*\)(?=\s|$)", " ", line)
        line = re.sub(r"(\bin\s+)\(?[^\s()]+(\|[^\s()]+)*\)(?=\s|$)", r"\1 ", line)
        lines.append(line)
    # an array's words aren't commands: shells=(a b c)
    src = re.sub(r"=\([^)]*\)", "=_quoted_", commands_only("\n".join(lines)))
    # variable names after local and read, not commands (one may be called until)
    return re.sub(r"^(\s*(?:local|declare|readonly|read)\b)[^;&|\n]*", r"\1", src, flags=re.M)


def commands_only(src: str) -> str:
    """src with only what bash runs as commands: a stack of contexts, code and
    double quotes; $( ) inside either is code again. Single quotes, comments,
    arithmetic $(( )) and quoted text are dropped."""
    out: list = []
    stack = [["code", 0]]  # [kind, open parens] per context
    i = 0
    while i < len(src):
        kind, parens = stack[-1]
        c = src[i]
        if c == "\\":
            out.append(" " if kind == "dq" else src[i : i + 2])
            i += 2
            continue
        if src.startswith("$((", i) or (kind == "code" and src.startswith("((", i)):
            depth, i = 0, i + (3 if src[i] == "$" else 2)
            while i < len(src) and not (depth == 0 and src.startswith("))", i)):
                depth += (src[i] == "(") - (src[i] == ")")
                i += 1
            out.append(" ")
            i += 2
            continue
        if src.startswith("$(", i):
            stack.append(["code", 0])
            out.append(" $(")
            i += 2
            continue
        if kind == "dq":
            if c == '"':
                stack.pop()
            i += 1
            continue
        if c == "'":
            j = src.find("'", i + 1)
            i = len(src) if j == -1 else j + 1
            out.append(QUOTED)
            continue
        if c == '"':
            stack.append(["dq", 0])
            out.append(QUOTED)
            i += 1
            continue
        if c == "#" and (i == 0 or src[i - 1] in " \t\n;("):
            j = src.find("\n", i)
            i = len(src) if j == -1 else j
            continue
        if c == "(":
            stack[-1][1] += 1
        elif c == ")":
            if parens == 0 and len(stack) > 1:
                stack.pop()
                out.append(")")
                i += 1
                continue
            stack[-1][1] -= 1
        out.append(c)
        i += 1
    return "".join(out)


def defined(text: str) -> set:
    return set(re.findall(r"^\s*([A-Za-z_][\w-]*)\(\)\s*\{", text, re.M))


def called(text: str) -> set:
    """The first word of each command: at a line's start, or after ; & | ( { $( and the keywords."""
    found = set()
    for m in re.finditer(
        r"(?:^|[;&|({`]|\$\(|\b(?:then|do|else|elif|if|while|until|!)\s)\s*([A-Za-z_][\w.-]*)(?=[\s;)|&]|$)", text, re.M
    ):
        word = m.group(1)
        rest = text[m.end() : m.end() + 1]
        if rest == "=" or re.match(rf"{re.escape(word)}\+?=", text[m.start(1) : m.start(1) + len(word) + 2]):
            continue  # an assignment
        found.add(word)
    return found - KEYWORDS


def builtins() -> set:
    out = subprocess.run(["/bin/bash", "-c", "compgen -b; compgen -k"], capture_output=True, text=True).stdout
    return set(out.split())


@pytest.mark.parametrize("script", SCRIPTS)
def test_every_command_exists(script):
    text = code(read(script))
    known = defined(read(script)) | builtins() | OPTIONAL
    if script in SOURCED:
        known |= defined(read(SOURCED[script]))
    missing = sorted(w for w in called(text) - known if not shutil.which(w) and not re.fullmatch(r"[A-Z_]+", w))
    assert missing == [], f"{script} runs commands that don't exist: {missing}"


def test_it_catches_a_missing_one():
    text = code('cmd_up() {\n    stop_apps\n    ask up "$1" || return 1\n}\nstop_apps() { :; }\n')
    assert sorted(called(text) - defined(text) - builtins()) == ["ask"]


@pytest.mark.parametrize("script", SCRIPTS)
def test_parses_in_macos_bash(script):
    """bash -n under /bin/bash (3.2): what runs the #!/bin/bash scripts."""
    run = subprocess.run(["/bin/bash", "-n", os.path.join(REPO, script)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_sources_found():
    assert set(SOURCED) == {"install.sh", "scripts/nord.sh", "scripts/qr.sh"}


def test_the_python_scripts_run_their_own_wgtun(tmp_path):
    """Not a wgtun/ in the current folder (another checkout, say), which python3 -m would take first."""
    (tmp_path / "wgtun").mkdir()
    for name in ("__init__.py", "check.py", "forinstall.py"):
        (tmp_path / "wgtun" / name).write_text('raise SystemExit("the wrong wgtun")\n')
    for cmd in (["check.sh", "-h"], ["_python.sh", "forinstall", "device-name", "ok"]):
        out = subprocess.run([os.path.join(REPO, "scripts", cmd[0]), *cmd[1:]], cwd=tmp_path,
                             capture_output=True, text=True)
        assert out.returncode == 0 and "wrong wgtun" not in out.stdout + out.stderr, (cmd, out)


@pytest.mark.skipif(not shutil.which("jq"), reason="nord.sh needs jq before it picks")
def test_nord_offers_only_the_servers_wireguard_tools_lists(tmp_path):
    """A server folder counts once wireguard-tools lists it (its login file), as
    wgt-ctl's own list does; a removed server's backups don't bring it back. Both
    runs stop before Nord's API."""
    servers = tmp_path / "fleet" / "servers"
    (servers / "listed").mkdir(parents=True)
    (servers / "listed" / "login").write_text("root@h\n")
    (servers / "removed" / "backups").mkdir(parents=True)

    def nord(*args):
        env = dict(os.environ, WG_CONFIG_HOME=str(tmp_path))
        return subprocess.run(["bash", os.path.join(REPO, "scripts", "nord.sh"), *args], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)

    r = nord("server", "removed", "us")
    assert r.returncode != 0 and "no server 'removed'" in r.stderr
    (servers / "listed" / "login").unlink()
    r = nord("server", "listed", "us")
    assert r.returncode != 0 and "wireguard-tools lists" in r.stderr


# The same examples as wireguard-tools' tests/test_tunnels_store.py pins for its home.root().
@pytest.mark.parametrize("home", ["~/elsewhere", "wg-tunnels", "./x"])
def test_a_store_that_isnt_absolute_is_refused_everywhere(tmp_path, monkeypatch, home):
    """M3 (review 1795904321): WG_CONFIG_HOME as written, absolute only, in store.root(),
    _lib.sh (qr.sh, nord.sh, install.sh) and tunnel.sh, as wireguard-tools' home.root()
    refuses it: the same examples there."""
    from wgtun import store
    monkeypatch.setenv("WG_CONFIG_HOME", home)
    with pytest.raises(store.Error, match="must be an absolute path"):
        store.root()
    env = dict(os.environ, WG_CONFIG_HOME=home)
    for script in ("scripts/qr.sh", "scripts/tunnel.sh"):
        r = subprocess.run(["bash", os.path.join(REPO, script), "help"], env=env, cwd=tmp_path,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 1 and "must be an absolute path" in r.stderr, (script, r.stderr)
    assert not list(tmp_path.iterdir())          # nothing made under the cwd


def test_an_absolute_store_is_taken_as_written(tmp_path, monkeypatch):
    from wgtun import store
    monkeypatch.setenv("WG_CONFIG_HOME", str(tmp_path / "s"))
    assert store.root() == str(tmp_path / "s")
    monkeypatch.delenv("WG_CONFIG_HOME")
    assert store.root() == os.path.expanduser("~/wg-tunnels")


NORD_KEY = "cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA="      # the account's NordLynx key, as Nord gives it
NORD_COUNTRIES = [{"id": 228, "code": "US", "name": "United States",
                   "cities": [{"id": 11, "name": "New York"}, {"id": 12, "name": "Newark"},
                              {"id": 13, "name": "Москва"}]}]


def nord_world(tmp_path):
    """A store with one server wireguard-tools lists (bossk), a token, and a stand-in curl
    for Nord's API: countries, one recommended server per city (its host from the
    HOST_<city id> file, so a test can move it), and the account's key. The curl logs its
    arguments, one call a line."""
    import json
    store = tmp_path / "store"
    (store / "fleet" / "servers" / "bossk").mkdir(parents=True)
    (store / "fleet" / "servers" / "bossk" / "login").write_text("root@h\n")
    (store / "devices").mkdir()
    (store / ".nord-token").write_text("tok-SECRET-123\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "countries.json").write_text(json.dumps(NORD_COUNTRIES))
    tech = {"identifier": "wireguard_udp",
            "metadata": [{"name": "public_key", "value": "PUB" + "A" * 40 + "="}]}      # 44: WireGuard's shape
    rec = {"hostname": "@HOST@", "station": "192.0.2.@ID@",
           "locations": [{"country": {"city": {"name": "C@ID@"}}}], "technologies": [tech]}
    (tmp_path / "rec.json").write_text(json.dumps([rec]))
    (tmp_path / "cred.json").write_text(json.dumps({"nordlynx_private_key": NORD_KEY}))
    curl = bin_ / "curl"
    curl.write_text(f"""#!/bin/bash
echo "$*" >> {tmp_path}/curl.log
url="${{@: -1}}"
case "$url" in
  */servers/countries) cat {tmp_path}/countries.json ;;
  *servers/recommendations*)
    id=$(sed -n 's/.*country_city_id[^=]*=\\([0-9]*\\).*/\\1/p' <<< "$url")
    id=${{id:-1}}                                   # the whole country: a city of its own
    host=$(cat {tmp_path}/HOST_$id 2>/dev/null || echo us$id.nordvpn.com)
    sed "s/@HOST@/$host/; s/@ID@/$id/g" {tmp_path}/rec.json ;;
  */users/services/credentials) cat {tmp_path}/cred.json ;;
  *) exit 22 ;;
esac
""")
    curl.chmod(0o755)
    env = dict(os.environ, WG_CONFIG_HOME=str(store), PATH=f"{bin_}:{os.environ['PATH']}")

    def nord(*args):
        return subprocess.run(["bash", os.path.join(REPO, "scripts", "nord.sh"), *args], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return store / "fleet" / "servers" / "bossk" / "carriers", nord


def jump_line(path):
    return next(line for line in path.read_text().splitlines() if line.startswith("# jump: "))


@pytest.mark.skipif(not shutil.which("jq"), reason="nord.sh needs jq")
def test_nord_keeps_a_servers_jump_code_and_label_when_run_again(tmp_path):
    """M2 (review 1795904321): the code is the jump's identity on the server (px-<code>).
    A rerun refreshes the Nord server but keeps the file's code, even once the file that
    made it take a digit is gone, and its place, as made or edited by hand; an earlier
    "<place> (Nord <server>)" label is made again in today's form (code, provider, place)."""
    carriers, nord = nord_world(tmp_path)
    r = nord("server", "bossk", "us", "new york")
    assert r.returncode == 0, r.stderr
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    newark = carriers / "nord.us.newark.conf"
    assert jump_line(carriers / "nord.us.new-york.conf").startswith("# jump: new-us ")
    assert jump_line(newark) == "# jump: ne2-us Nord C12, United States"
    assert "# nord: us12.nordvpn.com, C12, United States" in newark.read_text()

    (carriers / "nord.us.new-york.conf").unlink()
    (tmp_path / "HOST_12").write_text("us99.nordvpn.com")          # Nord moves Newark to another server
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    assert jump_line(newark) == "# jump: ne2-us Nord C12, United States"   # code and place kept
    assert "# nord: us99.nordvpn.com, " in newark.read_text()             # the server redone

    newark.write_text(newark.read_text().replace(jump_line(newark), "# jump: ne2-us Nord My Newark"))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    assert jump_line(newark) == "# jump: ne2-us Nord My Newark"

    newark.write_text(newark.read_text().replace(jump_line(newark), "# jump: ne2-us C12, United States (Nord us12)"))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    assert jump_line(newark) == "# jump: ne2-us Nord C12, United States"   # an earlier label, made again

    newark.write_text(newark.read_text().replace(jump_line(newark), "# jump: ne2-us My Newark"))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    assert jump_line(newark) == "# jump: ne2-us Nord My Newark"   # an earlier hand edit: the place, whole
    log = (tmp_path / "curl.log").read_text()
    assert "tok-SECRET-123" not in log and "--config" in log        # the token never on curl's command line


@pytest.mark.skipif(not shutil.which("jq"), reason="nord.sh needs jq")
def test_nord_names_a_city_with_no_latin_letters_by_its_id(tmp_path):
    """M2: a city name with no a-z gets a file named by its Nord id, and nd codes."""
    carriers, nord = nord_world(tmp_path)
    assert nord("server", "bossk", "us").returncode == 0
    r = nord("server", "bossk", "us", "Москва")
    assert r.returncode == 0, r.stderr
    assert jump_line(carriers / "nord.us.conf").startswith("# jump: nd-us ")
    assert jump_line(carriers / "nord.us.c13.conf").startswith("# jump: nd2-us ")


@pytest.mark.skipif(not shutil.which("jq"), reason="nord.sh needs jq")
def test_nord_keeps_what_the_api_says_to_one_line_and_its_shapes(tmp_path):
    """L2 (review 1795904321): a line break in a name from Nord's API would add lines of its
    own to a file jump-add pushes to servers; it's flattened. An address or key that isn't
    one stops, and nothing is written."""
    import json
    carriers, nord = nord_world(tmp_path)
    rec_path = tmp_path / "rec.json"
    rec = json.loads(rec_path.read_text())
    rec[0]["locations"][0]["country"]["city"]["name"] = "Evil\n[Peer]\nEndpoint = 6.6.6.6:1"
    rec_path.write_text(json.dumps(rec))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 0, r.stderr
    text = (carriers / "nord.us.newark.conf").read_text()
    assert text.splitlines().count("[Peer]") == 1 and "6.6.6.6" in jump_line(carriers / "nord.us.newark.conf")
    assert len([x for x in text.splitlines() if x.startswith("Endpoint")]) == 1
    for field, bad in (("station", "192.0.2.1\nPostUp = id"), ("station", "not-an-ip")):
        rec[0][field] = bad
        rec_path.write_text(json.dumps(rec))
        (carriers / "nord.us.newark.conf").unlink(missing_ok=True)
        r = nord("server", "bossk", "us", "newark")
        assert r.returncode == 1 and "an address I can't use" in r.stderr, r.stderr
        assert not (carriers / "nord.us.newark.conf").exists()
    rec[0]["station"] = "192.0.2.12"
    rec[0]["technologies"][0]["metadata"][0]["value"] = "short="
    rec_path.write_text(json.dumps(rec))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 1 and "isn't WireGuard's" in r.stderr


@pytest.mark.skipif(not shutil.which("jq"), reason="nord.sh needs jq")
@pytest.mark.parametrize("key", ["c2hvcnQ=", NORD_KEY + "\n[Peer]\nEndpoint = 6.6.6.6:1"])
def test_nord_refuses_a_private_key_that_isnt_wireguards(tmp_path, key):
    """L2 rework (response 1795905152): the account's NordLynx key is written into the file
    whole, so it's checked as the server's is: a short one, or one with a line break, stops,
    nothing is written, and the key isn't echoed."""
    import json
    carriers, nord = nord_world(tmp_path)
    (tmp_path / "cred.json").write_text(json.dumps({"nordlynx_private_key": key}))
    r = nord("server", "bossk", "us", "newark")
    assert r.returncode == 1 and "isn't WireGuard's shape" in r.stderr, r.stderr
    assert not (carriers / "nord.us.newark.conf").exists()
    assert key.split("\n")[0] not in r.stderr and "6.6.6.6" not in r.stderr


# wireguard-tools' tests/test_core.py test_exit_codes examples, plus its reserved words
# (host, warp; all, which an existing jump keeps but a new one can't take: new_exit_code).
@pytest.mark.parametrize("code,ok", [
    ("par-fr", True), ("nyc", True), ("ab", True), ("a", False), ("par-fra", False),
    ("par-", False), ("1ab", False), ("warp", False), ("Par", False), ("pa_r", False),
    ("host", False), ("all", False), ("ne2-us", True),
])
def test_nord_jump_codes_are_the_ones_wgt_ctl_takes(code, ok):
    """L4 (review 1795904321): nord.sh's valid_code is wireguard-tools' new_exit_code."""
    with open(os.path.join(REPO, "scripts", "nord.sh"), encoding="utf-8") as f:
        m = re.search(r"^valid_code\(\) \{\n.*?^\}$", f.read(), re.M | re.S)
    assert m, "valid_code is gone from nord.sh"
    r = subprocess.run(["bash", "-c", m.group(0) + '\nvalid_code "$1"', "-", code], capture_output=True)
    assert (r.returncode == 0) is ok
