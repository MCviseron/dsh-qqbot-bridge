"""框架异常：分层清晰，业务侧只需认识 CommandError。"""

from __future__ import annotations


class FrameworkError(Exception):
    """框架自身错误基类。"""


class ConfigError(FrameworkError):
    """配置不可读或写入失败。"""


class TransportError(FrameworkError):
    """传输层错误（登录失败、超时等）。"""


class NotConnected(TransportError):
    """还没连上平台就尝试发送。"""


class PluginError(FrameworkError):
    """插件生命周期错误。"""


class PluginLoadError(PluginError):
    """插件无法加载。"""


class CommandError(FrameworkError):
    """命令层面的可读错误：回给用户，不算崩溃。"""
