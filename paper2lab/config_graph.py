"""V3 静态配置图与安全符号求值器（零用户代码执行）。

解决 V2 痛点：
  真实科研代码仓常把参数拆在 `configs/base.yaml -> exp.yaml`（Hydra / MMEngine `_base_`）、
  启动脚本 `scripts/train.sh --lr 3e-4` 或推导式 `lr = base_lr * batch_size / 256` 中。
  本模块在**完全不执行用户代码**的前提下，静态展开配置继承链与白名单 AST 算术表达式，
  显著压低 `UNVERIFIABLE（动态确定）` 比例，并产出可回溯的 `file:line` 证据链。

安全边界：
  - 仅用 `yaml.safe_load` / `json.loads` / `tomllib.loads` / Python `ast.parse`；
  - 严格限制解压体积（单文件 ≤ 2MB）并拒绝 `..` 路径穿越；
  - 符号求值仅允许 `+ - * / // % **` 白名单二元/一元算术节点，禁止函数调用与任意代码执行。
"""
from __future__ import annotations

import ast
import json
import operator
import os
import re
import warnings
import zipfile
from pathlib import Path
from typing import Any, Optional

import yaml

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from .models import Evidence
from .synonyms import canonical_key, is_plausible, normalize_number

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CONFIG_FILES = 60

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_CLI_FLAG_RE = re.compile(
    r"--([A-Za-z][A-Za-z0-9_\-\.]*)(?:=|\s+)([^\s\\'\"`;&|><]+)"
)
_INTERP_RE = re.compile(r"\$\{([A-Za-z0-9_.\-]+)\}")


def _safe_rel(name: str) -> Optional[str]:
    norm = name.replace("\\", "/").lstrip("/")
    if not norm or ".." in norm.split("/"):
        return None
    return norm


def _read_repo_files(code_path: str) -> dict[str, str]:
    """安全读取代码 ZIP 或目录中的配置/脚本/Python 文本（只读、限大小）。"""
    out: dict[str, str] = {}
    if not code_path or not os.path.exists(code_path):
        return out
    exts = {".yaml", ".yml", ".json", ".toml", ".sh", ".py"}
    p = Path(code_path)
    if p.is_file() and p.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or info.file_size > MAX_FILE_BYTES:
                        continue
                    rel = _safe_rel(info.filename)
                    if not rel:
                        continue
                    ext = Path(rel).suffix.lower()
                    if ext not in exts:
                        continue
                    if len(out) >= MAX_CONFIG_FILES * 4:
                        break
                    try:
                        out[rel] = zf.read(info).decode("utf-8", errors="ignore")
                    except Exception:
                        continue
        except zipfile.BadZipFile:
            return out
    elif p.is_dir():
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".venv", "venv"}]
            for fn in files:
                fp = Path(root) / fn
                if fp.suffix.lower() not in exts:
                    continue
                try:
                    if fp.stat().st_size > MAX_FILE_BYTES:
                        continue
                    rel = _safe_rel(str(fp.relative_to(p)))
                    if rel:
                        out[rel] = fp.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                if len(out) >= MAX_CONFIG_FILES * 4:
                    break
    return out


def safe_eval_expr(expr: str, env: dict[str, float]) -> Optional[float]:
    """白名单 AST 安全算术求值：仅允许数字常量、已知变量名与四则/幂运算。"""
    s = (expr or "").strip()
    if not s or len(s) > 200:
        return None
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> Optional[float]:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in env:
                return float(env[node.id])
            if node.id.lower() in env:
                return float(env[node.id.lower()])
            return None
        if isinstance(node, ast.Attribute):
            # 兼容 cfg.lr / args.batch_size
            full = f"{getattr(node.value, 'id', '')}.{node.attr}".lstrip(".")
            if full in env:
                return float(env[full])
            if node.attr in env:
                return float(env[node.attr])
            return None
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            v = _eval(node.operand)
            return _UNARY_OPS[type(node.op)](v) if v is not None else None
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            lv = _eval(node.left)
            rv = _eval(node.right)
            if lv is None or rv is None:
                return None
            if isinstance(node.op, ast.Pow) and abs(rv) > 20:
                return None
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and abs(rv) < 1e-18:
                return None
            return float(_BIN_OPS[type(node.op)](lv, rv))
        return None

    try:
        res = _eval(tree)
    except Exception:
        return None
    if res is None or res != res or res in (float("inf"), float("-inf")):
        return None
    return res


