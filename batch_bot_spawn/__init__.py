import re
import threading
import time
from typing import List, Optional, Set

from batch_bot_spawn.config import ConfigManager
from mcdreforged.api.all import *

MAX_BOT_NAME_LENGTH = 16
USERNAME_PATTERN = re.compile(r'^[A-Za-z0-9_]{1,16}$')


def _is_valid_username(name: str) -> bool:
    return bool(USERNAME_PATTERN.fullmatch(name))


class BotManager:

    def __init__(self, server: PluginServerInterface):
        self.server = server
        self.config = ConfigManager(server)
        # 串行化批量操作，避免并发指令互相干扰
        self._operation_lock = threading.Lock()
        # 在线玩家缓存（通过 MCDR 事件维护，用于 minecraft_data_api 不可用时的回退）
        self._online_players: Set[str] = set()
        server.register_event_listener(MCDRPluginEvents.PLAYER_JOINED, self._on_player_joined)
        server.register_event_listener(MCDRPluginEvents.PLAYER_LEFT, self._on_player_left)
        server.register_event_listener(MCDRPluginEvents.SERVER_STOP, self._on_server_stop)

    # ---- 事件监听 ----

    def _on_player_joined(self, server, player: str, *args):
        if player:
            self._online_players.add(player)

    def _on_player_left(self, server, player: str, *args):
        if player:
            self._online_players.discard(player)

    def _on_server_stop(self, server, *args):
        self._online_players.clear()

    # ---- 工具方法 ----

    def get_bot_name(self, index: int, name: Optional[str] = None) -> str:
        if name:
            return f'{self.config.prefix}{name}{index}{self.config.suffix}'
        return f'{self.config.prefix}{index}{self.config.suffix}'

    def get_online_player_list(self) -> List[str]:
        """
        获取当前在线玩家/假人列表。
        优先使用 minecraft_data_api 查询 /list，失败时回退到 MCDR 事件缓存。
        """
        try:
            data_api = self.server.get_plugin_instance('minecraft_data_api')
            if data_api is not None:
                result = data_api.get_server_player_list(timeout=3.0)
                # 返回 (当前人数, 上限, 玩家名列表)，查询失败时可能为 None
                if result is not None and len(result) >= 3:
                    names = result[2]
                    if isinstance(names, (list, tuple, set)):
                        player_list = [str(name) for name in names]
                        self._online_players = set(player_list)
                        return player_list
        except Exception as e:
            self.server.logger.warning('获取在线玩家列表失败，使用事件缓存: {}'.format(e))
        return list(self._online_players)

    def validate_bot_name(self, bot_name: str) -> Optional[str]:
        """校验假人名称，合法返回 None，否则返回错误信息"""
        if len(bot_name) > MAX_BOT_NAME_LENGTH:
            return self.server.tr('error.name_too_long', bot_name, len(bot_name), MAX_BOT_NAME_LENGTH)
        if not _is_valid_username(bot_name):
            return self.server.tr('error.name_illegal', bot_name)
        return None

    def _execute_commands(self, commands: List[str]):
        """按配置间隔逐条发送命令，避免瞬间刷爆服务器命令队列"""
        interval = max(0.0, self.config.interval)
        for command in commands:
            self.server.execute(command)
            if interval > 0:
                time.sleep(interval)

    def _build_name_pattern(self, name: Optional[str] = None) -> re.Pattern:
        prefix = re.escape(self.config.prefix)
        suffix = re.escape(self.config.suffix)
        middle = (re.escape(name) if name else '') + r'(?P<idx>\d+)'
        return re.compile('^{}{}{}$'.format(prefix, middle, suffix))

    def _check_range(self, source: CommandSource, start: int, end: int) -> bool:
        server = source.get_server()
        if start < 1 or end < 1:
            source.reply(server.tr('error.invalid_start'))
            return False
        if end < start:
            source.reply(server.tr('error.invalid_range'))
            return False
        return True

    def _check_limit(self, source: CommandSource, start: int, end: int) -> bool:
        count = end - start + 1
        if count > self.config.limit:
            source.reply(source.get_server().tr('error.exceed_limit', self.config.limit, count))
            return False
        return True

    # ---- 批量操作 ----

    @new_thread('batch_bot_spawn')
    def spawn_bots(self, source: CommandSource, start: int, end: int, name: Optional[str] = None):
        with self._operation_lock:
            server = self.server
            player = source.player
            if not player:
                source.reply(server.tr('spawn.player_only'))
                return
            if not self._check_range(source, start, end):
                return
            if not self._check_limit(source, start, end):
                return

            online = {p.lower() for p in self.get_online_player_list()}
            commands: List[str] = []
            spawned_names: List[str] = []
            skipped = 0
            invalid_names: List[str] = []

            for i in range(start, end + 1):
                bot_name = self.get_bot_name(i, name)
                error = self.validate_bot_name(bot_name)
                if error is not None:
                    invalid_names.append(bot_name)
                    continue
                if bot_name.lower() in online:
                    skipped += 1
                    continue
                commands.append(f'/execute at {player} run player {bot_name} spawn in survival')
                spawned_names.append(bot_name)

            if invalid_names:
                source.reply(server.tr('error.invalid_name_list', ', '.join(invalid_names[:3]), len(invalid_names)))

            sent = len(commands)
            self._execute_commands(commands)

            verified = 0
            if sent > 0 and self.config.verify:
                time.sleep(self.config.verify_delay)
                online_after = {p.lower() for p in self.get_online_player_list()}
                verified = sum(1 for bot_name in spawned_names if bot_name.lower() in online_after)

            if sent == 0:
                if skipped > 0:
                    source.reply(server.tr('spawn.all_skipped', skipped))
            else:
                if skipped > 0:
                    source.reply(server.tr('spawn.result_skipped', sent, skipped))
                else:
                    source.reply(server.tr('spawn.result', sent))
                if self.config.verify:
                    source.reply(server.tr('spawn.verify_result', verified, sent))

    def _batch_command_action(self, source: CommandSource, start: int, end: int, name: Optional[str], action: str):
        """drop / kill 的公共逻辑：只对在线假人发送指令"""
        with self._operation_lock:
            if not self._check_range(source, start, end):
                return
            if not self._check_limit(source, start, end):
                return

            online = {p.lower() for p in self.get_online_player_list()}
            command_template = '/player {name} dropStack all' if action == 'drop' else '/player {name} kill'
            commands: List[str] = []
            skipped = 0
            invalid_names: List[str] = []

            for i in range(start, end + 1):
                bot_name = self.get_bot_name(i, name)
                error = self.validate_bot_name(bot_name)
                if error is not None:
                    invalid_names.append(bot_name)
                    continue
                if bot_name.lower() not in online:
                    skipped += 1
                    continue
                commands.append(command_template.format(name=bot_name))

            if invalid_names:
                source.reply(source.get_server().tr('error.invalid_name_list', ', '.join(invalid_names[:3]), len(invalid_names)))

            sent = len(commands)
            self._execute_commands(commands)

            if sent == 0:
                if skipped > 0:
                    source.reply(source.get_server().tr(f'{action}.none_online', skipped))
            else:
                if skipped > 0:
                    source.reply(source.get_server().tr(f'{action}.success_skipped', sent, skipped))
                else:
                    source.reply(source.get_server().tr(f'{action}.success', sent))

    @new_thread('batch_bot_spawn')
    def drop_items(self, source: CommandSource, start: int, end: int, name: Optional[str] = None):
        self._batch_command_action(source, start, end, name, 'drop')

    @new_thread('batch_bot_spawn')
    def kill_bots(self, source: CommandSource, start: int, end: int, name: Optional[str] = None):
        self._batch_command_action(source, start, end, name, 'kill')

    @new_thread('batch_bot_spawn')
    def list_bots(self, source: CommandSource, name: Optional[str] = None):
        with self._operation_lock:
            server = self.server
            players = self.get_online_player_list()
            pattern = self._build_name_pattern(name)
            matched = [p for p in players if pattern.fullmatch(p)]
            if not matched:
                source.reply(server.tr('list.none'))
                return
            source.reply(server.tr('list.title', len(matched)))
            for player_name in matched:
                idx = pattern.fullmatch(player_name).group('idx')
                suggestion = '!!b kill {}{} {}'.format((name + ' ') if name else '', idx, idx)
                source.reply(
                    RText(player_name)
                    .set_click_event(RAction.suggest_command, suggestion)
                    .set_hover_text(server.tr('list.hover'))
                )


