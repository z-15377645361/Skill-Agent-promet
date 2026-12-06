#!/usr/bin/env bash
# 多短会话:每会话只跑到 Stage 3(web research)之前 —— 纯文本轮,不触发 WebSearch,
# 避开"坏工具搞懵"混淆,专测 marker 首发命中率(主要覆盖 ② 的 prompt 追加)。
# 用法: ./short_sessions.sh <label> <num_sessions>
set -uo pipefail
BASE="http://127.0.0.1:8011"
PROJ="datavibe_v2"; SKILL="datavibe-research-orchestrator"
LABEL="${1:-run}"; N="${2:-10}"
SIDS_FILE="/tmp/${LABEL}_sids.txt"; : > "$SIDS_FILE"

TOPIC="我想研究国内宠物殡葬服务这个细分市场的机会"
# 只提供信息、不说"确认推进",让会话停在 clarify/outline,不进 Stage 3
ANSWERS=(
  "目标客户是一二线城市养宠的年轻人"
  "预算50万启动，最关心市场规模和竞争格局"
  "我倾向差异化高端路线，再帮我补充几个判断维度"
)

state_of() { printf '%s' "$1" | python3 -c "import sys,json;
try: d=json.load(sys.stdin)
except: print('|||'); raise SystemExit
s=d.get('session_state') or {}
print('%s|%s|%s|%s' % (s.get('stage_id'),s.get('status'),d.get('done'),d.get('session_id','')))"; }

for n in $(seq 1 "$N"); do
  resp=$(curl -s -X POST "$BASE/api/v1/projects/$PROJ/conversations/$SKILL/start" \
    -H "content-type: application/json" -d "{\"topic\":\"$TOPIC\"}")
  IFS='|' read -r stage status done sid <<<"$(state_of "$resp")"
  echo "[$LABEL s$n] sid=$sid start: stage=$stage status=$status"
  [ -n "$sid" ] && echo "$sid" >> "$SIDS_FILE"
  for fb in "${ANSWERS[@]}"; do
    resp=$(curl -s -X POST "$BASE/api/v1/sessions/$sid/chat" -H "content-type: application/json" -d "{\"feedback\":\"$fb\"}")
    IFS='|' read -r stage status done2 sid2 <<<"$(state_of "$resp")"
    echo "    stage=$stage status=$status"
    # 停在 Stage 3 之前:一旦进入 web_hypothesis_research 或 done 就结束本会话
    [ "$stage" = "web_hypothesis_research" ] && break
    [ "$done2" = "True" ] && break
  done
done
echo "sids -> $SIDS_FILE ($(wc -l < "$SIDS_FILE") sessions)"
