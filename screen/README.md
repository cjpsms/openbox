# screen

The page for the iPad on the cabinet: shows ช่องที่ 1 and ช่องที่ 2 (free, open, parcel waiting, door fault) and how to drop off and pick up with the two bots. It refreshes every 2 seconds and says so on screen when it can't reach the api.

`server.py` (Python standard library only) shares the page on the LAN and passes on only box number, size and status from openbox-api. Names, tracking numbers and other data stay on the Pi.

## Run on the Pi

```bash
cp ~/openbox/screen/openbox-screen.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now openbox-screen
```

Then open `http://<pi address>:8036` on the iPad (for example `http://192.168.17.113:8036`).

Settings (environment): `SCREEN_HOST` (default `0.0.0.0`), `SCREEN_PORT` (default `8036`), `OPENBOX_API_BASE` (default `http://127.0.0.1:4002`).

## On the iPad

- Safari: open the address, Share, Add to Home Screen. Opened from the home screen it fills the screen without the address bar.
- Settings, Display & Brightness, Auto-Lock: Never, so the screen stays on.
- Settings, Accessibility, Guided Access: on, then triple-click in the page so people can't leave it.
