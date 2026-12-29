"""知识库同步目标（Knowledge Base Target）抽象基类与共享上传调度器。

架构定位：
- 数据源模块负责提供本地收藏数据与已生成的洞察 Markdown。
- kb_backends 负责「把生成的 Markdown 文档同步到目标知识库指定目录」。
- 新增一个知识库后端（如飞书文档、ima、Obsidian）只需：
  1) 继承 KnowledgeBaseTarget，实现默认配置、鉴权/就绪检查、容器目录定位、文档创建/更新、URL 生成；
  2) 在 kb_backends/__init__.py 的 TARGET_CLASSES 里注册（register_target）；
  3) 上传候选月份计算、sha1 增量跳过、--dry-run、按目标隔离的 state.json 状态记录、请求间隔与失败汇总
     全部复用本文件的共享调度逻辑，无需重写。
"""

from datetime import datetime, date
import hashlib
import json
import os
import time

UPLOAD_MODES = {
    "incremental": "增量：只传指定范围（默认当月）内正文有变化的月份 + 汇总",
    "range": "时间段：范围内所有月份全部重传（配合 --from/--to）",
    "full": "全量：所有月份全部重传（慎用，容易触发限流）",
}


def log(msg):
    try:
        print(msg, flush=True)
    except BrokenPipeError:
        os._exit(0)


def expand(path):
    return os.path.abspath(os.path.expanduser(path))


def normalize_ym(s):
    s = (s or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m", "%Y-%m-%d", "%Y/%m", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m")
        except ValueError:
            continue
    raise ValueError("月份格式不对：%s（请写 YYYY-MM，如 2026-12）" % s)


def ym_title(ym):
    y, m = ym.split("-")[:2]
    return "%d年%02d月" % (int(y), int(m))


def range_desc(start_ym="", end_ym=""):
    if start_ym and end_ym:
        return "月份 %s ~ %s（含边界月）" % (start_ym, end_ym)
    if start_ym:
        return "收藏时间 >= %s-01" % start_ym
    if end_ym:
        return "收藏时间 <= %s 月末" % end_ym
    return "不限时间"


def ensure_state_bucket(st, target_key, scope="merged"):
    """获取（或创建）某个知识库目标、某个业务范围（默认 merged）的独立状态桶。

    结构：st["targets"][target_key]["scopes"][scope] = {
        "dirs":   {容器标识键: 容器ID},          # 如语雀目录 uuid / 飞书 folder_token
        "refs":   {文档键("2026-12"/"summary"): 目标侧文档引用ID},  # slug / doc_token / note_id / 文件路径
        "synced": {文档键: {"at": 上传时间, "sha1": 正文摘要}},
    }
    """
    ts = st.setdefault("targets", {}).setdefault(target_key, {})
    sc = ts.setdefault("scopes", {}).setdefault(scope, {})
    sc.setdefault("dirs", {})
    sc.setdefault("refs", {})
    sc.setdefault("synced", {})
    return sc


