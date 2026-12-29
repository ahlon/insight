"""语雀（Yuque）知识库同步后端实现。"""

import json
import os
import time
import urllib.error
import urllib.request

from .base import KnowledgeBaseTarget, log

BASE_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def api_request(ns, repo, path, method="GET", body=None, token=None, timeout=30):
    """语雀 OpenAPI v2 请求。返回 (http_status, resp_dict)。"""
    url = "https://www.yuque.com/api/v2/repos/%s/%s%s" % (ns, repo, path)
    data = None
    headers = {"X-Auth-Token": token, "Content-Type": "application/json",
               "User-Agent": "insight/1.0"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"raw": raw}
    except Exception as e:
        return 0, {"error": str(e)}


def read_env_token(fp):
    if not os.path.exists(fp):
        return None
    try:
        for line in open(fp, encoding="utf-8"):
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("YUQUE_TOKEN", "YUQUE_API_TOKEN"):
                return v.strip().strip('"').strip("'") or None
    except Exception:
        pass
    return None


def resolve_yuque_token(args=None, tcfg=None, workdir=None):
    """返回 (token, 来源说明)。优先级：--token > 环境变量 > 项目 .env > config.json > 本机语雀 skill .env 兜底。"""
    tcfg = tcfg or {}
    if args is not None and getattr(args, "token", None):
        return args.token, "命令行 --token"
    for env in ("YUQUE_TOKEN", "YUQUE_API_TOKEN"):
        if os.environ.get(env):
            return os.environ[env], "环境变量 " + env
    dirs = []
    if workdir:
        dirs.append(workdir)
    if BASE_DIR not in dirs:
        dirs.append(BASE_DIR)
    for d in dirs:
        fp = os.path.join(d, ".env")
        tok = read_env_token(fp)
        if tok:
            return tok, "文件 " + fp
    if tcfg.get("token"):
        return tcfg["token"], "config.json 中的 yuque.token / targets.yuque.token"
    tok = read_env_token(os.path.expanduser("~/.agents/skills/yuque/.env"))
    if tok:
        return tok, "本机语雀 skill .env（兜底）"
    return None, "未找到"


