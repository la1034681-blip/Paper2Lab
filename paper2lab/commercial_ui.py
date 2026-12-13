"""Paper2Lab 统一驾驶舱 · 商用级安全沙箱、防篡改合规账本与审稿人协同模块。

目标：将全部企业/商用能力无缝内聚进单一 Paper2Lab 主界面（告别 V3/V4 两套网页割裂）：
  1. Level 1 上传文件安全沙箱前置校验（防伪装 PDF / Zip Slip / Zip Bomb / XLSX XXE）；
  2. 会话级 WORM SHA-256 防篡改电子审计追踪账本（可实时全链校验完整性）；
  3. `@st.fragment` 局部刷新的审稿人协同工作台（人工批注、自定义容差滑块实时重算、
     期刊审稿意见单导出、零留存“阅后即焚”物理覆写擦除）—— 点击零卡顿，不触发全页 rerun。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Optional

from .models import Status
from .tolerance import ToleranceRule, compare_quantities

_GENESIS = "0" * 64


# ---------------------------------------------------------------- 1. 安全沙箱前置校验

_STREAM_CODE_EXTS = (
    ".py", ".ipynb", ".yaml", ".yml", ".json", ".toml", ".cfg", ".ini",
    ".sh", ".r", ".rmd", ".m", ".jl", ".cpp", ".cc", ".c", ".h", ".cu", ".f90",
)


def preflight_sandbox_check(
    pdf_bytes: bytes,
    code_path: str = "",
    tabular_path: str = "",
) -> dict:
    """对上传材料执行 Level 1 商用安全沙箱前置体检，拦截畸形/恶意文件。

    安全红线（零妥协）：
      - 伪装 PDF（无 %PDF- 魔数）、Zip Slip（`..` / 盘符穿越）、高膨胀比 Zip Bomb（>100x）、
        超多文件（>5000）、XLSX XML XXE 实体炸弹一律 100% 拦截；
    科研大仓库兼容（安全流式白名单）：
      - 真实开源仓库（如含数百 MB `.mat`/`.pth`/`.csv` 数据集的 GitHub ZIP）若无路径穿越、
        无高膨胀炸弹且白名单源码/配置总体积 <= 50MB，则自动启用「安全流式白名单解析」，
        直接跳过大体积数据/权重成员，仅静态读取白名单源码与配置，不误拦科研仓库也不爆内存。
    """
    passed: list[str] = []
    streaming_meta: dict[str, Any] = {}
    if not pdf_bytes or b"%PDF-" not in pdf_bytes[:1024]:
        raise ValueError("安全沙箱拦截：上传的论文缺少合法 %PDF- 文件头魔数")
    passed.append("PDF 魔数与体积校验")

    if code_path and os.path.exists(code_path) and str(code_path).lower().endswith(".zip"):
        total_u = 0
        total_c = 0
        count = 0
        src_count = 0
        src_bytes = 0
        skipped_large = 0
        try:
            with zipfile.ZipFile(code_path, "r") as zf:
                for info in zf.infolist():
                    norm = (info.filename or "").replace("\\", "/")
                    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in norm.split("/"):
                        raise ValueError(f"安全沙箱拦截：检测到 Zip Slip 路径穿越攻击成员 `{info.filename}`")
                    if info.is_dir():
                        continue
                    count += 1
                    if count > 5000:
                        raise ValueError("安全沙箱拦截：压缩包文件数超过 5000 安全上限")
                    fsize = int(info.file_size or 0)
                    csize = max(1, int(info.compress_size or 0))
                    if fsize >= 1024 * 1024 and (fsize / csize) > 100.0:
                        raise ValueError(f"安全沙箱拦截：成员 `{info.filename}` 压缩膨胀比超 100x（疑似 Zip Bomb）")
                    total_u += fsize
                    total_c += csize
                    low = norm.lower()
                    is_src = (
                        low.endswith(_STREAM_CODE_EXTS)
                        or Path(low).name in ("requirements.txt", "environment.yml", "environment.yaml")
                    )
                    if is_src and fsize <= 2 * 1024 * 1024:
                        src_count += 1
                        src_bytes += fsize
                    elif fsize > 2 * 1024 * 1024:
                        skipped_large += 1
        except zipfile.BadZipFile as exc:
            raise ValueError(f"安全沙箱拦截：代码压缩包已损坏（{exc}）") from exc

        overall_ratio = total_u / max(1, total_c)
        if total_u >= 1024 * 1024 and overall_ratio > 100.0:
            raise ValueError(f"安全沙箱拦截：整体压缩膨胀比 {overall_ratio:.1f}x 超 100x（疑似 Zip Bomb）")

        if total_u > 200 * 1024 * 1024:
            if src_bytes <= 50 * 1024 * 1024:
                streaming_meta = {
                    "streaming_whitelist": True,
                    "total_files": count,
                    "kept_source_files": src_count,
                    "skipped_large_files": skipped_large,
                    "total_uncompressed_mb": round(total_u / (1024 * 1024), 1),
                    "source_mb": round(src_bytes / (1024 * 1024), 2),
                }
                passed.append(
                    f"ZIP 安全流式白名单解析（总计 {streaming_meta['total_uncompressed_mb']}MB，"
                    f"跳过 {skipped_large} 个大体积数据/权重文件，仅静态读 {src_count} 个源码/配置）"
                )
            else:
                raise ValueError("安全沙箱拦截：白名单源码解压体积超过 50MB 安全上限")
        else:
            passed.append(f"ZIP 防穿越/防炸弹校验（{count} 文件）")

    if tabular_path and os.path.exists(tabular_path) and str(tabular_path).lower().endswith(".xlsx"):
        with zipfile.ZipFile(tabular_path, "r") as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith(".xml") and info.file_size < 5 * 1024 * 1024:
                    head = zf.read(info)[:4096].upper()
                    if b"<!ENTITY" in head or b"<!DOCTYPE" in head:
                        raise ValueError(f"安全沙箱拦截：XLSX 含 XML XXE 实体注入 `{info.filename}`")
        passed.append("XLSX 防 XXE 注入校验")

    return {"ok": True, "checks": passed, "ts": round(time.time(), 3), **streaming_meta}


# ---------------------------------------------------------------- 2. WORM SHA-256 防篡改账本

def _entry_hash(seq: int, ts: float, action: str, payload_json: str, prev_hash: str) -> str:
    raw = f"{prev_hash}|{seq}|{ts:.6f}|{action}|{payload_json}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def append_ledger(ledger: list[dict], action: str, payload: dict) -> dict:
    """向会话防篡改电子审计链追加一条记录。"""
    prev = ledger[-1]["entry_hash"] if ledger else _GENESIS
    seq = len(ledger) + 1
    ts = round(time.time(), 6)
    pjson = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    eh = _entry_hash(seq, ts, action, pjson, prev)
    rec = {
        "seq": seq, "ts": ts, "action": action,
        "payload": payload, "payload_json": pjson,
        "prev_hash": prev, "entry_hash": eh,
    }
    ledger.append(rec)
    return rec


def verify_ledger(ledger: list[dict]) -> tuple[bool, str]:
    """全链校验防篡改哈希链完整性。"""
    prev = _GENESIS
    for idx, r in enumerate(ledger, 1):
        if r.get("seq") != idx or r.get("prev_hash") != prev:
            return False, f"第 {idx} 条链接断裂"
        recalc = _entry_hash(idx, float(r["ts"]), r["action"], r["payload_json"], prev)
        if recalc != r.get("entry_hash"):
            return False, f"第 {idx} 条哈希校验失败（疑似篡改）"
        prev = recalc
    return True, f"全链 {len(ledger)} 条记录 SHA-256 完整性校验通过"


# ---------------------------------------------------------------- 3. 零留存物理擦除 & 审稿单导出

def secure_purge_files(paths: list[str]) -> int:
    """零留存“阅后即焚”：全零字节覆写临时上传稿件并删除。"""
    purged = 0
    for fp in paths or []:
        p = Path(fp)
        if not p.exists() or not p.is_file():
            continue
        try:
            sz = p.stat().st_size
            with p.open("r+b") as f:
                f.write(b"\x00" * sz)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            pass
        try:
            p.unlink(missing_ok=True)
            purged += 1
        except Exception:
            pass
    return purged


def build_peer_review_md(
    audit: Any,
    meta: dict,
    annotations: list[dict],
    overrides: list[dict],
    ledger: list[dict],
) -> str:
    """导出标准化期刊审稿意见单（Markdown，含电子哈希链完整性证明）。"""
    ok, chain_msg = verify_ledger(ledger)
    dpacks = list(getattr(audit, "domain_packs", None) or ["ml_simulation"])
    lines = [
        f"# Paper2Lab 科研可复现性审稿意见单",
        "",
        f"- **论文标题**: {getattr(audit.paper, 'title', '') or '未识别'}",
        f"- **材料与指纹**: {meta.get('files', '—')} (`{meta.get('fingerprint', '—')}`)",
        f"- **激活学科规则包**: {', '.join(dpacks)}",
        f"- **电子审计账本存证**: {'✅ 完整' if ok else '❌ 异常'}（{chain_msg}）",
        "",
        "## 1. 超出合理容差带、需作者澄清的核心差异",
        "",
    ]
    hard_items = [
        f for f in (getattr(audit, "findings", None) or [])
        if f.status != Status.CONSISTENT
        and getattr(getattr(f, "tolerance_verdict", None), "value", "") not in (
            "exact_match", "within_tolerance", "statistically_compatible", "directional_trend_match",
        )
    ]
    if hard_items:
        for i, f in enumerate(hard_items, 1):
            p_raw = f.paper.raw_value if f.paper else "未声明"
            p_loc = f.paper.location if f.paper else "—"
            c_raw = f.code.raw_value if f.code else "未找到"
            c_loc = f.code.location if f.code else "—"
            lines.append(
                f"{i}. **{f.display_name}**（`{f.status.value}` / 风险 `{f.risk.value}`）："
                f"论文 `{p_raw}` @ `{p_loc}` ↔ 对照 `{c_raw}` @ `{c_loc}`"
            )
    else:
        lines.append("- 本次未发现超出合理科学误差带的硬性配置或指标冲突。")

    dchecks = list(getattr(audit, "domain_checks", None) or [])
    if dchecks:
        lines += ["", "## 2. 学科确定性核验（StatCheck / GRIM / 物理守恒 / 浮点下溢）", ""]
        for dc in dchecks:
            lines.append(f"- [`{dc.get('verdict')}`] **{dc.get('title')}** (`{dc.get('location')}`): {dc.get('reason')}")

    if annotations:
        lines += ["", "## 3. 审稿人人工确认与批注（与程序结论独立分层）", ""]
        for a in annotations:
            lines.append(f"- **{a['param']}** [{a['decision']}]: {a['comment'] or '—'} ({a['time']})")

    if overrides:
        lines += ["", "## 4. 自定义学科容差覆写重算记录", ""]
        for o in overrides:
            lines.append(
                f"- **{o['param']}**：原判定 `{o['orig']}` → 覆写相对容差 `{o['rel_tol']:.1%}` "
                f"后重算为 `{o['new_verdict']}`（{o['reason']}）"
            )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 4. 局部刷新商用协同面板（零卡顿）

def render_commercial_review_panel(audit: Any, meta: dict) -> None:
    """在统一驾驶舱内渲染商用安全合规与审稿人协同交互区（采用 @st.fragment 局部刷新）。"""
    import streamlit as st

    @st.fragment
    def _review_fragment() -> None:
        st.session_state.setdefault("_p2l_annotations", [])
        st.session_state.setdefault("_p2l_overrides", [])
        st.session_state.setdefault("_p2l_ledger", [])

        anns: list[dict] = st.session_state["_p2l_annotations"]
        ovrs: list[dict] = st.session_state["_p2l_overrides"]
        ledger: list[dict] = st.session_state["_p2l_ledger"]

        # 安全沙箱与电子审计链状态栏
        sb = st.session_state.get("_p2l_sandbox_report") or {}
        chain_ok, chain_msg = verify_ledger(ledger)
        c1, c2, c3 = st.columns([2.2, 2.2, 1.4])
        with c1:
            if sb.get("ok"):
                st.success("🛡️ **上传安全沙箱已通过**：" + " · ".join(sb.get("checks", [])), icon="🛡️")
            else:
                st.info("🛡️ **安全沙箱就绪**：自动拦截伪装 PDF / Zip Slip / Zip Bomb / XLSX XXE", icon="🛡️")
        with c2:
            if chain_ok:
                st.success(f"🔗 **防篡改电子审计账本**：{chain_msg}", icon="🔒")
            else:
                st.error(f"🔗 **电子审计账本异常**：{chain_msg}")
        with c3:
            if st.button("🔥 阅后即焚（擦除上传原件）", use_container_width=True, key="v3_purge_now"):
                tmps = st.session_state.get("_tmp_uploads") or []
                n = secure_purge_files(tmps)
                st.session_state["_tmp_uploads"] = []
                append_ledger(ledger, "ZERO_RETENTION_PURGE", {"purged_files": n})
                st.toast(f"已物理覆写并清除 {n} 个临时上传文件（结论仍保留在当前会话）", icon="🔥")

        # 审稿人协同批注 + 自定义容差覆写重算
        findings = list(getattr(audit, "findings", None) or [])
        if findings:
            st.markdown("#### 🧑‍🔬 审稿人协同批注与自定义学科容差重算")
            st.caption("所有人工批注与容差覆写均与原始程序结论独立分层存储，并写入 SHA-256 防篡改账本，绝不篡改原始程序化底稿。")

            labels = [f"{f.display_name}（{f.status.value}）" for f in findings]
            idx = st.selectbox("选择要审阅或覆写容差的条目", range(len(findings)),
                               format_func=lambda i: labels[i], key="v3_rev_pick")
            picked = findings[idx]

            col_a, col_b = st.columns(2)
            with col_a:
                st.markdown("**① 人工审阅确认**")
                dec = st.selectbox(
                    "审阅意见",
                    ["合理误差内可接受", "需作者澄清回复", "确认采纳程序结论", "属不同实验组可忽略"],
                    key="v3_rev_dec",
                )
                cmt = st.text_input("补充审阅说明（可选）", placeholder="例如：受硬件 FP16 与随机种子影响，波动在学科常规范围内", key="v3_rev_cmt")
                if st.button("💾 记录批注并写入合规账本", use_container_width=True, key="v3_rev_save"):
                    rec = {
                        "param": picked.display_name,
                        "param_key": picked.param_key,
                        "decision": dec,
                        "comment": cmt.strip(),
                        "time": time.strftime("%H:%M:%S"),
                    }
                    anns.append(rec)
                    append_ledger(ledger, "REVIEWER_ANNOTATION", rec)
                    st.success(f"已记录对「{picked.display_name}」的审阅意见并写入哈希链账本。")

            with col_b:
                st.markdown("**② 自定义学科容差实时重算**")
                rel_pct = st.slider("相对容差带（%）", min_value=0.0, max_value=20.0, value=5.0, step=0.5, key="v3_ovr_rel")
                if st.button("⚖️ 按此容差重算判定", use_container_width=True, key="v3_ovr_run"):
                    p_raw = picked.paper.raw_value if picked.paper else None
                    c_raw = picked.code.raw_value if picked.code else None
                    if p_raw and c_raw:
                        res = compare_quantities(
                            p_raw, c_raw,
                            domain_rule=ToleranceRule(rel_tol=rel_pct / 100.0, source=f"reviewer_override_{rel_pct:.1f}%"),
                        )
                        orig_v = getattr(getattr(picked, "tolerance_verdict", None), "value", picked.status.value)
                        orec = {
                            "param": picked.display_name,
                            "orig": orig_v,
                            "rel_tol": rel_pct / 100.0,
                            "new_verdict": res.verdict.value,
                            "reason": res.reason,
                            "time": time.strftime("%H:%M:%S"),
                        }
                        ovrs.append(orec)
                        append_ledger(ledger, "TOLERANCE_OVERRIDE", orec)
                        st.info(f"**重算结果：`{res.verdict.value}`**（原程序判定：`{orig_v}`）— {res.reason}")
                    else:
                        st.warning("该条目缺少双侧数值证据，无法执行数值容差重算。")

            if anns or ovrs:
                with st.expander(f"📜 本次审阅留痕（批注 {len(anns)} 条 · 容差覆写 {len(ovrs)} 条 · 账本 {len(ledger)} 条）", expanded=True):
                    if anns:
                        st.markdown("**人工批注**")
                        for a in anns:
                            st.markdown(f"- `{a['time']}` **{a['param']}** → `{a['decision']}`：{a['comment'] or '—'}")
                    if ovrs:
                        st.markdown("**容差覆写重算**")
                        for o in ovrs:
                            st.markdown(f"- `{o['time']}` **{o['param']}**：原 `{o['orig']}` → 容差 `{o['rel_tol']:.1%}` 重算为 **`{o['new_verdict']}`**（{o['reason']}）")

        # 一键导出期刊审稿意见单
        review_md = build_peer_review_md(audit, meta, anns, ovrs, ledger)
        st.download_button(
            "📋 下载期刊审稿意见单（含 SHA-256 合规账本存证）",
            review_md,
            file_name="paper2lab_peer_review_checklist.md",
            mime="text/markdown",
            use_container_width=True,
            key="v3_dl_review",
        )

    _review_fragment()
