"""V3 受控原始实验数据表解析器（零 openpyxl/pandas 重依赖）。

支持跨学科科研（生物医学、化学、材料、物理、工程及 AI 多次运行实验）上传原始结果：
  - `.csv` / `.tsv`：多行重复测量数据表
  - `.json`：兼容标量字典 `{"accuracy": 81.89}`、多轮数组 `{"accuracy": [81.2, 82.1, 81.9]}`
    及记录列表 `[{"run": 1, "yield": 76.2}, ...]`
  - `.xlsx`：基于 Python 标准库 `zipfile + xml.etree.ElementTree` 只读解析首个工作表

安全边界：
  - 单文件上限 10MB，最多解析 50,000 行；
  - 绝不执行宏或公式，仅读取静态数值单元格；
  - 自动统计每列的 `n / mean / sd / se / ci95 / min / max`，供 `tolerance.py` 的 Tier 2 统计检验直接消费。
"""
from __future__ import annotations

import csv
import io
import json
import os
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Optional

from .tolerance import sample_stats

MAX_TABLE_BYTES = 10 * 1024 * 1024
MAX_ROWS = 50_000
MAX_STORED_SAMPLES = 200


def _try_float(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return None if (f != f or f in (float("inf"), float("-inf"))) else f
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    if s.endswith("%"):
        s = s[:-1].strip()
    try:
        f = float(s)
    except ValueError:
        return None
    return None if (f != f or f in (float("inf"), float("-inf"))) else f


def _summarize_columns(columns: dict[str, list[float]], *, source: str, row_count: int) -> dict:
    metrics: dict[str, dict] = {}
    flat_means: dict[str, float] = {}
    samples_map: dict[str, list[float]] = {}
    for col, vals in columns.items():
        if not vals:
            continue
        st = sample_stats(vals)
        metrics[col] = {
            "n": st["n"],
            "mean": round(st["mean"], 8),
            "sd": round(st["sd"], 8),
            "se": round(st["se"], 8),
            "ci95": [round(st["ci95"][0], 8), round(st["ci95"][1], 8)],
            "min": st.get("min", st["mean"]),
            "max": st.get("max", st["mean"]),
        }
        flat_means[col] = st["mean"]
        samples_map[col] = vals[:MAX_STORED_SAMPLES]
    return {
        "source": source,
        "row_count": row_count,
        "columns": metrics,
        "flat_results": flat_means,
        "samples": samples_map,
    }


def _load_csv_text(text: str, *, delimiter: str = ",", source: str = "csv") -> dict:
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    cols: dict[str, list[float]] = {}
    rows = 0
    for row in reader:
        rows += 1
        if rows > MAX_ROWS:
            break
        for k, v in row.items():
            if not k:
                continue
            key = k.strip()
            fv = _try_float(v)
            if fv is not None:
                cols.setdefault(key, []).append(fv)
    return _summarize_columns(cols, source=source, row_count=rows)


def _col_index_from_ref(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _load_xlsx(path: str) -> dict:
    """纯标准库读取 OpenXML `.xlsx` 首个工作表的静态数值列（零第三方依赖）。"""
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        # 1) 共享字符串表
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared.append("".join(parts))

        # 2) 找到第一个 sheet
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheets:
            return _summarize_columns({}, source=Path(path).name, row_count=0)
        sheet_root = ET.fromstring(zf.read(sheets[0]))

        grid: list[dict[int, str]] = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_map: dict[int, str] = {}
            for c_el in row_el:
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = c_el.attrib.get("r", "")
                col_i = _col_index_from_ref(ref) if ref else len(row_map)
                ctype = c_el.attrib.get("t", "")
                val_txt = ""
                for child in c_el:
                    if child.tag.endswith("}v") or child.tag == "v":
                        val_txt = child.text or ""
                    elif child.tag.endswith("}is") or child.tag == "is":
                        val_txt = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t") or t.tag == "t")
                if ctype == "s" and val_txt.isdigit():
                    idx = int(val_txt)
                    val_txt = shared[idx] if 0 <= idx < len(shared) else ""
                row_map[col_i] = val_txt
            if row_map:
                grid.append(row_map)
            if len(grid) > MAX_ROWS + 1:
                break

    if len(grid) < 2:
        return _summarize_columns({}, source=Path(path).name, row_count=0)
    headers = {i: (v.strip() or f"col_{i}") for i, v in grid[0].items()}
    cols: dict[str, list[float]] = {}
    for row_map in grid[1:]:
        for i, raw in row_map.items():
            h = headers.get(i)
            if not h:
                continue
            fv = _try_float(raw)
            if fv is not None:
                cols.setdefault(h, []).append(fv)
    return _summarize_columns(cols, source=Path(path).name, row_count=len(grid) - 1)


def _load_json_obj(obj: Any, *, source: str = "json") -> dict:
    cols: dict[str, list[float]] = {}
    rows = 0
    if isinstance(obj, dict):
        rows = 1
        for k, v in obj.items():
            if isinstance(v, list):
                vals = [fv for fv in (_try_float(x) for x in v) if fv is not None]
                if vals:
                    cols[str(k)] = vals
                    rows = max(rows, len(vals))
            else:
                fv = _try_float(v)
                if fv is not None:
                    cols[str(k)] = [fv]
    elif isinstance(obj, list):
        for rec in obj[:MAX_ROWS]:
            if not isinstance(rec, dict):
                continue
            rows += 1
            for k, v in rec.items():
                fv = _try_float(v)
                if fv is not None:
                    cols.setdefault(str(k), []).append(fv)
    return _summarize_columns(cols, source=source, row_count=rows)


def load_tabular_results(path_or_data: Any) -> dict:
    """统一加载原始实验结果（文件路径 CSV/TSV/JSON/XLSX 或内存 dict/list）。"""
    if path_or_data is None:
        return _summarize_columns({}, source="", row_count=0)
    if isinstance(path_or_data, (dict, list)):
        return _load_json_obj(path_or_data, source="memory")

    p = Path(str(path_or_data))
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"实验数据文件不存在: {p}")
    size = p.stat().st_size
    if size > MAX_TABLE_BYTES:
        raise ValueError(f"实验数据文件超过 {MAX_TABLE_BYTES // (1024 * 1024)}MB 安全上限: {p.name}")

    ext = p.suffix.lower()
    if ext == ".csv":
        return _load_csv_text(p.read_text(encoding="utf-8-sig", errors="ignore"), delimiter=",", source=p.name)
    if ext == ".tsv":
        return _load_csv_text(p.read_text(encoding="utf-8-sig", errors="ignore"), delimiter="\t", source=p.name)
    if ext == ".json":
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return _load_json_obj(obj, source=p.name)
    if ext == ".xlsx":
        return _load_xlsx(str(p))
    raise ValueError(f"暂不支持的实验结果文件格式: {ext}（支持 .csv/.tsv/.json/.xlsx）")
