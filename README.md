# PixLite Mk3 for TouchDesigner

Bring generative visuals and interactive installations to life on PixLite Mk3. This [Advatek Community Labs](https://www.advateklighting.com/advatek-community-labs) component lets you manage controllers, monitor their status and send live pixel data from your TouchDesigner network.

[Explore TouchDesigner by Derivative](https://derivative.ca/product) · [Learn TouchDesigner](https://derivative.ca/learn)

> [!IMPORTANT]
> This is a community project, not an officially supported Advatek integration. The source negotiates the highest mutually supported PixLite WebSocket API from v1.7–v1.9. Newer firmware is only accepted when it advertises a compatible minor version. This update has offline regression coverage; native TouchDesigner and physical controller compatibility still need qualification.

## What you can do

- Send pixel data from a TouchDesigner POP using Art-Net or sACN.
- Read and adjust system, pixel-output and auxiliary-port settings.
- Identify controllers, run test patterns and view controller statistics.

The WebSocket API handles controller management; Art-Net or sACN carries the live pixels. The Input page can infer addressing from the first pixel output or accept manual settings. Disconnecting the management connection does **not** stop the POP transmitter. Disable the native output separately when setting up or testing a project. SHOWTime scene/playlist control is not implemented by this component.

## What is included

| Part | Location |
| --- | --- |
| TouchDesigner component | [tox/Pixlite.tox](tox/Pixlite.tox) |
| External Python extensions | [scripts/](scripts/) |
| Local regression tests | [tests/](tests/) |
| Change history | [CHANGELOG.md](CHANGELOG.md) |

The connection first checks the controller's supported API range, then reads its actual identity, capabilities, running configuration and status. The statistics page includes a validity indicator and labels missing metrics as **Unavailable**. Numeric parameter types are retained for existing projects; their cleared zero is not a measurement. Scripts consuming a metric should check for its field in the current `Data['statistics']` object. The RGB/RGBW editor exposes formats advertised by that controller. Five-channel and unknown configurations remain readable without applying incompatible edits. Test filters are checked against the confirmed pixel-type limits and expanded mode, not the current strip length. An individual pixel filter is withheld if its limit cannot be established from the published API contract.

## Try it

You need a PixLite Mk3 and TouchDesigner on Windows or macOS, with POPs, Python extensions and WebSocket DAT support.

1. [Download the repository](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/archive/refs/heads/main.zip) or clone it.
2. Extract it and run `.\setup.ps1` (Windows PowerShell) or `bash setup.sh` (macOS Terminal) from the repository root.
3. Restart TouchDesigner to load the `TD_PIXLITE` environment variable. Keep the extracted folder in place.
4. Add [`tox/Pixlite.tox`](tox/Pixlite.tox) to a spare project. Enter the controller IP address and credentials on the **Connection** page and connect.
5. Read the controller settings first. Select your **Pixel Data POP** on the **Input** page and match the data source, local network interface and addressing to the controller. Check output at low intensity.

Use a trusted control network; the component connects over unencrypted WebSocket (`ws://`). Treat the project and authenticated WebSocket URL as credentials; do not share them. Test on a spare controller and back up settings before changing its patch. Changes can affect live output, and saving writes them to the controller.

## Development and validation

Run the local Python tests from the repository root:

```sh
python -m unittest discover -s tests -v
```

The tests load the actual Python extension with a minimal TouchDesigner host double, synthetic controller responses and a loopback-only HTTP endpoint. They exercise negotiation, identity, reconnect, stale responses, configuration and telemetry. They do not launch TouchDesigner or transmit pixels. See the [published PixLite API documentation](https://www.advateklighting.com/en-us/downloads/developer-documentation) for the controller contract.

Before release, open the existing `.tox` with the external scripts in an isolated project, verify all custom parameters and callbacks, and check a supported older firmware and a newer compatible firmware. With output disabled initially, confirm the handshake, actual device constants, port count, status, configuration readback, test-mode and reconnect behavior. Then validate native Art-Net and sACN addressing (including universe boundaries and 16-bit order), POP output and device state restoration on a spare low-intensity test setup.

## Project status and community

The source and component are available here. See the [changelog](CHANGELOG.md) for version 1.2.0; there is no separately tagged release package yet.

Share your workflows, report issues or contribute improvements through [GitHub Issues](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/issues) and pull requests against `main`. Thanks to the [community contributors](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/graphs/contributors).

Advatek Technical Support does not cover Community Labs projects. For official PixLite documentation and product support, visit [Advatek Lighting](https://www.advateklighting.com).

[MIT License](LICENSE).
