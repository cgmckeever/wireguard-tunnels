#!/bin/bash
# SwiftBar plugin — VPN lock in the menu bar (refreshes every 5 seconds).
# One icon per state, from the daemon's own status (nothing is guessed):
#   lock, green               up (wg-tunnels daemon, or a WireGuard app tunnel)
#   lock turning, yellow      connecting, or reconnecting a silent exit
#   lock with !, orange       blocked: wanted, not up, the kill switch holds traffic
#   open lock, red            failed: a split tunnel that isn't up (no kill switch)
#   pause, blue               paused: down with no kill switch until a set time
#   open lock, grey           no VPN
#   triangle, red             the daemon isn't answering
# Reads what tunnel.sh's daemon writes in /var/run/wg-tunnels/ (status,
# current, progress) and its tunnels.tsv.
# The menu switches tunnels in the background: sudo asks with a dialog
# (askpass.sh) and a notification says how it went.
#
# Installed as a symlink into SwiftBar's plugin folder (install.sh --swiftbar);
# the scripts are wherever the link points (scripts/swiftbar/..).

SELF="${SWIFTBAR_PLUGIN_PATH:-$0}"
SCRIPTS="$(cd "$(dirname "$(readlink -f "$SELF")")/.." && pwd)"
TUNNEL="$SCRIPTS/tunnel.sh"
STATUS=/var/run/wg-tunnels/status
TSV=/var/db/wg-tunnels/tunnels.tsv              # tunnel.sh's $ETC/tunnels.tsv
INSTALLED=/Library/PrivilegedHelperTools/wg-tunnels   # tunnel.sh's $INSTALLED

st() { awk -v k="$1" '$1 == k {$1 = ""; sub(/^ /, ""); print; exit}' "$STATUS" 2>/dev/null; }
# kv <text> <key>: the value of a key=value line (Cloudflare's trace)
kv() { awk -F= -v k="$2" '$1 == k {print $2; exit}' <<< "$1"; }
# app_tunnels: WireGuard app tunnels that are connected, comma-separated
app_tunnels() {
    scutil --nc list | sed -nE \
        's/.*\((Connected)\)[[:space:]]+[0-9A-F-]{36} VPN \(com\.wireguard\.macos\) "([^"]+)".*/\2/p' | paste -sd, -
}
# tunnels_in warped|other: "<name>\t<kind>" for each tunnel in tunnels.tsv in
# that group, in its order (as tunnel.sh's load_tunnels splits them)
tunnels_in() { awk -F'\t' -v g="$1" '($3 == "warped") == (g == "warped") {print $1 "\t" $3}' "$TSV" 2>/dev/null; }

# A stale status file means the daemon isn't running: trust nothing in it
fresh=""
upd=$(st updated)
[ -n "$upd" ] && [ $(( $(date +%s) - upd )) -le 15 ] && fresh=1
# daemon_silent <app tunnels>: no word from the daemon, and no WireGuard app
# tunnel up either (the icon and the Status popup say it the same way)
daemon_silent() { [ -z "$fresh" ] && [ -z "$1" ]; }

# Uptime: the daemon writes current once, when a tunnel is up (a reconnect or
# a watchdog restart starts the clock again)
uptime_of() {
    local t; t=$(stat -f %m "$(dirname "$STATUS")/current" 2>/dev/null) || return
    awk -v s=$(( $(date +%s) - t )) 'BEGIN { d = int(s / 86400); h = int(s % 86400 / 3600); m = int(s % 3600 / 60)
        if (d) printf "%dd %dh %dm", d, h, m; else if (h) printf "%dh %dm", h, m; else printf "%dm %ds", m, s % 60 }'
}

notify() {
    osascript - "$1" "$2" <<'OSA' >/dev/null
on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run
OSA
}

