#!/bin/bash
# nord.sh — make a NordVPN (NordLynx) WireGuard config for a device or server.
#
# Usage:
#   nord.sh                                    asks for everything
#   nord.sh device <device> carrier|config <country> [<city>]
#   nord.sh server <server> <country> [<city>]
#
# <country> is a code or a name (us, ca, "United States"). <city> is one of
# Nord's cities in it (honolulu, "new york"), or any (the default: Nord's pick
# in the whole country). Nord has cities, not states or regions. Anything left
# out is asked for: after the country, a numbered list of its cities.
#
# Writes one file per holder and place (nord.<cc> for any city in the
# country, nord.<cc>.<city> for one city):
#   device, carrier   devices/<device>/carriers/nord.<cc>[.<city>].conf: the sweep
#                     turns it into warped.nord.<cc>[.<city>].<device> (Nord carries WARP)
#   device, config    devices/<device>/config/nord.<cc>[.<city>].conf: a plain full
#                     tunnel, Nord as the exit
#   server            fleet/servers/<server>/carriers/nord.<cc>[.<city>].conf: an exit for
#                     wireguard-tools (wgt-ctl <server> jump-add), with a "# jump:
#                     <code> Nord <city, country>" line (code, provider, place:
#                     wireguard-tools shows "<city, country> (Nord)"). The code is
#                     nd-<cc>, or for a city its first letters and the country
#                     (hon-us), the way wgt-ctl names jumps.
# A device can have both a carrier and a config for one place.
#
# Running it again for the same holder and place regenerates that file. It
# keeps its Nord server while that one is still among Nord's recommended ones
# for the country and no other file uses it. A server's file keeps its jump code
# (the jump's identity there) and its place, as made or edited by hand (an earlier
# "<place> (Nord <server>)" label is made again; another earlier label is kept whole as the place). Only files with a "# source: nord"
# line are ever regenerated; any other file of that name is left alone.
#
# One Nord server per file: Nord gives one WireGuard key per account, so every
# Nord config shares it. The same key on two Nord servers at once works; twice
# on one server, both break. So a server another Nord file (any holder, any
# device's carrier or config) already uses is skipped for the next recommended
# one.
#
# The access token comes from $WG_CONFIG_HOME/.nord-token (Nord account >
# NordVPN > Manual setup > access token), never from an argument.
# Needs curl and jq.

set -o pipefail
umask 077
SELF=$(readlink -f "$0"); . "$(dirname "$SELF")/_lib.sh"

TOKEN_FILE="$WG_CONFIG_HOME/.nord-token"
SERVERS="$WG_CONFIG_HOME/fleet/servers"         # wireguard-tools' servers (its wgt/ctl/home.py)
API=https://api.nordvpn.com/v1
PORT=51820
ADDRESS=10.5.0.2/32                         # NordLynx gives every client this
DNS="103.86.96.100, 103.86.99.100"          # Nord's resolvers
POOL=50                                     # recommended servers to choose from

