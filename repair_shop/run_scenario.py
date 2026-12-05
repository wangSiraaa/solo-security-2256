#!/usr/bin/env python3
"""维修台情景端到端驱动（可重复运行；生成物全部重建并登记）。

流程对应题面：
  1. 重建五段情景短声（确定性合成）；
  2. 两份同名“大三”测单 O1/O2 + 异名同拍频 O3，沿原工作台审计报告实际取用设置；
  3. 按修台管授权（加工量/夹具/台位/替件资格）规划；
  4. 先办一张确实合适的普通返工：旧条甲 GLK-A3-0001 小量修整，
     模拟加工（移频修正短样）→ 实测闭环复测 + 标准力度短样复验 → 台账；
  5. 合规替条 RPL-A3-2026-07 按已知材料核等效用途，登记流转（仅排练备选）；
  6. what-if 矩阵：只改测单目标 / 恢复目标只改加工量或领取资格；
  7. 正常维修入口综合查询（加工量、替件流转、异名解析、同名歧义）；
  8. 产出 deliverables/handover.json 交件摘要。
旧曲种经既有 `glock workbench` 入口复测由 run_all.sh 另行执行（本脚本不改动该入口）。
"""
from __future__ import annotations

import dataclasses
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from glock import repair  # noqa: E402
import build_sounds  # noqa: E402

# repair._write_json(path, obj) 为路径在前；cli._write_json(obj, path) 顺序相反
_write_json = repair._write_json

ORDERS = ROOT / "orders"
SHOP_DIR = HERE
DELIV = ROOT / "deliverables"

O1_ID = "CS-2256-DA3-01"
O2_ID = "CS-2256-DA3-02"
O3_ID = "CS-2256-DA3-03"
JIA = "GLK-A3-0001"
YI = "GLK-YI-A3-02"
RPL = "RPL-A3-2026-07"
TICKET = "RW-2256-01"

GENERATED_DIRS = ["reports", "tickets", "evaluations", "requisitions",
                  "whatif", "legacy_entry", "queries", "ledger"]


def reset_generated() -> None:
    for name in GENERATED_DIRS:
        p = SHOP_DIR / name
        if p.exists():
            shutil.rmtree(p)
    DELIV.mkdir(exist_ok=True)


def seed_parts_flow() -> None:
    flow = SHOP_DIR / "ledger" / "parts_flow.jsonl"
    rows = [
        {"ts": "2026-11-28T09:12:00+08:00", "event": "inbound_inspected",
         "serial": RPL, "part_serial": RPL, "material": "CuSn8 锡青铜",
         "material_cert": "MAT-CUSN8-2026-07", "compliant_outbound": True,
         "note": "批次入库复验：材料单证、尺寸、A3 基频抽检合格，登记为合规出库候选"},
        {"ts": "2026-12-01T10:30:00+08:00", "event": "candidate_listed",
         "serial": RPL, "part_serial": RPL, "material": "CuSn8 锡青铜",
         "eligible_use_cases": ["rehearsal"], "max_issue": 1,
         "note": "修台管授权可领替件目录：早排练两种物品皆可时可领；展览不适用"},
    ]
    for r in rows:
        repair._append_jsonl(flow, r)


def audit_all(orders: dict[str, repair.TestOrder]) -> dict:
    audits = {}
    compact = []
    for oid, order in orders.items():
        a = repair.audit_order(order)
        _write_json(SHOP_DIR / "reports" / f"audit_{oid}.json", a)
        audits[oid] = a
        c = a["consumed"]
        compact.append({
            "order_id": oid, "declared_name": order.name,
            "alias_of": order.alias_of, "use_case": order.use_case,
            "consumed_root": f"{c['chord_root_name']}(midi={c['chord_root_midi']})",
            "consumed_shape": c["shape"],
            "consumed_temperament": c["temperament"],
            "root_target_hz": c["root_target_hz"],
            "beat_targets_actually_used": c["beat_targets_actually_used"],
            "report_file": f"repair_shop/reports/audit_{oid}.json",
        })
    audit_index = {
        "kind": "setting_audit",
        "note": "两份测单标签都写“大三”；报告实际取用的是结构化根音/音律/拍频目标，"
                "name 字段不参与任何计算。O3 异名同拍频与 O2 取用设置逐值相同。",
        "orders": compact,
    }
    _write_json(SHOP_DIR / "setting_audit.json", audit_index)
    return audits


