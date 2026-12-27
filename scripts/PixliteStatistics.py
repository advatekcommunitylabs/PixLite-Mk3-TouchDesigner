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

        stats = obj(stats)
        valid = bool(stats) and isinstance(stats.get('dev'), dict) and isinstance(stats.get('pixData'), dict)
        self.ownerComp.par.Statsvalid = valid
        dev = obj(stats.get('dev'))
        temp = obj(dev.get('temp'))
        self.ownerComp.par.Statstemp = number(temp.get('current'))
        self.ownerComp.par.Statstempmin = number(temp.get('min'))
        self.ownerComp.par.Statstempmax = number(temp.get('max'))
        self.ownerComp.par.Statscpu = number(dev.get('cpu'))
        self.ownerComp.par.Statsbankvolt = numbers(dev.get('bankVolt'))

        pixData = obj(stats.get('pixData'))
        self.ownerComp.par.Statsoutfps = number(pixData.get('outFrmRate'))
        self.ownerComp.par.Statsinfps = number(pixData.get('inFrmRate'))
        self.ownerComp.par.Statsrecfps = number(pixData.get('recFrmRate'))
        self.ownerComp.par.Statsoverrun = number(pixData.get('overrun'))
        self.ownerComp.par.Statsextsync = str(pixData.get('extSync', ''))

        net = obj(stats.get('net'))
        self.ownerComp.par.Statsipaddr = string(net.get('ipAddr'))
        self.ownerComp.par.Statsnetmask = string(net.get('netmask'))
        self.ownerComp.par.Statsgateway = string(net.get('gateway'))

        capability = obj(obj(self.Data.get('constants')).get('dev'))
        pixPwrOuts = obj(stats.get('pixPwrOuts')) if capability.get('pwrOut') is True else {}
        self.ownerComp.par.Statspwrcurrent = numbers(pixPwrOuts.get('current'))
        fuseGood = pixPwrOuts.get('fuseGood')
        self.ownerComp.par.Statspwrfuse = ', '.join(
            'Good' if v is True else 'Bad' if v is False else '?' for v in fuseGood
        ) if isinstance(fuseGood, list) else ''

        diag = obj(stats.get('diag'))
        self.ownerComp.par.Statserrcount = number(diag.get('errCnt'))
        self.ownerComp.par.Statserrmsg = string(diag.get('err'))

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
