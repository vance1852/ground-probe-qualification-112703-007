"""业务策略加载与区间判定。

策略来自 policy.json：
- bands: 各湿度档的数值区间；出现在 bands_upper_inclusive 中的档上端点包含，
  其余档为左闭右开。
- required_levels: 每个档支撑资格所必需的标准点，逐点实测，不允许跨档或
  档内插值扩大适用范围。
- tolerance_rh: 标准点上探头原始读数与标准值的最大偏差。
- max_residual: 套用该档建议系数（raw × gain + offset）后与标准值的最大残差。
"""

import json
from pathlib import Path

DEFAULT_POLICY = Path(__file__).resolve().parent.parent / "policy.json"


def load_policy(path=None):
    with Path(path or DEFAULT_POLICY).open(encoding="utf-8") as source:
        policy = json.load(source)
    # 反向索引：标准点 -> 所属档，校准时按点归档。
    level_band = {}
    for band, levels in policy["required_levels"].items():
        for level in levels:
            if level in level_band:
                raise ValueError(f"标准点 {level} 同时属于多个湿度档")
            level_band[level] = band
    policy["_level_band"] = level_band
    return policy


def in_band(policy, band, value):
    """数值是否落在指定湿度档内。"""
    low, high = policy["bands"][band]
    if band in policy.get("bands_upper_inclusive", []):
        return low <= value <= high
    return low <= value < high


def band_of_level(policy, level):
    """标准点所属湿度档；非约定必要点返回 None。"""
    return policy["_level_band"].get(level)


def point_errors(policy, level, reported, fit):
    """返回标准点上的两项误差判定。

    返回 (公差是否满足, 残差是否满足, 公差值, 残差值)。
    fit 缺失时残差无法核算，按不满足处理。
    """
    tolerance_ok = abs(reported - level) <= policy["tolerance_rh"]
    if fit is None:
        return tolerance_ok, False, abs(reported - level), None
    converted = reported * fit["gain"] + fit["offset"]
    residual = abs(converted - level)
    return tolerance_ok, residual <= policy["max_residual"], abs(reported - level), residual


def convert(fit, raw):
    """按转换定义 raw × gain + offset 计算工程值。"""
    return raw * fit["gain"] + fit["offset"]
