from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from libs.device_manager import (
    DEFAULT_ENCODE_FILE,
    DeviceGroup,
    apply_version_ratio,
    apply_version_replacement,
    build_summary,
    export_device_config,
    load_device_config,
    list_versions,
    normalize_wechat_rev_values,
    sorted_versions,
)


def _ratio_from_counts(counts: dict[str, int]) -> dict[str, float]:
    """把当前设备库中已经烘焙好的版本数量转换为比例权重。"""
    total = sum(counts.values())
    if total <= 0:
        return {}
    return {token: count / total for token, count in counts.items() if count > 0}


class VersionRatioTable(QTableWidget):
    """微信版本比例编辑表：每行一个版本 token 与占比百分比。"""

    def __init__(self, available_versions: list[str]) -> None:
        super().__init__(0, 2)
        self._available = available_versions
        self.setHorizontalHeaderLabels(["版本 Token", "占比 %"])
        self.verticalHeader().setVisible(False)
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.setMinimumHeight(150)

    def set_available_versions(self, versions: list[str]) -> None:
        self._available = versions

    def _make_version_combo(self, token: str) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        items = list(self._available)
        if token and token not in items:
            items.append(token)
        combo.addItems(items)
        combo.setCurrentText(token)
        return combo

    def add_row(self, token: str = "", percent: float = 0.0) -> None:
        row = self.rowCount()
        self.insertRow(row)
        self.setCellWidget(row, 0, self._make_version_combo(token))
        percent_item = QTableWidgetItem(f"{percent:g}" if percent else "")
        self.setItem(row, 1, percent_item)

    def remove_selected_rows(self) -> None:
        rows = sorted({index.row() for index in self.selectedIndexes()}, reverse=True)
        for row in rows:
            self.removeRow(row)

    def load_ratio(self, ratio: dict[str, float]) -> None:
        self.setRowCount(0)
        for token, weight in ratio.items():
            self.add_row(token, float(weight) * 100.0)
        if self.rowCount() == 0:
            self.add_row()

    def collect_ratio(self) -> dict[str, float]:
        ratio: dict[str, float] = {}
        for row in range(self.rowCount()):
            combo = cast(QComboBox, self.cellWidget(row, 0))
            token = combo.currentText().strip() if combo else ""
            percent_item = self.item(row, 1)
            percent_text = percent_item.text().strip() if percent_item else ""
            if not token or not percent_text:
                continue
            try:
                percent = float(percent_text)
            except ValueError as exc:
                raise ValueError(f"占比必须是数字: {percent_text}") from exc
            if percent <= 0:
                continue
            ratio[token] = ratio.get(token, 0.0) + percent
        return ratio


