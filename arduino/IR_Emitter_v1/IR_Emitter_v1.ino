/*
 * IR_Emitter_v1 — ATSAMD21G18 six-channel IR LED modulator (FDM)
 *
 * Board: Adafruit Feather M0 Adalogger (Arduino pin numbers below).
 * Drives six MOSFET gates with independent 50% hardware PWM. Do not start
 * Serial1, SPI, or Wire — those claim PA11, PA12, PB10, and PA22, and the
 * Adalogger variant does not mark those pins as PWM, so analogWrite() cannot
 * select these timer outputs.
 *
 * Channel 2 is PA11 / TCC1 WO1 (net D0/RX → R12 → Q6 → LED D8). PA10 is unused.
 *
 * Board: ANCHOR_IR-ring_v1-0 (netlist). Gate → FET → IR diode:
 *   LED1  PA08  /IR_LED_1  R1  → Q3 → D1
 *   LED2  PA11  /D0/RX     R12 → Q6 → D8
 *   LED3  PA12  /IR_LED_3  R4  → Q4 → D4
 *   LED4  PA18  /D10       R15 → Q7 → D9
 *   LED5  PA22  /IR_LED_5  R9  → Q5 → D7
 *   LED6  PB10  /IR_LED_6  R18 → Q8 → D10
 *
 * Detector-facing geometry (50 mm radius): D10 north, then clockwise
 * D1, D8, D4, D9, D7.
 *
 * Unused gate pins must be driven low as GPIO. Leaving them floating (or as
 * open-drain I2C with board pull-ups, e.g. PA22/SDA) turns those LEDs full on.
 *
 * Pair with IR_Detector_v1 and ir_tracking_gui_v1.
 */

constexpr uint32_t GCLK_HZ = 48000000UL;

enum TimerKind : uint8_t { TIMER_TCC, TIMER_TC };

struct Emitter {
  const char *portName;
  const char *timerName;
  uint8_t port;     // 0 = PORTA, 1 = PORTB
  uint8_t pin;      // pin within the port
  uint8_t ccIndex;  // TCC compare channel (WO index). TC always uses CC0.
  TimerKind kind;
  Tcc *tcc;
  Tc *tc;
  uint32_t freqHz;
  uint32_t top;     // PER (TCC) or CC1 (TC). Period = top + 1 GCLK ticks.
};

struct GatePin {
  uint8_t port;
  uint8_t pin;
};

// Every MOSFET gate on the ring, whether or not its emitter entry is enabled.
static const GatePin kAllGatePins[] = {
    {0, 8},   // PA08 → R1  → Q3 → D1
    {0, 11},  // PA11 → R12 → Q6 → D8
    {0, 12},  // PA12 → R4  → Q4 → D4
    {0, 18},  // PA18 → R15 → Q7 → D9
    {0, 22},  // PA22 → R9  → Q5 → D7  (Feather SDA — board pull-up)
    {1, 10},  // PB10 → R18 → Q8 → D10
};

// Tones avoid harmonics, pairwise sum/diff, 2fi±fj, fi+fj+fk, and fi+fj−fk
// landing on another channel (exact integer-Hz DFT bins at Fs/N = 62.5 Hz).
static Emitter emitters[] = {
    {"PA08", "TCC0/WO0", 0,  8, 0, TIMER_TCC, TCC0, nullptr, 1000, 0},  // D1
    {"PA11", "TCC1/WO1", 0, 11, 1, TIMER_TCC, TCC1, nullptr, 1875, 0},  // D8
    {"PA12", "TCC2/WO0", 0, 12, 0, TIMER_TCC, TCC2, nullptr, 2500, 0},  // D4
    // {"PA18", "TC3/WO0",  0, 18, 0, TIMER_TC,  nullptr, TC3, 3625, 0},  // D9
    // {"PA22", "TC4/WO0",  0, 22, 0, TIMER_TC,  nullptr, TC4, 4125, 0},  // D7
    // {"PB10", "TC5/WO0",  1, 10, 0, TIMER_TC,  nullptr, TC5, 4875, 0},  // D10
};

constexpr int kEmitterCount = sizeof(emitters) / sizeof(emitters[0]);
constexpr int kGatePinCount = sizeof(kAllGatePins) / sizeof(kAllGatePins[0]);

