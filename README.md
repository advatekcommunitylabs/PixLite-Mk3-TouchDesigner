# PixLite Mk3 for TouchDesigner

Bring generative visuals and interactive installations to life on PixLite Mk3. This [Advatek Community Labs](https://www.advateklighting.com/advatek-community-labs) component lets you manage controllers, monitor their status and send live pixel data from your TouchDesigner network.

[Explore TouchDesigner by Derivative](https://derivative.ca/product) · [Learn TouchDesigner](https://derivative.ca/learn)

> [!IMPORTANT]
> This is a community project, not an officially supported Advatek integration. It targets PixLite WebSocket API v1.7; exact TouchDesigner builds and controller firmware compatibility have not been formally qualified.

## What you can do

- Send pixel data from a TouchDesigner POP using Art-Net or sACN.
- Read and adjust system, pixel-output and auxiliary-port settings.
- Identify controllers, run test patterns and view controller statistics.

The WebSocket API handles controller management; Art-Net or sACN carries the live pixels. The Input page can infer addressing from the first pixel output or accept manual settings.

## Try it

You need a PixLite Mk3 and TouchDesigner on Windows or macOS, with POPs, Python extensions and WebSocket DAT support.

1. [Download the repository](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/archive/refs/heads/main.zip) or clone it.
2. Extract it and run `.\setup.ps1` (Windows PowerShell) or `bash setup.sh` (macOS Terminal) from the repository root.
3. Restart TouchDesigner to load the `TD_PIXLITE` environment variable. Keep the extracted folder in place.
4. Add [`tox/Pixlite.tox`](tox/Pixlite.tox) to a spare project. Enter the controller IP address and credentials on the **Connection** page and connect.
5. Read the controller settings first. Select your **Pixel Data POP** on the **Input** page and match the data source, local network interface and addressing to the controller. Check output at low intensity.

Use a trusted control network; the component connects over unencrypted WebSocket (`ws://`). Test on a spare controller or back up settings before changing its patch. Changes can affect live output, and saving writes them to the controller.

## Project status and community

The source and component are available here. See the [changelog](CHANGELOG.md) for version 1.2.0; there is no separately tagged release package yet.

Share your workflows, report issues or contribute improvements through [GitHub Issues](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/issues) and pull requests against `main`. Thanks to the [community contributors](https://github.com/advatekcommunitylabs/PixLite-Mk3-TouchDesigner/graphs/contributors).

Advatek Technical Support does not cover Community Labs projects. For official PixLite documentation and product support, visit [Advatek Lighting](https://www.advateklighting.com).

[MIT License](LICENSE).
