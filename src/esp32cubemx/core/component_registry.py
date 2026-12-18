"""Read-only ESP Component Registry and a small, dependency-only manifest codec.

Catalogue snapshot: 2026-12-18, public /api/components/<namespace>/<name>.
Version strings include Registry revisions (e.g. 2.0.2~1). Targets generally
follow the release metadata; the curated Wi-Fi entries intentionally describe
the P4 coprocessor use case. Zigbee binary targets were checked against the
published release CHECKSUMS.json. The registry has no dependency installer.
"""
from __future__ import annotations

import json
import math
import re
import threading
from http.client import HTTPException
from pathlib import Path
from urllib import error, parse, request

from .contracts import (
    ChipSpec, ComponentDependency, ComponentsConfig, ProjectConfig, RegistryComponentInfo,
)

# Keep the frozen public constructor signature, but map its legacy alias to the
# published endpoint (https://components.espressif.com/apidocs/).
_DEFAULT_API = "https://api.components.espressif.com"
_OFFICIAL_API = "https://components.espressif.com/api"
_SITE = "https://components.espressif.com/components/"
_MAX_RESPONSE = 4 * 1024 * 1024
_PART = r"[A-Za-z0-9_][A-Za-z0-9_-]*"
_NAME = re.compile(rf"(?:{_PART}/)?{_PART}\Z")
_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?(?:~\d+)?\Z")


class _NoRedirect(request.HTTPRedirectHandler):
    # Search is a single anonymous GET. Don't follow an unexpected redirect
    # with the user's keywords; surface a local fallback instead.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urlopen(req: request.Request, *, timeout: float):
    """Deliberately isolated transport; no cookies, tokens or global opener changes."""
    return request.build_opener(_NoRedirect()).open(req, timeout=timeout)


def _fqname(name: str) -> str:
    return (name if "/" in name else f"espressif/{name}").casefold()


def _matches(info: RegistryComponentInfo, target: str | None, category: str | None) -> bool:
    return ((not target or not info.targets or target in info.targets)
            and (not category or info.category == category))


def _remote_info(row: object) -> RegistryComponentInfo | None:
    """Native API uses name + namespace + latest_version.{version,description,targets}."""
    if not isinstance(row, dict):
        return None
    name, namespace = row.get("name"), row.get("namespace")
    if not isinstance(name, str):
        return None
    if "/" in name:
        if namespace is not None and namespace != name.partition("/")[0]:
            return None
        namespace, _, slug = name.partition("/")
    else:
        slug = row.get("slug", name)
    if not all(isinstance(s, str) and re.fullmatch(_PART, s) for s in (namespace, slug)):
        return None
    name = f"{namespace}/{slug}"
    release = row.get("latest_version", row.get("version"))
    meta = release if isinstance(release, dict) else row
    version = meta.get("version") if isinstance(release, dict) else release
    targets = meta.get("targets", [])
    if (not isinstance(version, str) or not _VERSION.fullmatch(version) or
            not isinstance(targets, list) or any(not isinstance(t, str) or not t for t in targets)):
        return None
    description = meta.get("description") or ""
    category = row.get("category") or "通用"
    if not isinstance(description, str) or not isinstance(category, str):
        return None
    # Construct the public catalogue link, not a download URL supplied in the payload.
    return RegistryComponentInfo(
        name=name, namespace=namespace, slug=slug, latest_version=version,
        description=description, category=category, targets=targets, url=_SITE + name,
        source="online",
    )


