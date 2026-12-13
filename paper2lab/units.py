"""V3 物理/化学量纲转换与科学量不确定度解析器（零外部重依赖）。

目标：把论文、代码与实验结果里的各种科学量表达，统一解析为 `MeasuredQuantity`：
  - 温度（含仿射变换与温差区分）：`25 °C` -> `298.15 K`，但 `±2 °C` 的增量保持 `±2 K`
  - 浓度（区分摩尔浓度 mol/L 与质量浓度 g/L，不混算）：`100 mM` == `0.1 mol/L`
  - 时间 / 长度 / 质量 / 体积 / 压强 / 能量 / 频率 / 电压 / 电流 / 百分比
  - 不确定度：`82.4 ± 1.2%`、`25 +/- 2 °C`、`12.4 (SD 1.1)`、`12.4 (95% CI: 10.2–14.6)`
  - 区间与不等式：`10–20 min`、`[0.1, 0.5]`、`p < 0.05`、`>= 90%`、`≈ 300 K`

设计底线：
  - 绝不把无法换算的不同量纲硬比（如 mg/mL 与 mM 缺分子量时不强行转换）；
  - 不把 `500K`（迭代步数）误认成开尔文温度（`K` 作为温度单位需有空格分隔或明确温度写法）。
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .models import MeasuredQuantity

# ---------------------------------------------------------------- 量纲换算表
# unit_token -> (dimension, si_unit, scale_to_si, offset_to_si)
# 换算公式：si_value = value * scale + offset
# 增量/误差换算公式：si_delta = delta * scale  （仿射偏移不参与增量换算！）

_UNIT_TABLE: dict[str, tuple[str, str, float, float]] = {
    # ---- 温度（SI: K）
    "K": ("temperature", "K", 1.0, 0.0),
    "°C": ("temperature", "K", 1.0, 273.15),
    "℃": ("temperature", "K", 1.0, 273.15),
    "degC": ("temperature", "K", 1.0, 273.15),
    "deg C": ("temperature", "K", 1.0, 273.15),
    "°F": ("temperature", "K", 5.0 / 9.0, 273.15 - 32.0 * 5.0 / 9.0),
    "℉": ("temperature", "K", 5.0 / 9.0, 273.15 - 32.0 * 5.0 / 9.0),
    "degF": ("temperature", "K", 5.0 / 9.0, 273.15 - 32.0 * 5.0 / 9.0),
    # ---- 时间（SI: s）
    "ns": ("time", "s", 1e-9, 0.0),
    "us": ("time", "s", 1e-6, 0.0),
    "μs": ("time", "s", 1e-6, 0.0),
    "µs": ("time", "s", 1e-6, 0.0),
    "ms": ("time", "s", 1e-3, 0.0),
    "s": ("time", "s", 1.0, 0.0),
    "sec": ("time", "s", 1.0, 0.0),
    "secs": ("time", "s", 1.0, 0.0),
    "second": ("time", "s", 1.0, 0.0),
    "seconds": ("time", "s", 1.0, 0.0),
    "min": ("time", "s", 60.0, 0.0),
    "mins": ("time", "s", 60.0, 0.0),
    "minute": ("time", "s", 60.0, 0.0),
    "minutes": ("time", "s", 60.0, 0.0),
    "h": ("time", "s", 3600.0, 0.0),
    "hr": ("time", "s", 3600.0, 0.0),
    "hrs": ("time", "s", 3600.0, 0.0),
    "hour": ("time", "s", 3600.0, 0.0),
    "hours": ("time", "s", 3600.0, 0.0),
    "d": ("time", "s", 86400.0, 0.0),
    "day": ("time", "s", 86400.0, 0.0),
    "days": ("time", "s", 86400.0, 0.0),
    # ---- 长度（SI: m）
    "Å": ("length", "m", 1e-10, 0.0),
    "angstrom": ("length", "m", 1e-10, 0.0),
    "nm": ("length", "m", 1e-9, 0.0),
    "um": ("length", "m", 1e-6, 0.0),
    "μm": ("length", "m", 1e-6, 0.0),
    "µm": ("length", "m", 1e-6, 0.0),
    "mm": ("length", "m", 1e-3, 0.0),
    "cm": ("length", "m", 1e-2, 0.0),
    "m": ("length", "m", 1.0, 0.0),
    "km": ("length", "m", 1e3, 0.0),
    # ---- 质量（SI: kg）
    "ng": ("mass", "kg", 1e-12, 0.0),
    "ug": ("mass", "kg", 1e-9, 0.0),
    "μg": ("mass", "kg", 1e-9, 0.0),
    "µg": ("mass", "kg", 1e-9, 0.0),
    "mg": ("mass", "kg", 1e-6, 0.0),
    "g": ("mass", "kg", 1e-3, 0.0),
    "kg": ("mass", "kg", 1.0, 0.0),
    # ---- 分子量（SI: g/mol）
    "Da": ("molar_mass", "g/mol", 1.0, 0.0),
    "kDa": ("molar_mass", "g/mol", 1e3, 0.0),
    "g/mol": ("molar_mass", "g/mol", 1.0, 0.0),
    # ---- 体积（SI: L）
    "nL": ("volume", "L", 1e-9, 0.0),
    "uL": ("volume", "L", 1e-6, 0.0),
    "μL": ("volume", "L", 1e-6, 0.0),
    "µL": ("volume", "L", 1e-6, 0.0),
    "mL": ("volume", "L", 1e-3, 0.0),
    "ml": ("volume", "L", 1e-3, 0.0),
    "L": ("volume", "L", 1.0, 0.0),
    # ---- 摩尔浓度（SI: mol/L）
    "nM": ("molar_concentration", "mol/L", 1e-9, 0.0),
    "uM": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "μM": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "µM": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "mM": ("molar_concentration", "mol/L", 1e-3, 0.0),
    "M": ("molar_concentration", "mol/L", 1.0, 0.0),
    "mol/L": ("molar_concentration", "mol/L", 1.0, 0.0),
    "mmol/L": ("molar_concentration", "mol/L", 1e-3, 0.0),
    "umol/L": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "μmol/L": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "µmol/L": ("molar_concentration", "mol/L", 1e-6, 0.0),
    "nmol/L": ("molar_concentration", "mol/L", 1e-9, 0.0),
    # ---- 质量浓度（SI: g/L）
    "ng/mL": ("mass_concentration", "g/L", 1e-6, 0.0),
    "ug/mL": ("mass_concentration", "g/L", 1e-3, 0.0),
    "μg/mL": ("mass_concentration", "g/L", 1e-3, 0.0),
    "µg/mL": ("mass_concentration", "g/L", 1e-3, 0.0),
    "mg/L": ("mass_concentration", "g/L", 1e-3, 0.0),
    "mg/mL": ("mass_concentration", "g/L", 1.0, 0.0),
    "g/L": ("mass_concentration", "g/L", 1.0, 0.0),
    # ---- 压强（SI: Pa）
    "Pa": ("pressure", "Pa", 1.0, 0.0),
    "kPa": ("pressure", "Pa", 1e3, 0.0),
    "MPa": ("pressure", "Pa", 1e6, 0.0),
    "GPa": ("pressure", "Pa", 1e9, 0.0),
    "mbar": ("pressure", "Pa", 1e2, 0.0),
    "bar": ("pressure", "Pa", 1e5, 0.0),
    "atm": ("pressure", "Pa", 101325.0, 0.0),
    "Torr": ("pressure", "Pa", 133.322368, 0.0),
    "mmHg": ("pressure", "Pa", 133.322368, 0.0),
    "psi": ("pressure", "Pa", 6894.757, 0.0),
    # ---- 能量（SI: J）
    "J": ("energy", "J", 1.0, 0.0),
    "kJ": ("energy", "J", 1e3, 0.0),
    "MJ": ("energy", "J", 1e6, 0.0),
    "cal": ("energy", "J", 4.184, 0.0),
    "kcal": ("energy", "J", 4184.0, 0.0),
    "eV": ("energy", "J", 1.602176634e-19, 0.0),
    "keV": ("energy", "J", 1.602176634e-16, 0.0),
    "MeV": ("energy", "J", 1.602176634e-13, 0.0),
    "kJ/mol": ("molar_energy", "kJ/mol", 1.0, 0.0),
    "kcal/mol": ("molar_energy", "kJ/mol", 4.184, 0.0),
    # ---- 频率（SI: Hz）
    "Hz": ("frequency", "Hz", 1.0, 0.0),
    "kHz": ("frequency", "Hz", 1e3, 0.0),
    "MHz": ("frequency", "Hz", 1e6, 0.0),
    "GHz": ("frequency", "Hz", 1e9, 0.0),
    # ---- 电学
    "mV": ("voltage", "V", 1e-3, 0.0),
    "V": ("voltage", "V", 1.0, 0.0),
    "kV": ("voltage", "V", 1e3, 0.0),
    "nA": ("current", "A", 1e-9, 0.0),
    "uA": ("current", "A", 1e-6, 0.0),
    "μA": ("current", "A", 1e-6, 0.0),
    "mA": ("current", "A", 1e-3, 0.0),
    "A": ("current", "A", 1.0, 0.0),
    # ---- 比例 / 无量纲
    "%": ("percentage", "%", 1.0, 0.0),
    "wt%": ("mass_fraction", "%", 1.0, 0.0),
    "ppm": ("ratio", "ratio", 1e-6, 0.0),
    "ppb": ("ratio", "ratio", 1e-9, 0.0),
    # ---- 谱学波数/角度
    "cm-1": ("wavenumber", "cm-1", 1.0, 0.0),
    "cm^-1": ("wavenumber", "cm-1", 1.0, 0.0),
    "cm⁻¹": ("wavenumber", "cm-1", 1.0, 0.0),
    "deg": ("angle", "deg", 1.0, 0.0),
    "°": ("angle", "deg", 1.0, 0.0),
    "rad": ("angle", "deg", 180.0 / 3.141592653589793, 0.0),
}

# 大小写不敏感查找用的别名（只收录无大小写歧义的单位：绝不把 mM 和 mm 混！）
_CI_UNITS: dict[str, str] = {
    "degc": "degC", "deg c": "deg C", "degf": "degF",
    "sec": "sec", "secs": "secs", "second": "second", "seconds": "seconds",
    "min": "min", "mins": "mins", "minute": "minute", "minutes": "minutes",
    "hr": "hr", "hrs": "hrs", "hour": "hour", "hours": "hours",
    "day": "day", "days": "days", "angstrom": "angstrom",
    "kpa": "kPa", "mpa": "MPa", "gpa": "GPa", "pa": "Pa",
    "atm": "atm", "torr": "Torr", "mmhg": "mmHg", "psi": "psi",
    "bar": "bar", "mbar": "mbar",
    "hz": "Hz", "khz": "kHz", "mhz": "MHz", "ghz": "GHz",
    "kj": "kJ", "mj": "MJ", "cal": "cal", "kcal": "kcal",
    "kj/mol": "kJ/mol", "kcal/mol": "kcal/mol",
    "ev": "eV", "kev": "keV", "mev": "MeV",
    "g/mol": "g/mol", "da": "Da", "kda": "kDa",
    "mol/l": "mol/L", "mmol/l": "mmol/L", "umol/l": "umol/L",
    "μmol/l": "μmol/L", "nmol/l": "nmol/L",
    "mg/ml": "mg/mL", "ug/ml": "ug/mL", "μg/ml": "μg/mL",
    "ng/ml": "ng/mL", "mg/l": "mg/L", "g/l": "g/L",
    "wt%": "wt%", "ppm": "ppm", "ppb": "ppb",
    "cm-1": "cm-1", "cm^-1": "cm^-1", "deg": "deg", "rad": "rad",
}

_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻−–—", "0123456789----")
# 单数字 token（含科学计数法与上标）
_NUM_TOK = (
    r"[+-]?(?:"
    r"\d+(?:\.\d+)?\s*[×xX*]\s*10\s*(?:\^)?\s*[+-]?\d+"
    r"|10\s*(?:\^)?\s*[+-]?\d+"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"|\.\d+(?:[eE][+-]?\d+)?"
    r")"
)
_UNIT_ALT = "|".join(
    sorted((re.escape(u) for u in _UNIT_TABLE), key=len, reverse=True)
)
_UNIT_TAIL_RE = re.compile(rf"^\s*({_UNIT_ALT})\s*$")


def lookup_unit(unit: str) -> Optional[tuple[str, str, float, float]]:
    """查找单位换算规格 `(dimension, si_unit, scale, offset)`。"""
    u = (unit or "").strip()
    if not u:
        return None
    if u in _UNIT_TABLE:
        return _UNIT_TABLE[u]
    # 去掉内部多余空格再试（如 "g / mol" -> "g/mol"）
    compact = re.sub(r"\s*/\s*", "/", u)
    if compact in _UNIT_TABLE:
        return _UNIT_TABLE[compact]
    canon = _CI_UNITS.get(compact.lower())
    if canon and canon in _UNIT_TABLE:
        return _UNIT_TABLE[canon]
    return None


def convert_value(value: float, from_unit: str, to_unit: str) -> Optional[float]:
    """将绝对数值从 `from_unit` 换算到 `to_unit`；量纲不兼容返回 None。"""
    if from_unit == to_unit:
        return float(value)
    src = lookup_unit(from_unit)
    dst = lookup_unit(to_unit)
    if not src or not dst or src[0] != dst[0]:
        return None
    si_val = float(value) * src[2] + src[3]
    return (si_val - dst[3]) / dst[2]


def convert_delta(delta: float, from_unit: str, to_unit: str) -> Optional[float]:
    """将误差/增量（如 `±2 °C`）从 `from_unit` 换算到 `to_unit`（不加仿射偏移）。"""
    if from_unit == to_unit:
        return float(delta)
    src = lookup_unit(from_unit)
    dst = lookup_unit(to_unit)
    if not src or not dst or src[0] != dst[0]:
        return None
    return float(delta) * src[2] / dst[2]


def _to_si(val: Optional[float], unit: str) -> tuple[Optional[float], str, str]:
    if val is None:
        return None, "", "dimensionless"
    spec = lookup_unit(unit)
    if not spec:
        return float(val), unit, ("dimensionless" if not unit else "unknown")
    dim, si_u, scale, offset = spec
    return float(val) * scale + offset, si_u, dim


def _delta_to_si(delta: Optional[float], unit: str) -> Optional[float]:
    if delta is None:
        return None
    spec = lookup_unit(unit)
    if not spec:
        return abs(float(delta))
    return abs(float(delta) * spec[2])


_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_DASH_MAP = str.maketrans("−–—", "---")


def _parse_scalar(tok: str) -> tuple[Optional[float], Optional[int]]:
    """解析单个数值串，返回 `(float值, 小数位数)`。"""
    raw_s = (tok or "").strip().replace(",", "")
    if not raw_s:
        return None, None
    # 先把 Unicode 上标幂次（如 10⁻⁴ / 1.5×10³）显式转为带 `^` 的形式，避免 100 被误认成 10^0
    raw_s = re.sub(
        r"(10)\s*([⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)",
        lambda m: f"{m.group(1)}^{m.group(2).translate(_SUP_MAP)}",
        raw_s,
    )
    s = raw_s.translate(_DASH_MAP)
    # a × 10^b（必须含显式 `^`）
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*[×xX*]\s*10\s*\^\s*([+-]?\d+)$", s)
    if m:
        base, exp = float(m.group(1)), int(m.group(2))
        dec = len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
        return base * (10.0 ** exp), max(0, dec - exp)
    # 10^b（必须含显式 `^`）
    m = re.match(r"^10\s*\^\s*([+-]?\d+)$", s)
    if m:
        exp = int(m.group(1))
        return 10.0 ** exp, max(0, -exp)
    try:
        val = float(s)
    except ValueError:
        return None, None
    # 小数位数（用于有效数字舍入误差）
    if "e" in s.lower():
        mant, exp_s = s.lower().split("e", 1)
        dec = len(mant.split(".")[1]) if "." in mant else 0
        try:
            return val, max(0, dec - int(exp_s))
        except ValueError:
            return val, None
    if "." in s:
        return val, len(s.split(".")[1])
    return val, 0


def _split_unit_suffix(text: str, *, allow_bare_k_temp: bool = False) -> tuple[str, str]:
    """把末尾的物理单位拆出来。避免把无空格的 `500K`（迭代次数）误拆成开尔文温度。"""
    s = (text or "").strip()
    if not s:
        return "", ""
    # 先尝试带空格或符号边界的单位（如 `300 K`, `25 °C`, `100 mM`, `94.3%`）
    for u in sorted(_UNIT_TABLE, key=len, reverse=True):
        if not s.endswith(u):
            continue
        head = s[: len(s) - len(u)]
        if not head:
            continue
        # 特殊保护：裸 "K" / "M" 无空格紧贴数字时（如 500K, 1.5M），默认是数量级后缀，不是开尔文/摩尔
        if u in ("K", "M") and not allow_bare_k_temp and head[-1].isdigit():
            continue
        # 字母型单位前不能紧贴另一个英文字母（防止 "max" 误匹配 "m" 或 "sec" 误切单词）
        if u[0].isalpha() and head[-1].isalpha():
            continue
        # 避免把科学计数法末尾的 `1e-4` 误切
        if u in ("s", "m", "g", "h", "d", "A", "V", "J", "L", "K", "M") and head.endswith(("e", "E")):
            continue
        return head.strip(), u
    # 兼容大小写变体（如 `degc`, `ml`, `khz`）
    m = re.search(r"(\s+)([A-Za-z°℃℉μµ%/\-^0-9]+)$", s)
    if m:
        cand = m.group(2).strip()
        if lookup_unit(cand):
            return s[: m.start()].strip(), cand
    return s, ""


def _normalize_scale_suffix(tok: str) -> Optional[float]:
    """兼容无空格数量级后缀 `500K` -> 500000、`1.5M` -> 1500000。"""
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*([kKMGB])$", (tok or "").strip())
    if not m:
        return None
    mult = {"k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "B": 1e9}[m.group(2)]
    return float(m.group(1)) * mult


def parse_quantity(
    raw: Any,
    *,
    conditions: Optional[dict] = None,
    unit_hint: str = "",
) -> Optional[MeasuredQuantity]:
    """将任意科学量文本/数字解析为 `MeasuredQuantity`。无法解析返回 None。"""
    if raw is None:
        return None
    cond = dict(conditions or {})
    if isinstance(raw, (int, float)):
        val = float(raw)
        si_val, si_u, dim = _to_si(val, unit_hint)
        return MeasuredQuantity(
            raw=str(raw), value=val, unit=unit_hint,
            si_value=si_val, si_unit=si_u, dimension=dim,
            comparator="=", sig_decimals=None, conditions=cond,
        )

    orig = str(raw).strip()
    if not orig:
        return None
    s = orig
    # 去掉前导变量声明如 "p < 0.05" / "T = 25 °C"
    s = re.sub(r"^[A-Za-z_][A-Za-z0-9_]*\s*(?=(?:<=|>=|<|>|=|≈|~))", "", s).strip()

    # 1) 提取比较符
    comparator = "="
    for sym, comp in (("<=", "<="), (">=", ">="), ("≤", "<="), ("≥", ">="),
                      ("<", "<"), (">", ">"), ("≈", "approx"), ("~", "approx"),
                      ("about ", "approx"), ("approx ", "approx"), ("=", "=")):
        if s.lower().startswith(sym):
            comparator = comp
            s = s[len(sym):].strip()
            break

    # 2) 解析 `val (95% CI: lo–hi)` 或 `val [lo, hi]`
    m_ci = re.match(
        rf"^({_NUM_TOK})\s*(%?)\s*[\(\[]\s*(?:95%\s*CI\s*[:=]?\s*)?"
        rf"({_NUM_TOK})\s*(?:to|,|–|—|-)\s*({_NUM_TOK})\s*[\)\]]\s*(.*)$",
        s, re.IGNORECASE,
    )
    if m_ci:
        v, dec = _parse_scalar(m_ci.group(1))
        lo, _ = _parse_scalar(m_ci.group(3))
        hi, _ = _parse_scalar(m_ci.group(4))
        u_raw = (m_ci.group(2) or m_ci.group(5) or unit_hint).strip()
        if v is not None and lo is not None and hi is not None:
            if lo > hi:
                lo, hi = hi, lo
            si_v, si_u, dim = _to_si(v, u_raw)
            si_lo, _, _ = _to_si(lo, u_raw)
            si_hi, _, _ = _to_si(hi, u_raw)
            kind = "ci95" if "ci" in orig.lower() else "range"
            half = (hi - lo) / 2.0
            return MeasuredQuantity(
                raw=orig, value=v, unit=u_raw,
                si_value=si_v, si_unit=si_u, dimension=dim,
                uncertainty=half, si_uncertainty=_delta_to_si(half, u_raw),
                uncertainty_kind=kind, low=lo, high=hi,
                si_low=si_lo, si_high=si_hi,
                comparator=comparator, sig_decimals=dec, conditions=cond,
            )

    # 3) 解析 `val (SD u)` / `val (SE = u)`
    m_sd = re.match(
        rf"^({_NUM_TOK})\s*([A-Za-z°℃℉μµ%/\-^]*)\s*\(\s*(SD|SE|SEM|STD)\s*[:=]?\s*({_NUM_TOK})\s*(%?)\s*\)\s*(.*)$",
        s, re.IGNORECASE,
    )
    if m_sd:
        v, dec = _parse_scalar(m_sd.group(1))
        u_val, _ = _parse_scalar(m_sd.group(4))
        u_unit = (m_sd.group(2) or m_sd.group(5) or m_sd.group(6) or unit_hint).strip()
        if v is not None and u_val is not None:
            u_val = abs(u_val)
            kind = "se" if m_sd.group(3).upper() in ("SE", "SEM") else "sd"
            si_v, si_u, dim = _to_si(v, u_unit)
            si_unc = _delta_to_si(u_val, u_unit)
            lo, hi = v - u_val, v + u_val
            si_lo, _, _ = _to_si(lo, u_unit)
            si_hi, _, _ = _to_si(hi, u_unit)
            return MeasuredQuantity(
                raw=orig, value=v, unit=u_unit,
                si_value=si_v, si_unit=si_u, dimension=dim,
                uncertainty=u_val, si_uncertainty=si_unc,
                uncertainty_kind=kind, low=lo, high=hi,
                si_low=si_lo, si_high=si_hi,
                comparator=comparator, sig_decimals=dec, conditions=cond,
            )

    # 4) 解析 `val ± unc [unit]` 或 `(val ± unc) unit`
    s_unwrapped = re.sub(r"^\((.+)\)\s*(.*)$", r"\1 \2", s).strip() if "±" in s or "+/-" in s else s
    m_pm = re.match(
        rf"^({_NUM_TOK})\s*(%?)\s*(?:±|\+/-|\+-)\s*({_NUM_TOK})\s*(.*)$",
        s_unwrapped,
    )
    if m_pm:
        v, dec = _parse_scalar(m_pm.group(1))
        u_val, _ = _parse_scalar(m_pm.group(3))
        tail = (m_pm.group(4) or "").strip()
        u_unit = m_pm.group(2) or ""
        if tail:
            if lookup_unit(tail):
                u_unit = tail
            else:
                _, parsed_u = _split_unit_suffix("0 " + tail, allow_bare_k_temp=True)
                if parsed_u:
                    u_unit = parsed_u
        u_unit = u_unit or unit_hint
        if v is not None and u_val is not None:
            u_val = abs(u_val)
            si_v, si_u, dim = _to_si(v, u_unit)
            si_unc = _delta_to_si(u_val, u_unit)
            lo, hi = v - u_val, v + u_val
            si_lo, _, _ = _to_si(lo, u_unit)
            si_hi, _, _ = _to_si(hi, u_unit)
            return MeasuredQuantity(
                raw=orig, value=v, unit=u_unit,
                si_value=si_v, si_unit=si_u, dimension=dim,
                uncertainty=u_val, si_uncertainty=si_unc,
                uncertainty_kind="sd", low=lo, high=hi,
                si_low=si_lo, si_high=si_hi,
                comparator=comparator, sig_decimals=dec, conditions=cond,
            )

    # 5) 解析区间 `[lo, hi] unit` 或 `lo–hi unit` 或 `lo to hi unit`
    m_rng = re.match(
        rf"^\[?\s*({_NUM_TOK})\s*(%?)\s*(?:–|—|\bto\b|,|(?<=\d)\s*-\s*(?=\d))\s*({_NUM_TOK})\s*\]?\s*(.*)$",
        s, re.IGNORECASE,
    )
    if m_rng and not re.match(r"^\d+\s*[eE][+-]?\d+", s):
        lo, dec1 = _parse_scalar(m_rng.group(1))
        hi, dec2 = _parse_scalar(m_rng.group(3))
        tail = (m_rng.group(4) or "").strip()
        u_unit = m_rng.group(2) or ""
        if tail:
            if lookup_unit(tail):
                u_unit = tail
            else:
                _, parsed_u = _split_unit_suffix("0 " + tail, allow_bare_k_temp=True)
                if parsed_u:
                    u_unit = parsed_u
        u_unit = u_unit or unit_hint
        if lo is not None and hi is not None and lo <= hi:
            mid = (lo + hi) / 2.0
            half = (hi - lo) / 2.0
            si_v, si_u, dim = _to_si(mid, u_unit)
            si_lo, _, _ = _to_si(lo, u_unit)
            si_hi, _, _ = _to_si(hi, u_unit)
            return MeasuredQuantity(
                raw=orig, value=mid, unit=u_unit,
                si_value=si_v, si_unit=si_u, dimension=dim,
                uncertainty=half, si_uncertainty=_delta_to_si(half, u_unit),
                uncertainty_kind="range", low=lo, high=hi,
                si_low=si_lo, si_high=si_hi,
                comparator="range", sig_decimals=max(dec1 or 0, dec2 or 0),
                conditions=cond,
            )

    # 6) 常规单值 + 可选单位（如 `25 °C`、`100 mM`、`1.5 × 10⁻⁴ mol/L`、`94.3%`、`500K`）
    head, unit = _split_unit_suffix(s)
    unit = unit or unit_hint
    val, dec = _parse_scalar(head)
    if val is None:
        scaled = _normalize_scale_suffix(s)
        if scaled is not None:
            val, dec, unit = scaled, 0, unit_hint
    if val is None:
        return None
    si_v, si_u, dim = _to_si(val, unit)
    return MeasuredQuantity(
        raw=orig, value=val, unit=unit,
        si_value=si_v, si_unit=si_u, dimension=dim,
        comparator=comparator, sig_decimals=dec, conditions=cond,
    )


def compatible_dimensions(a: MeasuredQuantity, b: MeasuredQuantity) -> bool:
    """两个科学量的物理量纲是否可比。

    规则：
    - 相同维度可比；
    - 任一方为无量纲（如代码写纯数字 `298.15`，论文写 `298.15 K` 或 `94.3%` vs `0.943`）可比；
    - 两者均为明确不同物理维度（如 `temperature` vs `time`、`molar_concentration` vs `mass_concentration`）不可比。
    """
    da = a.dimension or "dimensionless"
    db = b.dimension or "dimensionless"
    if da == db:
        return True
    if "dimensionless" in (da, db):
        return True
    if {da, db} == {"percentage", "dimensionless"}:
        return True
    return False