class KnowledgeBaseTarget:
    """知识库目标基类。子类只需实现目标相关的存储/接口细节。"""

    key = ""
    label = ""
    implemented = True
    ref_label = "id"            # 目标侧文档引用在日志里的名称（语雀叫 slug，飞书叫 doc_id，Obsidian 叫 path）
    supports_containers = True  # 是否支持把文档挂到目录/文件夹节点下

    def __init__(self, cfg, args=None, st=None, save_state_fn=None):
        self.cfg = cfg
        self.args = args
        self.st = st if st is not None else {}
        self.save_state_fn = save_state_fn
        self.workdir = cfg["workdir"]
        base = dict(self.default_config())
        base.update((cfg.get("targets") or {}).get(self.key) or {})
        self.tcfg = base

    # ---- 配置与鉴权（子类按需覆盖） ----
    @classmethod
    def default_config(cls):
        return {}

    @property
    def interval(self):
        return float(getattr(self.args, "interval", None) or self.tcfg.get("interval") or 3.0)

    @property
    def retries(self):
        return int(getattr(self.args, "retries", 4) or 4)

    @property
    def backoff(self):
        return float(getattr(self.args, "backoff", 20.0) or 20.0)

    def resolve_auth(self):
        """返回 (凭证或鉴权信息, 来源说明)。无鉴权要求的本地目标（如 Obsidian）可返回 (True, '本地文件系统')。"""
        return None, "无需鉴权"

    def check_ready(self):
        """返回 (ok, message)。ok=False 时 message 为给用户的缺失配置/鉴权提示。"""
        return True, ""

    def check_connection(self):
        """insight config --check 调用：执行连通性检查并打印结果，返回退出码（0 通过 / 2 未配置 / 3 接口失败）。"""
        log("该目标暂未提供连通性自检。")
        return 3

    # ---- 目标存储原语（具体后端实现） ----
    def ensure_container(self, scope, title, dry_run=False):
        """定位（必要时创建）并返回目标容器标识（目录 uuid / folder_token / 本地文件夹路径等）。"""
        raise NotImplementedError

    def ensure_container_path(self, path_titles, scope="merged", dry_run=False, toc_cache=None):
        """定位（必要时创建）多级相对目录路径并返回最后一级容器标识；空路径返回 None（根目录）。

        默认回退为单层目录实现（不支持多级目录的后端会挂到最后一级同名目录下）；
        支持层级目录的后端（如语雀 YuqueTarget）覆写本方法。
        """
        titles = [str(x).strip() for x in (path_titles or []) if str(x).strip()]
        if not titles:
            return None
        if dry_run:
            return None
        return self.ensure_container(scope, titles[-1], dry_run=False)

    def create_document(self, title, body, container_id):
        """新建文档并尽量挂到容器下，返回 (文档引用 ref, 错误信息 err)。"""
        raise NotImplementedError

    def update_document(self, ref, title, body):
        """覆盖更新已有文档，返回 (是否成功 ok, 错误信息 err)。限流重试可在子类内部处理。"""
        raise NotImplementedError

    def post_sync_hook(self, ref, container_id, title, dir_title, toc_cache=None):
        """文档创建/更新成功后的可选收尾钩子（如核对目录挂载归属）。默认无操作。"""
        return None

    def document_url(self, ref):
        """返回文档可访问链接或文件路径，用于日志与 --open-web。"""
        return ref or ""

    def home_url(self):
        """目标根地址（用于上传完成后展示），无则返回空字符串。"""
        return ""

    def failure_hint(self):
        """上传出现失败时的补充建议文案（可返回空字符串）。"""
        return ""

    # ---- 状态读写（按 target + scope 隔离） ----
    def state_bucket(self, scope="merged"):
        return ensure_state_bucket(self.st, self.key, scope)

    def save_st(self):
        if self.save_state_fn:
            self.save_state_fn(self.workdir, self.st)

    # ---- 共享上传调度（语雀 / 飞书 / ima / Obsidian 通用） ----
    def upload_merged(self, args, months_provider=None):
        """同步 out/ 下的「文章收藏-YYYY年MM月.md」与「文章收藏汇总.md」到本知识库目标。

        months_provider: 可选回调，返回本地已有收藏的月份集合（YYYY-MM），由调用方注入。
        返回进程退出码：0 成功 / 2 配置或目标未就绪 / 3 同步失败。
        """
        ok, msg = self.check_ready()
        if not ok:
            log(msg)
            return 2

        scope = "merged"
        dir_title = self.tcfg.get("merged_dir_title") or "文章收藏"
        summary_title = "文章收藏汇总"
        workdir = self.workdir
        bucket = self.state_bucket(scope)
        refs = dict(bucket.get("refs") or {})
        synced_map = bucket.setdefault("synced", {})
        args = args or self.args

        out_dir = expand(args.out) if getattr(args, "out", None) else os.path.join(workdir, "out")
        if not os.path.isdir(out_dir):
            log("输出目录不存在：%s" % out_dir)
            return 3

        all_months = set()
        if months_provider:
            try:
                all_months = set(months_provider() or [])
            except Exception:
                all_months = set()
        prefix = "文章收藏-"
        for fn in os.listdir(out_dir):
            if fn.startswith(prefix) and fn.endswith(".md"):
                tag = fn[len(prefix):-len(".md")]
                try:
                    y, m = tag.replace("年", "-").replace("月", "").split("-")
                    all_months.add("%s-%02d" % (int(y), int(m)))
                except Exception:
                    pass

        start_ym, end_ym = "", ""
        try:
            start_ym = normalize_ym(getattr(args, "start", None) or "")
            end_ym = normalize_ym(getattr(args, "end", None) or "")
        except ValueError as exc:
            log("参数有误：%s" % exc)
            return 1

        mode = getattr(args, "mode", "incremental") or "incremental"
        if getattr(args, "full", False) or getattr(args, "all", False):
            mode = "full"
        single_month = getattr(args, "month", None)
        if single_month:
            try:
                single_month = normalize_ym(single_month)
            except ValueError as exc:
                log("参数有误：%s" % exc)
                return 1
            start_ym = end_ym = single_month

        if not all_months and not os.path.exists(os.path.join(out_dir, summary_title + ".md")):
            log("暂无本地待上传的 Markdown 文件。")
            return 3

        cand = sorted(all_months, reverse=True)
        if mode == "full":
            keys = cand
        elif start_ym or end_ym:
            keys = [m for m in cand if (not start_ym or m >= start_ym) and (not end_ym or m <= end_ym)]
        else:
            today_ym = date.today().strftime("%Y-%m")
            cur = today_ym if today_ym in all_months else (max(all_months) if all_months else None)
            keys = [cur] if cur else []
        keys = [k for k in keys if k]
        doc_keys = keys + ["summary"]

        force = bool(getattr(args, "force", False)) or mode in ("range", "full") or bool(single_month)
        dry_run = bool(getattr(args, "dry_run", False))
        log("\n[文章收藏 → %s] 模式：%s" % (self.label, UPLOAD_MODES.get(mode, mode)))
        if start_ym or end_ym:
            log("范围：%s" % range_desc(start_ym, end_ym))
        log("本次候选 %d 篇：%s" % (
            len(doc_keys),
            "、".join(summary_title if k == "summary" else "文章收藏-" + k for k in doc_keys[:6])
            + (" …" if len(doc_keys) > 6 else "")))

        container_id = None
        if not dry_run and self.supports_containers:
            container_id = self.ensure_container(scope, dir_title, dry_run=False)
            if container_id:
                log("目标%s目录：「%s」（容器标识=%s）" % (self.label, dir_title, container_id))
            else:
                log("提示：未定位到「%s」目录标识，将先创建文档（后续可在目标端手动归类）。" % dir_title)

        done, failed, skipped = [], [], []
        failed_urls = []

        for i, key in enumerate(doc_keys):
            title = summary_title if key == "summary" else "文章收藏-" + ym_title(key)
            fn = title + ".md"
            path = os.path.join(out_dir, fn)
            if not os.path.exists(path):
                msg = "本地文件缺失，先跑 export"
                if key == "summary":
                    log("跳过 %s：本地文件不存在" % fn)
                    skipped.append((fn, "本地文件缺失"))
                else:
                    failed.append((fn, msg))
                continue

            with open(path, encoding="utf-8") as f:
                body = f.read()
            sha = hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
            prev_sha = (synced_map.get(key) or {}).get("sha1")
            ref = refs.get(key)

            if not force and prev_sha == sha and ref:
                log("= 跳过 %s（内容未变化）" % title)
                skipped.append((fn, "未变化"))
                continue

            if dry_run:
                act = "新建" if not ref else ("覆盖更新" if force else "增量更新")
                log("[dry-run] 将%s：%s → %s「%s」/「%s」（%s=%s，%d 字）"
                    % (act, fn, self.label, dir_title, title, self.ref_label, ref or "自动新建", len(body)))
                done.append(fn)
                continue

            if not ref:
                log("… %s 在%s还没有记录，自动新建并挂到「%s」目录 …" % (title, self.label, dir_title))
                new_ref, err = self.create_document(title, body, container_id)
                if not new_ref:
                    log("✗ 自动新建 %s 失败：%s" % (title, err))
                    failed.append((fn, "自动新建失败: %s" % err))
                    continue
                ref = new_ref
                refs[key] = ref
                bucket["refs"] = refs
                synced_map[key] = {"at": datetime.now().isoformat(timespec="seconds"), "sha1": sha}
                self.save_st()
                self.post_sync_hook(ref, container_id, title, dir_title)
                done.append(fn)
                log("✓ 新建 %s（%s=%s，%d/%d）" % (title, self.ref_label, ref, i + 1, len(doc_keys)))
                if i < len(doc_keys) - 1:
                    time.sleep(self.interval)
                continue

            ok_up, err_up = self.update_document(ref, title, body)
            if ok_up:
                log("✓ %s 已更新（%d/%d）" % (title, i + 1, len(doc_keys)))
                done.append(fn)
                synced_map[key] = {"at": datetime.now().isoformat(timespec="seconds"), "sha1": sha}
                self.save_st()
                self.post_sync_hook(ref, container_id, title, dir_title)
            else:
                log("✗ %s 失败：%s" % (title, err_up or "写入失败"))
                failed.append((fn, "写入失败"))
                failed_urls.append(self.document_url(ref))

            if i < len(doc_keys) - 1 and not dry_run:
                time.sleep(self.interval)

        bucket["refs"] = refs
        self.save_st()

        log("文章收藏同步结果（目标：%s）：共候选 %d 篇，成功/已更新 %d 篇，跳过 %d 篇，失败 %d 篇。"
            % (self.label, len(doc_keys), len(done), len(skipped), len(failed)))
        for fn, why in failed:
            log("  - %s：%s" % (fn, why))
        if failed and getattr(args, "hint_web", True):
            hint = self.failure_hint()
            if hint:
                log(hint)
        if failed and getattr(args, "open_web", False):
            import webbrowser
            for u in failed_urls:
                if u:
                    try:
                        webbrowser.open(u)
                    except Exception:
                        pass
        return 3 if failed else 0

    def upload_documents(self, docs, scope, dir_title, force=False, dry_run=False, open_web=False, hint_web=True, doc_dirs=None):
        """增量同步一组任意本地 Markdown 文档到指定 scope（如 AI 洞察 scope="insights"）。

        docs: [(doc_key, title, local_md_path), ...]
        doc_dirs（可选）: {doc_key: [相对子目录标题, ...]}，用于把不同文档放进各自的子目录
            （例如 ["2026", "2026-12"]）。完整目录路径为 [dir_title] + doc_dirs[key]；
            dir_title 为空字符串时直接以知识库根目录为起点，不创建顶层包裹目录。
        复用目标自身的 check_ready / ensure_container_path / create_document / update_document / post_sync_hook。
        状态存放在 state.json 的 targets.<key>.scopes.<scope> 下，与 merged 月度收藏桶完全隔离，
        按正文 sha1 跳过未变化文档。
        """
        ok, msg = self.check_ready()
        if not ok:
            log(msg)
            return 2

        bucket = self.state_bucket(scope)
        refs = dict(bucket.get("refs") or {})
        synced_map = bucket.setdefault("synced", {})
        dir_title = (dir_title or "").strip()

        def _parts_for(k):
            root = [dir_title] if dir_title else []
            extra = list((doc_dirs or {}).get(k) or [])
            return root + extra

        def _dir_desc(parts):
            if parts:
                return " / ".join("「%s」" % s for s in parts)
            return "「%s根目录」" % self.label

        root_desc = _dir_desc([dir_title] if dir_title else [])
        log("\n[%s → %s] 根目录位置：%s，候选 %d 篇%s" % (
            scope, self.label, root_desc, len(docs), "（dry-run 预演）" if dry_run else ""))

        toc_cache = {}
        container_cache = {}

        def _container_for(k):
            parts = _parts_for(k)
            pk = tuple(parts)
            if pk in container_cache:
                return container_cache[pk]
            cid = None
            if parts and not dry_run and self.supports_containers:
                cid = self.ensure_container_path(parts, scope, dry_run=False, toc_cache=toc_cache)
                if cid:
                    log("定位目标目录：%s（容器标识=%s）" % (_dir_desc(parts), cid))
                else:
                    log("提示：未能完整定位目录 %s，文档将挂在已确认的最近一级目录。" % _dir_desc(parts))
            container_cache[pk] = cid
            return cid

        def _post_sync(ref_val, container_id, title, ddesc):
            try:
                self.post_sync_hook(ref_val, container_id, title, ddesc, toc_cache=toc_cache)
            except TypeError:
                self.post_sync_hook(ref_val, container_id, title, ddesc)

        def _sha_of(p):
            with open(p, "rb") as f:
                return hashlib.sha1(f.read()).hexdigest()[:12]

        remote_steps = sum(
            1 for (k, t, p) in docs
            if os.path.exists(p) and not dry_run
            and (force or (synced_map.get(k) or {}).get("sha1") != _sha_of(p))
        )
        done, failed, skipped = [], [], []
        failed_urls = []
        step_no = 0
        interval_sleep = self.interval

        for key, title, path in docs:
            if not os.path.exists(path):
                log("✗ 本地文件不存在，跳过：%s" % path)
                failed.append((title, "本地文件缺失"))
                continue
            with open(path, encoding="utf-8") as f:
                body = f.read()
            sha = hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
            prev_sha = (synced_map.get(key) or {}).get("sha1")
            ref = refs.get(key)
            ddesc = _dir_desc(_parts_for(key))

            if not dry_run and not force and prev_sha == sha and ref:
                # 内容未变不重复写文档，但核对一次目录归属（自愈历史未挂目录/挂错目录的情况；dry-run 绝不写线上）
                cid = _container_for(key)
                _post_sync(ref, cid, title, ddesc)
                log("= 跳过 %s（内容未变化；目标位置 %s）" % (title, ddesc))
                skipped.append((title, "未变化"))
                continue

            if dry_run:
                if not force and prev_sha == sha and ref:
                    act = "内容未变化（仅核对目录）"
                else:
                    act = "新建" if not ref else "覆盖更新"
                loc = (("「%s」 / " % dir_title) if dir_title else "") + ddesc
                log("[dry-run] 将%s：%s → %s %s / 文档「%s」（%s=%s，%d 字）"
                    % (act, os.path.basename(path), self.label, loc,
                       title, self.ref_label, ref or "自动新建", len(body)))
                done.append(title)
                continue

            container_id = _container_for(key)
            if not ref:
                log("… %s 在%s还没有记录，新建并挂到 %s …" % (title, self.label, ddesc))
                new_ref, err = self.create_document(title, body, container_id)
                if not new_ref:
                    log("✗ 新建 %s 失败：%s" % (title, err))
                    failed.append((title, "新建失败: %s" % err))
                    continue
                ref = new_ref
                refs[key] = ref
                bucket["refs"] = refs
                synced_map[key] = {"at": datetime.now().isoformat(timespec="seconds"), "sha1": sha}
                self.save_st()
                _post_sync(ref, container_id, title, ddesc)
                done.append(title)
                step_no += 1
                log("✓ 新建 %s（%s=%s，%d/%d）→ %s" % (title, self.ref_label, ref, step_no, max(1, remote_steps), ddesc))
            else:
                ok_up, err_up = self.update_document(ref, title, body)
                step_no += 1
                if ok_up:
                    log("✓ %s 已更新（%d/%d）→ %s" % (title, step_no, max(1, remote_steps), ddesc))
                    done.append(title)
                    synced_map[key] = {"at": datetime.now().isoformat(timespec="seconds"), "sha1": sha}
                    self.save_st()
                    _post_sync(ref, container_id, title, ddesc)
                else:
                    log("✗ %s 更新失败：%s" % (title, err_up or "写入失败"))
                    failed.append((title, "更新失败"))
                    failed_urls.append(self.document_url(ref))
                    continue

            if step_no < remote_steps and interval_sleep > 0:
                time.sleep(interval_sleep)

        bucket["refs"] = refs
        if not dry_run:
            self.save_st()
        log("文档同步结果（目标：%s，范围：%s）：候选 %d，新建/更新 %d，未变化跳过 %d，失败 %d。"
            % (self.label, scope, len(docs), len(done), len(skipped), len(failed)))
        for t, why in failed:
            log("  - %s：%s" % (t, why))
        if failed and hint_web:
            hint = self.failure_hint()
            if hint:
                log(hint)
        if failed and open_web:
            import webbrowser
            for u in failed_urls:
                if u:
                    try:
                        webbrowser.open(u)
                    except Exception:
                        pass
        return 3 if failed else 0


