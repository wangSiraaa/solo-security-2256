"""维修台情景测试：同名“大三”测单的设置审计、授权-目标 what-if、
旧条普通返工的模拟加工与实测闭环、替件材料等效与用途门控、
异名同拍频解析、同名歧义拒绝、旧入口旧默认兼容。

与既有 19 个测试一样全部使用确定性合成夹具（tests.helpers 的共享缓存），
不依赖 repair_shop/ 下的交件产物。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

from glock import cli, repair, synth
from glock.dsp import write_wav
from tests.helpers import TEST_CHORDS, bar_paths, build_once


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


class RepairScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = build_once().name
        cls.paths = bar_paths(cls.root)
        cls.tmp = tempfile.mkdtemp(prefix="repair_scenario_")
        cls.orders_dir = os.path.join(cls.tmp, "orders")
        cls.shop_dir = os.path.join(cls.tmp, "shop")
        os.makedirs(cls.orders_dir, exist_ok=True)
        os.makedirs(cls.shop_dir, exist_ok=True)

        # 一根按已知材料规格（A3=219.5，整数泛音模板）渲染的合规替条短样
        rpl = synth.render_bar(
            219.5, velocity=96, midi=57, duration=0.8,
            ratio_override={1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0},
            seed=777001, decay_scale=1.0)
        cls.rpl_wav = os.path.join(cls.tmp, "rpl_test.wav")
        write_wav(cls.rpl_wav, synth.SR, rpl)

        # 原序号琴条的标准力度短样复测（新敲击种子，与原始录音不同字节）
        restrike = synth.render_bar(
            220.0, velocity=72, midi=57, duration=1.2,
            ratio_override={1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0},
            seed=777002, decay_scale=1.15)
        cls.restrike_wav = os.path.join(cls.tmp, "jia_restrike_test.wav")
        write_wav(cls.restrike_wav, synth.SR, restrike)

        cls.shop_json = os.path.join(cls.shop_dir, "shop_authorization.json")
        _write_json(cls.shop_json, {
            "bench_id": "TEST-BENCH", "supervisor": "测试修台管",
            "authorized_machining_cents": 24.0,
            "machining_step_cents": 0.25,
            "fixtures": [
                {"id": "FX-VBLOCK-01", "name": "V 形夹具",
                 "supports": ["cents_trim", "machining_simulation"],
                 "force_levels": [72], "available": True},
                {"id": "FX-STRIKE-02", "name": "复测击锤",
                 "supports": ["standard_force_retest"],
                 "force_levels": [72], "available": True}],
            "stations": [
                {"id": "ST-01", "name": "1 号台位", "status": "in_use",
                 "assigned_bar": "GLK-TEST-A"},
                {"id": "ST-02", "name": "2 号台位", "status": "available",
                 "reserved_for": "GLK-TEST-B"}],
            "replacement_parts": [
                {"serial": "RPL-TEST-01", "name": "测试合规替条",
                 "material": "CuSn8", "material_cert": "MAT-TEST-01",
                 "midi": 57, "nominal_hz": 219.5,
                 "ratio_template": {"1": 1.0, "2": 2.0, "3": 3.0, "4": 4.0},
                 "compliant_outbound": True, "sample": cls.rpl_wav},
                {"serial": "RPL-TEST-BAD", "name": "无合规单证替条",
                 "material": "未知合金", "material_cert": "",
                 "midi": 57, "nominal_hz": 219.5,
                 "ratio_template": {"1": 1.0, "2": 2.0, "3": 3.0},
                 "compliant_outbound": False, "sample": cls.rpl_wav}],
            "replacement_eligible": True,
            "eligible_use_cases": ["rehearsal"], "max_issue": 1})

        cls.o1_json = os.path.join(cls.orders_dir, "O1.json")
        _write_json(cls.o1_json, {
            "order_id": "T-O1", "name": "大三", "chord": {"root": 57, "shape": "maj"},
            "temperament": {"name": "meantone", "reference_midi": 57, "reference_hz": 219.5},
            "sounds": {"a": cls.paths["a"], "b": cls.paths["b"]},
            "serials": {"a": "GLK-TEST-A", "b": "GLK-TEST-B"},
            "beat_targets": {"maj": {"1:1": 0.0, "3:2": 0.0}},
            "use_case": "rehearsal",
            "reinspection_sound": cls.restrike_wav})

        cls.o2_json = os.path.join(cls.orders_dir, "O2.json")
        _write_json(cls.o2_json, {
            "order_id": "T-O2", "name": "大三", "chord": {"root": 57, "shape": "maj"},
            "temperament": {"name": "equal", "reference_midi": 57, "reference_hz": 219.5},
            "sounds": {"a": cls.paths["a"], "b": cls.rpl_wav},
            "serials": {"a": "GLK-TEST-A", "b": "RPL-TEST-01"},
            "beat_targets": {"maj": {"1:1": 0.0, "3:2": 0.9}},
            "use_case": "rehearsal"})

        cls.o3_json = os.path.join(cls.orders_dir, "O3_alias.json")
        _write_json(cls.o3_json, {
            "order_id": "T-O3-ALIAS", "name": "异名同拍频复核单",
            "chord": {"root": 57, "shape": "maj"},
            "temperament": {"name": "equal", "reference_midi": 57, "reference_hz": 219.5},
            "sounds": {"a": cls.paths["a"], "b": cls.rpl_wav},
            "serials": {"a": "GLK-TEST-A", "b": "RPL-TEST-01"},
            "beat_targets": {"maj": {"1:1": 0.0, "3:2": 0.9}},
            "use_case": "rehearsal", "alias_of": "T-O2"})

        cls.shop = repair.ShopAuthorization.load(cls.shop_json)

    def test_01_audit_uses_actual_entered_settings_not_label(self):
        o1 = repair.TestOrder.load(self.o1_json)
        a1 = repair.audit_order(o1)
        c1 = a1["consumed"]
        self.assertEqual(a1["declared_name"], "大三")
        self.assertEqual(c1["chord_root_midi"], 57)
        self.assertEqual(c1["temperament"]["reference_hz"], 219.5)
        self.assertEqual(c1["beat_targets_actually_used"], {"1:1": 0.0, "3:2": 0.0})

        o2 = repair.TestOrder.load(self.o2_json)
        a2 = repair.audit_order(o2)
        self.assertEqual(a2["consumed"]["beat_targets_actually_used"],
                         {"1:1": 0.0, "3:2": 0.9})
        # 同名标签不参与计算：两份报告根音/形状一致，但实际取用的拍频目标不同
        self.assertEqual(a1["consumed"]["shape"], "maj")
        self.assertNotEqual(
            a1["consumed"]["beat_targets_actually_used"],
            a2["consumed"]["beat_targets_actually_used"])

    def test_02_target_only_change_maps_to_different_correction(self):
        import dataclasses
        o1 = repair.TestOrder.load(self.o1_json)
        p0 = repair.plan_rework(o1, self.shop)
        d0 = p0["old_bar_path"]["root_trim_cents_signed"]

        o_root = dataclasses.replace(
            o1, temperament={"name": "equal", "reference_midi": 57, "reference_hz": 220.0})
        p1 = repair.plan_rework(o_root, self.shop)
        d1 = p1["old_bar_path"]["root_trim_cents_signed"]
        self.assertNotEqual(d0, d1)                       # 同授权、改目标 => 不同修正
        self.assertTrue(p1["old_bar_path"]["within_authorization"])

        o_beat = dataclasses.replace(
            o1, beat_targets={"maj": {"1:1": 0.0, "3:2": 2.0}})
        pb = repair.plan_rework(o_beat, self.shop)
        self.assertNotEqual(
            pb["old_bar_path"]["beat_aligned_plan"]["adjust_cents"],
            p0["old_bar_path"]["beat_aligned_plan"]["adjust_cents"])

    def test_03_movable_cap_and_eligibility_change_completable_route(self):
        o1 = repair.TestOrder.load(self.o1_json)
        # 甲实测偏差约 1.8 音分：cap=1 收紧后旧条加工不可行，资格开 => 替件
        p_repl = repair.plan_rework(o1, self.shop, cap_cents=1.0,
                                    replacement_eligible=True)
        self.assertEqual(p_repl["recommended_route"], "requisition_replacement")
        self.assertFalse(p_repl["old_bar_path"]["within_authorization"])
        # 资格关 + cap 小 => 待补
        p_hold = repair.plan_rework(o1, self.shop, cap_cents=1.0,
                                    replacement_eligible=False)
        self.assertEqual(p_hold["recommended_route"], "hold_pending")
        # 恢复 cap 与资格 => 旧条普通返工仍可完成（原测音始终有效）
        p_old = repair.plan_rework(o1, self.shop, cap_cents=24.0,
                                   replacement_eligible=False)
        self.assertEqual(p_old["recommended_route"], "machining_old_bar")

    def test_04_machining_execution_retest_and_ledger(self):
        o1 = repair.TestOrder.load(self.o1_json)
        out = os.path.join(self.tmp, "ticket_out")
        rec = repair.execute_machining(
            o1, self.shop, "T-RW-1", out,
            reinspection_path=self.restrike_wav)
        self.assertEqual(rec["bar_serial"], "GLK-TEST-A")
        self.assertTrue(rec["measurement_verified"])
        self.assertTrue(rec["root_retest_pass"])
        self.assertLess(abs(rec["after"]["f0_cents_vs_target"]), repair.ROOT_TOL_CENTS)
        self.assertAlmostEqual(rec["actual_machining_amount_cents"],
                               abs(rec["applied_cents_signed"]), places=6)
        self.assertLessEqual(rec["actual_machining_amount_cents"], 24.0 + 1e-9)
        self.assertTrue(rec["reinspection"]["reinspection_passed"])
        self.assertTrue(rec["reinspection"]["exhibition_eligible"])
        self.assertTrue(os.path.exists(rec["output_wav"]))
        self.assertNotEqual(rec["input_sha256"], rec["output_sha256"])
        # 台账可经正常查询入口读到真实加工量
        ledger = os.path.join(self.shop_dir, "ledger", "machining_ledger.jsonl")
        q = repair.query_machining(order_id="T-O1", ledger=ledger)
        self.assertEqual(len(q["records"]), 1)
        self.assertEqual(q["total_actual_machining_cents"],
                         rec["actual_machining_amount_cents"])
        # 越权加工必须被双重闸门拒绝
        with self.assertRaises(PermissionError):
            repair.execute_machining(o1, self.shop, "T-RW-OVER",
                                     os.path.join(self.tmp, "over_out"),
                                     cents_override=99.0)

    def test_05_replacement_equivalence_supports_rehearsal_only(self):
        o2 = repair.TestOrder.load(self.o2_json)
        res = repair.evaluate_replacement(
            o2, self.shop, "RPL-TEST-01",
            out_dir=os.path.join(self.tmp, "eval_out"))
        self.assertTrue(res["equivalent_use"], res["harmonic_messages"])
        self.assertEqual(res["equivalent_for"], ["rehearsal"])
        self.assertIn("展览", res["decision"])
        # 无合规资格的替件直接拒绝
        with self.assertRaises(PermissionError):
            repair.evaluate_replacement(o2, self.shop, "RPL-TEST-BAD")
        flow = os.path.join(self.shop_dir, "ledger", "parts_flow.jsonl")
        qf = repair.query_flow(serial="RPL-TEST-01", flow=flow)
        self.assertIn("equivalence_checked", qf["chain"])

    def test_06_alias_same_beat_resolves_and_same_name_is_ambiguous(self):
        # 异名同拍频单经综合入口按别名链+具名序号归集到同一加工/流转记录
        entry = repair.query_order_entry(
            self.orders_dir, self.shop_json, "T-O3-ALIAS")
        self.assertTrue(entry["alias"]["same_root_temperament_beat_sounds"])
        self.assertTrue(entry["alias"]["label_differs_only"])
        self.assertIn("T-O2", entry["machining_query"]["scope_order_ids"])
        # test_04 的加工票按琴条序号 GLK-TEST-A 归集到
        self.assertEqual(entry["machining_query"]["tickets"], ["T-RW-1"])
        self.assertIn("equivalence_checked", entry["flow_query"]["chain"])
        # 按异名也能唯一解析
        by_name = repair.resolve_order(self.orders_dir, "异名同拍频复核单")
        self.assertEqual(by_name.order_id, "T-O3-ALIAS")
        # 两份都叫“大三” => 名称查询必须报歧义并列出单号
        with self.assertRaises(ValueError) as cm:
            repair.resolve_order(self.orders_dir, "大三")
        self.assertIn("T-O1", str(cm.exception))
        self.assertIn("T-O2", str(cm.exception))

    def test_07_legacy_chords_still_default_to_zero_beat_and_cli_works(self):
        # 旧曲种四类、旧默认（无 beat_targets）：报告仍可出，目标拍频全 0
        temp = {"name": "meantone", "reference_midi": 57, "reference_hz": 219.5}
        report = repair.workbench.run_workbench(
            self.paths["a"], self.paths["b"], temp, TEST_CHORDS)
        self.assertEqual(len(report["verdicts"]), len(TEST_CHORDS))
        for v in report["verdicts"]:
            for co in v["coincidences"]:
                self.assertEqual(co["beat_target_hz"], 0.0)
        # 新维修入口 CLI 可查询台账（stdout 为 JSON）
        ledger = os.path.join(self.shop_dir, "ledger", "machining_ledger.jsonl")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["repair", "query-machining", "--order", "T-O1",
                           "--ledger", ledger])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["records"][0]["ticket_id"], "T-RW-1")


if __name__ == "__main__":
    unittest.main()