# Menu actions: tunnel up/down/breakglass with no terminal
if [ "$1" = run ]; then
    shift
    export SUDO_ASKPASS="$SCRIPTS/askpass.sh"
    # reconnect <name>: the same tunnel again; the daemon takes it down and up
    if [ "$1" = reconnect ]; then
        out=$("$TUNNEL" up "$2" < /dev/null 2>&1); rc=$?
    else
        out=$("$TUNNEL" "$@" < /dev/null 2>&1); rc=$?
    fi
    case "$1" in
        reconnect) what="Reconnect $2" ;;
        pause) what="Pause for $2 min" ;;
        resume) what="Resume" ;;
        diag) what="Diagnostics" ;;
        up)   what="Switch to $2" ;;
        down) what="VPN off" ;;
        rotate-warp) what="New WARP keys" ;;
        update) what="Daemon update" ;;
        breakglass) what="Breakglass" ;;
        *)    what="$1" ;;
    esac
    if [ "$rc" -eq 0 ] && [ "$1" = update ] && grep -q "up to date" <<< "$out"; then
        notify "VPN" "Daemon: already up to date"
    elif [ "$rc" -eq 0 ] && [ "$1" = diag ]; then
        f=$(tail -1 <<< "$out")
        notify "VPN" "Diagnostics saved, keys removed: $(basename "$f")"
        open -R "$f"
    elif [ "$rc" -eq 0 ]; then
        notify "VPN" "${what}: done"
    else
        # The line that says why, or else the last thing it printed
        why=$(grep -E 'fail:|failed|rotate-warp:|update:|refuses|On Demand|No |Not |sorry|incorrect|password' <<< "$out" | tail -1 | sed 's/^ *//')
        [ -n "$why" ] || why=$(grep . <<< "$out" | tail -1 | sed 's/^ *//')
        notify "VPN" "${what}: failed — ${why}"
    fi
    exit 0
fi

# Menu "Status": an alert with what matters, no Terminal
if [ "$1" = popup ]; then
    trace=$(curl -s --max-time 6 https://www.cloudflare.com/cdn-cgi/trace)
    name="" pstate="" pname="" puntil=""
    if [ -n "$fresh" ]; then
        name=$(st name)
        read -r pstate pname puntil <<< "$(st state)"
    fi
    apps=$(app_tunnels)
    icons=/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources
    icon="$icons/LockedIcon.icns"
    if daemon_silent "$apps"; then
        title="The daemon isn't answering (tunnel.sh status, or tunnel.sh log)"; icon="$icons/AlertStopIcon.icns"
    elif [ "$pstate" = paused ]; then title="Paused: ${pname}, back at $(date -r "${puntil:-0}" +%H:%M)"; icon="$icons/UnlockedIcon.icns"
    elif [ "$pstate" = connecting ]; then title="Connecting: ${pname}"
    elif [ "$pstate" = reconnecting ]; then title="Reconnecting: ${name} (its exit went silent)"
    elif [ -n "$name" ]; then title="VPN on: ${name}"
    elif [ -n "$apps" ]; then title="VPN on (WireGuard app): ${apps//,/, }"
    elif [ "$pstate" = failed ]; then title="${pname} not up (split tunnel: traffic goes out normally)"; icon="$icons/UnlockedIcon.icns"
    elif [ "$pstate" = blocked ]; then title="VPN wanted but not up — traffic blocked"
    else title="No VPN"; icon="$icons/UnlockedIcon.icns"; fi
    msg=""
    if [ -n "$trace" ]; then
        msg+="Exit: $(kv "$trace" ip)"$'\n'"Location: $(kv "$trace" loc) ($(kv "$trace" colo))"
        msg+="   WARP: $(kv "$trace" warp)"$'\n'
    else
        msg+="Exit: no answer (blocked or offline)"$'\n'
    fi
    if [ -n "$name" ]; then
        msg+=$'\n'"Up: $(uptime_of)"
        msg+=$'\n'"Handshake: $(st iface | awk '{print ($3 == "" ? "never" : $3 "s ago")}')"
        [ -n "$(st warp)" ] && msg+=$'\n'"WARP handshake: $(st warp | awk '{print ($3 == "" ? "never" : $3 "s ago")}')"
        msg+=$'\n'"Kill switch: $(st armed)"
        [ -n "$(st pin)" ] && msg+=$'\n'"Server: $(st pin | awk '{print $1 " via " $2}')"
    fi
    # display dialog, not alert: only a dialog takes a custom icon
    osascript - "$title" "$msg" "$icon" <<'OSA' >/dev/null
on run argv
    display dialog (item 1 of argv) & return & return & (item 2 of argv) ¬
        with title "VPN" with icon (POSIX file (item 3 of argv) as alias) ¬
        buttons {"OK"} default button "OK"
end run
OSA
    exit 0
fi

name="" kind="" want="" armed="" hs="" warp_hs="" state="" sname="" suntil=""
if [ -n "$fresh" ]; then
    name=$(st name)
    kind=$(st kind)
    want=$(st desired | awk '{print $1}')
    armed=$(st armed)
    hs=$(st iface | awk '{print $3}')
    warp_hs=$(st warp | awk '{print $3}')
    read -r state sname suntil <<< "$(st state)"
fi
# The exit interface: WARP when warped, else the tunnel
exit_u=""
if [ -n "$name" ]; then
    exit_u=$(st warp | awk '{print $2}'); [ -n "$exit_u" ] || exit_u=$(st iface | awk '{print $2}')
fi
# The daemon's last word on a request: why a tunnel isn't up, or what it's doing
last_step() { grep -vE '^(req .*|ok|fail)$' "$(dirname "$STATUS")/progress" 2>/dev/null | tail -1; }

# Traffic: the kernel's byte counters for the exit interface (WARP when warped,
# else the tunnel), no root needed. Rates from the last run's sample.
human() {
    awk -v b="$1" 'BEGIN { split("B KB MB GB TB", u); i = 1
        while (b >= 1024 && i < 5) { b /= 1024; i++ }
        printf (i == 1 ? "%d %s" : "%.1f %s"), b, u[i] }'
}
# IP and city lookups (ipinfo.io), in the background so the menu never waits;
# the menu shows the cache.
#   exit: through the tunnel, when it changes and every 10 minutes
#   real: only while no VPN is up (the kill switch blocks it otherwise, as it
#         should). Kept per router (gateway MAC) so after moving networks it
#         says unknown rather than show an old address.
DATA="${SWIFTBAR_PLUGIN_DATA_PATH:-${TMPDIR:-/tmp}/tunnel-status}"
mkdir -p "$DATA" 2>/dev/null
now=$(date +%s)