class PlannedTarget(KnowledgeBaseTarget):
    """为后续知识库目标预留的占位后端：展示规划配置与架构说明，不执行真实写入。"""

    implemented = False

    def __init__(self, spec, cfg, args=None, st=None, save_state_fn=None):
        self.spec = spec
        self.key = spec["key"]
        self.label = spec["label"]
        self._default_cfg = dict(spec.get("defaults") or {})
        super().__init__(cfg, args=args, st=st, save_state_fn=save_state_fn)

    def default_config(self):
        return dict(self._default_cfg)

    def resolve_auth(self):
        return None, "尚未实现（预留凭证方式见下方说明）"

    def describe_plan(self):
        lines = [
            "「%s」（key=%s）已完成架构预留，尚未实现具体同步代码。" % (self.label, self.key),
            "规划配置项（写入 config.json 的 targets.%s）：%s" % (self.key, json.dumps(self.default_config(), ensure_ascii=False)),
            "规划鉴权方式：" + self.spec.get("auth_note", "见各平台开放接口文档"),
        ]
        for n in self.spec.get("notes") or []:
            lines.append("  - " + n)
        return "\n".join(lines)

    def check_ready(self):
        return False, (
            "知识库目标「%s」（%s）目前仅完成接口与配置结构预留，尚未实现同步。\n%s\n当前已实现的同步目标：yuque（语雀）。"
            % (self.label, self.key, self.describe_plan())
        )

    def check_connection(self):
        log(self.describe_plan())
        log("\n[检查] 该目标尚未实现，无法做接口连通性测试（预留状态）。当前可用目标：yuque。")
        return 2
