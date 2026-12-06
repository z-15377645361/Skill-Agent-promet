#!/usr/bin/env bash
# 跨多个 session 聚合 marker 命中统计。
# 用法: ./tally_sessions.sh <sids_file> <server_log>
set -uo pipefail
SIDS_FILE="${1:?need sids file}"; LOG="${2:?need log}"
python3 - "$SIDS_FILE" "$LOG" <<'PY'
import sys,re
sids=set(l.strip() for l in open(sys.argv[1]) if l.strip())
log=sys.argv[2]
# req -> events, only for reqs whose line carries one of our sids
reqs={}; req_sid={}
for l in open(log,encoding='utf-8',errors='replace'):
    msid=re.search(r'sid=([0-9a-f]+)',l); mreq=re.search(r'req=([0-9a-f]+)',l)
    if not msid or not mreq: continue
    if msid.group(1) not in sids: continue
    r=mreq.group(1); reqs.setdefault(r,[]); req_sid[r]=msid.group(1)
    if '[csip-retry]' in l: reqs[r].append('retry_nudge')
    if 'csip-retry-result' in l:
        reqs[r].append('unstructured' if 'fallback_unstructured' in l else 'retry_success')
    elif '[csip-structured]' in l: reqs[r].append('structured')
turns=first=retry=uns=0
for r,evs in reqs.items():
    if not any(e in evs for e in ('structured','retry_nudge','unstructured')): continue
    turns+=1
    if 'unstructured' in evs: uns+=1
    elif 'retry_nudge' in evs or 'retry_success' in evs: retry+=1
    else: first+=1
print(f'sessions={len(sids)} turns={turns} first_hit={first} retry_recovered={retry} unstructured={uns}')
if turns:
    print(f'first-attempt hit rate = {first}/{turns} = {100*first/turns:.0f}%')
    print(f'miss rate (retry+unstructured) = {turns-first}/{turns} = {100*(turns-first)/turns:.0f}%')
PY
