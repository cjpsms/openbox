"""Simulated STM32 board for the openbox cabinet.

There is no real firmware yet, so this is a proposal of how it should behave, written against the
protocol openbox-api already speaks (openbox-api/app/serial_link.py):

    RPi -> STM32:  OPEN <n> | CLOSE <n> | UNLOCK <n> | LOCK <n> | STATUS | TARE <n> | PING
    STM32 -> RPi:  OK | EV DOOR <n> OPEN | EV DOOR <n> CLOSED | EV WEIGHT <n> <grams> | EV FAULT <msg> | PONG

CLOSE n: the TT motor turns an open door shut (the api sends it when a door is left open too long).
UNLOCK n: lock arm down and kept down, the door opens by hand (a box released for an unpaid fee).
LOCK n: back to normal; the arm goes up as soon as the door is shut.

It talks over a pseudo-terminal, so openbox-api opens it with pyserial exactly like the real USB port.

Opening a door (OPEN n): servo turns the lock arm down (unlocked), then the solenoid kicks the door
while the TT motor turns it open (the motor is always geared to the door, so the solenoid alone may
not be able to turn it). When the door leaves the limit switch: EV DOOR n OPEN.
Closing: the person pushes the door shut. When the limit switch is pressed again the servo turns the
arm up (locked): EV DOOR n CLOSED. Then the load cell settles and, if the tray weight changed by at
least WEIGHT_MIN_G since the door opened: EV WEIGHT n <change in grams>.

Both doors share one tray and one load cell, so the weight is only the change since that door opened.
Box numbers follow openbox-api's seed: box-1 = large door (L), box-2 = small door (S).
"""

import os
import random
import threading
import time
import tty

BOX_DOOR = {1: "L", 2: "S"}
DOOR_BOX = {v: k for k, v in BOX_DOOR.items()}
WEIGHT_MIN_G = 20

SERVO_DEG_S = 450.0        # SG90 is about 0.1 s per 60 deg
MOTOR_DEG_S = 60.0         # door turned by the TT motor (PWM slowed)
HAND_DEG_S = 80.0          # a person pushing the door shut
OPEN_DEG = 90.0
KICK_S = 0.5               # solenoid pulse (kept short, it heats fast)
LATCH_DELAY_S = 0.3        # switch pressed -> wait -> arm up
SETTLE_S = 0.8             # load cell settle time before the weight report
TICK_S = 0.02


class Door:
    def __init__(self, k: str):
        self.k, self.box = k, DOOR_BOX[k]
        self.angle = 0.0          # 0 shut, OPEN_DEG fully open
        self.servo = 0.0          # 0 = arm up (locked), 90 = arm down (unlocked)
        self.servo_target = 0.0
        self.solenoid = False
        self.motor = 0            # +1 opening, -1 closing, 0 off
        self.hand = 0             # -1 a person pushes it shut, +1 pulls it open (only when released)
        self.released = False     # UNLOCK: arm stays down, no latch
        self.phase = "LOCKED"     # LOCKED UNLOCKING OPENING OPEN LATCHING
        self.t_phase = 0.0
        self.t_kick = 0.0
        self.weight_at_open = None
        self.pull_blocked_until = 0.0   # "someone tried to pull the locked door" flash in the UI

    @property
    def switch(self) -> bool:     # limit switch pressed by the hub = door shut
        return self.angle <= 0.5

    def snapshot(self) -> dict:
        return dict(k=self.k, box=self.box, angle=round(self.angle, 1), servo=round(self.servo, 1),
                    solenoid=self.solenoid, motor=self.motor, switch=self.switch, phase=self.phase,
                    locked=self.phase == "LOCKED" and self.servo < 1, released=self.released, pull_blocked=time.time() < self.pull_blocked_until)


