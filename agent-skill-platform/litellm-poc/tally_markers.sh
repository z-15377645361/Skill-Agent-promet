#!/usr/bin/env bash
# 从 server 日志按 session_id 统计 marker 命中情况。
# 用法: ./tally_markers.sh <sid> <server_log_path>
set -uo pipefail
SID="${1:?need sid}"; LOG="${2:-/tmp/platform_server.log}"

echo "=== session $SID marker tally ==="
# 每个 req 一轮。csip-structured 无前置 csip-retry = 首发命中;有 = retry 命中;fallback_unstructured = 硬失败
python3 - "$SID" "$LOG" <<'PY'
import sys,re
sid,log=sys.argv[1],sys.argv[2]
lines=[l for l in open(log,encoding='utf-8',errors='replace') if sid in l]
# 按 req 分组
reqs={}
for l in lines:
    m=re.search(r'req=([0-9a-f]+)',l)
    if not m: continue
    r=m.group(1); reqs.setdefault(r,[])
    if '[csip-retry]' in l: reqs[r].append('retry_nudge')
    if 'csip-retry-result' in l:
        if 'outcome=success' in l: reqs[r].append('retry_success')
        elif 'fallback_unstructured' in l: reqs[r].append('unstructured')
    elif '[csip-structured]' in l: reqs[r].append('structured')
first_hit=retry_recovered=unstructured=0
turns=0
for r,evs in reqs.items():
    if 'structured' not in evs and 'retry_nudge' not in evs and 'unstructured' not in evs:
        continue  # not a turn-producing req
    turns+=1
    if 'unstructured' in evs: unstructured+=1
    elif 'retry_nudge' in evs or 'retry_success' in evs: retry_recovered+=1
    else: first_hit+=1
print(f'turns={turns}  first_hit={first_hit}  retry_recovered={retry_recovered}  unstructured={unstructured}')
print(f'first-attempt hit rate = {first_hit}/{turns}' + (f' = {100*first_hit//turns}%' if turns else ''))
print(f'retry episodes (misses) = {retry_recovered+unstructured}')
PY
