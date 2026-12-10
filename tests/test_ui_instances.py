"""T3 · 实例观察台与合成光标（WebUI）。

覆盖五件事：

1. **路由与导航**：router.js 注册 instances 视图、index.html 有主导航入口、
   深链 #/instances/{id} 的视图契约仍是 mount(container, ctx) / unmount() / title；
   设备模式与 libs/device_config.DEVICE_MODES 一致、proxy 用后端的 {configured, digest}、
   系统版本标签按 platform 区分 Android / iOS（t5 收尾）；
2. **SSE 扩展**：sse.js 新增 instance.* 帧事件解析，同时任务流的去重 / 续传 /
   终态 / 降级语义原样保留（T6 契约不回退）；
3. **纯逻辑单测（node 直接 import ui_web 模块）**：坐标换算（DPR 2.75 竖屏、
   滚动 50%、页面缩放 80%）、丢帧只保留最新、seq 去重、target 切换清空、
   动作叙述与来源前缀。这里不引入 npm 依赖、不新增构建步骤，node 缺失时跳过；
4. **视图生命周期**：卸载时停流 / 停 mock / 取消 rAF / 清定时器 / 解绑 / 移除 DOM；
5. **样式契约**：22px 光标、190ms / 550ms / 2.2s 动效参数、时间线 role=log、
   prefers-reduced-motion 降级，且 app.css 仍然只用 tokens.css 令牌。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
UI_WEB = ROOT / "ui_web"
INSTANCES_JS = UI_WEB / "js" / "views" / "instances.js"
SSE_JS = UI_WEB / "js" / "sse.js"
ROUTER_JS = UI_WEB / "js" / "router.js"
INDEX_HTML = UI_WEB / "index.html"
APP_CSS = UI_WEB / "app.css"
TOKENS_CSS = UI_WEB / "tokens.css"

NODE = shutil.which("node")


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def run_module(module_path: Path, body: str) -> Any:
    """在 node 里 import 前端模块并执行一段脚本，返回最后一行 JSON。

    前端是原生 ES Module（零构建），node 与浏览器共用同一份源码；
    模块顶层不碰 DOM，因此这里不需要 jsdom 之类的额外依赖。
    """
    if not NODE:
        pytest.skip("未找到 node，跳过前端纯逻辑单测（其余静态断言仍会执行）")
    module_url = module_path.resolve().as_uri()
    script = "import * as M from " + json.dumps(module_url) + ";\n" + body
    result = subprocess.run(
        [NODE, "--input-type=module", "--eval", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert lines, "node 没有任何输出：" + result.stderr
    return json.loads(lines[-1])


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


# ---------------------------------------------------------------------------
# 1. 路由与导航
# ---------------------------------------------------------------------------
def test_router_registers_instances_route_and_deep_link() -> None:
    router = read(ROUTER_JS)
    assert re.search(
        r"instances:\s*Object\.freeze\(\{\s*title:\s*'实例',\s*module:\s*'\./views/instances\.js'\s*\}\)",
        router,
    ), "router.js 必须注册 instances 视图"
    # 6 个 hash 页面：run / tasks / instances / devices / proxies / settings
    assert router.count("Object.freeze({ title:") == 6
    assert "DEFAULT_ROUTE = 'run'" in router, "默认页不能改"
    # 深链参数仍按 hash 段解析，视图契约不变
    assert "await view.mount(nodes.viewRoot, buildContext(parsed.name, parsed.params))" in router
    assert "typeof state.view.unmount === 'function'" in router


def test_main_nav_exposes_instances_entry() -> None:
    markup = read(INDEX_HTML)
    assert 'href="#/instances"' in markup
    assert 'data-route="instances"' in markup
    assert 'aria-label="实例观察台"' in markup
    assert markup.count('data-route="') == 6, "主导航应有 6 个 hash 页面入口"
    # 原有的 5 个入口一个都不能少
    for route in ("run", "tasks", "devices", "proxies", "settings"):
        assert 'data-route="' + route + '"' in markup


# ---------------------------------------------------------------------------
# 2. SSE 扩展：实例帧解析 + 任务流契约不回退
# ---------------------------------------------------------------------------
def test_sse_keeps_task_stream_contract() -> None:
    source = read(SSE_JS)
    for name in (
        "TERMINAL_EVENT_TYPES",
        "isTerminalEventType",
        "parseSseFrame",
        "createSseParser",
        "openTaskEventStream",
        "pollTaskEvents",
        "openTaskEvents",
    ):
        assert "export " in source and name in source, "任务流导出丢失：" + name

    for event_type in (
        "task.succeeded",
        "task.failed",
        "task.cancelled",
        "task.timed_out",
    ):
        assert "'" + event_type + "'" in source

    # 续传与降级语义：Last-Event-ID、since_seq、format=json 兜底、重试耗尽
    assert "Last-Event-ID" in source
    assert "since_seq=" in source
    assert "format=sse" in source and "format=json" in source
    assert "retry_exhausted" in source
    assert "fallback" in source
    assert "UNAUTHORIZED_EVENT" in source


def test_sse_adds_instance_frame_events() -> None:
    source = read(SSE_JS)
    for name in (
        "INSTANCE_EVENT_TYPES",
        "INSTANCE_FRAME_EVENT",
        "INSTANCE_CLOSED_EVENT",
        "parseInstanceFrame",
        "normalizeInstanceEvent",
        "openInstanceEventStream",
    ):
        assert name in source, "缺少实例事件能力：" + name
    for event_type in (
        "instance.status",
        "instance.frame",
        "instance.action",
        "instance.closed",
    ):
        assert "'" + event_type + "'" in source
    assert "/instances/" in source and "/events" in source


def test_instance_frame_event_parsing() -> None:
    payload = run_module(
        SSE_JS,
        """