class Firmware:
    def __init__(self):
        self.doors = {k: Door(k) for k in ("S", "L")}
        self.parcels = {"S": [], "L": []}    # grams of each parcel sitting in that box
        self.tare = 0.0
        self.lock = threading.Lock()
        self.log = []                        # (time, "rx"/"tx", line)
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.slave_fd = slave                # kept open so the pty stays alive between api restarts
        self.port = os.ttyname(slave)
        self._pending = []                   # (due_time, line)
        self._buf = b""
        self._stop = False
        threading.Thread(target=self._reader, daemon=True, name="stm32-rx").start()
        threading.Thread(target=self._ticker, daemon=True, name="stm32-tick").start()

    # ------------------------------------------------------------ serial
    def _send(self, line: str) -> None:
        self.log.append((time.time(), "tx", line))
        del self.log[:-300]
        try:
            os.write(self.master, (line + "\n").encode())
        except OSError:
            pass

    def _reader(self) -> None:
        while not self._stop:
            try:
                data = os.read(self.master, 1024)
            except OSError:
                time.sleep(0.05)
                continue
            self._buf += data
            while b"\n" in self._buf:
                raw, self._buf = self._buf.split(b"\n", 1)
                line = raw.decode(errors="replace").strip()
                if line:
                    with self.lock:
                        self.log.append((time.time(), "rx", line))
                        self._command(line)

    def _command(self, line: str) -> None:
        parts = line.split()
        cmd = parts[0].upper()
        if cmd == "PING":
            self._send("PONG")
        elif cmd == "OPEN" and len(parts) == 2 and parts[1].isdigit() and int(parts[1]) in BOX_DOOR:
            self._send("OK")
            d = self.doors[BOX_DOOR[int(parts[1])]]
            if d.phase in ("LOCKED", "RELEASED"):
                d.phase, d.t_phase, d.servo_target, d.hand = "UNLOCKING", time.time(), 90.0, 0
        elif cmd in ("CLOSE", "UNLOCK", "LOCK") and len(parts) == 2 and parts[1].isdigit() \
                and int(parts[1]) in BOX_DOOR:
            self._send("OK")
            d = self.doors[BOX_DOOR[int(parts[1])]]
            if cmd == "CLOSE" and d.phase in ("OPENING", "OPEN"):
                d.phase, d.motor, d.hand = "OPEN", -1, 0
            elif cmd == "UNLOCK":
                d.released, d.servo_target = True, 90.0
                if d.phase == "LOCKED":
                    d.phase = "RELEASED"
            elif cmd == "LOCK":
                d.released = False
                if d.phase == "RELEASED":
                    d.phase, d.servo_target = "LOCKED", 0.0
        elif cmd == "STATUS":
            self._send("OK")
            for n, k in sorted(BOX_DOOR.items()):
                self._send(f"EV DOOR {n} {'CLOSED' if self.doors[k].switch else 'OPEN'}")
        elif cmd == "TARE" and len(parts) == 2:
            self.tare = self._raw_weight()
            self._send("OK")
        else:
            self._send(f"EV FAULT unknown command: {line}")

    # ------------------------------------------------------------ physics
    def _raw_weight(self) -> float:
        return sum(sum(v) for v in self.parcels.values())

    def weight(self) -> float:
        return self._raw_weight() - self.tare + random.uniform(-1.5, 1.5)    # HX711 noise

    def _ticker(self) -> None:
        last = time.time()
        while not self._stop:
            time.sleep(TICK_S)
            now = time.time()
            dt, last = now - last, now
            with self.lock:
                for d in self.doors.values():
                    self._step(d, now, dt)
                due = [p for p in self._pending if p[0] <= now]
                self._pending = [p for p in self._pending if p[0] > now]
                for _, fn in due:
                    fn()

    def _step(self, d: Door, now: float, dt: float) -> None:
        # servo
        if d.servo < d.servo_target:
            d.servo = min(d.servo_target, d.servo + SERVO_DEG_S * dt)
        elif d.servo > d.servo_target:
            d.servo = max(d.servo_target, d.servo - SERVO_DEG_S * dt)
        was_shut = d.switch
        if d.phase == "UNLOCKING" and d.servo >= 89.9:
            d.phase, d.t_phase, d.solenoid, d.motor, d.t_kick = "OPENING", now, True, 1, now
        if d.solenoid and now - d.t_kick >= KICK_S:
            d.solenoid = False
        if d.motor > 0:
            d.angle = min(OPEN_DEG, d.angle + MOTOR_DEG_S * dt)
            if d.angle >= OPEN_DEG:
                d.motor, d.phase = 0, "OPEN"
        elif d.motor < 0:
            d.angle = max(0.0, d.angle - MOTOR_DEG_S * dt)
        if d.hand < 0 and d.phase in ("OPENING", "OPEN"):
            d.motor = 0
            d.phase = "OPEN"
            d.angle = max(0.0, d.angle - HAND_DEG_S * dt)
        if d.hand > 0:
            d.angle = min(OPEN_DEG, d.angle + HAND_DEG_S * dt)
            if d.angle >= OPEN_DEG:
                d.hand = 0
        if was_shut and not d.switch:
            d.weight_at_open = self.weight()
            self._send(f"EV DOOR {d.box} OPEN")
        if not was_shut and d.switch and d.phase == "OPEN":
            d.hand, d.motor, d.angle, d.phase, d.t_phase = 0, 0, 0.0, "LATCHING", now
        if d.phase == "LATCHING" and d.released and now - d.t_phase >= LATCH_DELAY_S:
            d.phase = "RELEASED"          # no latch: the arm stays down
            self._send(f"EV DOOR {d.box} CLOSED")
            start = d.weight_at_open
            self._pending.append((now + SETTLE_S, lambda d=d, start=start: self._report_weight(d, start)))
        elif d.phase == "LATCHING" and now - d.t_phase >= LATCH_DELAY_S:
            d.servo_target = 0.0
            if d.servo <= 0.1:
                d.phase = "LOCKED"
                self._send(f"EV DOOR {d.box} CLOSED")
                start = d.weight_at_open
                self._pending.append((now + SETTLE_S, lambda d=d, start=start: self._report_weight(d, start)))

    def _report_weight(self, d: Door, start) -> None:
        if start is None:
            return
        change = self.weight() - start
        if abs(change) >= WEIGHT_MIN_G:
            self._send(f"EV WEIGHT {d.box} {round(change)}")

    # ------------------------------------------------------------ what people do at the cabinet
    def push_shut(self, k: str) -> bool:
        with self.lock:
            d = self.doors[k]
            if d.phase not in ("OPENING", "OPEN"):
                return False
            d.hand = -1
            return True

    def pull_locked(self, k: str) -> str:
        """Someone pulls the door handle. Only moves if the lock arm is down."""
        with self.lock:
            d = self.doors[k]
            if d.phase == "LOCKED":
                d.pull_blocked_until = time.time() + 1.2
                return "locked"
            if d.phase == "RELEASED":
                d.phase, d.hand = "OPEN", 1
                return "opened"
            return "already open"

    def put(self, k: str, grams: float) -> bool:
        with self.lock:
            if self.doors[k].angle < 30:
                return False
            self.parcels[k].append(float(grams))
            return True

    def take(self, k: str) -> bool:
        with self.lock:
            if self.doors[k].angle < 30 or not self.parcels[k]:
                return False
            self.parcels[k].pop()
            return True

    def reset(self) -> None:
        with self.lock:
            self.doors = {k: Door(k) for k in ("S", "L")}
            self.parcels = {"S": [], "L": []}
            self.tare = 0.0
            self.log.clear()
            self._pending.clear()

    def snapshot(self) -> dict:
        with self.lock:
            return dict(port=self.port, doors={k: d.snapshot() for k, d in self.doors.items()},
                        parcels={k: list(v) for k, v in self.parcels.items()}, weight=round(self.weight(), 1),
                        serial=[dict(t=round(t, 2), dir=dr, line=ln) for t, dr, ln in self.log[-60:]])
