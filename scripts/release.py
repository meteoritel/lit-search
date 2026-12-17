"""校验发布 tag，构建并验收当前平台（Windows x64 / macOS arm64）便携包及 Release 附件。"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import json
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from http.client import HTTPConnection, HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source_version() -> str:
    module = ast.parse((ROOT / "src/litsearch/_version.py").read_text(encoding="utf-8"))
    for node in module.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            return str(ast.literal_eval(node.value))
    raise AssertionError("源码缺少 __version__")


ASSETS = ROOT / "src/litsearch/ui/assets"


def check_assets(contents: dict[str, bytes]) -> None:
    assert set(contents) == {path.name for path in ASSETS.iterdir() if path.is_file()}
    for name, body in contents.items():
        assert body == (ASSETS / name).read_bytes(), name
        text = body.decode("utf-8")
        external = r"""(?:\b(?:src|href)\s*=|@import|url\(|\bfrom\s+|\bimport\s*(?:\(\s*)?)\s*['"]?(?:https?:)?//"""
        assert not re.search(external, text, re.I), f"外链资源：{name}"


def check_ui(command: Path, working: Path, env: dict[str, str], version: str) -> None:
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]

    def request(path: str, token: str = "", method: str = "GET") -> bytes:
        client = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            headers = {"X-Litsearch-Token": token, "Origin": f"http://127.0.0.1:{port}"} if token else {}
            client.request(method, path, headers=headers)
            response = client.getresponse()
            assert response.status == 200, (path, response.status)
            assert response.getheader("Cache-Control") == "no-store"
            return response.read()
        finally:
            client.close()

    with subprocess.Popen([str(command), "--port", str(port), "--no-browser"], cwd=working, env=env) as process:
        try:
            deadline = time.monotonic() + 25
            while True:
                assert process.poll() is None, f"图形入口异常退出：{process.returncode}"
                try:
                    health = json.loads(request("/api/health"))
                    break
                except (OSError, HTTPException):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            assert health == {"app": "litsearch", "version": version}
            page = request("/").decode("utf-8")
            token = re.search(r'name="litsearch-token" content="([\w-]{32,})"', page)
            assert token and "{{TOKEN}}" not in page
            for path in ASSETS.iterdir():
                if path.name != "index.html":
                    assert request("/" + path.name) == path.read_bytes()
            state = json.loads(request("/api/bootstrap", token[1]))
            assert state["version"] == version and state["port"] == port
            assert state["sources"] == ["crossref", "europepmc"]
            assert json.loads(request("/api/shutdown", token[1], "POST"))["ok"]
            assert process.wait(timeout=8) == 0
        finally:
            if process.poll() is None:
                process.kill()


def portable_target() -> str:
    machine = platform.machine().lower()
    if sys.platform == "win32" and struct.calcsize("P") == 8 and machine in {"amd64", "x86_64"}:
        return "windows-x64"
    if sys.platform == "darwin" and struct.calcsize("P") == 8 and machine == "arm64":
        return "macos-arm64"
    raise SystemExit("便携包必须使用 Windows x64 或 macOS arm64 Python 构建。")


def resolve_python_license(explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise SystemExit(f"指定的 Python 许可证文件不存在：{explicit}")
        return explicit
    base = Path(sys.base_prefix)
    version_dir = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for candidate in (
        base / "LICENSE.txt",
        base / "lib" / version_dir / "LICENSE.txt",
        base / "share" / "doc" / version_dir / "LICENSE.txt",
    ):
        if candidate.is_file():
            return candidate
    raise SystemExit(
        f"找不到 Python 许可证文件（已检查 {base}）；"
        "请通过 --python-license <路径> 显式指定与当前 Python 版本对应的 LICENSE。"
    )


def create_archive(bundle: Path, staging: Path, version: str, target: str) -> Path:
    stem = f"litsearch-{version}-{target}"
    if target == "windows-x64":
        return Path(shutil.make_archive(
            str(staging / stem), "zip", root_dir=bundle.parent, base_dir=bundle.name,
        ))
    archive = staging / f"{stem}.zip"
    subprocess.run(
        ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(bundle), str(archive)],
        check=True,
    )
    return archive


def extract_archive(archive: Path, destination: Path, target: str) -> None:
    with zipfile.ZipFile(archive) as bundle:
        assert not any(Path(name).name in {".env", "config.toml", "litsearch.toml"} for name in bundle.namelist())
        if target == "windows-x64":
            bundle.extractall(destination)
            return
    destination.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ditto", "-x", "-k", str(archive), str(destination)], check=True)


def check_bundle_binaries(root: Path, target: str) -> tuple[Path, Path]:
    if target == "windows-x64":
        command = root / "litsearch.exe"
        ui = root / "litsearch-ui.exe"
        for path, subsystem in ((command, 3), (ui, 2)):
            executable = path.read_bytes()
            pe = struct.unpack_from("<I", executable, 0x3C)[0]
            assert struct.unpack_from("<H", executable, pe + 24 + 68)[0] == subsystem
        assert (root / "_internal/python312.dll").is_file()
        return command, ui

    command = root / "litsearch"
    ui = root / "litsearch-ui"
    for path in (command, ui):
        assert path.is_file() and os.access(path, os.X_OK), path
        archs = subprocess.run(["lipo", "-archs", str(path)], check=True, capture_output=True, text=True)
        assert archs.stdout.split() == ["arm64"], (path, archs.stdout)
    internal = root / "_internal"
    assert any(
        path.is_file() and (path.name.startswith("libpython3.12") or path.name == "Python")
        for path in internal.rglob("*")
    )
    binaries = [
        command,
        ui,
        *sorted(
            path for path in internal.rglob("*")
            if path.is_file() and not path.is_symlink()
            and (path.suffix in {".dylib", ".so"} or path.name == "Python")
        ),
    ]
    for binary in binaries:
        subprocess.run(["codesign", "--verify", "--strict", str(binary)], check=True)
    return command, ui


def check_portable(archive: Path, version: str, target: str) -> None:
    with tempfile.TemporaryDirectory(prefix="litsearch-portable-check-") as directory:
        temporary = Path(directory).resolve()
        extracted = temporary / "解压 测试"
        extract_archive(archive, extracted, target)
        root = extracted / "litsearch"
        command, ui = check_bundle_binaries(root, target)
        assets = root / "_internal/litsearch/ui/assets"
        check_assets({path.name: path.read_bytes() for path in assets.iterdir()})
        for relative in ("LICENSE", "PYTHON-LICENSE.txt", "PYINSTALLER-LICENSE.txt", "README.md",
                         ".env.example", "docs/usage.md", "docs/python.md"):
            assert (root / relative).is_file(), relative
        assert not (root / ".env").exists()

        working = temporary / "工作 目录"
        working.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("LITSEARCH_", "OPENALEX_", "CROSSREF_", "PYTHON"))}
        env.update(
            APPDATA=str(temporary / "appdata"),
            HOME=str(temporary / "home"),
            USERPROFILE=str(temporary / "home"),
            PATH=str(Path(os.environ["SystemRoot"]) / "System32") if target == "windows-x64" else "/usr/bin:/bin",
            PYTHONIOENCODING="cp936",
            PYTHONUTF8="0",
        )

        def run(*arguments: str, code: int = 0) -> subprocess.CompletedProcess:
            result = subprocess.run([str(command), *arguments], cwd=working, env=env,
                                    capture_output=True, text=True, encoding="utf-8", timeout=30)
            assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
            return result

        assert run("--version").stdout.strip() == f"litsearch {version}"
        assert "--source" in run("--help").stdout
        explanation = json.loads(run("海洋细菌", "--source", "crossref", "--explain").stdout)
        assert explanation["version"] == version
        assert explanation["plan"]["queries"] == ["海洋细菌"]
        assert explanation["output"]["directory"] == str(working / "output"), explanation["output"]
        assert not (working / "output").exists()
        assert "不存在的参数" in run("--不存在的参数", code=2).stderr
        assert "API key" in run("q", code=3).stderr

        config = working / "litsearch.toml"
        config.write_text('default_sources = ["crossref"]\noutput_dir = "检索结果"\n',
                          encoding="utf-8")
        explanation = json.loads(run("海洋细菌", "--explain").stdout)
        assert explanation["plan"]["sources"] == ["crossref"]
        assert explanation["output"]["directory"] == str(working / "检索结果"), explanation["output"]
        assert explanation["output"]["origin"] == str(config), explanation["output"]
        assert not (working / "检索结果").exists()
        check_ui(ui, working, env, version)
    print(f"Extracted {target} portable checks passed.", flush=True)