case "$1" in -h|--help) usage; exit 0 ;; esac
USAGE_DEVICE="nord.sh device <device> carrier|config <country> [<city>]"
USAGE_SERVER="nord.sh server <server> <country> [<city>]"
[ $# -le 5 ] || usage_error "$USAGE_DEVICE, or $USAGE_SERVER"
command -v jq >/dev/null || die "jq missing (brew install jq)"
command -v curl >/dev/null || die "curl missing"

# api <path> [curl args]: Nord's JSON
api() {
    local path="$1"
    shift
    curl -fsS --max-time 20 "$@" "$API/$path" || die "Nord's API didn't answer ($API/${path%%\?*})"
}

# endpoint_ip <conf>: the Endpoint's host. Only ever of a file nord.sh wrote
# (one exact "Endpoint = ip:port" line), so not wgtun's full reading of a config
endpoint_ip() {
    awk -F'[[:space:]]*=[[:space:]]*' 'tolower($0) ~ /^[[:space:]]*endpoint[[:space:]]*=/ {print $2; exit}' "$1" \
        | sed 's/:[0-9]*$//'
}

is_nord() { grep -q '^# source: nord' "$1"; }

shopt -s nullglob

# 1. The holder: a device or a server
kind=$(pick "device or server" "$1" device server) || exit 1
# A server is one wireguard-tools lists: its folder has a login file.
if [ "$kind" = server ]; then base="$SERVERS"; else base="$DEVICES"; fi
names=()
while read -r n; do
    if [ "$kind" = device ] || [ -f "$base/$n/login" ]; then names+=("$n"); fi
done < <(folders "$base" | LC_ALL=C sort -f)    # name order, case ignored, as wgt-ctl list
if [ ${#names[@]} -eq 0 ]; then
    [ "$kind" = server ] || die "no devices in $base"
    die "no servers that wireguard-tools lists (wgt-ctl init adds one)"
fi
[ -n "$2" ] || [ ! -t 0 ] || echo "$([ "$kind" = server ] && echo Servers || echo Devices):" >&2
holder=$(pick "$kind" "$2" "${names[@]}") || exit 1

# 2. Carrier or config (a server's Nord file is always an exit: carriers/)
if [ "$kind" = server ]; then
    role=carrier country_arg="$3" city_arg="$4"
    [ $# -le 4 ] || usage_error "$USAGE_SERVER"
else
    [ -n "$3" ] || [ ! -t 0 ] || echo "carrier: carries WARP (warped.nord.<cc>.$holder); config: a plain tunnel, Nord as the exit" >&2
    role=$(pick "kind of tunnel" "$3" carrier config) || exit 1
    country_arg="$4" city_arg="$5"
fi

# 3. The country
[ -f "$TOKEN_FILE" ] || die "no $TOKEN_FILE (Nord account > NordVPN > Manual setup > access token; one line)"
chmod 600 "$TOKEN_FILE"
if [ -z "$country_arg" ]; then
    [ -t 0 ] || die "which country? (no terminal to ask in)"
    read -rp "Country (a code or a name, e.g. us, Canada): " country_arg
    [ -n "$country_arg" ] || die "no country"
fi
countries=$(api servers/countries) || exit 1
country=$(jq -c --arg q "$country_arg" '
    ($q | ascii_downcase) as $q
    | [.[] | select((.code | ascii_downcase) == $q or (.name | ascii_downcase) == $q)][0] // empty' <<< "$countries")
if [ -z "$country" ]; then
    near=$(jq -r --arg q "$country_arg" '
        ($q | ascii_downcase) as $q
        | [.[] | select(.name | ascii_downcase | contains($q)) | "\(.code | ascii_downcase) (\(.name))"] | join(", ")' <<< "$countries")
    die "no Nord country '${country_arg}'${near:+; did you mean: $near}"
fi
IFS=$'\t' read -r cid cc cname < <(jq -r '[.id, (.code | ascii_downcase), .name] | @tsv' <<< "$country")
# What Nord's API says goes into lines of a file wgt-ctl pushes to servers: one line each,
# and the shapes a config needs (a line break in one would add lines of its own).
one_line() { tr '\n\r\t' '   ' | tr -d '\000-\037\177' | sed -E 's/  +/ /g; s/^ //; s/ $//'; }
cname=$(one_line <<< "$cname")
[[ "$cid" =~ ^[0-9]+$ ]] && [[ "$cc" =~ ^[a-z]{2}$ ]] || die "Nord's API gave a country I can't use (id '$cid', code '$cc')"

# 4. The city: any (Nord's pick in the whole country), or one of Nord's
cities=()
while IFS= read -r n; do cities+=("$n"); done < <(jq -r '.cities[]?.name' <<< "$country")
if [ -n "$city_arg" ]; then
    typed="$city_arg"
    # Any case, as typed
    city_arg=$(jq -r --arg q "$city_arg" '($q | ascii_downcase) as $q
        | if $q == "any" then "any" else ([.cities[]? | select(.name | ascii_downcase == $q) | .name][0] // empty) end' <<< "$country")
    [ -n "$city_arg" ] || die "no Nord city '$typed' in $cname; its cities: $(printf '%s, ' "${cities[@]}" | sed 's/, $//')"
elif [ ${#cities[@]} -gt 1 ] && [ -t 0 ]; then
    echo "Cities in $cname (any = Nord's pick in the whole country):" >&2
    city_arg=$(PICK_DEFAULT=1 pick city "" any "${cities[@]}") || exit 1
fi
want_city=""; [ -n "$city_arg" ] && [ "$city_arg" != any ] && want_city="$city_arg"

# 5. The file, and the Nord servers other files already use
dir="$base/$holder/config"; [ "$role" = carrier ] && dir="$base/$holder/carriers"
name="nord.$cc"
filter="filters\[country_id\]=$cid"
if [ -n "$want_city" ]; then
    city_id=$(jq -r --arg c "$want_city" '[.cities[] | select(.name == $c) | .id][0]' <<< "$country")
    slug=$(tr '[:upper:]' '[:lower:]' <<< "$want_city" | sed -E 's/[^a-z0-9]+/-/g; s/^-|-$//g')
    # A name with no a-z or 0-9 at all (another script's letters) would leave "nord.<cc>.":
    # the city's Nord id instead, which is as stable as its name.
    [ -n "$slug" ] || slug="c$city_id"
    name+=".$slug"
    filter="filters\[country_city_id\]=$city_id"
fi
out="$dir/$name.conf"
current=""
if [ -f "$out" ]; then
    is_nord "$out" || die "$out has no \"# source: nord\" line: not replacing a file nord.sh didn't write"
    current=$(endpoint_ip "$out")
fi
# A device's carrier is also in its config/ as the sweep's warped copy, which
# keeps this file's source line: that's this file, not another holder (found
# by that line, not by rebuilding the sweep's name for it)
source_line="# source: nord $cc${want_city:+ $slug}"
taken=" "
for f in "$DEVICES"/*/{carriers,config}/*.conf "$SERVERS"/*/carriers/*.conf; do
    [ "$f" = "$out" ] && continue
    [ "$kind/$role" = device/carrier ] && [ "${f%/*}" = "$base/$holder/config" ] && is_warped "${f##*/}" \
        && grep -qxF "$source_line" "$f" && continue
    is_nord "$f" && taken+="$(endpoint_ip "$f") "
done

# 6. A Nord server: the current one if it's still recommended and free, else
# the first free recommendation
recs=$(api "servers/recommendations?filters\[servers_technologies\]\[identifier\]=wireguard_udp&$filter&limit=$POOL" \
    | jq -c '.[] | {host: .hostname, ip: .station,
                   city: (.locations[0].country.city.name // ""),
                   pub: ([.technologies[] | select(.identifier == "wireguard_udp") | .metadata[]? | select(.name == "public_key") | .value][0] // "")}
             | select(.pub != "")') || exit 1
where="${want_city:+$want_city, }$cname"
[ -n "$recs" ] || die "Nord recommends no WireGuard servers in $where"
server=""
if [ -n "$current" ]; then
    case "$taken" in *" $current "*) ;; *) server=$(jq -c --arg ip "$current" 'select(.ip == $ip)' <<< "$recs" | head -1) ;; esac
fi
kept=${server:+1}
if [ -z "$server" ]; then
    while read -r s; do
        case "$taken" in *" $(jq -r .ip <<< "$s") "*) continue ;; esac
        server="$s"; break
    done <<< "$recs"
fi
[ -n "$server" ] || die "all $(wc -l <<< "$recs" | tr -d ' ') servers Nord recommends in $where are used by other Nord files"
host=$(jq -r .host <<< "$server")
ip=$(jq -r .ip <<< "$server")
pub=$(jq -r .pub <<< "$server")
[[ "$host" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$ ]] || die "Nord's API gave a server name I can't use: '$host'"
[[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "Nord's API gave $host an address I can't use: '$ip'"
# wg_key <text>: a WireGuard key's shape (32 bytes in base64: 43 characters and "=")
wg_key() { [[ "$1" =~ ^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$ ]]; }
wg_key "$pub" || die "Nord's API gave $host a key that isn't WireGuard's: '$pub'"
short="${host%%.*}"
city=$(jq -r .city <<< "$server" | one_line)
place="${city:+$city, }$cname"

# 7. A server's jump code: nd-<cc>, or for a city its first three letters and
# the country (hon-us), as wgt-ctl names jumps; 2-6 characters. One another
# file on that server already has gets a digit instead of its third letter.
# The code is the jump's identity on the server (px-<code>): a file that already has
# one keeps it, and its place, whatever the other files hold now (a rerun refreshes
# the Nord server, it doesn't rename the jump). Only a new file gets a code made.
# valid_code: wireguard-tools' new_exit_code (wgt/store.py: valid_exit_code, and not all):
# what a jump nord.sh writes may be called. Pinned to its examples in tests/test_shell.py.
valid_code() {
    [[ "$1" =~ ^[a-z][a-z0-9-]{0,4}[a-z0-9]$ ]] || return 1
    case "$1" in host|warp|all) return 1 ;; esac
}
if [ "$kind" = server ]; then
    codes=" "
    for f in "$dir"/*.conf; do
        [ "$f" = "$out" ] && continue
        codes+="$(sed -n 's/^# jump: \([^ ]*\) .*/\1/p' "$f" | head -1) "
    done
    code="" jplace=""
    if [ -f "$out" ]; then
        code=$(sed -n 's/^# jump: \([^ ]*\) .*/\1/p' "$out" | head -1)
        rest=$(sed -n 's/^# jump: [^ ]* \(.*\)$/\1/p' "$out" | head -1)
        # "Nord <place>": the place kept. An earlier label as made ("<place> (Nord <server>)")
        # is made again; any other earlier one (edited by hand: "My Newark") is the place, whole.
        case "$rest" in
            *" (Nord "*")") ;;
            "Nord "*) jplace="${rest#Nord }" ;;
            *) jplace="$rest" ;;
        esac
        valid_code "$code" || code="" jplace=""
    fi
    if [ -z "$code" ]; then
        letters=$(tr '[:upper:]' '[:lower:]' <<< "$want_city" | tr -cd 'a-z')   # the city's own letters
        # A city whose name has no a-z letters (a slug of other scripts) is named as the
        # country's are: nd, nd2 ... (an empty base would make "-us", no code at all).
        [ -n "$want_city" ] && [ -n "$letters" ] || letters=nd
        code="${letters:0:3}-$cc"
        [ -n "$want_city" ] && [ "$letters" != nd ] || code="nd-$cc"
        for i in 2 3 4 5 6 7 8 9; do
            case "$codes" in *" $code "*) code="${letters:0:2}$i-$cc" ;; *) break ;; esac
        done
    fi
    valid_code "$code" || die "jump code '$code' isn't one wgt-ctl takes (2-6 of a-z0-9 -, a letter first)"
    case "$codes" in *" $code "*) die "jump code $code is already used by another file in $dir" ;; esac
fi

# 8. The key: one per Nord account, the same in every Nord config. The token
# goes to curl as a config file (a pipe), never as an argument: any user on
# the Mac can read another's arguments in ps.
key=$(api users/services/credentials --config <(printf 'user = "token:%s"\n' "$(tr -d ' \t\r\n"' < "$TOKEN_FILE")") \
    | jq -r '.nordlynx_private_key // empty') || exit 1      # api said why
[ -n "$key" ] || die "no NordLynx key (is the token in $TOKEN_FILE still valid?)"
# The private key is checked like the server's: it's written into the file whole. Never
# echoed: a bad one is only said to be bad.
wg_key "$key" || die "Nord's API gave a NordLynx key that isn't WireGuard's shape (not written)"

# 9. Write it (only if it changed)
mkdir -p "$dir" && chmod 700 "$dir" || die "can't create $dir"
tmp=$(mktemp "$dir/.nord.XXXXXX") || die "mktemp failed in $dir"
trap 'rm -f "$tmp"' EXIT
{
    # code, provider (one word, as wgt-ctl's jump-add reads it), place: the file's own
    # if it has one, else the place now. The Nord server is in the "# nord:" line.
    if [ "$kind" = server ]; then
        echo "# jump: $code Nord ${jplace:-$place}"
    fi
    echo "$source_line"
    echo "# nord: $host, $place"
    echo "[Interface]"
    echo "PrivateKey = $key"
    echo "Address = $ADDRESS"
    echo "DNS = $DNS"
    echo
    echo "[Peer]"
    echo "PublicKey = $pub"
    echo "AllowedIPs = 0.0.0.0/0, ::/0"
    echo "Endpoint = $ip:$PORT"
    echo "PersistentKeepalive = 25"
} > "$tmp"
chmod 600 "$tmp"
if [ -f "$out" ] && cmp -s "$tmp" "$out"; then
    state=unchanged
else
    state=new; [ -f "$out" ] && state=updated
    mv -f "$tmp" "$out" || die "can't write $out"
fi
note=""
[ -n "$current" ] && [ -z "$kept" ] && note=" (was on $current: no longer recommended, or another Nord file uses it)"
echo "$out: $state, $host, $place$note"

echo
this="$HERE/tunnel.sh import (this Mac"; [ "$holder" = "$MAC" ] || this=""
case "$kind/$role" in
    server/*)       echo "Next: wgt-ctl $holder jump-add   (adds it to $holder as jump $code)" ;;
    device/carrier) echo "Next: ${this:+$this; it sweeps carriers/ first) or }$HERE/singbox.sh build $holder" ;;
    device/config)  echo "Next: ${this:+$this), }$HERE/singbox.sh build $holder, or $HERE/qr.sh $holder $name" ;;
esac