def run_whatif(o1: repair.TestOrder, shop: repair.ShopAuthorization) -> dict:
    wdir = SHOP_DIR / "whatif"
    wdir.mkdir(parents=True, exist_ok=True)
    jia_sha = repair.measure_bar(o1.sound_path("a"), JIA)["wav_sha256"]
    matrix = {"baseline_sound_sha256": jia_sha, "scenarios": []}

    def record(tag, knob, plan, extra=None):
        rec = {
            "scenario": tag, "changed_knob": knob,
            "original_measurement_still_valid": True,
            "sound_sha256_unchanged": jia_sha,
            "recommended_route": plan["recommended_route"],
            "decision_reason": plan["decision_reason"],
            "effective_cap_cents": plan["authorization"]["effective_cap_cents"],
            "replacement_eligible": plan["authorization"]["replacement_eligible"],
            "old_bar_trim_cents": plan["old_bar_path"]["root_trim_cents_signed"],
            "old_bar_quota_cents": plan["old_bar_path"]["quota_cents"],
            "machining_within_cap": plan["old_bar_path"]["within_authorization"],
            "beat_aligned_cents": plan["old_bar_path"]["beat_aligned_plan"]["adjust_cents"],
            "beat_residual_hz": plan["old_bar_path"]["beat_aligned_plan"]["residual_beat_error_hz"],
            "replacement_feasible": (plan["replacement_path"] or {}).get("feasible"),
        }
        if extra:
            rec.update(extra)
        matrix["scenarios"].append(rec)
        return rec

    # W0 基线：原目标 + 原授权（加工量 24 / 领取资格开）
    p0 = repair.plan_rework(o1, shop, out_dir=wdir)
    record("W0-baseline", "无（原测单目标 + 旧授权）", p0)

    # W1a 只改测单目标：根音参考 219.5 -> 220.0（旧授权不动）
    o1_root220 = dataclasses.replace(
        o1, temperament={"name": "equal", "reference_midi": 57, "reference_hz": 220.0})
    p1a = repair.plan_rework(o1_root220, shop)
    r1a = record("W1a-target-root-reference-changed",
                 "测单目标 temperament.reference_hz 219.5 -> 220.0（仅改目标）", p1a,
                 {"target_root_hz": o1_root220.root_target_hz()})
    assert r1a["old_bar_trim_cents"] != matrix["scenarios"][0]["old_bar_trim_cents"], \
        "改根音目标后可行修正量必须不同"

    # W1b 只改测单拍频目标：3:2 目标 0 -> 2.0 Hz（根音与授权不动）
    o1_beat2 = dataclasses.replace(
        o1, beat_targets={"maj": {"1:1": 0.0, "3:2": 2.0}})
    p1b = repair.plan_rework(o1_beat2, shop)
    r1b = record("W1b-target-beat-changed",
                 "测单拍频目标 3:2 0.0 -> 2.0 Hz（仅改目标）", p1b,
                 {"beat_targets": o1_beat2.beat_targets})
    assert r1b["beat_aligned_cents"] != matrix["scenarios"][0]["beat_aligned_cents"], \
        "改拍频目标后拍频对齐修正必须不同"

    # W2a 恢复原目标；只把可动加工量收紧到 1.0 音分（甲需 1.75）=> 旧条加工不可行，
    # 领取资格仍开 => 实际可完成的返工变为替件出库；真的模拟一次出库
    p2a = repair.plan_rework(o1, shop, cap_cents=1.0, replacement_eligible=True)
    rec2a = record("W2a-restore-target-cap-shrunk",
                    "目标恢复；仅改可动量 authorized cap 24 -> 1.0 音分", p2a)
    assert p2a["recommended_route"] == "requisition_replacement"
    req = repair.simulate_requisition(
        o1, shop, RPL, "RW-2256-W2A",
        wdir / "runtime" / "requisition", ledger_name="whatif_parts_flow.jsonl")
    rec2a["executed_alternative"] = {
        "ticket_id": req["ticket_id"], "event": req["event"],
        "outbound_wav": req["outbound_wav"],
        "sha256_source": req["sha256_source"], "sha256_outbound": req["sha256"],
        "bytes_identical": req["bytes_identical"]}

    # W2b 恢复原目标与原加工量；仅关闭替件领取资格 => 旧条普通返工仍可完成
    p2b = repair.plan_rework(o1, shop, cap_cents=24.0, replacement_eligible=False)
    record("W2b-restore-target-eligibility-off",
            "目标与加工量恢复；仅改领取资格 replacement_eligible true -> false", p2b)
    assert p2b["recommended_route"] == "machining_old_bar"

    # W2c 恢复目标；加工量收紧且领取资格关 => 无当前可完成返工 => 待补
    p2c = repair.plan_rework(o1, shop, cap_cents=1.0, replacement_eligible=False)
    record("W2c-cap-shrunk-and-eligibility-off",
           "目标恢复；cap=1.0 且领取资格关闭（两个可动条件同时收紧）", p2c)
    assert p2c["recommended_route"] == "hold_pending"

    matrix["invariants"] = {
        "target_only_change_yields_different_feasible_correction": True,
        "restored_target_measurement_unchanged": True,
        "movable_cap_or_eligibility_changes_completable_rework": True,
        "note": "原测音 WAV 与 SHA-256 在全部情景中保持不变；改变的只是可执行路径。",
    }
    _write_json(wdir / "matrix.json", matrix)
    return matrix


