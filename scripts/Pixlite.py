from json import loads, dumps
from ipaddress import IPv4Address
import traceback
import hashlib
import base64
import time
import re
from queue import Queue, Empty
from threading import Thread
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler
from urllib.parse import urlencode
from uuid import uuid4


from CallbacksExt import CallbacksExt
from TDStoreTools import StorageManager
from PixlitePars import ensurePars
from PixliteTestMode import PixliteTestModeMixin
from PixliteStatistics import PixliteStatisticsMixin
from PixlitePixelOutputs import PixlitePixelOutputsMixin
from PixlitePixelData import PixlitePixelDataMixin
from PixliteSystem import PixliteSystemMixin
from PixliteAuxPort import PixliteAuxPortMixin
from PixliteInput import PixliteInputMixin

# Only advertise the API versions whose published contracts this client implements.
_MIN_MINOR = 7
_MAX_MINOR = 9
_READ_REQUESTS = {'version', 'constantRead', 'configRead', 'statusRead', 'statisticRead'}
_STATUS_REQUESTS = {'statusRead', 'modeLive', 'modeTestData', 'identify'}
_RESULT_KEYS = {'constantRead': 'constant', 'configRead': 'config',
                'configChange': 'config', 'statusRead': 'status',
                'statisticRead': 'statistic', 'modeLive': 'status',
                'modeTestData': 'status', 'identify': 'status'}


def _api_minor(version):
    if not isinstance(version, dict) or version.get('prodFamilyName') != 'PixLite Mk3':
        raise ValueError('Not a PixLite Mk3 version response')
    if not isinstance(version.get('prodName'), str) or not version['prodName']:
        raise ValueError('Missing controller model')
    if not isinstance(version.get('fwVer'), str) or not version['fwVer']:
        raise ValueError('Missing firmware version')
    versions = version.get('apiVer')
    if not isinstance(versions, list):
        raise ValueError('Missing API version range')
    ranges = [v.get('min') for v in versions if isinstance(v, dict) and v.get('maj') == 'v1']
    if len(ranges) != 1:
        raise ValueError('No unambiguous v1 API range')
    r = ranges[0]
    if (not isinstance(r, list) or len(r) != 2 or
            any(type(x) is not int or x < 0 for x in r) or r[0] > r[1]):
        raise ValueError('Invalid API version range')
    minor = min(r[1], _MAX_MINOR)
    if minor < max(r[0], _MIN_MINOR):
        raise ValueError('No supported API version in common')
    return minor


def _mac(constants):
    dev = constants.get('dev', {})
    if not isinstance(dev, dict):
        raise ValueError('Invalid device constants')
    value = dev.get('macAddr')
    if not isinstance(value, str) or not re.fullmatch(
            r'(?:[0-9A-Fa-f]{12}|[0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5})', value):
        raise ValueError('Invalid controller MAC')
    return value.replace('-', '').upper()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Version endpoint redirected')


def _probe_version(host):
    # Direct local request, no proxy, credentials, redirects or TD objects.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open('http://' + host + '/ver', timeout=2) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('Version response too large')
    obj = loads(raw)
    if not isinstance(obj, dict) or obj.get('resp') != 'version' or 'err' in obj:
        raise ValueError('Invalid version response')
    version = obj.get('result')
    _api_minor(version)
    return version


