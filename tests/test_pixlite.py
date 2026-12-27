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
                    'auxPorts': 1, 'pwrOut': count == 4, 'maxPixs': 1020},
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


STATS = {'dev': {'temp': {'current': 0, 'min': 0, 'max': 20}, 'cpu': 12},
         'pixData': {'outFrmRate': 40}, 'pixPwrOuts': {'current': [120, 125], 'fuseGood': [True, False]}}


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
        self.assertEqual(self.owner.par.Statspwrfuse.eval(), 'Good, Bad')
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
