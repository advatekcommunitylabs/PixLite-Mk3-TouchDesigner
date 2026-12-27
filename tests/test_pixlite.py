"""Run the real extension scripts against a minimal TD host double.

These tests do not launch TouchDesigner, transmit pixels or use a controller.
"""
import copy
import json
import sys
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))


class Callbacks:
    def __init__(self, owner):
        self.events = []

    def DoCallback(self, name, payload):
        if not hasattr(self, 'events'):
            self.events = []
        self.events.append((name, payload))


class Storage:
    def __init__(self, extension, data_comp, items):
        extension.Data = copy.deepcopy(items[0]['default'])
        if data_comp.snapshot:
            extension.Data.update(copy.deepcopy(data_comp.snapshot))


sys.modules['CallbacksExt'] = types.SimpleNamespace(CallbacksExt=Callbacks)
sys.modules['TDStoreTools'] = types.SimpleNamespace(StorageManager=Storage)

import Pixlite
from PixlitePars import PAGES


class Par:
    def __init__(self, value=None, spec=None):
        self.val = value
        self.menuNames = list((spec or {}).get('menuNames', []))
        self.menuLabels = list((spec or {}).get('menuLabels', self.menuNames))
        self.label = (spec or {}).get('label', '')

    def eval(self):
        return self.val


class Pars:
    def __init__(self, specs):
        for spec in specs:
            object.__setattr__(self, spec['name'], Par(spec.get('default'), spec))

    def __setattr__(self, name, value):
        if hasattr(self, name) and isinstance(getattr(self, name), Par):
            getattr(self, name).val = value
        else:
            object.__setattr__(self, name, value)


class Blocks:
    def __init__(self):
        self._blocks = []
        self.specs = next(x['members'] for x in PAGES['Pixel Data'] if x['type'] == 'sequence')
        self.numBlocks = 1

    @property
    def numBlocks(self):
        return len(self._blocks)

    @numBlocks.setter
    def numBlocks(self, count):
        self._blocks = self._blocks[:count]
        while len(self._blocks) < count:
            self._blocks.append(types.SimpleNamespace(par=Pars(self.specs)))

    def __getitem__(self, i):
        return self._blocks[i]


class Socket:
    def __init__(self):
        self.par = Pars([{'name': 'active', 'default': False}, {'name': 'netaddress', 'default': ''}])
        self.sent = []
        self.fail = False

    def sendText(self, text):
        if self.fail:
            raise OSError('closed')
        self.sent.append(json.loads(text))
        return len(text)


class Owner:
    def __init__(self):
        self.par = Pars([s for page in PAGES.values() for s in page if s['type'] != 'sequence'])
        self.par.Websocketnetaddress = '127.0.0.1'
        self.par.Callbackdat = Par()
        self.seq = types.SimpleNamespace(Port=Blocks())
        self.socket = Socket()
        self.data = types.SimpleNamespace(snapshot=None)
        self.storage = {}

    def op(self, name):
        return {'websocket': self.socket, 'data': self.data}.get(name)

    def store(self, key, value):
        self.storage[key] = value

    def fetch(self, key, default=None):
        return self.storage.get(key, default)

    def addScriptError(self, message):
        raise AssertionError(message)


class ImmediateThread:
    def __init__(self, target, daemon):
        self.target = target

    def start(self):
        self.target()


def version(low=0, high=9, model='PixLite A4-S Mk3', auth=False):
    return {'apiVer': [{'maj': 'v1', 'min': [low, high]}],
            'prodFamilyName': 'PixLite Mk3', 'prodName': model, 'fwVer': '3.14.2',
            'authReqd': auth, 'operUser': {'en': True, 'authReqd': False}}


def constants(model='PixLite A4-S Mk3', mac='001122334455', count=4):
    return {'dev': {'prodFamilyName': 'PixLite Mk3', 'prodName': model,
                    'macAddr': mac, 'pixPorts': count, 'maxPixUnis': 24 if count == 4 else 96,
                    'auxPorts': 1, 'pwrOut': count == 4, 'pwrBanksIn': 1, 'maxPixs': 1020},
            'pixTypes': [{'pixType': 'WS2812B', 'colorTypes': ['RGB'],
                          'bitRes': 8, 'canExpand': True, 'pixMax': 1020, 'pixMaxExp': 510},
                         {'pixType': 'Example16', 'colorTypes': ['RGB', 'RGBW', 'RGBWX'],
                          'bitRes': 16, 'canExpand': False, 'pixMax': 340, 'pixMaxExp': 0}]}


def config(count=4, color='RGB', fmt='8Bit', typ='WS2812B', expand=False):
    count *= 2 if expand else 1
    return {'dev': {'nickname': 'Example'}, 'net': {},
            'pix': {'pixType': typ, 'colorType': color, 'expand': expand,
                    'dataSrc': 'Art-Net', 'inFormat': fmt, 'pixsSpanUni': True,
                    'gamma': [2.0] * len(color), 'gammaOn': True,
                    'colIntScale': [128] * len(color), 'curCtrlCol': [3] * len(color),
                    'freq': 400, 'curCtrlGbl': 3},
            'pixPort': {key: [value] * count for key, value in {
                'desc': '', 'startUni': 1, 'startCh': 1, 'pixCount': 30, 'nullPix': 0,
                'zigZag': 1, 'group': 1, 'intensity': 100, 'reverse': False,
                'colorOrder': color}.items()},
            'auxPort': {}}


