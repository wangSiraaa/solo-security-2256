#!/usr/bin/env python3
"""构建维修台情景短声（确定性，纯标准库 glock.synth）。

产出 repair_shop/sounds/ 下五段短声与 sounds_manifest.json：
  jia_std.wav          甲（旧条 GLK-A3-0001）标准力度 72，整数泛音列 {1,2,3,4}
  jia_force_hard.wav   甲换敲击力度 108 后的一次录音：第二泛音比 2.06（≈+51 音分）
  jia_std_restrike.wav 甲标准力度短样复测（新种子）：泛音列回到整数
  yi.wav               乙（GLK-YI-A3-02）：比甲高约 12 音分，{1,2,3}
  rpl_jia.wav          合规替条 RPL-A3-2026-07：已知材料同规格 A3=219.5
所有参数与 tests/helpers.py 的练习琴条同一合成入口，保证可复演。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from glock import synth  # noqa: E402
from glock.dsp import write_wav  # noqa: E402

SHOP = Path(__file__).resolve().parent
SOUND_DIR = SHOP / "sounds"


def render_clip(name: str, freq: float, velocity: int, midi: int,
                duration: float, ratios: dict[int, float], seed: int,
                decay_scale: float, cents: float = 0.0) -> dict:
    audio = synth.render_bar(
        freq, velocity=velocity, midi=midi, duration=duration,
        ratio_override=ratios, seed=seed, decay_scale=decay_scale,
        cents=cents)
    path = SOUND_DIR / name
    write_wav(str(path), synth.SR, audio)
    return {
        "file": f"sounds/{name}",
        "params": {
            "freq_hz": freq, "velocity": velocity, "midi": midi,
            "duration_s": duration, "ratio_override": {str(k): v for k, v in ratios.items()},
            "seed": seed, "decay_scale": decay_scale, "cents": cents,
            "sr": synth.SR,
        },
    }


def build_all() -> dict:
    SOUND_DIR.mkdir(parents=True, exist_ok=True)
    # 清掉勘探期临时闭环文件，避免混入交件证据
    for stale in SOUND_DIR.glob("_loop_*.wav"):
        stale.unlink()
    clips = [
        {**render_clip(
            "jia_std.wav", 220.0, 72, 57, 2.2,
            {1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0}, 991, 1.15),
         "serial": "GLK-A3-0001", "role": "甲/旧条/标准力度原始短声",
         "note": "与 tests/helpers._render_bars 的 barA 同参数同种子（字节可复现）"},
        {**render_clip(
            "jia_force_hard.wav", 220.0, 108, 57, 2.2,
            {1: 1.0, 2: 2.06, 3: 3.0, 4: 4.0}, 992, 1.15),
         "serial": "GLK-A3-0001", "role": "甲/换敲击力度后异常观察",
         "note": "同一根甲在力度 108 条件下的一次录音，第二泛音按 2.06 模板偏移"},
        {**render_clip(
            "jia_std_restrike.wav", 220.0, 72, 57, 2.2,
            {1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0}, 993, 1.15),
         "serial": "GLK-A3-0001", "role": "甲/标准力度短样复测",
         "note": "返工决策前的短样复测：回到标准力度，新敲击种子"},
        {**render_clip(
            "yi.wav", 220.0 * (2 ** (12 / 1200)), 108, 57, 2.0,
            {1: 1.0, 2: 2.0, 3: 3.0}, 417, 0.8),
         "serial": "GLK-YI-A3-02", "role": "乙/另根琴条（留 ST-02 再测）",
         "note": "与 tests/helpers 的 barB 同参数同种子"},
        {**render_clip(
            "rpl_jia.wav", 219.5, 96, 57, 2.0,
            {1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0}, 20260701, 1.0),
         "serial": "RPL-A3-2026-07", "role": "合规替条/已知材料同规格候选",
         "note": "CuSn8 锡青铜批次 MAT-CUSN8-2026-07，按 A3=219.5 与甲同泛音模板"},
    ]
    manifest = {"kind": "repair_scenario_sounds", "sr": synth.SR, "clips": clips}
    with open(SHOP / "sounds_manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, sort_keys=True)
    return manifest


if __name__ == "__main__":
    m = build_all()
    print(f"rendered {len(m['clips'])} clips into {SOUND_DIR}")
