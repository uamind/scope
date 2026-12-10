import ast
import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[1]
KUNSCAN_PATH = ROOT / "libs" / "KunScan.py"
GUI_PATH = ROOT / "ui" / "GUI.py"


def _combined_source():
    return (
        KUNSCAN_PATH.read_text(encoding="utf-8")
        + "\n"
        + GUI_PATH.read_text(encoding="utf-8")
    )


def _call_name(node):
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def test_kunscan_does_not_call_time_sleep_directly():
    tree = ast.parse(KUNSCAN_PATH.read_text(encoding="utf-8"))
    blocking_calls = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node.func) == "time.sleep":
            blocking_calls.append(node.lineno)

    assert blocking_calls == []


def test_kunscan_has_async_task_throttle_helper():
    tree = ast.parse(KUNSCAN_PATH.read_text(encoding="utf-8"))
    async_functions = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
    }

    assert "async_task_sleep" in async_functions


def test_kunscan_resource_path_uses_logtools_paths_not_cwd():
    source = KUNSCAN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    resource_func = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "resource_path"
    )
    app_data_func = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "app_data_path"
    )

    resource_source = ast.get_source_segment(source, resource_func)
    app_data_source = ast.get_source_segment(source, app_data_func)

    assert "BASE_PATH" in (resource_source or "")
    assert "RUNNING_PATH" in (app_data_source or "")
    assert "SCRIPT_PATH" not in (app_data_source or "")
    assert "os.path.abspath('.')" not in resource_source
    assert 'getattr(sys, "_MEIPASS"' not in source


def test_test_url_threads_run_async_browser_coroutines():
    tree = ast.parse(KUNSCAN_PATH.read_text(encoding="utf-8"))
    test_url_func = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "testUrl"
    )
    source = ast.get_source_segment(
        KUNSCAN_PATH.read_text(encoding="utf-8"), test_url_func
    )

    assert "asyncio.run(self.openBrowserAsync(*args))" in source
    assert "asyncio.run(self.noProxyOpenBrowserAsync(*args))" in source
    assert "target=self.openBrowserAsync" not in source
    assert "target=self.noProxyOpenBrowserAsync" not in source


def test_curl_button_does_not_execute_test_url_before_worker_start():
    tree = ast.parse(KUNSCAN_PATH.read_text(encoding="utf-8"))
    handler = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "onCurlButtonClicked"
    )
    source = ast.get_source_segment(KUNSCAN_PATH.read_text(encoding="utf-8"), handler)

    assert "workerFunction = self.testUrl(PATH)" not in source
    assert "workerFunction = lambda" in source


def test_browser_launch_omits_missing_external_executable_paths():
    kunscan_source = KUNSCAN_PATH.read_text(encoding="utf-8")
    backend_source = (
        ROOT / "libs" / "browser_driver" / "playwright_backend.py"
    ).read_text(encoding="utf-8")

    # 启动参数收敛到 Playwright 后端，可执行文件路径统一由 browser_paths.launch_kwargs 注入。
    assert "browser_paths.launch_kwargs" in backend_source
    assert "browser_paths.resolve_chrome_path()" in backend_source
    assert "browser_paths.resolve_firefox_path(BASE_PATH)" in backend_source
    assert "executable_path=CHROME_PATH" not in kunscan_source
    assert "executable_path=BROWSER_PATH" not in kunscan_source
    assert "executable_path=" not in kunscan_source


def test_referenced_gui_controls_are_created():
    source = _combined_source()
    referenced = {
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in {"self", "ui"}
        and node.attr.endswith(
            (
                "CheckBox",
                "LineEdit",
                "QSlider",
                "ComboBox",
                "Label",
                "Lable",
                "Widget",
            )
        )
    }
    created = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if value.endswith(
                (
                    "CheckBox",
                    "LineEdit",
                    "QSlider",
                    "ComboBox",
                    "Label",
                    "Lable",
                    "Widget",
                )
            ):
                created.add(value)

    assert (
        sorted(name for name in referenced - created if not name.startswith("on")) == []
    )


