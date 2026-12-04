# openbox simulator

Runs the whole openbox system on one laptop with no hardware, no Telegram and no paid API calls:

- the real `openbox-api` and both real Telegram bots (their code is not changed)
- a fake Telegram server; the page plays the customer and the rider
- a simulated STM32 on a pseudo-terminal, so the api's real serial code is used (`firmware.py`)
- the cabinet in 3D from `hardware/cut/model-data.js`, with a slider to make the wood see-through
- no AI and no SlipOK: each photo carries the answer chosen when it is sent (pass or fail)
- no scan point (removed 2026-12-04): the rider sends the label photo in the rider chat, the customer opens the box from the customer chat
- a clock you can move forward to try the storage fee and the unpaid-box release
- an admin force-open button

The motor shuts an open door after 60 s here (`--door-max`; the real cabinet uses 10 minutes).

The firmware behaviour and the iPad screen are proposals, nothing in the project defines them yet.

## Run

```bash
cd sim
../openbox-api/venv/bin/pip install pyserial          # once
../openbox-api/venv/bin/python sim.py                 # http://127.0.0.1:4034 (api on 4035)
```

The bots run with their own venvs (`telegram-bot/venv`, `courier-bot/venv`). Each run writes its DB, photos and logs to `sim/run/` and wipes it on start and on "เริ่มใหม่ทั้งระบบ".

## Automatic test

```bash
../openbox-api/venv/bin/python test_flows.py          # own simulator on 4036/4037, prints PASS / FAIL
```

The "รันเทสต์อัตโนมัติ" button on the page runs the same file against the open simulator, slowed down so it can be watched. A FAIL means the system did not do what it should; it can be a bug in openbox-api or a bot, not only in the test.
