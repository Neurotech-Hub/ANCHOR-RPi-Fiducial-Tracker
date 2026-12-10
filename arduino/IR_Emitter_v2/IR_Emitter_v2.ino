/*
 * IR_Emitter_v2 — ATSAMD21G18 time-division (TDMA) IR LED emitter
 *
 * Board: Adafruit Feather M0 Adalogger (same MOSFET gate pins as IR_Emitter).
 *
 * Only ONE carrier is ever on per LED slot, so there is no intermodulation
 * between LEDs. Frame (42 ms, ~24 Hz), repeated forever:
 *
 *   | SYNC 6 ms | gap 1 | LED1 4 | g 1 | LED2 4 | g 1 | ... | LED6 4 | g 1 |
 *   | DARK 4 | g 1 |
 *
 *   SYNC : all six LEDs together, 3 kHz square carrier (f_s)
 *   LEDk : LED k only, 4 kHz square carrier (f_c), k = 1..6 in slot order
 *   DARK : all off (detector uses it as the per-frame noise/ambient floor)
 *
 * Carrier bursts (not solid-on pulses) are used because the receiver is
 * AC-coupled; a DC pulse would be high-passed away within ~1 ms.
 *
 * The carrier is generated in a single 24 kHz timer interrupt (TC5) that
 * toggles the gate pins with PORT OUTTGL from a precomputed per-tick table.
 * 50% duty is exact (strict alternation), every pin returns low at the end of
 * each burst, and all six LEDs in SYNC toggle on the same instruction so
 * they are phase-aligned.
 *
 * Timing constants here MUST match IR_Detector_v2.
 * Pair with IR_Detector_v2 and ir_tracking_gui_v2.
 *
 * Do not start Serial1, SPI, or Wire — those claim PA11, PA12, PB10, PA22.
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
 */

constexpr uint32_t GCLK_HZ = 48000000UL;
constexpr uint32_t TICK_HZ = 24000;                    // ISR rate (41.67 us)
constexpr uint32_t TICK_COUNTS = GCLK_HZ / TICK_HZ;    // 2000
constexpr uint32_t TICKS_PER_MS = TICK_HZ / 1000;      // 24

constexpr int NUM_LEDS = 6;
constexpr int NUM_SLOTS = NUM_LEDS + 1;                // LED slots + dark slot

constexpr uint32_t SYNC_TICKS = 6 * TICKS_PER_MS;      // 144
constexpr uint32_t GAP_TICKS = 1 * TICKS_PER_MS;       // 24
constexpr uint32_t SLOT_TICKS = 4 * TICKS_PER_MS;      // 96 (carrier on)
constexpr uint32_t GUARD_TICKS = 1 * TICKS_PER_MS;     // 24 (dark)
constexpr uint32_t STRIDE_TICKS = SLOT_TICKS + GUARD_TICKS;  // 120
constexpr uint32_t FRAME_TICKS =
    SYNC_TICKS + GAP_TICKS + NUM_SLOTS * STRIDE_TICKS;       // 1008 = 42 ms

// Toggle every N ticks → carrier period = 2N ticks.
constexpr uint32_t SYNC_HALF_TICKS = 4;  // 24 kHz / 8 = 3 kHz
constexpr uint32_t DATA_HALF_TICKS = 3;  // 24 kHz / 6 = 4 kHz

struct GatePin {
  uint8_t port;  // 0 = PORTA, 1 = PORTB
  uint8_t pin;
};

// LED1..LED6 gate pins (same map as IR_Emitter_v1 emitters[] / ring netlist).
static const GatePin kGates[NUM_LEDS] = {
    {0, 8},   // LED1  PA08 → R1  → Q3 → D1
    {0, 11},  // LED2  PA11 → R12 → Q6 → D8
    {0, 12},  // LED3  PA12 → R4  → Q4 → D4
    {0, 18},  // LED4  PA18 → R15 → Q7 → D9
    {0, 22},  // LED5  PA22 → R9  → Q5 → D7  (Feather SDA — board pull-up)
    {1, 10},  // LED6  PB10 → R18 → Q8 → D10
};

constexpr uint8_t kLedD13 = LED_BUILTIN;  // PA17
constexpr uint8_t kLedA1 = A1;            // PB08

static uint8_t schedule[FRAME_TICKS];  // bit i set → toggle LED i this tick
static uint32_t togA[64];              // mask value → PORTA toggle bits
static uint32_t togB[64];              // mask value → PORTB toggle bits
static uint32_t allA = 0;
static uint32_t allB = 0;

static volatile uint32_t frameTick = 0;
static volatile uint32_t frameCount = 0;

static void holdGateLow(uint8_t port, uint8_t pin) {
  PortGroup *group = &PORT->Group[port];
  group->PINCFG[pin].bit.PMUXEN = 0;
  group->PINCFG[pin].bit.PULLEN = 0;
  group->DIRSET.reg = (1ul << pin);
  group->OUTCLR.reg = (1ul << pin);
}

static void parkAllGatesLow() {
  for (int i = 0; i < NUM_LEDS; i++) {
    holdGateLow(kGates[i].port, kGates[i].pin);
  }
}

