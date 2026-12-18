"""Pin actions, grouped by how a signal reaches the pad."""
from collections import defaultdict
from collections.abc import Callable

from PySide6.QtWidgets import QMenu, QWidget

from esp32cubemx.core.contracts import PeripheralSignalDef, ResolvedPinView


def build_pin_context_menu(
    parent: QWidget, pin_view: ResolvedPinView,
    available_signals: dict[str, list[PeripheralSignalDef]],
    on_assign: Callable[[int, str], None], on_clear: Callable[[int], None],
    on_label: Callable[[int], None], on_toggle_lock: Callable[[int], None],
) -> QMenu:
    menu = QMenu(parent)
    gpio = pin_view.gpio
    name = f"GPIO{gpio}" if gpio is not None else pin_view.pad_name
    status = pin_view.assigned_signal or pin_view.routing.value
    menu.addAction(f"{name} (Pin {pin_view.pin_number}) · {status}").setEnabled(False)
    if gpio is None:
        return menu
    if pin_view.is_reserved:
        menu.addAction(f"已保留：{pin_view.reserved_reason or '硬件保留'}").setEnabled(False)
        return menu

    def add(parent_menu: QMenu, signal: str) -> None:
        action = parent_menu.addAction(signal)
        action.triggered.connect(lambda _checked=False: on_assign(gpio, signal))

    def submenu(parent_menu, title):
        child = QMenu(title, parent_menu)
        action = parent_menu.addMenu(child)
        action.setEnabled(not pin_view.locked)
        return child

    basic = submenu(menu, "基础 GPIO")
    for signal in ("GPIO_OUTPUT", "GPIO_INPUT", "GPIO_EXTI"):
        if not (signal == "GPIO_OUTPUT" and pin_view.capabilities and pin_view.capabilities.input_only):
            add(basic, signal)
    for key, title in (("io_mux", "IO_MUX 直连（推荐）"), ("analog", "固定模拟通道")):
        if signals := available_signals.get(key):
            group = submenu(menu, title)
            for entry in signals:
                add(group, entry.signal_id)
    if signals := available_signals.get("matrix"):
        groups = defaultdict(set)
        for entry in signals:
            groups[entry.peripheral].add(entry.signal_id)
        matrix = submenu(menu, "GPIO Matrix 矩阵路由")
        for peripheral, ids in sorted(groups.items()):
            subgroup = submenu(matrix, peripheral)
            for signal in sorted(ids):
                add(subgroup, signal)
    menu.addSeparator()
    menu.addAction("编辑用户标签…", lambda: on_label(gpio))
    menu.addAction("解锁引脚" if pin_view.locked else "锁定引脚", lambda: on_toggle_lock(gpio))
    menu.addAction("清除状态", lambda: on_clear(gpio)).setEnabled(not pin_view.locked)
    return menu