const raw = [
  'event: instance.frame',
  'data: ' + JSON.stringify({
    target_id: 'A1B2',
    format: 'jpeg',
    width: 393,
    height: 873,
    device_width: 393,
    device_height: 873,
    page_scale_factor: 2.75,
    scroll_offset_x: 0,
    scroll_offset_y: 436,
    data: '/9j/4AAQSkZJRgABAQ=='
  })
].join('\\n');
const frame = M.parseSseFrame(raw);
const event = M.normalizeInstanceEvent(frame, JSON.parse(frame.data));
const action = M.normalizeInstanceEvent(
  {event: 'instance.action', id: '7'},
  {seq: 7, source: 'ai', kind: 'click', x: 120, y: 240, target_id: 'A1B2'}
);
const status = M.normalizeInstanceEvent(
  {event: 'instance.status', id: '8'},
  {seq: 8, instance_id: 'ins_1', status: 'ready'}
);
const emptyFrame = M.normalizeInstanceEvent({event: 'instance.frame', id: ''}, {target_id: 'A1B2'});
console.log(JSON.stringify({frame, event, action, status, emptyFrame}));
""",
    )

    assert payload["frame"]["event"] == "instance.frame"
    assert payload["frame"]["id"] == "", "instance.frame 不带 id（丢帧不补发）"

    event = payload["event"]
    assert event["type"] == "instance.frame"
    assert event["seq"] == 0, "帧不参与 seq 去重"
    frame = event["data"]
    assert frame["targetId"] == "A1B2"
    assert (frame["width"], frame["height"]) == (393, 873)
    assert (frame["viewportWidth"], frame["viewportHeight"]) == (393, 873)
    assert frame["dpr"] == pytest.approx(2.75)
    assert frame["scrollY"] == pytest.approx(436)
    assert frame["mime"] == "image/jpeg"
    assert frame["dataUrl"].startswith("data:image/jpeg;base64,")
    assert frame["bytes"] > 0

    assert payload["action"]["type"] == "instance.action"
    assert payload["action"]["seq"] == 7
    assert payload["status"]["seq"] == 8
    assert payload["emptyFrame"] is None, "没有 data 的帧直接忽略"


def test_open_instance_event_stream_dedupes_frames_and_stops_on_closed() -> None:
    """端到端：真实 SSE 线格式 -> 帧解析 / seq 去重 / 帧不参与 seq / closed 关流。

    node 自带 ReadableStream + Response，所以这里用一个假 fetch 喂一段真实线格式，
    不需要起服务端，也不需要新增依赖。
    """
    payload = run_module(
        SSE_JS,
        """
const encoder = new TextEncoder();
const frameA = JSON.stringify({
  target_id: 'A1B2', format: 'jpeg', width: 393, height: 873,
  device_width: 393, device_height: 873, page_scale_factor: 2.75, data: 'AAAA'
});
const frameB = JSON.stringify({
  target_id: 'A1B2', format: 'jpeg', width: 393, height: 873,
  device_width: 393, device_height: 873, page_scale_factor: 2.75, data: 'BBBB'
});
const chunks = [
  'event: instance.status\\nid: 1\\ndata: {"seq":1,"instance_id":"ins_1","status":"ready"}\\n\\n',
  'event: instance.frame\\ndata: ' + frameA + '\\n\\n',
  'event: instance.action\\nid: 2\\ndata: {"seq":2,"source":"ai","kind":"click","x":10,"y":20}\\n\\n',
  'event: instance.action\\nid: 2\\ndata: {"seq":2,"source":"ai","kind":"click","x":10,"y":20}\\n\\n',
  'event: instance.frame\\ndata: ' + frameB + '\\n\\n',
  'event: instance.closed\\nid: 3\\ndata: {"seq":3,"reason":"ttl_expired"}\\n\\n'
];
const body = new ReadableStream({
  start(controller) {
    chunks.forEach((item) => controller.enqueue(encoder.encode(item)));
    controller.close();
  }
});
let calls = 0;
const frames = [];
const events = [];
const statuses = [];
const stream = M.openInstanceEventStream({
  instanceId: 'ins_1',
  fetchImpl() {
    calls += 1;
    return Promise.resolve(new Response(body, {status: 200}));
  },
  onFrame(frame) { frames.push(frame.targetId + ':' + frame.data); },
  onEvent(event) { events.push(event.type + '#' + event.seq); },
  onClosed(event) { events.push('closed:' + event.data.reason); },
  onStatus(status) { statuses.push(status.state); }
});
await new Promise((resolve) => setTimeout(resolve, 400));
stream.close();
console.log(JSON.stringify({
  frames,
  events,
  statuses,
  calls,
  mode: stream.mode(),
  lastId: stream.lastEventId()
}));
""",
    )

    assert payload["frames"] == ["A1B2:AAAA", "A1B2:BBBB"], "帧不参与 seq 去重，两帧都要到"
    assert payload["events"] == [
        "instance.status#1",
        "instance.action#2",
        "instance.closed#3",
        "closed:ttl_expired",
    ], "重复 seq 只投递一次；closed 同时进 onEvent 与 onClosed"
    assert payload["statuses"][0] == "connecting"
    assert "open" in payload["statuses"]
    assert payload["calls"] == 1, "closed 是终态：不再重连"
    assert payload["mode"] == "sse"
    assert payload["lastId"] == 3


def test_frame_queue_keeps_only_latest_and_seq_dedup() -> None:
    payload = run_module(
        INSTANCES_JS,
        """
