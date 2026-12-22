#!/bin/sh
# The Morning Gat - reader for a jailbroken Kindle.            READER_VERSION=9
# Tap a headline to open it. Bottom bar: back / front page / next. Swipe left/right turns pages.
# Power button sleeps and wakes as usual; the paper stays on screen while asleep.
# CLOSE PAPER (front page, bottom left) returns to the normal Kindle home screen.
REPO="Gatman79/gat-times"
API="https://api.github.com/repos/$REPO/contents"
BRANCH=edition                       # printed paper lives on its own branch
DIR="${GAT_DIR:-/mnt/us/gattimes}"
ED="$DIR/edition"; C="$DIR/cache"; UI="$ED/ui"
CHECK_MINUTES=60; NIGHT_START=22; NIGHT_END=6
PRINT_TIMES="0600 0715 0915"         # wake for the morning paper (later times cover a late print)
IDLE_HOME=600                        # seconds without a tap before a new edition may replace the page
mkdir -p "$C" "$ED"; echo $$ > "$DIR/run.pid"
set_tz() { [ -s "$ED/tz.txt" ] && { TZ=$(cat "$ED/tz.txt"); export TZ; }; }
set_tz
log() { echo "$(date '+%m-%d %H:%M:%S') $*" >> "$DIR/log.txt"; }
[ -f "$DIR/log.txt" ] && tail -n 300 "$DIR/log.txt" > "$C/log.old" && mv "$C/log.old" "$DIR/log.txt"
have() { command -v "$1" >/dev/null 2>&1; }
prop() { lipc-get-prop com.lab126.powerd "$1" 2>/dev/null; }

# ---------- screen
SHOWS=0
show() {      # full page; a flashing refresh every 6th page clears ghosting, the rest turn quietly
  SHOWS=$((SHOWS + 1)); full=""; { [ "$2" = full ] || [ $((SHOWS % 6)) = 1 ]; } && full="-f"
  if have fbink; then fbink -q $full -g file="$1" >/dev/null 2>&1; else eips $full -g "$1" >/dev/null 2>&1; fi
}
place() {     # place NAME X Y : small picture from the edition's ui folder
  [ -f "$UI/$1.png" ] || return 0
  if have fbink; then fbink -q -g file="$UI/$1.png",x="$2",y="$3" >/dev/null 2>&1; else eips -g "$UI/$1.png" -x "$2" -y "$3" >/dev/null 2>&1; fi
}
say() { if have fbink; then fbink -q -m -y "$2" "$1" >/dev/null 2>&1; else eips 4 "$2" "$1" >/dev/null 2>&1; fi; }

# ---------- touchscreen
TOUCH=""
for n in /sys/class/input/event*; do
  case "$(cat "$n/device/name" 2>/dev/null)" in *ouch*|*cyttsp*|*_mt*|*MT*|*elan*|*ELAN*|*goodix*|*zforce*) TOUCH=/dev/input/$(basename "$n"); break;; esac