lookup() {  # lookup <file> <key>: refresh <file> if its key differs or it's 10 minutes old
    local f="$DATA/$1" key="$2" k ts state rest max=600
    read -r k ts state rest 2>/dev/null < "$f"
    [ "$state" = none ] && max=30   # a lookup that got no answer: try again soon
    [ "$k" = "$key" ] && [ $((now - ${ts:-0})) -le "$max" ] && return
    # Mark it pending first so the next refresh doesn't start another
    if [ "$k" = "$key" ]; then echo "$key $now $state $rest" > "$f"; else echo "$key $now pending" > "$f"; fi
    (
        j=$(curl -s -m10 https://ipinfo.io/json)
        v() { sed -nE "s/.*\"$1\": *\"([^\"]*)\".*/\1/p" <<< "$j" | head -1; }
        # Cloudflare's view: warp=on|off, and the data center (colo)
        t=$(curl -s -m10 https://www.cloudflare.com/cdn-cgi/trace)
        ip=$(v ip)
        if [ -n "$ip" ]; then
            place=$(printf '%s, %s, %s' "$(v city)" "$(v region)" "$(v country)" | sed 's/^, //; s/, , /, /')
            w=$(kv "$t" warp); c=$(kv "$t" colo)
            echo "$key $(date +%s) ok ${w:--} ${c:--} $ip $place" > "$f"
        else
            echo "$key $(date +%s) none" > "$f"
        fi
    ) </dev/null >/dev/null 2>&1 &
    disown 2>/dev/null
}

shown() {  # shown <file> <key> <label>: the cached line, if it's for <key>
    local k ts state w c ip place
    read -r k ts state w c ip place 2>/dev/null < "$DATA/$1"
    if [ "$k" != "$2" ]; then echo "$3: unknown (new network since the last check without VPN)"; return; fi
    case "$state" in
        ok)   echo "$3: ${ip} — ${place}" ;;
        none) echo "$3: unknown (no answer at the last check)" ;;
        *)    echo "$3: checking…" ;;
    esac
}

# This network: the router's MAC (its IP alone repeats across networks)
gw=$(netstat -nr -f inet | awk '$1 == "default" && $2 !~ /^link#/ {print $2; exit}')
net=$(arp -n "$gw" 2>/dev/null | awk '{print $4; exit}')
net="${net:-${gw:-none}}"

# WireGuard app tunnels that are connected (checked before the real IP lookup)
apps=$(app_tunnels)
exit_ip="" real_ip="" exit_key=""
if [ -n "$name" ]; then
    # A new key on every (re)connect: what's shown was checked since
    exit_key="${name}@$(stat -f %m "$(dirname "$STATUS")/current" 2>/dev/null)"
    lookup exit-ip "$exit_key"
    exit_ip=$(shown exit-ip "$exit_key" Exit)
elif [ -n "$fresh" ] && [ -z "$apps" ] && [ "$want" != up ] \
    && [[ "$(route -n get 1.1.1.1 2>/dev/null | awk '/interface:/ {print $2}')" == en* ]]; then
    # Only when traffic really leaves through Wi-Fi/Ethernet, never a tunnel
    lookup real-ip "$net"
fi
real_ip=$(shown real-ip "$net" "Real IP")

