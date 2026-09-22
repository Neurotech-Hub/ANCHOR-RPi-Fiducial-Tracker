/*
 * IR_Emitter — ESP32-S3 four-channel IR LED modulator
 *
 * Drives four independent modulation GPIOs via LEDC hardware PWM
 * (50% duty square waves). LED current must come from external drivers;
 * these pins only provide gate/base modulation.
 *
 * Target: Arduino-ESP32 3.x (ledcAttach / ledcWrite — not deprecated 2.x APIs).
 */

// --- PCB pin map: change these to match the emitter board ---
const uint8_t emitterPins[4] = {
    4,  // LED 1 (top)     — GPIO
    5,  // LED 2 (right)   — GPIO
    6,  // LED 3 (bottom)  — GPIO
    7,  // LED 4 (left)    — GPIO
};

// Exact DFT bins at Fs=32 kHz, N=512 (bin spacing 62.5 Hz): 16, 24, 36, 52
const uint32_t emitterFrequencies[4] = {
    1000,
    1500,
    2250,
    3250,
};

// One LEDC channel per emitter on separate timer slots (S3 has 4 timers).
const int emitterChannels[4] = {0, 2, 4, 6};

constexpr uint8_t PWM_RESOLUTION_BITS = 8;
constexpr uint32_t PWM_MAX_DUTY = (1u << PWM_RESOLUTION_BITS) - 1u;  // 255
constexpr uint32_t PWM_DUTY_50 = PWM_MAX_DUTY / 2u;                  // ~50%

bool emittersRunning = false;

void startEmitters() {
  for (int i = 0; i < 4; i++) {
    if (!ledcWrite(emitterPins[i], PWM_DUTY_50)) {
      Serial.printf("WARN: ledcWrite failed for emitter %d (GPIO %u)\n",
                    i + 1, emitterPins[i]);
    }
  }
  emittersRunning = true;
}

void stopEmitters() {
  for (int i = 0; i < 4; i++) {
    // Duty 0 holds the modulation line low (external driver OFF).
    if (!ledcWrite(emitterPins[i], 0)) {
      Serial.printf("WARN: ledcWrite(0) failed for emitter %d (GPIO %u)\n",
                    i + 1, emitterPins[i]);
    }
  }
  emittersRunning = false;
}

bool initEmitterPwm() {
  bool ok = true;
  for (int i = 0; i < 4; i++) {
    // Explicit channel so each unique frequency gets its own LEDC timer.
    if (!ledcAttachChannel(emitterPins[i], emitterFrequencies[i],
                           PWM_RESOLUTION_BITS, emitterChannels[i])) {
      Serial.printf("FAIL: ledcAttachChannel emitter %d GPIO %u @ %u Hz\n",
                    i + 1, emitterPins[i], emitterFrequencies[i]);
      ok = false;
      continue;
    }

    uint32_t actualHz = ledcReadFreq(emitterPins[i]);
    Serial.printf("Emitter %d: GPIO %u, %u Hz",
                  i + 1, emitterPins[i], emitterFrequencies[i]);
    if (actualHz == 0) {
      Serial.print(" (ledcReadFreq unavailable)");
    } else if (actualHz != emitterFrequencies[i]) {
      Serial.printf(" [actual %u Hz — check timer allocation]", actualHz);
      ok = false;
    }
    Serial.println();
  }
  return ok;
}

void setup() {
  Serial.begin(115200);
  delay(200);

  Serial.println();
  Serial.println(F("IR emitter controller"));

  if (!initEmitterPwm()) {
    Serial.println(F("Emitter PWM initialization reported failures."));
  }

  startEmitters();
  Serial.println(F("Emitters started (50% duty)."));
}

void loop() {
  // Waveforms run entirely in LEDC hardware — nothing to do here.
  delay(1000);
}
