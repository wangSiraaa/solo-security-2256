#!/usr/bin/env bash
# 维修台“大三同名测单”情景一键复演。
# 用法：bash repair_shop/run_all.sh
# 产物：repair_shop/ 下审计/规划/加工复测/替件流转/whatif/查询/旧入口证据，
#       deliverables/handover.json 交件摘要；全过程日志 repair_shop/CLI_TRANSCRIPT.log
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="${PYTHONPATH:-.}"
LOG=repair_shop/CLI_TRANSCRIPT.log
: > "$LOG"

say() { echo -e "\n===== $* =====" | tee -a "$LOG"; }

say "1/8 情景流水线：重建短声→设置审计→规划→甲普通返工+短样复测→替件等效→what-if→查询→handover"
python3 repair_shop/run_scenario.py 2>&1 | tee -a "$LOG"

say "2/8 既有入口复测旧曲种 maj/min/aug/dim（旧默认拍频目标 0）"
python3 -m glock.cli workbench \
  repair_shop/sounds/jia_std.wav repair_shop/sounds/yi.wav \
  orders/legacy_temperament.json orders/legacy_chords.json \
  repair_shop/legacy_entry >>"$LOG" 2>&1
echo "legacy report: repair_shop/legacy_entry/report.json; accompaniment wavs: $(ls repair_shop/legacy_entry/accomp_*.wav | wc -l)" | tee -a "$LOG"

say "3/8 正常维修入口查询：新附异名同拍频单 CS-2256-DA3-03（应解析到 O2 同设置并归集甲加工量/RPL 流转）"
python3 -m glock.cli repair query-order CS-2256-DA3-03 --orders-dir orders | tee -a "$LOG"

say "4/8 正常维修入口查询：按单号查真加工量 CS-2256-DA3-01"
python3 -m glock.cli repair query-machining --order CS-2256-DA3-01 | tee -a "$LOG"

say "5/8 正常维修入口查询：按原序号查甲条真加工量 GLK-A3-0001"
python3 -m glock.cli repair query-machining --serial GLK-A3-0001 | tee -a "$LOG"

say "6/8 正常维修入口查询：按替件序号查流转 RPL-A3-2026-07"
python3 -m glock.cli repair query-flow --serial RPL-A3-2026-07 | tee -a "$LOG"

say "7/8 同名歧义防护：按名称“大三”查询应被拒绝并列出 O1/O2"
if python3 -m glock.cli repair query-order 大三 --orders-dir orders 2>&1 | tee -a "$LOG"; then
  echo "ERROR: 同名查询未被拒绝" | tee -a "$LOG"; exit 1
else
  echo "（同名查询如预期返回非零与结构化错误）" | tee -a "$LOG"
fi

say "8/8 全量单元测试（原 19 + 维修情景 7）"
python3 -m unittest discover -s tests -v 2>&1 | tee -a "$LOG"

echo -e "\nALL DONE. 交件摘要：deliverables/handover.json；日志：$LOG" | tee -a "$LOG"
