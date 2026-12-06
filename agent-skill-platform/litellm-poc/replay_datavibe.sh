#!/usr/bin/env bash
# 确定性回放:固定 topic + 固定 feedback 序列跑 datavibe-research-orchestrator。
# 用法: ./replay_datavibe.sh <label>
# 跑完打印 session_id;再用 tally_markers.sh <sid> 从 server 日志统计 marker 命中。
set -uo pipefail
BASE="http://127.0.0.1:8011"
PROJ="datavibe_v2"; SKILL="datavibe-research-orchestrator"
LABEL="${1:-run}"

TOPIC="我想研究国内宠物殡葬服务这个细分市场的机会"
# 固定续轮序列(措辞通用,无论模型问什么都能推进)
FEEDBACKS=(
  "我在考虑进入这个市场创业，想评估机会大小和切入点"
  "目标客户是一二线城市养宠年轻人，预算50万，关心市场规模、竞争格局、差异化切入点。其余你按专业判断补全，给研究大纲"
  "可以，按你的专业判断推进，不用再问了"
  "搜索工具不可用就先用你已有知识给初步假设，继续推进"
  "确认，继续下一步"
)

start_resp=$(curl -s -X POST "$BASE/api/v1/projects/$PROJ/conversations/$SKILL/start" \
  -H "content-type: application/json" -d "{\"topic\":\"$TOPIC\"}")
SID=$(printf '%s' "$start_resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))")
echo "[$LABEL] session_id=$SID"
printf '%s' "$start_resp" | python3 -c "
import sys,json; d=json.load(sys.stdin); s=d.get('session_state') or {}
print('  start: stage=%s gate=%s status=%s' % (s.get('stage_id'),s.get('gate_id'),s.get('status')))
"
i=0
for fb in "${FEEDBACKS[@]}"; do
  i=$((i+1))
  resp=$(curl -s -X POST "$BASE/api/v1/sessions/$SID/chat" -H "content-type: application/json" -d "{\"feedback\":\"$fb\"}")
  printf '%s' "$resp" | python3 -c "
import sys,json
try: d=json.load(sys.stdin)
except Exception: print('  t$i: <non-json>'); raise SystemExit
s=d.get('session_state') or {}
print('  t$i: stage=%s gate=%s status=%s done=%s' % (s.get('stage_id'),s.get('gate_id'),s.get('status'),d.get('done')))
"
  [ "$(printf '%s' "$resp" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("done"))' 2>/dev/null)" = "True" ] && { echo "  (done early)"; break; }
done
echo "SID=$SID"