def parse_args(ctx, manager: BotManager, source: CommandSource, action: str):
    """解析 !!b <spawn|drop|kill> [名字] [最小] [最大] 的可选参数"""
    args = ctx.get('args', '').strip().split()
    name = None
    start = 1
    end = manager.config.def_num
    server = source.get_server()

    def to_int(text: str):
        try:
            return int(text), True
        except ValueError:
            return 0, False

    if len(args) == 1:
        value, ok = to_int(args[0])
        if ok:
            start = end = value
        else:
            name = args[0]
    elif len(args) == 2:
        v0, ok0 = to_int(args[0])
        v1, ok1 = to_int(args[1])
        if ok0 and ok1:
            start, end = v0, v1
        elif ok1:
            name, start, end = args[0], v1, v1
        else:
            source.reply(server.tr('error.arg_two_numbers'))
            return
    elif len(args) == 3:
        v1, ok1 = to_int(args[1])
        v2, ok2 = to_int(args[2])
        if not (ok1 and ok2):
            source.reply(server.tr('error.arg_name_num_num'))
            return
        name, start, end = args[0], v1, v2
    elif len(args) > 3:
        source.reply(server.tr('error.arg_too_many'))
        return

    if name is not None and not _is_valid_username(name):
        source.reply(server.tr('error.invalid_name'))
        return

    if action == 'spawn':
        manager.spawn_bots(source, start, end, name)
    elif action == 'drop':
        manager.drop_items(source, start, end, name)
    elif action == 'kill':
        manager.kill_bots(source, start, end, name)


