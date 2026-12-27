"""
PixliteStatistics - Statistics functionality mixin for Pixlite extension

This module provides statistics monitoring including:
- Subscribing to live statistics updates
- One-time statistics read
- Syncing statistics to TD parameters
- Parameter change handlers
"""


class PixliteStatisticsMixin:
    """Statistics functionality for Pixlite extension."""

    # =========================================================================
    # Public API - Statistics
    # =========================================================================

    def GetStatistics(self, callback=None):
        """
        Request current statistics (one-time read).
        Result stored in self.Data['statistics']
        """
        return self._SendRequest('statisticRead', params={'path': ['']}, callback=callback)

    def SubscribeStatistics(self, interval_sec=1, callback=None):
        """
        Subscribe to statistics updates.

        Args:
            interval_sec: Update interval in seconds (1-255)
            callback: Optional callback for subscription confirmation
        """
        self._statsWanted = True
        self._statsRequestEpoch += 1
        epoch = self._statsRequestEpoch
        self._subscriptions.discard('statistic')
        params = {
            'sub': True,
            'period': int(interval_sec),  # API requires integer
            'path': ['']  # Empty string = entire statistic object
        }
        def complete(result, error):
            if epoch == self._statsRequestEpoch:
                if error is None and self._statsWanted:
                    self._subscriptions.add('statistic')
                elif error:
                    self._InvalidateStatistics()
            if callback:
                callback(result, error)
        return self._SendRequest('statisticSub', params=params, callback=complete)

    def UnsubscribeStatistics(self, callback=None):
        """Unsubscribe from statistics updates."""
        self._statsWanted = False
        self._statsRequestEpoch += 1
        self._subscriptions.discard('statistic')
        self._InvalidateStatistics()
        params = {
            'sub': False,
            'path': ['']
        }
        return self._SendRequest('statisticSub', params=params, callback=callback)

    # =========================================================================
    # Internal Methods
    # =========================================================================

    def _SyncStatisticsToParams(self, stats):
        """Update TD statistics parameters from device data."""
        def obj(value):
            return value if isinstance(value, dict) else {}

        def number(value):
            return value if type(value) in (int, float) and -16777216 <= value <= 4294967295 else 0

        def string(value):
            return value if isinstance(value, str) else ''

        def numbers(value):
            if not isinstance(value, list):
                return ''
            return ', '.join(str(v) if type(v) in (int, float) else '?' for v in value)

        def publish(name, label, source, field, format_value, unavailable):
            # Preserve existing numeric Par types and their zero fallback for
            # saved networks. Explicitly label missing values so zero Celsius,
            # zero FPS, or zero errors are never confused with no measurement.
            present = field in source and source[field] is not None
            par = getattr(self.ownerComp.par, name)
            display_label = label if present else label + ' (Unavailable)'
            if par.label != display_label:
                par.label = display_label
            par.val = format_value(source[field]) if present else unavailable

        stats = obj(stats)
        valid = bool(stats) and isinstance(stats.get('dev'), dict) and isinstance(stats.get('pixData'), dict)
        self.ownerComp.par.Statsvalid = valid
        dev = obj(stats.get('dev'))
        temp = obj(dev.get('temp'))
        publish('Statstemp', 'Temperature °C', temp, 'current', number, 0)
        publish('Statstempmin', 'Temp Min °C', temp, 'min', number, 0)
        publish('Statstempmax', 'Temp Max °C', temp, 'max', number, 0)
        publish('Statscpu', 'CPU %', dev, 'cpu', number, 0)
        publish('Statsbankvolt', 'Bank Voltages (mV)', dev, 'bankVolt', numbers, '')

        pixData = obj(stats.get('pixData'))
        publish('Statsoutfps', 'Output FPS', pixData, 'outFrmRate', number, 0)
        publish('Statsinfps', 'Input FPS', pixData, 'inFrmRate', number, 0)
        publish('Statsrecfps', 'Recorded FPS', pixData, 'recFrmRate', number, 0)
        publish('Statsoverrun', 'Overruns', pixData, 'overrun', number, 0)
        publish('Statsextsync', 'External Sync', pixData, 'extSync', str, '')

        net = obj(stats.get('net'))
        publish('Statsipaddr', 'IP Address', net, 'ipAddr', string, '')
        publish('Statsnetmask', 'Netmask', net, 'netmask', string, '')
        publish('Statsgateway', 'Gateway', net, 'gateway', string, '')

        capability = obj(obj(self.Data.get('constants')).get('dev'))
        pixPwrOuts = obj(stats.get('pixPwrOuts')) if capability.get('pwrOut') is True else {}
        publish('Statspwrcurrent', 'Current (mA)', pixPwrOuts, 'current', numbers, '')

        def fuses(values):
            if not isinstance(values, list):
                return ''
            return ', '.join('Good' if v is True else 'Bad' if v is False else '?' for v in values)

        publish('Statspwrfuse', 'Fuse Status', pixPwrOuts, 'fuseGood', fuses, '')

        diag = obj(stats.get('diag'))
        publish('Statserrcount', 'Error Count', diag, 'errCnt', number, 0)
        publish('Statserrmsg', 'Last Error', diag, 'err', string, '')

    # =========================================================================
    # Parameter Change Handlers
    # =========================================================================

    def par_Statssubscribe(self, par):
        """Handle subscribe toggle change."""
        if not self._connected:
            return
        if par.eval():
            interval_sec = self.ownerComp.par.Statsinterval.eval()
            self.SubscribeStatistics(interval_sec)
        else:
            self.UnsubscribeStatistics()

    def par_Statsinterval(self, par):
        """Handle interval change - resubscribe if active."""
        if not self._connected:
            return
        if self.ownerComp.par.Statssubscribe.eval():
            interval_sec = par.eval()
            self.SubscribeStatistics(interval_sec)

    def pulse_Statsrefresh(self):
        """Manual refresh of statistics."""
        if self._connected:
            self.GetStatistics()