let queue = [];
queue = M.pushFrame(queue, {id: 1}, 2);
queue = M.pushFrame(queue, {id: 2}, 2);
queue = M.pushFrame(queue, {id: 3}, 2);
const tracker = M.createSeqTracker();
const accepted = [
  tracker.accept(1),
  tracker.accept(1),
  tracker.accept(3),
  tracker.accept(2),
  tracker.accept(0),
  tracker.accept(4)
];
console.log(JSON.stringify({
  queue,
  latest: M.latestFrame(queue),
  empty: M.latestFrame([]),
  accepted,
  last: tracker.last(),
  limit: M.FRAME_QUEUE_LIMIT
}));
""",
    )
    assert [item["id"] for item in payload["queue"]] == [2, 3], "队列上限 2，超出丢旧"
    assert payload["latest"]["id"] == 3
    assert payload["empty"] is None
    assert payload["limit"] == 2
    # 重复 seq 丢弃；乱序旧事件丢弃；无 seq（帧）永远放行
    assert payload["accepted"] == [True, False, True, False, True, True]
    assert payload["last"] == 4


# ---------------------------------------------------------------------------
# 3. 坐标换算（§7.8）
# ---------------------------------------------------------------------------
def test_coordinate_mapping_covers_dpr_scroll_and_zoom() -> None:
    portrait = {
        "width": 393,
        "height": 873,
        "viewportWidth": 393,
        "viewportHeight": 873,
        "dpr": 2.75,
    }
    display = {"width": 300.0, "height": 873 / 393 * 300}
    zoomed = {
        "width": 393,
        "height": 873,
        "viewportWidth": 491.25,  # 页面缩放 80%：视口 CSS 变大
        "viewportHeight": 1091.25,
        "dpr": 2.2,
    }
    payload = run_module(
        INSTANCES_JS,
        "const portrait = " + json.dumps(portrait) + ";\n"
        "const display = " + json.dumps(display) + ";\n"
        "const zoomed = " + json.dumps(zoomed) + ";\n"
        "const scrolled = Object.assign({}, portrait, {scrollY: 436.5});\n"
        "console.log(JSON.stringify({\n"
        "  framePoint: M.viewportToFramePoint(120, 240, portrait),\n"
        "  displayPoint: M.projectViewportPoint({x: 120, y: 240}, portrait, display),\n"
        "  scrolledPoint: M.projectViewportPoint({x: 120, y: 240}, scrolled, display),\n"
        "  zoomCenter: M.projectViewportPoint({x: 245.625, y: 545.625}, zoomed, display),\n"
        "  tap: M.projectActionPoint({kind: 'click', x: 120, y: 240}, portrait, display),\n"
        "  navigate: M.projectActionPoint({kind: 'navigate', url: 'https://example.com/x'}, portrait, display),\n"
        "  evaluate: M.projectActionPoint({kind: 'evaluate'}, portrait, display),\n"
        "  scroll: M.projectActionPoint({kind: 'scroll', delta_y: 480}, portrait, display)\n"
        "}));\n",
    )

    assert payload["framePoint"]["x"] == pytest.approx(120)
    assert payload["framePoint"]["y"] == pytest.approx(240)
    assert payload["displayPoint"]["x"] == pytest.approx(120 / 393 * 300)
    assert payload["displayPoint"]["y"] == pytest.approx(240 / 873 * display["height"])
    # 滚动偏移不改变光标位置（§7.8：视口坐标不随滚动变化）
    assert payload["scrolledPoint"] == payload["displayPoint"]
    # 页面缩放 80%：视口中间点仍落在帧中间
    assert payload["zoomCenter"]["x"] == pytest.approx(0.5 * display["width"])
    assert payload["zoomCenter"]["y"] == pytest.approx(0.5 * display["height"])
    assert payload["tap"] == payload["displayPoint"]
    assert payload["navigate"] == {"x": 0, "y": 0}, "导航后光标回左上待命"
    assert payload["evaluate"]["x"] == pytest.approx(0.5 * display["width"])
    assert payload["scroll"] is None, "滚动只出指示，不移动光标"


# ---------------------------------------------------------------------------
# 4. 光标状态机：去重 / target 切换 / 清理
# ---------------------------------------------------------------------------
def test_task_event_stream_contract_survives_the_refactor() -> None:
    """重构后任务流语义不变：seq 去重、心跳不进 onEvent、终态关流、不再重连。"""
    payload = run_module(
        SSE_JS,
        """
