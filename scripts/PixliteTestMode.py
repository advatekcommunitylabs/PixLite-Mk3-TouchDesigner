"""
PixliteTestMode - Test mode functionality mixin for Pixlite extension

This module provides test mode control including:
- Setting test patterns (RGBW cycle, color fade, set color)
- Syncing test mode state from device
- Parameter change handlers
"""


class PixliteTestModeMixin:
    """Test mode functionality for Pixlite extension."""

    # =========================================================================
    # Public API - Test Mode
    # =========================================================================

    def SetTestMode(self, mode, color=None, colorRes='8Bit', pixPortNum=0, pixNum=0, callback=None):
        """
        Set test mode on the device.

        Args:
            mode: 'disabled', 'rgbwCycle', 'colorFade', or 'setColor'
            color: [R, G, B, W] array for setColor mode
            colorRes: '8Bit' or '16Bit'
            pixPortNum: Port to test (0 = all)
            pixNum: Pixel to test (0 = all)
            callback: Optional callback(result, error)
        """
        if mode == 'disabled':
            return self._SendRequest('modeLive', callback=callback)

        if mode not in ('rgbwCycle', 'colorFade', 'setColor'):
            return None
        if mode == 'setColor':
            config = self.Data.get('config') or {}
            count = {'RGB': 3, 'RGBW': 4}.get(config.get('pix', {}).get('colorType'))
            max_value = {'8Bit': 255, '16Bit': 65535}.get(colorRes)
            if (count is None or max_value is None or not isinstance(color, (list, tuple))
                    or len(color) < count or any(type(v) is not int or not 0 <= v <= max_value for v in color[:count])):
                return None
        params = {'op': mode}
        if mode == 'setColor':
            params['color'] = list(color[:count])
            params['colorRes'] = colorRes
        if pixPortNum > 0:
            params['pixPortNum'] = pixPortNum
        if pixNum > 0:
            params['pixNum'] = pixNum

        return self._SendRequest('modeTestData', params=params, callback=callback)

    # =========================================================================
    # Internal Methods
    # =========================================================================

    def _ApplyTestMode(self):
        """Apply test mode settings from parameters."""
        if self._syncingFromDevice:
            return  # Don't push back while syncing from device
        if not self._connected:
            return

        mode = self.ownerComp.par.Testmode.eval()
        color = [
            int(self.ownerComp.par.Testcolorr.eval()),
            int(self.ownerComp.par.Testcolorg.eval()),
            int(self.ownerComp.par.Testcolorb.eval()),
            int(self.ownerComp.par.Testcolorw.eval()),
        ]
        colorRes = self.ownerComp.par.Testcolorres.eval()

        # Convert menu selections to API values
        pixPortNum = 0  # 0 = all
        if self.ownerComp.par.Testoutputmode.eval() == 'individual':
            pixPortNum = int(self.ownerComp.par.Testoutputnum.eval())

        pixNum = 0  # 0 = all
        if self.ownerComp.par.Testpixelmode.eval() == 'individual':
            pixNum = int(self.ownerComp.par.Testpixelnum.eval())

        self.SetTestMode(mode, color=color, colorRes=colorRes,
                         pixPortNum=pixPortNum, pixNum=pixNum)

    def _SyncTestModeFromStatus(self, status):
        """Update TD test mode parameters from device status."""
        if not status:
            return

        self._syncingFromDevice = True
        try:
            mode = status.get('mode', 'live')
            params = status.get('params', {})

            # Map device mode to parameter value
            if mode != 'testData':
                # Showing a previous test selection in playback/record mode
                # could make the next color edit unexpectedly start that test.
                self.ownerComp.par.Testmode = 'disabled'
            else:
                op_mode = params.get('op')
                if op_mode not in ('rgbwCycle', 'colorFade', 'setColor'):
                    self.ownerComp.par.Testmode = 'disabled'
                    return  # newer test modes aren't editable here
                self.ownerComp.par.Testmode = op_mode

                # Sync color if setColor mode
                if op_mode == 'setColor':
                    color = params.get('color', [])
                    if not isinstance(color, list):
                        return
                    self.ownerComp.par.Testcolorr = color[0] if len(color) > 0 else 0
                    self.ownerComp.par.Testcolorg = color[1] if len(color) > 1 else 0
                    self.ownerComp.par.Testcolorb = color[2] if len(color) > 2 else 0
                    self.ownerComp.par.Testcolorw = color[3] if len(color) > 3 else 0
                    self.ownerComp.par.Testcolorres = params.get('colorRes', '8Bit')

                # Sync filter settings
                pixPortNum = params.get('pixPortNum', 0)
                if pixPortNum == 0:
                    self.ownerComp.par.Testoutputmode = 'all'
                else:
                    self.ownerComp.par.Testoutputmode = 'individual'
                    self.ownerComp.par.Testoutputnum = pixPortNum

                pixNum = params.get('pixNum', 0)
                if pixNum == 0:
                    self.ownerComp.par.Testpixelmode = 'all'
                else:
                    self.ownerComp.par.Testpixelmode = 'individual'
                    self.ownerComp.par.Testpixelnum = pixNum
        finally:
            self._syncingFromDevice = False

    # =========================================================================
    # Parameter Change Handlers
    # =========================================================================

    def par_Testmode(self, par):
        self._ApplyTestMode()

    def par_Testcolorr(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testcolorg(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testcolorb(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testcolorw(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testcolorres(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testoutputmode(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testoutputnum(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testpixelmode(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()

    def par_Testpixelnum(self, par):
        if self.ownerComp.par.Testmode.eval() != "disabled":
            self._ApplyTestMode()
