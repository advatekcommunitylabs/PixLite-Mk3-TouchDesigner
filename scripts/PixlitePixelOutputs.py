"""
PixlitePixelOutputs - Pixel output configuration mixin for Pixlite extension

This module provides pixel output configuration including:
- Global pixel settings (pixel type, color type, gamma, etc.)
- Syncing pixel config from device
- Parameter change handlers
- Dynamic pixel type menu population from device constants
"""


from itertools import permutations


class PixlitePixelOutputsMixin:
    """Pixel output configuration for Pixlite extension."""

    # =========================================================================
    # Public API - Pixel Configuration
    # =========================================================================

    def SetPixelConfig(self, config, save=False, callback=None):
        """
        Apply pixel output configuration changes.

        Args:
            config: Dict of pix configuration values to change
            save: If True, save to non-volatile memory
            callback: Optional callback(result, error)
        """
        action = 'save' if save else 'apply'
        params = {
            'action': action,
            'config': {'pix': config}
        }
        return self._SendRequest('configChange', params=params, callback=callback)

    def _PixelType(self, name):
        constants = self.Data.get('constants') or {}
        matches = [pt for pt in constants.get('pixTypes', [])
                   if isinstance(pt, dict) and pt.get('pixType') == name]
        if len(matches) != 1:
            return None
        pt = matches[0]
        if (not isinstance(pt.get('colorTypes'), list) or
                any(not isinstance(v, str) for v in pt['colorTypes']) or
                type(pt.get('bitRes')) is not int or pt['bitRes'] <= 0 or
                type(pt.get('canExpand')) is not bool or
                type(pt.get('pixMax')) is not int or pt['pixMax'] <= 0 or
                type(pt.get('pixMaxExp')) is not int or pt['pixMaxExp'] < 0):
            return None
        return pt

    def PopulatePixelTypeMenu(self):
        constants = self.Data.get('constants') or {}
        names = list(dict.fromkeys(pt['pixType'] for pt in constants.get('pixTypes', [])
                     if isinstance(pt, dict) and isinstance(pt.get('pixType'), str)
                     and pt['pixType'] and self._PixelType(pt['pixType'])))
        if names:
            self.ownerComp.par.Pixtype.menuNames = names
            self.ownerComp.par.Pixtype.menuLabels = names

    def _SetCapabilityMenus(self, pixel_type, color=None, fmt=None):
        cap = self._PixelType(pixel_type)
        colors = list(dict.fromkeys(cap['colorTypes'])) if cap else []
        formats = ['8Bit']
        if cap and cap['bitRes'] > 8:
            formats += ['16BitHL', '16BitLH']
        # Keep unknown received values visible; do not convert to a default
        # or send them back when modifying a config with a newer API.
        if color and color not in colors:
            colors.append(color)
        if fmt and fmt not in formats:
            formats.append(fmt)
        for par, choices in ((self.ownerComp.par.Pixcolortype, colors),
                             (self.ownerComp.par.Pixinformat, formats)):
            if choices:
                par.menuNames = choices
                par.menuLabels = choices

    def _SetPortColorMenus(self, color):
        if color not in ('RGB', 'RGBW'):
            return
        choices = [''.join(p) for p in permutations(color)]
        if hasattr(self.ownerComp.seq, 'Port'):
            seq = self.ownerComp.seq.Port
            for i in range(seq.numBlocks):
                par = seq[i].par.Portcolororder
                names = choices[:]
                current = par.eval()
                if current and current not in names:
                    names.append(current)
                par.menuNames = names
                par.menuLabels = names

    # =========================================================================
    # Internal Methods
    # =========================================================================

    def _SyncPixelConfigFromDevice(self, config):
        """Update TD pixel output parameters from device config."""
        if not config:
            return

        pix = config.get('pix', {})
        if not pix:
            return

        self._syncingFromDevice = True
        try:
            # Pixel type
            if 'pixType' in pix:
                menu = self.ownerComp.par.Pixtype
                names = list(menu.menuNames or [])
                if pix['pixType'] not in names:
                    menu.menuNames = names + [pix['pixType']]
                    menu.menuLabels = names + [pix['pixType']]
                self.ownerComp.par.Pixtype = pix['pixType']
            self._SetCapabilityMenus(pix.get('pixType'), pix.get('colorType'), pix.get('inFormat'))
            if 'colorType' in pix:
                self.ownerComp.par.Pixcolortype = pix['colorType']

            # Options
            if 'holdLastFrm' in pix:
                self.ownerComp.par.Pixholdlast = pix['holdLastFrm']
            if 'dropFrmOnOvrn' in pix:
                self.ownerComp.par.Pixdropframe = pix['dropFrmOnOvrn']
            if 'expand' in pix:
                self.ownerComp.par.Pixexpand = pix['expand']

            # Gamma
            if 'gammaOn' in pix:
                self.ownerComp.par.Pixgammaon = pix['gammaOn']
            if 'ditherOn' in pix:
                self.ownerComp.par.Pixditheron = pix['ditherOn']
            if 'gamma' in pix:
                gamma = pix['gamma']
                if len(gamma) > 0:
                    self.ownerComp.par.Pixgammar = gamma[0]
                if len(gamma) > 1:
                    self.ownerComp.par.Pixgammag = gamma[1]
                if len(gamma) > 2:
                    self.ownerComp.par.Pixgammab = gamma[2]
                if len(gamma) > 3:
                    self.ownerComp.par.Pixgammaw = gamma[3]

            # Playback
            if 'pbMode' in pix:
                self.ownerComp.par.Pixpbmode = pix['pbMode']

            # External Intensity
            if 'liveIntSrc' in pix:
                # API uses empty string for disabled, TD uses 'disabled'
                src = pix['liveIntSrc']
                self.ownerComp.par.Pixliveintsrc = 'disabled' if src == '' else src
            if 'liveIntUni' in pix:
                self.ownerComp.par.Pixliveintuni = pix['liveIntUni']
            if 'liveIntCh' in pix:
                self.ownerComp.par.Pixliveintch = pix['liveIntCh']

        finally:
            self._syncingFromDevice = False

    def _ApplyPixelConfigField(self, field, value):
        """Send a single config field change to device."""
        if self._syncingFromDevice:
            return
        if not self._connected:
            return
        self.SetPixelConfig({field: value})

    def _ApplyGamma(self):
        """Send gamma values to device."""
        if self._syncingFromDevice:
            return
        if not self._connected:
            return

        colorType = self.ownerComp.par.Pixcolortype.eval()
        if colorType == 'RGBW':
            gamma = [
                round(self.ownerComp.par.Pixgammar.eval(), 1),
                round(self.ownerComp.par.Pixgammag.eval(), 1),
                round(self.ownerComp.par.Pixgammab.eval(), 1),
                round(self.ownerComp.par.Pixgammaw.eval(), 1),
            ]
        else:
            gamma = [
                round(self.ownerComp.par.Pixgammar.eval(), 1),
                round(self.ownerComp.par.Pixgammag.eval(), 1),
                round(self.ownerComp.par.Pixgammab.eval(), 1),
            ]
        self.SetPixelConfig({'gamma': gamma})

    # =========================================================================
    # Parameter Change Handlers (UI only, no auto-apply)
    # =========================================================================

    def par_Pixtype(self, par):
        """Handle pixel type change (UI only, no auto-apply)."""
        if not self._syncingFromDevice:
            self._SetCapabilityMenus(par.eval())
            self._UpdateStatusParams()

    def par_Pixcolortype(self, par):
        """Handle color type change (UI only, no auto-apply)."""
        if self._syncingFromDevice:
            return
        self._SetPortColorMenus(par.eval())
        # Recalculate auto-patch when color type changes (affects channels per pixel)
        if hasattr(self, '_ApplyAutoPatch'):
            self._ApplyAutoPatch()
        # Update used/remaining status (color type affects channels per pixel)
        if hasattr(self, '_UpdateStatusParams'):
            self._UpdateStatusParams()

    def par_Pixholdlast(self, par):
        """Handle hold last frame change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixdropframe(self, par):
        """Handle drop frame change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixexpand(self, par):
        """Handle expand mode change (UI only, no auto-apply)."""
        if self._syncingFromDevice:
            return
        # Update port count when expand mode changes
        if hasattr(self, 'UpdatePortCount'):
            self.UpdatePortCount()

    def par_Pixgammaon(self, par):
        """Handle gamma on change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixditheron(self, par):
        """Handle dither on change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixgammar(self, par):
        """Handle gamma red change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixgammag(self, par):
        """Handle gamma green change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixgammab(self, par):
        """Handle gamma blue change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixgammaw(self, par):
        """Handle gamma white change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixpbmode(self, par):
        """Handle playback mode change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixliveintsrc(self, par):
        """Handle live intensity source change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixliveintuni(self, par):
        """Handle live intensity universe change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    def par_Pixliveintch(self, par):
        """Handle live intensity channel change (UI only, no auto-apply)."""
        pass  # No API call - changes applied via Apply/Save buttons

    # =========================================================================
    # Apply/Save/Revert Button Handlers
    # =========================================================================

    def pulse_Pixoutapply(self):
        """Apply all Pixel Outputs changes to device (temporary)."""
        self._SendPixelOutputsConfig(save=False)

    def pulse_Pixoutsave(self):
        """Save all Pixel Outputs changes to device (permanent)."""
        self._SendPixelOutputsConfig(save=True)

    def pulse_Pixoutrevert(self):
        """Revert local changes and reload from device."""
        if self._connected:
            self.GetConfig()  # This will trigger _SyncPixelConfigFromDevice

    def _SendPixelOutputsConfig(self, save=False):
        """Send all current Pixel Outputs settings to device."""
        if not self._connected:
            return

        action = 'save' if save else 'apply'

        # Build gamma array
        colorType = self.ownerComp.par.Pixcolortype.eval()
        if colorType == 'RGBW':
            gamma = [
                round(self.ownerComp.par.Pixgammar.eval(), 1),
                round(self.ownerComp.par.Pixgammag.eval(), 1),
                round(self.ownerComp.par.Pixgammab.eval(), 1),
                round(self.ownerComp.par.Pixgammaw.eval(), 1),
            ]
        else:
            gamma = [
                round(self.ownerComp.par.Pixgammar.eval(), 1),
                round(self.ownerComp.par.Pixgammag.eval(), 1),
                round(self.ownerComp.par.Pixgammab.eval(), 1),
            ]

        # Convert live intensity source
        liveIntSrc = self.ownerComp.par.Pixliveintsrc.eval()
        if liveIntSrc == 'disabled':
            liveIntSrc = ''

        # Leave unexposed fields (including frequency, brightness scaling and
        # current controls) untouched. configChange accepts a partial object.
        pixConfig = {
            'dataSrc': self.ownerComp.par.Pixdatasrc.eval(),
            'pixType': self.ownerComp.par.Pixtype.eval(),
            'colorType': colorType,
            'expand': self.ownerComp.par.Pixexpand.eval(),
            'inFormat': self.ownerComp.par.Pixinformat.eval(),
            'pixsSpanUni': self.ownerComp.par.Pixspanuni.eval(),
            'gammaOn': self.ownerComp.par.Pixgammaon.eval(),
            'gamma': gamma,
            'ditherOn': self.ownerComp.par.Pixditheron.eval(),
            'dropFrmOnOvrn': self.ownerComp.par.Pixdropframe.eval(),
            'holdLastFrm': self.ownerComp.par.Pixholdlast.eval(),
            'liveIntSrc': liveIntSrc,
            'liveIntUni': int(self.ownerComp.par.Pixliveintuni.eval()),
            'liveIntCh': int(self.ownerComp.par.Pixliveintch.eval()),
            'pbMode': self.ownerComp.par.Pixpbmode.eval(),
        }

        # Send config
        params = {
            'action': action,
            'config': {'pix': pixConfig}
        }
        self._SendRequest('configChange', params=params)