const encoder = new TextEncoder();
const chunks = [
  'event: task.started\\nid: 1\\ndata: {"seq":1,"task_id":"tsk_1","type":"task.started"}\\n\\n',
  'event: task.started\\nid: 1\\ndata: {"seq":1,"task_id":"tsk_1","type":"task.started"}\\n\\n',
  'event: heartbeat\\ndata: {"seq":0,"type":"heartbeat"}\\n\\n',
  'event: task.succeeded\\nid: 2\\ndata: {"seq":2,"task_id":"tsk_1","type":"task.succeeded"}\\n\\n'
];
const body = new ReadableStream({
  start(controller) {
    chunks.forEach((item) => controller.enqueue(encoder.encode(item)));
    controller.close();
  }
});
let calls = 0;
const events = [];
const terminals = [];
const heartbeats = [];
const statuses = [];
const stream = M.openTaskEventStream({
  taskId: 'tsk_1',
  fetchImpl() {
    calls += 1;
    return Promise.resolve(new Response(body, {status: 200}));
  },
  onEvent(event) { events.push(event.type + '#' + event.seq); },
  onTerminal(event) { terminals.push(event.type); },
  onHeartbeat(event) { heartbeats.push(event.seq); },
  onStatus(status) { statuses.push(status.state); }
});
await new Promise((resolve) => setTimeout(resolve, 400));
console.log(JSON.stringify({
  events, terminals, heartbeats, statuses, calls,
  lastId: stream.lastEventId(),
  mode: stream.mode(),
  isTerminal: M.isTerminalEventType('task.succeeded')
}));
""",
    )

    assert payload["events"] == ["task.started#1", "task.succeeded#2"]
    assert payload["terminals"] == ["task.succeeded"]
    assert payload["heartbeats"] == [0], "心跳只走 onHeartbeat，不进时间线"
    assert payload["calls"] == 1, "终态后不再重连"
    assert payload["lastId"] == 2
    assert payload["mode"] == "sse"
    assert payload["isTerminal"] is True
    assert "closed" in payload["statuses"]


def test_viewer_model_dedupes_and_clears_on_target_switch() -> None:
    payload = run_module(
        INSTANCES_JS,
        """
const model = M.createViewerModel();
const first = model.applyAction({kind: 'click', x: 120, y: 240, source: 'ai', label: '点击登录'});
const again = model.applyAction({kind: 'click', x: 120, y: 240, source: 'ai', label: '点击登录'});
const moved = model.applyAction({kind: 'click', x: 121, y: 240, source: 'ai', label: '点击登录'});
const frameA = model.applyFrame({targetId: 'A1B2'});
const afterA = model.snapshot();
const frameB = model.applyFrame({targetId: 'C3D4'});
const afterB = model.snapshot();
const cleared = model.clear('unmount');
console.log(JSON.stringify({first, again, moved, frameA, afterA, frameB, afterB, cleared}));
""",
    )

    first = payload["first"]
    assert first["deduped"] is False
    assert first["move"] == {"x": 120, "y": 240}
    assert first["ripple"] == {"x": 120, "y": 240}, "点击先画涟漪"
    assert first["label"]["prefix"] == "[AI]"
    assert first["label"]["line"] == "[AI] 点击 (120, 240) 点击登录"

    assert payload["again"]["deduped"] is True, "同位置同动作不重绘（不抖动）"
    assert payload["again"]["move"] is None
    assert payload["again"]["ripple"] is None

    assert payload["moved"]["deduped"] is False

    assert payload["frameA"] is None, "同一个目标收帧不清光标"
    assert payload["afterA"]["cursor"]["visible"] is True
    assert payload["afterA"]["targetId"] == "A1B2"

    assert payload["frameB"]["cleared"] is True
    assert payload["frameB"]["reason"] == "target_switch"
    assert payload["afterB"]["cursor"]["visible"] is False, "target 切换清空光标"
    assert payload["afterB"]["label"]["visible"] is False
    assert payload["afterB"]["generation"] == 1

    assert payload["cleared"]["reason"] == "unmount"
    assert payload["cleared"]["generation"] == 2


def test_source_prefix_and_action_text_mapping() -> None:
    payload = run_module(
        INSTANCES_JS,
        """