# WARP, as Cloudflare saw the exit (from the exit lookup above)
warp_line=""
if [ -n "$exit_key" ]; then
    read -r k _ cst cwarp ccolo _ 2>/dev/null < "$DATA/exit-ip"
    if [ "$k" = "$exit_key" ] && [ "$cst" = ok ]; then
        if [ "$cwarp" = on ]; then
            warp_line="WARP: on, Cloudflare ${ccolo} | size=12"
        elif [ "$kind" = warped ]; then
            warp_line="WARP: ${cwarp} — this warped tunnel isn't exiting through WARP | color=red"
        fi
    fi
fi

# DNS: the system's resolver, and the interface its packets take
dns_line=""
if [ -n "$name" ]; then
    dns=$(scutil --dns | awk '/^resolver #1$/ {f = 1} f && /nameserver\[0\]/ {print $3; exit}')
    dns_if=$(route -n get "$dns" 2>/dev/null | awk '/interface:/ {print $2}')
    if [ -z "$dns" ]; then
        dns_line="DNS: no resolver | color=red"
    elif [ "$dns_if" = "$exit_u" ]; then
        dns_line="DNS: ${dns}, through the tunnel | size=12"
    elif [[ "$dns" == 127.* || "$dns" == ::1 ]]; then
        dns_line="DNS: ${dns}, a local resolver | size=12"
    elif [ "$dns_if" = lo0 ]; then
        dns_line="DNS: ${dns} is blocked by the kill switch — names won't resolve | color=orange"
    elif [ "$kind" = split ]; then
        dns_line="DNS: ${dns} via ${dns_if:-?}, outside the tunnel (split tunnel) | size=12 color=gray"
    else
        dns_line="DNS: ${dns} via ${dns_if:-?} — outside the tunnel | color=red"
    fi
fi

traffic=""
if [ -n "$name" ]; then
    # The Link line has no Address column: Ibytes is $6, Obytes $9
    read -r rx tx < <(netstat -ibn -I "$exit_u" 2>/dev/null | awk '/<Link#/ {print $6, $9; exit}')
    if [ -n "$rx" ]; then
        now=$(date +%s)
        cache="$DATA/traffic"
        read -r pu pt prx ptx 2>/dev/null < "$cache"
        rrx="" rtx=""
        if [ "$pu" = "$exit_u" ] && [ -n "$pt" ] && [ "$now" -gt "$pt" ] && [ "$rx" -ge "$prx" ]; then
            dt=$((now - pt))
            rrx="  ($(human $(( (rx - prx) / dt )))/s)"
            rtx="  ($(human $(( (tx - ptx) / dt )))/s)"
        fi
        echo "$exit_u $now $rx $tx" > "$cache"
        traffic="Tx: $(human "$tx")${rtx}"$'\n'"Rx: $(human "$rx")${rrx}"
    fi
fi

# The icon: one shape and colour per state
if daemon_silent "$apps"; then
    echo " | sfimage=exclamationmark.triangle.fill sfcolor=#FF3B30"
else
    case "$state" in
        up)           echo " | sfimage=lock.fill sfcolor=#34C759" ;;
        connecting|reconnecting)
                      echo " | sfimage=lock.rotation sfcolor=#FFCC00" ;;
        blocked)      echo " | sfimage=lock.trianglebadge.exclamationmark.fill sfcolor=#FF9500" ;;
        failed)       echo " | sfimage=lock.open.fill sfcolor=#FF3B30" ;;
        paused)       echo " | sfimage=pause.circle.fill sfcolor=#0A84FF" ;;
        *)            if [ -n "$apps" ]; then echo " | sfimage=lock.fill sfcolor=#34C759"
                      else echo " | sfimage=lock.open sfcolor=#8E8E93"; fi ;;
    esac
fi