def _flatten_dict(d: Any, prefix: str = "") -> dict[str, Any]:
    """把嵌套配置字典展平为 `a.b.c -> scalar`（保留叶子与短键）。"""
    out: dict[str, Any] = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        ks = str(k).strip()
        full = f"{prefix}.{ks}" if prefix else ks
        if isinstance(v, dict):
            out.update(_flatten_dict(v, full))
        elif isinstance(v, (int, float, str, bool)):
            out[full] = v
    return out


def _find_base_paths(cfg: dict, cur_path: str, all_cfg_paths: set[str]) -> list[str]:
    """识别 Hydra `defaults` 或 MMEngine `_base_` 配置继承父路径。"""
    bases: list[str] = []
    cur_dir = str(Path(cur_path).parent).replace("\\", "/")
    if cur_dir == ".":
        cur_dir = ""

    def _resolve_ref(ref: str) -> Optional[str]:
        ref = ref.strip().strip("'\"")
        if not ref or ref in ("_self_", "override"):
            return None
        cands = []
        if cur_dir:
            cands.append(f"{cur_dir}/{ref}")
        cands.append(ref)
        expanded = []
        for c in cands:
            c = os.path.normpath(c).replace("\\", "/").lstrip("./")
            expanded.append(c)
            if not c.endswith((".yaml", ".yml", ".json")):
                expanded.extend([c + ".yaml", c + ".yml", c + ".json"])
        for e in expanded:
            if e in all_cfg_paths:
                return e
        # 宽松按文件名匹配
        stem = Path(ref).stem
        for p in sorted(all_cfg_paths):
            if p != cur_path and Path(p).stem == stem:
                return p
        return None

    # 1) _base_
    b = cfg.get("_base_")
    if isinstance(b, str):
        r = _resolve_ref(b)
        if r:
            bases.append(r)
    elif isinstance(b, list):
        for item in b:
            if isinstance(item, str):
                r = _resolve_ref(item)
                if r:
                    bases.append(r)

    # 2) Hydra defaults
    defs = cfg.get("defaults")
    if isinstance(defs, list):
        for item in defs:
            if isinstance(item, str):
                r = _resolve_ref(item)
                if r:
                    bases.append(r)
            elif isinstance(item, dict):
                for group, name in item.items():
                    if isinstance(name, str):
                        r = _resolve_ref(f"{group}/{name}") or _resolve_ref(name)
                        if r:
                            bases.append(r)
    return bases


def _deep_merge(base: dict, child: dict) -> dict:
    merged = dict(base)
    for k, v in child.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def _resolve_interpolations(flat: dict[str, Any]) -> dict[str, Any]:
    """展开 `${key}` OmegaConf/Hydra 风格插值。"""
    resolved = dict(flat)
    for _ in range(3):
        changed = False
        for k, v in list(resolved.items()):
            if not isinstance(v, str) or "${" not in v:
                continue
            def _sub(m: re.Match) -> str:
                ref = m.group(1)
                if ref in resolved and not isinstance(resolved[ref], dict):
                    return str(resolved[ref])
                # 尝试按末尾叶键查
                for fk, fv in resolved.items():
                    if fk.endswith("." + ref) or fk == ref:
                        return str(fv)
                return m.group(0)
            nv = _INTERP_RE.sub(_sub, v)
            if nv != v:
                resolved[k] = nv
                changed = True
        if not changed:
            break
    return resolved