const cases = [
  M.describeAction({kind: 'click', x: 10, y: 20, source: 'ai', label: '点登录'}),
  M.describeAction({kind: 'type', source: 'manual', length: 12}),
  M.describeAction({kind: 'type', source: 'script', text: 'hunter2-secret'}),
  M.describeAction({kind: 'scroll', source: 'script', delta_y: 480}),
  M.describeAction({kind: 'navigate', source: 'ai', url: 'https://example.com/landing?x=1'}),
  M.describeAction({kind: 'evaluate', source: 'cdp'}),
  M.describeAction({kind: 'key', source: 'manual', key: 'Enter'}),
  M.describeAction({kind: 'unknown', source: 'nobody'})
];
console.log(JSON.stringify({cases, prefixes: [M.sourcePrefix('ai'), M.sourcePrefix('manual'), M.sourcePrefix('script'), M.sourcePrefix('')]}));
""",
    )

    cases = payload["cases"]
    assert payload["prefixes"] == ["[AI]", "[手动]", "[脚本]", "[脚本]"]
    assert cases[0]["prefix"] == "[AI]"
    assert cases[0]["text"] == "点击 (10, 20)"
    assert cases[0]["ripple"] is True

    assert cases[1]["prefix"] == "[手动]"
    assert cases[1]["text"] == "输入 12 个字符"
    assert cases[2]["text"] == "输入 14 个字符", "按 text 长度算字数"
    assert "hunter2" not in json.dumps(cases[2]), "输入内容不落进标签"

    assert cases[3]["indicator"] == {"dir": "down", "distance": 480}
    assert cases[3]["text"] == "向下滚动 480"

    assert cases[4]["standby"] is True
    assert cases[4]["text"] == "打开 example.com"

    assert cases[5]["centerPulse"] is True
    assert cases[5]["text"] == "执行脚本"

    assert cases[6]["text"] == "按键 Enter"
    assert cases[7]["prefix"] == "[脚本]"


def test_device_mode_options_match_backend_device_modes() -> None:
    """设备模式下拉项必须与 libs/device_config.DEVICE_MODES 完全一致。

    后端只认 wechat / browser / qq / soul，其它取值直接 422 invalid_spec；
    t3 里的 scan 因此会在联调时被拒。
    """
    backend_source = (ROOT / "libs" / "device_config.py").read_text(encoding="utf-8")
    matched = re.search(r"DEVICE_MODES\s*=\s*\(([^)]*)\)", backend_source)
    assert matched, "libs/device_config.py 里找不到 DEVICE_MODES"
    backend = re.findall(r"['\"]([a-z]+)['\"]", matched.group(1))
    assert backend == ["wechat", "browser", "qq", "soul"]

    payload = run_module(
        INSTANCES_JS,
        """
const options = M.DEVICE_MODE_OPTIONS.map((item) => item.value);
const labels = M.DEVICE_MODE_OPTIONS.map((item) => item.label);
const mocks = M.MOCK_INSTANCES.map((item) => ({
  mode: item.device.mode,
  id: item.device.device_id,
  proxy: item.proxy
}));
console.log(JSON.stringify({options, labels, mocks}));
""",
    )

    assert payload["options"] == backend, "下拉项顺序与取值都要和后端一致"
    assert all(label.strip() for label in payload["labels"]), "每个模式都要有可读文案"
    assert all("scan" not in label.lower() for label in payload["labels"])

    for mock in payload["mocks"]:
        assert mock["mode"] in backend, "mock 设备的 mode 必须合法：" + str(mock)
        assert mock["id"].startswith("dev_" + mock["mode"] + "_"), (
            "mock device_id 的前缀要与 mode 对齐：" + str(mock)
        )

    source = read(INSTANCES_JS)
    assert 'value="scan"' not in source, "scan 不是合法模式，不能留在 markup 里"
    assert "DEVICE_MODE_OPTIONS.map(" in source, "下拉项应由 DEVICE_MODE_OPTIONS 渲染"
    assert "mode: 'scan'" not in source


def test_create_body_mode_is_always_a_backend_mode() -> None:
    """buildCreateBody 产出的 mode 一定落在 DEVICE_MODES 内（DOM 被改也收敛）。"""
    payload = run_module(
        INSTANCES_JS,
        """
const inputs = ['wechat', 'browser', 'qq', 'soul', 'scan', 'SCAN', '', null, undefined, ' soul '];
console.log(JSON.stringify({modes: inputs.map((value) => M.deviceModeValue(value))}));
""",
    )
    modes = payload["modes"]
    assert modes[:4] == ["wechat", "browser", "qq", "soul"]
    assert set(modes) <= {"wechat", "browser", "qq", "soul"}, "非法输入必须收敛到合法模式"
    assert modes[4:9] == ["wechat"] * 5, "未知 / 空值回落 wechat（与后端默认一致）"
    assert modes[9] == "soul", "首尾空白要 trim 后识别"

    source = read(INSTANCES_JS)
    body_block = source.split("function buildCreateBody() {", 1)[1].split(
        "async function createInstance", 1
    )[0]
    assert "deviceModeValue(" in body_block, "buildCreateBody 必须过白名单"
    assert "device: { mode: mode" in body_block
    assert "mode: deviceModeValue(device.mode)" in source, "mock 创建体同样要收敛"


def test_proxy_and_os_labels_follow_backend_shape() -> None:
    """proxy 用 {configured, digest}；系统标签按 platform 区分 Android / iOS。"""
    payload = run_module(
        INSTANCES_JS,
        """