constexpr uint8_t kLedD13 = LED_BUILTIN;  // PA17
constexpr uint8_t kLedA1 = A1;            // PB08

static bool emittersRunning = false;

static void holdGateLow(uint8_t port, uint8_t pin) {
  PortGroup *group = &PORT->Group[port];
  group->PINCFG[pin].bit.PMUXEN = 0;
  group->PINCFG[pin].bit.PULLEN = 0;
  group->DIRSET.reg = (1ul << pin);
  group->OUTCLR.reg = (1ul << pin);
}

// Drive every gate that is not an active PWM emitter hard low.
static void parkInactiveGates() {
  for (int g = 0; g < kGatePinCount; g++) {
    const GatePin &gate = kAllGatePins[g];
    bool active = false;
    for (int i = 0; i < kEmitterCount; i++) {
      if (emitters[i].port == gate.port && emitters[i].pin == gate.pin) {
        active = true;
        break;
      }
    }
    if (!active) {
      holdGateLow(gate.port, gate.pin);
    }
  }
}

static void routeFunctionE(uint8_t port, uint8_t pin) {
  PortGroup *group = &PORT->Group[port];
  group->PINCFG[pin].bit.PMUXEN = 1;
  if (pin & 1) {
    group->PMUX[pin >> 1].bit.PMUXO = PORT_PMUX_PMUXO_E_Val;
  } else {
    group->PMUX[pin >> 1].bit.PMUXE = PORT_PMUX_PMUXE_E_Val;
  }
}

static void enableTimerClocks() {
  PM->APBCMASK.reg |= PM_APBCMASK_TCC0 | PM_APBCMASK_TCC1 | PM_APBCMASK_TCC2 |
                      PM_APBCMASK_TC3 | PM_APBCMASK_TC4 | PM_APBCMASK_TC5;

  const uint16_t ids[] = {
      GCLK_CLKCTRL_ID_TCC0_TCC1,
      GCLK_CLKCTRL_ID_TCC2_TC3,
      GCLK_CLKCTRL_ID_TC4_TC5,
  };
  for (uint16_t id : ids) {
    GCLK->CLKCTRL.reg = (uint16_t)(GCLK_CLKCTRL_CLKEN | GCLK_CLKCTRL_GEN_GCLK0 | id);
    while (GCLK->STATUS.bit.SYNCBUSY) {
    }
  }
}

static void waitTccSync(Tcc *tcc, uint32_t mask) {
  while (tcc->SYNCBUSY.reg & mask) {
  }
}

static void waitTcSync(Tc *tc) {
  while (tc->COUNT16.STATUS.bit.SYNCBUSY) {
  }
}

static bool periodTicks(uint32_t freqHz, bool is16bit, uint32_t *topOut) {
  if (freqHz == 0) {
    return false;
  }
  const uint32_t ticks = (GCLK_HZ + freqHz / 2) / freqHz;
  if (ticks < 2) {
    return false;
  }
  if (is16bit && ticks > 65536UL) {
    return false;
  }
  *topOut = ticks - 1;
  return true;
}

static bool initTcc(Emitter &ch) {
  Tcc *tcc = ch.tcc;
  tcc->CTRLA.bit.SWRST = 1;
  while (tcc->CTRLA.bit.SWRST || tcc->SYNCBUSY.bit.SWRST) {
  }

  tcc->WAVE.reg = TCC_WAVE_WAVEGEN_NPWM;
  waitTccSync(tcc, TCC_SYNCBUSY_WAVE);

  tcc->PER.reg = ch.top;
  waitTccSync(tcc, TCC_SYNCBUSY_PER);
  tcc->CC[0].reg = 0;
  tcc->CC[1].reg = 0;
  waitTccSync(tcc, TCC_SYNCBUSY_CC0 | TCC_SYNCBUSY_CC1);

  tcc->CTRLA.reg = TCC_CTRLA_PRESCALER_DIV1 | TCC_CTRLA_ENABLE;
  waitTccSync(tcc, TCC_SYNCBUSY_ENABLE);
  return true;
}

