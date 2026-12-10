# SCOPE · 巡界 —— 图标与品牌规格

**已定稿：纸白 Paper（下称 logo）**。深底版本为 logo2，两套共用同一套几何，只换配色。

## 已入库的资产（仓内真实文件）

| 文件 | 说明 |
| --- | --- |
| `img/logo.svg` / `img/logo2.svg` | 矢量源（浅 / 深两版） |
| `img/logo-{16,24,32,48,64,128,256}.png` | 七档 PNG；16 / 24 / 32 自动切到加粗笔画版本 |
| `img/logo.png` | 256 主图 |
| `img/logo.ico` | 七档多尺寸 ICO，PyInstaller / Qt 直接用 |
| `img/logo2.*` | 深色变体，同一套文件结构 |

生成脚本：`scripts/generate_icons.py`（唯一真相，Pillow 8× 超采样后 LANCZOS 降采样，逐字节可复现）。
改图标只改这个脚本，不要手改 PNG / ICO。

## 造型规格（256 画布）

| 元素 | 参数 |
| --- | --- |
| 底板 | x=10 y=10 w=236 h=236，圆角 r=56 |
| 括号 | 线宽 26、圆头，转角半径 26；16/24/32 用线宽 34 |
| 靶点 | 圆心 (128,128)，r=21；小尺寸 r=25 |
| 浅色底 | `#f2f4f8 → #e9ecf2`，图形 `#12141a`，点 `#ff9f1c` |
| 深色底 | `#12141c → #07080c`，图形 `#ffffff`，点 `#ff9e1c` |

括号用「横臂矩形 + 竖臂矩形 + 四分之一扇环」三块拼，而不是描边折线——Pillow 描边折线在圆弧接缝处会留发丝白缝，拼块方式无缝且 16px 依然干净。

## 取名

| 项 | 值 | 落地位置 |
| --- | --- | --- |
| 品牌名 | `SCOPE` / 正文 `Scope` / 包名 `scope` | `config/configs.py: APP_NAME` |
| 中文名 | `巡界` | `APP_NAME_ZH` |
| 窗口标题 | `SCOPE 巡界` | `ui/GUI.ui` → 生成链 |
| Web 标题 | `SCOPE · Ops 控制台` | `ui_web/index.html` |
| API 标题 | `SCOPE 对外 API` | `api_service/main.py:275` |

## 介绍文案

**一句话**

> SCOPE 巡界 —— 面向移动端环境的指纹浏览器任务台。

**短介绍**

> SCOPE 巡界把「扫码 → 上粉 → 出报告」做成可复用的执行引擎：设备伪装、指纹注入、验证码视觉识别、代理切换与任务报告全在一处。桌面端负责编排与巡检，Web 控制台负责远程盯盘，API / MCP 把这套能力交给其它系统。

**长介绍**

> SCOPE 巡界是一个基于 PySide6 的移动端指纹浏览器任务自动化平台。驱动层由 nodriver（Chromium，CDP 直连）与 Playwright（Firefox 内核 + Chromium 回滚通道）双后端构成，业务代码只依赖统一的 `BrowserDriver` 契约，内核与驱动完全解耦。
>
> 一次任务被拆成可审计的四层：设备（四模式设备库，严格保留原始 userAgent）、指纹（Canvas / WebGL / 触摸 / 时区逐项注入）、网络（普通代理 + 流量代理，支持 OpenWrt 切换）、执行（扫码次数、停留、间隔、比例分配、并发与队列）。验证码与自动回复走视觉识别，失败自动重试并留截图。任务产物按 `runs/gui-<时间>-<模式>-<序号>/` 归档，报告、网络日志与截图同目录。
>
> 三种外壳、一套内核：桌面 GUI 负责编排与巡检，WebUI（`/ui`，原生 ES Module 零构建）负责远程盯盘与 SSE 实时事件流，FastAPI + MCP 以 18 个工具把这套能力开放给其它系统。设备实例可签发独立 CDP 地址，Playwright / Puppeteer / chrome-remote-interface 等外部客户端都能接管同一会话。

## 预览图

| 文件 | 内容 |
| --- | --- |
| `../preview/brand-paper.png` | 主标组合、六档尺寸、关于弹窗、启动画面、深色变体、Dock / 任务栏贴合 |
| `../preview/mock-desktop-paper.png` | 桌面端 1280×820 真实布局（顶栏已换新图标） |
| `../preview/mock-web.png` | WebUI /ui 控制台 |