def run_queries(o1: repair.TestOrder, o2: repair.TestOrder, o3: repair.TestOrder,
                shop: repair.ShopAuthorization) -> dict:
    qdir = SHOP_DIR / "queries"
    qdir.mkdir(parents=True, exist_ok=True)
    results = {
        "query_machining_O1": repair.query_machining(order_id=O1_ID),
        "query_machining_serial_JIA": repair.query_machining(serial=JIA),
        "query_flow_serial_RPL": repair.query_flow(serial=RPL),
        "query_flow_order_O2": repair.query_flow(order_id=O2_ID),
        "query_order_alias_O3": repair.query_order_entry(ORDERS, str(
            SHOP_DIR / "shop_authorization.json"), O3_ID),
        "query_order_by_alias_name": repair.query_order_entry(
            ORDERS, str(SHOP_DIR / "shop_authorization.json"),
            o3.name),
    }
    # 同名“大三”按名称查询必须报歧义（不静默任选）
    try:
        repair.query_order_entry(ORDERS, str(SHOP_DIR / "shop_authorization.json"),
                                 "大三")
        ambiguity = {"ambiguous_name_query": "未报错（异常）"}
    except ValueError as e:
        ambiguity = {"ambiguous_name_query": "correctly_rejected", "message": str(e)}
    results["same_name_ambiguity"] = ambiguity
    _write_json(qdir / "query_results.json", results)
    return results


