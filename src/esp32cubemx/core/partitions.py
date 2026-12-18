"""Editable ESP-IDF application/data partition tables; all addresses are bytes."""
from __future__ import annotations

import re

from .contracts import (
    Diagnostic, DiagnosticSeverity, PartitionEntry, PartitionLayoutItem, PartitionTableConfig,
)

_SECTOR = 0x1000
_APP_ALIGN = 0x10000
_MIB = 1024 * 1024
_PRESETS = ("default_single_app", "dual_ota", "dual_ota_littlefs", "factory_spiffs")
_CSV_HEADER = "# Name,   Type, SubType, Offset,  Size, Flags"


def _align_up(value: int, alignment: int) -> int:
    return ((value + alignment - 1) // alignment) * alignment


def _type(value: str) -> str:
    """IDF accepts either the symbolic type or its numeric ID in a CSV."""
    token = value.strip().lower()
    try:
        return {0: "app", 1: "data"}.get(int(token, 0), token)
    except ValueError:
        return token


def _is_otadata(entry: PartitionEntry) -> bool:
    if _type(entry.type) != "data":
        return False
    token = entry.subtype.strip().lower()
    if token in {"ota", "otadata"}:
        return True
    try:
        return int(token, 0) == 0
    except ValueError:
        return False


def _is_ota_app(entry: PartitionEntry) -> bool:
    if _type(entry.type) != "app":
        return False
    token = entry.subtype.strip().lower()
    if re.fullmatch(r"ota_(?:[0-9]|1[0-5])", token):
        return True
    try:
        return 0x10 <= int(token, 0) <= 0x1F
    except ValueError:
        return False


def _number(text: str) -> int:
    match = re.fullmatch(r"([+-]?(?:0x[0-9a-f]+|\d+))([km]?)", text.strip(), re.IGNORECASE)
    if not match:
        raise ValueError(f"无效的字节数「{text}」，请使用十进制、0x 十六进制或 K/M 单位。")
    value, unit = match.groups()
    base = 16 if value.lstrip("+-").lower().startswith("0x") else 10
    return int(value, base) * {"": 1, "k": 1024, "m": _MIB}[unit.lower()]


class PartitionManager:
    def list_presets(self) -> list[str]:
        return list(_PRESETS)

    def build_preset(self, preset_id: str, flash_size_mb: int) -> PartitionTableConfig:
        if preset_id not in _PRESETS:
            raise ValueError(f"未知的分区预设：{preset_id}")
        if flash_size_mb <= 0:
            raise ValueError("Flash 容量必须大于 0 MiB。")
        if preset_id == "default_single_app":
            return PartitionTableConfig()

        capacity = flash_size_mb * _MIB
        entries = [PartitionEntry(name="nvs", subtype="nvs", size=0x6000)]
        if preset_id.startswith("dual_ota"):
            # IDF's data subtype is 'ota' (0x00); 'otadata' is the conventional label.
            entries.append(PartitionEntry(name="otadata", subtype="ota", size=0x2000))
        entries.append(PartitionEntry(name="phy_init", subtype="phy", size=_SECTOR))
        if preset_id.startswith("dual_ota"):
            slot_size = min(3 * _MIB, 3 * capacity // 8) // _APP_ALIGN * _APP_ALIGN
            entries.extend(PartitionEntry(name=slot, type="app", subtype=slot, size=slot_size)
                           for slot in ("ota_0", "ota_1"))
        else:
            app_size = min(_MIB, 3 * capacity // 4) // _APP_ALIGN * _APP_ALIGN
            entries.append(PartitionEntry(name="factory", type="app", subtype="factory", size=app_size))

        config = PartitionTableConfig(use_custom_table=True, preset=preset_id, entries=entries)
        if preset_id in ("dual_ota_littlefs", "factory_spiffs"):
            layout, _ = self.resolve_layout(config, flash_size_mb)
            fs = "littlefs" if preset_id == "dual_ota_littlefs" else "spiffs"
            config.entries.append(PartitionEntry(name="storage", subtype=fs, size=capacity - layout[-1].end))
        return config

    def resolve_layout(
        self, config: PartitionTableConfig, flash_size_mb: int
    ) -> tuple[list[PartitionLayoutItem], list[Diagnostic]]:
        """Keep rows (even invalid ones) in editor order and never modify auto offsets."""
        layout: list[PartitionLayoutItem] = []
        diagnostics: list[Diagnostic] = []
        first_by_name: dict[str, int] = {}
        otadata_rows: list[int] = []
        out_of_order: list[int] = []
        minimum = max(config.offset_base + _SECTOR, 0x9000)
        cursor = minimum
        capacity = flash_size_mb * _MIB

        def error(code: str, msg: str, suggestion: str, *indices: int) -> None:
            diagnostics.append(Diagnostic(code=code, severity=DiagnosticSeverity.ERROR,
                                          message=msg, suggestion=suggestion, peripheral="分区表"))
            for index in indices:
                layout[index].has_error = True

        for i, entry in enumerate(config.entries):
            alignment = _APP_ALIGN if _type(entry.type) == "app" else _SECTOR
            start = entry.offset if entry.offset is not None else _align_up(cursor, alignment)
            end = start + entry.size
            layout.append(PartitionLayoutItem(name=entry.name, type=entry.type, subtype=entry.subtype,
                          offset=start, size=entry.size, end=end, encrypted=entry.encrypted))
            name = entry.name.strip()
            row = f"第 {i + 1} 行「{name}」"
            if not name or len(entry.name.encode("utf-8")) > 16:
                error("PART_DUPLICATE_NAME", f"{row}的分区名为空或超过 16 个 UTF-8 字节。",
                      "请填写不超过 16 字节的唯一分区名；一个汉字通常占 3 字节。", i)
            elif (name.startswith("#") or name != entry.name or
                  any(ch in entry.name for ch in ",\r\n\0")):
                error("PART_DUPLICATE_NAME", f"{row}的名称无法原样写入 ESP-IDF 分区表。",
                      "请移除首尾空白、逗号、换行和空字符，名称也不能以 # 开头。", i)
            if name in first_by_name:
                first = first_by_name[name]
                error("PART_DUPLICATE_NAME", f"{row}与第 {first + 1} 行使用了相同的分区名。",
                      "请改用不同的分区名。", first, i)
            else:
                first_by_name[name] = i
            if entry.size <= 0 or entry.size % _SECTOR:
                error("PART_INVALID_SIZE", f"{row}的大小为 {entry.size} 字节，不是正的 4 KiB 整数倍。",
                      "请按 0x1000 字节分配整扇区，例如 4K、24K 或 1M。", i)
            if _is_otadata(entry):
                otadata_rows.append(i)
                if entry.size != 2 * _SECTOR:
                    error("PART_INVALID_SIZE", f"{row}是 OTA 数据分区，其大小必须恰好为 8 KiB。",
                          "请将 OTA 数据分区大小设置为 0x2000。", i)
            if start % alignment:
                error("PART_BAD_ALIGNMENT", f"{row}的起点 {start:#x} 未按 {alignment // 1024} KiB 对齐。",
                      "请留空偏移以自动对齐，或填写符合对齐要求的地址。", i)
            if start < minimum:
                error("PART_OFFSET_OVERLAP", f"{row}的起点 {start:#x} 进入保留区域（首个可用地址 {minimum:#x}）。",
                      "请将偏移移到分区表保留扇区之后，或留空以自动分配。", i)
            elif entry.offset is not None and start < cursor:
                out_of_order.append(i)
            if end > capacity:
                error("PART_FLASH_OVERFLOW", f"{row}的结束地址 {end:#x} 超出 {flash_size_mb} MiB Flash 的边界 {capacity:#x}。",
                      "请缩小分区，或核对所选芯片、模组及其实际 Flash 容量。", i)
            cursor = max(cursor, end)

        # Track the furthest-reaching earlier interval (not merely the previous
        # row); this also catches intervals nested inside a much larger one.
        furthest: int | None = None
        overlaps: set[int] = set()
        for i in sorted(range(len(layout)), key=lambda index: layout[index].offset):
            item = layout[i]
            if item.size <= 0:
                continue
            if furthest is not None and item.offset < layout[furthest].end:
                other = layout[furthest]
                overlaps.update((furthest, i))
                error("PART_OFFSET_OVERLAP", f"第 {furthest + 1} 行「{other.name}」与第 {i + 1} 行「{item.name}」"
                      f"的地址范围重叠，交集为 [{item.offset:#x}, {min(item.end, other.end):#x})。",
                      "请移动或缩小其中一个分区，或按地址顺序排列并留空偏移。", furthest, i)
            if furthest is None or item.end > layout[furthest].end:
                furthest = i
        for i in out_of_order:
            if i not in overlaps:
                # IDF also rejects backwards rows even when address ranges are disjoint.
                error("PART_OFFSET_ORDER", f"第 {i + 1} 行「{layout[i].name}」的偏移早于前面分区的结束地址。",
                      "ESP-IDF 按表格顺序分配地址；请按地址升序排列或留空偏移。", i)

        if len(otadata_rows) > 1:
            error("PART_DUPLICATE_OTADATA", "分区表中有多个 OTA 数据分区，无法唯一确定启动槽位记录。",
                  "请只保留一个类型为 data、子类型为 ota 的 8 KiB 分区。", *otadata_rows)
        if not otadata_rows and any(_is_ota_app(e) for e in config.entries):
            diagnostics.append(Diagnostic(code="PART_MISSING_OTADATA", severity=DiagnosticSeverity.WARNING,
                message="已有 OTA 应用槽，但缺少用于记录启动槽位的 OTA 数据分区。",
                suggestion="请添加一个 8 KiB 的数据分区：名称 otadata，类型 data，子类型 ota。",
                peripheral="分区表"))
        return layout, diagnostics

    def render_csv(self, config: PartitionTableConfig) -> str:
        """Preserve blank offsets; IDF resolves them relative to its configured table offset."""
        lines = [_CSV_HEADER]
        for i, entry in enumerate(config.entries, 1):
            if (entry.name.startswith("#") or any(value != value.strip() or
                    any(c in value for c in ",\r\n\0") for value in (entry.name, entry.type, entry.subtype))):
                # ESP-IDF splits fields literally on commas (no CSV quoting).
                raise ValueError(f"第 {i} 行含有不能原样写入 ESP-IDF 分区表的名称、类型或子类型。")
            subtype = entry.subtype
            if _type(entry.type) == "data" and subtype.lower() == "otadata":
                subtype = "ota"
            lines.append(",".join((entry.name, entry.type, subtype,
                         "" if entry.offset is None else hex(entry.offset), hex(entry.size),
                         "encrypted" if entry.encrypted else "")))
        return "\n".join(lines) + "\n"

    def parse_csv(self, csv_text: str) -> list[PartitionEntry]:
        entries: list[PartitionEntry] = []
        for number, line in enumerate(csv_text.removeprefix("\ufeff").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = [field.strip() for field in line.split(",")]
            if len(fields) not in (5, 6):
                raise ValueError(f"CSV 第 {number} 行需要 5 列或 6 列（最后的标志列可省略）。")
            name, kind, subtype, offset, size = fields[:5]
            flags = fields[5] if len(fields) == 6 else ""
            if flags not in ("", "encrypted"):
                # PartitionEntry has a single encryption flag. Never silently
                # discard a readonly flag or misinterpret it as encryption.
                raise ValueError(f"CSV 第 {number} 行的标志「{flags}」无法保存；当前只支持 encrypted。")
            try:
                entries.append(PartitionEntry(name=name, type=kind, subtype=subtype, size=_number(size),
                                      offset=_number(offset) if offset else None, encrypted=bool(flags)))
            except ValueError as exc:
                raise ValueError(f"CSV 第 {number} 行：{exc}") from exc
        return entries
