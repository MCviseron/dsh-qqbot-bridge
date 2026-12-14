"""fap framework — QQ 机器人框架核心（GUI 与非 GUI 共用）。

框架只提供机制，业务全在插件里：

    from framework import FapApp, Plugin, PluginContext
    from framework.transport import QQTransport

    app = FapApp(root, transport=QQTransport(app.config))
    app.load_plugins()        # 发现并装配插件
    app.run()                 # 连接平台并进入事件循环

约定：
* 命令一律走 CommandTable（表驱动，不写 if/elif 森林）；
* 事件一律走 EventBus（插件之间不直接 import）；
* 插件只通过 PluginContext 拿能力（日志、存储、命令、事件、定时器、设置声明、权限声明、控制台页面）；
* 框架不认识任何业务概念：主人、机器人昵称、静默时段都由插件声明；
* 配置按插件命名空间隔离：config.json 的 plugins.<id> 段。
"""

from framework.app import FapApp
from framework.commands import Command, CommandContext, CommandTable
from framework.config import Config
from framework.errors import (
    CommandError,
    ConfigError,
    FrameworkError,
    NotConnected,
    PluginError,
    PluginLoadError,
    TransportError,
)
from framework.events import EventBus
from framework.metrics import Metrics
from framework.permissions import PermissionRegistry
from framework.plugin import Manifest, Plugin, PluginContext, PluginManager
from framework.scheduler import Scheduler
from framework.settings import SettingSpec, SettingsRegistry
from framework.storage import JsonlStore, JsonStore
from framework.transport import NullTransport, QQTransport, Transport
from framework.types import Attachment, Message, Outgoing, Sender, Target

__version__ = "0.1.0"

__all__ = [
    "FapApp",
    "Command",
    "CommandContext",
    "CommandTable",
    "Config",
    "EventBus",
    "Metrics",
    "PermissionRegistry",
    "Plugin",
    "PluginContext",
    "PluginManager",
    "Manifest",
    "Scheduler",
    "SettingSpec",
    "SettingsRegistry",
    "JsonStore",
    "JsonlStore",
    "Transport",
    "NullTransport",
    "QQTransport",
    "Attachment",
    "Message",
    "Outgoing",
    "Sender",
    "Target",
    "CommandError",
    "ConfigError",
    "FrameworkError",
    "NotConnected",
    "PluginError",
    "PluginLoadError",
    "TransportError",
    "__version__",
]
