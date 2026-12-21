"""The common tool registry for the assistant, local CLI and stdio MCP server."""
from __future__ import annotations

from copy import deepcopy

from esp32cubemx.core.contracts import HardwareDBProtocol, PeripheralsConfig, ProjectConfig
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import peripheral_inventory, sync_peripherals_for_chip
from esp32cubemx.core.router import SignalRouter
from ._field_rules import ToolError, field_schema, validate_fields
from .context import SYSTEM_FIELDS, project_summary, redact_data, reserved_pins


_GPIO = {"type": "integer", "minimum": 0, "description": "GPIO 编号，不是物理焊盘序号。"}
_ID = {"type": "string", "minLength": 1, "maxLength": 128}
_GROUP = {**_ID, "enum": sorted(PeripheralsConfig.model_fields)}
_FIELDS = {"type": "object", "minProperties": 1,
           "additionalProperties": {"type": ["boolean", "integer", "number", "string"]}}
_LABEL = {"type": "string", "maxLength": 96, "description": "可选、可见的单行标签。"}
_DEFS = {
    "get_project_summary": ("当前芯片、模组、变体、已启用的外设、保留脚及引脚分配，无凭据。", {}, ()),
    "list_peripheral_instances": ("按当前目标列出可用的外设实例。给出 group 和 instance 可读取该实例的配置字段。",
                                 {"group": _GROUP, "instance": _ID}, ()),
    "find_pins_for_signal": ("按路由方式查找当前芯片的候选 GPIO；区分保留、未引出、绑带、已占用及锁定。",
                             {"signal_id": _ID}, ("signal_id",)),
    "get_gpio_info": ("查看 GPIO 状态、能力以及此引脚的所有合法信号（按路由方式）。", {"gpio": _GPIO}, ("gpio",)),
    "run_drc": ("对当前草稿运行现有 DRC，返回所有诊断和计数，不修改工程。", {}, ()),
    "assign_signal": ("在草稿中为 GPIO 分配真实信号；允许替换未锁定分配。"
                      "独占信号会从其原未锁定引脚迁移。先查询候选。",
                      {"gpio": _GPIO, "signal_id": _ID, "label": _LABEL}, ("gpio", "signal_id")),
    "clear_pin": ("清除草稿中该 GPIO 的未锁定分配；不会自动关闭外设。", {"gpio": _GPIO}, ("gpio",)),
    "configure_peripheral": ("修改一个受支持实例的字段；通过 list_peripheral_instances 查询字段。"
                             "例如 group=uart, instance=UART1, fields={baud_rate:9600}。",
                             {"group": _GROUP, "instance": _ID, "fields": _FIELDS}, ("group", "instance", "fields")),
    "set_system": ("仅修改允许的系统参数：" + ", ".join(SYSTEM_FIELDS) + "。不支持凭据。",
                   {"fields": _FIELDS}, ("fields",)),
}
_CATEGORIES = {"io_mux": "io_mux", "matrix": "gpio_matrix", "analog": "analog_fixed", "gpio": "gpio_direct"}


def tool_schemas() -> list[dict]:
    """Fresh OpenAI-style function definitions, also convertible to MCP inputSchema."""
    return [{"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": deepcopy(props), "required": list(required),
        "additionalProperties": False}}} for name, (desc, props, required) in _DEFS.items()]


def _check_args(name: str, args: dict):
    _, props, required = _DEFS[name]
    if not isinstance(args, dict) or set(required) - args.keys() or args.keys() - props.keys():
        raise ToolError("invalid_arguments", "参数缺失或含未知字段；请检查该工具的参数定义。")
    for key, val in args.items():
        spec = props[key]
        typ = {"integer": int, "string": str, "object": dict}[spec["type"]]
        if type(val) is not typ:
            raise ToolError("invalid_type", f"{key} 的 JSON 类型不正确。")
        if typ is str and (len(val) < spec.get("minLength", 0) or len(val) > spec["maxLength"] or
                           (val and not val.isprintable())):
            raise ToolError("invalid_arguments", f"{key} 长度错误或含控制字符。")
        if key == "gpio" and val < 0:
            raise ToolError("invalid_gpio", "GPIO 必须是非负整数。")


