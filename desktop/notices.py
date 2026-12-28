"""收集实际构建环境随包附带的许可文本。"""
from importlib import metadata
from pathlib import Path
import platform
import sys


def main():
    entries = [
        "# RallyDS 1.0.0\n",
        "项目遵循随附的 LICENSE。下列第三方组件保留各自授权。"
        "Windows 桌面界面使用系统提供的 .NET Framework 和 WPF。\n",
        "## Python " + platform.python_version() + "\n",
        (Path(sys.base_prefix)/"LICENSE.txt").read_text("utf-8",errors="replace"),
    ]
    for name in ("pydualsense","hidapi","hidapi-usb","numpy","soundcard","cffi",
                 "pycparser","pyinstaller","setuptools","packaging"):
        dist=metadata.distribution(name)
        entries.append(f"\n## {name} {dist.version}\n")
        for item in dist.files:
            if (".dist-info/" in str(item) and any(word in item.name.casefold()
                    for word in ("license","copying","notice"))):
                entries.append("\n### "+str(item)+"\n")
                entries.append(item.locate().read_text("utf-8",errors="replace"))
    Path(sys.argv[1]).write_text("\n".join(entries),encoding="utf-8",newline="\n")


if __name__=="__main__":
    main()
