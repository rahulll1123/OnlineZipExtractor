"""Preset dropdown input supporting Ctrl+Click custom value entry and multi-unit conversion."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QPushButton, QSpinBox, QWidget,
)

from models.settings import SettingSpec


class PresetValueInput(QWidget):
    """Dropdown of popular/recommended values; Ctrl+Click (or 'Custom…') enters custom numeric + unit mode."""

    value_changed = Signal(int)

    def __init__(self, spec: SettingSpec, parent=None) -> None:
        super().__init__(parent)
        self.spec = spec
        self._value = int(spec.default)
        self._multipliers = list(spec.unit_multipliers) if spec.unit_multipliers else [(spec.unit or "", 1)]
        self._custom_mode = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.combo = QComboBox()
        self.combo.setMaxVisibleItems(10)
        self.combo.setToolTip("Select a preset, or Ctrl+Click to enter an exact custom value.")
        for label, val in spec.presets:
            self.combo.addItem(label, val)
        self.combo.addItem("Custom… (Ctrl+Click)", "__CUSTOM__")
        self.combo.installEventFilter(self)
        layout.addWidget(self.combo, 1)

        # Custom editor widgets (hidden unless Ctrl+Click or Custom selected)
        self.custom_wrap = QWidget()
        cw_layout = QHBoxLayout(self.custom_wrap)
        cw_layout.setContentsMargins(0, 0, 0, 0)
        cw_layout.setSpacing(4)

        self.spin = QSpinBox()
        self.spin.setButtonSymbols(QSpinBox.ButtonSymbols.PlusMinus)
        self.spin.setMinimumWidth(90)

        self.unit_combo = QComboBox()
        self.unit_combo.setMaxVisibleItems(6)
        for unit_label, mult in self._multipliers:
            self.unit_combo.addItem(unit_label or "value", mult)
        self.unit_label = QLabel(self._multipliers[0][0])

        self.done_btn = QPushButton("Presets")
        self.done_btn.setToolTip("Return to preset dropdown")
        self.done_btn.setMaximumWidth(75)

        cw_layout.addWidget(self.spin, 1)
        if len(self._multipliers) > 1:
            cw_layout.addWidget(self.unit_combo)
        elif self._multipliers[0][0]:
            cw_layout.addWidget(self.unit_label)
        cw_layout.addWidget(self.done_btn)

        self.custom_wrap.setVisible(False)
        layout.addWidget(self.custom_wrap, 1)

        self.combo.activated.connect(self._on_combo_activated)
        self.spin.valueChanged.connect(self._on_custom_changed)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.done_btn.clicked.connect(lambda: self._set_custom_mode(False))

        self.set_value(self._value)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.combo and event.type() == QEvent.Type.MouseButtonPress:
            mods = QApplication.keyboardModifiers()
            if mods & Qt.KeyboardModifier.ControlModifier:
                self._set_custom_mode(True)
                self.spin.setFocus()
                self.spin.selectAll()
                return True
        return super().eventFilter(obj, event)

    def _update_spin_bounds(self, mult: int) -> None:
        min_base = int(self.spec.min_val if self.spec.min_val is not None else 0)
        max_base = int(self.spec.max_val if self.spec.max_val is not None else 1_000_000)
        lo = (min_base + mult - 1) // mult if min_base > 0 else 0
        hi = max(lo, max_base // mult)
        self.spin.blockSignals(True)
        self.spin.setRange(lo, hi)
        self.spin.blockSignals(False)

    def _set_custom_mode(self, enabled: bool) -> None:
        self._custom_mode = enabled
        self.combo.setVisible(not enabled)
        self.custom_wrap.setVisible(enabled)
        if enabled:
            self._sync_custom_widgets_from_value()
        else:
            self._sync_combo_from_value()

    def _sync_custom_widgets_from_value(self) -> None:
        # Pick largest clean unit divider if multiple units exist
        chosen_idx = 0
        for idx, (_u, mult) in enumerate(self._multipliers):
            if mult > 1 and self._value >= mult and self._value % mult == 0:
                chosen_idx = idx
        mult = self._multipliers[chosen_idx][1]
        self.unit_combo.blockSignals(True)
        self.unit_combo.setCurrentIndex(chosen_idx)
        self.unit_combo.blockSignals(False)
        self._update_spin_bounds(mult)
        self.spin.blockSignals(True)
        self.spin.setValue(max(self.spin.minimum(), min(self.spin.maximum(), self._value // mult)))
        self.spin.blockSignals(False)

    def _sync_combo_from_value(self) -> None:
        self.combo.blockSignals(True)
        # Remove any previous dynamic custom entry
        for i in range(self.combo.count() - 1, -1, -1):
            if self.combo.itemData(i) == "__VALUE_CUSTOM__":
                self.combo.removeItem(i)
        idx = self.combo.findData(self._value)
        if idx >= 0:
            self.combo.setCurrentIndex(idx)
        else:
            unit_txt = f" {self.spec.unit}".rstrip()
            custom_label = f"{self._value}{unit_txt} (Custom)"
            insert_at = max(0, self.combo.count() - 1)
            self.combo.insertItem(insert_at, custom_label, "__VALUE_CUSTOM__")
            self.combo.setCurrentIndex(insert_at)
        self.combo.blockSignals(False)

    def _on_combo_activated(self, idx: int) -> None:
        data = self.combo.itemData(idx)
        if data == "__CUSTOM__":
            self._set_custom_mode(True)
            self.spin.setFocus()
            self.spin.selectAll()
            return
        if isinstance(data, int):
            self._value = data
            self.value_changed.emit(self._value)

    def _on_unit_changed(self, _idx: int) -> None:
        mult = int(self.unit_combo.currentData() or 1)
        self._update_spin_bounds(mult)
        converted = max(self.spin.minimum(), min(self.spin.maximum(), round(self._value / mult)))
        self.spin.blockSignals(True)
        self.spin.setValue(converted)
        self.spin.blockSignals(False)
        self._value = converted * mult
        self.value_changed.emit(self._value)

    def _on_custom_changed(self, raw_num: int) -> None:
        mult = int(self.unit_combo.currentData() or 1) if len(self._multipliers) > 1 else self._multipliers[0][1]
        self._value = int(raw_num) * mult
        self.value_changed.emit(self._value)

    def value(self) -> int:
        return self._value

    def set_value(self, val: int) -> None:
        self._value = int(val)
        self._sync_combo_from_value()
        if self._custom_mode:
            self._sync_custom_widgets_from_value()
