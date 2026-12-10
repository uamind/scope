#!/usr/bin/env python3
"""把 PyInstaller 桌面产物打成 `scope-<version>-<os>-<arch>.zip` 并生成 sha256。

只做「归档 + 摘要」，不做构建：构建仍由仓库现有的三条路径负责
（`build.sh` / `build.ps1` / `kunkun.spec`，见 .github/workflows/desktop-release.yml）。
抽成脚本是为了让 CI 与本地用同一套命名口径，且不必在 workflow 里写
bash / PowerShell 两套 zip 逻辑（Windows runner 的 bash 没有 `zip` 命令）。

产物命名（与 Android 侧的 `SCOPE-Scanner-<version>-arm64-v8a.apk` 并列）：

    scope-<version>-<os>-<arch>.zip
    scope-<version>-<os>-<arch>.zip.sha256   # sha256sum 兼容：`<hash>  <文件名>`

zip 内是「平铺」的：
    scope | scope.exe         PyInstaller onefile 产物（kunkun.spec / build.ps1 的 name）
    README.md                 存在才带
    THIRD_PARTY_NOTICES.md    存在才带（nodriver 为 AGPL-3.0，随二进制分发需带披露）

用法::

    uv run python scripts/package_desktop_release.py \
        --version 3.0.0 --os linux --arch x64 --dist dist --out release-assets
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from pathlib import Path

#: os 段只接受这三个值：与 workflow 的矩阵键一致（ubuntu 构建产出 os=linux）。
ALLOWED_OS = ("linux", "macos", "windows")

#: zip 里除主程序外尽量带上的说明文件（缺失不报错）。
SUPPLEMENTARY_FILES = ("README.md", "THIRD_PARTY_NOTICES.md")

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def _entry_name(platform_os: str) -> str:
    """PyInstaller onefile 主程序名：Windows 带 .exe，其余不带。"""
    return "scope.exe" if platform_os == "windows" else "scope"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_archive(
    *,
    version: str,
    platform_os: str,
    arch: str,
    dist_dir: Path,
    out_dir: Path,
    entry: Path | None = None,
) -> tuple[Path, Path]:
    """打包并写 sha256，返回 (zip 路径, sha256 文件路径)。"""
    if not VERSION_RE.match(version):
        raise SystemExit(f"版本号必须是 major.minor.patch，实际 {version!r}")
    if platform_os not in ALLOWED_OS:
        raise SystemExit(f"--os 只接受 {ALLOWED_OS}，实际 {platform_os!r}")

    entry_path = entry if entry is not None else dist_dir / _entry_name(platform_os)
    if not entry_path.is_file():
        raise SystemExit(f"找不到打包产物 {entry_path}（先跑 build.sh / build.ps1 / pyinstaller kunkun.spec）")
    if entry_path.stat().st_size == 0:
        raise SystemExit(f"打包产物是空文件：{entry_path}")

    members: list[tuple[Path, str]] = [(entry_path, entry_path.name)]
    project_root = Path(__file__).resolve().parent.parent
    for name in SUPPLEMENTARY_FILES:
        candidate = project_root / name
        if candidate.is_file():
            members.append((candidate, name))

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"scope-{version}-{platform_os}-{arch}"
    zip_path = out_dir / f"{stem}.zip"
    # write() 会把 st_mode 写进 external_attr：Linux/macOS 解压后主程序仍可执行。
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source, arcname in members:
            archive.write(source, arcname=arcname)

    sha_path = out_dir / f"{stem}.zip.sha256"
    sha_path.write_text(f"{_sha256(zip_path)}  {zip_path.name}\n", encoding="utf-8")
    return zip_path, sha_path


def _force_utf8_stdio() -> None:
    """Windows runner 的 stdout 是 cp1252，打印中文会 UnicodeEncodeError 直接失败。

    CI 里另有 PYTHONIOENCODING=utf-8 兜底；这里再 reconfigure 一次，
    保证本地在 GBK/cp1252 控制台上手跑也不会炸。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="打包 SCOPE 桌面端发行 zip 并生成 sha256")
    parser.add_argument("--version", required=True, help="major.minor.patch（tag vX.Y.Z 或 pyproject 的 app_version）")
    parser.add_argument("--os", required=True, dest="platform_os", choices=ALLOWED_OS)
    parser.add_argument("--arch", required=True, help="x64 / arm64（workflow 传 runner.arch 小写）")
    parser.add_argument("--dist", default="dist", help="PyInstaller 输出目录（默认 dist）")
    parser.add_argument("--out", default="release-assets", help="zip 输出目录（默认 release-assets）")
    parser.add_argument("--entry", default=None, help="显式指定主程序路径（默认 <dist>/scope[.exe]）")
    args = parser.parse_args(argv)

    zip_path, sha_path = build_archive(
        version=args.version,
        platform_os=args.platform_os,
        arch=args.arch,
        dist_dir=Path(args.dist),
        out_dir=Path(args.out),
        entry=Path(args.entry) if args.entry else None,
    )

    for path in (zip_path, sha_path):
        print(f"{path}  {path.stat().st_size} 字节")
    print(f"sha256 {sha_path.read_text(encoding='utf-8').split()[0]}")
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            print(f"  {info.filename}  {info.file_size} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main())
