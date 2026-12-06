# screen

The page for the iPad on the cabinet: shows ช่องที่ 1 and ช่องที่ 2 (free, open, parcel waiting, door fault), how to pick up with the customer bot (QR code), and the rider's drop-off. It refreshes every 2 seconds and says so on screen when it can't reach the api.

Drop-off (since 2026-12-06, riders don't use Telegram): the rider taps ฝากพัสดุ and types the recipient name printed on the parcel. If it matches a paid order waiting for its parcel, that order's box opens; same first name on two orders asks for the last 4 phone digits from the label. The weight decides as before, and the customer gets "ของถึงแล้ว" in the bot. 5 wrong names in 5 minutes lock the search for a minute. The api side is `openbox-api/app/routers/kiosk.py`.

`server.py` (Python standard library only) shares the page on the LAN. `/state` passes on only box number, size and status. `/kiosk/find` and `/kiosk/open` need the `SCREEN_KEY` from `../.env`; without it the drop-off button is off. Names, tracking numbers and other data stay on the Pi.

## Run on the Pi

```bash
cp ~/openbox/screen/openbox-screen.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now openbox-screen
```

Then open `http://<pi address>:8036/?k=<SCREEN_KEY>` on the iPad (for example `http://192.168.17.113:8036/?k=...`) and add that address to the home screen, so the icon carries the key. Opened without the key the page still shows the boxes, only the drop-off button is off. Restart the service after changing `index.html` (the page is read at start).

Settings (environment): `SCREEN_HOST` (default `0.0.0.0`), `SCREEN_PORT` (default `8036`), `OPENBOX_API_BASE` (default `http://127.0.0.1:4002`).

## On the iPad

- Safari: open the address, Share, Add to Home Screen. Opened from the home screen it fills the screen without the address bar.
- Settings, Display & Brightness, Auto-Lock: Never, so the screen stays on.
- Settings, Accessibility, Guided Access: on, then triple-click in the page so people can't leave it.
