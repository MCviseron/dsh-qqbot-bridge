"""兼容垫片：早期版本把控制台叫 Panel，实现已迁到 console.Console。"""

from framework.gui.console import Console

Panel = Console

__all__ = ["Panel", "Console"]