class YuqueTarget(KnowledgeBaseTarget):
    key = "yuque"
    label = "语雀"
    implemented = True
    ref_label = "slug"
    supports_containers = True

    @classmethod
    def default_config(cls):
        return {
            "namespace": "",
            "repo": "",
            "node_uuid": "",
            "token": "",
            "interval": 3.0,
            "merged_dir_title": "",
            "insights_namespace": "",
            "insights_repo": "",
            "insights_dir_title": "",
            "insights_layout": "year_month",
        }

    def __init__(self, cfg, args=None, st=None, save_state_fn=None):
        super().__init__(cfg, args=args, st=st, save_state_fn=save_state_fn)
        self._token = None

    def token(self):
        if not self._token:
            self._token, _ = resolve_yuque_token(self.args, self.tcfg, self.workdir)
        return self._token

    def request(self, path, method="GET", body=None, token=None, timeout=30):
        return api_request(self.tcfg.get("namespace") or "", self.tcfg.get("repo") or "",
                           path, method=method, body=body, token=token or self.token(), timeout=timeout)

    def resolve_auth(self):
        return resolve_yuque_token(self.args, self.tcfg, self.workdir)

    def check_ready(self):
        ns, repo = self.tcfg.get("namespace"), self.tcfg.get("repo")
        if not (ns and repo):
            return False, (
                "还没有配置语雀知识库（targets.yuque.namespace / repo）。\n"
                "请在 config.json 的 targets.yuque（或 insights_namespace / insights_repo）中填入 namespace 和 repo。"
            )
        tok = self.token()
        if not tok:
            return False, (
                "没有找到语雀 token。任选一种方式提供：\n"
                "  1. 环境变量 YUQUE_TOKEN=xxx\n"
                "  2. 写入项目目录 .env（YUQUE_TOKEN=xxx）\n"
                "  3. 在项目目录 .env 或 config.json 的 targets.yuque.token 中填写"
            )
        return True, ""

    def check_connection(self):
        ok, msg = self.check_ready()
        if not ok:
            log(msg)
            return 2
        st_code, resp = self.request("/toc", method="GET")
        if st_code == 200 and isinstance(resp.get("data"), list):
            log("\n[检查] 语雀连通性正常（HTTP 200）：知识库 %s/%s 目录树共 %d 个节点。" % (
                self.tcfg["namespace"], self.tcfg["repo"], len(resp["data"])))
            return 0
        log("\n[检查] 语雀接口返回异常（HTTP %s）：%s" % (st_code, str(resp)[:200]))
        return 3

    # ---- 目录树（TOC）与容器节点 ----
    def get_toc(self):
        st, resp = self.request("/toc", method="GET")
        if st == 200 and isinstance(resp.get("data"), list):
            return resp["data"]
        return None

    def _legacy_dir_id(self, scope):
        if scope == "merged":
            return (self.st.get("platform_dirs") or {}).get("merged") or ""
        legacy = (self.st.get("platform_dirs") or {}).get(scope) or ""
        if scope == "toutiao":
            legacy = legacy or self.tcfg.get("node_uuid") or ""
        return legacy

    def _save_dir_cache(self, scope, bucket, uuid):
        bucket["dirs"][scope] = uuid
        # 同步旧字段 platform_dirs 以便老版本读取一致
        self.st.setdefault("platform_dirs", {})[scope] = uuid
        self.save_st()

    def ensure_container(self, scope, title, dry_run=False):
        """返回语雀目录树中的容器节点 uuid。"""
        bucket = self.state_bucket(scope)
        cached = (bucket.get("dirs") or {}).get(scope) or self._legacy_dir_id(scope)

        toc = self.get_toc()
        if toc is None:
            return cached or None

        # 1) 优先用已缓存/配置的 uuid 匹配
        if cached:
            for it in toc:
                if it.get("uuid") == cached:
                    return it["uuid"]
        # 2) 按顶层同名节点匹配
        for it in toc:
            if it.get("title") == title and not (it.get("parent_uuid") or ""):
                uuid = it.get("uuid")
                self._save_dir_cache(scope, bucket, uuid)
                return uuid

        # 3) 新建一级 TITLE 分组节点
        for attempt in range(1, 4):
            body = {"action": "appendNode", "action_mode": "child", "type": "TITLE", "title": title}
            st_code, resp = self.request("/toc", method="PUT", body=body)
            if st_code == 200 and isinstance(resp.get("data"), list):
                for it in resp["data"]:
                    if it.get("title") == title and not (it.get("parent_uuid") or ""):
                        uuid = it.get("uuid")
                        self._save_dir_cache(scope, bucket, uuid)
                        log("已在语雀知识库新建一级目录「%s」" % title)
                        return uuid
                return None
            if st_code == 429:
                time.sleep(20 * attempt)
                continue
            log("新建语雀目录「%s」失败（HTTP %s）：%s（文档仍会创建，稍后可在网页端移动）" % (
                title, st_code, str(resp)[:120]))
            return cached or None
        return cached or None

    @staticmethod
    def _find_title_in_toc(toc, parent_uuid, title):
        for it in toc or []:
            if (it.get("type") == "TITLE" and it.get("title") == title
                    and (it.get("parent_uuid") or "") == (parent_uuid or "")):
                return it.get("uuid")
        return None

    def _create_title_child(self, parent_uuid, title, cache):
        """在指定父节点（空字符串表示知识库根目录）下新建 TITLE 目录节点，返回其 uuid。"""
        # 注意：语雀 appendNode 尾插在根节点下必须用 action_mode="child" 且不传 target_uuid；
        # 用 sibling 且不传兄弟节点 target_uuid 会被服务端空操作并返回 {"data": []}。
        body = {
            "action": "appendNode",
            "action_mode": "child",
            "type": "TITLE",
            "title": title,
        }
        if parent_uuid:
            body["target_uuid"] = parent_uuid
        for attempt in range(1, max(1, self.retries) + 1):
            st_code, resp = self.request("/toc", method="PUT", body=body)
            if st_code == 200 and isinstance(resp.get("data"), list):
                toc = resp["data"]
                cache["toc"] = toc
                u = self._find_title_in_toc(toc, parent_uuid, title)
                if u:
                    log("已在语雀知识库新建目录「%s」（位置：%s 下）" % (title, parent_uuid or "知识库根目录"))
                    return u
                log("语雀目录接口返回成功但未找到刚建的「%s」节点" % title)
                return None
            if st_code == 429:
                wait = self.backoff * attempt
                log("… 新建目录触发限流（429），等待 %ds 后重试（%d/%d）" % (wait, attempt, self.retries))
                time.sleep(wait)
                continue
            log("新建语雀目录「%s」失败（HTTP %s）：%s" % (title, st_code, str(resp)[:120]))
            return None
        return None

    def ensure_container_path(self, path_titles, scope="merged", dry_run=False, toc_cache=None):
        """按完整层级路径确保语雀 TITLE 目录存在并返回末级目录 uuid（空路径返回 None=知识库根目录）。

        直接以知识库根目录为起点逐级按 (parent_uuid, title) 匹配已有目录，存在即复用、不存在才创建；
        目录 uuid 缓存只写入 scopes.<scope>.dirs，不修改 merged 的 platform_dirs。
        """
        titles = [str(t).strip() for t in (path_titles or []) if str(t).strip()]
        if not titles:
            return None
        cache = toc_cache if toc_cache is not None else {}
        toc = cache.get("toc")
        if toc is None and not dry_run:
            toc = self.get_toc()
            cache["toc"] = toc

        bucket = self.state_bucket(scope)
        parent_uuid = ""
        last_ok_uuid = None

        for idx, title in enumerate(titles):
            prefix_titles = titles[:idx + 1]
            ckey = "%s|%s" % (scope, "/".join(prefix_titles))
            if toc is not None:
                found = self._find_title_in_toc(toc, parent_uuid, title)
                if found:
                    parent_uuid = found
                    last_ok_uuid = found
                    if bucket["dirs"].get(ckey) != found:
                        bucket["dirs"][ckey] = found
                        self.save_st()
                    continue
            cached = (bucket.get("dirs") or {}).get(ckey)
            if toc is None and cached:
                parent_uuid = cached
                last_ok_uuid = cached
                continue
            if dry_run:
                parent_uuid = cached or "dry-run"
                continue
            new_uuid = self._create_title_child(parent_uuid, title, cache)
            if not new_uuid:
                log("  提示：目录「%s」创建未成功，后续文档将尽量挂在最近已确认的目录（%s）下。" % (
                    " / ".join(prefix_titles), parent_uuid or "知识库根目录"))
                return last_ok_uuid
            parent_uuid = new_uuid
            last_ok_uuid = new_uuid
            bucket["dirs"][ckey] = new_uuid
            self.save_st()
            toc = cache.get("toc")
            if self.interval > 0:
                time.sleep(min(self.interval, 3.0))
        return last_ok_uuid

    # ---- 文档创建、更新与目录归属核对 ----
    def create_document(self, title, body, container_id):
        status, resp = self.request("/docs", method="POST",
                                    body={"title": title, "body": body, "format": "markdown"})
        if status not in (200, 201) or "data" not in resp:
            return None, "HTTP %s %s" % (status, str(resp)[:200])
        doc = resp["data"] or {}
        slug, doc_id = doc.get("slug"), doc.get("id")
        if doc_id and container_id:
            st_code, resp2 = self.request("/toc", method="PUT", body={
                "action": "appendNode", "action_mode": "child", "type": "DOC",
                "doc_ids": [doc_id], "target_uuid": container_id,
            })
            if st_code != 200:
                log("  提示：文档已建但挂目录失败（HTTP %s %s），可在语雀网页端拖入对应目录。" % (st_code, str(resp2)[:100]))
        return slug, None

    def update_document(self, ref, title, body):
        ok = False
        last_err = ""
        for attempt in range(1, self.retries + 1):
            status, resp = self.request("/docs/" + ref, method="PUT",
                                        body={"title": title, "body": body, "format": "markdown"})
            if status in (200, 201):
                ok = True
                break
            if status == 429:
                wait = self.backoff * attempt
                log("… 触发限流（429），等待 %ds 后重试（%d/%d）" % (wait, attempt, self.retries))
                time.sleep(wait)
                continue
            last_err = "HTTP %s %s" % (status, str(resp)[:200])
            break
        return ok, (last_err or "写入失败")

    def _doc_id_of(self, ref):
        if not hasattr(self, "_docid_cache"):
            self._docid_cache = {}
        if ref in self._docid_cache:
            return self._docid_cache[ref]
        st_code, resp = self.request("/docs/" + ref, method="GET")
        doc_id = ((resp.get("data") or {}).get("id")) if st_code == 200 and isinstance(resp.get("data"), dict) else None
        self._docid_cache[ref] = doc_id
        return doc_id

    def _move_child(self, node_uuid, dir_uuid, dir_title, cache=None):
        if not node_uuid:
            return False
        body = {
            "action": "appendNode", "action_mode": "child", "type": "DOC",
            "node_uuid": node_uuid,
        }
        if dir_uuid:
            body["target_uuid"] = dir_uuid
        st_code, resp = self.request("/toc", method="PUT", body=body)
        if st_code == 200:
            if cache is not None and isinstance(resp.get("data"), list):
                cache["toc"] = resp["data"]
            log("  已把文档移动/挂到 %s 下" % dir_title)
            return True
        log("  提示：补挂目录未成功（HTTP %s %s），可在语雀网页端拖入 %s。"
            % (st_code, str(resp)[:100], dir_title))
        return False

    def post_sync_hook(self, ref, container_id, title, dir_title, toc_cache=None):
        """确认文档挂在目标目录节点下（container_id 为空表示知识库根目录）。

        不在目录树里则按已有 doc_id 补挂节点（不新建重复文档）；挂错目录则移动到目标目录。
        复用 toc_cache 减少重复拉取目录树的请求。
        """
        if not ref:
            return
        cache = toc_cache if toc_cache is not None else {}
        toc = cache.get("toc")
        if toc is None:
            toc = self.get_toc()
            cache["toc"] = toc
        if toc is None:
            return
        target_parent = container_id or ""
        for it in toc:
            if it.get("url") == ref and it.get("type") == "DOC":
                if (it.get("parent_uuid") or "") == target_parent:
                    return
                self._move_child(it.get("uuid"), container_id, dir_title, cache)
                if self.interval > 0:
                    time.sleep(min(self.interval, 3.0))
                return

        doc_id = self._doc_id_of(ref)
        if not doc_id:
            log("  提示：未查到文档「%s」的 doc_id，未能自动挂入目录。" % title)
            return
        body = {"action": "appendNode", "action_mode": "child", "type": "DOC", "doc_ids": [int(doc_id)]}
        if container_id:
            body["target_uuid"] = container_id
        st_code, resp = self.request("/toc", method="PUT", body=body)
        if st_code == 200 and isinstance(resp.get("data"), list):
            cache["toc"] = resp["data"]
            log("  已把文档「%s」挂入 %s" % (title, dir_title))
        else:
            log("  提示：文档挂入目录未成功（HTTP %s），可在语雀网页端手动拖入。" % st_code)
        if self.interval > 0:
            time.sleep(min(self.interval, 3.0))

    def document_url(self, ref):
        return "https://www.yuque.com/%s/%s/%s" % (
            self.tcfg.get("namespace"), self.tcfg.get("repo"), ref)

    def home_url(self):
        return "https://www.yuque.com/%s/%s" % (self.tcfg.get("namespace"), self.tcfg.get("repo"))

    def failure_hint(self):
        return ("提示：语雀接口限流严重时可改用网页端粘贴（知识库 %s ），"
                "已成功的月份会按哈希跳过；也可加 --open-web 自动在浏览器打开失败文档。" % self.home_url())