class ComponentRegistry:
    def __init__(self, data_dir: Path | None = None, api_base: str = _DEFAULT_API,
                 timeout_sec: float = 5.0):
        root = Path(data_dir) if data_dir is not None else Path(__file__).resolve().parents[1] / "data"
        path = root / "registry" / "curated_components.json"
        # Accept either the common data root (like HardwareDB), or its registry directory.
        if data_dir is not None and not path.is_file() and (root / path.name).is_file():
            path = root / path.name
        self._by_name: dict[str, RegistryComponentInfo] = {}
        try:
            rows = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(rows, list) or not rows:
                raise ValueError("expected a non-empty list")
            for row in rows:
                info = RegistryComponentInfo.model_validate(row)
                key = info.name.casefold()
                if (info.name != f"{info.namespace}/{info.slug}" or not _NAME.fullmatch(info.name)
                        or not _VERSION.fullmatch(info.latest_version) or key in self._by_name
                        or info.source != "curated" or not info.category.strip()):
                    raise ValueError(f"invalid or duplicate component: {info.name!r}")
                self._by_name[key] = info
        except (ValueError, OSError) as exc:
            raise ValueError(f"无法读取精选组件库 {path}：{exc}") from exc
        base = api_base.rstrip("/")
        self.api_base = _OFFICIAL_API if base == _DEFAULT_API else base
        addr = parse.urlsplit(self.api_base)
        if (addr.scheme not in ("https", "http") or not addr.hostname or addr.username is not None
                or addr.password is not None or addr.query or addr.fragment):
            raise ValueError("api_base must be an HTTP(S) endpoint without credentials, query or fragment")
        if not math.isfinite(timeout_sec) or timeout_sec <= 0:
            raise ValueError("timeout_sec must be finite and positive")
        self.timeout_sec = timeout_sec
        self._state = threading.local()

    @property
    def last_online_error(self) -> str | None:
        """Failure of this thread's latest explicit nonempty online query (for UI)."""
        return getattr(self._state, "error", None)

    def list_curated(self) -> list[RegistryComponentInfo]:
        return [item.model_copy(deep=True) for item in self._by_name.values()]

    def list_categories(self) -> list[str]:
        return sorted({item.category for item in self._by_name.values()})

    def search(self, query: str = "", target: str | None = None, category: str | None = None,
               online: bool = False) -> list[RegistryComponentInfo]:
        query = query.strip()
        words = query.casefold().split()
        found = {}
        for key, item in self._by_name.items():
            text = " ".join((item.name, item.slug, item.description, item.category)).casefold()
            if _matches(item, target, category) and all(w in text for w in words):
                found[key] = item

        if online and query:
            self._state.error = None
            url = self.api_base + "/components?" + parse.urlencode({"q": query, "per_page": 20})
            try:
                with urlopen(request.Request(url, headers={"Accept": "application/json"}),
                             timeout=self.timeout_sec) as response:
                    raw = response.read(_MAX_RESPONSE + 1)
                if len(raw) > _MAX_RESPONSE:
                    raise ValueError("registry response exceeds size limit")
                rows = json.loads(raw)
                if isinstance(rows, dict):
                    rows = next((rows[k] for k in ("components", "items", "results") if k in rows), None)
                if not isinstance(rows, list):
                    raise ValueError("invalid registry response")
                parsed = [item for row in rows[:20] if (item := _remote_info(row)) is not None]
                if rows and not parsed:
                    raise ValueError("no recognizable components in registry response")
                remote_seen = set()
                for remote in parsed:
                    key = remote.name.casefold()
                    if key in remote_seen:
                        continue
                    remote_seen.add(key)
                    curated = self._by_name.get(key)
                    item = curated or remote
                    if not _matches(item, target, category):
                        continue
                    if curated and remote.latest_version != curated.latest_version:
                        # Preserve Chinese descriptions and curation limits, but show
                        # the official version if it is usable for the selected target.
                        if not remote.targets or not target or target in remote.targets:
                            targets = (remote.targets or curated.targets) if not (
                                remote.targets and curated.targets
                            ) else [t for t in curated.targets if t in remote.targets]
                            if targets or not (remote.targets and curated.targets):
                                item = curated.model_copy(update={
                                    "latest_version": remote.latest_version, "source": "online", "targets": targets,
                                })
                    found[key] = item
            except (error.URLError, OSError, HTTPException, ValueError, RecursionError) as exc:
                self._state.error = f"在线检索失败（{type(exc).__name__}），已回退至离线精选库。"
        return [item.model_copy(deep=True) for item in found.values()]

    def recommend_for_project(self, project: ProjectConfig, chip: ChipSpec) -> list[RegistryComponentInfo]:
        tags = set()
        target = chip.idf_target
        if not chip.has_wifi:
            tags.add("no_wifi")
        if chip.has_ieee802154:
            tags.add("ieee802154_s31" if target == "esp32s31" else "ieee802154")
        if project.system.wifi_enabled:
            tags.add("wifi")
        if any(p.type.lower() in ("data", "0x01", "0x1", "1")
               and p.subtype.lower() in ("littlefs", "0x83", "131") for p in project.partitions.entries):
            tags.add("littlefs")
        p = project.peripherals
        for group in ("rmt", "i2s", "pcnt"):
            if any(cfg.enabled for cfg in getattr(p, group).values()):
                tags.add(group)
        for cfg in p.usb_otg.values():
            if cfg.enabled:
                tags.add("usb_host" if cfg.role.upper() == "HOST" else "usb_otg")
        for cfg in p.display_cam.values():
            if cfg.enabled and cfg.interface.upper() in {"RGB", "I8080", "MIPI_DSI"}:
                tags.add("lcd")
                if cfg.interface.upper() == "MIPI_DSI":
                    tags.add("mipi_dsi")
        selected = {_fqname(dep.name) for dep in project.components.dependencies}
        return [item.model_copy(deep=True) for key, item in self._by_name.items()
                if key not in selected and _matches(item, target, None)
                and not tags.isdisjoint(item.recommended_for)]

    @staticmethod
    def render_manifest(config: ComponentsConfig) -> str:
        """Emit deterministic YAML. A default Git ref is omitted, never written as '*'."""
        lines = ["dependencies:", "  idf: " + _quoted(config.idf_version_constraint)]
        seen = set()
        for dep in config.dependencies:
            _check_name(dep.name, seen)
            if (not dep.git and not dep.path and not dep.rules and dep.require and not dep.pre_release):
                lines.append(f"  {_key(dep.name)}: {_quoted(dep.version)}")
                continue
            lines.append(f"  {_key(dep.name)}:")
            if not (dep.git or dep.path) or dep.version != "*":
                lines.append("    version: " + _quoted(dep.version))
            for field in ("git", "path"):
                value = getattr(dep, field)
                if value is not None:
                    lines.append(f"    {field}: {_quoted(value)}")
            if dep.rules:
                lines.append("    rules:")
                lines.extend("      - if: " + _quoted(rule) for rule in dep.rules)
            if not dep.require:
                lines.append("    require: no")
            if dep.pre_release:
                lines.append("    pre_release: true")
        return "\n".join([*lines, "", "# USER CODE BEGIN COMPONENTS", "# USER CODE END COMPONENTS", ""])

    @staticmethod
    def parse_manifest(yaml_text: str) -> ComponentsConfig:
        """Import the dependency-only subset. Refuse unrepresentable fields, don't drop them."""
        doc = _ManifestReader(yaml_text).read()
        if set(doc) != {"dependencies"} or not isinstance(doc["dependencies"], dict):
            raise ValueError("只支持包含 dependencies 映射的组件清单；不支持的顶层字段不会被静默丢弃")
        # An imported manifest without an idf key has no minimum IDF version.
        # The >=6.1.0 default still applies when creating a brand-new project.
        config = ComponentsConfig(idf_version_constraint="*")
        seen = set()
        for name, entry in doc["dependencies"].items():
            fields = entry if isinstance(entry, dict) else {"version": entry}
            if name == "idf":
                if set(fields) != {"version"}:
                    raise ValueError("idf 依赖只支持 version")
                config.idf_version_constraint = _text(fields["version"], "idf")
                continue
            _check_name(name, seen)
            if set(fields) - {"version", "git", "path", "rules", "pre_release", "require"}:
                raise ValueError(f"{name} 含有当前工程无法表示的依赖字段")
            args = {k: _text(v, k) for k, v in fields.items() if k in ("version", "git", "path")}
            rules = fields.get("rules", [])
            if not isinstance(rules, list) or any(not isinstance(r, dict) or set(r) != {"if"} for r in rules):
                raise ValueError(f"{name}: rules 必须是只含 if 的映射列表")
            config.dependencies.append(ComponentDependency(
                name=name, **args, rules=[_text(r["if"], "if") for r in rules],
                require=_boolean(fields.get("require", "private"), "require"),
                pre_release=_boolean(fields.get("pre_release", "false"), "pre_release"),
            ))
        return config


