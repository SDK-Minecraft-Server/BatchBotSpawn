import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock

import batch_bot_spawn as plugin
from batch_bot_spawn.config import ConfigManager


class FakeLogger:
    def __init__(self):
        self.messages = []

    def _log(self, level, msg):
        self.messages.append((level, msg))

    def info(self, msg):
        self._log('info', msg)

    def warning(self, msg):
        self._log('warning', msg)

    def error(self, msg):
        self._log('error', msg)


class FakeDataApi:
    _UNSET = object()

    def __init__(self, player_list=None, result=_UNSET):
        self.player_list = list(player_list or [])
        self.result = result

    def get_server_player_list(self, timeout=None):
        if self.result is not FakeDataApi._UNSET:
            return self.result
        return (len(self.player_list), 100, list(self.player_list))


class FakeServer:
    def __init__(self, data_folder, player_list=None, data_api=None):
        self._data_folder = data_folder
        self.logger = FakeLogger()
        self.commands = []
        self.player_list = list(player_list or [])
        self.data_api = data_api
        self.listeners = []
        self.registered_commands = []
        self.help_messages = []

    def get_data_folder(self):
        return self._data_folder

    def tr(self, key, *args, **kwargs):
        return key

    def get_plugin_instance(self, plugin_id):
        if plugin_id == 'minecraft_data_api':
            return self.data_api
        return None

    def execute(self, command):
        self.commands.append(command)

    def register_event_listener(self, event, callback, priority=None):
        self.listeners.append((event, callback))

    def register_command(self, root):
        self.registered_commands.append(root)

    def register_help_message(self, prefix, message, permission=0):
        self.help_messages.append((prefix, message))


class FakeSource:
    def __init__(self, player, server):
        self.player = player
        self._server = server
        self.replies = []

    def reply(self, text):
        self.replies.append(text)

    def get_server(self):
        return self._server


class ConfigManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = FakeServer(self.tmp.name)

    def make_config(self, content=None):
        config_file = os.path.join(self.tmp.name, 'config.json')
        if content is not None:
            with open(config_file, 'w', encoding='utf-8') as f:
                json.dump(content, f)
        return ConfigManager(self.server)

    def test_defaults_when_no_file(self):
        config = self.make_config()
        self.assertEqual(config.prefix, '')
        self.assertEqual(config.suffix, '')
        self.assertEqual(config.limit, 10)
        self.assertEqual(config.def_num, 10)
        self.assertEqual(config.interval, 0.05)
        self.assertTrue(config.verify)
        self.assertEqual(config.verify_delay, 2.0)

    def test_load_values(self):
        config = self.make_config({
            'prefix': 'bot_', 'suffix': '_x', 'limit': 20, 'def_num': 5,
            'interval': 0.1, 'verify': False, 'verify_delay': 1.5,
        })
        self.assertEqual(config.prefix, 'bot_')
        self.assertEqual(config.suffix, '_x')
        self.assertEqual(config.limit, 20)
        self.assertEqual(config.def_num, 5)
        self.assertEqual(config.interval, 0.1)
        self.assertFalse(config.verify)
        self.assertEqual(config.verify_delay, 1.5)

    def test_def_num_clamped_to_limit_on_load(self):
        config = self.make_config({'limit': 5, 'def_num': 10})
        self.assertEqual(config.limit, 5)
        self.assertEqual(config.def_num, 5)

    def test_invalid_types_fall_back_to_defaults(self):
        config = self.make_config({'limit': 'abc', 'def_num': [], 'interval': None, 'verify': 'yes'})
        self.assertEqual(config.limit, 10)
        self.assertEqual(config.def_num, 10)
        self.assertEqual(config.interval, 0.05)
        self.assertTrue(config.verify)

    def test_save_and_reload(self):
        config = self.make_config()
        config.set_prefix('bot_')
        config.set_limit(15)
        config.set_def_num(7)
        with open(os.path.join(self.tmp.name, 'config.json'), encoding='utf-8') as f:
            saved = json.load(f)
        self.assertEqual(saved['prefix'], 'bot_')
        self.assertEqual(saved['limit'], 15)
        self.assertEqual(saved['def_num'], 7)
        # 重新加载
        config2 = self.make_config()
        self.assertEqual(config2.prefix, 'bot_')
        self.assertEqual(config2.def_num, 7)

    def test_set_limit_clamps_def_num(self):
        config = self.make_config({'limit': 10, 'def_num': 10})
        config.set_limit(3)
        self.assertEqual(config.def_num, 3)

    def test_set_def_num_raises_when_exceeds_limit(self):
        config = self.make_config({'limit': 5, 'def_num': 3})
        with self.assertRaises(ValueError):
            config.set_def_num(6)


class BotManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = FakeServer(self.tmp.name)
        self.manager = plugin.BotManager(self.server)
        self.manager.config.interval = 0.0
        self.manager.config.verify = False

    def make_source(self, player='Steve'):
        return FakeSource(player, self.server)

    def set_online(self, names):
        self.server.data_api = FakeDataApi(names)

    @staticmethod
    def reply_text(reply):
        if hasattr(reply, 'to_plain_text'):
            return reply.to_plain_text()
        return str(reply)

    def test_bot_name_building(self):
        self.manager.config.prefix = 'bot_'
        self.manager.config.suffix = '_x'
        self.assertEqual(self.manager.get_bot_name(3), 'bot_3_x')
        self.assertEqual(self.manager.get_bot_name(3, 'test'), 'bot_test3_x')

    def test_name_validation(self):
        self.assertIsNone(self.manager.validate_bot_name('bot_1'))
        self.assertIsNone(self.manager.validate_bot_name('a' * 16))
        self.assertIsNotNone(self.manager.validate_bot_name('a' * 17))
        self.assertIsNotNone(self.manager.validate_bot_name('bot@1'))
        self.assertIsNotNone(self.manager.validate_bot_name('bot name'))

    def test_spawn_skips_online_bots(self):
        self.manager.config.prefix = 'bot_'
        self.set_online(['bot_1', 'Steve'])
        source = self.make_source()
        self.manager.spawn_bots.original(self.manager, source, 1, 3)
        self.assertEqual(self.server.commands, [
            '/execute at Steve run player bot_2 spawn in survival',
            '/execute at Steve run player bot_3 spawn in survival',
        ])
        self.assertIn('spawn.result_skipped', source.replies)

    def test_spawn_exceeds_limit(self):
        self.manager.config.limit = 2
        self.set_online([])
        source = self.make_source()
        self.manager.spawn_bots.original(self.manager, source, 1, 5)
        self.assertEqual(self.server.commands, [])
        self.assertIn('error.exceed_limit', source.replies)

    def test_spawn_invalid_start(self):
        self.set_online([])
        source = self.make_source()
        self.manager.spawn_bots.original(self.manager, source, 0, 3)
        self.assertEqual(self.server.commands, [])
        self.assertIn('error.invalid_start', source.replies)

    def test_drop_invalid_range(self):
        self.set_online([])
        source = self.make_source()
        self.manager._batch_command_action(source, 5, 3, None, 'drop')
        self.assertEqual(self.server.commands, [])
        self.assertIn('error.invalid_range', source.replies)

    def test_spawn_invalid_names(self):
        self.manager.config.prefix = 'x' * 20
        self.set_online([])
        source = self.make_source()
        self.manager.spawn_bots.original(self.manager, source, 1, 2)
        self.assertEqual(self.server.commands, [])
        self.assertIn('error.invalid_name_list', source.replies)

    def test_spawn_player_only(self):
        source = FakeSource(None, self.server)
        self.manager.spawn_bots.original(self.manager, source, 1, 2)
        self.assertEqual(self.server.commands, [])
        self.assertIn('spawn.player_only', source.replies)

    def test_drop_only_targets_online_bots(self):
        self.manager.config.prefix = 'bot_'
        self.set_online(['bot_1'])
        source = self.make_source()
        self.manager._batch_command_action(source, 1, 3, None, 'drop')
        self.assertEqual(self.server.commands, ['/player bot_1 dropStack all'])
        self.assertIn('drop.success_skipped', source.replies)

    def test_kill_only_targets_online_bots(self):
        self.manager.config.prefix = 'bot_'
        self.set_online(['bot_2'])
        source = self.make_source()
        self.manager._batch_command_action(source, 1, 3, None, 'kill')
        self.assertEqual(self.server.commands, ['/player bot_2 kill'])
        self.assertIn('kill.success_skipped', source.replies)

    def test_drop_exceeds_limit(self):
        self.manager.config.limit = 1
        self.set_online(['bot_1'])
        source = self.make_source()
        self.manager._batch_command_action(source, 1, 3, None, 'drop')
        self.assertEqual(self.server.commands, [])
        self.assertIn('error.exceed_limit', source.replies)

    def test_drop_no_bots_online(self):
        self.manager.config.prefix = 'bot_'
        self.set_online(['Steve'])
        source = self.make_source()
        self.manager._batch_command_action(source, 1, 3, None, 'drop')
        self.assertEqual(self.server.commands, [])
        self.assertIn('drop.none_online', source.replies)

    def test_list_matches_bots(self):
        self.manager.config.prefix = 'bot_'
        self.set_online(['bot_1', 'bot_12', 'Steve'])
        source = self.make_source()
        self.manager.list_bots.original(self.manager, source)
        self.assertIn('list.title', source.replies)
        reply_texts = [self.reply_text(r) for r in source.replies]
        self.assertTrue(any('bot_1' in t for t in reply_texts))
        self.assertTrue(any('bot_12' in t for t in reply_texts))

    def test_list_with_custom_name(self):
        self.manager.config.prefix = 'bot_'
        self.manager.config.suffix = '_x'
        self.set_online(['bot_test3_x', 'bot_5_x'])
        source = self.make_source()
        self.manager.list_bots.original(self.manager, source, 'test')
        reply_texts = [self.reply_text(r) for r in source.replies]
        self.assertTrue(any('bot_test3_x' in t for t in reply_texts))
        self.assertFalse(any('bot_5_x' in t for t in reply_texts))

    def test_player_list_fallback_to_event_cache(self):
        self.manager._online_players = {'bot_1', 'Steve'}
        self.assertEqual(sorted(self.manager.get_online_player_list()), ['Steve', 'bot_1'])

    def test_event_listener_payload_shapes(self):
        # PLAYER_JOINED 派发 (player, info)，PLAYER_LEFT 只派发 (player)
        joined = [cb for ev, cb in self.server.listeners if ev.id == 'mcdr.player_joined'][0]
        left = [cb for ev, cb in self.server.listeners if ev.id == 'mcdr.player_left'][0]
        joined(self.server, 'bot_1', None)
        self.assertIn('bot_1', self.manager._online_players)
        left(self.server, 'bot_1')
        self.assertNotIn('bot_1', self.manager._online_players)

    def test_player_list_none_result_falls_back(self):
        self.server.data_api = FakeDataApi(result=None)
        self.manager._online_players = {'bot_1'}
        self.assertEqual(self.manager.get_online_player_list(), ['bot_1'])

    def test_player_list_malformed_result_falls_back(self):
        self.server.data_api = FakeDataApi(result=('x',))
        self.manager._online_players = {'bot_1'}
        self.assertEqual(self.manager.get_online_player_list(), ['bot_1'])


class ParseArgsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = FakeServer(self.tmp.name)
        self.source = FakeSource('Steve', self.server)
        self.manager = MagicMock()
        self.manager.config.def_num = 10

    def run_parse(self, args, action='spawn'):
        plugin.parse_args({'args': args}, self.manager, self.source, action)

    def test_single_number(self):
        self.run_parse('5')
        self.manager.spawn_bots.assert_called_once_with(self.source, 5, 5, None)

    def test_single_name(self):
        self.run_parse('test')
        self.manager.spawn_bots.assert_called_once_with(self.source, 1, 10, 'test')

    def test_two_numbers(self):
        self.run_parse('3 7')
        self.manager.spawn_bots.assert_called_once_with(self.source, 3, 7, None)

    def test_name_and_single_number(self):
        self.run_parse('test 4', action='drop')
        self.manager.drop_items.assert_called_once_with(self.source, 4, 4, 'test')

    def test_name_two_numbers(self):
        self.run_parse('test 3 8', action='kill')
        self.manager.kill_bots.assert_called_once_with(self.source, 3, 8, 'test')

    def test_no_args(self):
        self.run_parse('')
        self.manager.spawn_bots.assert_called_once_with(self.source, 1, 10, None)

    def test_bad_two_args(self):
        self.run_parse('a b')
        self.assertIn('error.arg_two_numbers', self.source.replies)
        self.manager.spawn_bots.assert_not_called()

    def test_too_many_args(self):
        self.run_parse('a 1 2 3')
        self.assertIn('error.arg_too_many', self.source.replies)
        self.manager.spawn_bots.assert_not_called()

    def test_invalid_name(self):
        self.run_parse('bad@name 1 5')
        self.assertIn('error.invalid_name', self.source.replies)
        self.manager.spawn_bots.assert_not_called()


class RegistrationTest(unittest.TestCase):
    def test_register_commands_and_help(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = FakeServer(tmp.name)
        manager = plugin.BotManager(server)
        plugin.register_commands(server, manager)
        plugin.on_load(server, None)
        self.assertEqual(len(server.registered_commands), 2)
        self.assertEqual(len(server.help_messages), 1)
        self.assertEqual(server.help_messages[0][0], '!!b')


if __name__ == '__main__':
    unittest.main()