def build_release(python_license: Path | None = None) -> None:
    target = portable_target()
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("便携包使用 Python 3.12 构建；请通过 uv run --python 3.12 执行。")
    license_path = resolve_python_license(python_license)

    version = source_version()
    distributions = [ROOT / "dist" / f"litsearch-{version}{suffix}"
                     for suffix in ("-py3-none-any.whl", ".tar.gz")]
    for distribution in distributions:
        if not distribution.is_file():
            raise SystemExit(f"缺少 {distribution.name}；请先运行 scripts/check.py。")
    with zipfile.ZipFile(distributions[0]) as wheel:
        for path in (ROOT / "src/litsearch").rglob("*"):
            if path.is_file() and path.suffix in {".py", ".html", ".js", ".css", ".svg"}:
                relative = path.relative_to(ROOT / "src").as_posix()
                if relative not in wheel.namelist() or wheel.read(relative) != path.read_bytes():
                    raise SystemExit(f"wheel 与当前源码不一致：{relative}，请先运行 scripts/check.py。")

    with tempfile.TemporaryDirectory(prefix="litsearch-release-") as directory:
        temporary = Path(directory).resolve()
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
            "--distpath", str(temporary / "dist"), "--workpath", str(temporary / "build"),
            str(ROOT / "scripts/portable.spec"),
        ], cwd=ROOT, check=True)
        bundle = temporary / "dist/litsearch"
        for relative in ("README.md", "LICENSE", ".env.example", "docs/usage.md", "docs/python.md"):
            destination = bundle / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        shutil.copyfile(license_path, bundle / "PYTHON-LICENSE.txt")
        pyinstaller_license = next(
            path for path in importlib.metadata.files("pyinstaller")
            if str(path).endswith("/licenses/COPYING.txt")
        )
        shutil.copyfile(pyinstaller_license.locate(), bundle / "PYINSTALLER-LICENSE.txt")

        staging = temporary / "release"
        staging.mkdir()
        archive = create_archive(bundle, staging, version, target)
        check_portable(archive, version, target)
        for distribution in distributions:
            shutil.copyfile(distribution, staging / distribution.name)

        output = ROOT / "dist/release"
        if not output.resolve().is_relative_to(ROOT):
            raise SystemExit("Release 输出目录必须位于当前仓库内。")
        if output.exists():
            shutil.rmtree(output)
        shutil.copytree(staging, output)
    print(f"Release artifacts: {output}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    tag = commands.add_parser("check-tag", help="检查 tag 与源码版本一致，不构建产物")
    tag.add_argument("tag")
    build = commands.add_parser("build", help="构建并验收当前平台便携 ZIP 和 Release 附件")
    build.add_argument("--python-license", type=Path, help="显式指定随包附入的 PYTHON-LICENSE.txt 源文件")
    args = parser.parse_args()
    if args.command == "check-tag":
        expected = f"v{source_version()}"
        if args.tag != expected:
            parser.error(f"tag 必须为 {expected}，实际为 {args.tag!r}")
        print(f"Release tag verified: {expected}")
    else:
        build_release(args.python_license)


if __name__ == "__main__":
    main()