def _check_name(name: str, seen: set[str]) -> None:
    if not _NAME.fullmatch(name) or name.casefold() == "idf" or _fqname(name) in seen:
        raise ValueError(f"重复、保留或无效的组件名：{name!r}")
    seen.add(_fqname(name))


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 不能为空，且必须是字符串")
    return value


def _boolean(value: object, field: str) -> bool:
    token = _text(value, field).lower()
    if token in {"yes", "true"} or (field == "require" and token == "private"):
        return True
    if token in {"false", "no"}:
        return False
    raise ValueError(f"{field}: 不支持的布尔值或依赖可见性 {value!r}")


def _quoted(s: str) -> str:
    _text(s, "清单值")
    # Preserve real Unicode (including astral code points); never emit raw C1
    # controls or YAML line separators. Unpaired surrogates are not Unicode.
    if re.search(r"[\ud800-\udfff]", s):
        raise ValueError("清单值包含无效的 Unicode 代理码点")
    return re.sub(r"[\x7f-\x9f\u2028\u2029\ufffe\uffff]",
                  lambda m: "\\u%04x" % ord(m[0]), json.dumps(s, ensure_ascii=False))


def _key(name: str) -> str:
    # Bare local component names such as 'on', '123' must remain string keys under YAML 1.1/1.2.
    return (_quoted(name) if "/" not in name and
            (name[0].isdigit() or name.casefold() in {"yes", "no", "true", "false", "on", "off", "null"})
            else name)