def _find_line_no(text: str, leaf_key: str) -> int:
    pat = re.compile(rf"(?:^|\s|[\"']){re.escape(leaf_key)}(?:[\"'])?\s*[:=]")
    for idx, line in enumerate(text.splitlines(), 1):
        if pat.search(line):
            return idx
    return 1


def _extract_python_expr_assignments(py_files: dict[str, str], seed_env: dict[str, float]) -> list[dict]:
    """扫描 Python 源码中的算术赋值表达式（如 `lr = base_lr * batch_size / 256`）并静态求值。"""
    evaluated: list[dict] = []
    for path, src in py_files.items():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(src)
        except SyntaxError:
            continue
        local_env = dict(seed_env)
        lines = src.splitlines()
        # 先收集本文件字面量常量
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, (int, float)) and not isinstance(node.value.value, bool):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            local_env[tgt.id] = float(node.value.value)
                            ck = canonical_key(tgt.id)
                            if ck:
                                local_env.setdefault(ck, float(node.value.value))
        # 再对包含 BinOp 的目标赋值尝试安全求值
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.BinOp):
                continue
            for tgt in node.targets:
                name = tgt.id if isinstance(tgt, ast.Name) else (
                    tgt.attr if isinstance(tgt, ast.Attribute) else ""
                )
                if not name:
                    continue
                ck = canonical_key(name)
                if not ck:
                    continue
                lineno = getattr(node, "lineno", 1)
                snippet = lines[lineno - 1].strip() if 1 <= lineno <= len(lines) else ""
                rhs = snippet.split("=", 1)[1].strip() if "=" in snippet else ""
                val = safe_eval_expr(rhs, local_env)
                if val is None:
                    continue
                if is_plausible(ck, val) is False:
                    continue
                local_env[name] = val
                local_env[ck] = val
                evaluated.append({
                    "param_key": ck,
                    "var_name": name,
                    "expr": rhs,
                    "value": val,
                    "location": f"{path}:{lineno}",
                    "snippet": snippet,
                })
    return evaluated


