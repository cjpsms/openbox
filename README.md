# openbox

A smart locker for online orders: customers and riders use Telegram bots, an STM32 runs the locker doors (simulated for now), payments are checked with SlipOK, and photos are checked with Claude vision.

## Folders

| Folder | What it is |
|---|---|
| [`openbox-api`](openbox-api) | The one backend (FastAPI + SQLite): HTTP API for both bots, vision calls, SlipOK checks, STM32 link |
| [`telegram-bot`](telegram-bot) | Customer-side Telegram bot, a thin client of openbox-api |
| [`courier-bot`](courier-bot) | Rider-side Telegram bot, a thin client of openbox-api |
| [`slip-checker`](slip-checker) | Earlier standalone SlipOK slip check, now part of openbox-api |
| [`showcase`](showcase) | One-page showcase with a clickable customer and rider demo |
| [`hardware`](hardware) | The locker cabinet: laser-cut files, 3D-printed door parts, virtual assembly check |
| [`sim`](sim) | Whole-system simulator: real api and bots, fake Telegram and STM32, 3D cabinet, automatic flow tests |

## Hardware

Laser cut from two 600 x 1200 mm sheets of 6 mm wood, no screws or zip ties. Build steps are in [`hardware/cut/BUILD.md`](hardware/cut/BUILD.md) (Thai).

```bash
cd hardware
python3 -m venv .venv && .venv/bin/pip install numpy shapely manifold3d
.venv/bin/python cutfiles.py --t 6.0 > cut/parts.txt   # cut sheets, previews, model data
.venv/bin/python printparts.py                         # print/*.stl
.venv/bin/python verify.py --t 6.0                     # virtual assembly check
```

Measure the real sheet thickness and pass it as `--t`. Print `print/hub-fit-test.stl` first to pick the motor shaft bore (`printparts.py --bore`).

## License

[0BSD](LICENSE)