class Pixlite(CallbacksExt, PixliteSystemMixin, PixliteAuxPortMixin, PixliteTestModeMixin, PixliteStatisticsMixin, PixlitePixelOutputsMixin, PixlitePixelDataMixin, PixliteInputMixin):
    """
    Pixlite WebSocket API Extension

    Interfaces with PixLite Mk3 LED controllers via WebSocket.
    Handles connection, authentication, request/response correlation,
    and exposes a clean public API.
    """

    def __init__(self, ownerComp):
        self.ownerComp = ownerComp

        # Ensure all custom parameters exist
        ensurePars(ownerComp)

        # Wire the Input page to the internal POP send-chain (select1 ->
        # dmxfixture1 -> dmxout1). Runs after ensurePars so the params exist.
        try:
            self._SetupInput()
        except:
            self.ownerComp.addScriptError(traceback.format_exc() +
                    "Error in _SetupInput. See textport.")
            print(traceback.format_exc())

        # Initialize callbacks
        self.callbackDat = self.ownerComp.par.Callbackdat.eval()
        try:
            CallbacksExt.__init__(self, ownerComp)
        except:
            self.ownerComp.addScriptError(traceback.format_exc() +
                    "Error in CallbacksExt __init__. See textport.")
            print()
            print("Error initializing callbacks - " + self.ownerComp.path)
            print(traceback.format_exc())

        # Run onInit callback
        try:
            self.DoCallback('onInit', {'ownerComp': self.ownerComp})
        except:
            self.ownerComp.addScriptError(traceback.format_exc() +
                    "Error in custom onInit callback. See textport.")
            print(traceback.format_exc())

        # Data storage component
        self.dataComp = ownerComp.op('data')

        # Stored items (persistent across saves)
        storedItems = [
            {'name': 'Data', 'default': {
                'config': None,
                'status': None,
                'statistics': None,
                'constants': None,
                'version': None
            }, 'readOnly': False, 'property': True, 'dependable': True},
        ]
        self.stored = StorageManager(self, self.dataComp, storedItems)

        # WebSocket DAT reference
        self.websocketDat = ownerComp.op('websocket')

        # Message ID counter for request/response correlation
        self._messageId = uuid4().int & 0xffffffff

        # Pending requests awaiting responses: {id: {callback, timestamp, request_type}}
        self._pendingRequests = {}

        self._connected = False  # authenticated, identity and config confirmed
        self._connecting = False
        self._socketOpen = False
        self._configFresh = False
        self._generation = 0
        self._instanceToken = uuid4().hex
        self.ownerComp.store("_pixliteSession", self._instanceToken)
        self._awaitingSocket = False
        self._configRefreshPending = False
        self._closing = False
        self._statSerial = 0
        self._statusEpoch = 0
        self._subscriptions = set()
        self._statsWanted = False
        self._statsRequestEpoch = 0
        self._serverDisconnecting = False
        self._syncingFromDevice = False
        self._sessionTarget = None
        self._expectedMac = None
        self._version = None
        self._probe = None
        self._reconnectPending = False

        # Stored snapshots are not proof of an active or newly authenticated
        # socket. Close any previous DAT session on extension reinitialisation.
        self.websocketDat.par.active = False
        self._ClearSnapshots()
        self._UpdateConnectionStatus('Disconnected')

        if self.ownerComp.par.Autoconnect.eval():
            generation = self._generation
            run(lambda: self._ConnectIfCurrent(generation), delayMilliSeconds=500, wallTime=True)

    # =========================================================================
    # Internal Helper Methods
    # =========================================================================

    def _NextMessageId(self):
        while True:
            self._messageId = self._messageId % 4294967295 + 1
            if self._messageId not in self._pendingRequests:
                return self._messageId

    def _OwnsComponent(self):
        return self.ownerComp.fetch("_pixliteSession", None) == self._instanceToken

    def _ConnectionInputs(self):
        par = self.ownerComp.par
        return (par.Websocketnetaddress.eval().strip(), par.Username.eval(),
                par.Password.eval())

    def _BuildWebSocketUrl(self):
        host, user, password = self._sessionTarget
        query = {'user': user}
        auth_required = self._version.get('authReqd') if user == 'admin' else (
            self._version.get('operUser', {}).get('authReqd'))
        if type(auth_required) is not bool:
            raise ValueError('Invalid authentication capability')
        if auth_required:
            if not password:
                raise ValueError('Password required')
            query['auth'] = base64.urlsafe_b64encode(
                hashlib.sha256(password.encode('utf-8')).digest()
            ).rstrip(b'=').decode('ascii')
        return f"ws://{host}/v1.{_api_minor(self._version)}?{urlencode(query)}"

    def _ClearSnapshots(self):
        self._configFresh = False
        for key in ('config', 'status', 'statistics', 'constants', 'version'):
            self.Data[key] = None
        self._InvalidateStatistics()
        self._InvalidateStatus()

    def _InvalidateStatus(self):
        self._statusEpoch += 1
        self.Data['status'] = None
        self._DisarmTestMode()

    def _InvalidateStatistics(self):
        self._statSerial += 1
        self.Data['statistics'] = None
        self._SyncStatisticsToParams(None)

    def _PublishStatistics(self, stats):
        if (not isinstance(stats, dict) or not isinstance(stats.get('dev'), dict)
                or not isinstance(stats.get('pixData'), dict)):
            raise ValueError('Invalid statistics object')
        # Validate the public statistics fields displayed by this component.
        # Missing optional metrics aren't measurements, and unknown fields stay
        # untouched in the original statistic object.
        def numeric(v):
            return type(v) in (int, float) and -16777216 <= v <= 4294967295

        def unsigned(v):
            return type(v) is int and 0 <= v <= 4294967295

        def ipv4(v):
            # Table 69 uses dotted-decimal IPv4 strings, including 0.0.0.0.
            # Don't accept integer input, shorthand, CIDR, IPv6 or bad octets.
            if not isinstance(v, str):
                return False
            try:
                IPv4Address(v)
                return True
            except ValueError:
                return False

        def array(values, size, validate):
            return (isinstance(values, list) and
                    (type(size) is not int or len(values) == size) and
                    all(validate(v) for v in values))

        capability = (self.Data.get('constants') or {}).get('dev', {})
        dev, pixels = stats['dev'], stats['pixData']
        temp = dev.get('temp', {})
        temp_fields = ('current', 'min', 'max')
        pixel_fields = ('inFrmRate', 'outFrmRate', 'recFrmRate', 'overrun')
        if (not isinstance(temp, dict)
                or any(not numeric(temp[k]) for k in temp_fields if k in temp)
                or ('cpu' in dev and (not numeric(dev['cpu']) or not 0 <= dev['cpu'] <= 100))
                or ('bankVolt' in dev and not array(dev['bankVolt'], capability.get('pwrBanksIn'), unsigned))
                or any(not unsigned(pixels[k]) for k in pixel_fields if k in pixels)
                or ('extSync' in pixels and type(pixels['extSync']) is not bool)
                or not (any(k in temp for k in temp_fields) or 'cpu' in dev or dev.get('bankVolt'))
                or not any(k in pixels for k in (*pixel_fields, 'extSync'))):
            raise ValueError('Malformed or empty statistics value')
        # Omitted diagnostics are unavailable; malformed present fields must
        # not appear as a healthy zero error count.
        diag = stats.get('diag', {})
        net = stats.get('net', {})
        if (not isinstance(diag, dict)
                or ('errCnt' in diag and not unsigned(diag['errCnt']))
                or ('err' in diag and not isinstance(diag['err'], str))
                or not isinstance(net, dict)
                or any(not ipv4(net[k])
                       for k in ('ipAddr', 'netmask', 'gateway') if k in net)):
            raise ValueError('Malformed diagnostics or network statistics')
        # The power arrays refer to physical ports, not expanded data outputs.
        if capability.get('pwrOut') is True:
            power = stats.get('pixPwrOuts', {})
            ports = capability['pixPorts']
            if (not isinstance(power, dict)
                    or ('current' in power and not array(power['current'], ports, unsigned))
                    or ('fuseGood' in power and not array(power['fuseGood'], ports, lambda v: type(v) is bool))):
                raise ValueError('Malformed power statistics')
        self._SyncStatisticsToParams(stats)
        self.Data['statistics'] = stats
        self._statSerial += 1
        serial = self._statSerial
        generation = self._generation
        ttl = max(10, int(self.ownerComp.par.Statsinterval.eval()) * 2 + 2)
        run(lambda: self._ExpireStatistics(generation, serial), delayMilliSeconds=ttl * 1000, wallTime=True)

    def _ExpireStatistics(self, generation, serial):
        if self._OwnsComponent() and generation == self._generation and serial == self._statSerial:
            self._InvalidateStatistics()

    def _CheckTarget(self):
        if not self._OwnsComponent():
            return False
        if self._sessionTarget is not None and self._ConnectionInputs() != self._sessionTarget:
            self.Disconnect()
            self._UpdateConnectionStatus('Connection settings changed; reconnect manually')
            return False
        return True

    def _ExpireRequest(self, msg_id, generation):
        if not self._OwnsComponent() or generation != self._generation:
            return
        pending = self._pendingRequests.pop(msg_id, None)
        if pending:
            self._CompleteError(pending, {'code': -1, 'msg': 'Request timed out'})

    def _CompleteError(self, pending, error):
        if pending['request_type'] in ('constantRead', 'configRead', 'configChange'):
            self._configFresh = False
        if pending['request_type'] == 'constantRead':
            self.Data['constants'] = None
        if pending['request_type'] == 'statisticRead':
            self._InvalidateStatistics()
        if (pending['request_type'] in _STATUS_REQUESTS and
                pending.get('status_epoch') == self._statusEpoch):
            self._InvalidateStatus()
        if pending['callback']:
            try:
                pending['callback'](None, error)
            except Exception:
                print('PixLite: request callback failed')
        self._OnError(pending['request_type'], error)
        self._RefreshIfPending(pending['request_type'])

    def _SendRequest(self, request_name, params=None, callback=None):
        def reject(message):
            error = {'code': -1, 'msg': message}
            if callback:
                callback(None, error)
            self._OnError(request_name, error)
            return None

        if not self._socketOpen or self._serverDisconnecting or not self._CheckTarget():
            return reject('Not connected')
        if request_name not in _READ_REQUESTS and (not self._connected or not self._configFresh or self._configRefreshPending
                or any(p['request_type'] == 'constantRead' for p in self._pendingRequests.values())):
            return reject('Wait for a fresh controller configuration')
        if request_name == 'configRead' and any(p['request_type'] in ('configRead', 'configChange') for p in self._pendingRequests.values()):
            self._configRefreshPending = True
            return reject('Configuration refresh already in progress')
        if request_name == 'configChange' and not self._CanChangeConfig(params):
            return reject('Pixel format or capabilities are not supported by this editor')
        if request_name == 'modeTestData' and not self._ValidTestFilters(params):
            return reject('Test filter is outside the confirmed controller capabilities')
        if len(self._pendingRequests) >= 256:
            return reject('Too many pending requests')

        msg_id = self._NextMessageId()
        message = {'req': request_name, 'id': msg_id}
        if params is not None:
            message['params'] = params
        if request_name in ('configRead', 'configChange'):
            self._configFresh = False

        pending = {'callback': callback, 'request_type': request_name, 'deadline': time.monotonic() + 5}
        if request_name in _STATUS_REQUESTS:
            self._statusEpoch += 1
            pending['status_epoch'] = self._statusEpoch
            if request_name != 'statusRead':
                # Wait for the acknowledgement before another parameter edit
                # can reapply a test. Do not change the user's selection here.
                self.Data['status'] = None
        self._pendingRequests[msg_id] = pending
        generation = self._generation
        try:
            sent = self.websocketDat.sendText(dumps(message, separators=(',', ':'), allow_nan=False))
            # TouchDesigner's WebsocketDAT returns a negative value on error.
            if type(sent) is int and sent < 0:
                raise OSError('WebSocket send failed')
        except Exception:
            unsent = self._pendingRequests.pop(msg_id, None)
            if unsent is not None:
                self._CompleteError(unsent, {'code': -1, 'msg': 'Request send failed'})
            return None
        run(lambda: self._ExpireRequest(msg_id, generation), delayMilliSeconds=5000, wallTime=True)
        return msg_id

    def _CanChangeConfig(self, params):
        # This editor has an RGB/RGBW UI and does not expose five-channel
        # color order, gamma or test controls. Never write a truncated config.
        config = self.Data.get('config') or {}
        pix = config.get('pix', {})
        if (pix.get('colorType') not in ('RGB', 'RGBW') or pix.get('inFormat') not in ('8Bit', '16BitHL', '16BitLH')
                or pix.get('dataSrc') not in ('Art-Net', 'sACN')
                or pix.get('liveIntSrc', '') not in ('', 'Art-Net', 'sACN')
                or self._PixelType(pix.get('pixType')) is None):
            return False
        if not isinstance(params, dict):
            return False
        update = params.get('config', {})
        if not isinstance(update, dict):
            return False
        if 'pix' in update:
            fields = update['pix']
            if not isinstance(fields, dict):
                return False
            selected = dict(pix, **fields)
            capability = self._PixelType(selected.get('pixType'))
            if not capability:
                return False
            if (selected.get('colorType') not in ('RGB', 'RGBW') or selected.get('colorType') not in capability.get('colorTypes', [])
                    or selected.get('dataSrc') not in ('Art-Net', 'sACN')
                    or selected.get('liveIntSrc', '') not in ('', 'Art-Net', 'sACN')):
                return False
            fmt = selected.get('inFormat')
            if fmt not in ('8Bit', '16BitHL', '16BitLH') or (fmt != '8Bit' and capability.get('bitRes', 0) <= 8):
                return False
            if selected.get('expand') and capability.get('canExpand') is not True:
                return False
        if 'auxPort' in update:
            def first(obj, name, default):
                values = obj.get(name)
                return values[0] if isinstance(values, list) and values else default
            aux = config.get('auxPort', {})
            fields = update['auxPort']
            if not isinstance(fields, dict):
                return False
            if self.Data['constants']['dev'].get('auxPorts', 0) == 0:
                return False
            for key, supported in (('colorType', ('RGB', 'RGBW')), ('inFormat', ('8Bit', '16BitHL', '16BitLH')),
                                   ('dataSrc', ('', 'Art-Net', 'sACN')), ('liveIntSrc', ('', 'Art-Net', 'sACN'))):
                if first(aux, key, supported[0]) not in supported or first(fields, key, supported[0]) not in supported:
                    return False
        if 'pixPort' in update:
            if not isinstance(update['pixPort'], dict):
                return False
            color = (update.get('pix', {}) or {}).get('colorType', pix['colorType'])
            orders = update['pixPort'].get('colorOrder', [])
            if not isinstance(orders, list) or any(not isinstance(v, str) or sorted(v) != sorted(color) for v in orders):
                return False
        return True

    def _HandleResponse(self, data):
        msg_id = data.get('id')
        if type(msg_id) is not int:
            return
        pending = self._pendingRequests.get(msg_id)
        if not pending:
            return
        self._pendingRequests.pop(msg_id)
        if time.monotonic() >= pending['deadline']:
            self._CompleteError(pending, {'code': -1, 'msg': 'Request timed out'})
            return
        request_type = pending['request_type']
        error = None
        if data.get('resp') != request_type or ('err' in data and 'result' in data):
            error = {'code': -1, 'msg': 'Invalid response envelope'}
        elif 'err' in data:
            err = data['err']
            error = err if (isinstance(err, dict) and type(err.get('code')) is int
                            and isinstance(err.get('msg'), str)) else {
                'code': -1, 'msg': 'Invalid error response'}
        else:
            result = data.get('result', {})
            if not isinstance(result, dict):
                error = {'code': -1, 'msg': 'Invalid result object'}
            elif request_type in _RESULT_KEYS and not isinstance(result.get(_RESULT_KEYS[request_type]), dict):
                error = {'code': -1, 'msg': 'Missing response object'}
        if error is not None:
            self._CompleteError(pending, error)
            return
        if request_type in _STATUS_REQUESTS and pending.get('status_epoch') != self._statusEpoch:
            # A newer notification or request is authoritative. During the
            # handshake, a valid newer status can satisfy the initial read.
            if request_type == 'statusRead' and self._connecting and self.Data.get('status') is not None:
                result = dict(result, status=self.Data['status'])
            else:
                self._CompleteError(pending, {'code': -1, 'msg': 'Status response superseded'})
                return
        try:
            self._OnResponse(request_type, result)
        except Exception:
            self._CompleteError(pending, {'code': -1, 'msg': 'Invalid response content'})
            return
        if pending['callback']:
            try:
                pending['callback'](result, None)
            except Exception:
                print('PixLite: request callback failed')
        self._RefreshIfPending(request_type)

    def _RefreshIfPending(self, request_type):
        if request_type in ('configRead', 'configChange') and self._connected and self._configRefreshPending:
            self._configRefreshPending = False
            self.GetConfig()

    def _HandleNotification(self, data):
        notify_type = data.get('notify')
        params = data.get('params', {})
        if (notify_type == 'statusChange' and self._socketOpen and
                (self._connecting or self._connected) and not self._serverDisconnecting):
            self._statusEpoch += 1
            try:
                self._AcceptStatus(params.get('status') if isinstance(params, dict) else None)
            except Exception:
                self._InvalidateStatus()
                return
            self.DoCallback('onStatusChanged', {'ownerComp': self.ownerComp, 'status': self.Data['status']})
            return
        if not isinstance(notify_type, str) or not isinstance(params, dict):
            return
        if notify_type == 'disconnect':
            self._serverDisconnecting = True
            self._configFresh = False
            self._InvalidateStatistics()
            self._InvalidateStatus()
            self.DoCallback('onServerDisconnect', {
                'ownerComp': self.ownerComp, 'reason': params.get('reason', 'unknown')
            })
            # Do not attempt any more writes while awaiting the close event.
            self._configFresh = False
            return
        if not self._connected or self._serverDisconnecting:
            return
        if notify_type == 'statisticSub':
            if not self._statsWanted or 'statistic' not in self._subscriptions:
                return
            try:
                self._PublishStatistics(params.get('statistic'))
            except ValueError:
                self._InvalidateStatistics()
                return
            self.DoCallback('onStatistics', {
                'ownerComp': self.ownerComp, 'statistics': self.Data['statistics']
            })
        elif notify_type == 'configChange':
            # Refresh the full configuration rather than merging partial values.
            if any(p['request_type'] in ('configRead', 'configChange') for p in self._pendingRequests.values()):
                self._configRefreshPending = True
                self._configFresh = False
            else:
                self.GetConfig()
            self.DoCallback('onConfigChanged', {'ownerComp': self.ownerComp, 'params': params})
        else:
            self.DoCallback('onNotification', {
                'ownerComp': self.ownerComp, 'type': notify_type, 'params': params
            })

    def _AcceptStatus(self, status):
        if (not isinstance(status, dict) or not isinstance(status.get('mode'), str)
                or not status['mode']
                or ('params' in status and not isinstance(status['params'], dict))):
            raise ValueError('Invalid controller status')
        if status['mode'] == 'testData':
            params = status.get('params', {})
            if not isinstance(params.get('op'), str) or not params['op']:
                raise ValueError('Invalid test operation')
            if params['op'] == 'setColor':
                color = params.get('color')
                max_value = {'8Bit': 255, '16Bit': 65535}.get(params.get('colorRes', '8Bit'))
                configured = (self.Data.get('config') or {}).get('pix', {}).get('colorType')
                expected = {'RGB': 3, 'RGBW': 4, 'RGBWX': 5}.get(configured, 3)
                if (not isinstance(color, list) or not expected <= len(color) <= 5
                        or max_value is None
                        or any(type(v) is not int or not 0 <= v <= max_value for v in color)):
                    raise ValueError('Malformed test color')
            if not self._ValidTestFilters(params):
                raise ValueError('Test filter is outside the confirmed controller capabilities')
        self._SyncTestModeFromStatus(status)
        self.Data['status'] = status

    def _AcceptConstants(self, constants):
        dev = constants.get('dev', {})
        if (not isinstance(dev, dict) or dev.get('prodFamilyName') != 'PixLite Mk3'
                or dev.get('prodName') != self._version['prodName']
                or type(dev.get('pixPorts')) is not int or not 1 <= dev['pixPorts'] <= 255
                or type(dev.get('maxPixUnis')) is not int or not 0 <= dev['maxPixUnis'] <= 255
                or not isinstance(constants.get('pixTypes'), list)):
            raise ValueError('Invalid controller constants')
        identity = _mac(constants)
        if self._expectedMac is not None and identity != self._expectedMac:
            self.Disconnect()
            self._UpdateConnectionStatus('Controller identity changed; reconnect manually')
            raise ValueError('Controller identity changed')
        self._expectedMac = identity
        self._configFresh = False
        self.Data['constants'] = constants
        if not any(isinstance(pt, dict) and isinstance(pt.get('pixType'), str)
                and self._PixelType(pt['pixType']) for pt in constants['pixTypes']):
            raise ValueError('No valid pixel capabilities')
        self.PopulatePixelTypeMenu()
        self.UpdatePortCount()

    def _AcceptConfig(self, config):
        if not isinstance(config, dict) or any(not isinstance(config.get(k), dict)
                for k in ('dev', 'net', 'pix', 'pixPort')):
            raise ValueError('Invalid controller configuration')
        pix = config['pix']
        if (not all(isinstance(pix.get(k), str) for k in ('pixType', 'colorType', 'inFormat'))
                or type(pix.get('expand')) is not bool):
            raise ValueError('Invalid pixel configuration')
        # Don't fill absent active-port arrays with defaults, then write those
        # defaults back to the controller. Ignore unknown future fields.
        known = ('desc', 'startUni', 'startCh', 'pixCount', 'nullPix', 'zigZag',
                 'group', 'intensity', 'reverse', 'colorOrder')
        count = self.Data['constants']['dev']['pixPorts'] * (2 if pix['expand'] else 1)
        for name in known:
            values = config['pixPort'].get(name)
            expected = str if name in ('desc', 'colorOrder') else (bool if name == 'reverse' else int)
            if (not isinstance(values, list) or len(values) < count or
                    any(type(v) is not expected for v in values[:count])):
                raise ValueError('Invalid active port array')
        if 'auxPort' in config and not isinstance(config['auxPort'], dict):
            raise ValueError('Invalid auxiliary configuration')
        self._UpdateDeviceInfo(config)
        self._SyncSystemConfigFromDevice(config)
        self._SyncAuxPortConfigFromDevice(config)
        self._SyncPixelConfigFromDevice(config)
        self._SyncPixelDataFromDevice(config)
        self.Data['config'] = config
        self._configFresh = True
        # A configuration change can narrow the bounds of an earlier test.
        status = self.Data.get('status') or {}
        if status.get('mode') == 'testData' and not self._ValidTestFilters(status.get('params')):
            self._InvalidateStatus()

    def _OnResponse(self, response_type, result):
        if response_type in ('configRead', 'configChange'):
            self._AcceptConfig(result['config'])
            name = 'onConfigRead' if response_type == 'configRead' else 'onConfigChangeResponse'
            self.DoCallback(name, {'ownerComp': self.ownerComp, 'config': self.Data['config'], 'result': result})
        elif response_type == 'constantRead':
            self._AcceptConstants(result['constant'])
            self.DoCallback('onConstantsRead', {'ownerComp': self.ownerComp, 'constants': self.Data['constants']})
        elif response_type == 'version':
            if (_api_minor(result) != _api_minor(self._version) or
                    any(result[k] != self._version[k] for k in ('prodName', 'fwVer'))):
                raise ValueError('Controller changed during connection')
            self.Data['version'] = result
            self.DoCallback('onVersionRead', {'ownerComp': self.ownerComp, 'version': result})
        elif response_type == 'statisticRead':
            self._PublishStatistics(result['statistic'])
            self.DoCallback('onStatisticsRead', {'ownerComp': self.ownerComp, 'statistics': self.Data['statistics']})
        elif response_type in ('statusRead', 'modeLive', 'modeTestData', 'identify'):
            self._AcceptStatus(result['status'])
            name = 'onIdentify' if response_type == 'identify' else 'onStatusRead'
            self.DoCallback(name, {'ownerComp': self.ownerComp, 'status': self.Data['status'], 'result': result})

    def _OnError(self, request_type, error):
        print(f"PixLite API Error [{request_type}]: {error.get('code', -1)}")
        self.DoCallback('onError', {
            'ownerComp': self.ownerComp, 'requestType': request_type, 'error': error
        })

    def _UpdateConnectionStatus(self, status):
        """Update the connection status parameter."""
        try:
            self.ownerComp.par.Connectionstatus.val = status
        except:
            pass

    def _UpdateDeviceInfo(self, config):
        """Extract device info from config."""
        # Could update a device name parameter if we add one
        pass

    # =========================================================================
    # WebSocket Callbacks (called from websocket_callbacks DAT)
    # =========================================================================

    def _Handshake(self, index, result=None, error=None):
        if not self._connecting or not self._socketOpen:
            return
        if error:
            self.Disconnect()
            self._UpdateConnectionStatus('Controller handshake failed; reconnect manually')
            return
        requests = (self.GetVersion, self.GetConstants, self.GetConfig, self.GetStatus)
        if index < len(requests):
            requests[index](lambda result, error: self._Handshake(index + 1, result, error))
            return
        self._connected = True
        self._connecting = False
        self._UpdateConnectionStatus('Connected')
        self._RefreshIfPending('configRead')
        if self.ownerComp.par.Statssubscribe.eval():
            self.SubscribeStatistics(self.ownerComp.par.Statsinterval.eval())
        self.DoCallback('onConnect', {'ownerComp': self.ownerComp})

    def onConnectWebsocket(self, dat):
        if not self._awaitingSocket or not self._connecting or self._socketOpen or not self._CheckTarget():
            return
        self._awaitingSocket = False
        self._socketOpen = True
        self._UpdateConnectionStatus('Checking controller...')
        self._Handshake(0)

    def _ResetConnection(self):
        self._generation += 1
        self._connected = False
        self._connecting = False
        self._socketOpen = False
        self._reconnectPending = False
        self._awaitingSocket = False
        self._configRefreshPending = False
        self._probe = None
        pending = list(self._pendingRequests.values())
        self._pendingRequests.clear()
        self._subscriptions.clear()
        self._statsWanted = False
        self._statsRequestEpoch += 1
        self._serverDisconnecting = False
        self._ClearSnapshots()
        self._UpdateConnectionStatus('Disconnected')
        for item in pending:
            self._CompleteError(item, {'code': -1, 'msg': 'Disconnected'})

    def onDisconnectWebsocket(self, dat):
        if not self._OwnsComponent() or not (self._socketOpen or self._awaitingSocket):
            return
        was_connected = self._connected
        target = self._sessionTarget
        should_reconnect = was_connected and self.ownerComp.par.Reconnect.eval()
        self._ResetConnection()
        self.DoCallback('onDisconnect', {'ownerComp': self.ownerComp})
        if should_reconnect and target == self._ConnectionInputs():
            delay = max(0, self.ownerComp.par.Reconnectdelay.eval())
            generation = self._generation
            self._reconnectPending = True
            self._UpdateConnectionStatus(f'Reconnecting in {delay}s...')
            run(lambda: self._ConnectIfCurrent(generation, True), delayMilliSeconds=int(delay * 1000), wallTime=True)

    def onReceiveTextWebsocket(self, dat, rowIndex, message):
        if not self._socketOpen or self._serverDisconnecting or not self._CheckTarget():
            return
        try:
            data = loads(message)
            if not isinstance(data, dict):
                return
            if 'resp' in data or 'err' in data:
                self._HandleResponse(data)
            elif 'notify' in data:
                self._HandleNotification(data)
            else:
                self.DoCallback('onMessage', {'ownerComp': self.ownerComp, 'message': data})
        except Exception:
            # Don't log arbitrary received messages (could contain credentials).
            print('PixLite: invalid WebSocket message')

    def onReceiveBinaryWebsocket(self, dat, contents):
        """Called when binary data is received."""
        self.DoCallback('onBinaryMessage', {
            'ownerComp': self.ownerComp,
            'contents': contents
        })

    def onReceivePingWebsocket(self, dat, contents):
        """Called when a ping is received - respond with pong."""
        dat.sendPong(contents)

    def onReceivePongWebsocket(self, dat, contents):
        """Called when a pong is received."""
        pass

    def onMonitorMessageWebsocket(self, dat, message):
        # Monitor text can contain the authenticated URL; never print it.
        if self._connecting and 'connecting' in message.lower():
            self._UpdateConnectionStatus('Connecting...')

    # =========================================================================
    # Public API Methods - Connection
    # =========================================================================

    def _ConnectIfCurrent(self, generation, reconnecting=False):
        if self._OwnsComponent() and generation == self._generation:
            self.Connect(_reconnecting=reconnecting)

    def Connect(self, _reconnecting=False):
        if not self._OwnsComponent() or self._closing or self._connected or self._connecting:
            return
        if _reconnecting and self._sessionTarget != self._ConnectionInputs():
            self._reconnectPending = False
            return
        if not _reconnecting:
            self._expectedMac = None
        self._generation += 1
        generation = self._generation
        self._sessionTarget = self._ConnectionInputs()
        self._reconnectPending = False
        self._connecting = True
        self._UpdateConnectionStatus('Checking API version...')
        host, user, _password = self._sessionTarget
        if (not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?', host)
                or '..' in host or user not in ('admin', 'oper')):
            self.Disconnect()
            self._UpdateConnectionStatus('Invalid controller address or user')
            return
        result = Queue(maxsize=1)
        self._probe = (generation, time.monotonic() + 4, result)

        def worker():
            try:
                result.put((_probe_version(host), None))
            except Exception:
                result.put((None, 'Version check failed or unsupported API'))

        Thread(target=worker, daemon=True).start()
        run(lambda: self._PollProbe(generation), delayMilliSeconds=50, wallTime=True)

    def _PollProbe(self, generation):
        if not self._OwnsComponent() or generation != self._generation or self._probe is None or not self._CheckTarget():
            return
        _, deadline, result = self._probe
        try:
            version, error = result.get_nowait()
        except Empty:
            if time.monotonic() >= deadline:
                self.Disconnect()
                self._UpdateConnectionStatus('Version check timed out')
                return
            run(lambda: self._PollProbe(generation), delayMilliSeconds=50, wallTime=True)
            return
        self._probe = None
        if error:
            self.Disconnect()
            self._UpdateConnectionStatus(error)
            return
        self._version = version
        try:
            if self._sessionTarget[1] == 'oper' and (
                    not isinstance(version.get('operUser'), dict)
                    or version['operUser'].get('en') is not True):
                raise ValueError('Operator user disabled')
            url = self._BuildWebSocketUrl()
            self.ownerComp.par.Apiversion.val = f'v1.{_api_minor(version)}'
            self.websocketDat.par.netaddress = url
            self._awaitingSocket = True
            self.websocketDat.par.active = True
        except (ValueError, TypeError, KeyError, AttributeError):
            self.Disconnect()
            self._UpdateConnectionStatus('Version or authentication settings invalid')
            return
        run(lambda: self._ExpireConnect(generation), delayMilliSeconds=6000, wallTime=True)

    def _ExpireConnect(self, generation):
        if self._OwnsComponent() and generation == self._generation and self._connecting and not self._socketOpen:
            self.Disconnect()
            self._UpdateConnectionStatus('WebSocket connection timed out')

    def Disconnect(self):
        # Invalidate locally before deactivating the DAT (which may call close).
        if not self._OwnsComponent() or self._closing:
            return
        self._closing = True
        try:
            self._ResetConnection()
            self.websocketDat.par.active = False
            self._sessionTarget = None
        finally:
            self._closing = False

    def IsConnected(self):
        return self._connected and self._CheckTarget()

    # =========================================================================
    # Public API Methods - Data Retrieval
    # =========================================================================

    def GetConfig(self, callback=None):
        """
        Request full device configuration.
        Result stored in self.Data['config']
        """
        return self._SendRequest('configRead', params={'path': ['']}, callback=callback)

    def GetStatus(self, callback=None):
        """
        Request device status.
        Result stored in self.Data['status']
        """
        return self._SendRequest('statusRead', params={'path': ['']}, callback=callback)

    def GetConstants(self, callback=None):
        """
        Request device constants (model, capabilities, etc.).
        Result stored in self.Data['constants']
        """
        return self._SendRequest('constantRead', params={'path': ['']}, callback=callback)

    def GetVersion(self, callback=None):
        """
        Request API version info.
        Result stored in self.Data['version']
        """
        return self._SendRequest('version', callback=callback)

    # =========================================================================
    # Public API Methods - Device Control
    # =========================================================================

    def SetConfig(self, config_changes, action='apply', callback=None):
        """
        Update device configuration.

        Args:
            config_changes: Dict of configuration values to change
            action: 'apply' (temp), 'save' (permanent), or 'revert'
            callback: Optional callback(result, error)
        """
        params = {
            'action': action,
            'config': config_changes
        }
        return self._SendRequest('configChange', params=params, callback=callback)

    def SaveConfig(self, callback=None):
        """Save current running configuration to non-volatile memory."""
        params = {'action': 'save'}
        return self._SendRequest('configChange', params=params, callback=callback)

    def RevertConfig(self, callback=None):
        """Revert to last saved configuration."""
        params = {'action': 'revert'}
        return self._SendRequest('configChange', params=params, callback=callback)

    def Identify(self, duration=5, callback=None):
        """
        Flash device LED for identification.

        Args:
            duration: How long to flash in seconds (1-120), or 121 for continuous
            callback: Optional callback(result, error)
        """
        params = {'duration': duration}
        return self._SendRequest('identify', params=params, callback=callback)

    def Refresh(self):
        """Re-fetch all device data (config, status, constants)."""
        if not self._connected:
            print("Pixlite: Not connected, cannot refresh")
            return
        def refreshed(result, error):
            if error is None and self._connected:
                self.GetConfig()
                self.GetStatus()
        self.GetConstants(refreshed)

    def Restart(self, callback=None):
        """Restart the device."""
        return self._SendRequest('restart', callback=callback)

    # =========================================================================
    # Public API Methods - Raw Access
    # =========================================================================

    def SendRequest(self, request_name, params=None, callback=None):
        """
        Send a raw API request for advanced use cases.

        Args:
            request_name: API method name
            params: Optional parameters dict
            callback: Optional callback(result, error)

        Returns:
            message_id
        """
        return self._SendRequest(request_name, params, callback)

    # =========================================================================
    # Pulse Parameter Handlers
    # =========================================================================

    def pulse_Connect(self):
        """Handle Connect pulse parameter."""
        self.Connect()

    def pulse_Disconnect(self):
        """Handle Disconnect pulse parameter."""
        self.Disconnect()

    def pulse_Refresh(self):
        """Handle Refresh pulse parameter."""
        self.Refresh()

    def pulse_Identify(self):
        """Handle Identify pulse parameter."""
        if self._connected:
            self.Identify(duration=5)
        else:
            print("Pixlite: Not connected, cannot identify")