class DeviceManagerWindow(QMainWindow):
    """SCOPE 设备版本管理工具。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SCOPE 设备版本管理")
        self.resize(1040, 780)
        self._source_path = DEFAULT_ENCODE_FILE
        self._data = load_device_config(self._source_path)

        self.sourceLineEdit = QLineEdit(str(self._source_path))
        self.loadButton = QPushButton("加载设备文件")

        self.wechatAndroidTable = VersionRatioTable([])
        self.wechatIphoneTable = VersionRatioTable([])

        self.qqAndroidComboBox = QComboBox()
        self.qqIphoneComboBox = QComboBox()
        self.qqAndroidLineEdit = QLineEdit()
        self.qqIphoneLineEdit = QLineEdit()

        self.exportButton = QPushButton("导出处理好的设备信息文件")
        self.summaryTextEdit = QPlainTextEdit()
        self.summaryTextEdit.setReadOnly(True)

        self._setup_ui()
        self._connect_signals()
        self._refresh_versions()

    def _setup_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(14)

        title = QLabel("SCOPE 设备版本管理")
        title.setObjectName("titleLabel")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 24px; font-weight: 700; padding: 8px;")
        root_layout.addWidget(title)

        source_layout = QHBoxLayout()
        source_layout.addWidget(QLabel("设备源文件:"))
        source_layout.addWidget(self.sourceLineEdit, 1)
        source_layout.addWidget(self.loadButton)
        root_layout.addLayout(source_layout)

        grid = QGridLayout()
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self._build_wechat_group(), 0, 0)
        grid.addWidget(self._build_qq_group(), 0, 1)
        root_layout.addLayout(grid)

        export_frame = QFrame()
        export_frame.setFrameShape(QFrame.Shape.StyledPanel)
        export_layout = QHBoxLayout(export_frame)
        export_layout.addWidget(QLabel("导出文件: DeviceDataDecode.json"))
        export_layout.addStretch(1)
        export_layout.addWidget(self.exportButton)
        root_layout.addWidget(export_frame)

        root_layout.addWidget(QLabel("当前版本统计:"))
        root_layout.addWidget(self.summaryTextEdit, 1)

    def _build_wechat_group(self) -> QGroupBox:
        group_box = QGroupBox("微信版本（按比例分配）")
        layout = QVBoxLayout(group_box)

        hint = QLabel(
            "按设备组总数严格定量分配各版本，占比之和不必为 100，会自动归一化。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888;")
        layout.addWidget(hint)

        layout.addWidget(self._build_ratio_section("Android", self.wechatAndroidTable))
        layout.addWidget(self._build_ratio_section("iPhone", self.wechatIphoneTable))
        return group_box

    def _build_ratio_section(self, title: str, table: VersionRatioTable) -> QGroupBox:
        section = QGroupBox(title)
        layout = QVBoxLayout(section)
        layout.addWidget(table)
        buttons = QHBoxLayout()
        add_button = QPushButton("添加版本")
        remove_button = QPushButton("删除选中")
        reset_button = QPushButton("载入默认比例")
        add_button.clicked.connect(lambda: table.add_row())
        remove_button.clicked.connect(table.remove_selected_rows)
        reset_button.clicked.connect(
            lambda: table.load_ratio(self._default_ratio_for(table))
        )
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addWidget(reset_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return section

    def _default_ratio_for(self, table: VersionRatioTable) -> dict[str, float]:
        group = "android" if table is self.wechatAndroidTable else "iphone"
        return _ratio_from_counts(list_versions(self._data, "wechat", group))

    def _build_qq_group(self) -> QGroupBox:
        group_box = QGroupBox("QQ版本（统一替换）")
        layout = QFormLayout(group_box)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addRow("Android 选择版本:", self.qqAndroidComboBox)
        layout.addRow("Android 指定版本:", self.qqAndroidLineEdit)
        layout.addRow("iPhone 选择版本:", self.qqIphoneComboBox)
        layout.addRow("iPhone 指定版本:", self.qqIphoneLineEdit)
        return group_box

    def _connect_signals(self) -> None:
        self.loadButton.clicked.connect(self._choose_source_file)
        self.exportButton.clicked.connect(self._export)
        for group in ("android", "iphone"):
            combo, edit = self._qq_widgets_for(group)
            combo.currentTextChanged.connect(
                lambda text, combo_box=combo, line_edit=edit: self._fill_version(
                    combo_box, line_edit, text
                )
            )

    def _qq_widgets_for(self, group: DeviceGroup) -> tuple[QComboBox, QLineEdit]:
        if group == "android":
            return self.qqAndroidComboBox, self.qqAndroidLineEdit
        return self.qqIphoneComboBox, self.qqIphoneLineEdit

    def _wechat_table_for(self, group: DeviceGroup) -> VersionRatioTable:
        return self.wechatAndroidTable if group == "android" else self.wechatIphoneTable

    def _choose_source_file(self) -> None:
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "选择 DeviceDataDecode.json",
            str(self._source_path.parent),
            "JSON Files (*.json);;All Files (*)",
        )
        if not selected:
            return
        try:
            self.load_source_file(Path(selected))
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))

    def load_source_file(self, path: str | Path) -> None:
        """加载指定设备文件并按文件内已烘焙版本刷新 GUI 选项。"""
        self._source_path = Path(path)
        self._data = load_device_config(self._source_path)
        self.sourceLineEdit.setText(str(self._source_path))
        self._refresh_versions()

    def _refresh_versions(self) -> None:
        for group in ("android", "iphone"):
            counts = list_versions(self._data, "wechat", group)
            available = sorted_versions(counts)
            table = self._wechat_table_for(group)
            table.set_available_versions(available)
            table.load_ratio(_ratio_from_counts(counts))

        for group in ("android", "iphone"):
            combo, edit = self._qq_widgets_for(group)
            current = edit.text().strip()
            combo.blockSignals(True)
            combo.clear()
            counts = list_versions(self._data, "qq", group)
            for version in sorted_versions(counts):
                combo.addItem(f"{version} ({counts[version]}条)", version)
            combo.blockSignals(False)
            if combo.count() > 0 and not current:
                combo.setCurrentIndex(combo.count() - 1)
                edit.setText(str(combo.currentData()))

        self.summaryTextEdit.setPlainText(build_summary(self._data))

    def _fill_version(self, combo: QComboBox, line_edit: QLineEdit, text: str) -> None:
        version = combo.currentData()
        line_edit.setText(str(version or text.split(" (", 1)[0]).strip())

    def _qq_replacement_map(self) -> dict[DeviceGroup, str]:
        return {
            group: self._qq_widgets_for(group)[1].text().strip()
            for group in ("android", "iphone")
        }

    def _qq_selected_version_map(self) -> dict[DeviceGroup, str]:
        return {
            group: str(self._qq_widgets_for(group)[0].currentData() or "").strip()
            for group in ("android", "iphone")
        }

    def _wechat_ratio_map(self) -> dict[DeviceGroup, dict[str, float]]:
        return {
            group: self._wechat_table_for(group).collect_ratio()
            for group in ("android", "iphone")
        }

    def _export(self) -> None:
        try:
            ratio_map = self._wechat_ratio_map()
            processed, wechat_counts = apply_version_ratio(
                self._data, "wechat", ratio_map
            )
            processed, qq_counts = apply_version_replacement(
                processed,
                "qq",
                self._qq_replacement_map(),
                self._qq_selected_version_map(),
            )
            processed, rev_summary = normalize_wechat_rev_values(processed)
            default_export = self._source_path.with_name("DeviceDataDecode.json")
            encode_path_text, _filter = QFileDialog.getSaveFileName(
                self,
                "导出加密设备信息文件",
                str(default_export),
                "JSON Files (*.json);;All Files (*)",
            )
            if not encode_path_text:
                return
            encode_path = Path(encode_path_text)
            export_device_config(processed, encode_path)
            QMessageBox.information(
                self,
                "导出完成",
                "\n".join(
                    [
                        f"加密文件: {encode_path}",
                        "微信 Android 版本分配:",
                        self._format_counts(wechat_counts.get("android", {})),
                        "微信 iPhone 版本分配:",
                        self._format_counts(wechat_counts.get("iphone", {})),
                        f"QQ Android 替换: {qq_counts['android']} 条",
                        f"QQ iPhone 替换: {qq_counts['iphone']} 条",
                        "设备池 REV/UA 去重:",
                        self._format_rev_summary(rev_summary),
                    ]
                ),
            )
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    @staticmethod
    def _format_counts(counts: dict[str, int]) -> str:
        if not counts:
            return "  （无）"
        return "\n".join(f"  {token}: {count} 条" for token, count in counts.items())

    @staticmethod
    def _format_rev_summary(summary: dict[str, Any]) -> str:
        """格式化设备池 REV/UA 去重处理结果。"""
        mode_labels = {"wechat": "微信", "browser": "浏览器", "qq": "QQ", "soul": "Soul"}
        group_labels = {"android": "Android", "iphone": "iPhone"}
        lines: list[str] = []
        for mode in ("wechat", "browser", "qq", "soul"):
            mode_summary = summary.get(mode, summary if mode == "wechat" else {})
            if not isinstance(mode_summary, dict):
                continue
            lines.append(f"  {mode_labels[mode]}:")
            for group in ("android", "iphone"):
                item = mode_summary.get(group, {})
                if not isinstance(item, dict):
                    item = {}
                lines.append(
                    "    "
                    f"{group_labels[group]}: "
                    f"新增 {item.get('rev_added', 0)} 条, "
                    f"重生成 {item.get('rev_regenerated', 0)} 条, "
                    f"删除 {item.get('rev_removed', 0)} 条, "
                    f"UA去重 {item.get('ua_regenerated', 0)} 条, "
                    f"剩余UA重复 {item.get('ua_duplicates_remaining', 0)} 条, "
                    f"剩余REV重复 {item.get('rev_duplicates_remaining', 0)} 条"
                )
        return "\n".join(lines)


def main() -> int:
    app = QApplication(sys.argv)
    window = DeviceManagerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