# A deliberately restricted YAML reader: maps, scalar values, and lists of
# one-key rule mappings. No construction of objects, reference aliases, includes,
# environment interpolation or filesystem access. Unsupported YAML fails closed.
_KEY_TOKEN = r'''(?:"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[A-Za-z0-9_/-]+)'''
_PAIR = re.compile(rf"({_KEY_TOKEN})[ ]*:(?:[ \t]+(.*)|$)")
_SINGLE = re.compile(r"'(?:[^']|'')*'")
_COMMENT_TOKENS = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:[^']|'')*'|(?<!\S)\#.*''')
_DECODER = json.JSONDecoder()


def _strip_comment(line: str) -> str:
    # Protect quoted # characters (and URL fragments without separating whitespace).
    for token in _COMMENT_TOKENS.finditer(line):
        if token.group().startswith("#"):
            return line[:token.start()].rstrip()
    return line.rstrip()


def _scalar(token: str) -> str:
    if token.startswith('"'):
        try:
            result = json.loads(token)
        except ValueError as exc:
            raise ValueError("双引号字符串或转义无效") from exc
        return _text(result, "标量")
    if token.startswith("'"):
        if not _SINGLE.fullmatch(token):
            raise ValueError("单引号字符串无效")
        return token[1:-1].replace("''", "'")
    if (not token or token[0] in "!*&|{}[%@#\x60" or token in {"-", "?", ">", "~", "null"} or
            re.match(r"^>[+-]?[0-9]?$", token) or re.search(r":(?:\s|$)", token)):
        raise ValueError("不支持 YAML 标签、引用、空值、多行字符串或嵌套语法")
    return token


def _pair(line: str) -> tuple[str, str]:
    m = _PAIR.fullmatch(line)
    if not m:
        raise ValueError("缺少 key: value 映射或缩进有误")
    return _scalar(m[1]), (m[2] or "").strip()


class _Flow:
    """Single-line YAML flow literals (e.g. rules: [{if: 'target == esp32'}])."""
    def __init__(self, text: str):
        self.s, self.i = text, 0

    def _peek(self) -> str:
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1
        return self.s[self.i:self.i + 1]

    def _take(self, c: str) -> bool:
        if self._peek() == c:
            self.i += 1
            return True
        return False

    def _atom(self, stops: str) -> str:
        first = self._peek()
        start = self.i
        if first == '"':
            value, self.i = _DECODER.raw_decode(self.s, self.i)
            return value
        if first == "'":
            match = _SINGLE.match(self.s, self.i)
            if not match:
                raise ValueError("未闭合的单引号")
            self.i = match.end()
        else:
            while self.i < len(self.s) and self.s[self.i] not in stops:
                self.i += 1
        return _scalar(self.s[start:self.i].strip())

    def _value(self, depth: int):
        if depth > 8:
            raise ValueError("嵌套层级过深")
        if self._take("{"):
            result = {}
            while not self._take("}"):
                key = self._atom(":,{}[]")
                if key in result or not self._take(":"):
                    raise ValueError("无效或重复的映射键")
                result[key] = self._value(depth + 1)
                if not self._take(",") and self._peek() != "}":
                    raise ValueError("映射缺少逗号或右括号")
            return result
        if self._take("["):
            items = []
            while not self._take("]"):
                items.append(self._value(depth + 1))
                if not self._take(",") and self._peek() != "]":
                    raise ValueError("列表缺少逗号或右括号")
            return items
        return self._atom(",{}[]")

    def read(self):
        value = self._value(0)
        if self._peek():
            raise ValueError("行内映射或列表后有多余内容")
        return value


def _value(text: str):
    return _Flow(text).read() if text.startswith(("[", "{")) else _scalar(text)


class _ManifestReader:
    def __init__(self, text: str):
        if len(text) > 1024 * 1024:
            raise ValueError("清单超过 1 MiB")
        self.lines: list[tuple[int, int, str]] = []
        self.i = 0
        started = ended = False
        for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
            indent = len(line) - len(line.lstrip(" "))
            line = _strip_comment(line[indent:])
            if not line:
                continue
            if line.startswith("\t"):
                raise ValueError(f"第 {number} 行：缩进不能使用制表符")
            if line == "---" and not started and not ended and indent == 0:
                started = True
                continue
            if line == "..." and not ended and indent == 0:
                ended = True
                continue
            if ended or line == "---":
                raise ValueError(f"第 {number} 行：不支持多文档 YAML")
            started = True
            self.lines.append((number, indent, line))

    def _map(self, indent: int, depth: int) -> dict:
        if depth > 5:
            raise ValueError("嵌套映射超出清单结构")
        result = {}
        while self.i < len(self.lines):
            number, level, line = self.lines[self.i]
            if level < indent:
                break
            if level != indent:
                raise ValueError(f"第 {number} 行：映射缩进不一致")
            key, rhs = _pair(line)
            if key in result:
                raise ValueError(f"第 {number} 行：重复键 {key!r}")
            self.i += 1
            if rhs:
                result[key] = _value(rhs)
            elif self.i < len(self.lines):
                _, child, next_line = self.lines[self.i]
                if child >= indent and next_line.startswith("- "):
                    result[key] = self._sequence(child)
                elif child > indent:
                    result[key] = self._map(child, depth + 1)
                else:
                    raise ValueError(f"第 {number} 行：{key} 缺少值")
            else:
                raise ValueError(f"第 {number} 行：{key} 缺少值")
        return result

    def _sequence(self, indent: int) -> list:
        result = []
        while self.i < len(self.lines):
            number, level, line = self.lines[self.i]
            if level != indent or not line.startswith("- "):
                break
            item = line[2:].strip()
            self.i += 1
            if item.startswith("{"):
                result.append(_Flow(item).read())
            else:
                key, rhs = _pair(item)
                if not rhs:
                    raise ValueError(f"第 {number} 行：规则缺少值")
                result.append({key: _value(rhs)})
        return result

    def read(self) -> dict:
        if not self.lines:
            raise ValueError("空清单")
        number, indent, text = self.lines[0]
        try:
            if text.startswith("{") and len(self.lines) == 1:
                return _Flow(text).read()
            result = self._map(indent, 0)
            if self.i < len(self.lines):
                raise ValueError("根映射缩进不一致")
            return result
        except ValueError as exc:
            line = self.lines[min(self.i, len(self.lines) - 1)][0]
            raise ValueError(f"组件清单格式错误（第 {line} 行附近）：{exc}") from exc