class ToolSession:
    """Each session owns an independent draft. Only these nine named commands are callable."""

    def __init__(self, project: ProjectConfig, hw_db: HardwareDBProtocol | None = None):
        self.hw_db = hw_db if hw_db is not None else HardwareDB()
        self.draft = project.model_copy(deep=True)
        self.router = SignalRouter(self.hw_db)
        self.drc = DRCEngine(self.hw_db, self.router)

    @property
    def _chip(self):
        return self.hw_db.get_chip(self.draft.hardware.chip_id)

    def call(self, name: str, arguments: dict) -> dict:
        try:
            if not isinstance(name, str) or name not in _DEFS:
                raise ToolError("unknown_tool", "未知工具。")
            _check_args(name, arguments)
            # Only names in the static registry above reach dispatch.
            body = getattr(self, "_" + name)(**arguments)
            # IDs, DRC messages or pin labels from imported projects may contain sensitive text.
            return {"ok": True, **redact_data(self.draft, body)}
        except ToolError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
        except (KeyError, ValueError):
            # Never let errors from a catalogue/model include rejected inputs in a prompt.
            return {"ok": False, "error": {"code": "invalid_project", "message": "工程或硬件定义无效。"}}

    def _get_project_summary(self):
        return {"summary": project_summary(self.draft, self.hw_db)}

    def _inventory(self):
        return peripheral_inventory(self._chip.periph_caps)

    def _require_instance(self, group: str, instance: str):
        if group not in PeripheralsConfig.model_fields:
            raise ToolError("unknown_group", "外设类别无效；请调用 list_peripheral_instances。")
        if instance not in self._inventory().get(group, ()):
            raise ToolError("unknown_instance", "当前芯片没有该实例；请调用 list_peripheral_instances。")

    def _config(self, group, instance):
        config = getattr(self.draft.peripherals, group).get(instance)
        if config is not None:
            return config
        # Partial/legacy project: obtain the *target's* default (e.g. HS USB).
        # Don't normalise the rest of a user's project as a side effect of a read.
        defaults = ProjectConfig()
        sync_peripherals_for_chip(defaults, self._chip)
        return getattr(defaults.peripherals, group)[instance]

    def _list_peripheral_instances(self, group=None, instance=None):
        groups = self._inventory()
        if group is not None:
            if group not in groups:
                raise ToolError("unknown_group", "当前没有该外设类别；不指定 group 可列出所有类别。")
            groups = {group: groups[group]}
        if instance is not None:
            if group is None:
                raise ToolError("invalid_arguments", "查询具体实例须同时传入 group 和 instance。")
            self._require_instance(group, instance)
            current = self._config(group, instance)
            return {"group": group, "instance": instance, "settings": current.model_dump(mode="json"),
                    "field_schema": field_schema(self._chip, group, instance, current)}
        return {"instances": {g: list(names) for g, names in groups.items()}}

    def _require_gpio(self, gpio):
        if gpio not in self._chip.gpios:
            raise ToolError("invalid_gpio", "所选芯片没有这个 GPIO。")

    def _require_signal(self, signal_id):
        if signal_id not in self._chip.signals:
            raise ToolError("invalid_signal", "当前芯片没有该信号；请通过 get_gpio_info 查看实际信号 ID。")

    def _pin(self, gpio, reserved, exposed):
        cfg = self.draft.pins.get(gpio)
        return {"gpio": gpio, "strapping": self._chip.gpios[gpio].strapping is not None,
                "exposed": gpio in exposed, "reserved": gpio in reserved, "reserved_reason": reserved.get(gpio),
                "occupied": cfg is not None, "locked": bool(cfg and cfg.locked),
                "signal_id": cfg.signal_id if cfg else None, "label": cfg.user_label if cfg else ""}

    def _exposed(self):
        return {p.gpio for p in self.hw_db.get_physical_pins(self.draft.hardware) if p.gpio is not None}

    def _signals(self, gpio):
        available = self.router.get_available_signals_for_gpio(self.draft, gpio)
        return {_CATEGORIES[k]: [s.signal_id for s in signals] for k, signals in available.items()}

    def _find_pins_for_signal(self, signal_id):
        self._require_signal(signal_id)
        reserved, exposed = reserved_pins(self.draft, self.hw_db), self._exposed()
        candidates = {key: [] for key in _CATEGORIES.values()}
        for gpio in sorted(self._chip.gpios):
            for route, signals in self._signals(gpio).items():
                if signal_id in signals:
                    candidates[route].append(self._pin(gpio, reserved, exposed))
                    break
        return {"signal_id": signal_id, "candidates": candidates}

    def _get_gpio_info(self, gpio):
        self._require_gpio(gpio)
        cap = self._chip.gpios[gpio]
        return {"pin": self._pin(gpio, reserved_pins(self.draft, self.hw_db), self._exposed()),
                "input_only": cap.input_only, "strapping_info": cap.strapping.model_dump(mode="json") if cap.strapping else None,
                "signals": self._signals(gpio)}

    def _run_drc(self):
        diagnostics = [d.model_dump(mode="json") for d in self.drc.run_checks(self.draft)]
        counts = {level: sum(d["severity"] == level for d in diagnostics) for level in ("error", "warning", "info")}
        return {"counts": counts, "diagnostics": diagnostics}

    def _assign_signal(self, gpio, signal_id, label=None):
        self._require_gpio(gpio)
        self._require_signal(signal_id)
        if gpio not in self._exposed():
            raise ToolError("pin_not_exposed", "当前封装或模组未引出该引脚。")
        if gpio in reserved_pins(self.draft, self.hw_db):
            raise ToolError("pin_reserved", "当前模组或存储配置已保留该引脚。")
        if not any(signal_id in names for names in self._signals(gpio).values()):
            raise ToolError("invalid_route", "此信号不能路由到该引脚；请用 find_pins_for_signal 查询。")
        if any(a.locked and (n == gpio or (not signal_id.startswith("GPIO_") and a.signal_id == signal_id))
               for n, a in self.draft.pins.items()):
            raise ToolError("pin_locked", "目标引脚或该信号原有的引脚已锁定。")
        # A failed route, including downstream peripheral enablement, cannot mutate the draft.
        candidate = self.draft.model_copy(deep=True)
        route = self.router.assign_signal(candidate, gpio, signal_id, label)
        self.draft = candidate
        return {"gpio": gpio, "signal_id": signal_id, "routing": route.value}

    def _clear_pin(self, gpio):
        self._require_gpio(gpio)
        old = self.draft.pins.get(gpio)
        if old and old.locked:
            raise ToolError("pin_locked", "该引脚已锁定，不能清除。")
        self.router.clear_pin(self.draft, gpio)
        return {"gpio": gpio, "cleared": old is not None}

    def _configure_peripheral(self, group, instance, fields):
        self._require_instance(group, instance)
        result = validate_fields(self._chip, group, instance, self._config(group, instance), fields)
        getattr(self.draft.peripherals, group)[instance] = result
        return {"group": group, "instance": instance, "settings": result.model_dump(mode="json")}

    def _set_system(self, fields):
        result = validate_fields(self._chip, "system", "", self.draft.system, fields)
        self.draft.system = result
        return {"system": result.model_dump(mode="json", include=set(SYSTEM_FIELDS))}
