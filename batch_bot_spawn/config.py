import json
import os
from typing import Any, Dict

from mcdreforged.api.all import PluginServerInterface


class ConfigManager:
    """管理插件配置的加载和保存"""

    DEFAULTS = {
        'prefix': '',
        'suffix': '',
        'limit': 10,
        'def_num': 10,
        'interval': 0.05,
        'verify': True,
        'verify_delay': 2.0,
    }

    def __init__(self, server: PluginServerInterface):
        self.server = server
        # 使用 MCDR 提供的插件数据目录
        self.config_file = os.path.join(server.get_data_folder(), 'config.json')
        # 默认值
        self.prefix: str = ''
        self.suffix: str = ''
        self.limit: int = 10
        self.def_num: int = 10
        self.interval: float = 0.05
        self.verify: bool = True
        self.verify_delay: float = 2.0
        self._load()

    # ---- 类型安全读取辅助 ----

    @staticmethod
    def _as_str(data: Dict[str, Any], key: str, default: str) -> str:
        value = data.get(key, default)
        return value if isinstance(value, str) else default

    @staticmethod
    def _as_int(data: Dict[str, Any], key: str, default: int, minimum: int) -> int:
        value = data.get(key, default)
        if isinstance(value, bool):
            return default
        try:
            return max(minimum, int(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_float(data: Dict[str, Any], key: str, default: float, minimum: float) -> float:
        value = data.get(key, default)
        if isinstance(value, bool):
            return default
        try:
            return max(minimum, float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_bool(data: Dict[str, Any], key: str, default: bool) -> bool:
        value = data.get(key, default)
        return value if isinstance(value, bool) else default

    # ---- 加载 / 保存 ----

    def reload(self):
        """从磁盘重新加载配置（插件热重载时使用）"""
        self._load()

    def _load(self):
        """从文件加载配置，若不存在或格式错误则使用默认值"""
        data: Dict[str, Any] = {}
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception as e:
                self.server.logger.warning('加载配置失败: {}，使用默认值'.format(e))
            if not isinstance(data, dict):
                self.server.logger.warning('配置文件格式错误，使用默认值')
                data = {}
        else:
            self.server.logger.info('配置文件不存在，使用默认值')

        self.prefix = self._as_str(data, 'prefix', self.DEFAULTS['prefix'])
        self.suffix = self._as_str(data, 'suffix', self.DEFAULTS['suffix'])
        self.limit = self._as_int(data, 'limit', self.DEFAULTS['limit'], 1)
        self.def_num = min(self._as_int(data, 'def_num', self.DEFAULTS['def_num'], 1), self.limit)
        self.interval = self._as_float(data, 'interval', self.DEFAULTS['interval'], 0.0)
        self.verify = self._as_bool(data, 'verify', self.DEFAULTS['verify'])
        self.verify_delay = self._as_float(data, 'verify_delay', self.DEFAULTS['verify_delay'], 0.0)

    def save(self):
        """保存当前配置到文件"""
        try:
            os.makedirs(os.path.dirname(self.config_file), exist_ok=True)
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump({
                    'prefix': self.prefix,
                    'suffix': self.suffix,
                    'limit': self.limit,
                    'def_num': self.def_num,
                    'interval': self.interval,
                    'verify': self.verify,
                    'verify_delay': self.verify_delay,
                }, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.server.logger.error('保存配置失败: {}'.format(e))

    # ---- 属性修改方法 ----

    def set_prefix(self, prefix: str):
        self.prefix = prefix
        self.save()
        self.server.logger.info('前缀已设置为 "{}"'.format(prefix))

    def set_suffix(self, suffix: str):
        self.suffix = suffix
        self.save()
        self.server.logger.info('后缀已设置为 "{}"'.format(suffix))

    def clear_prefix_suffix(self):
        self.prefix = ''
        self.suffix = ''
        self.save()
        self.server.logger.info('前缀和后缀已清除')

    def set_limit(self, limit: int):
        if limit < 1:
            raise ValueError('最大数量必须 ≥ 1')
        self.limit = limit
        if self.def_num > limit:
            self.def_num = limit
        self.save()
        self.server.logger.info('最大数量已设置为 {}'.format(limit))

    def set_def_num(self, num: int):
        if num < 1:
            raise ValueError('默认数量必须 ≥ 1')
        if num > self.limit:
            raise ValueError('默认数量不能超过最大数量 ({})'.format(self.limit))
        self.def_num = num
        self.save()
        self.server.logger.info('默认数量已设置为 {}'.format(num))
