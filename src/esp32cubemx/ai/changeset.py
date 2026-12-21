"""An auditable, JSON-serializable diff of the fields editable by AI tools.

The original and draft are never mutated. Diagnostics are compared as a multiset:
fixing one problem cannot hide a different problem just because the totals match.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..core.contracts import (
    Diagnostic, DiagnosticSeverity, HardwareDBProtocol, PinAssignment, ProjectConfig, RoutingType,
)
from ..core.drc import DRCEngine
from ..core.hardware_db import HardwareDB
from ..core.router import SignalRouter


class PinState(PinAssignment):
    routing: RoutingType


class PinChange(BaseModel):
    gpio: int
    kind: Literal["added", "removed", "changed"]
    before: PinState | None
    after: PinState | None


class FieldChange(BaseModel):
    # e.g. ["peripherals", "uart", "UART2", "baud_rate"] or ["system", "cpu_freq_mhz"]
    path: tuple[str, ...]
    before: Any
    after: Any


class DRCDiff(BaseModel):
    before: dict[str, int]
    after: dict[str, int]
    added: list[Diagnostic] = Field(default_factory=list)
    resolved: list[Diagnostic] = Field(default_factory=list)


class ChangeSet(BaseModel):
    pins: list[PinChange] = Field(default_factory=list)
    peripherals: list[FieldChange] = Field(default_factory=list)
    system: list[FieldChange] = Field(default_factory=list)
    drc: DRCDiff

    @property
    def has_changes(self) -> bool:
        return bool(self.pins or self.peripherals or self.system)

    @property
    def new_errors(self) -> list[Diagnostic]:
        return [d for d in self.drc.added if d.severity == DiagnosticSeverity.ERROR]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def render_text(self) -> str:
        lines = []
        for change in self.pins:
            before, after = change.before, change.after
            if change.kind == "added":
                lines.append(f"+ GPIO{change.gpio} → {_pin_text(after)}")
            elif change.kind == "removed":
                lines.append(f"− GPIO{change.gpio}: {_pin_text(before)}")
            elif before and after:
                if (before.signal_id, before.user_label, before.routing) != (
                    after.signal_id, after.user_label, after.routing
                ):
                    lines.append(f"~ GPIO{change.gpio}: {_pin_text(before)} → {_pin_text(after)}")
                # The signal might stay the same while mode, pull, lock, etc. change.
                lines.extend(
                    f"~ GPIO{change.gpio}.{key} {_value(getattr(before, key))} → {_value(getattr(after, key))}"
                    for key in sorted(PinAssignment.model_fields.keys() - {"gpio", "signal_id", "user_label"})
                    if getattr(before, key) != getattr(after, key)
                )
        for field in [*self.peripherals, *self.system]:
            path = ".".join(field.path[-2:])
            lines.append(f"~ {path} {_value(field.before)} → {_value(field.after)}")
        if not self.has_changes:
            lines.append("工程配置无改动。")
        before, after = self.drc.before, self.drc.after
        lines.append("DRC: " + "，".join(
            f"{label} {after[key]} ({_delta(after[key] - before[key])})"
            for key, label in (("error", "错误"), ("warning", "警告"))
        ))
        for sign, entries in (("+", self.drc.added), ("−", self.drc.resolved)):
            for diag in entries:
                lines.append(f"  {sign} {diag.severity.value.upper()} {diag.code}: {diag.message}")
        return "\n".join(lines)


def _delta(n: int) -> str:
    return f"+{n}" if n > 0 else (f"−{-n}" if n < 0 else "0")


def _value(value: Any) -> str:
    if value is None:
        return "∅"
    if isinstance(value, bool):
        return str(value).lower()
    return str(getattr(value, "value", value))


def _pin_text(pin: PinState | None) -> str:
    assert pin is not None
    label = f" ({pin.user_label})" if pin.user_label else ""
    return f"{pin.signal_id}{label} [{pin.routing.name}]"


def _field_changes(path: tuple[str, ...], before: dict, after: dict) -> Iterable[FieldChange]:
    for key in sorted(before.keys() | after.keys()):
        if key not in before or key not in after or before[key] != after[key]:
            yield FieldChange(path=(*path, key), before=before.get(key), after=after.get(key))


def _diagnostic_diff(old: Iterable[Diagnostic], new: Iterable[Diagnostic]) -> DRCDiff:
    severities = (DiagnosticSeverity.ERROR, DiagnosticSeverity.WARNING)
    before = [d for d in old if d.severity in severities]
    after = [d for d in new if d.severity in severities]

    def counts(items: list[Diagnostic]) -> dict[str, int]:
        totals = Counter(d.severity.value for d in items)
        return {s.value: totals[s.value] for s in severities}

    def identity(d: Diagnostic) -> tuple:
        # Message distinguishes two different broken roles or values on a single
        # instance that share a rule code. Wording of the suggested fix is not an error.
        return (d.severity, d.code, d.gpio, d.peripheral, d.message)

    def minus(left: list[Diagnostic], right: list[Diagnostic]) -> list[Diagnostic]:
        remaining = Counter(map(identity, right))
        result = []
        for d in left:
            key = identity(d)
            if remaining[key]:
                remaining[key] -= 1
            else:
                result.append(d.model_copy(deep=True))
        return result

    return DRCDiff(before=counts(before), after=counts(after),
                   added=minus(after, before), resolved=minus(before, after))


def build_changeset(
    original: ProjectConfig,
    draft: ProjectConfig,
    hw_db: HardwareDBProtocol | None = None,
    *,
    before_drc: Iterable[Diagnostic] | None = None,
    after_drc: Iterable[Diagnostic] | None = None,
) -> ChangeSet:
    """Compare actual routed pins, peripheral/system fields and deterministic DRC.

    The optional diagnostics cache is useful for multi-turn agents. Passing an
    empty list means "checked, no diagnostics", not "run again". Wi-Fi credentials
    and other fields outside the editing tools' scope are never serialized here.
    """
    db = hw_db if hw_db is not None else HardwareDB()
    router = SignalRouter(db)
    checker = DRCEngine(db, router)
    if before_drc is None:
        before_drc = checker.run_checks(original)
    if after_drc is None:
        after_drc = checker.run_checks(draft)
    changes = ChangeSet(drc=_diagnostic_diff(before_drc, after_drc))
    old_chip = db.get_chip(original.hardware.chip_id)
    new_chip = old_chip if draft.hardware.chip_id == original.hardware.chip_id else db.get_chip(draft.hardware.chip_id)

    def state(pin: PinAssignment | None, chip) -> PinState | None:
        if pin is None:
            return None
        return PinState(**pin.model_dump(), routing=router.classify_routing(chip, pin.gpio, pin.signal_id))

    for gpio in sorted(original.pins.keys() | draft.pins.keys()):
        old = state(original.pins.get(gpio), old_chip)
        new = state(draft.pins.get(gpio), new_chip)
        if old != new:
            kind = "added" if old is None else "removed" if new is None else "changed"
            changes.pins.append(PinChange(gpio=gpio, kind=kind, before=old, after=new))

    old_periph = original.peripherals.model_dump(mode="json")
    new_periph = draft.peripherals.model_dump(mode="json")
    for group in sorted(old_periph.keys() | new_periph.keys()):
        old_group, new_group = old_periph.get(group, {}), new_periph.get(group, {})
        for name in sorted(old_group.keys() | new_group.keys()):
            changes.peripherals.extend(_field_changes(("peripherals", group, name),
                                                       old_group.get(name, {}), new_group.get(name, {})))
    changes.system.extend(_field_changes(("system",), original.system.model_dump(mode="json"),
                                         draft.system.model_dump(mode="json")))
    return changes
