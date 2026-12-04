#!/usr/bin/env python3
"""校验插件市场索引与插件源码的版本一致性。

用法：

    python scripts/check_versions.py

检查内容：

- 索引条目是否有对应的插件目录与 ``__init__.py``，V3 源码是否均已登记；
- 索引 ``version`` 与插件类 ``plugin_version`` 是否一致；
- ``history`` 首项是否为当前版本，且整体按语义版本从新到旧排列；
- ``icon`` 是否为 HTTP(S) 地址，或确实存在于 ``icons/`` 目录。
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_DIR = ROOT / "icons"
# 索引文件 -> (插件目录, 代际)
INDEX_LAYOUTS = {
    "package.v3.json": "plugins.v3",
    "package.v2.json": "plugins.v2",
    "package.json": "plugins",
}
VERSION_PATTERN = re.compile(r"^v?(\d+(?:\.\d+)*)$")


def parse_version(value: object) -> tuple[int, ...] | None:
    """把 ``2.3``、``v2.3.1`` 这类版本号解析为整数元组。"""
    match = VERSION_PATTERN.match(str(value or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def normalized(version: tuple[int, ...], width: int = 4) -> tuple[int, ...]:
    """补齐版本段，避免 ``2.0`` 与 ``2.0.0`` 被判定为不同版本。"""
    return version + (0,) * max(0, width - len(version))


def read_plugin_version(init_file: Path, plugin_id: str) -> str | None:
    """从插件主类的类级属性中读取 ``plugin_version`` 字面量。"""
    tree = ast.parse(init_file.read_text(encoding="utf-8"), filename=str(init_file))
    for class_node in tree.body:
        if not isinstance(class_node, ast.ClassDef) or class_node.name != plugin_id:
            continue
        for node in class_node.body:
            if not isinstance(node, ast.Assign):
                continue
            targets = [target for target in node.targets if isinstance(target, ast.Name)]
            if not any(target.id == "plugin_version" for target in targets):
                continue
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    return None


def check_history(plugin_id: str, version: str, history: object) -> list[str]:
    """校验 ``history`` 的首项与倒序排列。"""
    if not isinstance(history, dict) or not history:
        return [f"{plugin_id}: history 不能为空"]
    errors: list[str] = []
    versions = list(history)
    parsed = [parse_version(item) for item in versions]
    if any(item is None for item in parsed):
        return [f"{plugin_id}: history 含非法版本号 {versions}"]
    current = parse_version(version)
    if current is None or normalized(parsed[0]) != normalized(current):  # type: ignore[arg-type]
        errors.append(f"{plugin_id}: history 首项 {versions[0]} 必须与 version {version} 一致")
    ordering = [normalized(item) for item in parsed]  # type: ignore[arg-type]
    if ordering != sorted(ordering, reverse=True):
        errors.append(f"{plugin_id}: history 必须按版本从新到旧排列")
    return errors


def check_icon(plugin_id: str, icon: object) -> list[str]:
    """校验图标：允许完整 HTTP(S) 地址，或 ``icons/`` 下的文件名。"""
    if not isinstance(icon, str) or not icon.strip():
        return [f"{plugin_id}: 缺少 icon"]
    if icon.lower().startswith(("http://", "https://")):
        return []
    if not (ICON_DIR / icon).is_file():
        return [f"{plugin_id}: 图标文件不存在 icons/{icon}"]
    return []


def check_index(index_file: Path, plugin_dir_name: str) -> list[str]:
    """校验单个索引文件内的全部插件条目。"""
    errors: list[str] = []
    try:
        payload = json.loads(index_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return [f"{index_file.name}: JSON 解析失败：{error}"]
    if not isinstance(payload, dict):
        return [f"{index_file.name}: 顶层必须是 JSON 对象"]

    plugin_root = ROOT / plugin_dir_name
    directories = set()
    for plugin_id, metadata in payload.items():
        directory = plugin_id.lower()
        if directory in directories:
            errors.append(f"{index_file.name}: {plugin_id} 与其他条目共用目录 {directory}")
        directories.add(directory)
        if not isinstance(metadata, dict):
            errors.append(f"{index_file.name}: {plugin_id} 的条目必须是对象")
            continue
        init_file = plugin_root / directory / "__init__.py"
        if not init_file.is_file():
            errors.append(
                f"{index_file.name}: {plugin_id} 缺少目录 "
                f"{plugin_dir_name}/{plugin_id.lower()}/__init__.py"
            )
            continue
        try:
            declared = read_plugin_version(init_file, plugin_id)
        except SyntaxError as error:
            errors.append(f"{plugin_id}: __init__.py 第 {error.lineno} 行有语法错误")
            continue
        version = str(metadata.get("version", ""))
        if declared is None:
            errors.append(f"{plugin_id}: 未找到同名插件类或该类未声明 plugin_version")
        elif declared != version:
            errors.append(f"{plugin_id}: 索引 version={version} 与 plugin_version={declared} 不一致")
        if parse_version(version) is None:
            errors.append(f"{plugin_id}: version 不是合法版本号：{version!r}")
        else:
            errors.extend(check_history(plugin_id, version, metadata.get("history")))
        errors.extend(check_icon(plugin_id, metadata.get("icon")))
    if plugin_dir_name == "plugins.v3":
        for init_file in sorted(plugin_root.glob("*/__init__.py")):
            if init_file.parent.name not in directories:
                errors.append(f"{index_file.name}: 未登记源码目录 {init_file.parent.relative_to(ROOT)}")
    return errors


def main() -> int:
    """校验所有存在的索引文件并输出结果。"""
    errors: list[str] = []
    total = 0
    for index_name, plugin_dir_name in INDEX_LAYOUTS.items():
        index_file = ROOT / index_name
        if not index_file.is_file():
            if index_name == "package.v3.json" and (ROOT / plugin_dir_name).is_dir():
                errors.append(f"缺少 V3 市场索引 {index_name}")
            continue
        try:
            payload = json.loads(index_file.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                total += len(payload)
        except json.JSONDecodeError:
            pass
        errors.extend(check_index(index_file, plugin_dir_name))

    if errors:
        print("插件市场索引校验失败：")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"插件市场索引校验通过，共 {total} 个插件条目。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
