# 第三方组件与许可证声明（THIRD_PARTY_NOTICES.md）

> 适用范围：KunKun 源码分发与 PyInstaller 二进制发行包
> 最近更新：2026-11-23（nodriver 迁移，依赖变更任务）
> 核对口径：以 `uv.lock` 锁定版本的**发行包自带元数据（`*.dist-info/METADATA`）与 LICENSE 文件**为准，复核命令见 §6。

## 1. 组件清单

| 组件 | 锁定版本 | 许可证 | 用途 | 依赖来源 |
|---|---|---|---|---|
| playwright | 1.58.0 | Apache-2.0（计划书 §2.3 写为 AGPL-3.0，实测订正见 §3） | Firefox 内核；Chromium 回滚通道（`KUNKUN_BROWSER_DRIVER=playwright`）。`libs/Ruln.py` 的 Firefox 指纹层、`firefox_user_prefs` 与 `libs/KunScan.py` 的 auto=Firefox 语义都依赖它，**不得移除** | `pyproject.toml` 直接依赖（保留） |
| nodriver | 0.50.99 | **AGPL-3.0** | Chromium 内核：CDP 直连（`libs/browser_driver/nodriver_backend.py`，本次迁移新增） | `pyproject.toml` 直接依赖，约束 `>=0.50,<0.51` |
| mss | 10.2.0 | **MIT** | 跨平台屏幕截图（nodriver 截图能力使用） | nodriver 传递依赖 |
| websockets | 17.4 | BSD-3-Clause | CDP over WebSocket 传输 | nodriver 传递依赖 |
| deprecated | 3.0.1 | MIT | 弃用装饰器，nodriver 内部使用 | nodriver 传递依赖 |
| wrapt | 2.5.2 | BSD-2-Clause | 透明函数/对象代理，`deprecated` 的运行时依赖 | 传递依赖（`deprecated` → `wrapt`） |

版本说明：上表版本取自 `uv.lock`。`nodriver` 发行包元数据版本为 `0.50.99`，而包内 `nodriver/__init__.py` 硬编码 `__version__ = "0.50.8"`（上游自身未同步），两者都落在 `>=0.50,<0.51` 约束内。

## 2. AGPL-3.0 组件：nodriver

- 许可证：GNU Affero General Public License v3.0（SPDX：`AGPL-3.0-only`），随包 `LICENSE.txt` 为 AGPL-3.0 全文。
- 用途：Chromium 内核的 CDP 直连实现，仅在 `KUNKUN_BROWSER_DRIVER=nodriver` 且 `engine=chromium` 时使用。
- 引入方式：未修改的 PyPI 发行包（wheel），通过 `uv` 依赖引入；**不修改其源码**（计划书 §2.3「不做的事」、风险 R5）。
- 平台限制：nodriver 只支持 Chromium 系浏览器，Firefox 内核继续由 Playwright 承载（计划书 C1/C2）。

## 3. 许可证核对结论（与计划书 §2.3 的偏差，必读）

计划书 §2.3 与约束 C6 的结论是「nodriver 与 Playwright 都是 AGPL-3.0」。按锁定版本的发行包实测核对后，该结论只在 nodriver 上成立：

| 组件 | 计划书 §2.3 结论 | 发行包实测 | 证据 |
|---|---|---|---|
| nodriver | AGPL-3.0 | AGPL-3.0 | `nodriver-0.50.99.dist-info/METADATA`：`License: GNU AFFERO GENERAL PUBLIC LICENSE`；`LICENSE.txt` 为 AGPL-3.0 全文 |
| playwright | AGPL-3.0 | **Apache-2.0** | `playwright-1.58.0.dist-info/METADATA`：`License-Expression: Apache-2.0`；`licenses/LICENSE` 为 Apache License 2.0 全文 |
| mss | MIT | MIT | `License: MIT License` + `Classifier: License :: OSI Approved :: MIT License` |
| websockets | BSD 类 | BSD-3-Clause | `License-Expression: BSD-3-Clause` |
| deprecated | MIT | MIT | `License-Expression: MIT` |

由此得到两条结论：

1. **nodriver 与 Playwright 不是同一许可证**：nodriver 是 AGPL-3.0（强 copyleft），Playwright 是 Apache-2.0（宽松许可）。
2. **「AGPL-3.0 义务等级与迁移前一致」的说法不成立**：迁移前发行包只含 Playwright（Apache-2.0），不存在 AGPL 义务；本次新增 nodriver 后，AGPL-3.0 义务**首次出现**，是新增义务而非等价义务。

处置建议（不在本任务写入范围，供计划书与发版说明负责人采纳）：
- 计划书 §2.3、约束 C6 的许可证结论需订正为「nodriver = AGPL-3.0，Playwright = Apache-2.0」。
- 发版说明的「第三方组件与许可证」小节应如实写「新增 AGPL-3.0 组件 nodriver」，**不得**写「许可证义务与迁移前相同」。

## 4. AGPL-3.0 义务清单（本次变更后需满足）

1. **随发行物附带许可证与声明**：分发二进制或源码时，附上本文件与 `nodriver` 的 `LICENSE.txt` 全文及版权声明。
2. **保留版权与来源声明**：不得移除 nodriver 中的版权、许可证声明。
3. **修改版需开源**：若分发修改过的 nodriver，必须向接收者提供修改后源码（当前路线明确不修改其源码，故暂不触发）。
4. **AGPL §13（远程网络交互）**：若以网络服务方式向用户提供本程序，且使用了修改过的 AGPL 组件，须向该服务使用者提供对应源码。`main.py --api-serve` 默认仅监听 `127.0.0.1:8787`，默认形态下不对外提供网络服务。
5. **内部分发边界**：仅在组织内部使用、不向外部交付二进制时，不产生 AGPL 分发义务；本项目对外发版，视为分发。

## 5. 其余依赖

本次依赖变更只新增 nodriver 及其传递依赖（mss / websockets / deprecated / wrapt），未升级任何既有依赖（`uv.lock` 变更为纯新增）。其余直接依赖（anthropic、openai、fastapi、httpx、pyside6、pillow、cryptography、loguru、platformdirs、pyinstaller、screeninfo、uvicorn 等）的许可证未因本次迁移改变。

打包相关（`kunkun.spec` 新增 nodriver hiddenimports、是否随包收集第三方许可证文本）由打包任务负责，不在本文件范围。

## 6. 复核命令（可复现）

```bash
# 依赖锁定一致性
uv lock --check

# 逐组件核对版本与许可证（以发行包元数据为准）
uv run python - <<'PY'
from importlib.metadata import metadata

for dist in ("playwright", "nodriver", "mss", "websockets", "deprecated", "wrapt"):
    m = metadata(dist)
    lic = (m.get("License-Expression") or (m.get("License") or "")).strip()
    lic = " ".join(lic.split())[:70]
    print(f"{dist:<11} {m['Version']:<8} {lic}")
PY
```

2026-11-23 实测输出：

```text
playwright  1.58.0   Apache-2.0
nodriver    0.50.99  GNU AFFERO GENERAL PUBLIC LICENSE Version 3, 19 November 2007 ...
mss         10.2.0   MIT License Copyright (c) 2013-2026, Mickaël 'Tiger-222' Schoentgen
websockets  17.4     BSD-3-Clause
deprecated  3.0.1    MIT
wrapt       2.5.2    BSD-2-Clause
```