done
TOUCH="${GAT_TOUCH:-${TOUCH:-/dev/input/event1}}"
exec 3<"$TOUCH"                      # opened once: reopening drops events
X=0; Y=0
# wait_tap SECONDS : 1 = nothing happened; 0 = gesture, sets X Y (finger up) and SWIPE (left/right/empty)
wait_tap() {
  DOWN=0; SX=-1; LIFT=0; SWIPE=""; n=0; t=$1
  while [ $n -lt 40 ]; do
    out=$(timeout "$t" dd bs=1024 count=1 2>/dev/null <&3 | od -An -v -tu2 | awk -v x=$X -v y=$Y -v sx=$SX -v down=$DOWN '
      { for (i = 1; i <= NF; i++) { b[k++] = $i; if (k == 8) { k = 0; got = 1; ty = b[4]; c = b[5]; v = b[6] + 65536 * b[7]
          if (ty == 0) fresh = 0
          else if (ty == 3 && (c == 53 || c == 0)) { x = v; down = 1; if (sx < 0 || fresh) sx = v }
          else if (ty == 3 && (c == 54 || c == 1)) { y = v; down = 1 }
          else if (ty == 3 && c == 57) { if (v > 2000000000) { if (down) lift = 1 } else { down = 1; sx = x; fresh = 1 } }   # an unmoved axis sends no event
          else if (ty == 1 && c == 330) { if (v == 0) { if (down) lift = 1 } else down = 1 } } } }
      END { if (got) print x, y, sx, down, lift + 0 }')
    if [ -z "$out" ]; then [ $DOWN = 1 ] && break; return 1; fi
    set -- $out; X=$1; Y=$2; SX=$3; DOWN=$4; LIFT=$5
    [ "$LIFT" = 1 ] && break
    [ "$DOWN" = 1 ] && t=2           # finger is down: wait briefly for the rest
    n=$((n + 1))
  done
  [ "$DOWN" = 1 ] || return 1
  [ "$SX" -ge 0 ] && { dx=$((X - SX)); [ $dx -lt -180 ] && SWIPE=left; [ $dx -gt 180 ] && SWIPE=right; }
  return 0
}

# ---------- network (token.txt = GitHub key limited to this one repo)
TOK=""; [ -f "$DIR/token.txt" ] && TOK=$(tr -d ' \r\n' < "$DIR/token.txt")
CA=""; [ -s "$DIR/cacert.pem" ] && CA="--cacert $DIR/cacert.pem"     # never skip certificate checks: the key travels with each request
gh() { curl -fsSL $CA --connect-timeout 20 --max-time 180 -H "Authorization: Bearer $TOK" -H "X-GitHub-Api-Version: 2022-11-28" "$@" 2>>"$DIR/log.txt"; }
getf() { gh -H "Accept: application/vnd.github.raw+json" -o "$2" "$API/out/$1?ref=$BRANCH"; }
b64() { if have base64; then base64 < "$1" | tr -d '\n'; else openssl base64 -A < "$1"; fi; }
put_file() {  # put_file LOCAL REMOTE MESSAGE
  printf '{"message":"%s","content":"%s"}' "$3" "$(b64 "$1")" > "$C/put.json"
  gh -X PUT -H "Accept: application/vnd.github+json" --data @"$C/put.json" -o /dev/null "$API/$2"
}
send_up() {   # taps for the editor, plus the diagnostic log once a day
  if [ -s "$DIR/feedback.txt" ]; then
    mv "$DIR/feedback.txt" "$C/fb.$$"
    if put_file "$C/fb.$$" "feedback/$(date +%Y%m%d-%H%M%S).txt" "Reader feedback"; then log "feedback sent"; else cat "$C/fb.$$" >> "$DIR/feedback.txt"; log "feedback: will retry"; fi
    rm -f "$C/fb.$$"
  fi
  d=$(date +%Y%m%d); [ "$(cat "$C/logday" 2>/dev/null)" = "$d" ] || { put_file "$DIR/log.txt" "kindle-log/$d-$(date +%H%M%S).txt" "Kindle log" && echo "$d" > "$C/logday"; }
}
fetch() {     # fetch TRIES : download a new edition into cache/ready (it is swapped in by apply_new)
  mkdir "$C/lock" 2>/dev/null || return 1
  _fetch "$1"; r=$?; rmdir "$C/lock" 2>/dev/null; return $r
}
_fetch() {
  [ -n "$TOK" ] || { log "fetch: no token.txt"; return 1; }
  lipc-set-prop com.lab126.cmd wirelessEnable 1 2>/dev/null
  i=0; until getf edition.txt "$C/edition.new"; do i=$((i + 1)); [ $i -ge "$1" ] && { log "fetch: offline or key refused"; echo x >> "$C/fails"; return 1; }; sleep 8; done
  rm -f "$C/fails"; send_up
  cmp -s "$C/edition.new" "$ED/edition.txt" && return 0
  [ -d "$C/ready" ] && cmp -s "$C/edition.new" "$C/ready/edition.txt" && return 0
  getf edition.tgz "$C/edition.tgz" || { log "fetch: download failed"; return 1; }
  rm -rf "$C/new"; mkdir -p "$C/new"
  ( cd "$C/new" && tar xzf "$C/edition.tgz" ) 2>>"$DIR/log.txt" || ( cd "$C/new" && gzip -dc "$C/edition.tgz" | tar xf - ) 2>>"$DIR/log.txt"
  { [ -s "$C/new/pages/front.png" ] && [ -s "$C/new/map.txt" ] && [ -s "$C/new/edition.txt" ]; } || { log "fetch: bad edition, keeping the old one"; return 1; }
  rm -rf "$C/ready"; mv "$C/new" "$C/ready"; rm -f "$C/edition.tgz"; log "fetch: edition $(cat "$C/ready/edition.txt") ready"
}
apply_new() { # swap in a downloaded edition; 0 if there was one
  [ -d "$C/ready" ] || return 1
  rm -rf "$ED.old"; mv "$ED" "$ED.old" 2>/dev/null; mv "$C/ready" "$ED" || { mv "$ED.old" "$ED"; return 1; }
  rm -rf "$ED.old"; echo front > "$C/cur"; set_tz; log "now showing edition $(cat "$ED/edition.txt")"
  if [ -s "$ED/reader.sh" ] && ! cmp -s "$ED/reader.sh" "$DIR/run.sh" && sh -n "$ED/reader.sh" 2>/dev/null; then
    cp "$DIR/run.sh" "$DIR/run.prev.sh"; cp "$ED/reader.sh" "$DIR/run.sh.tmp" && mv "$DIR/run.sh.tmp" "$DIR/run.sh"; touch "$C/restart"; log "reader updated itself"
  fi
  return 0
}

lookup() { awk -v p="$1" -v x="$2" -v y="$3" '$1==p && x>=$2 && x<$4 && y>=$3 && y<$5 {print $6; exit}' "$ED/map.txt" 2>/dev/null; }
swipe_to() { awk -v p="$1" -v k="$2:" '$1==p && index($6,k)==1 {print substr($6,length(k)+1); exit}' "$ED/map.txt" 2>/dev/null; }

# ---------- power
is_night() { h=$(date +%H); h=${h#0}; [ "$h" -ge $NIGHT_START ] || [ "$h" -lt $NIGHT_END ]; }
charging() { [ "$(prop isCharging)" = 1 ]; }
stay_awake() { lipc-set-prop com.lab126.powerd touchScreenSaverTimeout 1 2>/dev/null; }     # restarts the normal sleep timer
light_off() { l=$(prop flIntensity); [ -n "$l" ] && [ "$l" -gt 0 ] 2>/dev/null && { echo "$l" > "$C/light"; lipc-set-prop com.lab126.powerd flIntensity 0 2>/dev/null; }; }
light_on() { [ -s "$C/light" ] && { lipc-set-prop com.lab126.powerd flIntensity "$(cat "$C/light")" 2>/dev/null; rm -f "$C/light"; }; }
paint_asleep() { if is_night; then show "$ED/pages/night.png" full; else show "$ED/pages/front.png" full; place asleep 0 1596; fi; }
secs_to_print() {   # seconds until the next edition should be ready
  hm=$(date '+%H %M'); hh=${hm% *}; mm=${hm#* }; now=$(( ${hh#0} * 60 + ${mm#0} )); best=1440
  for t in $PRINT_TIMES; do a=${t%??}; b=${t#??}; w=$(( ${a#0} * 60 + ${b#0} - now )); [ $w -le 0 ] && w=$((w + 1440)); [ $w -lt $best ] && best=$w; done
  echo $((best * 60))
}
power_watch() {
  have lipc-wait-event || { log "no lipc-wait-event"; return; }
  lipc-wait-event -m com.lab126.powerd goingToScreenSaver,outOfScreenSaver,readyToSuspend,wakeupFromSuspend 2>/dev/null | while read ev rest; do
    [ "$(cat "$DIR/run.pid" 2>/dev/null)" = "$MAIN" ] || exit 0       # paper was closed
    case "$ev" in
      goingToScreenSaver) touch "$C/asleep"; log "sleep"; apply_new; light_off; paint_asleep ;;
      readyToSuspend) lipc-set-prop -i com.lab126.powerd rtcWakeup "$(secs_to_print)" 2>/dev/null ;;   # wake for the next edition
      wakeupFromSuspend) [ -f "$C/asleep" ] && { log "timer wake"; ( fetch 4; apply_new; paint_asleep ) & } ;;
      outOfScreenSaver)
        rm -f "$C/asleep"; log "wake"; light_on; apply_new
        cur=$(cat "$C/cur" 2>/dev/null); [ -f "$ED/pages/$cur.png" ] || cur=front
        show "$ED/pages/$cur.png" full; ( fetch 6 ) & ;;
    esac
  done
}
stop_helpers() { rm -f "$DIR/run.pid"; kill $FETCH_PID $POWER_PID 2>/dev/null; killall lipc-wait-event 2>/dev/null; }
close_paper() {
  log "closed"; stop_helpers; light_on; rm -f "$C/asleep"; rmdir "$C/lock" 2>/dev/null
  start lab126_gui 2>/dev/null || /etc/init.d/framework start 2>/dev/null
  exit 0
}
trap close_paper TERM INT

# ---------- start
MAIN=$$; log "start v9: touch=$TOUCH tz=${TZ:-unset} charging=$(prop isCharging)"
rm -rf "$C/asleep" "$C/lock" "$C/restart" "$C/new"; echo front > "$C/cur"
lipc-set-prop com.lab126.powerd preventScreenSaver 0 2>/dev/null                    # let the power button work
stop lab126_gui 2>/dev/null || /etc/init.d/framework stop 2>/dev/null
sleep "${GAT_WAIT:-3}"
( while :; do [ -f "$C/asleep" ] || fetch 12; sleep $((CHECK_MINUTES * 60)); done ) & FETCH_PID=$!
power_watch & POWER_PID=$!

shown=""; last=$(date +%s); peek=0; PENDING=""
while :; do
  now=$(date +%s); page=$(cat "$C/cur" 2>/dev/null); page=${page:-front}
  if [ -f "$C/asleep" ]; then
    # safety net: if the wake-up signal was missed, notice it here instead of ignoring touches forever
    wait_tap 20 || continue
    if [ -f "$C/asleep" ]; then
      case "$(prop status)" in *Active*|"") rm -f "$C/asleep"; light_on; shown="";; esac
      continue
    fi
    PENDING=1; page=$(cat "$C/cur"); shown=$page            # woke while waiting: this tap counts
  fi
  if { [ "$page" = front ] || [ $((now - last)) -gt $IDLE_HOME ]; } && apply_new; then page=front; shown=""; fi
  if [ -f "$C/restart" ]; then rm -f "$C/restart"; stop_helpers; rmdir "$C/lock" 2>/dev/null; log "restarting reader"; exec sh "$DIR/run.sh"; fi
  charging && stay_awake                                                              # plugged in = always-on display
  if [ ! -f "$ED/pages/front.png" ]; then
    say "The Morning Gat: fetching today's paper..." 10; [ -n "$TOK" ] || say "Missing token.txt" 12
    wait_tap 10 && [ "$Y" -gt 1500 ] && close_paper; continue
  fi
  if is_night && [ "$now" -ge "$peek" ]; then
    m=$(date +%M); [ "$shown" = night ] || { show "$ED/pages/night.png" full; shown=night; drawn=""; }
    if [ "$drawn" != "$m" ]; then
      h=$(date +%H); h=${h#0}; h=$(( (h + 11) % 12 + 1 )); w=$(( ( ${#h} + 2 ) * 200 + 110 )); x=$(( (1264 - w) / 2 ))
      case ${#h} in 2) place d_1 $x 320; x=$((x + 200)); h=${h#1};; esac
      place d_$h $x 320; x=$((x + 200)); place d_colon $x 320; x=$((x + 110)); place d_${m%?} $x 320; place d_${m#?} $((x + 200)) 320; drawn=$m
    fi
    s=$(date +%S); if wait_tap $((61 - ${s#0})); then stay_awake; peek=$(( $(date +%s) + 300 )); echo front > "$C/cur"; shown=""; fi
    continue
  fi
  [ -f "$ED/pages/$page.png" ] || { page=front; echo front > "$C/cur"; }
  if [ "$shown" != "$page" ]; then
    show "$ED/pages/$page.png"; shown=$page
    [ "$page" = front ] && { b=$(prop battLevel); [ -n "$b" ] && [ "$b" -le 15 ] 2>/dev/null && ! charging && place lowbatt 0 0; }
  fi
  if [ -n "$PENDING" ]; then PENDING=""; else wait_tap 60 || continue; fi
  [ -f "$C/asleep" ] && continue
  stay_awake; last=$(date +%s); [ "$peek" -gt 0 ] && peek=$((last + 300)); page=$(cat "$C/cur"); target=""
  case "$SWIPE" in left) target=$(swipe_to "$page" next);; right) target=$(swipe_to "$page" prev);; esac
  [ -n "$target" ] || target=$(lookup "$page" "$X" "$Y")
  target=${target:-$page}; log "tap $page $X,$Y $SWIPE -> $target"
  case "$target" in
    exit) close_paper ;;
    like:*|less:*)
      kind=${target%%:*}; line=$(awk -F '\t' -v k="${target#*:}" '$1==k {print $2 "\t" $3; exit}' "$ED/titles.txt")
      printf '%s\t%s\t%s\n' "$(cat "$ED/edition.txt")" "$kind" "$line" >> "$DIR/feedback.txt"
      place "$kind" 0 1596; sleep 1; shown="" ;;
    *) echo "$target" > "$C/cur" ;;
  esac
done
