"""Windows x64 双入口共用一个 onedir 运行时。"""

from pathlib import Path

src = Path(SPECPATH).parent / "src"
package = src / "litsearch"
assets = package / "ui" / "assets"

cli = Analysis([str(package / "__main__.py")], pathex=[str(src)])
ui = Analysis([str(package / "ui" / "__main__.py")], pathex=[str(src)],
              datas=[(str(assets), "litsearch/ui/assets")])
console = EXE(PYZ(cli.pure), cli.scripts, exclude_binaries=True,
              name="litsearch", console=True, upx=False)
desktop = EXE(PYZ(ui.pure), ui.scripts, exclude_binaries=True,
              name="litsearch-ui", console=False, upx=False)

bundle = COLLECT(console, desktop, cli.binaries, cli.datas, ui.binaries, ui.datas,
                 name="litsearch", upx=False)