static void buildTables() {
  for (uint32_t m = 0; m < 64; m++) {
    uint32_t a = 0;
    uint32_t b = 0;
    for (int i = 0; i < NUM_LEDS; i++) {
      if (m & (1u << i)) {
        if (kGates[i].port == 0) {
          a |= (1ul << kGates[i].pin);
        } else {
          b |= (1ul << kGates[i].pin);
        }
      }
    }
    togA[m] = a;
    togB[m] = b;
  }
  allA = togA[0x3F];
  allB = togB[0x3F];
}

static void buildSchedule() {
  for (uint32_t t = 0; t < FRAME_TICKS; t++) {
    schedule[t] = 0;
  }

  // SYNC: all LEDs toggle together (48 toggles → ends low).
  for (uint32_t t = 0; t < SYNC_TICKS; t += SYNC_HALF_TICKS) {
    schedule[t] = 0x3F;
  }

  // LED slots: one LED at a time (48 toggles per slot → ends low).
  for (int k = 0; k < NUM_LEDS; k++) {
    const uint32_t start = SYNC_TICKS + GAP_TICKS + (uint32_t)k * STRIDE_TICKS;
    for (uint32_t r = 0; r < SLOT_TICKS; r += DATA_HALF_TICKS) {
      schedule[start + r] = (uint8_t)(1u << k);
    }
  }
  // Slot index NUM_LEDS is the dark slot: schedule stays 0.
}

extern "C" void TC5_Handler(void) {
  if (!TC5->COUNT16.INTFLAG.bit.MC0) {
    return;
  }
  TC5->COUNT16.INTFLAG.reg = TC_INTFLAG_MC0;

  uint32_t t = frameTick;
  if (t == 0) {
    // Safety: every frame starts with all gates low.
    PORT->Group[0].OUTCLR.reg = allA;
    PORT->Group[1].OUTCLR.reg = allB;
  }

  const uint8_t m = schedule[t];
  if (m) {
    PORT->Group[0].OUTTGL.reg = togA[m];
    PORT->Group[1].OUTTGL.reg = togB[m];
  }

  if (++t >= FRAME_TICKS) {
    t = 0;
    frameCount = frameCount + 1;
  }
  frameTick = t;
}

static void waitTc5Sync() {
  while (TC5->COUNT16.STATUS.bit.SYNCBUSY) {
  }
}

static void startTickTimer() {
  PM->APBCMASK.reg |= PM_APBCMASK_TC5;
  GCLK->CLKCTRL.reg =
      (uint16_t)(GCLK_CLKCTRL_CLKEN | GCLK_CLKCTRL_GEN_GCLK0 | GCLK_CLKCTRL_ID_TC4_TC5);
  while (GCLK->STATUS.bit.SYNCBUSY) {
  }

  TC5->COUNT16.CTRLA.reg = TC_CTRLA_SWRST;
  waitTc5Sync();
  while (TC5->COUNT16.CTRLA.bit.SWRST) {
  }

  // Match-frequency mode: counter resets on CC0 match, MC0 interrupt each tick.
  TC5->COUNT16.CTRLA.reg =
      TC_CTRLA_MODE_COUNT16 | TC_CTRLA_WAVEGEN_MFRQ | TC_CTRLA_PRESCALER_DIV1;
  TC5->COUNT16.CC[0].reg = (uint16_t)(TICK_COUNTS - 1);
  waitTc5Sync();
  TC5->COUNT16.INTENSET.reg = TC_INTENSET_MC0;

  NVIC_DisableIRQ(TC5_IRQn);
  NVIC_ClearPendingIRQ(TC5_IRQn);
  NVIC_SetPriority(TC5_IRQn, 0);
  NVIC_EnableIRQ(TC5_IRQn);

  TC5->COUNT16.CTRLA.bit.ENABLE = 1;
  waitTc5Sync();
}

static void setUserLeds(bool on) {
  digitalWrite(kLedD13, on ? HIGH : LOW);
  digitalWrite(kLedA1, on ? HIGH : LOW);
}

void setup() {
  // Gates low first (PA22/SDA has a board pull-up).
  parkAllGatesLow();

  pinMode(kLedD13, OUTPUT);
  pinMode(kLedA1, OUTPUT);
  setUserLeds(false);

  Serial.begin(115200);
  const uint32_t t0 = millis();
  while (!Serial && (millis() - t0) < 2000) {
  }
  delay(200);

  Serial.println();
  Serial.println(F("IR emitter v2 (SAMD21, TDMA)"));
  Serial.println(F("SYNC all LEDs 3 kHz 6 ms | LEDk 4 kHz 4 ms each | dark slot | ~24 Hz"));
  Serial.print(F("Frame "));
  Serial.print(FRAME_TICKS / TICKS_PER_MS);
  Serial.println(F(" ms"));

  buildTables();
  buildSchedule();
  startTickTimer();
  setUserLeds(true);
  Serial.println(F("Emitter running."));
}

void loop() {
  static uint32_t lastPrintMs = 0;
  const uint32_t now = millis();
  if (now - lastPrintMs >= 2000) {
    lastPrintMs = now;
    Serial.print(F("frames="));
    Serial.println(frameCount);
  }
}