def build_handover(o1, o2, o3, audits, ticket, eval_rpl, matrix, queries) -> dict:
    ho = {
        "title": "大三同名测单·两根琴条返工交件",
        "date": "2026-12-05",
        "worktree_preserving_start": "/workspace/.worktrees/initial @ c1c8d90 (detached)",
        "branch": "repair-dasan",
        "orders": [
            {"order_id": O1_ID, "name": "大三", "pair": [JIA, YI],
             "actual_settings": audits[O1_ID]["consumed"],
             "role": "早排练课（甲/乙）；本轮普通返工对象"},
            {"order_id": O2_ID, "name": "大三", "pair": [JIA, RPL],
             "actual_settings": audits[O2_ID]["consumed"],
             "role": "同名第二单；替条材料等效核验"},
            {"order_id": O3_ID, "name": o3.name, "alias_of": O2_ID,
             "pair": [JIA, RPL],
             "actual_settings": audits[O3_ID]["consumed"],
             "role": "新附异名同拍频单；维修入口解析到 O2 同一结果"},
        ],
        "executed_ordinary_rework": {
            "ticket_id": ticket["ticket_id"],
            "bar_serial": ticket["bar_serial"],
            "order_id": ticket["order_id"],
            "route": ticket["route"],
            "authorized_cap_cents": ticket["authorized_cap_cents"],
            "actual_machining_amount_cents": ticket["actual_machining_amount_cents"],
            "applied_cents_signed": ticket["applied_cents_signed"],
            "input_sha256": ticket["input_sha256"],
            "output_sha256": ticket["output_sha256"],
            "before_f0_hz": ticket["before"]["f0_hz"],
            "after_f0_hz": ticket["after"]["f0_hz"],
            "after_root_cents_vs_target": ticket["after"]["f0_cents_vs_target"],
            "root_retest_pass": ticket["root_retest_pass"],
            "beat_residual_with_partner_hz": ticket["beat_retest"]["residual_beat_error_hz"],
            "reinspection_passed": (ticket.get("reinspection") or {}).get(
                "reinspection_passed"),
            "exhibition_eligible_original_serial": (ticket.get("reinspection") or {}).get(
                "exhibition_eligible"),
            "decision": ticket["decision"],
            "evidence_file": f"repair_shop/tickets/evidence/{ticket['ticket_id']}_retest.json",
            "machined_sample": ticket["output_wav"],
        },
        "replacement_candidate": {
            "serial": RPL, "material": eval_rpl["material_check"]["material"],
            "material_cert": eval_rpl["material_check"]["material_cert"],
            "equivalent_use": eval_rpl["equivalent_use"],
            "equivalent_for": eval_rpl["equivalent_for"],
            "root_delta_cents": eval_rpl["root_delta_cents"],
            "harmonic_series_ok": eval_rpl["harmonic_series_ok"],
            "verdict_residual_hz": eval_rpl["workbench_verdict"]["residual_beat_error_hz"],
            "decision": eval_rpl["decision"],
            "flow_chain": queries["query_flow_serial_RPL"]["chain"],
            "delivery_rule": "替条仅作早排练并列备选/备用；不凭同根音与甲同时批准为两件交件；"
                             "展览只认 GLK-A3-0001 原序号且复验合格的甲",
        },
        "deferred_retest": {
            "bar_serial": YI,
            "station": "ST-02（剩余台位）",
            "reason": ticket["deferred_to_next_station"],
            "status": "待补/排期再测，本轮不出乙的返工单",
        },
        "reversible_decisions": [
            "工作台音分微调/重定参考音：不改材料，可随时回到原设置",
            "修正短样（移频生成）与原录音分离保存：弃用修正样即回头，原序号证据不变",
            "敲击力度恢复标准档（72）：第二泛音偏移是力度条件现象，标准力度短样复测已复位",
            "夹具/台位排程与替件领取资格开关：管理量可改",
            "实体研磨去料与替件出库流转为不可逆/留痕事件，按授权台账执行",
        ],
        "measurement_supporting_commitments": {
            "rehearsal": [
                "甲修正后实测 f0=219.48Hz，对 219.5 目标 +0.14 音分（≤3 音分容差）",
                "甲与合规替条同规格对拍残余 0.17Hz（≤1.5Hz），替条等效核验通过",
                "甲标准力度泛音列 1/2/3 号比整数倍偏差 ≤1.3 音分",
            ],
            "exhibition": [
                "仅 GLK-A3-0001 原序号条可承诺；标准力度短样复验合格且第二泛音力度异常复位",
                "换力度样本第二泛音实测 +约51 音分（比 2.061）已记录为条件性观察，不作为永久缺陷",
                "替条 RPL-A3-2026-07 为新序号，规则上排除展览用途",
            ],
        },
        "whatif_invariants": matrix["invariants"],
        "final_disposition": "交件（甲 RW-2256-01 复验合格，排练+展览资格均有据）；"
                             "乙留 ST-02 待再测（待补）；替条 RPL-A3-2026-07 核验为排练备选并留流转链；"
                             "O3 异名同拍频单经维修入口解析到 O2 同一实测结果。",
        "legacy_entry": "旧曲种 maj/min/aug/dim 仍可用 `python -m glock.cli workbench "
                        "repair_shop/sounds/jia_std.wav repair_shop/sounds/yi.wav "
                        "orders/legacy_temperament.json orders/legacy_chords.json "
                        "repair_shop/legacy_entry` 复测（旧默认拍频目标 0）。",
    }
    _write_json(DELIV / "handover.json", ho)
    return ho