const devices = {
  android: M.describeDevice({model: 'PLS120', platform: 'Android', os_version: '16', device_id: 'dev_wechat_android_0042'}),
  ios: M.describeDevice({model: 'iPhone 16 Pro', platform: 'iOS', os_version: '18.2', device_id: 'dev_wechat_iphone_0011'}),
  versionOnly: M.describeDevice({platform: '', os_version: '15'}),
  prefixed: M.describeDevice({model: 'X', platform: 'Android', os_version: 'Android 16'}),
  empty: M.describeDevice(null)
};
const proxies = {
  configured: M.describeProxy({configured: true, digest: 'socks5://127.0.0.1:1080#9f2a'}),
  configuredNoDigest: M.describeProxy({configured: true, digest: null}),
  direct: M.describeProxy({configured: false}),
  legacy: M.describeProxy({endpoint: 'socks5://1.2.3.4:1080'}),
  empty: M.describeProxy(null)
};
console.log(JSON.stringify({devices, proxies, mockProxies: M.MOCK_INSTANCES.map((item) => item.proxy)}));
""",
    )

    devices = payload["devices"]
    assert devices["android"]["osLabel"] == "Android 16"
    assert devices["ios"]["osLabel"] == "iOS 18.2"
    assert "Android" not in devices["ios"]["summary"], "iPhone 记录不能显示 Android 前缀"
    assert devices["versionOnly"]["osLabel"] == "15", "没有 platform 时只显示版本号"
    assert devices["prefixed"]["osLabel"] == "Android 16", "版本号已带平台名时不要重复拼接"
    assert devices["empty"]["summary"] == "—"

    proxies = payload["proxies"]
    assert proxies["configured"] == "socks5://127.0.0.1:1080#9f2a"
    assert proxies["configuredNoDigest"] == "已配置（摘要不可用）"
    assert proxies["direct"] == "直连"
    assert proxies["legacy"] == "直连", "后端没有 endpoint 字段，旧形状不应再被当成代理地址"
    assert proxies["empty"] == "直连"

    for proxy in payload["mockProxies"]:
        assert "configured" in proxy and "digest" in proxy, "mock 代理要用后端形状：" + str(proxy)
        assert "endpoint" not in proxy

    source = read(INSTANCES_JS)
    meta_block = source.split("function renderMeta() {", 1)[1].split("function setNotice", 1)[0]
    assert "describeDevice(device).summary" in meta_block
    assert "describeProxy(detail.proxy)" in meta_block
    assert "proxy.endpoint" not in source
    assert "'Android ' + device.os_version" not in source


def test_persist_profile_matches_backend_literal() -> None:
    """资料模式：前端选项与后端 Literal["ephemeral","persist"] 一致，并进请求体。"""
    manager_src = (ROOT / "api_service" / "instances" / "manager.py").read_text(encoding="utf-8")
    matched = re.search(r'profile:\s*Literal\[([^\]]+)\]', manager_src)
    assert matched, "manager.py 里找不到 browser.profile 的 Literal"
    backend = re.findall(r'"([a-z]+)"', matched.group(1))
    assert backend == ["ephemeral", "persist"]

    payload = run_module(
        INSTANCES_JS,
        """
const values = ['ephemeral', 'persist', 'PERSIST', ' persist ', '', null, undefined, 'weird'];
console.log(JSON.stringify({
  profiles: M.PROFILE_MODES,
  mapped: values.map((value) => M.profileValue(value)),
  hints: M.PROFILE_HINTS
}));
""",
    )
    assert payload["profiles"] == backend, "资料模式选项必须与后端 Literal 一致"
    assert payload["mapped"][:4] == ["ephemeral", "persist", "persist", "persist"]
    assert payload["mapped"][4:] == ["ephemeral"] * 4, "未知/空值回落 ephemeral"
    hints = payload["hints"]
    assert set(hints) == {"ephemeral", "persist"}
    assert "登录态" in hints["persist"], "persist 要说明复用登录态"
    assert "instance_conflict" in hints["persist"], "persist 要说明同设备互斥的 409"

    source = read(INSTANCES_JS)
    assert 'data-field="profile"' in source
    assert 'value="ephemeral"' in source and 'value="persist"' in source
    assert 'data-role="profile-hint"' in source
    body_block = source.split("function buildCreateBody() {", 1)[1].split(
        "async function createInstance", 1
    )[0]
    assert "const profile = profileValue(" in body_block
    assert "profile: profile" in body_block, "请求体必须带 browser.profile"
    assert "instance_conflict" in source, "409 要有可行动提示"


def test_lease_transfer_badge_and_actions() -> None:
    """租约接管：徽章文案 / controller 识别 / 接管与释放接口。"""
    payload = run_module(
        INSTANCES_JS,
        """