def build_config_graph(code_path: str) -> dict:
    """构建仓库静态配置图 + 继承展开 + CLI 覆盖 + 符号求值。

    返回:
        {
          "resolved": {canonical_key: [Evidence, ...]},
          "files": [配置文件路径...],
          "inheritance": ["base.yaml -> exp.yaml", ...],
          "cli_overrides": [{file, line, key, value, snippet}, ...],
          "expr_evaluated": [{param_key, var_name, expr, value, location, snippet}, ...],
        }
    """
    files = _read_repo_files(code_path)
    raw_cfgs: dict[str, dict] = {}
    cfg_texts: dict[str, str] = {}
    sh_files: dict[str, str] = {}
    py_files: dict[str, str] = {}

    for rel, txt in files.items():
        ext = Path(rel).suffix.lower()
        if ext in (".yaml", ".yml"):
            try:
                obj = yaml.safe_load(txt)
                if isinstance(obj, dict):
                    raw_cfgs[rel] = obj
                    cfg_texts[rel] = txt
            except Exception:
                continue
        elif ext == ".json":
            if Path(rel).name.lower() in {"package.json", "package-lock.json", "tsconfig.json"}:
                continue
            try:
                obj = json.loads(txt)
                if isinstance(obj, dict):
                    raw_cfgs[rel] = obj
                    cfg_texts[rel] = txt
            except Exception:
                continue
        elif ext == ".toml" and tomllib is not None:
            try:
                obj = tomllib.loads(txt)
                if isinstance(obj, dict):
                    raw_cfgs[rel] = obj
                    cfg_texts[rel] = txt
            except Exception:
                continue
        elif ext == ".sh":
            sh_files[rel] = txt
        elif ext == ".py":
            py_files[rel] = txt

    all_cfg_paths = set(raw_cfgs)
    inheritance: list[str] = []
    merged_cfgs: dict[str, tuple[dict, list[str]]] = {}

    def _expand(path: str, visited: set[str]) -> tuple[dict, list[str]]:
        if path in merged_cfgs:
            return merged_cfgs[path]
        if path in visited:
            return raw_cfgs.get(path, {}), [path]
        visited = visited | {path}
        cur = raw_cfgs.get(path, {})
        bases = _find_base_paths(cur, path, all_cfg_paths)
        acc: dict = {}
        chain: list[str] = []
        for b in bases:
            b_dict, b_chain = _expand(b, visited)
            acc = _deep_merge(acc, b_dict)
            for c in b_chain:
                if c not in chain:
                    chain.append(c)
            edge = f"{b} -> {path}"
            if edge not in inheritance:
                inheritance.append(edge)
        acc = _deep_merge(acc, cur)
        chain.append(path)
        merged_cfgs[path] = (acc, chain)
        return acc, chain

    resolved_ev: dict[str, list[Evidence]] = {}
    numeric_env: dict[str, float] = {}

    for path in sorted(raw_cfgs):
        merged, chain = _expand(path, set())
        flat = _resolve_interpolations(_flatten_dict(merged))
        trace_str = " -> ".join(chain)
        for full_key, val in flat.items():
            leaf = full_key.rsplit(".", 1)[-1]
            ck = canonical_key(leaf) or canonical_key(full_key)
            num_val = normalize_number(val)
            if num_val is not None:
                numeric_env.setdefault(leaf, num_val)
                numeric_env.setdefault(full_key, num_val)
                if ck:
                    numeric_env.setdefault(ck, num_val)
            if not ck:
                continue
            if num_val is not None and is_plausible(ck, num_val) is False:
                continue
            lineno = _find_line_no(cfg_texts.get(path, ""), leaf)
            ev = Evidence(
                source="code",
                location=f"{path}:{lineno}",
                snippet=f"{full_key} = {val} (配置图展开: {trace_str})",
                raw_value=str(val),
                normalized=num_val if num_val is not None else str(val),
                parser="config_graph",
            )
            resolved_ev.setdefault(ck, []).append(ev)

    # 解析 Shell 启动脚本中的 CLI 参数覆盖
    cli_overrides: list[dict] = []
    for path, txt in sorted(sh_files.items()):
        for lineno, line in enumerate(txt.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for m in _CLI_FLAG_RE.finditer(stripped):
                flag, val = m.group(1), m.group(2)
                leaf = flag.rsplit(".", 1)[-1]
                ck = canonical_key(leaf)
                if not ck:
                    continue
                num_val = normalize_number(val)
                if num_val is not None and is_plausible(ck, num_val) is False:
                    continue
                if num_val is not None:
                    numeric_env[leaf] = num_val
                    numeric_env[ck] = num_val
                cli_overrides.append({
                    "file": path, "line": lineno, "key": ck,
                    "raw_flag": flag, "value": val, "snippet": stripped[:160],
                })
                resolved_ev.setdefault(ck, []).append(Evidence(
                    source="code",
                    location=f"{path}:{lineno}",
                    snippet=stripped[:160],
                    raw_value=val,
                    normalized=num_val if num_val is not None else val,
                    parser="config_graph",
                ))

    # 扫描 Python 源码中的动态算术表达式并静态求值
    expr_evaluated = _extract_python_expr_assignments(py_files, numeric_env)
    for item in expr_evaluated:
        ck = item["param_key"]
        resolved_ev.setdefault(ck, []).append(Evidence(
            source="code",
            location=item["location"],
            snippet=f"{item['snippet']}  # 静态求值 => {item['value']:g}",
            raw_value=f"{item['value']:g}",
            normalized=item["value"],
            parser="config_graph",
        ))

    return {
        "resolved": resolved_ev,
        "files": sorted(raw_cfgs),
        "inheritance": inheritance,
        "cli_overrides": cli_overrides,
        "expr_evaluated": expr_evaluated,
    }
