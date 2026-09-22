# ESP32-S3 IR Tracking Firmware

Bench firmware for a four-emitter IR ring + OPT101 detector. Emitters run
simultaneous unique carriers; the detector separates them with Goertzel DFTs
and streams amplitude / spatial diagnostics over Serial.

| Sketch | Role |
|--------|------|
| [`IR_Emitter/IR_Emitter.ino`](IR_Emitter/IR_Emitter.ino) | Four LEDC square-wave modulators |
| [`IR_Detector/IR_Detector.ino`](IR_Detector/IR_Detector.ino) | 32 kHz ADC DMA + Goertzel + CSV |
| [`ir_tracking_gui/`](ir_tracking_gui/) | Live PySide6 plotter (optional) |

Target: **ESP32-S3**, **Arduino-ESP32 3.x**.

---

## 1. GPIO definitions to change for your PCB

### Emitter (`IR_Emitter.ino`)

```cpp
const uint8_t emitterPins[4] = {
    4,  // LED 1
    5,  // LED 2
    6,  // LED 3
    7,  // LED 4
};
```

These GPIOs only drive external MOSFET/transistor bases (modulation). Do **not**
power IR LEDs directly from the ESP32 pins.

### Detector (`IR_Detector.ino`)

```cpp
const uint8_t detectorPin = 1;  // must be ADC1-capable on ESP32-S3
```

Pick an **ADC1** pin (continuous DMA does not use ADC2). Confirm against the
ESP32-S3 datasheet for your module (watch flash/PSRAM strapping pins).

Frequencies are fixed (do not change without updating detector bins):

| Emitter | Frequency | DFT bin (Fs=32 kHz, N=512) |
|---------|-----------|----------------------------|
| LED1 | 1000 Hz | 16 |
| LED2 | 1500 Hz | 24 |
| LED3 | 2250 Hz | 36 |
| LED4 | 3250 Hz | 52 |

---

## 2. Expected emitter arrangement

```text
          LED1 (1000 Hz)
               |
               |
LED4 ----------+---------- LED2
(3250 Hz)      |         (1500 Hz)
               |
          LED3 (2250 Hz)
```

Differential diagnostics on the detector:

- `X = N2 − N4` (right − left)
- `Y = N1 − N3` (top − bottom)

---

## 3. Serial CSV output (detector)

Baud **115200**. With `#define OUTPUT_CSV 1` (default), one header then one
line per 512-sample block (~62.5 Hz):

```text
millis,A1,A2,A3,A4,F1,F2,F3,F4,N1,N2,N3,N4,X,Y,total,minADC,maxADC,meanADC,p2pADC
```

| Field | Meaning |
|-------|---------|
| A1–A4 | Raw Goertzel magnitudes |
| F1–F4 | Exponentially smoothed amplitudes (`FILTER_ALPHA = 0.2`) |
| N1–N4 | `Fi / sum(F)` (≈ 1 when signal is present) |
| X, Y | Differential spatial metrics |
| total | Sum of filtered amplitudes (proxy for optical strength / distance) |
| min/max/mean/p2p ADC | Block time-domain diagnostics |

Set `OUTPUT_CSV` to `0` for a slower human-readable dump. Rate-limited `#diag`
lines report DMA overflow / clipping counters without flooding the CSV.

---

## 4. Verify each modulation frequency with an oscilloscope

1. Flash `IR_Emitter`, open Serial at 115200 — confirm printed GPIOs / Hz and
   that `ledcReadFreq` matches the targets.
2. Probe each modulation GPIO (or the LED driver input) with a scope.
3. Expect a **50% duty** square wave at 1000 / 1500 / 2250 / 3250 Hz.
4. Confirm all four run continuously with no MCU bit-banging (stable edges,
   no jitter from `loop()`).

Optional: call `stopEmitters()` / `startEmitters()` from Serial later if you
add a command parser; stock firmware starts all four in `setup()`.

---

## 5. Test the detector one emitter at a time

Goal: each lone emitter should dominate its matching amplitude channel.

1. Flash `IR_Detector` on the OPT101 board; leave CSV mode on.
2. On the emitter board, temporarily disable all but one channel — easiest
   hardware options:
   - disconnect three LED anode/driver enables, **or**
   - comment out three `ledcAttachChannel` / leave duty 0 after a modified
     sketch that only calls `ledcWrite` for one pin at 50%.
3. Align detector toward the ring; watch CSV (or the GUI).

| Active emitter | Expect |
|----------------|--------|
| LED1 only | **A1 / F1 dominant**; N1 ≈ 1 |
| LED2 only | **A2 / F2 dominant**; N2 ≈ 1 |
| LED3 only | **A3 / F3 dominant**; N3 ≈ 1 |
| LED4 only | **A4 / F4 dominant**; N4 ≈ 1 |

Also check `p2pADC` moves when the emitter is on, and `meanADC` sits away from
0 / 4095 (bias / optical DC is OK — firmware mean-subtracts each block).

---

## 6. Verify all four emitters simultaneously

1. Restore all four emitters (stock `IR_Emitter`).
2. Run detector CSV / GUI.
3. Confirm **four non-zero** A/F channels at once, and N1+N2+N3+N4 ≈ 1.
4. Move the detector toward LED1 → N1 and Y should rise; toward LED2 → N2 and
   X should rise (qualitative only — no position model yet).
5. Cover the OPT101 → `total` and all A/F drop; uncover → recover.

First validation checklist:

```text
Emitter 1 only -> dominant A1
Emitter 2 only -> dominant A2
Emitter 3 only -> dominant A3
Emitter 4 only -> dominant A4
All emitters    -> four simultaneously recoverable amplitudes
```

No position calibration is implemented; this firmware only produces clean
four-channel amplitude data for later mapping.

---

## Companion GUI

```bash
cd arduino
pip install -r ir_tracking_gui/requirements.txt
python -m ir_tracking_gui
```

Connect to the detector Serial port. Plots filtered amplitudes, normalized
weights, X/Y, total intensity, and ADC peak-to-peak.