static bool initTc(Emitter &ch) {
  Tc *tc = ch.tc;
  tc->COUNT16.CTRLA.reg = TC_CTRLA_SWRST;
  while (tc->COUNT16.CTRLA.bit.SWRST) {
  }

  // NPWM: CC1 is TOP, CC0 is WO0 duty.
  tc->COUNT16.CTRLA.reg =
      TC_CTRLA_MODE_COUNT16 | TC_CTRLA_WAVEGEN_NPWM | TC_CTRLA_PRESCALER_DIV1;
  tc->COUNT16.CC[1].reg = (uint16_t)ch.top;
  tc->COUNT16.CC[0].reg = 0;
  tc->COUNT16.CTRLA.bit.ENABLE = 1;
  waitTcSync(tc);
  return true;
}

static void setCompare(Emitter &ch, uint32_t compare) {
  if (ch.kind == TIMER_TCC) {
    // Timer is already running: write the buffer and unlock the update.
    Tcc *tcc = ch.tcc;
    tcc->CTRLBSET.bit.LUPD = 1;
    waitTccSync(tcc, TCC_SYNCBUSY_CTRLB);
    tcc->CCB[ch.ccIndex].reg = compare;
    waitTccSync(tcc, ch.ccIndex == 0 ? TCC_SYNCBUSY_CC0 : TCC_SYNCBUSY_CC1);
    tcc->CTRLBCLR.bit.LUPD = 1;
    waitTccSync(tcc, TCC_SYNCBUSY_CTRLB);
  } else {
    ch.tc->COUNT16.CC[0].reg = (uint16_t)compare;
    waitTcSync(ch.tc);
  }
}

static void setUserLeds(bool on) {
  digitalWrite(kLedD13, on ? HIGH : LOW);
  digitalWrite(kLedA1, on ? HIGH : LOW);
}

static void startEmitters() {
  for (int i = 0; i < kEmitterCount; i++) {
    setCompare(emitters[i], emitters[i].top / 2);
  }
  setUserLeds(true);
  emittersRunning = true;
}

static void stopEmitters() {
  for (int i = 0; i < kEmitterCount; i++) {
    setCompare(emitters[i], 0);
  }
  setUserLeds(false);
  emittersRunning = false;
}

static bool initEmitterPwm() {
  enableTimerClocks();
  bool ok = true;

  for (int i = 0; i < kEmitterCount; i++) {
    Emitter &ch = emitters[i];
    const bool is16bit = !(ch.kind == TIMER_TCC && (ch.tcc == TCC0 || ch.tcc == TCC1));
    Serial.print("Emitter ");
    Serial.print(i + 1);
    Serial.print(": ");
    Serial.print(ch.portName);
    Serial.print(" ");
    Serial.print(ch.timerName);
    Serial.print(" ");
    Serial.print(ch.freqHz);
    Serial.print(" Hz");

    if (!periodTicks(ch.freqHz, is16bit, &ch.top)) {
      Serial.println(" FAIL: period out of range");
      ok = false;
      continue;
    }

    if (ch.kind == TIMER_TCC) {
      initTcc(ch);
    } else {
      initTc(ch);
    }
    routeFunctionE(ch.port, ch.pin);

    const uint32_t actualHz = GCLK_HZ / (ch.top + 1);
    if (actualHz != ch.freqHz) {
      Serial.print(" [actual ");
      Serial.print(actualHz);
      Serial.print(" Hz]");
    }
    Serial.println();
  }
  return ok;
}

void setup() {
  // Kill unused gates first — PA22/SDA has a board pull-up that otherwise
  // holds that MOSFET on from reset until PWM claims the pin.
  parkInactiveGates();

  pinMode(kLedD13, OUTPUT);
  pinMode(kLedA1, OUTPUT);
  setUserLeds(false);

  Serial.begin(115200);
  const uint32_t t0 = millis();
  while (!Serial && (millis() - t0) < 2000) {
  }
  delay(200);

  Serial.println();
  Serial.println(F("IR emitter v1 (SAMD21, FDM)"));

  if (!initEmitterPwm()) {
    Serial.println(F("Emitter PWM initialization reported failures."));
    setUserLeds(false);
    return;
  }

  parkInactiveGates();  // re-assert after timer bring-up
  startEmitters();
  Serial.println(F("Emitters started (50% duty)."));
}

void loop() {
  // Waveforms run in TCC/TC hardware.
  delay(1000);
}
