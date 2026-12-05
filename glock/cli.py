"""命令行入口（演示/手工操作用；自动化验证走 tests/）。

子命令：
  build-bank   渲染工厂母库
  make-license 生成一份外借授权 JSON
  export       按授权导出路线 A / B（或两者）
  workbench    对两根琴条录音做调律判断并合成伴奏
  reader       普通 WAV 读器对比报告
  retune       对 B 路片段做限域移频
  repair       正常维修入口：测单审计/返工规划/模拟加工复测/替件流转查询
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import bank, exporter, reader, repair, synth, workbench
from .dsp import read_wav, write_wav
from .tuning import Temperament


def _write_json(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="glock")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build-bank")
    b.add_argument("root")
    b.add_argument("--variant", default="A")
    b.add_argument("--retained", default="", help="逗号分隔的保留音 MIDI")

    ml = sub.add_parser("make-license")
    ml.add_argument("path")
    ml.add_argument("--notes", required=True,
                    help="midi:层 列表，如 60:0,1,2;62:0,1,2,3")
    ml.add_argument("--tails", default="")
    ml.add_argument("--max-shift", type=float, default=50.0)

    e = sub.add_parser("export")
    e.add_argument("bank_root")
    e.add_argument("license_json")
    e.add_argument("out_dir")
    e.add_argument("--route", choices=["A", "B", "both"], default="both")

    w = sub.add_parser("workbench")
    w.add_argument("wav_a")
    w.add_argument("wav_b")
    w.add_argument("temperament_json")
    w.add_argument("chords_json", help='[{"root":60,"shape":"maj"}, ...]')
    w.add_argument("out_dir")

    r = sub.add_parser("reader")
    r.add_argument("wav_a")
    r.add_argument("wav_b")

    rt = sub.add_parser("retune")
    rt.add_argument("in_wav")
    rt.add_argument("out_wav")
    rt.add_argument("cents", type=float)
    rt.add_argument("--max-shift", type=float, default=50.0)

    # 正常维修入口：测单审计 / 返工规划 / 模拟加工+复测 / 替件核验出库 / 台账查询
    rp = sub.add_parser("repair", help="维修台：测单审计、返工单、加工与替件流转查询")
    rp_sub = rp.add_subparsers(dest="repair_cmd", required=True)

    ri = rp_sub.add_parser("intake", help="沿原工作台审计一份测单实际取用的设置")
    ri.add_argument("order_json")
    ri.add_argument("--shop", default=None)
    ri.add_argument("--out", default="repair_shop/reports")

    rpl = rp_sub.add_parser("plan", help="按授权与实测生成返工规划（不执行）")
    rpl.add_argument("order_json")
    rpl.add_argument("--shop", default=None)
    rpl.add_argument("--target-side", choices=["a", "b"], default="a")
    rpl.add_argument("--cap-cents", type=float, default=None)
    rpl.add_argument("--replacement-eligible", choices=["true", "false"],
                     default=None)
    rpl.add_argument("--out", default="repair_shop/tickets")

    rm = rp_sub.add_parser("machine", help="模拟旧条加工并做短样复测、登记台账")
    rm.add_argument("order_json")
    rm.add_argument("--shop", default=None)
    rm.add_argument("--ticket", required=True)
    rm.add_argument("--target-side", choices=["a", "b"], default="a")
    rm.add_argument("--cents", type=float, default=None,
                    help="覆盖规划音分（仍受授权上限约束）")
    rm.add_argument("--reinspection", default=None,
                   help="原序号琴条标准力度短样复测 WAV")
    rm.add_argument("--out", default="repair_shop/tickets")

    rce = rp_sub.add_parser("check-replacement", help="按已知材料核验替条等效用途")
    rce.add_argument("order_json")
    rce.add_argument("--shop", default=None)
    rce.add_argument("--serial", required=True)
    rce.add_argument("--out", default="repair_shop/evaluations")

    rq = rp_sub.add_parser("requisition", help="模拟合规替件领件出库并登记流转")
    rq.add_argument("order_json")
    rq.add_argument("--shop", default=None)
    rq.add_argument("--serial", required=True)
    rq.add_argument("--ticket", required=True)
    rq.add_argument("--out", default="repair_shop/requisitions")

    rrt = rp_sub.add_parser("retest", help="对具名琴条短声出实测复测据")
    rrt.add_argument("wav")
    rrt.add_argument("--serial", required=True)
    rrt.add_argument("--role", default="")
    rrt.add_argument("--force-label", default="")
    rrt.add_argument("--target-hz", type=float, default=None)

    rqm = rp_sub.add_parser("query-machining", help="查询真加工量台账")
    rqm.add_argument("--order", default=None)
    rqm.add_argument("--serial", default=None)
    rqm.add_argument("--ledger", default=None)

    rqf = rp_sub.add_parser("query-flow", help="查询替件流转事件链")
    rqf.add_argument("--order", default=None)
    rqf.add_argument("--serial", default=None)
    rqf.add_argument("--flow", default=None)

    rqo = rp_sub.add_parser("query-order", help="按测单号/名称综合查询（含异名同拍频解析）")
    rqo.add_argument("order_id_or_name")
    rqo.add_argument("--orders-dir", default="orders")
    rqo.add_argument("--shop", default=None)

    args = p.parse_args(argv)

    if args.cmd == "build-bank":
        retained = [int(x) for x in args.retained.split(",") if x]
        bank.build_factory_bank(args.root, variant_tag=args.variant,
                                retained_notes=retained)
        print("factory bank written:", args.root)
        return 0

    if args.cmd == "make-license":
        notes = {}
        for item in args.notes.split(";"):
            if not item:
                continue
            midi, layers = item.split(":")
            notes[int(midi)] = [int(x) for x in layers.split(",")]
        tails = {int(x) for x in args.tails.split(",") if x}
        lic = bank.License(name=os.path.basename(args.path), notes=notes,
                           tails=tails, max_cents_shift=args.max_shift)
        lic.save(args.path)
        print("license written:", args.path)
        return 0

    if args.cmd == "export":
        lic = bank.License.load(args.license_json)
        mat = bank.open_loaned_materials(args.bank_root, lic)
        if args.route == "A":
            exporter.export_route_a(mat, args.out_dir)
        elif args.route == "B":
            exporter.export_route_b(mat, args.out_dir)
        else:
            exporter.export_both(mat, args.out_dir)
        print("export written:", args.out_dir)
        return 0

    if args.cmd == "workbench":
        with open(args.temperament_json, encoding="utf-8") as f:
            temp_spec = json.load(f)
        with open(args.chords_json, encoding="utf-8") as f:
            chord_specs = json.load(f)
        os.makedirs(args.out_dir, exist_ok=True)
        report = workbench.run_workbench(args.wav_a, args.wav_b, temp_spec,
                                         chord_specs)
        _write_json(report, os.path.join(args.out_dir, "report.json"))
        from .analysis import analyze_bar
        from .tuning import load_temperament
        a = analyze_bar(args.wav_a, "bar_A")
        b = analyze_bar(args.wav_b, "bar_B")
        temp = load_temperament(temp_spec)
        for i, spec in enumerate(chord_specs):
            v = workbench.judge_chord(a, b, spec["root"], spec["shape"], temp)
            workbench.render_accompaniment(
                a, b, v, temp,
                os.path.join(args.out_dir, f"accomp_{i}.wav"))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "reader":
        print(json.dumps(reader.reader_report(args.wav_a, args.wav_b),
                         ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "retune":
        sr, data = read_wav(args.in_wav)
        shifted = exporter.retune_segment(data, args.cents, args.max_shift)
        write_wav(args.out_wav, sr, shifted)
        print("retuned:", args.out_wav)
        return 0

    if args.cmd == "repair":
        try:
            return _run_repair(args)
        except (ValueError, KeyError, PermissionError) as e:
            # 维修入口的领域错误（同名歧义、找不到单/件、越权加工/出库）
            # 以结构化错误返回，不抛堆栈
            print(json.dumps({"ok": False, "error_type": type(e).__name__,
                              "error": str(e)}, ensure_ascii=False),
                  file=sys.stderr)
            return 2

    return 1


def _run_repair(args) -> int:
    """``glock repair ...`` 正常维修入口的分发。"""
    rc = args.repair_cmd
    if rc == "intake":
        order = repair.TestOrder.load(args.order_json)
        audit = repair.audit_order(order)
        os.makedirs(args.out, exist_ok=True)
        out_path = os.path.join(args.out, f"audit_{order.order_id}.json")
        _write_json(audit, out_path)
        print(json.dumps({
            "order_id": order.order_id, "name": order.name,
            "consumed": audit["consumed"],
            "audit_file": out_path}, ensure_ascii=False, indent=2))
        return 0

    if rc == "plan":
        order = repair.TestOrder.load(args.order_json)
        shop = repair.ShopAuthorization.load(args.shop)
        elig = None if args.replacement_eligible is None else (
            args.replacement_eligible == "true")
        plan = repair.plan_rework(
            order, shop, target_side=args.target_side,
            cap_cents=args.cap_cents, replacement_eligible=elig,
            out_dir=args.out)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    if rc == "machine":
        order = repair.TestOrder.load(args.order_json)
        shop = repair.ShopAuthorization.load(args.shop)
        rec = repair.execute_machining(
            order, shop, args.ticket, args.out,
            target_side=args.target_side, cents_override=args.cents,
            reinspection_path=args.reinspection)
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    if rc == "check-replacement":
        order = repair.TestOrder.load(args.order_json)
        shop = repair.ShopAuthorization.load(args.shop)
        res = repair.evaluate_replacement(
            order, shop, args.serial, args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if rc == "requisition":
        order = repair.TestOrder.load(args.order_json)
        shop = repair.ShopAuthorization.load(args.shop)
        rec = repair.simulate_requisition(
            order, shop, args.serial, args.ticket, args.out)
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    if rc == "retest":
        ev = repair.measure_bar(args.wav, args.serial, role=args.role,
                                 force_label=args.force_label,
                                 target_hz=args.target_hz)
        print(json.dumps(ev, ensure_ascii=False, indent=2))
        return 0

    if rc == "query-machining":
        res = repair.query_machining(order_id=args.order, serial=args.serial,
                                      ledger=args.ledger)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if rc == "query-flow":
        res = repair.query_flow(order_id=args.order, serial=args.serial,
                                flow=args.flow)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if rc == "query-order":
        res = repair.query_order_entry(args.orders_dir, args.shop,
                                      args.order_id_or_name)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