echo "---"
case "$state" in
    up|reconnecting)
        if [ "$state" = up ]; then echo "${name} | color=green"
        else echo "${name} — reconnecting: its exit went silent | color=orange"; fi
        up=$(uptime_of); [ -n "$up" ] && echo "up ${up} | size=12"
        [ -n "$exit_ip" ] && echo "${exit_ip} | size=12"
        [ -n "$warp_line" ] && echo "$warp_line"
        [ -n "$dns_line" ] && echo "$dns_line"
        echo "${real_ip} | size=12 color=gray"
        echo "handshake ${hs:-never}s ago | size=12"
        [ -n "$warp_hs" ] && echo "WARP handshake ${warp_hs}s ago | size=12"
        echo "kill switch: ${armed:-no} | size=12"
        [ -n "$traffic" ] && while IFS= read -r l; do echo "${l} | size=12 font=Menlo"; done <<< "$traffic"
        ;;
    connecting)
        echo "Connecting: ${sname} | color=orange"
        step=$(last_step); [ -n "$step" ] && echo "${step} | size=12"
        echo "kill switch: ${armed:-no} | size=12"
        ;;
    blocked)
        echo "Blocked: ${sname} isn't up — the kill switch holds traffic | color=orange"
        step=$(last_step); [ -n "$step" ] && echo "${step} | size=12"
        echo "Behind a sign-in page? Pause Protection, below | size=12 color=gray"
        ;;
    failed)
        echo "${sname} isn't up — split tunnel, so traffic goes out normally | color=red"
        step=$(last_step); [ -n "$step" ] && echo "${step} | size=12"
        echo "${real_ip} | size=12"
        ;;
    paused)
        left=$(( (${suntil:-0} - $(date +%s) + 59) / 60 ))
        echo "Paused: ${sname} | color=#0A84FF"
        echo "back at $(date -r "${suntil:-0}" +%H:%M) (in ${left} min); no kill switch till then | size=12"
        echo "${real_ip} | size=12"
        ;;
    *)
        echo "No tunnel"
        echo "${real_ip} | size=12"
        ;;
esac
[ -n "$apps" ] && echo "WireGuard app: ${apps//,/, }"
[ -z "$fresh" ] && echo "wg-tunnels daemon not answering | color=red"
echo "---"
echo "Status | bash=\"$SELF\" param1=popup terminal=false"
# Reconnect: the tunnel that's up, or the one wanted but not up
again="${name:-$( [ "$want" = up ] && st desired | cut -d' ' -f2- )}"
[ -n "$again" ] && echo "Reconnect | bash=\"$SELF\" param1=run param2=reconnect param3=$again terminal=false refresh=true"
# Pause: the kill switch is on (or already paused, for a new end time)
if [ "$armed" = yes ] || [ "$want" = pause ]; then
    [ "$want" = pause ] && echo "Resume Now | bash=\"$SELF\" param1=run param2=resume terminal=false refresh=true"
    [ "$want" = pause ] && echo "Pause For" || echo "Pause Protection"
    for m in 5 15 60; do
        [ "$m" = 60 ] && label="1 hour" || label="${m} minutes"
        echo "--${label} | bash=\"$SELF\" param1=run param2=pause param3=$m terminal=false refresh=true"
    done
fi
echo "Disconnect (Tunnel Down) | bash=\"$SELF\" param1=run param2=down terminal=false refresh=true"
echo "Breakglass (Reset No Tunnel) | bash=\"$SELF\" param1=run param2=breakglass terminal=false refresh=true"
echo "---"
# Switcher: every imported tunnel, the one up checked
for group in warped other; do
    [ "$group" = other ] && echo "---"
    # Bold section headings (md), clickable so macOS doesn't dim them (a click refreshes)
    [ "$group" = warped ] && echo "**WARPED** · WARP inside a carrier tunnel | md=true sfimage=lock.shield refresh=true" \
        || echo "**OTHER** | md=true sfimage=network refresh=true"
    tunnels_in "$group" \
        | while IFS=$'\t' read -r t kind; do
            extra=""
            [ "$kind" = split ] && extra=" (split)"
            if [ "$t" = "$name" ]; then
                echo "${t}${extra} | checked=true"
            else
                echo "${t}${extra} | bash=\"$SELF\" param1=run param2=up param3=$t terminal=false refresh=true"
            fi
        done
done
echo "---"
echo "More"
echo "--Status in Terminal | bash=\"$TUNNEL\" param1=status terminal=true"
echo "--Log | bash=\"$TUNNEL\" param1=log terminal=true"
echo "--Export Diagnostics… | bash=\"$SELF\" param1=run param2=diag terminal=false"
echo "--Rotate WARP Keys | bash=\"$SELF\" param1=run param2=rotate-warp terminal=false refresh=true"
# The daemon is a copy of the repo's tunnel.sh: flag it when a git pull changed that
if [ ! -x "$INSTALLED" ]; then
    echo "--Install Daemon (not installed) | bash=\"$SELF\" param1=run param2=update terminal=false refresh=true"
elif cmp -s "$TUNNEL" "$INSTALLED" && [ -f /Library/LaunchDaemons/com.local.wg-tunnels.plist ]; then   # as tunnel.sh update judges it
    echo "--Update Daemon | bash=\"$SELF\" param1=run param2=update terminal=false refresh=true"
else
    echo "--Update Daemon (out of date) | bash=\"$SELF\" param1=run param2=update terminal=false refresh=true"
fi