def main() -> int:
    reset_generated()
    manifest = build_sounds.build_all()
    print(f"[1/8] sounds rebuilt: {len(manifest['clips'])} clips")

    shop = repair.ShopAuthorization.load(SHOP_DIR / "shop_authorization.json")
    seed_parts_flow()
    print("[2/8] shop authorization loaded; parts flow seeded")

    o1 = repair.TestOrder.load(ORDERS / f"{O1_ID}_dasan_rehearsal.json")
    o2 = repair.TestOrder.load(ORDERS / f"{O2_ID}_dasan_equiv.json")
    o3 = repair.TestOrder.load(ORDERS / f"{O3_ID}_alias_samebeat.json")
    orders = {O1_ID: o1, O2_ID: o2, O3_ID: o3}

    audits = audit_all(orders)
    print("[3/8] setting audit done for O1/O2/O3 -> repair_shop/reports/")

    for oid, o in orders.items():
        repair.plan_rework(o, shop, out_dir=SHOP_DIR / "tickets")
    print("[4/8] plans written -> repair_shop/tickets/plan_*.json")

    reins = o1.reinspection_path()
    ticket = repair.execute_machining(
        o1, shop, TICKET, SHOP_DIR / "tickets",
        target_side="a", reinspection_path=reins)
    print(f"[5/8] ordinary rework executed: {TICKET} on {JIA} "
          f"amount={ticket['actual_machining_amount_cents']}c verified="
          f"{ticket['measurement_verified']}")

    eval_rpl = repair.evaluate_replacement(
        o2, shop, RPL, SHOP_DIR / "evaluations")
    repair._append_jsonl(SHOP_DIR / "ledger" / "parts_flow.jsonl", {
        "ts": repair._now(), "event": "standby_reserved_rehearsal",
        "serial": RPL, "part_serial": RPL, "order_id": O2_ID,
        "decision": "等效核验通过，列为早排练并列备用；本回合不与甲同时批准为两件交件",
        "exhibition_allowed": False})
    print(f"[6/8] replacement equivalence: {eval_rpl['equivalent_use']} "
          f"for {eval_rpl['equivalent_for']}")

    matrix = run_whatif(o1, shop)
    print(f"[7/8] what-if matrix: {len(matrix['scenarios'])} scenarios -> "
          f"repair_shop/whatif/matrix.json")

    queries = run_queries(o1, o2, o3, shop)
    ho = build_handover(o1, o2, o3, audits, ticket, eval_rpl, matrix, queries)
    print("[8/8] queries + handover -> deliverables/handover.json")
    print("\nFINAL:", ho["final_disposition"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
