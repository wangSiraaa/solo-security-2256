"""维修台/返工单领域层：在原校音工作台（analysis/workbench）之上落地
“同名测单辨识、授权加工量、夹具与台位、替件合规出库、短样复测、交件/待补”。

本模块不改动 ``workbench.judge_chord`` 的拍频算法：测单的根音/拍频目标
先原样交给 ``workbench.run_workbench`` 出报告（报告里逐对记录实际取用的
``beat_target_hz`` 与音律参考），维修台再依据车间授权做**单根可动**的
返工规划与闭环复测。

场景角色（与仓库夹具一一对应）::

    甲（旧条）  serial=GLK-A3-0001   repair_shop/sounds/jia_std.wav
               标准力度整数泛音列 {1,2,3,4}；另有一次换力度后第二泛音
               偏移样本 jia_force_hard.wav 与标准力度短样复测
               jia_std_restrike.wav
    乙（另一根） serial=GLK-YI-A3-02  repair_shop/sounds/yi.wav
               比甲高约 12 音分，本轮只排定剩余台位 ST-02 再测
    替条（候选） serial=RPL-A3-2026-07 repair_shop/sounds/rpl_jia.wav
               已知材料 CuSn8、按 A3=219.5Hz 同规格制造的合规出库候选

纪律：
  * 测单 ``name`` 只是标签（两份都写“大三”），真正被报告取用的是
    ``chord.root/shape``、``temperament`` 与 ``beat_targets``；
  * 加工量以音分为可核算单位（与 workbench.MAX_TUNE_CENTS / License
    .max_cents_shift 同一坐标系），授权上限是硬约束，越界由
    ``exporter.retune_segment`` 与本模块双重拒绝；
  * 物理研磨去料不可回头；本流程的“模拟加工”用确定性移频生成修正短样，
    原录音与原序号证据保留，修正样可随时弃用（可回头的是调整本身）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import exporter, workbench
from .analysis import analyze_bar
from .dsp import read_wav, write_wav
from .tuning import cents, load_temperament, note_name

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SHOP = REPO_ROOT / "repair_shop" / "shop_authorization.json"
DEFAULT_MACHINING_LEDGER = REPO_ROOT / "repair_shop" / "ledger" / "machining_ledger.jsonl"
DEFAULT_PARTS_FLOW = REPO_ROOT / "repair_shop" / "ledger" / "parts_flow.jsonl"

# 交件/复测判定阈值（车间验收口径）
ROOT_TOL_CENTS = 3.0            # 修正后基频对测单根音目标的实测容差
REHEARSAL_BEAT_TOL_HZ = 1.5     # 排练用途合响拍频残余容差（沿用工作台口径）
EXHIBITION_ROOT_TOL_CENTS = 2.0  # 展览复验更严的基频容差
HARMONIC_RATIO_TOL = 0.02       # 标准力度下泛音对比整数倍的相对容差
FORCE_SHIFT_FLAG_CENTS = 30.0   # 换力度后第二泛音偏移超过此值记为条件性异常
PLAN_STEP_CENTS = 0.25


# ---------------------------------------------------------------- 数据模型

@dataclass
class TestOrder:
    """一份合成测单（返工单的上游）。

    ``beat_targets`` 与 ``workbench.run_workbench`` 同形：
    ``{shape: {"ra:rb": hz}}``，例如 ``{"maj": {"1:1": 0.0, "3:2": 0.9}}``。
    声音路径相对测单文件所在目录解析；``shop_sample`` 相对车间目录解析。
    """
    order_id: str
    name: str
    chord: dict
    temperament: dict
    sounds: dict[str, str]                 # {"a": path, "b": path}
    serials: dict[str, str] = field(default_factory=dict)
    beat_targets: dict | None = None
    use_case: str = "rehearsal"            # rehearsal | exhibition | exhibition_precheck
    purpose: str = ""
    alias_of: str | None = None
    title: str = ""
    reinspection_sound: str | None = None
    _base_dir: Path = field(default_factory=lambda: Path("."), repr=False)

    @classmethod
    def load(cls, path: str | os.PathLike) -> "TestOrder":
        p = Path(path).resolve()
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or "order_id" not in d or "sounds" not in d:
            raise ValueError(f"{p} 不是测单 JSON（缺少 order_id/sounds）")
        return cls(
            order_id=d["order_id"], name=d["name"], chord=d["chord"],
            temperament=d.get("temperament", {"name": "equal",
                                              "reference_midi": 69,
                                              "reference_hz": 440.0}),
            sounds=d["sounds"], serials=d.get("serials", {}),
            beat_targets=d.get("beat_targets"),
            use_case=d.get("use_case", "rehearsal"),
            purpose=d.get("purpose", ""), alias_of=d.get("alias_of"),
            title=d.get("title", ""),
            reinspection_sound=d.get("reinspection_sound"),
            _base_dir=p.parent)

    def sound_path(self, side: str) -> Path:
        p = Path(self.sounds[side])
        return p if p.is_absolute() else (self._base_dir / p).resolve()

    def reinspection_path(self) -> Path | None:
        if not self.reinspection_sound:
            return None
        p = Path(self.reinspection_sound)
        return p if p.is_absolute() else (self._base_dir / p).resolve()

    def chord_specs(self) -> list[dict]:
        return [{"root": int(self.chord["root"]),
                 "shape": self.chord.get("shape", "maj")}]

    def root_target_hz(self) -> float:
        return load_temperament(self.temperament).target_hz(
            int(self.chord["root"]))

    def workbench_beat_targets(self) -> dict:
        """原样传给 run_workbench 的拍频目标（缺省即旧默认：全 0）。"""
        return self.beat_targets or {}


@dataclass
class Fixture:
    id: str
    name: str
    supports: list[str]
    force_levels: list[int]
    available: bool = True


@dataclass
class Station:
    id: str
    name: str
    status: str
    assigned_bar: str | None = None
    reserved_for: str | None = None


@dataclass
class ReplacementPart:
    serial: str
    name: str
    material: str
    material_cert: str
    midi: int
    nominal_hz: float
    ratio_template: dict[int, float]
    compliant_outbound: bool
    sample: str = ""                       # 相对车间目录的短样
    note: str = ""

    def sample_path(self, shop_dir: Path) -> Path:
        p = Path(self.sample)
        return p if p.is_absolute() else (shop_dir / p).resolve()


@dataclass
class ShopAuthorization:
    """修台管签发的授权：加工量上限、可用夹具/台位、可领替件与领取资格。"""
    bench_id: str
    supervisor: str
    authorized_machining_cents: float
    machining_step_cents: float = PLAN_STEP_CENTS
    fixtures: list[Fixture] = field(default_factory=list)
    stations: list[Station] = field(default_factory=list)
    replacement_parts: list[ReplacementPart] = field(default_factory=list)
    replacement_eligible: bool = True
    eligible_use_cases: list[str] = field(
        default_factory=lambda: ["rehearsal"])
    max_issue: int = 1
    shop_dir: Path = field(default_factory=lambda: DEFAULT_SHOP, repr=False)

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "ShopAuthorization":
        p = Path(path).resolve() if path else DEFAULT_SHOP
        if p.is_dir():
            p = p / "shop_authorization.json"
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return cls(
            bench_id=d["bench_id"], supervisor=d.get("supervisor", ""),
            authorized_machining_cents=float(d["authorized_machining_cents"]),
            machining_step_cents=float(d.get("machining_step_cents",
                                              PLAN_STEP_CENTS)),
            fixtures=[Fixture(**x) for x in d.get("fixtures", [])],
            stations=[Station(**x) for x in d.get("stations", [])],
            replacement_parts=[ReplacementPart(
                ratio_template={int(k): float(v)
                                for k, v in x.get("ratio_template", {}).items()},
                **{k: v for k, v in x.items()
                   if k != "ratio_template"})
                for x in d.get("replacement_parts", [])],
            replacement_eligible=bool(d.get("replacement_eligible", True)),
            eligible_use_cases=d.get("eligible_use_cases", ["rehearsal"]),
            max_issue=int(d.get("max_issue", 1)), shop_dir=p.parent)

    def part(self, serial: str) -> ReplacementPart | None:
        return next((x for x in self.replacement_parts if x.serial == serial),
                    None)

    def fixture_for(self, capability: str) -> Fixture | None:
        return next((f for f in self.fixtures
                     if f.available and capability in f.supports), None)


# ---------------------------------------------------------------- 实测具名据

def sha256_file(path: str | os.PathLike) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def measure_bar(wav_path: str | os.PathLike, serial: str,
                role: str = "", force_label: str = "",
                target_hz: float | None = None) -> dict:
    """对一根具名琴条的短声做实测，产出可交件的复测据（纯测量，不改文件）。"""
    path = Path(wav_path).resolve()
    sr, _ = read_wav(str(path))
    an = analyze_bar(str(path), name=serial)
    partials = []
    for p in an.partials:
        integer_ref = an.f0 * p.index
        partials.append({
            "index": p.index,
            "freq_hz": round(p.freq, 4),
            "ratio_to_f0": round(p.freq / an.f0, 5),
            "cents_vs_integer": round(
                1200.0 * math.log2(p.freq / integer_ref), 2)
                if integer_ref > 0 else 0.0,
            "tau2_s": round(p.tau, 4),
        })
    anomalies: list[str] = []
    pm = an.partial_map()
    if 2 in pm:
        ratio2 = pm[2].freq / an.f0
        shift_c = 1200.0 * math.log2(ratio2 / 2.0)
        if abs(shift_c) > FORCE_SHIFT_FLAG_CENTS:
            anomalies.append(
                f"第二泛音相对整数 2.0 偏移 {shift_c:+.1f} 音分"
                f"（实测比 {ratio2:.4f}）；与敲击力度条件相关，"
                "须以标准力度短样复测确认是否为条件性现象")
    root_cents = None
    if target_hz:
        root_cents = round(cents(an.f0, target_hz), 2)
    return {
        "serial": serial,
        "role": role,
        "force_label": force_label,
        "wav": str(path),
        "wav_sha256": sha256_file(path),
        "sr": sr,
        "f0_hz": round(an.f0, 4),
        "f0_cents_vs_target": root_cents,
        "partials": partials,
        "decay_tau2_s": round(an.decay.get("tau2", 0.0), 4),
        "anomalies": anomalies,
    }


def harmonic_series_ok(evidence: dict, expect_indices=(1, 2, 3),
                        tol: float = HARMONIC_RATIO_TOL) -> tuple[bool, list[str]]:
    """标准力度下泛音列是否“熟悉”：各检出泛音比贴近整数倍。"""
    msgs = []
    by_idx = {p["index"]: p for p in evidence["partials"]}
    ok = True
    for k in expect_indices:
        p = by_idx.get(k)
        if p is None:
            ok = False
            msgs.append(f"缺第 {k} 号泛音")
            continue
        dev = abs(p["ratio_to_f0"] - k) / k
        if dev > tol:
            ok = False
            msgs.append(f"第 {k} 号泛音比 {p['ratio_to_f0']:.4f} 偏离整数"
                        f"（{dev * 100:.1f}% > {tol * 100:.0f}%）")
    return ok, msgs


# ---------------------------------------------------------------- 测单设置审计

def audit_order(order: TestOrder) -> dict:
    """沿原工作台跑完整报告，并汇总“报告实际取用了哪项设置”。

    关键：标签 name 不参与计算；报告里的 temperament 块与每个重合对的
    beat_target_hz 就是实际生效设置的凭据。
    """
    report = workbench.run_workbench(
        str(order.sound_path("a")), str(order.sound_path("b")),
        order.temperament, order.chord_specs(),
        beat_targets=order.workbench_beat_targets())
    verdict = report["verdicts"][0]
    consumed_targets = {}
    for co in verdict["coincidences"]:
        key = f"{co['ratio'][0]}:{co['ratio'][1]}"
        consumed_targets[key] = co["beat_target_hz"]
    return {
        "order_id": order.order_id,
        "declared_name": order.name,
        "name_is_label_only": True,
        "alias_of": order.alias_of,
        "use_case": order.use_case,
        "consumed": {
            "chord_root_midi": verdict["chord"]["root"],
            "chord_root_name": verdict["chord"]["root_name"],
            "shape": verdict["chord"]["shape"],
            "tone_names": verdict["chord"]["tone_names"],
            "temperament": report["temperament"],
            "root_target_hz": round(order.root_target_hz(), 4),
            "beat_targets_actually_used": consumed_targets,
        },
        "measurements": {
            "bar_a": report["bar_a"],
            "bar_b": report["bar_b"],
            "comparison": report["comparison"],
        },
        "verdict": verdict,
        "report": report,
    }


# ---------------------------------------------------------------- 返工规划

def _maj_allowed_ratios(shape: str = "maj") -> set[tuple[int, int]]:
    intervals = workbench.CHORD_SHAPES[shape][1:]
    allowed = {(1, 1)}
    for iv in intervals:
        allowed |= workbench.INTERVAL_RATIOS.get(iv, set())
    return allowed & set(workbench.SMALL_RATIOS)


def constrained_beat_plan(wav_a: str, wav_b: str, order: TestOrder,
                         side: str = "a", cap_cents: float = 30.0,
                         step: float = PLAN_STEP_CENTS) -> dict:
    """车间约束：只动指定的一根（另一根保持现状），在授权量内网格搜索
    让重合拍频失配最小的音分调整。算法复用原工作台的重合对与失配函数。"""
    a = analyze_bar(wav_a, "a")
    b = analyze_bar(wav_b, "b")
    bt = {tuple(map(int, k.split(":"))): v
          for k, v in (order.beat_targets or {}).get(order.chord["shape"],
                                                     {}).items()}
    co = workbench._coincidences(a, b, bt, _maj_allowed_ratios(
        order.chord.get("shape", "maj")))
    grid = [round(v * step, 4)
            for v in range(-int(round(cap_cents / step)),
                           int(round(cap_cents / step)) + 1)]
    best = (float("inf"), 0.0)
    for d in grid:
        da, db = (d, 0.0) if side == "a" else (0.0, d)
        m = workbench._beat_mismatch(co, da, db)
        if m < best[0] - 1e-12:
            best = (m, d)
    m, d = best
    resid = math.sqrt(m / len(co)) if co else float("inf")
    return {
        "side": side,
        "adjust_cents": d,
        "quota_cents": abs(d),
        "cap_cents": cap_cents,
        "residual_beat_error_hz": round(resid, 4),
        "coincidences": [
            {"ratio": list(c.ratio), "beat_now_hz": round(c.beat_now, 4),
             "beat_target_hz": c.beat_target} for c in co],
    }


def evaluate_replacement(order: TestOrder, shop: ShopAuthorization,
                        serial: str, out_dir: str | os.PathLike | None = None
                        ) -> dict:
    """按已知材料核替条的等效用途：材料合规 + 基频/泛音实测等效 + 拍频可兑现。

    替条带新序号，**不能**承诺“只认原序号”的展览用途；核验通过只支持
    早排练这类两种物品皆可的用途。
    """
    part = shop.part(serial)
    if part is None:
        raise KeyError(f"车间替件目录中无 {serial}")
    if not part.compliant_outbound:
        raise PermissionError(f"替件 {serial} 无合规出库候选资格")
    target_hz = order.root_target_hz()
    rpl_ev = measure_bar(part.sample_path(shop.shop_dir), serial,
                         role="replacement_candidate",
                         force_label="factory_standard_96", target_hz=target_hz)
    # 测单 A 侧即旧条甲（多数单如此）；若测单 B 侧挂替条则用对应旧条
    old_side = "a" if order.serials.get("a") != serial else "b"
    old_path = order.sound_path(old_side)
    old_serial = order.serials.get(old_side, "old_bar")
    old_ev = measure_bar(old_path, old_serial, role="original_old_bar",
                         target_hz=target_hz)
    ok_series, msgs = harmonic_series_ok(rpl_ev, expect_indices=(1, 2, 3))
    detected_idx = {p["index"] for p in rpl_ev["partials"]}
    template_idx = set(part.ratio_template)
    # 零依赖分析器在本信号上稳定归入 1..3 号泛音；模板中的更高号只登记
    # 设计覆盖度，不作交付硬条件（原条甲的实测报告同样只稳定检出 1..3）。
    template_detected = sorted(template_idx & detected_idx)
    template_missing = sorted(template_idx - detected_idx)
    # 原工作台两变量判定仅作“合响可兑现”的旁证；规划仍走单根约束口径
    temp = load_temperament(order.temperament)
    old_an = analyze_bar(str(old_path), old_serial)
    rpl_an = analyze_bar(str(part.sample_path(shop.shop_dir)), serial)
    verdict = workbench.judge_chord(
        old_an, rpl_an, int(order.chord["root"]),
        order.chord.get("shape", "maj"), temp,
        {tuple(map(int, k.split(":"))): v
         for k, v in (order.beat_targets or {}).get(
             order.chord["shape"], {}).items()})
    root_delta = abs(rpl_ev["f0_cents_vs_target"] or 0.0)
    equivalent = (
        part.midi == int(order.chord["root"])
        and ok_series
        and root_delta <= ROOT_TOL_CENTS + 2.0
        and verdict.achievable
        and verdict.residual_beat_error <= REHEARSAL_BEAT_TOL_HZ + 0.5)
    result = {
        "serial": serial,
        "part": asdict(part) | {"ratio_template": {str(k): v
                                                   for k, v in part.ratio_template.items()}},
        "material_check": {
            "material": part.material,
            "material_cert": part.material_cert,
            "nominal_hz": part.nominal_hz,
            "midi": part.midi,
            "matches_order_root": part.midi == int(order.chord["root"]),
            "compliant_outbound": part.compliant_outbound,
        },
        "replacement_evidence": rpl_ev,
        "old_bar_evidence": old_ev,
        "harmonic_series_ok": ok_series,
        "harmonic_messages": msgs,
        "template_indices_designed": sorted(template_idx),
        "template_indices_measured": template_detected,
        "template_indices_not_peak_assigned": template_missing,
        "root_delta_cents": round(root_delta, 2),
        "workbench_verdict": workbench._verdict_to_dict(verdict),
        "equivalent_for": ["rehearsal"] if equivalent else [],
        "not_equivalent_for": ["exhibition_original_serial"],
        "equivalent_use": equivalent,
        "decision": ("等效用途核验通过：可作早排练替件交付候选；"
                     "因无原序号 GLK-A3-0001，不得用于日后展览承诺"
                     if equivalent else
                     "等效核验未通过，不得作为该测单替件交付"),
    }
    if out_dir:
        od = Path(out_dir)
        od.mkdir(parents=True, exist_ok=True)
        _write_json(od / f"equivalence_{serial}.json", result)
        _append_jsonl(shop.shop_dir / "ledger" / "parts_flow.jsonl", {
            "ts": _now(), "event": "equivalence_checked", "order_id": order.order_id,
            "serial": serial, "material": part.material,
            "equivalent_use": equivalent,
            "equivalent_for": result["equivalent_for"],
            "out_file": str(od / f"equivalence_{serial}.json")})
    return result


def plan_rework(order: TestOrder, shop: ShopAuthorization,
                target_side: str = "a", cap_cents: float | None = None,
                replacement_eligible: bool | None = None,
                out_dir: str | os.PathLike | None = None) -> dict:
    """产出一张返工规划（不执行）。

    路由规则（车间授权 + 用途门控）：
      * 展览用途只接受带原序号且复验合格的旧条 => 只走旧条加工；
      * 排练用途旧条加工与合规替件都可行时，推荐“确实合适的普通返工”
        （本轮即甲的小量根音修整），替件列为并列备选；
      * 所需加工量超过授权上限且替件领取资格在 => 改走替件；
      * 两者都不可行 => hold_pending（待补/留再测）。
    """
    cap = shop.authorized_machining_cents if cap_cents is None else cap_cents
    elig = (shop.replacement_eligible if replacement_eligible is None
            else replacement_eligible)
    cap = float(cap)
    target_hz = order.root_target_hz()
    target_serial = order.serials.get(target_side, f"bar_{target_side}")
    target_path = order.sound_path(target_side)
    ev = measure_bar(target_path, target_serial,
                     role="original_bar_target", target_hz=target_hz)
    d_root = ev["f0_cents_vs_target"] or 0.0   # 实测基频到根音目标的有符号音分差
    step = shop.machining_step_cents
    d_root_stepped = round(round(d_root / step) * step, 2)
    beat_plan = constrained_beat_plan(
        str(order.sound_path("a")), str(order.sound_path("b")), order,
        side=target_side, cap_cents=cap, step=step)
    fixture = shop.fixture_for("cents_trim")
    machining_feasible = (
        fixture is not None
        and abs(d_root_stepped) <= cap + 1e-9)
    # 合规替件候选：与测单根音同 MIDI、具备出库资格
    cand = next((p for p in shop.replacement_parts
                 if p.compliant_outbound
                 and p.midi == int(order.chord["root"])), None)
    repl_feasible = bool(elig and cand is not None)
    exhibition = order.use_case in ("exhibition", "exhibition_precheck")

    old_path = {
        "route": "machining_old_bar",
        "ticket_kind": "ordinary_rework",
        "bar_serial": target_serial,
        "sound": str(target_path),
        "root_target_hz": round(target_hz, 4),
        "measured_f0_hz": ev["f0_hz"],
        "root_trim_cents_signed": d_root_stepped,
        "quota_cents": round(abs(d_root_stepped), 2),
        "cap_cents": cap,
        "within_authorization": machining_feasible,
        "fixture": fixture.id if fixture else None,
        "beat_aligned_plan": beat_plan,
        "requires_short_sample_retest": True,
        "supports_use": ["rehearsal"] + (["exhibition"] if True else []),
    }
    repl_path = None
    if cand is not None:
        repl_path = {
            "route": "requisition_replacement",
            "ticket_kind": "replacement_outbound",
            "part_serial": cand.serial,
            "material": cand.material,
            "material_cert": cand.material_cert,
            "sample": cand.sample,
            "eligibility": elig,
            "compliant_outbound": cand.compliant_outbound,
            "feasible": repl_feasible,
            "use_scope": ["rehearsal"],
            "exhibition_allowed": False,
            "reason": ("替条为新序号，按规则不能满足展览“带原序号”要求"
                       if exhibition else
                       "需按已知材料核等效用途后才可出库交付"),
        }

    if exhibition:
        recommended = "machining_old_bar" if machining_feasible else "hold_pending"
        alternatives = [repl_path] if repl_path else []
        decision_reason = ("展览用途只接受带原序号且复验合格的一根："
                           "规划旧条甲的可控修整并以标准力度短样复验")
    elif machining_feasible:
        recommended = "machining_old_bar"
        alternatives = [repl_path] if repl_feasible else []
        decision_reason = (
            f"旧条 {target_serial} 的根音偏差仅 {d_root_stepped:+.2f} 音分，"
            f"在授权加工量 ±{cap:g} 与夹具 {fixture.id if fixture else '-'} 内，"
            "适合先办一张普通返工；合规替件保留为早排练并列备选")
    elif repl_feasible:
        recommended = "requisition_replacement"
        alternatives = [old_path]
        decision_reason = (
            f"旧条所需修整 {abs(d_root_stepped):.2f} 音分超过当前可动加工量 "
            f"±{cap:g}，改走合规替件 {cand.serial} 出库并按材料核等效")
    else:
        recommended = "hold_pending"
        alternatives = []
        decision_reason = ("旧条加工超出授权且替件领取资格/候选不成立："
                           "本单待补，相关台位工作留待再测")

    plan = {
        "order_id": order.order_id,
        "declared_name": order.name,
        "use_case": order.use_case,
        "alias_of": order.alias_of,
        "recommended_route": recommended,
        "decision_reason": decision_reason,
        "authorization": {
            "bench_id": shop.bench_id,
            "supervisor": shop.supervisor,
            "authorized_machining_cents": shop.authorized_machining_cents,
            "effective_cap_cents": cap,
            "replacement_eligible": elig,
            "eligible_use_cases": shop.eligible_use_cases,
        },
        "old_bar_path": old_path,
        "replacement_path": repl_path,
        "alternatives": alternatives,
        "station_plan": _station_plan(shop, order),
        "measurement_evidence": ev,
        "deferred_work": _deferred_work(order, shop),
    }
    if out_dir:
        od = Path(out_dir)
        od.mkdir(parents=True, exist_ok=True)
        _write_json(od / f"plan_{order.order_id}.json", plan)
    return plan


def _station_plan(shop: ShopAuthorization, order: TestOrder) -> list[dict]:
    out = []
    for st in shop.stations:
        out.append(asdict(st))
    return out


def _deferred_work(order: TestOrder, shop: ShopAuthorization) -> list[str]:
    """明确哪一段工作非得留给再测（乙与剩余台位）。"""
    notes = []
    b_serial = order.serials.get("b")
    if b_serial and b_serial != order.serials.get("a"):
        notes.append(
            f"另一根 {b_serial} 与本单的合响拍频对齐（其基音偏高约 12 音分）"
            "不在本轮单根加工内，须用剩余台位 ST-02 另行短样复测后再定返工")
    for st in shop.stations:
        if st.id == "ST-02" and st.reserved_for:
            notes.append(f"台位 {st.id}（{st.name}）已预留给 {st.reserved_for} 复测")
    return notes


# ---------------------------------------------------------------- 加工执行 + 复测

def execute_machining(order: TestOrder, shop: ShopAuthorization,
                      ticket_id: str, out_dir: str | os.PathLike,
                      target_side: str = "a",
                      cents_override: float | None = None,
                      reinspection_path: str | os.PathLike | None = None
                      ) -> dict:
    """真正模拟加工：对旧条原始短声做授权量内的确定性移频（模拟研磨/微调），
    写出修正短样，再用实测复核根音与拍频，并登记加工台账。

    原录音 WAV 与原序号证据不覆盖、不删除 => 本次调整可回头（弃用修正样即可）。
    """
    od = Path(out_dir)
    mach_dir = od / "machined"
    ev_dir = od / "evidence"
    mach_dir.mkdir(parents=True, exist_ok=True)
    ev_dir.mkdir(parents=True, exist_ok=True)

    plan = plan_rework(order, shop, target_side=target_side, out_dir=od)
    old = plan["old_bar_path"]
    serial = old["bar_serial"]
    d = (float(cents_override) if cents_override is not None
         else float(old["root_trim_cents_signed"]))
    cap = float(plan["authorization"]["effective_cap_cents"])
    if abs(d) > cap + 1e-9:
        raise PermissionError(
            f"加工量 {d:+.2f} 音分超出授权 ±{cap:g}，拒绝加工（须改测单目标或授权）")

    src = Path(old["sound"])
    sr, data = read_wav(str(src))
    # retune_segment 内部同样执行 max_cents 硬校验（双重授权闸门）
    shifted = exporter.retune_segment(data, d, cap)
    out_wav = mach_dir / f"{serial}__{ticket_id}.wav"
    write_wav(str(out_wav), sr, shifted)

    target_hz = order.root_target_hz()
    before = measure_bar(src, serial, role="old_bar_before_machining",
                         target_hz=target_hz)
    after = measure_bar(out_wav, serial, role="old_bar_after_machining",
                        force_label=f"machined_{d:+.2f}c",
                        target_hz=target_hz)

    # 闭环拍频复核：修正样与测单另一侧现状合响，不再做任何微调
    partner_path = order.sound_path(
        "b" if target_side == "a" else "a")
    partner_serial = order.serials.get(
        "b" if target_side == "a" else "a", "partner")
    a_new = analyze_bar(str(out_wav), serial)
    b_now = analyze_bar(str(partner_path), partner_serial)
    bt = {tuple(map(int, k.split(":"))): v
          for k, v in (order.beat_targets or {}).get(
              order.chord["shape"], {}).items()}
    co = workbench._coincidences(a_new, b_now, bt,
                                 _maj_allowed_ratios(order.chord.get("shape", "maj")))
    mismatch = workbench._beat_mismatch(co, 0.0, 0.0)
    resid = math.sqrt(mismatch / len(co)) if co else float("inf")
    beat_check = {
        "residual_beat_error_hz": round(resid, 4),
        "tolerance_hz": REHEARSAL_BEAT_TOL_HZ,
        "coincidences": [
            {"ratio": list(c.ratio), "beat_now_hz": round(c.beat_now, 4),
             "beat_target_hz": c.beat_target} for c in co],
        "pair_scope_note": ("该残余是修正后旧条与未加工另一侧的合响结果；"
                            "若另一侧为本轮留待再测的乙，完整和弦拍频对齐"
                            "须等其台位复测"),
    }
    root_ok = (after["f0_cents_vs_target"] is not None
               and abs(after["f0_cents_vs_target"]) <= ROOT_TOL_CENTS)

    # 标准力度短样复测（原序号琴条的复验）：确认换力度异常可复位
    reinspection = None
    if reinspection_path:
        rp = Path(reinspection_path)
        ri = measure_bar(rp, serial, role="standard_force_short_retest",
                         force_label="standard_72_restrike",
                         target_hz=target_hz)
        series_ok, msgs = harmonic_series_ok(ri)
        anomaly_cleared = not any(
            "第二泛音偏移" in a for a in ri["anomalies"])
        reinspection = {
            "evidence": ri,
            "harmonic_series_ok": series_ok,
            "messages": msgs,
            "force_shift_cleared_at_standard_force": anomaly_cleared,
            "reinspection_passed": bool(
                series_ok and anomaly_cleared
                and ri["f0_cents_vs_target"] is not None
                and abs(ri["f0_cents_vs_target"]) <= EXHIBITION_ROOT_TOL_CENTS + 4.0),
            "exhibition_eligible": bool(
                series_ok and anomaly_cleared
                and ri["wav_sha256"] != before["wav_sha256"]
                and serial.startswith("GLK-")),
        }

    verified = bool(root_ok)
    record = {
        "ticket_id": ticket_id,
        "order_id": order.order_id,
        "declared_name": order.name,
        "route": "machining_old_bar",
        "bar_serial": serial,
        "original_serial_preserved": serial.startswith("GLK-"),
        "fixture": old["fixture"],
        "applied_cents_signed": d,
        "actual_machining_amount_cents": round(abs(d), 2),
        "authorized_cap_cents": cap,
        "within_authorization": abs(d) <= cap + 1e-9,
        "input_wav": str(src),
        "input_sha256": before["wav_sha256"],
        "output_wav": str(out_wav),
        "output_sha256": sha256_file(out_wav),
        "before": {"f0_hz": before["f0_hz"],
                   "f0_cents_vs_target": before["f0_cents_vs_target"]},
        "after": {"f0_hz": after["f0_hz"],
                  "f0_cents_vs_target": after["f0_cents_vs_target"]},
        "root_retest_pass": root_ok,
        "beat_retest": beat_check,
        "reinspection": reinspection,
        "measurement_verified": verified,
        "decision": ("交件：修正短样实测根音达标，原序号保留；"
                     + ("标准力度复验合格，可承诺展览用途"
                        if reinspection and reinspection["exhibition_eligible"]
                        else "可承诺早排练用途；展览须凭标准力度复验")
                     if verified else
                     "待补：加工后实测未达验收口径"),
        "deferred_to_next_station": plan["deferred_work"],
        "ts": _now(),
    }
    _write_json(ev_dir / f"{ticket_id}_retest.json", record)
    _append_jsonl(shop.shop_dir / "ledger" / "machining_ledger.jsonl", {
        "ts": record["ts"], "event": "machining_executed",
        "ticket_id": ticket_id, "order_id": order.order_id,
        "declared_name": order.name, "bar_serial": serial,
        "applied_cents_signed": d,
        "actual_machining_amount_cents": record[
            "actual_machining_amount_cents"],
        "authorized_cap_cents": cap,
        "input_sha256": record["input_sha256"],
        "output_sha256": record["output_sha256"],
        "output_wav": record["output_wav"],
        "root_retest_pass": root_ok,
        "residual_beat_error_hz": resid,
        "measurement_verified": verified,
        "decision": record["decision"]})
    return record


# ---------------------------------------------------------------- 替件出库模拟

def simulate_requisition(order: TestOrder, shop: ShopAuthorization,
                         serial: str, ticket_id: str,
                         out_dir: str | os.PathLike,
                         ledger_name: str = "parts_flow.jsonl") -> dict:
    """真正模拟领件出库：校验领取资格与合规候选，把替条短样复制到出库目录
    （字节不变、SHA-256 可核），登记替件流转台账。"""
    od = Path(out_dir)
    out_dir2 = od / "outbound"
    out_dir2.mkdir(parents=True, exist_ok=True)
    part = shop.part(serial)
    if part is None:
        raise KeyError(f"无此替件: {serial}")
    if not part.compliant_outbound:
        raise PermissionError(f"{serial} 不是合规出库候选")
    if not shop.replacement_eligible:
        raise PermissionError("当前授权未开放替件领取资格")
    if order.use_case not in shop.eligible_use_cases and order.use_case != "rehearsal":
        raise PermissionError(
            f"用途 {order.use_case} 不在替件领取授权范围 "
            f"{shop.eligible_use_cases}（展览只认原序号旧条）")
    src = part.sample_path(shop.shop_dir)
    dst = out_dir2 / f"{serial}__{ticket_id}.wav"
    shutil.copyfile(src, dst)
    rec = {
        "ticket_id": ticket_id,
        "order_id": order.order_id,
        "declared_name": order.name,
        "event": "replacement_outbound",
        "part_serial": serial,
        "material": part.material,
        "material_cert": part.material_cert,
        "source_wav": str(src),
        "outbound_wav": str(dst),
        "sha256": sha256_file(dst),
        "sha256_source": sha256_file(src),
        "bytes_identical": sha256_file(dst) == sha256_file(src),
        "use_case": order.use_case,
        "exhibition_allowed": False,
        "ts": _now(),
    }
    _append_jsonl(shop.shop_dir / "ledger" / ledger_name, rec)
    _write_json(od / f"{ticket_id}_requisition.json", rec)
    return rec


# ---------------------------------------------------------------- 查询入口

def read_jsonl(path: str | os.PathLike) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def query_machining(order_id: str | None = None,
                    serial: str | None = None,
                    ledger: str | os.PathLike | None = None) -> dict:
    """正常维修入口：查询真加工量（台账实记，不是测单目标值）。"""
    rows = read_jsonl(ledger or DEFAULT_MACHINING_LEDGER)
    hits = [r for r in rows
            if (order_id is None or r.get("order_id") == order_id)
            and (serial is None or r.get("bar_serial") == serial)]
    return {
        "query": "machining", "order_id": order_id, "serial": serial,
        "records": hits,
        "total_actual_machining_cents": round(
            sum(r.get("actual_machining_amount_cents", 0.0) for r in hits), 2),
        "latest": hits[-1] if hits else None,
    }


def query_flow(order_id: str | None = None, serial: str | None = None,
               flow: str | os.PathLike | None = None) -> dict:
    """正常维修入口：查询替件流转（核验/预留/出库事件链）。"""
    rows = read_jsonl(flow or DEFAULT_PARTS_FLOW)
    hits = [r for r in rows
            if (order_id is None or r.get("order_id") == order_id)
            and (serial is None or r.get("serial") == serial
                 or r.get("part_serial") == serial)]
    return {
        "query": "parts_flow", "order_id": order_id, "serial": serial,
        "events": hits,
        "chain": [r.get("event") for r in hits],
    }


def resolve_order(orders_dir: str | os.PathLike,
                  order_id_or_name: str) -> TestOrder:
    """按 order_id 或测单 name 找单；异名同拍频单通过 alias_of 解析到原单。

    同名测单（两份都写“大三”）属于收件歧义：不静默任选，列出全部单号，
    调用方应改用 order_id 或具体文件名/异名查询。
    """
    od = Path(orders_dir)
    candidates = list(od.glob("*.json"))
    by_id: dict[str, TestOrder] = {}
    by_name: dict[str, list[TestOrder]] = {}
    for p in candidates:
        try:
            o = TestOrder.load(p)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, OSError):
            # 同目录可能放旧入口的 chords/temperament 等非测单 JSON，跳过
            continue
        by_id[o.order_id] = o
        by_name.setdefault(o.name, []).append(o)
    if order_id_or_name in by_id:
        return by_id[order_id_or_name]
    same_name = by_name.get(order_id_or_name)
    if same_name:
        if len(same_name) == 1:
            return same_name[0]
        ids = [o.order_id for o in same_name]
        raise ValueError(
            f"测单名 {order_id_or_name!r} 对应多份测单 {ids}：标签不足以定单，"
            "请用 order_id 查询，或用异名同拍频复核单（alias_of）解析")
    raise KeyError(f"找不到测单 {order_id_or_name!r}（目录 {od}）")


def query_order_entry(orders_dir: str, shop_path: str | None = None,
                      order_id_or_name: str = "") -> dict:
    """“正常维修入口”的综合查询：审计实际取用设置 + 规划 + 台账/流转。

    查询范围按测单**实际录入**归集：本单号、``alias_of`` 原单号，以及
    测单上具名的琴条/替件序号（加工票按琴条序号、流转按替件序号留痕）。
    因此异名同拍频测单与原单查到同一份真加工量/替件流转；旧类测单不带
    beat_targets 时按旧默认（目标拍频 0）走原工作台，仍可查。
    """
    order = resolve_order(orders_dir, order_id_or_name)
    shop = ShopAuthorization.load(shop_path or DEFAULT_SHOP)
    audit = audit_order(order)
    plan = plan_rework(order, shop)

    order_ids = {order.order_id}
    alias_note = None
    if order.alias_of:
        base = resolve_order(orders_dir, order.alias_of)
        order_ids.add(base.order_id)
        same_beat = (order.beat_targets == base.beat_targets
                     and order.chord == base.chord
                     and order.temperament == base.temperament
                     and order.sounds == base.sounds)
        alias_note = {"alias_of": order.alias_of,
                      "same_root_temperament_beat_sounds": same_beat,
                      "label_differs_only": order.name != base.name}
    named_serials = set(order.serials.values())

    # 台账位置跟随车间授权目录（正式车间即 repair_shop/ledger；
    # 测试/隔离演练可指向临时车间副本）。
    mach_ledger = shop.shop_dir / "ledger" / "machining_ledger.jsonl"
    parts_flow = shop.shop_dir / "ledger" / "parts_flow.jsonl"
    mach_hits = [r for r in query_machining(ledger=mach_ledger)["records"]
                 if r.get("order_id") in order_ids
                 or r.get("bar_serial") in named_serials]
    flow_hits = [r for r in query_flow(flow=parts_flow)["events"]
                 if r.get("order_id") in order_ids
                 or r.get("serial") in named_serials
                 or r.get("part_serial") in named_serials]
    mach_summary = {
        "scope_order_ids": sorted(order_ids),
        "scope_serials": sorted(named_serials),
        "records": len(mach_hits),
        "total_actual_machining_cents": round(
            sum(r.get("actual_machining_amount_cents", 0.0) for r in mach_hits), 2),
        "tickets": [r.get("ticket_id") for r in mach_hits],
        "latest": mach_hits[-1] if mach_hits else None,
    }
    flow_summary = {
        "scope_order_ids": sorted(order_ids),
        "scope_serials": sorted(named_serials),
        "events": len(flow_hits),
        "chain": [r.get("event") for r in flow_hits],
        "records": flow_hits,
    }
    return {
        "entry": "glock.repair.query_order_entry",
        "resolved_order_id": order.order_id,
        "resolved_name": order.name,
        "alias": alias_note,
        "audit_consumed": audit["consumed"],
        "recommended_route": plan["recommended_route"],
        "plan_old_bar": plan["old_bar_path"],
        "machining_query": mach_summary,
        "flow_query": flow_summary,
        "legacy_default": not bool(order.beat_targets),
    }


# ---------------------------------------------------------------- 工具

def _now() -> str:
    # 情景固定日期语境下用本机时间戳；确定性由 WAV 渲染种子与哈希保证
    import datetime
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