def register_commands(server: PluginServerInterface, manager: BotManager):
    root = Literal('!!b').requires(lambda src: src.is_player)
    is_admin = lambda src: src.has_permission(PermissionLevel.ADMIN)

    def run_set_prefix(src, ctx):
        manager.config.set_prefix(ctx['prefix'])
        src.reply(src.get_server().tr('config.prefix_set', ctx['prefix']))

    def run_set_suffix(src, ctx):
        manager.config.set_suffix(ctx['suffix'])
        src.reply(src.get_server().tr('config.suffix_set', ctx['suffix']))

    def run_clear(src, ctx):
        manager.config.clear_prefix_suffix()
        src.reply(src.get_server().tr('config.clear'))

    def run_limit(src, ctx):
        manager.config.set_limit(ctx['number'])
        src.reply(src.get_server().tr('config.limit_set', ctx['number']))

    def run_def_num(src, ctx):
        num = ctx['number']
        try:
            manager.config.set_def_num(num)
        except ValueError:
            src.reply(src.get_server().tr('config.def_num_exceed', manager.config.limit))
            return
        src.reply(src.get_server().tr('config.def_num_set', num))

    # ---- 配置命令（需管理员权限） ----
    pre = Literal('pre').requires(is_admin).then(Text('prefix').runs(run_set_prefix))
    suf = Literal('suf').requires(is_admin).then(Text('suffix').runs(run_set_suffix))
    clear = Literal('clear').requires(is_admin).runs(run_clear)
    limit = Literal('limit').requires(is_admin).then(Integer('number').at_min(1).runs(run_limit))
    def_num = Literal('def_num').requires(is_admin).then(Integer('number').at_min(1).runs(run_def_num))

    # ---- 批量操作命令 ----
    spawn = Literal('spawn')
    spawn.runs(lambda src, ctx: manager.spawn_bots(src, 1, manager.config.def_num))
    spawn.then(GreedyText('args').runs(lambda src, ctx: parse_args(ctx, manager, src, 'spawn')))

    drop = Literal('drop')
    drop.runs(lambda src, ctx: manager.drop_items(src, 1, manager.config.def_num))
    drop.then(GreedyText('args').runs(lambda src, ctx: parse_args(ctx, manager, src, 'drop')))

    kill = Literal('kill')
    kill.runs(lambda src, ctx: manager.kill_bots(src, 1, manager.config.def_num))
    kill.then(GreedyText('args').runs(lambda src, ctx: parse_args(ctx, manager, src, 'kill')))

    list_cmd = Literal('list')
    list_cmd.runs(lambda src, ctx: manager.list_bots(src))
    list_cmd.then(Text('name').runs(lambda src, ctx: manager.list_bots(src, ctx['name'])))

    root.then(pre)
    root.then(suf)
    root.then(clear)
    root.then(limit)
    root.then(def_num)
    root.then(spawn)
    root.then(drop)
    root.then(kill)
    root.then(list_cmd)
    root.runs(lambda src, ctx: show_help(src, manager))
    server.register_command(root)


