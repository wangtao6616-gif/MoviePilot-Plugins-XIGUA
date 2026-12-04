"""创建本仓库的 V3 插件，同时将其登记到市场索引。"""

import argparse
import json
import keyword
import re
from pathlib import Path
from string import Template

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name("templates") / "plugin.py.tmpl"
DEFAULT_ICON = "https://raw.githubusercontent.com/jxxghp/MoviePilot-Plugins/main/icons/Moviepilot_A.png"


def create_plugin(root: Path, plugin_id: str, name: str, description: str, labels: str) -> Path:
    """创建独立目录并原子替换索引，保留其他插件的条目。"""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", plugin_id) or keyword.iskeyword(plugin_id):
        raise ValueError("插件 ID 需以英文字母开头，最多 128 个字母、数字或下划线，并可用作 Python 类名")
    if not all(value.strip() for value in (name, description, labels)):
        raise ValueError("展示名、简介和标签均需填写")
    directory = plugin_id.lower()
    plugin_dir = root / "plugins.v3" / directory
    index = root / "package.v3.json"
    version = "1.0.0"
    entry = {
        "name": name.strip(),
        "description": description.strip(),
        "labels": labels.strip(),
        "version": version,
        "icon": DEFAULT_ICON,
        "author": "XIGUA",
        "level": 1,
        "system_version": ">=3.0.0",
        "history": {f"v{version}": "首次发布。"},
    }
    source = Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        plugin_id=plugin_id, directory=directory, **{key: repr(value) for key, value in entry.items()}
    )

    # 同一时间只有一个创建命令可以修改索引。临时文件与索引同目录，可原子替换。
    pending = index.with_suffix(".json.tmp")
    try:
        output = pending.open("x", encoding="utf-8", newline="\n")
    except FileExistsError:
        raise ValueError(f"{pending.name} 已存在，请确认上一次创建操作已结束后重试") from None
    created_dir = False
    try:
        with output:
            catalog = json.loads(index.read_text(encoding="utf-8"))
            if not isinstance(catalog, dict):
                raise ValueError(f"{index.name} 顶层必须是 JSON 对象")
            if any(existing.lower() == directory for existing in catalog):
                raise ValueError(f"插件 ID {plugin_id} 已登记")
            catalog[plugin_id] = entry
            json.dump(catalog, output, ensure_ascii=False, indent=2)
            output.write("\n")
        plugin_dir.mkdir(parents=True, exist_ok=False)
        created_dir = True
        (plugin_dir / "__init__.py").write_text(source, encoding="utf-8")
        pending.replace(index)
    except BaseException:
        pending.unlink(missing_ok=True)
        if created_dir:
            (plugin_dir / "__init__.py").unlink(missing_ok=True)
            plugin_dir.rmdir()
        raise
    return plugin_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin_id", help="插件类名，例如 MediaReport")
    parser.add_argument("--name", required=True, help="插件市场展示名")
    parser.add_argument("--description", required=True, help="插件简介")
    parser.add_argument("--labels", default="实用工具", help="市场标签，多个标签使用英文逗号分隔")
    args = parser.parse_args()
    try:
        plugin_dir = create_plugin(ROOT, args.plugin_id, args.name, args.description, args.labels)
    except (OSError, ValueError) as error:
        parser.exit(1, f"创建失败：{error}\n")
    print(f"已创建 {plugin_dir.relative_to(ROOT)} 并登记到 package.v3.json")


if __name__ == "__main__":
    main()