STATS = {'dev': {'temp': {'current': 0, 'min': 0, 'max': 20}, 'cpu': 12, 'bankVolt': [5000]},
         'pixData': {'outFrmRate': 40}, 'pixPwrOuts': {'current': [120, 125, 0, 0],
                                                  'fuseGood': [True, False, True, True]}}


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.scheduled = []
        self.patches = [
            patch.object(Pixlite, 'run', lambda fn, **kw: self.scheduled.append((kw['delayMilliSeconds'], fn)), create=True),
            patch.object(Pixlite, 'ensurePars', lambda owner: None),
            patch.object(Pixlite, 'Thread', ImmediateThread),
            patch.object(Pixlite, '_probe_version', return_value=version()),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.owner = Owner()
        self.ext = Pixlite.Pixlite(self.owner)

    def run_scheduled(self, delay):
        for i, (ms, fn) in enumerate(self.scheduled):
            if ms == delay:
                self.scheduled.pop(i)
                fn()
                return
        self.fail(f'Missing scheduled task {delay}')

    def reply(self, result=None, **kw):
        message = self.owner.socket.sent[-1]
        response = {'resp': message['req'], 'id': message['id']}
        if result is not None:
            response['result'] = result
        response.update(kw)
        self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps(response))

    def start(self, v=None):
        Pixlite._probe_version.return_value = v or version()
        self.ext.Connect()
        self.run_scheduled(50)
        self.ext.onConnectWebsocket(self.owner.socket)

    def handshake(self, v=None, c=None, cfg=None):
        v = v or version()
        self.start(v)
        self.reply(v)
        self.reply({'constant': c or constants()})
        self.reply({'config': cfg or config(), 'saved': True})
        self.reply({'status': {'mode': 'live'}})
        self.assertTrue(self.ext.IsConnected())

    def test_supported_minor_ranges_and_forward_compatibility(self):
        for low, high, selected in ((0, 7, 7), (7, 8, 8), (0, 9, 9), (0, 10, 9), (8, 20, 9)):
            with self.subTest(low=low, high=high):
                self.assertEqual(Pixlite._api_minor(version(low, high)), selected)
        bad = [version(10, 12), version(0, 6), version(8, 7), version(True, 9),
               version(0, 9.0), version(0, -1), {'apiVer': []},
               dict(version(), apiVer=[{'maj': 'v1', 'min': [0, 9]}] * 2)]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Pixlite._api_minor(value)

    def test_handshake_and_request_order(self):
        self.start(version(0, 10))
        self.assertIn('/v1.9?', self.owner.socket.par.netaddress.eval())
        self.assertEqual(self.owner.socket.sent[-1]['req'], 'version')
        self.assertIsNone(self.ext.Identify())
        self.reply(version(0, 10))
        self.assertEqual(self.owner.socket.sent[-1]['params'], {'path': ['']})
        self.reply({'constant': constants()})
        self.assertFalse(self.ext.IsConnected())
        self.reply({'config': config()})
        self.assertFalse(self.ext.IsConnected())
        self.reply({'status': {'mode': 'live'}})
        self.assertTrue(self.ext.IsConnected())
        self.assertEqual([x['req'] for x in self.owner.socket.sent], ['version', 'constantRead', 'configRead', 'statusRead'])

    def test_url_and_authentication(self):
        self.owner.par.Password = 'private demo'
        self.start(version(auth=True))
        query = parse_qs(urlsplit(self.owner.socket.par.netaddress.eval()).query)
        self.assertEqual(query['user'], ['admin'])
        self.assertEqual(len(query['auth'][0]), 43)
        self.assertNotIn('private', self.owner.socket.par.netaddress.eval())

    def test_no_auth_hash_if_empty_password_supported(self):
        self.start()
        self.assertEqual(parse_qs(urlsplit(self.owner.socket.par.netaddress.eval()).query), {'user': ['admin']})

    def test_missing_password_and_unsupported_version_no_open(self):
        Pixlite._probe_version.return_value = version(auth=True)
        self.ext.Connect()
        self.run_scheduled(50)
        self.assertFalse(self.owner.socket.par.active.eval())
        self.assertFalse(self.ext.IsConnected())
        Pixlite._probe_version.return_value = version(10, 12)
        self.ext.Connect()
        self.run_scheduled(50)
        self.assertFalse(self.owner.socket.par.active.eval())

    def test_identity_mismatch_on_reconnect(self):
        self.handshake()
        self.ext.onDisconnectWebsocket(self.owner.socket)
        self.run_scheduled(5000)  # pending request timers share this delay
        # drain obsolete timers until the reconnect callback is reached
        while not self.ext._connecting:
            self.run_scheduled(5000)
        self.run_scheduled(50)
        self.ext.onConnectWebsocket(self.owner.socket)
        self.reply(version())
        self.reply({'constant': constants(mac='AABBCCDDEEFF')})
        self.assertFalse(self.ext.IsConnected())
        self.assertFalse(self.owner.socket.par.active.eval())
        self.assertIsNone(self.ext.Data['config'])
        self.assertEqual(self.owner.socket.sent[-1]['req'], 'constantRead')

    def test_manual_disconnect_cancels_reconnect(self):
        self.handshake()
        self.ext.onDisconnectWebsocket(self.owner.socket)
        self.ext.Disconnect()
        for _, fn in self.scheduled[:]:
            fn()
        self.assertFalse(self.ext._connecting)
        self.assertFalse(self.owner.socket.par.active.eval())

    def test_stale_probe_and_old_extension_cannot_open(self):
        self.ext.Connect()
        self.ext.Disconnect()
        self.run_scheduled(50)
        self.assertFalse(self.owner.socket.par.active.eval())
        self.ext.Connect()
        old = self.ext
        new = Pixlite.Pixlite(self.owner)
        self.run_scheduled(50)
        self.assertFalse(self.owner.socket.par.active.eval())
        self.assertFalse(old.IsConnected())
        self.assertFalse(new.IsConnected())

    def test_saved_snapshot_not_connected_on_reinit(self):
        self.owner.data.snapshot = {'config': config(), 'constants': constants(), 'statistics': STATS}
        self.owner.socket.par.active = True
        new = Pixlite.Pixlite(self.owner)
        self.assertFalse(new.IsConnected())
        self.assertIsNone(new.Data['config'])
        self.assertFalse(self.owner.par.Statsvalid.eval())

    def test_target_change_invalidates_before_command(self):
        self.handshake()
        self.owner.par.Websocketnetaddress = '192.0.2.1'
        length = len(self.owner.socket.sent)
        self.assertIsNone(self.ext.Identify())
        self.assertEqual(len(self.owner.socket.sent), length)
        self.assertFalse(self.ext.IsConnected())

    def test_wrong_type_malformed_and_duplicate_responses(self):
        self.handshake()
        receipts = []
        self.ext.GetStatistics(lambda *a: receipts.append(a))
        self.reply({'statistic': STATS}, resp='configRead')
        self.assertEqual(len(receipts), 1)
        self.assertIsNotNone(receipts[0][1])
        self.reply({'statistic': STATS})
        self.assertEqual(len(receipts), 1)
        self.assertIsNone(self.ext.Data['statistics'])
        self.ext.GetStatistics(lambda *a: receipts.append(a))
        self.reply({'statistic': []})
        self.assertEqual(len(receipts), 2)
        self.assertIsNotNone(receipts[1][1])

    def test_boolean_id_ignored_and_deadline_rejected(self):
        self.handshake()
        calls = []
        msgid = self.ext.GetStatistics(lambda *a: calls.append(a))
        self.reply({'statistic': STATS}, id=True)
        self.assertFalse(calls)
        self.ext._pendingRequests[msgid]['deadline'] = time.monotonic() - 1
        self.reply({'statistic': STATS})
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(calls[0][1])
        self.assertFalse(self.owner.par.Statsvalid.eval())

    def test_failed_send_clears_pending(self):
        self.handshake()
        self.owner.socket.fail = True
        calls = []
        self.assertIsNone(self.ext.GetStatistics(lambda *a: calls.append(a)))
        self.assertEqual(len(calls), 1)
        self.assertFalse(self.ext._pendingRequests)

    def test_native_negative_send_result_fails_immediately_once(self):
        self.handshake()
        receipts = []
        self.owner.socket.sendText = lambda text: -1
        before = len(self.scheduled)
        self.assertIsNone(self.ext.SetConfig({'dev': {'nickname': 'Example'}}, callback=lambda *a: receipts.append(a)))
        self.assertEqual(len(receipts), 1)
        self.assertIsNotNone(receipts[0][1])
        self.assertFalse(self.ext._pendingRequests)
        self.assertEqual(len(self.scheduled), before)
        self.assertFalse(self.ext._configFresh)
        # A delayed response to the failed request cannot call back a second time.
        for _, fn in self.scheduled[:]:
            fn()
        self.assertEqual(len(receipts), 1)

    def test_config_gate_and_no_synthetic_default_arrays(self):
        self.handshake()
        self.ext.GetConfig()
        self.assertIsNone(self.ext.SetConfig({'pix': {'gammaOn': True}}))
        invalid = config()
        del invalid['pixPort']['startUni']
        self.reply({'config': invalid})
        self.assertFalse(self.ext._configFresh)
        self.assertIsNone(self.ext.SetPixPortConfig(999999, 'pixCount', 2))
        self.assertIsNone(self.ext.SaveConfig())

    def test_config_notification_never_opens_stale_write_gate(self):
        self.handshake()
        self.ext.GetConfig()
        self.ext._HandleNotification({'notify': 'configChange', 'params': {}})
        length = len(self.owner.socket.sent)
        self.reply({'config': config()})
        self.assertEqual(len(self.owner.socket.sent), length + 1)
        self.assertIsNone(self.ext.SaveConfig())
        self.reply({'config': config()})
        self.assertTrue(self.ext._configFresh)
        self.assertIsNotNone(self.ext.SaveConfig())

    def test_config_change_ack_records_running_values(self):
        self.handshake()
        self.assertIsNotNone(self.ext.SetConfig({'dev': {'nickname': 'Updated'}}))
        after = config()
        after['dev']['nickname'] = 'Updated'
        self.reply({'config': after, 'saved': False})
        self.assertEqual(self.ext.Data['config']['dev']['nickname'], 'Updated')
        self.assertTrue(self.ext._configFresh)

    def test_refresh_constants_requires_fresh_configuration(self):
        self.handshake()
        self.ext.GetConstants()
        self.reply({'constant': constants()})
        self.assertIsNone(self.ext.SaveConfig())
        self.ext.GetConfig()
        self.reply({'config': config()})
        self.assertIsNotNone(self.ext.SaveConfig())

    def test_malformed_known_stats_never_appear_healthy(self):
        self.handshake()
        self.ext.GetStatistics()
        self.reply({'statistic': STATS})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        for malformed in ({'dev': {'temp': 'bad'}, 'pixData': {}},
                          {'dev': {'temp': {'current': 'bad'}}, 'pixData': {}},
                          {'dev': {}, 'pixData': {'outFrmRate': False}},
                          {'dev': {}, 'pixData': {}, 'pixPwrOuts': {'fuseGood': ['false']}}):
            self.ext.GetStatistics()
            self.reply({'statistic': malformed})
            self.assertFalse(self.owner.par.Statsvalid.eval())
            self.assertIsNone(self.ext.Data['statistics'])

    def test_domain_values_and_physical_array_lengths(self):
        self.handshake(cfg=config(expand=True))
        valid = copy.deepcopy(STATS)
        valid['dev']['cpu'] = 100
        valid['dev']['temp']['min'] = -12.5
        valid['pixData']['outFrmRate'] = 0
        self.ext.GetStatistics()
        self.reply({'statistic': valid})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.assertEqual(self.owner.par.Statstempmin.eval(), -12.5)
        corrupt = [
            ('dev', 'cpu', 101), ('dev', 'cpu', -1),
            ('pixData', 'outFrmRate', 1.5), ('pixData', 'overrun', -1),
            ('dev', 'bankVolt', [5000.5]), ('dev', 'bankVolt', []),
            ('pixPwrOuts', 'current', [1]), ('pixPwrOuts', 'current', [1, 2, 3, 1.5]),
            ('pixPwrOuts', 'fuseGood', [True]), ('pixPwrOuts', 'fuseGood', [True] * 8),
        ]
        for obj, field, value in corrupt:
            with self.subTest(obj=obj, field=field, value=value):
                malformed = copy.deepcopy(valid)
                malformed[obj][field] = value
                self.ext.GetStatistics()
                self.reply({'statistic': malformed})
                self.assertFalse(self.owner.par.Statsvalid.eval())
                self.assertIsNone(self.ext.Data['statistics'])
        self.ext.GetStatistics()
        self.reply({'statistic': {'dev': {}, 'pixData': {}}})
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.ext.GetStatistics()
        self.reply({'statistic': {'dev': {'cpu': 0}, 'pixData': {'outFrmRate': 0}}})
        self.assertTrue(self.owner.par.Statsvalid.eval())

    def test_optional_statistics_labels_distinguish_absent_and_zero(self):
        self.handshake()
        self.ext.GetStatistics()
        self.reply({'statistic': {'dev': {'cpu': 0}, 'pixData': {'outFrmRate': 0}}})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.assertEqual(self.owner.par.Statscpu.eval(), 0)
        self.assertEqual(self.owner.par.Statsoutfps.eval(), 0)
        self.assertEqual(self.owner.par.Statscpu.label, 'CPU %')
        self.assertEqual(self.owner.par.Statsoutfps.label, 'Output FPS')
        for key in ('Statstemp', 'Statstempmin', 'Statstempmax', 'Statsinfps',
                    'Statserrcount', 'Statsbankvolt', 'Statspwrfuse', 'Statsipaddr'):
            with self.subTest(key=key):
                self.assertIn('Unavailable', getattr(self.owner.par, key).label)
        sample = copy.deepcopy(STATS)
        sample['diag'] = {'errCnt': 0, 'err': ''}
        self.ext.GetStatistics()
        self.reply({'statistic': sample})
        self.assertEqual(self.owner.par.Statstemp.eval(), 0)
        self.assertEqual(self.owner.par.Statstemp.label, 'Temperature °C')
        self.assertEqual(self.owner.par.Statserrcount.eval(), 0)
        self.assertEqual(self.owner.par.Statserrcount.label, 'Error Count')
        self.assertEqual(self.owner.par.Statserrmsg.eval(), '')
        self.assertEqual(self.owner.par.Statserrmsg.label, 'Last Error')
        self.ext._InvalidateStatistics()
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.assertIn('Unavailable', self.owner.par.Statstemp.label)
        self.assertIn('Unavailable', self.owner.par.Statserrcount.label)

    def test_malformed_present_diagnostics_reject_read_and_subscription(self):
        self.handshake()
        for diag in ([], None, {'errCnt': -5}, {'errCnt': True}, {'errCnt': 1.5},
                     {'errCnt': 2**32}, {'err': []}, {'err': None}):
            with self.subTest(diag=diag):
                self.ext.GetStatistics()
                self.reply({'statistic': STATS})
                self.ext.GetStatistics()
                self.reply({'statistic': dict(STATS, diag=diag)})
                self.assertIsNone(self.ext.Data['statistics'])
                self.assertFalse(self.owner.par.Statsvalid.eval())
        self.ext.SubscribeStatistics()
        self.reply()
        self.ext._HandleNotification({'notify': 'statisticSub',
            'params': {'statistic': STATS}})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.ext._HandleNotification({'notify': 'statisticSub',
            'params': {'statistic': dict(STATS, diag={'errCnt': -5, 'err': []})}})
        self.assertIsNone(self.ext.Data['statistics'])
        self.assertFalse(self.owner.par.Statsvalid.eval())

    def test_ipv4_statistics_reject_invalid_network_values(self):
        self.handshake()
        network = {'ipAddr': '192.0.2.37', 'netmask': '255.255.255.0', 'gateway': '0.0.0.0'}
        for field in network:
            for invalid in ('not-an-ip', '999.0.0.0', '192.168.1', '192.168.1.1/24',
                            '::1', '192.168.1.1:80', ' 1.2.3.4', '1.2.3.4\n',
                            '１.2.3.4', '1.2.3.04', '', None, True, 1, []):
                with self.subTest(field=field, invalid=invalid):
                    self.ext.GetStatistics()
                    self.reply({'statistic': dict(STATS, net=network)})
                    self.assertTrue(self.owner.par.Statsvalid.eval())
                    malformed = dict(network, **{field: invalid})
                    self.ext.GetStatistics()
                    self.reply({'statistic': dict(STATS, net=malformed)})
                    self.assertFalse(self.owner.par.Statsvalid.eval())
                    self.assertIsNone(self.ext.Data['statistics'])

        self.ext.SubscribeStatistics()
        self.reply()
        self.ext._HandleNotification({'notify': 'statisticSub', 'params': {
            'statistic': dict(STATS, net={'ipAddr': '0.0.0.0', 'netmask': '0.0.0.0',
                                         'gateway': '0.0.0.0'})}})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.assertEqual(self.owner.par.Statsipaddr.eval(), '0.0.0.0')
        self.assertEqual(self.owner.par.Statsnetmask.eval(), '0.0.0.0')
        self.assertEqual(self.owner.par.Statsgateway.eval(), '0.0.0.0')
        self.ext._HandleNotification({'notify': 'statisticSub', 'params': {
            'statistic': dict(STATS, net={'ipAddr': 'not-an-ip'})}})
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.assertIsNone(self.ext.Data['statistics'])
        # A missing optional network field is unavailable, not an invalid sample.
        self.ext._HandleNotification({'notify': 'statisticSub', 'params': {
            'statistic': dict(STATS, net={'netmask': '255.255.255.255'})}})
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.assertEqual(self.owner.par.Statsnetmask.eval(), '255.255.255.255')
        self.assertIn('Unavailable', self.owner.par.Statsipaddr.label)
        self.assertIn('Unavailable', self.owner.par.Statsgateway.label)

    def test_recorded_frame_rate_label_and_parameter_identity(self):
        spec = next(p for p in PAGES['Statistics'] if p['name'] == 'Statsrecfps')
        self.assertEqual(spec['label'], 'Recorded FPS')
        self.assertEqual(spec['type'], 'int')
        self.handshake()
        self.assertEqual(self.owner.par.Statsrecfps.label, 'Recorded FPS (Unavailable)')
        for fps in (24, 0):
            self.ext.GetStatistics()
            self.reply({'statistic': dict(STATS, pixData={'recFrmRate': fps})})
            self.assertTrue(self.owner.par.Statsvalid.eval())
            self.assertEqual(self.owner.par.Statsrecfps.eval(), fps)
            self.assertEqual(self.owner.par.Statsrecfps.label, 'Recorded FPS')
        self.ext._InvalidateStatistics()
        self.assertEqual(self.owner.par.Statsrecfps.label, 'Recorded FPS (Unavailable)')

    def test_controller_test_filter_bounds_standard_and_expanded(self):
        # Table 44: filters use capability limits, not the configured 30 pixels.
        v = version(model='PixLite E16-S Mk3')
        c = constants(model=v['prodName'], count=16)
        self.handshake(v, c, config(count=16))
        for expanded, ports, pixels in ((False, 16, 1020), (True, 32, 510)):
            self.ext.GetConfig()
            self.reply({'config': config(count=16, expand=expanded)})
            for port, pixel in ((0, 0), (1, 31), (ports, pixels)):
                with self.subTest(expanded=expanded, port=port, pixel=pixel):
                    active = {'mode': 'testData', 'params': {'op': 'setColor',
                        'color': [1, 2, 3], 'pixPortNum': port, 'pixNum': pixel}}
                    self.ext._HandleNotification({'notify': 'statusChange',
                        'params': {'status': active}})
                    self.assertEqual(self.ext.Data['status'], active)
                    self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
                    self.assertIsNotNone(self.ext.SetTestMode('setColor', [1, 2, 3],
                        pixPortNum=port, pixNum=pixel))
                    self.reply({'status': active})
            for port, pixel in ((ports + 1, 0), (0, pixels + 1), (999, 999999),
                                (-1, 0), (0, -1), (True, 0), (0, 1.5), ('1', 1)):
                with self.subTest(expanded=expanded, port=port, pixel=pixel):
                    bad = {'mode': 'testData', 'params': {'op': 'setColor',
                        'color': [1, 2, 3], 'pixPortNum': port, 'pixNum': pixel}}
                    self.ext._HandleNotification({'notify': 'statusChange',
                        'params': {'status': bad}})
                    self.assertIsNone(self.ext.Data['status'])
                    self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
                    before = len(self.owner.socket.sent)
                    self.ext.par_Testcolorr(self.owner.par.Testcolorr)
                    self.assertIsNone(self.ext.SetTestMode('setColor', [1, 2, 3],
                        pixPortNum=port, pixNum=pixel))
                    self.assertIsNone(self.ext.SendRequest('modeTestData', bad['params']))
                    self.assertEqual(len(self.owner.socket.sent), before)

    def test_filter_limits_are_selected_from_confirmed_capabilities(self):
        c = constants()
        protocol = c['pixTypes'][1]
        protocol.update(canExpand=True, pixMax=1020, pixMaxExp=510)
        self.handshake(c=c, cfg=config(typ='Example16', color='RGBW'))
        for expand, color, fmt, maximum in (
            (False, 'RGBW', '8Bit', 768), (True, 'RGBW', '8Bit', 384),
            (False, 'RGBWX', '8Bit', 612), (True, 'RGBWX', '8Bit', 306),
            (False, 'RGB', '16BitHL', 510), (True, 'RGB', '16BitLH', 255),
            (False, 'RGBW', '16BitLH', 384), (True, 'RGBW', '16BitHL', 192),
        ):
            with self.subTest(expand=expand, color=color, fmt=fmt):
                self.ext.GetConfig()
                self.reply({'config': config(typ='Example16', color=color, fmt=fmt, expand=expand)})
                self.assertIsNotNone(self.ext.SetTestMode('rgbwCycle', pixPortNum=8 if expand else 4,
                                                         pixNum=maximum))
                self.reply({'status': {'mode': 'testData', 'params': {'op': 'rgbwCycle'}}})
                before = len(self.owner.socket.sent)
                self.assertIsNone(self.ext.SetTestMode('rgbwCycle', pixNum=maximum + 1))
                self.assertEqual(len(self.owner.socket.sent), before)
        # Unknown capabilities and an in-progress refresh cannot arm test edits.
        self.ext.GetConfig()
        self.ext._HandleNotification({'notify': 'statusChange', 'params': {
            'status': {'mode': 'testData', 'params': {'op': 'rgbwCycle', 'pixNum': 1}}}})
        self.assertIsNone(self.ext.Data['status'])
        self.reply({'config': config(typ='Unknown')})
        before = len(self.owner.socket.sent)
        self.assertIsNone(self.ext.SetTestMode('rgbwCycle', pixNum=0))
        self.assertEqual(len(self.owner.socket.sent), before)

    def test_nonstandard_protocol_limit_and_undocumented_scaling(self):
        c = constants()
        c['pixTypes'][1]['pixMax'] = 256
        self.handshake(c=c, cfg=config(typ='Example16'))
        self.assertIsNotNone(self.ext.SetTestMode('rgbwCycle', pixPortNum=4, pixNum=256))
        self.reply({'status': {'mode': 'testData', 'params': {'op': 'rgbwCycle'}}})
        self.assertIsNone(self.ext.SetTestMode('rgbwCycle', pixNum=257))
        self.ext.GetConfig()
        self.reply({'config': config(typ='Example16', color='RGBW')})
        # The published table doesn't define scaling for an arbitrary base.
        # All-pixel tests remain available; an individual bound isn't guessed.
        self.assertIsNotNone(self.ext.SetTestMode('rgbwCycle', pixPortNum=4))
        self.reply({'status': {'mode': 'testData', 'params': {'op': 'rgbwCycle'}}})
        before = len(self.owner.socket.sent)
        self.assertIsNone(self.ext.SetTestMode('rgbwCycle', pixNum=1))
        self.assertEqual(len(self.owner.socket.sent), before)

    def test_test_mode_ui_cannot_resend_invalid_filter_after_configuration_change(self):
        self.handshake(cfg=config(expand=True))
        active = {'mode': 'testData', 'params': {'op': 'setColor',
            'color': [1, 2, 3], 'pixPortNum': 8, 'pixNum': 510}}
        self.ext._HandleNotification({'notify': 'statusChange', 'params': {'status': active}})
        self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
        self.ext.GetConfig()
        self.reply({'config': config(expand=False)})
        before = len(self.owner.socket.sent)
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertIsNone(self.ext.Data['status'])
        self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
        self.assertEqual(len(self.owner.socket.sent), before)
        self.ext._HandleNotification({'notify': 'statusChange', 'params': {
            'status': {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3]}}}})
        self.owner.par.Testoutputmode = 'individual'
        for invalid in (5, 0, -1, True, 1.5):
            self.owner.par.Testoutputnum = invalid
            self.ext.par_Testoutputnum(self.owner.par.Testoutputnum)
            self.assertEqual(len(self.owner.socket.sent), before)
        self.owner.par.Testoutputnum = 4
        self.owner.par.Testpixelmode = 'individual'
        for invalid in (1021, 0, -1, True, 1.5):
            self.owner.par.Testpixelnum = invalid
            self.ext.par_Testpixelnum(self.owner.par.Testpixelnum)
            self.assertEqual(len(self.owner.socket.sent), before)
        self.owner.par.Testpixelnum = 1020
        self.ext.par_Testpixelnum(self.owner.par.Testpixelnum)
        self.assertEqual(len(self.owner.socket.sent), before + 1)
        self.assertEqual(self.owner.socket.sent[-1]['params']['pixPortNum'], 4)
        self.assertEqual(self.owner.socket.sent[-1]['params']['pixNum'], 1020)

    def test_malformed_status_disarms_and_old_reply_cannot_rearm(self):
        self.handshake()
        active = {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3], 'colorRes': '8Bit'}}
        self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
            'notify': 'statusChange', 'params': {'status': active}}))
        self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
        self.ext.GetStatus()
        earlier = self.owner.socket.sent[-1]
        self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
            'notify': 'statusChange', 'params': {'status': {'mode': 'playback', 'params': []}}}))
        self.assertIsNone(self.ext.Data['status'])
        self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
        self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
            'resp': 'statusRead', 'id': earlier['id'], 'result': {'status': active}}))
        self.assertIsNone(self.ext.Data['status'])
        self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
        before = len(self.owner.socket.sent)
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertEqual(len(self.owner.socket.sent), before)
        self.ext.GetStatus()
        self.reply({'status': active})
        self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
        self.ext.GetStatus()
        self.reply({'status': {'mode': 'playback', 'params': []}})
        self.assertIsNone(self.ext.Data['status'])
        self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
        before = len(self.owner.socket.sent)
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertEqual(len(self.owner.socket.sent), before)

    def test_early_status_notification_wins_over_initial_read(self):
        self.start()
        self.reply(version())
        self.reply({'constant': constants()})
        self.reply({'config': config(), 'saved': True})
        self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
            'notify': 'statusChange', 'params': {'status': {'mode': 'playback'}}}))
        self.reply({'status': {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3]}}})
        self.assertTrue(self.ext.IsConnected())
        self.assertEqual(self.ext.Data['status']['mode'], 'playback')
        self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')

    def test_invalid_status_notification_or_color_is_not_armed(self):
        self.handshake(cfg=config(color='RGBW', typ='Example16'))
        active = {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3, 4]}}
        for params in ([], {'status': {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3]}}},
                       {'status': {'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3, 'bad']}}}):
            self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
                'notify': 'statusChange', 'params': {'status': active}}))
            self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
            self.ext.onReceiveTextWebsocket(self.owner.socket, 0, json.dumps({
                'notify': 'statusChange', 'params': params}))
            self.assertIsNone(self.ext.Data['status'])
            self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')

    def test_nonmode_edits_wait_for_confirmed_test_state(self):
        self.handshake()
        self.owner.par.Testmode = 'setColor'
        self.ext.par_Testmode(self.owner.par.Testmode)
        self.assertEqual(self.owner.socket.sent[-1]['req'], 'modeTestData')
        before = len(self.owner.socket.sent)
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertEqual(len(self.owner.socket.sent), before)
        self.reply({'status': {'mode': 'testData', 'params': {
            'op': 'setColor', 'color': [1, 2, 3], 'colorRes': '8Bit'}}})
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertEqual(len(self.owner.socket.sent), before + 1)

    def test_playback_or_unknown_mode_does_not_replay_prior_test(self):
        self.handshake()
        self.ext._HandleNotification({'notify': 'statusChange', 'params': {'status': {
            'mode': 'testData', 'params': {'op': 'setColor', 'color': [1, 2, 3]}}}})
        self.assertEqual(self.owner.par.Testmode.eval(), 'setColor')
        for status in ({'mode': 'playback'}, {'mode': 'testData', 'params': {'op': 'other'}}):
            self.ext._HandleNotification({'notify': 'statusChange', 'params': {'status': status}})
            self.assertEqual(self.owner.par.Testmode.eval(), 'disabled')
            before = len(self.owner.socket.sent)
            self.ext.par_Testcolorr(self.owner.par.Testcolorr)
            self.assertEqual(len(self.owner.socket.sent), before)

    def test_stats_zero_and_fuse_values_expire(self):
        self.handshake()
        self.ext.GetStatistics()
        self.reply({'statistic': STATS})
        self.assertEqual(self.owner.par.Statstemp.eval(), 0)
        self.assertEqual(self.owner.par.Statspwrfuse.eval(), 'Good, Bad, Good, Good')
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.run_scheduled(10000)
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.assertEqual(self.owner.par.Statspwrfuse.eval(), '')
        self.assertIsNone(self.ext.Data['statistics'])

    def test_subscribe_ack_and_late_notification_after_unsubscribe(self):
        self.handshake()
        self.ext.SubscribeStatistics()
        notification = {'notify': 'statisticSub', 'params': {'statistic': STATS}}
        self.ext._HandleNotification(notification)
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.reply()
        self.ext._HandleNotification(notification)
        self.assertTrue(self.owner.par.Statsvalid.eval())
        self.ext.UnsubscribeStatistics()
        self.ext._HandleNotification(notification)
        self.assertFalse(self.owner.par.Statsvalid.eval())
        self.reply()
        self.ext._HandleNotification(notification)
        self.assertFalse(self.owner.par.Statsvalid.eval())

    def test_disconnect_notification_fences_writes(self):
        self.handshake()
        self.ext._HandleNotification({'notify': 'disconnect', 'params': {}})
        self.assertIsNone(self.ext.Identify())
        self.assertIsNone(self.ext.GetConfig())

    def test_constants_drive_ports_and_capacity_not_deprecated_field(self):
        v = version(model='PixLite E16-S Mk3')
        c = constants(model=v['prodName'], count=16)
        self.handshake(v, c, config(count=16, expand=True))
        self.assertEqual(self.owner.seq.Port.numBlocks, 32)
        self.assertEqual(self.owner.par.Pixremainpixels.eval(), 32 * 510 - 32 * 30)
        self.assertIn('expanded: 510', self.owner.par.Pixcapacity.eval())
        self.ext.GetStatistics()
        self.reply({'statistic': STATS})
        self.assertEqual(self.owner.par.Statspwrfuse.eval(), '')

    def test_legacy_rgbw_and_actual_16_bit_encoding(self):
        self.handshake(cfg=config(color='RGBW', fmt='16BitLH', typ='Example16'))
        self.assertEqual(self.owner.par.Pixinformat.eval(), '16BitLH')
        self.assertIn('16BitHL', self.owner.par.Pixinformat.menuNames)
        self.assertIn('WRGB', self.owner.seq.Port[0].par.Portcolororder.menuNames)
        self.ext.pulse_Pixoutapply()
        payload = self.owner.socket.sent[-1]['params']['config']['pix']
        self.assertEqual(payload['inFormat'], '16BitLH')
        for key in ('freq', 'curCtrlGbl', 'curCtrlCol', 'colIntScale'):
            self.assertNotIn(key, payload)

    def test_five_channel_and_unknown_values_read_only(self):
        self.handshake(cfg=config(color='RGBWX', typ='Example16'))
        self.assertEqual(self.owner.par.Pixcolortype.eval(), 'RGBWX')
        self.assertIsNone(self.ext.SetConfig({'pix': {'gammaOn': True}}))
        self.assertIsNone(self.ext.SetTestMode('setColor', [1, 2, 3, 4]))

    def test_unsupported_capability_requests_rejected(self):
        self.handshake()
        for changes in ({'expand': True, 'pixType': 'Example16'}, {'inFormat': '16BitHL'},
                        {'colorType': 'RGBW'}, {'dataSrc': 'Aux:1'}, {'pixType': 'Unknown'}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.ext.SetConfig({'pix': changes}))

    def test_test_color_length_and_disabled_color_edit(self):
        self.handshake()
        before = len(self.owner.socket.sent)
        self.ext.par_Testcolorr(self.owner.par.Testcolorr)
        self.assertEqual(len(self.owner.socket.sent), before)
        self.ext.SetTestMode('setColor', [1, 2, 3, 4])
        self.assertEqual(self.owner.socket.sent[-1]['params']['color'], [1, 2, 3])
        self.assertIsNone(self.ext.SetTestMode('setColor', [1, 2]))
        self.assertIsNone(self.ext.SetTestMode('setColor', [1, 2, 256]))

    def test_autopatch_group_null_and_nonspanning_boundary(self):
        self.handshake()
        self.owner.par.Pixspanuni = False
        block = self.owner.seq.Port[0]
        block.par.Portstartch = 508
        block.par.Portpixels = 10
        block.par.Portnullpix = 2
        block.par.Portgroup = 2
        self.assertEqual(self.ext._CalculatePortAddressing(1), {'startUni': 3, 'startCh': 1})
        self.owner.par.Pixspanuni = True
        self.assertEqual(self.ext._CalculatePortAddressing(1), {'startUni': 2, 'startCh': 8})


class ProbeTests(unittest.TestCase):
    def test_real_loopback_no_redirect(self):
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                if self.path == '/ver':
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({'resp': 'version', 'result': version()}).encode())

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(Pixlite._probe_version(f'127.0.0.1:{server.server_port}'), version())
                self.assertEqual(paths, ['/ver'])
            finally:
                server.shutdown()


if __name__ == '__main__':
    unittest.main()