def show_help(source: CommandSource, manager: BotManager):
    server = source.get_server()
    lines = [
        RTextList(RText(server.tr('help.title'))),
        RTextList(
            RText(server.tr('help.line_pre')).set_click_event(RAction.suggest_command, '!!b pre '),
            RText(server.tr('help.desc_pre', manager.config.prefix))
        ),
        RTextList(
            RText(server.tr('help.line_suf')).set_click_event(RAction.suggest_command, '!!b suf '),
            RText(server.tr('help.desc_suf', manager.config.suffix))
        ),
        RTextList(
            RText(server.tr('help.line_limit')).set_click_event(RAction.suggest_command, '!!b limit '),
            RText(server.tr('help.desc_limit', manager.config.limit))
        ),
        RTextList(
            RText(server.tr('help.line_def_num')).set_click_event(RAction.suggest_command, '!!b def_num '),
            RText(server.tr('help.desc_def_num', manager.config.def_num))
        ),
        RTextList(
            RText(server.tr('help.line_clear')).set_click_event(RAction.suggest_command, '!!b clear '),
            RText(server.tr('help.desc_clear'))
        ),
        RTextList(
            RText(server.tr('help.line_spawn')).set_click_event(RAction.suggest_command, '!!b spawn '),
            RText(server.tr('help.desc_spawn', manager.config.def_num))
        ),
        RTextList(
            RText(server.tr('help.line_drop')).set_click_event(RAction.suggest_command, '!!b drop '),
            RText(server.tr('help.desc_drop', manager.config.def_num))
        ),
        RTextList(
            RText(server.tr('help.line_kill')).set_click_event(RAction.suggest_command, '!!b kill '),
            RText(server.tr('help.desc_kill', manager.config.def_num))
        ),
        RTextList(
            RText(server.tr('help.line_list')).set_click_event(RAction.suggest_command, '!!b list '),
            RText(server.tr('help.desc_list'))
        ),
        RTextList(
            RText(server.tr('help.note_name', manager.config.def_num)),
            RText('  '),
            RText(server.tr('help.note_name_limit'))
        ),
        RTextList(
            RText(server.tr('help.note_limit', manager.config.limit))
        )
    ]
    for line in lines:
        source.reply(line)


def on_load(server: PluginServerInterface, old_module):
    manager = BotManager(server)
    register_commands(server, manager)
    server.register_help_message(
        '!!b',
        {'zh_cn': '假人批量管理插件', 'en_us': 'Batch bot management plugin'}
    )
    server.logger.info('BatchBotSpawn 插件已加载')