def test_task_table_is_not_wrapped_in_space_wasting_tab_widget():
    gui_source = GUI_PATH.read_text(encoding="utf-8")
    ui_source = (ROOT / "ui" / "GUI.ui").read_text(encoding="utf-8")
    kunscan_source = KUNSCAN_PATH.read_text(encoding="utf-8")

    assert "QTabWidget" not in gui_source
    assert 'name="tabWidget"' not in ui_source
    assert "setTabText" not in gui_source
    assert "self.rootLayout.addWidget(self.tableWidget)" in gui_source
    assert 'getattr(self, "tabWidget", None)' not in kunscan_source
    tree = ast.parse(kunscan_source)
    self_tab_lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and node.attr == "tab"
    ]
    assert self_tab_lines == []
    assert "QMenu(self.tableWidget)" in kunscan_source
    assert 'QAction("暂停任务", self.tableWidget)' in kunscan_source
    assert "tableWidget" in gui_source


def test_auto_reply_controls_are_removed_from_visible_ui_not_hidden():
    gui_source = GUI_PATH.read_text(encoding="utf-8")
    ui_source = (ROOT / "ui" / "GUI.ui").read_text(encoding="utf-8")
    kunscan_source = KUNSCAN_PATH.read_text(encoding="utf-8")
    removed_controls = [
        "autoReplyCheckBox",
        "autoReplyFallbackCheckBox",
        "autoReplyRulesLabel",
        "autoReplyRulesLineEdit",
        "autoReplyDefaultLabel",
        "autoReplyDefaultLineEdit",
        "autoReplyInputSelectorLabel",
        "autoReplyInputSelectorLineEdit",
        "autoReplySendSelectorLabel",
        "autoReplySendSelectorLineEdit",
        "autoReplyToneLabel",
        "autoReplyToneComboBox",
        "autoReplyRateTitleLabel",
        "autoReplyRateQSlider",
        "autoReplyRateLabel",
    ]

    for control_name in removed_controls:
        assert control_name not in gui_source
        assert control_name not in ui_source

    for removed_runtime_reference in (
        "autoReplyToneComboBox.clear()",
        "onAutoReplyToneChanged",
        "onAutoReplyRateChanged",
        "autoReplyFallbackChange",
        "autoReplyChange",
        'getattr(self, "autoReplyCheckBox", None)',
    ):
        assert removed_runtime_reference not in kunscan_source

    assert "simulateClickRateTitleLabel" in gui_source
    assert "simulateClickRateQSlider" in gui_source
    assert "simulateClickRateLabel" in gui_source
    assert "captchaRateQSlider" in gui_source
    assert "obsolete_widget" not in kunscan_source


def test_run_page_automation_routes_simulate_click_through_captcha_gate():
    # 自动化编排已平移到 libs/kunkun_engine/automation.py：断言文本保持不变，
    # 只在引擎实现里定位承载该编排的异步方法。
    automation_path = ROOT / "libs" / "kunkun_engine" / "automation.py"
    source = automation_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "run_page_automation_after_ready"
    )
    method_source = ast.get_source_segment(source, method) or ""

    assert "await async_simulate_quick_click(" not in method_source
    assert "await async_simulate_human_touch_interaction(" in method_source
    assert "simulate_click_enabled=True" in method_source
    assert (
        'simulate_click_rate=getattr(self, "simulateClickRate", 1.0)' in method_source
    )


def test_worker_cleanup_hooks_are_registered_for_qthread_shutdown():
    source = KUNSCAN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    worker_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "Worker"
    )
    worker_methods = {
        node.name
        for node in worker_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    assert "stop_and_wait" in worker_methods
    assert "register_child_thread" in worker_methods
    assert "join_child_threads" in worker_methods
    assert "cancel_event.set()" in source
    assert "app.aboutToQuit.connect(widget.ui.stopAllWorkers)" in source
    assert "def closeEvent" in source


def test_browser_threads_are_tracked_and_not_daemonized():
    # 测试模式等待已随访问编排平移到 libs/kunkun_engine/visit.py；断言文本不变，
    # 只在 KunScan 与 visit.py 的拼接源码里定位。
    visit_path = ROOT / "libs" / "kunkun_engine" / "visit.py"
    source = (
        KUNSCAN_PATH.read_text(encoding="utf-8")
        + "\n"
        + visit_path.read_text(encoding="utf-8")
    )

    assert "thread.daemon = True" not in source
    assert "thread.daemon = False" in source
    assert "task.register_child_thread(thread)" in source
    assert "async_task_sleep(TEST_MODE_SLEEP_SECONDS, cancel_event)" in source
    assert "sleep_for_task(sleep_time, task.cancel_event)" in source
