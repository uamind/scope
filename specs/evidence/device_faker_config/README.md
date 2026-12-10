# device_faker_config @ c42b6b6（MIT，只读证据）

本目录是 S2 迁移的**只读输入**，不是导出给 device_faker 的配置。

| 项 | 值 |
|---|---|
| 上游仓库 | https://github.com/Seyud/device_faker_config |
| commit | c42b6b646664f9c98a268619d3e2aabfc166398b（c42b6b6） |
| blob | dist/templates.toml |
| git blob sha1 | e14c6be018d6334ab477bf55a69bfce677d73cb5 |
| 原始字节 sha256 | 37e182c13816ac4340deaf75d3db058cede1040854d056ea746a3e72c54443f3 |
| 大小 | 270687 bytes |
| 许可 | MIT（见 LICENSE-MIT） |
| 拉取时间 | 2026-11-25T15:04:39+08:00 |

## 只引入什么

迁移只读取上游模板的这四个身份字段，以及用 characteristics 判定平板：

- device
- product
- marketname
- characteristics（tablet / nosdcard）

不拷贝 device_faker 的代码，不产出任何回写 TOML。

## 文件

- 20261125.jsonl：911 条模板的只读投影，一行一条；字段
  key / manufacturer / brand / model / device / product / marketname /
  characteristics。由 scripts/migrate_to_specs.py 的 --export-evidence 从
  pinned dist/templates.toml 生成（sha256 校验后才写）。
- LICENSE-MIT：上游 MIT 许可原文。

## 重新生成

    uv run python scripts/migrate_to_specs.py \
        --config-toml /path/to/device_faker_config/dist/templates.toml \
        --export-evidence specs/evidence/device_faker_config/20261125.jsonl

脚本会先核验 dist/templates.toml 的 sha256，再写 JSONL；不改上游仓库。