const free = M.describeLease(null, null);
const held = M.describeLease(null, {client_id: 'cli_ai_1', role: 'controller'});
const owned = M.describeLease(
  {client_id: 'cli_ui_ab', lease_expires_at: '2026-11-26T11:50:00+08:00', released: false},
  null
);
const released = M.describeLease({client_id: 'cli_ui_ab', released: true}, null);
const holder = M.leaseHolderClient(
  {clients: [{client_id: 'obs', role: 'observer'}, {client_id: 'ai', role: 'controller'}]}
);
const none = M.leaseHolderClient({clients: [{client_id: 'obs', role: 'observer'}]});
console.log(JSON.stringify({free, held, owned, released, holder, none}));
""",
    )
    assert payload["free"]["state"] == "free"
    assert payload["free"]["text"] == "租约空闲"
    assert "observer" in payload["free"]["hint"], "要提示 observer 输入会被拦截"

    assert payload["held"]["state"] == "held"
    assert "cli_ai_1" in payload["held"]["text"]
    assert "instance_lease_held" in payload["held"]["hint"], "他人持有要说明 409 可重试"

    assert payload["owned"]["state"] == "owned"
    assert payload["owned"]["text"].startswith("本页持有租约")
    assert "11:50:00" in payload["owned"]["text"], "要显示租约到期时间"
    assert payload["released"]["state"] == "free"

    assert payload["holder"]["client_id"] == "ai"
    assert payload["none"] is None

    source = read(INSTANCES_JS)
    assert 'data-action="lease-acquire"' in source
    assert 'data-action="lease-release"' in source
    assert 'data-role="lease"' in source
    assert 'data-role="lease-hint"' in source
    assert "'/instances/' + encodeURIComponent(id) + '/lease'" in source
    assert "client_id: state.leaseClientId" in source, "申请与释放必须带同一个 client_id"
    assert "leaseClientId: 'cli_ui_'" in source
    assert "method: 'DELETE'" in source
    assert "instance_lease_held" in source
    assert "instance_lease_held" in source


def test_instance_events_fall_back_to_json_polling() -> None:
    """SSE 不可用 -> 1.5s JSON 增量轮询：按 seq 合并、终态停止。"""
    payload = run_module(
        SSE_JS,
        """
const calls = [];
const jsonPayload = (n) => (n === 1
  ? {data: {events: [
      {type: 'instance.status', seq: 1, status: 'ready'},
      {type: 'instance.frame', seq: 0, target_id: 'A1B2', width: 393, height: 873,
       device_width: 393, device_height: 873, page_scale_factor: 2.75, data: 'AAAA'}
    ], next_seq: 1, terminal: false}}
  : {data: {events: [{type: 'instance.closed', seq: 3, reason: 'ttl_expired'}], next_seq: 3, terminal: true}});
const fetchImpl = (url) => {
  calls.push(url);
  if (url.indexOf('format=sse') >= 0) return Promise.resolve(new Response('nope', {status: 503}));
  const n = calls.filter((item) => item.indexOf('format=json') >= 0).length;
  return Promise.resolve(new Response(JSON.stringify(jsonPayload(n)), {
    status: 200, headers: {'content-type': 'application/json'}
  }));
};
const statuses = [];
const events = [];
const frames = [];
const stream = M.openInstanceEvents({
  instanceId: 'ins_1',
  fetchImpl: fetchImpl,
  sseMaxAttempts: 1,
  baseDelayMs: 5,
  maxDelayMs: 10,
  pollIntervalMs: 20,
  onStatus: (status) => statuses.push(status.state + ':' + (status.mode || '')),
  onEvent: (event) => events.push(event.type + '#' + event.seq),
  onFrame: (frame) => frames.push(frame.targetId + ':' + frame.data),
  onClosed: (event) => events.push('closed:' + event.data.reason)
});
await new Promise((resolve) => setTimeout(resolve, 400));
console.log(JSON.stringify({
  mode: stream.mode(),
  statuses: statuses,
  events: events,
  frames: frames,
  sseCalls: calls.filter((item) => item.indexOf('format=sse') >= 0).length,
  jsonCalls: calls.filter((item) => item.indexOf('format=json') >= 0).length,
  jsonUrls: calls.filter((item) => item.indexOf('format=json') >= 0),
  interval: M.INSTANCE_POLL_INTERVAL_MS
}));
""",
    )

    assert payload["interval"] == 1500, "兜底轮询间隔 1500ms"
    assert payload["mode"] == "json", "SSE 不可用时要降级到 JSON 轮询"
    assert "fallback:json" in payload["statuses"]
    assert "open:json" in payload["statuses"]
    assert payload["frames"] == ["A1B2:AAAA"], "帧走同一条归一化路径"
    assert payload["events"] == [
        "instance.status#1",
        "instance.closed#3",
        "closed:ttl_expired",
    ]
    assert payload["jsonCalls"] == 2, "终态后停止轮询"
    assert "format=json" in payload["jsonUrls"][0]
    assert "since_seq=1" in payload["jsonUrls"][1], "第二轮续传带 since_seq"


def test_sse_preferred_polling_badge_and_page_hint() -> None:
    """SSE 可用时不降级；降级徽章写「轮询兜底」；page 模式有可检测提示。"""
    payload = run_module(
        SSE_JS,
        """
const NL = String.fromCharCode(10);
const sseBody = 'event: instance.status' + NL + 'id: 1' + NL
  + 'data: {"seq":1,"instance_id":"ins_2","status":"ready"}' + NL + NL;
