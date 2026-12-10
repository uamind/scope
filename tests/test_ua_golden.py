"""UA 对拍夹具（android/app/src/test/resources/ua-golden.json）的生成契约测试。

夹具是 Python build_ua() ←→ Kotlin UaComposer 的唯一真值，所以这里守四件事：

1. **不过期**：磁盘上的夹具必须与重算结果逐字节一致（--check），手改或数据漂移都会被
   打回；配套 README 见 android/app/src/test/resources/README.md。
2. **可复现**：同输入连跑两次逐字节相同，且与仓库里的文件一致。
3. **可回放**：每条向量都能用「随包快照 + 向量里的 session」重建出同一条 UA——这正是
   Kotlin 单测的消费方式，随机源随便给一个也不会影响结果。
4. **会拒绝**：随包快照与 specs/ 漂移时必须报错，而不是悄悄生成一份对不上的夹具。
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from libs import ua_builder

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "android/app/src/test/resources/ua-golden.json"
GENERATOR = ROOT / "tools/gen_ua_golden.py"
SEED_DIR = ROOT / "android/app/src/main/assets/spec-seed"
SEED_MANIFEST = SEED_DIR / "manifest.seed.json"

#: 每个壳必须出现的固定文法标记（漏掉说明模板槽位或常量丢了）
MARKERS: dict[str, tuple[str, ...]] = {
    "browser.android": ("AppleWebKit/537.36", "Mobile Safari/537.36"),
    "webview.android": ("; wv)", "Version/4.0 Chrome/"),
    "wechat.android": (
        "XWEB/",
        "MMWEBSDK/",
        "MMWEBID/",
        "REV/",
        "MicroMessenger/",
        "WeChat/arm64",
        "NetType/",
        "ABI/arm64",
    ),
    "qq.android": (
        "V1_AND_SQ_",
        "TBS/",
        "QQ/",
        "AppId/",
        "Pixel/",
        "StatusBarHeight/",
        "GlobalDensityScale/",
    ),
    "soul.android": ("SoulApp/", "MQQBrowser/", "TBS/"),
}


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module")
def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def snapshot() -> dict:
    """从随包快照解析机型 / 壳 / 版本池，与 Kotlin 单测同源（不读 specs/）。"""
    manifest = json.loads(SEED_MANIFEST.read_text(encoding="utf-8"))
    models: dict[str, dict] = {}
    shells: dict[str, dict] = {}
    pools: dict[str, list[dict]] = {}
    for entry in manifest["files"]:
        path = SEED_DIR / entry["path"]
        kind = entry.get("kind")
        if kind == "models" and entry.get("platform") == "android":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    record = json.loads(line)
                    models[record["id"]] = record
        elif kind == "shells":
            document = json.loads(path.read_text(encoding="utf-8"))
            for shell in ua_builder.iter_shells(document):
                shells[shell["id"]] = shell
        elif kind == "versions":
            document = json.loads(path.read_text(encoding="utf-8"))
            pools[entry["app"]] = document["android"]["pool"]
    assert models and shells and pools
    return {"manifest": manifest, "models": models, "shells": shells, "pools": pools}


def test_fixture_matches_generator_output() -> None:
    result = _run("--check", "--quiet")
    assert result.returncode == 0, result.stdout + result.stderr


def test_generator_is_byte_reproducible(tmp_path: Path) -> None:
    first = tmp_path / "ua-golden.1.json"
    second = tmp_path / "ua-golden.2.json"
    for target in (first, second):
        result = _run("--out", str(target), "--quiet")
        assert result.returncode == 0, result.stdout + result.stderr
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes() == FIXTURE.read_bytes()


def test_small_count_allocates_full_coverage(tmp_path: Path) -> None:
    target = tmp_path / "ua-golden.small.json"
    result = _run("--count", "20", "--out", str(target), "--quiet")
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["count"] == len(document["vectors"]) == 20
    counts: dict[str, int] = {}
    for vector in document["vectors"]:
        counts[vector["shell_id"]] = counts.get(vector["shell_id"], 0) + 1
    assert set(counts) == set(MARKERS), "5 个 Android 壳都必须出现"
    assert set(counts.values()) == {4}, "20 条按权重均分给 5 个壳"
    assert document["shell_quotas"] == dict(sorted(counts.items()))


def test_fixture_shape(fixture: dict) -> None:
    assert fixture["schema_version"] == 1
    assert fixture["generator"] == "tools/gen_ua_golden.py"
    assert fixture["count"] == 200
    assert len(fixture["vectors"]) == 200
    required = {
        "index",
        "model_id",
        "variant_index",
        "shell_id",
        "version_key",
        "net_type",
        "session",
        "ua",
        "data_version",
    }
    for vector in fixture["vectors"]:
        assert required <= set(vector), vector["index"]
        assert isinstance(vector["variant_index"], int)
        assert vector["shell_id"] in MARKERS
        assert vector["net_type"] in {"wifi", "4g", "5g", "3g", "2g"}
        assert vector["ua"].strip() == vector["ua"]
        assert "\n" not in vector["ua"]
        for key, value in vector["session"].items():
            assert isinstance(key, str) and isinstance(value, str) and value
    assert [vector["index"] for vector in fixture["vectors"]] == list(range(200))
    keys = {
        (
            vector["shell_id"],
            vector["model_id"],
            vector["variant_index"],
            vector["version_key"],
            vector["net_type"],
        )
        for vector in fixture["vectors"]
    }
    assert len(keys) == 200, "向量 (壳, 机型, 变体, 版本, 网络) 必须唯一"


def test_data_version_follows_snapshot(fixture: dict, snapshot: dict) -> None:
    version = snapshot["manifest"]["data_version"]
    assert fixture["data_version"] == version
    assert {vector["data_version"] for vector in fixture["vectors"]} == {version}
    assert (
        fixture["snapshot"]["manifest"]
        == "android/app/src/main/assets/spec-seed/manifest.seed.json"
    )
    assert (
        fixture["snapshot"]["sha256"]
        == hashlib.sha256(SEED_MANIFEST.read_bytes()).hexdigest()
    )


def test_every_vector_replays_from_snapshot(fixture: dict, snapshot: dict) -> None:
    for vector in fixture["vectors"]:
        model = snapshot["models"][vector["model_id"]]
        shell = snapshot["shells"][vector["shell_id"]]
        entries = [
            entry
            for entry in snapshot["pools"][shell["app"]]
            if entry["ver"] == vector["version_key"]
        ]
        assert entries, f'{vector["index"]}: version_key={vector["version_key"]} 不在版本池里'
        rendered = ua_builder.build_ua(
            model,
            vector["variant_index"],
            shell,
            entries[0],
            vector["net_type"],
            # 随机源随便给：session 已钉住 variant_id / REV / MMWEBID / Soul 段
            random.Random(f'replay-{vector["index"]}'),
            session=vector["session"],
        )
        assert rendered == vector["ua"], (
            f'{vector["index"]} {vector["shell_id"]} {vector["model_id"]} '
            f'variant={vector["variant_index"]} version={vector["version_key"]}'
        )


def test_ua_structure_markers(fixture: dict) -> None:
    for vector in fixture["vectors"]:
        assert vector["ua"].startswith("Mozilla/5.0 ")
        assert "  " not in vector["ua"], f'{vector["index"]}: UA 里有连续空格'
        for token in MARKERS[vector["shell_id"]]:
            assert token in vector["ua"], f'{vector["index"]}: 缺 {token}'


def test_generator_rejects_snapshot_drift(tmp_path: Path) -> None:
    drifted = tmp_path / "spec-seed"
    shutil.copytree(SEED_DIR, drifted)
    shell_path = drifted / "shells" / "wechat.json"
    drifted_text = shell_path.read_text(encoding="utf-8") + "\n"
    shell_path.write_text(drifted_text, encoding="utf-8")
    result = _run(
        "--manifest",
        str(drifted / "manifest.seed.json"),
        "--out",
        str(tmp_path / "ua-golden.json"),
        "--quiet",
    )
    assert result.returncode == 1
    assert "随包快照与 specs 不一致" in result.stderr
