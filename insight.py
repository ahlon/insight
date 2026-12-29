#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insight —— 个人收藏 AI 总结与兴趣洞察命令行工具（按日 / 按周 / 按月 / 按年）

支持今日头条、知乎、小红书、B站收藏数据的主题聚类、兴趣迁移对比、跨平台交叉信号、
精选重读与行动建议，输出 Markdown + HTML，可自动上传到语雀等知识库对应目录。

常用方式：
  insight                                  进入交互式菜单
  insight --monthly                        生成月度洞察（默认取本地最新有数据的月份）
  insight --daily --date today             生成今日日度洞察
  insight --weekly --prev                  生成上一完整周（周一至周日）洞察
  insight -w 2026-W52                      生成指定 ISO 周洞察
  insight --yearly --year 2026             生成年度洞察
  insight --dry-run --weekly               预检周期与上传计划（不调模型、不写线上）
  insight config --ai-provider codebuddy-cli  切换模型通道
  insight doctor                           AI 模型通道自检
  insight status                           查看数据源条数、覆盖日期与同步概况
"""

import argparse
import json
import os
import shlex
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.realpath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from kb_backends import create_target, default_target_configs, norm_target_key
from kb_backends.base import ensure_state_bucket
from ai_insights import (
    AI_DEFAULT_CONFIG,
    cmd_insights as _core_cmd_insights,
    doctor_report as _core_doctor_report,
)

PROVIDER_ALIASES = {
    "codex": "codex-cli", "codex-cli": "codex-cli",
    "codebuddy": "codebuddy-cli", "codebuddy-cli": "codebuddy-cli", "cbc": "codebuddy-cli",
    "auto": "auto", "openai": "openai", "ollama": "ollama",
    "claude": "claude-cli", "claude-cli": "claude-cli", "local": "local",
}
PROVIDER_CHOICES_HINT = "codex-cli / codebuddy-cli / auto / openai / ollama / claude-cli / local"

PLATFORM_ORDER = ["toutiao", "zhihu", "xiaohongshu", "bilibili"]
PLATFORM_SHORT = {"toutiao": "头条", "zhihu": "知乎", "xiaohongshu": "小红书", "bilibili": "B站"}
SRC_TAGS = {"toutiao": "【头条】", "zhihu": "【知乎】", "xiaohongshu": "【小红书】", "bilibili": "【B站】"}
PLATFORM_FULL = {"toutiao": "今日头条", "zhihu": "知乎", "xiaohongshu": "小红书", "bilibili": "哔哩哔哩"}

PALETTE_CSS = """
  :root {
    color-scheme: light dark;
    --bg: #ffffff;
    --fg: #1f2328;
    --fg-soft: #3f4653;
    --muted: #667085;
    --faint: #98a1ae;
    --rule: #e5e7eb;
    --rule-soft: #f1f2f4;
    --surface: #f6f8fa;
    --tag-bg: #eef1f5;
    --tag-fg: #4b5563;
    --accent: #1d5fd6;
    --hover: #fafbfc;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #15171b;
      --fg: #e6e8ec;
      --fg-soft: #cdd2da;
      --muted: #9aa3af;
      --faint: #737c88;
      --rule: #2b2f37;
      --rule-soft: #23262d;
      --surface: #1c1f25;
      --tag-bg: #262a32;
      --tag-fg: #b7bec9;
      --accent: #7aa7ff;
      --hover: #1a1d22;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--fg);
         font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB",
                      "Microsoft YaHei", "Segoe UI", sans-serif;
         font-size: 16px; line-height: 1.85; -webkit-font-smoothing: antialiased; }
  a { color: var(--accent); }
  .dot { margin: 0 .5em; color: var(--faint); }
  @media print {
    :root { --bg: #fff; --fg: #1f2328; --fg-soft: #3f4653; --muted: #667085;
            --faint: #98a1ae; --rule: #e5e7eb; --rule-soft: #f1f2f4;
            --surface: #f6f8fa; --tag-bg: #eef1f5; --tag-fg: #4b5563; --accent: #1d5fd6; }
  }
"""


def log(msg=""):
    print(msg, flush=True)


def expand(path):
    return os.path.abspath(os.path.expanduser(str(path)))


# ==========================================================================
# 配置与状态
# ==========================================================================

DEFAULT_CONFIG = {
    "workdir": "",
    "data_dir": "",
    "ai": dict(AI_DEFAULT_CONFIG),
    "sync": {"target": "yuque"},
    "targets": default_target_configs(),
}


def config_path_from(args):
    p = getattr(args, "config", None)
    return expand(p) if p else os.path.join(BASE_DIR, "config.json")


def _resolve_rel_path(val, base_dir):
    val = (val or "").strip()
    if not val:
        return ""
    if os.path.isabs(os.path.expanduser(val)):
        return expand(val)
    return expand(os.path.join(base_dir, val))


def load_config(args):
    cfg_path = config_path_from(args)
    cfg_dir = os.path.dirname(cfg_path)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    user_cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                user_cfg = json.load(f)
        except Exception as e:
            raise SystemExit("配置文件解析失败 %s: %s" % (cfg_path, e))
        if not isinstance(user_cfg, dict):
            raise SystemExit("配置文件顶层必须是 JSON 对象：%s" % cfg_path)

    for k, v in user_cfg.items():
        if k in ("targets",):
            continue
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v

    for tkey, tval in (user_cfg.get("targets") or {}).items():
        if isinstance(tval, dict):
            cfg.setdefault("targets", {}).setdefault(tkey, {}).update(tval)

    # 兼容顶层 yuque 配置块
    yq = cfg["targets"].get("yuque") or {}
    if isinstance(user_cfg.get("yuque"), dict):
        merged_yq = dict(yq)
        merged_yq.update(user_cfg["yuque"])
        yq = merged_yq
        cfg["targets"]["yuque"] = yq
    cfg["yuque"] = yq

    # workdir：放 out/、state.json 的目录（默认程序所在目录）
    wd_arg = (getattr(args, "workdir", None) or "").strip()
    if wd_arg:
        cfg["workdir"] = expand(wd_arg)
    else:
        cfg["workdir"] = _resolve_rel_path(cfg.get("workdir"), cfg_dir) or BASE_DIR

    # data_dir：收藏 JSON 数据所在目录（默认取 workdir）
    dd_arg = (getattr(args, "data_dir", None) or "").strip()
    if dd_arg:
        cfg["data_dir"] = expand(dd_arg)
    else:
        cfg["data_dir"] = _resolve_rel_path(cfg.get("data_dir"), cfg_dir) or cfg["workdir"]

    raw_target = (getattr(args, "target", None) or (cfg.get("sync") or {}).get("target") or "yuque")
    try:
        cfg.setdefault("sync", {})["target"] = norm_target_key(raw_target)
    except ValueError as e:
        raise SystemExit(str(e))

    cfg["_config_path"] = cfg_path
    return cfg


def load_state(workdir):
    p = os.path.join(workdir, "state.json")
    st = {}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            st = {}
    if not isinstance(st, dict):
        st = {}
    st.setdefault("targets", {})
    st.setdefault("platform_dirs", {})
    return st


def save_state(workdir, st):
    os.makedirs(workdir, exist_ok=True)
    p = os.path.join(workdir, "state.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)


def _atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


# ==========================================================================
# 收藏数据源（读取 <plat>/favorites.json 紧凑记录）
# ==========================================================================

def _record_file_for(data_dir, plat):
    cands = [
        os.path.join(data_dir, plat, "favorites.json"),
        os.path.join(data_dir, "data", plat, "favorites.json"),
        os.path.join(data_dir, plat + ".json"),
    ]
    if plat == "toutiao":
        cands += [
            os.path.join(data_dir, "favorites.json"),
            os.path.join(data_dir, "data", "favorites.json"),
        ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def load_records(data_dir, plat):
    fp = _record_file_for(data_dir, plat)
    if not fp:
        return []
    try:
        with open(fp, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception as e:
        log("读取收藏文件失败 %s：%s" % (fp, e))
        return []
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict) and isinstance(obj.get("items"), list):
        return [r for r in obj["items"] if isinstance(r, dict)]
    return []


def load_merged_records(data_dir):
    merged = []
    for plat in PLATFORM_ORDER:
        for r in load_records(data_dir, plat):
            if not r.get("at"):
                continue
            r2 = dict(r)
            r2["_plat"] = plat
            merged.append(r2)
    return merged


def kind_of(r):
    k = r.get("kind")
    if k in ("视频", "文章", "图文"):
        return k
    ct = r.get("ct")
    if ct == 60:
        return "文章"
    if ct in (0, 49):
        return "视频"
    return "图文"


def url_of(r, plat="toutiao"):
    if r.get("u"):
        return r["u"]
    p = plat or r.get("_plat") or "toutiao"
    if p == "toutiao" and r.get("id"):
        seg = {"文章": "article", "视频": "video", "图文": "group"}[kind_of(r)]
        return "https://www.toutiao.com/%s/%s/" % (seg, r["id"])
    return ""


def src_tag(r):
    return SRC_TAGS.get(r.get("_plat") or "toutiao", "【头条】")


def build_ops(cfg):
    return {
        "load_merged_records": lambda _wd: load_merged_records(cfg["data_dir"]),
        "kind_of": kind_of,
        "url_of": url_of,
        "src_tag": src_tag,
        "platform_order": list(PLATFORM_ORDER),
        "platform_short": dict(PLATFORM_SHORT),
        "palette_css": PALETTE_CSS,
        "load_state": load_state,
        "save_state": save_state,
        "create_target": create_target,
    }


# ==========================================================================
# 子命令实现
# ==========================================================================

def cmd_run(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    ops = build_ops(cfg)
    return int(_core_cmd_insights(args, cfg, ops) or 0)


def cmd_doctor(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    ops = build_ops(cfg)
    log(_core_doctor_report(cfg, ops))
    return 0


def _fmt_ts_range(items):
    ts = [int(r["at"]) for r in items if r.get("at")]
    if not ts:
        return "（无带时间戳的记录）"
    return "%s 至 %s" % (datetime.fromtimestamp(min(ts)).strftime("%Y-%m-%d"),
                         datetime.fromtimestamp(max(ts)).strftime("%Y-%m-%d"))


def cmd_status(args):
    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    data_dir = cfg["data_dir"]
    aicfg = cfg.get("ai") or {}
    yc = ((cfg.get("targets") or {}).get("yuque")) or {}
    ins_ns = (yc.get("insights_namespace") or yc.get("namespace") or "").strip()
    ins_repo = (yc.get("insights_repo") or yc.get("repo") or "").strip()
    st = load_state(cfg["workdir"])
    scopes = ((st.get("targets") or {}).get("yuque") or {}).get("scopes") or {}
    ins_scope_key = "insights@%s/%s" % (ins_ns, ins_repo) if (ins_ns and ins_repo) else "insights"
    refs = (scopes.get(ins_scope_key) or {}).get("refs") or {}

    log("【insight 数据与配置概况】")
    log("配置文件：%s（%s）" % (cfg["_config_path"], "已存在" if os.path.exists(cfg["_config_path"]) else "未创建，使用默认值"))
    log("数据源目录 data_dir：%s" % data_dir)
    total = 0
    for plat in PLATFORM_ORDER:
        recs = load_records(data_dir, plat)
        dated = [r for r in recs if r.get("at")]
        fp = _record_file_for(data_dir, plat)
        total += len(dated)
        log("  - %-11s（%-4s）：%5d 条（带时间）  范围：%s  文件：%s" % (
            plat, PLATFORM_SHORT[plat], len(dated), _fmt_ts_range(dated),
            fp or "未找到对应 JSON"))
    log("四平台合计有效收藏：%d 条" % total)
    log("本地输出目录：%s" % os.path.join(cfg["workdir"], "out", "insights"))
    out_dir = os.path.join(cfg["workdir"], "out", "insights")
    local_md = sorted(f for f in os.listdir(out_dir) if f.endswith(".md")) if os.path.isdir(out_dir) else []
    log("已生成 Markdown 洞察：%d 篇" % len(local_md))
    log("AI 模型通道 provider：%s ｜ 生成后自动上传 auto_upload：%s" % (aicfg.get("provider"), aicfg.get("auto_upload", True)))
    log("语雀目标知识库：%s ｜ 已登记线上文档引用：%d 篇（state.json scope=%s）" % (
        ("https://www.yuque.com/%s/%s" % (ins_ns, ins_repo)) if (ins_ns and ins_repo) else "（未配置 namespace/repo）",
        len(refs), ins_scope_key))
    return 0


def _parse_bool_str(s):
    v = str(s).strip().lower()
    if v in ("true", "yes", "on", "1"):
        return True
    if v in ("false", "no", "off", "0"):
        return False
    raise ValueError("布尔开关只支持 true/false（或 yes/no、1/0）：%s" % s)


def _print_config_summary(cfg):
    aicfg = cfg.get("ai") or {}
    yc = ((cfg.get("targets") or {}).get("yuque")) or {}
    ins_ns = (yc.get("insights_namespace") or yc.get("namespace") or "").strip()
    ins_repo = (yc.get("insights_repo") or yc.get("repo") or "").strip()
    log("【insight 当前配置】（%s）" % cfg["_config_path"])
    log("  data_dir（收藏数据源目录）：%s" % cfg["data_dir"])
    log("  workdir（输出与状态目录）：%s" % cfg["workdir"])
    log("  ai.provider（模型通道）：%s" % aicfg.get("provider"))
    log("  ai.model（指定模型，留空用默认）：%s" % (aicfg.get("model") or "（默认）"))
    log("  ai.auto_upload（生成后自动上传）：%s" % aicfg.get("auto_upload", True))
    log("  语雀洞察知识库：%s ｜ 目录布局 insights_layout=%s ｜ 外层目录=%s" % (
        ("%s/%s" % (ins_ns, ins_repo)) if (ins_ns or ins_repo) else "（未填写）",
        yc.get("insights_layout") or "year_month",
        ("「%s」" % yc["insights_dir_title"]) if yc.get("insights_dir_title") else "知识库根目录"))


def cmd_config(args):
    cfg_path = config_path_from(args)
    raw = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                raw = json.load(f) or {}
        except Exception as e:
            log("读取配置文件失败 %s：%s" % (cfg_path, e))
            return 1
    if not isinstance(raw, dict):
        raw = {}

    changed = []
    if getattr(args, "ai_provider", None):
        p = PROVIDER_ALIASES.get(args.ai_provider.strip().lower())
        if not p:
            log("不支持的模型通道：%s（可选：%s）" % (args.ai_provider, PROVIDER_CHOICES_HINT))
            return 1
        raw.setdefault("ai", {})["provider"] = p
        changed.append("ai.provider=%s" % p)
    if getattr(args, "auto_upload", None) is not None:
        try:
            au = _parse_bool_str(args.auto_upload)
        except ValueError as e:
            log(str(e))
            return 1
        raw.setdefault("ai", {})["auto_upload"] = au
        changed.append("ai.auto_upload=%s" % ("true" if au else "false"))
    if getattr(args, "set_data_dir", None) is not None:
        v = args.set_data_dir.strip()
        raw["data_dir"] = expand(v) if v else ""
        changed.append("data_dir=%s" % (raw["data_dir"] or "（默认 workdir）"))

    if changed:
        _atomic_write_json(cfg_path, raw)
        log("已更新配置：%s" % "，".join(changed))

    try:
        cfg = load_config(args)
    except SystemExit as e:
        log(str(e))
        return 1
    _print_config_summary(cfg)

    if getattr(args, "check", False):
        target_key = cfg.get("sync", {}).get("target") or "yuque"
        st = load_state(cfg["workdir"])
        t = create_target(target_key, cfg, args=args, st=st, save_state_fn=save_state)
        if getattr(t, "key", "") == "yuque":
            ns = (t.tcfg.get("insights_namespace") or "").strip()
            repo = (t.tcfg.get("insights_repo") or "").strip()
            if ns:
                t.tcfg["namespace"] = ns
            if repo:
                t.tcfg["repo"] = repo
        log("\n正在检查知识库目标「%s」连通性…" % t.label)
        return int(t.check_connection() or 0)
    return 0


# ==========================================================================
# 交互式菜单
# ==========================================================================

def _ask(prompt, default=""):
    try:
        s = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if s.lower() in ("q", "quit", "esc", "back"):
        return None
    return s or default


def _ask_custom_period_args():
    items = [
        ("day", "按日洞察：指定某天（YYYY-MM-DD 或 today）"),
        ("week", "按周洞察：指定周内日期 YYYY-MM-DD 或周标识 YYYY-Www"),
        ("month", "按月洞察：指定月份 YYYY-MM"),
        ("year", "按年洞察：指定年份 YYYY"),
    ]
    for i, (_k, label) in enumerate(items, 1):
        log("  %d. %s" % (i, label))
    log("  0. 返回")
    pick = _ask("选择粒度 [1-4，回车默认 3]: ", "3")
    if pick is None or pick == "0":
        return None
    mp = {"1": "day", "2": "week", "3": "month", "4": "year",
          "day": "day", "week": "week", "month": "month", "year": "year"}
    kind = mp.get(pick.lower())
    if not kind:
        log("无效选择。")
        return None
    from ai_insights import parse_date_flexible, normalize_week_key, parse_period_key
    raw = _ask("请输入对应日期/周/月/年：")
    if not raw:
        return None
    try:
        if kind == "day":
            return ["--daily", "--date", parse_date_flexible(raw).isoformat()]
        if kind == "week":
            if "-" in raw and raw.split("-")[1].upper().startswith("W"):
                return ["--weekly", "--week", normalize_week_key(raw)]
            return ["--weekly", "--date", parse_date_flexible(raw).isoformat()]
        if kind == "month":
            if len(raw) == 4 and raw.isdigit():
                return ["--monthly", "--date", raw + "-01"]
            parse_period_key("month", raw)
            return ["--monthly", "--month", raw]
        return ["--yearly", "--year", parse_period_key("year", raw)]
    except ValueError as e:
        log("输入格式有误：%s" % e)
        return None


def _menu_config(cfg):
    while True:
        log("\n【模型与同步配置】")
        log("  1. 切换模型通道（codex-cli / codebuddy-cli / auto 等）")
        log("  2. 开关「生成后自动上传知识库」（ai.auto_upload）")
        log("  3. 检查 AI 模型通道状态（doctor）")
        log("  4. 检查语雀知识库连通性")
        log("  5. 修改默认收藏数据源目录（data_dir）")
        log("  0. 返回主菜单")
        c = _ask("请选择 [0-5]: ", "0")
        if c is None or c == "0":
            return
        if c == "1":
            log("可选通道：%s" % PROVIDER_CHOICES_HINT)
            p = _ask("输入通道名称（输入 codex / codebuddy 也可）：")
            if p:
                main(["config", "--ai-provider", p])
        elif c == "2":
            cur = (cfg.get("ai") or {}).get("auto_upload", True)
            log("当前 ai.auto_upload=%s" % ("true" if cur else "false"))
            v = _ask("设为 true 还是 false？（true=自动上传 / false=默认仅本地）：")
            if v:
                main(["config", "--auto-upload", v])
        elif c == "3":
            main(["doctor"])
        elif c == "4":
            main(["config", "--check"])
        elif c == "5":
            d = _ask("新的 data_dir 绝对路径（留空取消）：", "")
            if d:
                main(["config", "--data-dir", d])
        else:
            log("无效选项。")
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit:
            pass


class _NS:
    workdir = None
    data_dir = None
    config = None
    target = None


NS_FOR_REPL = _NS()


def run_repl():
    log("进入 insight 交互模式（输入 q 或 0 退出）。")
    while True:
        try:
            cfg = load_config(NS_FOR_REPL)
        except SystemExit as e:
            log(str(e))
            return 1
        aicfg = cfg.get("ai") or {}
        au = aicfg.get("auto_upload", True)
        log("\n===============================")
        log("insight · 收藏洞察")
        log("模型通道：%s ｜ 生成后自动上传：%s ｜ 数据源：%s" % (
            aicfg.get("provider"), "开" if au else "关", cfg["data_dir"]))
        log("===============================")
        menu = [
            ("1", "本月洞察（本月截至今天）", ["--monthly", "--date", "today"]),
            ("2", "上月洞察（上一个完整自然月）", ["--monthly", "--prev"]),
            ("3", "本周洞察（本周一至今天所在周）", ["--weekly", "--date", "today"]),
            ("4", "上周洞察（上一个完整周，周一至周日）", ["--weekly", "--prev"]),
            ("5", "今日日度洞察", ["--daily", "--date", "today"]),
            ("6", "昨日日度洞察", ["--daily", "--prev"]),
            ("7", "指定日期 / 周 / 月 / 年生成", None),
            ("8", "离线本地规则版（本月，免费秒出，仅本地不上传）", ["--monthly", "--date", "today", "--local"]),
            ("9", "只上传本地已生成的洞察（--upload-only）", ["--upload-only"]),
            ("10", "预检本期与上传计划（--dry-run，不调模型、不写线上）", ["--monthly", "--date", "today", "--dry-run"]),
            ("11", "查看数据源与同步状态（status）", "status"),
            ("12", "模型通道与同步配置", "config"),
            ("0", "退出", None),
        ]
        for num, label, spec in menu:
            extra = ""
            if isinstance(spec, list) and au and not any(x in spec for x in ("--local", "--upload-only", "--dry-run")):
                extra = "（生成后自动同步知识库）"
            log("  %2s. %s%s" % (num, label, extra))
        c = _ask("\n请选择 [0-12]: ", "0")
        if c is None or c in ("0", "exit"):
            log("再见。")
            return 0
        chosen = next((m for m in menu if m[0] == c), None)
        if not chosen:
            log("无效选项：%s" % c)
            continue
        spec = chosen[2]
        if chosen[0] == "7":
            spec = _ask_custom_period_args()
            if not spec:
                continue
        if spec == "status":
            main(["status"])
            continue
        if spec == "config":
            _menu_config(cfg)
            continue
        argv = list(spec)
        log("\n$ insight %s" % " ".join(shlex.quote(a) for a in argv))
        main(argv)


# ==========================================================================
# argparse 入口
# ==========================================================================

def _add_common(p, with_data_dir=True):
    p.add_argument("--workdir", help="输出与 state.json 所在工作目录（默认程序所在目录）")
    p.add_argument("--config", help="配置文件路径（默认程序所在目录下的 config.json）")
    if with_data_dir:
        p.add_argument("--data-dir", dest="data_dir", default=None,
                       help="收藏数据源目录（指向包含 <平台>/favorites.json 或 data/<平台>/favorites.json 的目录）")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="insight",
        description="个人收藏 AI 总结与兴趣洞察 CLI（日 / 周 / 月 / 年四粒度，输出 Markdown + HTML，可自动同步知识库对应目录）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  insight                                      进入交互式菜单\n"
            "  insight --monthly                            生成本地最新月份洞察\n"
            "  insight --daily --date 2026-12-28            生成指定日洞察\n"
            "  insight --weekly --prev                      生成上一完整周洞察\n"
            "  insight -w 2026-W52 --provider codex-cli     指定 ISO 周与模型通道\n"
            "  insight --yearly --year 2026                 生成年度洞察\n"
            "  insight --no-upload --daily                  本次只生成到本地不上传\n"
            "  insight --upload-only --weekly               只上传本地已生成的周度洞察\n"
            "  insight config --ai-provider codebuddy-cli   切换默认模型通道\n"
            "  insight config --auto-upload false           全局关闭生成后自动上传\n"
            "  insight config --data-dir /path/to/data      设置默认收藏数据目录\n"
            "  insight status / insight doctor              查看数据概况 / 模型通道自检\n"
        ),
    )
    sub = parser.add_subparsers(dest="command")

    ins = sub.add_parser(
        "run", aliases=["generate", "g"],
        help="生成洞察（默认子命令：直接输 insight --daily 等参数也会进入此命令）",
        description="对本地收藏按日、自然周（周一至周日）、月或年生成 AI 收藏总结与兴趣洞察（Markdown + HTML）。\n"
                    "文件名与标题统一以「每日洞察-」「每周洞察-」「每月洞察-」「每年洞察-」开头。\n"
                    "默认模型通道为 codex-cli，可通过 --provider、config.json ai.provider 或 insight config --ai-provider 切换。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common(ins)
    pg = ins.add_mutually_exclusive_group()
    pg.add_argument("--period", metavar="day|week|month|year", default=None,
                    help="洞察粒度：day / week（自然周周一至周日）/ month（默认）/ year，也接受 daily/weekly/monthly/yearly 或中文 日/周/月/年")
    pg.add_argument("--daily", action="store_const", const="day", dest="period", help="按日洞察（等价于 --period day）")
    pg.add_argument("--weekly", action="store_const", const="week", dest="period", help="按周洞察（自然周周一至周日）")
    pg.add_argument("--monthly", action="store_const", const="month", dest="period", help="按月洞察（默认粒度）")
    pg.add_argument("--yearly", action="store_const", const="year", dest="period", help="按年洞察")
    ins.add_argument("--date", metavar="YYYY-MM-DD", default=None,
                     help="指定日期（按日取该天，按周取所在自然周，按月/年取所在月/年；也支持 today / yesterday）")
    ins.add_argument("-w", "--week", metavar="YYYY-Www", default=None,
                     help="指定 ISO 自然周（如 2026-W52），自动按周洞察；可与 --prev 搭配取上一周")
    ins.add_argument("--year", metavar="YYYY", default=None, help="指定年份（如 2026），自动按年洞察")
    ins.add_argument("-m", "--month", metavar="YYYY-MM", help="指定分析月份 YYYY-MM（默认本地最新有数据的月份）")
    ins.add_argument("--prev", "--last", action="store_true", dest="prev",
                     help="分析上一个完整日历周期（昨日/上周/上月/去年）；若同时给了日期类参数则相对该锚点前移一期")
    ins.add_argument("--last-month", action="store_true", help="明确分析上一个自然月（等价于 --monthly --prev）")
    ins.add_argument("--from", "--start", dest="start", metavar="起始周期",
                     help="批量生成起始周期（含）：按月 YYYY-MM（默认），按日 YYYY-MM-DD，按周 YYYY-MM-DD 或 YYYY-Www，按年 YYYY")
    ins.add_argument("--to", "--end", dest="end", metavar="结束周期", help="批量生成结束周期（含），格式同 --from")
    ins.add_argument("--provider", choices=("codex-cli", "codebuddy-cli", "auto", "openai", "ollama", "claude-cli", "local"),
                     default=None, help="单次指定模型通道（不改 config.json）")
    ins.add_argument("--local", action="store_true", help="离线本地规则版：不调用大模型，关键词聚类与精确统计秒出（默认不自动上传）")
    ins.add_argument("--model", help="覆盖模型名（codex-cli 的 -m 模型；codebuddy-cli 模型 ID；OpenAI 兼容接口模型名）")
    ins.add_argument("--base-url", help="覆盖 OpenAI 兼容接口 base_url")
    ins.add_argument("--max-items", type=int, default=None, help="每个周期最多送模型精读的条数（默认 1500，统计数字仍按全量算）")
    ins.add_argument("--batch-size", type=int, default=None, help="每批送模型条数（默认 250，超出自动分批并行归纳再汇总）")
    ins.add_argument("--workers", type=int, default=None, help="分批并行并发数（默认 3，范围 1-5）")
    ins.add_argument("--force", action="store_true", help="忽略本地 AI 缓存重新调用模型生成")
    ins.add_argument("--format", choices=("both", "md", "html"), default="both", help="输出格式：both（默认）/ md / html")
    ins.add_argument("--out", metavar="目录", help="洞察输出目录（默认 <workdir>/out/insights；自定义目录默认不自动上传）")
    upg = ins.add_mutually_exclusive_group()
    upg.add_argument("--upload", action="store_true", help="强制生成后上传到知识库（优先于 auto_upload 与安全边界）")
    upg.add_argument("--no-upload", action="store_true", dest="no_upload", help="本次生成后只在本地输出不上传（覆盖 ai.auto_upload=true）")
    ins.add_argument("--upload-only", action="store_true",
                     help="不调模型，只上传本地已生成的洞察：不带粒度/日期传全部本地洞察，指定粒度传该粒度全部篇目，指定日期只传对应篇")
    ins.add_argument("--force-upload", action="store_true", help="上传时忽略 sha1 指纹强制覆盖更新目标篇")
    ins.add_argument("--target", metavar="目标", default=None, help="知识库目标（默认 yuque，取 config.json 的 sync.target）")
    ins.add_argument("--token", help="知识库鉴权 token（默认自动读环境变量、项目 .env 或语雀 skill 配置）")
    ins.add_argument("--interval", type=float, default=None, metavar="秒", help="上传每篇请求间隔秒数（语雀默认 3 秒）")
    ins.add_argument("--retries", type=int, default=4, help="上传触发限流时的重试次数（默认 4）")
    ins.add_argument("--backoff", type=float, default=20.0, help="上传限流退避基数秒（默认 20）")
    ins.add_argument("--open-web", action="store_true", help="上传失败时自动在浏览器打开对应文档网页")
    ins.add_argument("--dry-run", action="store_true", help="只预检粒度/周期/条数/模型通道与上传计划，不调模型、不做任何线上写操作")
    ins.add_argument("--doctor", action="store_true", help="只做 AI 模型通道自检")
    ins.set_defaults(func=cmd_run)

    c = sub.add_parser("config", help="查看或修改配置（模型通道、自动上传开关、数据源目录）及连通性检查")
    _add_common(c, with_data_dir=False)
    c.add_argument("--ai-provider", dest="ai_provider", metavar="通道", default=None,
                   help="设置默认模型通道并写入 config.json（支持 codex / codebuddy / cbc 等简写）：" + PROVIDER_CHOICES_HINT)
    c.add_argument("--auto-upload", dest="auto_upload", metavar="true|false", default=None,
                   help="设置生成后是否自动上传知识库（true / false），写入 config.json")
    c.add_argument("--data-dir", dest="set_data_dir", metavar="路径", default=None,
                   help="设置默认收藏数据源目录 data_dir 并写入 config.json")
    c.add_argument("--check", action="store_true", help="检查当前知识库目标接口连通性（语雀读取目录树测试）")
    c.set_defaults(func=cmd_config)

    d = sub.add_parser("doctor", help="AI 模型通道自检（Codex CLI 登录、CodeBuddy CLI、API Key、Ollama）")
    _add_common(d)
    d.set_defaults(func=cmd_doctor)

    s = sub.add_parser("status", aliases=["sources", "info"], help="查看数据源条数、日期范围、本地报告与知识库同步概况")
    _add_common(s)
    s.add_argument("--target", default=None)
    s.set_defaults(func=cmd_status)

    sub.add_parser("repl", help="进入交互式菜单").set_defaults(func=lambda _a: run_repl())
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        if sys.stdin.isatty():
            return run_repl()
        build_parser().print_help()
        return 0
    known_cmds = {"run", "generate", "g", "config", "doctor", "status", "sources", "info", "repl", "-h", "--help"}
    if argv[0] not in known_cmds:
        # 支持直接 insight --daily ... 或 help
        if argv[0] == "insight":
            argv = argv[1:]
        elif argv[0] == "help":
            build_parser().print_help()
            return 0
        if not argv:
            return 0
        if argv[0].startswith("-"):
            argv = ["run"] + argv
        else:
            build_parser().parse_args(argv)  # 触发标准未知命令报错
            return 2
    if argv and argv[0] == "repl":
        return run_repl()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stdout.write("\n已中断。\n")
        sys.exit(130)