const calls = [];
const events = [];
const stream = M.openInstanceEvents({
  instanceId: 'ins_2',
  fetchImpl: (url) => {
    calls.push(url);
    if (url.indexOf('format=sse') >= 0) {
      const body = new ReadableStream({
        start(controller) { controller.enqueue(new TextEncoder().encode(sseBody)); }
      });
      return Promise.resolve(new Response(body, {status: 200}));
    }
    return Promise.resolve(new Response('{"data":{"events":[]}}', {status: 200}));
  },
  sseMaxAttempts: 1,
  baseDelayMs: 5,
  maxDelayMs: 10,
  pollIntervalMs: 20,
  onEvent: (event) => events.push(event.type + '#' + event.seq)
});
await new Promise((resolve) => setTimeout(resolve, 150));
console.log(JSON.stringify({
  mode: stream.mode(),
  events: events,
  jsonCalls: calls.filter((item) => item.indexOf('format=json') >= 0).length
}));
""",
    )
    assert payload["mode"] == "sse", "SSE 可用时保持优先，不触发轮询"
    assert payload["jsonCalls"] == 0
    assert payload["events"] == ["instance.status#1"]

    view = read(INSTANCES_JS)
    assert "fallback: ['badge--wait', '轮询兜底']" in view, "降级徽章必须是「轮询兜底」"
    assert "state.streamMode" in view
    assert "openInstanceEvents(" in view, "视图走 SSE 优先 + 降级封装"
    assert "PAGE_MODE_HINT" in view and "页面脚本可检测" in view
    assert 'data-role="overlay-hint"' in view
    assert 'data-role="detail-overlay-hint"' in view
    assert "updateOverlayHint" in view


# ---------------------------------------------------------------------------
# 5. 视图生命周期与样式契约
# ---------------------------------------------------------------------------
def test_view_exports_and_unmount_cleans_up() -> None:
    source = read(INSTANCES_JS)
    assert "export const title = '实例'" in source
    assert "export function mount(container, ctx)" in source
    assert "export function unmount()" in source

    for needle in (
        "openInstanceEvents",
        "INSTANCE_CLOSED_EVENT",
        "createSeqTracker",
        "createViewerModel",
        "makeMockFrame",
        "MOCK_ACTIONS",
        "navigator.clipboard",
        "'/instances'",
        "'/cdp'",
        "'/cursor'",
        "role=\"log\"",
        'aria-live="polite"',
        'aria-hidden="true"',
        'viewBox="0 0 22 22"',
        "prefersReducedMotion",
        "translate3d",
        "PROFILE_MODES",
        "describeLease",
        "lease-acquire",
        "lease-release",
        "'/lease'",
        "PAGE_MODE_HINT",
        "data-field=\"profile\"",
    ):
        assert needle in source, "实例视图缺少：" + needle

    cleanup_tail = source[source.index("cleanup = function () {") :]
    for needle in (
        "stopStream()",
        "stopMockFeed()",
        "cancelFrame(state.raf)",
        "clearTimeout(state.labelTimer)",
        "clearTimeout(state.rippleTimer)",
        "state.resizeObserver.disconnect()",
        "removeEventListener",
        "state.model.clear('unmount')",
        "removeChild(root)",
    ):
        assert needle in cleanup_tail, "卸载路径缺少清理：" + needle


def test_unmount_entry_is_idempotent() -> None:
    source = read(INSTANCES_JS)
    unmount_body = source.split("export function unmount() {", 1)[1].split("\n}", 1)[0]
    assert "if (!cleanup) return;" in unmount_body, "重复卸载必须是无操作"
    assert "cleanup()" in unmount_body
    assert "cleanup = null;" in unmount_body


def test_viewer_and_timeline_styles_use_tokens_only() -> None:
    css = strip_css_comments(read(APP_CSS))
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "app.css 不允许出现字面颜色"
    assert not re.search(r"\b(?:rgb|rgba|hsl|hsla|color-mix)\(", css, re.IGNORECASE)

    for marker in (
        ".instances-detail__body",
        ".instance-frame__img",
        ".viewer-layer",
        ".viewer-cursor",
        "width: 22px",
        "transition: transform 190ms cubic-bezier(0.22, 0.85, 0.24, 1)",
        ".viewer-ripple.is-active",
        "animation: viewer-ripple 550ms ease-out forwards",
        "transform: translate(-50%, -50%) scale(0.25)",
        "transform: translate(-50%, -50%) scale(1.6)",
        ".viewer-label",
        "animation: viewer-label 2200ms ease-out forwards",
        "max-width: 280px",
        ".viewer-scroll",
        ".timeline__row",
        "z-index: 2147483647",
        "prefers-reduced-motion: reduce",
        "transition: none",
    ):
        assert marker in css, "观察台样式缺少：" + marker

    # 光标配色走 §7.2 的令牌：填充 accent.on、描边 bg.base、涟漪 status.info
    assert "fill: var(--accent-on)" in css
    assert "stroke: var(--bg-base)" in css
    assert "background-color: var(--status-info)" in css
    assert "background-color: var(--bg-elevated)" in css
    assert "color: var(--text-primary)" in css

    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", read(TOKENS_CSS)))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", css))
    missing = sorted(used - defined)
    assert not missing, "app.css 引用了 tokens.css 未定义的变量：" + str(missing)
