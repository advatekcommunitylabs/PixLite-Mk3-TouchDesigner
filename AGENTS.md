# Development notes

- Keep the existing TouchDesigner component and external Python extension layout. Verify any `.tox` changes in a native TouchDesigner save/reopen test.
- Use only published PixLite API documentation. Negotiate the highest mutually supported version; do not assume newer capability fields exist on older controllers.
- Keep native POP pixel output separate from the WebSocket management connection. Test with output disabled first; never change or send data to real controllers in automated tests.
- Run `python -m unittest discover -s tests -v` before raising a PR. Fixtures must be synthetic and tests may only use loopback network traffic.
- Describe native and physical acceptance separately. No credentials, controller backups, private documentation or workflow changes in public PRs.
